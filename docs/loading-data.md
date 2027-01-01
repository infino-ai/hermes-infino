# Loading data

[Back to the README](../README.md)

You don't need to load the agents' own data, because the plugin writes it. Company data, like mail, Slack and attachments, is loaded as tables in four steps. The first three happen on your side. Live telemetry goes through OpenSearch instead (see [Live telemetry](telemetry.md)).

```mermaid
flowchart LR
  s1["1. Pull data<br/>Hermes, or a partner's connector,<br/>pulls email, Slack and attachments"]
  s2["2. Extract text<br/>from attachments; scanned files<br/>need OCR, yours or an OCR partner's"]
  s3["3. Save to a bucket<br/>one folder per table: its data<br/>and its own README, in S3,<br/>GCS or Azure"]
  s4["4. One call<br/>POST /v1/hydrate/#60;database#62;<br/>Infino builds the context layer"]
  s1 --> s2 --> s3 --> s4
```

1. **Pull data.** Hermes, or a partner's connector, pulls the email, Slack messages and attachments through its connectors.
2. **Extract text.** Extract the text from attachments. Scanned files need OCR, either your own or an OCR partner's. Infino doesn't do OCR.
3. **Save to a bucket.** Make one folder per table, in your S3, GCS or Azure bucket. Each folder holds that table's data, as Parquet, CSV or NDJSON (or an Iceberg table), with one row per message or attachment, and **its own README**. Give Infino read access. It can't read a local disk.
4. **One call.** `POST /v1/hydrate/<database>` with the bucket path. Every folder becomes a table. Infino reads its README and builds the [context layer](context-layer.md): it chunks long text, embeds it, builds the indexes and describes the table.

```
exports/
  messages/
    README.md          what this table is, and the rules for reading it
    0000.parquet
  attachments/
    README.md
    0000.parquet
```

## Each table's README

Infino uses a table's README to describe the table to the agent. It says what a row is, what the columns mean where the name doesn't tell, and the rules for getting numbers right, such as which rows to leave out of a count.

**If the data already has a data dictionary,** codebook or schema document, put it in the table's folder as it is. Infino reads these as documentation, not as data: any file ending in `.md`, `.markdown`, `.rst`, `.html`, `.htm` or `.rtf`, and any file with `readme`, `description`, `dictionary`, `codebook`, `documentation` or `data_card` in its name. It reads up to 48,000 characters of each.

**If it doesn't, have an agent write one.** Point Hermes, or any coding agent, at the code that produces the data and give it these instructions:

```text
Write README.md for the table in <folder>.

First find out how its rows are made. Read the code that writes this data:
the exporter, ETL job, schema or migrations, and the application models.
Then look at a few rows.

Write Markdown in this shape:

# <table name>
One or two sentences: what the table holds, and what one row is.

## Columns
One bullet for each column whose name doesn't say what it means: units,
time zone, what each code or value stands for, and when it is empty.
Write column names in lower case, in backticks.

## Rules
One bullet for each rule needed to get answers right. Each rule names a
column and says how to filter or count with it, for example:
"Leave rows where `is_test` is true out of every count."

Write only what is true of every row, as the code or the data shows it.
Leave out guesses, example questions and answers.
```

The result looks like this:

```markdown
# messages

Every email and Slack message in the company. One row is one message.

## Columns

- `sent_at` is in UTC.
- `channel` is the Slack channel. It's empty for email.

## Rules

- `is_test` marks messages from our own test accounts. Leave them out of every count.
```

A rule reaches the agent when it names a column and says how to filter or count with it, like the `is_test` rule above. Column names are in lower case in Infino, so write them that way: `EventID` in your files is `eventid`. Rules for how to act on the data, which you change as you test, go in the database's rules file: see [Getting answers right](accuracy.md).

## Loading

Then load them all:

```bash
curl -X POST "$INFINO_URL/v1/hydrate/company" \
  -H "Authorization: Bearer $INFINO_API_KEY" -H "content-type: application/json" \
  -d '{"source": {"kind": "bucket", "bucket": "acme-export", "prefix": "exports/"}}'

# follow the load with the plan the reply names
curl "$INFINO_URL/v1/hydrate/company?plan=<plan>" -H "Authorization: Bearer $INFINO_API_KEY"
```

Each table is named for the bucket and its folder: `acme_export_messages`. To load one folder under a name of your own, add `"table": "messages"` and point `prefix` at that folder.

**Whatever format goes in, it's stored as Parquet** in object storage, with the search indexes inside the files. The agent searches those files, and any tool that reads Parquet can read them too. There's no export step and no second copy in a search cluster.

**In the test,** the email and Slack data (314,849 emails, 385,120 Slack messages and 26,612 attachment chunks, with 768-dimension vectors) loaded in 14 minutes. Loading it cost $0.26, and storing it costs $0.76 a month (2.5 GB).

If you'd rather skip the bucket, write rows directly with the Python or Node SDK. That's how the plugin writes its own tables, one row at a time as the agent works.

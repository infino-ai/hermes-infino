# Loading data

[Back to the README](../README.md)

You don't need to load the agents' own data, because the plugin writes it. Company data, like mail, Slack and attachments, is loaded as tables in four steps. The first three happen on your side.

```mermaid
flowchart LR
  s1["1. Pull data<br/>Hermes, or a partner's connector,<br/>pulls email, Slack and attachments"]
  s2["2. Extract text<br/>from attachments; scanned files<br/>need OCR, yours or an OCR partner's"]
  s3["3. Save to a bucket<br/>one row per message and attachment,<br/>as Parquet, CSV, NDJSON or Iceberg,<br/>in S3, GCS or Azure"]
  s4["4. One call<br/>POST /v1/hydrate/#60;database#62;<br/>Infino builds the context layer"]
  s1 --> s2 --> s3 --> s4
```

1. **Pull data.** Hermes, or a partner's connector, pulls the email, Slack messages and attachments through its connectors.
2. **Extract text.** Extract the text from attachments. Scanned files need OCR, either your own or an OCR partner's. Infino doesn't do OCR.
3. **Save to a bucket.** One row per message and one per attachment, as Parquet, CSV or NDJSON (or an Iceberg table), in your S3, GCS or Azure bucket. Give Infino read access. It can't read a local disk.
4. **One call.** `POST /v1/hydrate/<database>` with the table name and the bucket path. Infino builds the [context layer](context-layer.md): it chunks long text, embeds it, builds the indexes and describes the table.

```bash
curl -X POST "$INFINO_URL/v1/hydrate/company" \
  -H "Authorization: Bearer $INFINO_API_KEY" -H "content-type: application/json" \
  -d '{"table": "messages", "source": {"kind": "bucket", "bucket": "acme-export", "prefix": "messages/"}}'

# check progress, rows loaded and cost so far
curl "$INFINO_URL/v1/hydrate/company?table=messages" -H "Authorization: Bearer $INFINO_API_KEY"
```

**Whatever format goes in, it's stored as Parquet** in object storage, with the search indexes inside the files. The agent searches those files, and any tool that reads Parquet can read them too. There's no export step and no second copy in a search cluster.

**In the test,** the email and Slack data (314,849 emails, 385,120 Slack messages and 26,612 attachment chunks, with 768-dimension vectors) loaded in 14 minutes. Loading it cost $0.26, and storing it costs $0.76 a month (2.5 GB).

If you'd rather skip the bucket, write rows directly with the Python or Node SDK. That's how the plugin writes its own tables, one row at a time as the agent works.

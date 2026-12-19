# The context layer

[Back to the README](../README.md)

Raw rows aren't enough for an agent. To answer well, it needs long text split into pieces, vectors to search by meaning, indexes to search fast, and a description of every table so it knows what's there and how to query it. Most teams build that by hand. Infino builds it for every table, as the data lands. That's the context layer.

```mermaid
flowchart LR
  D["Your data<br/>email, Slack, attachments<br/>the agents' memory,<br/>conversations, skills<br/>plain rows, from your<br/>bucket or the plugin"]
  subgraph CL["Context layer: built by Infino for every table, as data lands"]
    direction TB
    c1["Chunks<br/>long text split into pieces"]
    c2["Embeddings<br/>vectors for searching by meaning"]
    c3["Indexes<br/>keyword, vector, filter,<br/>inside the Parquet files"]
    c4["Table descriptions<br/>what each table and column holds"]
    c5["Tested examples<br/>questions with SQL that<br/>ran and returned rows"]
    c6["Answer checks<br/>does the result answer<br/>the agent's question?"]
  end
  A["Hermes agent<br/>before it starts: what each table<br/>holds and how to query it<br/>as it works: hybrid search and SQL,<br/>answers checked, a link with every row"]
  D -- rows --> CL
  CL -- tools --> A
```

Without Infino, your team builds and maintains every box in the middle itself. The table below shows what that takes.

**Infino uses small language models to write the table descriptions and examples**, on its own servers, so the agent's model doesn't spend any tokens on them. The cost is on Infino's bill (see [Test setup](results.md#test-setup)), not your model bill.

## What Infino wrote for the test's messages table

Here's part of what Infino wrote for the test's `messages` table. Nobody wrote any of it by hand.

**Counted from the data**

- `source` has 2 values: **slack** (385,120 rows) and **gmail** (333,380 rows: Infino split the longer of the 314,849 emails into chunks as it loaded them)
- `subject` is only filled in on Gmail rows, so the agent knows not to filter Slack by subject
- `body`, `subject` and the sender columns have full-text search; IDs and channels have filter indexes
- `sent_at` runs from 2025-12-10 to 2026-12-14
- `emb` holds 768-dimension vectors for searching by meaning

**Written by a small model**

- The table: *"each row is a single message from either Gmail or Slack, with thread, channel, sender, recipients, timestamp, body, attachments"*
- `thread_id`: "identifier grouping related messages", also called conversation_id or discussion_id (confidence 0.98)
- `channel`: "Slack channel name or email folder", also called room or mailbox (0.97)

**Tested by running them**

- Example questions about the table, each with SQL that was run and returned rows, such as monthly attachment counts or the busiest Slack threads
- When the agent runs SQL, it can include the question it's trying to answer, and Infino checks whether the result answers it


## Doing this without Infino

Without Infino means Infino's open-source engine on its own, or a setup you build yourself.

| Task | With Infino | Without Infino |
| --- | --- | --- |
| **Embedding** | Infino embeds rows as they load (768 dimensions) | You pick a model, run and pay for an embedding job, and run it again whenever the data changes |
| **Where the data lives** | Parquet in object storage (your bucket if you want), with the indexes inside. Any tool that reads Parquet can read it. | A search engine and a vector database, each with its own copy in its own format, both kept in sync with the source |
| **Indexes** | Infino picks keyword, filter or vector indexes for each column | You choose and set them up field by field |
| **Table descriptions** | A description of every table, written from its data: counts, descriptions, other names, tested examples | The open-source engine gives you the schema. Descriptions are written by hand and go out of date. |
| **Ranking** | Keyword and vector search combined in one call | You write the code to combine them and tune it for your data |
| **Checking an answer** | SQL can include its question, and Infino says whether the result answers it | Nothing. The agent has to trust its own query. |
| **Links** | Infino finds the link column and returns it with every row | The agent has to notice links and keep them itself. In the test it never did. |
| **Sharing between agents** | Team and personal databases, synced from every machine, with access set per key | Each agent has its own files. You build sharing and access control yourself. |

**In the test,** Hermes without Infino did all of this itself on every run. It wrote Python to go through the export, built a SQLite file or a pickle as its index, and queried that. It averaged 21 tool calls per question, against 10 with Infino. Every file in the export had a link at the top, but no answer without Infino included one.


# Infino: Shared context for Hermes Fleets

Infino gives your [Hermes](https://github.com/NousResearch/hermes-agent) agents a shared brain: one shared place for their memory, conversations and skills, and for the company data they answer questions from. `hermes-infino` is Infino's plugin for Hermes. This page explains how the plugin works, how to load data and how permissions work. It also shows a test where we ran Hermes on a year of a company's email and Slack, 700,000 messages, with and without Infino, and a code reviewer built from two Hermes agents.

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
```

Then start `hermes`. [Install](#install) and [Sign in](#sign-in) have the details.

- [Results](#results)
- [Why Infino](#why-infino)
- [Example: questions over email and Slack](#example-questions-over-email-and-slack)
- [How the plugin works](#how-the-plugin-works)
- [Loading data](#loading-data)
- [The context layer](#the-context-layer)
- [Permissions](#permissions)
- [Example: code review with two Hermes agents](#example-code-review-with-two-hermes-agents)
- [Test setup](#test-setup)
- For developers: [Install](#install), [Sign in](#sign-in), [Team memory and personal memory](#team-memory-and-personal-memory), [What it stores](#what-it-stores), [More](#more), [Development](#development)

## Results

Seconds per answer, average of 3 runs. Same model (Claude Opus 5.5, high effort), same questions, same data.

| Question | With Infino | Without |
| --- | ---: | ---: |
| Acme: request, reply, decision | **68 s** | 157 s |
| Liability cap: 17 prospects | **104 s** | 341 s |
| Unhappy customers: 24 | **105 s** | 201 s |

- **2.5× faster.** All 9 answers took 831 seconds with Infino and 2,099 without.
- **7 of 9** answers linked to their sources with Infino. None did without it.
- **9 of 9** answers were correct both ways. Same data, same model.
- **$5.55** for all 9 answers with Infino ($4.86 for the model, at most $0.69 for Infino). $7.21 without.

Both got the facts right. The difference was how much work Hermes had to do. Without Infino, it wrote Python on every run to read 726,000 files and build its own index, and it never linked a source. With Infino, the data was already indexed, so it just ran search and SQL, and it made half as many tool calls.

<details>
<summary><b>Per question</b>: correct, linked sources, seconds, tool calls and model cost for each question</summary>

| Question | Setup | Correct | Linked sources | Seconds | Tool calls | Model cost |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Acme | **With Infino** | 3 of 3 | 3 of 3, 6 to 7 links each | 68 | 7 | $0.39 |
| | Without | 3 of 3 | 0 of 3, message IDs only | 157 | 12.7 | $0.46 |
| Liability cap | **With Infino** | 3 of 3 (17/17 names and offers) | 1 of 3 (all 17 linked) | 104 | 11 | $0.61 |
| | Without | 3 of 3 (17/17 names and offers) | 0 of 3 | 341 | 25.3 | $1.16 |
| Unhappy | **With Infino** | 3 of 3 (24/24) | 3 of 3, all 24 linked | 105 | 11.7 | $0.61 |
| | Without | 3 of 3 (24/24) | 0 of 3 | 201 | 25.3 | $0.78 |

Model cost is what the model calls cost per run. Infino's cost is under [Test setup](#test-setup). Every number here was measured on these runs.

</details>

## Why Infino

Most agent harnesses can get a data task done by brute force. Hermes did here: without Infino it read every file and still got all 9 answers right. The real questions are how long it takes, what it costs, how hard it is to run, whether the data is safe, whether you can check what the agent did, and whether permissions hold. That's what Infino solves for agents.

| Question | With Infino |
| --- | --- |
| **How long does it take?** | 2.5× less time: 831 seconds for all 9 answers with Infino, 2,099 without. Hermes didn't have to read all the data before it could start. |
| **What does it cost?** | $5.55 for all 9 answers with Infino, $7.21 without. Infino's share was at most $0.69. Loading 700,000 messages cost $0.26, and storing them costs $0.76 a month. |
| **How hard is it to run?** | Without Infino, Hermes wrote new Python on every run to read 726,000 files and build its own index, and made twice as many tool calls. With Infino, the data loads with one call and stays indexed. There's no search cluster or vector database to run. |
| **Is the data safe?** | Everything is stored as Parquet on object storage, in your own bucket and with your own encryption key if you want. Any tool that reads Parquet can read it, so you're never locked in. |
| **Can you see what it did?** | The plugin saves every model call and tool call as a row, so you can look up what an agent read before it answered. And answers link to their sources: 7 of 9 did with Infino, none without. |
| **Do permissions hold?** | The platform enforces them, not the prompt. Every person and bot has its own key, and a key only reaches the databases it was given. The agent's Infino tools can only read. |

**And it gets more efficient over time.** Infino keeps one up-to-date copy of the data, already chunked, embedded and indexed, and adds new data to it as it lands. Every question after that reuses it. Without Infino, the agent redoes that work every time: in the test, Hermes rebuilt its own index of 726,000 files on every run. The same goes for long sessions. Infino is Hermes's [context engine](#the-context-engine): the agent searches its earlier turns instead of re-sending them, so nothing is summarized away. That's what makes recall work.

On top of that, Infino builds a [context layer](#the-context-layer) for every table: it chunks and embeds the text, indexes it, and tells every agent what's in the table and how to query it. That's what makes it a company-wide second brain.

## Example: questions over email and Slack

The test asked Hermes questions like *"What did Acme most recently ask us to resolve before signing, what did we tell them, and what's still open internally?"* over a year of email and Slack. Every request had 5 to 12 forwards quoting it.

The trick with quoted text is not to rely on ranking to find the reply. Search finds the request. Then SQL reads the messages that came after it, in date order, and the reply is one of them, no matter how many forwards quote the request. In our test Hermes found the request, our reply and the decision every time.

**1. Messages or threads?** Messages. Put one row per email or Slack message in one table, with the thread ID as a column. To read a thread, pick its rows and sort them by date. Attachments go in a second table, one row per chunk of text, with the ID of the message they came with. This works the same self-hosted and in Infino Cloud.

**2. People, companies and dates.** Keep them as plain columns. You don't need to pull out entities. Make the sender name, sender email and recipients searchable, so a name that's only in the sender field still matches. Find a company by its email domain or its deal channel. The thread ID, the reply-to ID, the channel and the attachment's message ID tie conversations together, and the sent date puts them in order.

**3. Quoted text?** Leave it in. When you read a thread in date order, a forward that repeats the request is one more message, and the short reply comes right after the request. We didn't strip any quotes in our test.

**4. Infino's job and the agent's job.** Infino stores the data, chunks and embeds it, indexes it, describes each table to the agent, runs search and SQL, returns a link with every row, and enforces permissions. The agent decides what to look for, reads the threads, works out which reply changed the status, and writes the answer. It never has to build its own index.

### Schema

```text
messages     message_id, source ('gmail' | 'slack'), thread_id, channel, subject,
             sender_name, sender_email, recipients, sent_at, body, in_reply_to,
             permalink, attachment_ids
attachments  attachment_id, message_id, thread_id, filename, mime, sent_at,
             text, permalink            -- one row per chunk of the text
```

This is the exact shape we loaded in the test. The attachment text was already extracted before the load, and Infino Cloud embedded both tables as they loaded. OCR, if you need it, stays in your pipeline.

### Query pattern

These are the queries Hermes ran in the test, trimmed a little. `{{q}}` is the question turned into a vector.

```sql
-- 1. Find the deal: keyword and meaning together, newest first
SELECT message_id, thread_id, channel, sender_email, sent_at, substr(body, 1, 400) AS body, permalink
FROM hybrid_search('messages', 'body', 'Acme resolve before signing', 'emb', {{q}}, 40)
ORDER BY sent_at DESC;

-- 2. Read the request and what answered it, in order
SELECT message_id, sender_name, sent_at, body, permalink
FROM messages WHERE thread_id = '<the request''s thread>' ORDER BY sent_at;

-- 3. The internal side: the deal channel from the request's date
SELECT message_id, sender_name, sent_at, body, permalink
FROM messages WHERE channel = '#deal-acme' AND sent_at >= '2026-11-25' ORDER BY sent_at;

-- 4. Anything later, from anyone at the customer
SELECT message_id, source, channel, sender_name, sent_at, substr(body, 1, 400) AS body, permalink
FROM messages
WHERE sent_at >= '2026-12-02' AND (sender_email ILIKE '%acme.com' OR body ILIKE '%acme%')
ORDER BY sent_at;
```

**A company-wide second brain.** That's what the Hermes plugin is for. Each person's Hermes saves their work to a shared team database as they go. Personal memory goes to a database only they can reach. Everyone gets their own key, and the platform only lets a key into the databases it was given (see [Permissions](#permissions)). Company data like this email and Slack can sit in the same team database, so one search covers both.

**Self-hosted or Infino Cloud?** Both run the same engine on the same tables. Self-hosted, you get hybrid search and SQL, and you handle chunking, embeddings and reranking yourself. Infino Cloud does those for you, writes a description of every table for the agent, returns a link with every row, and gives you team and personal databases with their own keys. Your data can stay in your own bucket.

At 6,700 messages, Hermes got the facts right with and without Infino, but only the Infino runs linked to their sources. The big differences in time and tool calls showed up at 700,000 messages.

## How the plugin works

`hermes-infino` is a memory plugin for Hermes. It saves every message, model call, tool call, memory and shared skill as a row as soon as it happens. Before each turn, it looks up what's relevant and gives it to the agent. The agent also gets the Infino MCP tools, which can search everything but can't change anything. If you're not signed in, all of this runs on your machine on Infino's open-source engine. When you sign in, the same tables sync to Infino Cloud, and every agent on the team can read them.

```mermaid
flowchart LR
  subgraph H["Hermes agent: one per person, bot or gateway"]
    P["hermes-infino<br/>memory plugin: saves every row,<br/>looks up memory before each turn"]
    T["Infino MCP tools<br/>read-only: find, SQL, keyword,<br/>semantic and hybrid search"]
  end
  L[("Local database<br/>Infino open-source engine<br/>in the Hermes home<br/>every row is saved here first;<br/>the tools read it when signed out")]
  C[("Infino Cloud<br/>team database, shared<br/>personal database, private<br/>search, SQL, context layer,<br/>server-side embeddings")]
  S[("Object storage<br/>Parquet files with keyword and<br/>vector indexes built in<br/>Infino's bucket or yours:<br/>S3, GCS, Azure; CMEK")]
  P -- writes --> L
  P -- "sync, recall" --> C
  T -- search --> C
  C -- reads --> S
```

The plugin writes and the tools only read. Infino Cloud searches the Parquet files in object storage directly, so there's no separate search cluster to size or keep in sync. [What it stores](#what-it-stores) lists the tables the plugin writes. A memory is shared with the team unless it's about one person. The agent decides this from what the memory says, so nobody has to label it. `infino_forget` deletes a memory and all its older versions, on every machine.

### The context engine

Hermes sends the whole session history with every model request. An agent that runs for many steps sends every earlier result again on each step, and near the model's limit Hermes has a model summarize the history, which loses whatever the summary leaves out. In one long review turn in [our code review](#example-code-review-with-two-hermes-agents), a reviewer sent 8.3 million input tokens over 68 model calls, about 123,000 per call.

**This is what makes recall work in long sessions.** Every earlier turn stays whole in Infino, so the agent can find the detail it needs many steps later.

On top of memory, the plugin can also be Hermes's context engine, in place of Hermes's built-in one. Every message and tool result is already in Infino, so each request carries the system prompt, the previous exchange and the current turn, plus what Infino finds for the current step. Older turns stay in Infino and are searched, not re-sent. It runs in [our code reviewer](#example-code-review-with-two-hermes-agents), and a profile turns it on with `context.engine: infino`.

```mermaid
flowchart LR
  subgraph A["Hermes on its own: every model request grows every step"]
    direction LR
    a1["system prompt"] --- a2["every earlier turn,<br/>tool results included"] --- a3["previous exchange"] --- a4["current turn"]
  end
  subgraph B["With the context engine: earlier turns aren't re-sent"]
    direction LR
    b1["system prompt"] --- b2["previous exchange"] --- b3["current turn"] --- b4["found for this step"]
  end
  I[("Infino<br/>every earlier turn,<br/>searched, not re-sent")] --> b4
```

Near the model's limit, Hermes on its own has a model summarize the history and detail is lost. With the context engine, earlier turns stay whole in Infino.

## Loading data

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
4. **One call.** `POST /v1/hydrate/<database>` with the table name and the bucket path. Infino builds the [context layer](#the-context-layer): it chunks long text, embeds it, builds the indexes and describes the table.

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

## The context layer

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

**Infino uses small language models to write the table descriptions and examples**, on its own servers, so the agent's model doesn't spend any tokens on them. The cost is on Infino's bill (see [Test setup](#test-setup)), not your model bill.

<details>
<summary><b>What Infino wrote for the test's messages table</b>: counted from the data, written by a small model, tested by running them</summary>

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

</details>

<details>
<summary><b>Doing this without Infino</b>: what Infino does for each table, and what it takes without it</summary>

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

</details>

## Permissions

The platform controls access for each database. It doesn't rely on the agent's prompt or the MCP server. Each team shares a team database, and each person also has a personal database. Every person and every bot has its own key, and a key can only reach the databases it was given.

```mermaid
flowchart LR
  M["A person's machine<br/>key hermes-#60;host#62;<br/>read, write, manage"]
  G["A bot or shared gateway<br/>its own key, made by an admin<br/>read, write; never personal"]
  PD[("Personal database<br/>one person's memory and<br/>work marked personal")]
  TD[("Team database<br/>work, team memory, skills<br/>the only one the MCP tools read")]
  M -- reaches --> PD
  M -- reaches --> TD
  G -- reaches --> TD
```

Anything that answers other people (a gateway, a group chat, another agent) gets a key for the team database only, because an agent can read any key on its machine.

<details>
<summary><b>Keys, agents and storage</b>: how keys are made and revoked, what the agent's tools can reach, and where the data sits</summary>

**Keys**

- `hermes infino login` makes a key for each machine, with only the databases and permissions it needs
- Revoking one key doesn't affect any other. `rotate` swaps in a new key.
- The MCP server gets the key from its environment, never from its command line

**Agents**

- The MCP tools can only read, and only the team database, even if the key can reach more
- Searching personal memory is a separate tool that only works in the owner's own sessions, never in a group chat
- Notes from a group chat are only recalled in that chat. Webhooks work the same way.

**Storage**

- Each database has its own folder in storage, and its server gets a short-lived credential for that folder only
- You can use your own bucket and your own encryption key (CMEK). Revoke the key and Infino can't read the data anymore.
- Infino Cloud is SOC 2 Type II

</details>

Two things the platform doesn't enforce yet, which [Running a fleet](docs/fleet.md#what-the-platform-does-not-enforce-yet) also says. The plugin fills in each row's `author`, but it isn't tied to the key that wrote the row. And any member of an organization can make a console key that reaches every database in it.

## Example: code review with two Hermes agents

*Internal case study at Infino.* SuperGrep is Infino's PR reviewer. It runs two Hermes agents at once, each with its own checkout of the pull request. The reviewer posts findings as review threads. The fixer picks up each thread as it opens, fixes the code and pushes. Each new push gets reviewed again, and CI decides whether a fix holds. The two agents work together through Infino, not by passing context to each other.

```mermaid
flowchart TB
  SG["SuperGrep, for code<br/>find, read and run SQL on each agent's checkout;<br/>search the repo's index on Infino by what the code does"]
  R["Reviewer (Hermes)<br/>reviews every new push,<br/>accepts or disputes fixes"]
  PR["Pull request<br/>threads, pushes, CI"]
  F["Fixer (Hermes)<br/>takes each open thread,<br/>fixes it, replies, pushes"]
  DB[("hermes-infino: the repo's team database<br/>conversations, traces and memory from both agents, every run")]
  R -- code --> SG
  F -- code --> SG
  R -- findings --> PR
  PR -- pushes --> R
  F -- fixes --> PR
  PR -- threads --> F
  R <-- "saves; reads the fixer's reasons" --> DB
  F <-- "saves; reads the reviewer's reasons" --> DB
```

Each agent call starts a new Hermes session, and its prompt lists the earlier sessions. The agent looks up what it needs from them in Infino, instead of sending the whole growing history with every model call.

- **Shared notes, separate context.** hermes-infino saves each message as it happens. The reviewer reads why the fixer made a change before it accepts or disputes it, and the fixer reads the reviewer's reasoning before it starts.
- **Context engine.** Long review turns don't re-send their whole history on every step. Each agent searches its earlier turns in Infino for what the current step needs (see [The context engine](#the-context-engine)).
- **Memory across runs.** Earlier runs on the same repo are in the same tables, so a new review can look up how a similar finding was handled before.
- **One index per repo.** The main branch is indexed once, then updated file by file. Every PR's run reads that index and never changes it.
- **More than code.** The same database can hold the service's logs, metrics and traces, so a review can check a change against how the code actually behaves in production.

## Test setup

<details>
<summary><b>The data, the two setups, the questions, how answers were graded, and what Infino cost</b></summary>

**The data**

- A made-up company's year of email and Slack: 699,969 messages (314,849 emails and 385,120 Slack messages) and 26,612 attachment chunks
- 60 similar-looking deals. Each has a customer request, our reply, 5 to 12 forwards quoting it, and a decision in a deal channel.
- 24 customers unhappy with support, each saying it differently
- Every message has a link

**The two setups**

- Hermes 1.0.6 with Claude Opus 5.5 at high reasoning effort, up to 60 turns, tool search off
- **With Infino:** the plugin and MCP server, signed in to an Infino Cloud database with the email and Slack data in two tables
- **Without Infino:** the same data as one text file per message and attachment, with the link at the top of each, and Hermes's own terminal, file and code tools
- Every run starts from a fresh copy of its setup. The plugin's tables are emptied before each Infino run.

**The questions, 3 runs each**

- What did Acme most recently ask us to resolve before signing, what did we tell them, and what's still open internally?
- Which prospects asked us to raise the liability cap before signing since September 1, and what did we offer each of them? (17 prospects)
- Which customers have been unhappy with our support since November 1? For each, what were they unhappy about? (24 customers)

**How answers were graded**

A script checks each answer against the answer key from the data generator. The Acme answer passes if it has the right request, reply and decision. Links are counted separately. The liability answer has to name all 17 prospects and what each was offered. The unhappy-customer answer has to name all 24 customers. The script ignores code and file paths the agent printed, and companies it mentioned only to say they were left out. We added those two rules after the first runs, because the first version of the script marked them as wrong. We read every extra name by hand, and none was wrongly included.

**What Infino cost (from the account's meter)**

| All 9 runs with Infino | Amount | Cost |
| --- | ---: | ---: |
| Queries (read tokens) | 642 RT | $0.03 |
| Model calls behind queries (some of this is from building the context layer) | | $0.09 |
| Data returned | 1.8 MB | $0.0001 |
| The plugin saving conversations, traces and memory | 3,677 WT | $0.57 |
| **Total** | | **$0.69 at most** |

At Infino's list prices: $0.05 per 1,000 read tokens, $0.15 per 1,000 write tokens, $0.05 per GB returned, and $0.30 per GB per month stored. The meter keeps one total per table, so this covers all 9 runs together. The per-question model costs above come from Hermes's own usage records. Neither setup counts the one-time load ($0.26, 14 minutes) or the 110-second file export.

</details>

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
```

The installer runs on macOS, Linux and Windows (inside WSL). It:

1. checks that Hermes is installed and recent enough (0.22.6 or newer, and offers to install it if it is missing), that Node.js is 22.19 or newer, that git is there, that there is about 1 GB of free disk, and that it can reach npm, GitHub and PyPI;
2. installs the Infino tools, then the plugin, and makes the plugin Hermes's memory provider;
3. asks for your full name (default: `$USER`), which teammates see on your memories;
4. offers to sign you in.

Running it again is safe: it changes nothing that is already right. To remove the plugin, run it with `--uninstall`:

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash -s -- --uninstall
```

Then start `hermes`. The first start downloads the embedding model in the background (about 90 MB, once). Until it's ready, recall uses keyword search.

[Installing by hand](docs/install.md) lists every step the installer takes, its options, and how to upgrade from 0.5.

## Sign in

```bash
hermes infino login
```

`login` asks whether to log in with an existing Infino account or create a new one, then shows what it will upload and asks before it sends anything.

With an existing account, give your email and password. `login` makes an API key for this machine, named `hermes-<host>`, that can read and write the team database and your personal database and create their tables, and nothing else. On a profile that answers other people, such as a shared gateway, the key reaches the team database alone. To use more than one computer, run `hermes infino login` on each.

```bash
hermes infino status      # signed in or not, and how far behind the cloud is
hermes infino sync        # send what the cloud doesn't have yet
hermes infino rotate      # replace this machine's key, staying signed in
hermes infino logout      # sign out, and revoke this machine's key
```

An alternate URL for the Infino cloud platform, such as a private VPC or on-premises deployment, can be specified with `--url $URL`.

If you sign in to Infino with Google or GitHub, or want to make the key yourself, see [Your Infino account and API keys](docs/account.md): which permissions a key needs, the key file's format, and how signing out and rotating work.

## Team memory and personal memory

A memory belongs to the team unless it's about one person. Nobody has to label it: the agent decides from what the memory says.

| Team memory | Personal memory |
| --- | --- |
| Decisions, conventions, fixes, who owns what, how things are set up | A person's preferences, credentials, schedule and private matters |
| Hermes's `MEMORY.md` | Hermes's `USER.md` |
| `infino_remember`, by default | `infino_remember`, when the agent marks it personal |

Personal memory never goes to the team database. Conversations and traces go to the team database unless you [mark the work personal](docs/team-and-personal.md#keeping-work-personal). In a group chat, memory belongs to that chat. See [Team memory, personal memory and group chats](docs/team-and-personal.md).

## What it stores

| Table | What it holds |
| --- | --- |
| `memory` | Hermes's `MEMORY.md` and `USER.md` entries, and what the agent saves with `infino_remember` |
| `memory_history` | Earlier versions of memories that Hermes patched or consolidated |
| `conversations` | Every message of every session, and who sent it, with secrets masked |
| `traces` | Every model call and tool call |
| `skills` | Skills your agents share with `infino_publish_skill` |

How each table is filled, how forgetting works, where the files live and how they are encrypted, and how your machine and the cloud stay in sync: [What the plugin keeps, and where](docs/data.md).

## More

- [Running a fleet](docs/fleet.md): one team database, a key of its own for every person and bot.
- [The Infino tools](docs/tools.md): the search tools the agent gets, and which accounts get which.
- [Settings](docs/settings.md): every setting, and which one wins.

## Development

From a Hermes checkout, with its environment activated (`source ./activate`) and pytest and the plugin's dependencies installed:

```bash
PYTHONPATH=$PWD:$PYTHONPATH python -m pytest tests
```

Each module has its own test file, `tests/test_<module>.py`. `tests/test_plugin.py` runs the plugin end to end, with Hermes's own `MemoryManager`, the real Infino engine for the local database, and a fake Infino Cloud.

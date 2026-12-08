# What the plugin keeps, and where

[Back to the README](../README.md)

## What it stores in Infino

The plugin keeps five tables.

**`memory`** holds the entries in Hermes's `MEMORY.md` and `USER.md`, including edits you make by hand, plus whatever the agent saves with `infino_remember`. A shared profile on a gateway keeps no `USER.md` entries.

**`memory_history`** holds the earlier versions of memories. Hermes keeps its memory files short: it patches entries as it learns, and consolidates several into one when the file fills up. When it does, the plugin keeps what it replaced:

- An entry Hermes patches or replaces is copied into `memory_history`, with `superseded_ms` (when it was replaced), `superseded_by` (what replaced it) and `prior_row_id` (the row it was). `memory` keeps the current entry only.
- So is an entry a batch removes when an entry the same batch adds carries it, which is how Hermes consolidates: at least three quarters of its words, and at least two, not counting common words such as "is" or "the", or "User". `superseded_by` names each added entry that carries it. A batch that removes one entry and adds another that doesn't carry it ("forget X, remember Y"), even about the same person, keeps no history of X: when in doubt, a removal deletes.
- A text replaced again by the same text is kept once, and every earlier version is kept for good. What a turn sees is decided at recall.
- `superseded_by` names a replacement only when it was written for the same chat. A group's note never shows in the team's history.
- Any other removal deletes, as before: a removal on its own (how the agent forgets when it is asked to), a removal approved with `/memory approve`, an entry deleted from the file by hand.

Forgetting is total. `infino_forget` deletes a memory and every earlier version of it, following `superseded_by` back through the history, on every machine's copy in the cloud. It also takes the entry out of `MEMORY.md` or `USER.md`, so it is not found again: only an entry with exactly that text, only from the file whose memories are in the scope asked for, and from `USER.md` also without the "About <name>: " its memories carry for this profile's people. A machine that still holds a memory a teammate forgot makes no history of it, and pushes back none of what a teammate forgot, even when the forget took every memory that machine had pushed. The exceptions are below: a forget made by an older version, and a database dropped and made again.

Each forget writes the ids of the rows it deletes, and nothing else of them, to a `forgotten` table in the same database, just before deleting them; a forget by match deletes the ids it wrote, not whatever matches by then. That is how a machine tells a teammate's forget of every row it pushed from a cloud table that was dropped and made again: after a drop it pushes its rows again, all but the ones in `forgotten`. While `forgotten` can't be made or read for a reason that may pass (a timeout, a server error), nothing is decided: forgets stay queued, and a machine that needs the record to tell a forget from a drop pushes nothing to that database until it can read it. These cases still push forgotten memories back:

- A forget made by a version older than this one writes nothing to `forgotten`, so a machine whose every pushed memory such a forget took pushes them back.
- `forgotten` lives in the same database as the rows. A database dropped and made again loses both, and every machine pushes all its rows again, forgotten ones included.
- Where the cloud refuses to create `forgotten` (a key that may not create tables), forgets still delete, without that record.

**`conversations`** logs every message of every session a person has with the agent, and who sent it. Tool calls and tool results have their own columns, kept whole (up to a million characters a cell, a bound only against a pathological value). A message stays in the log even after context compression or `/undo` removes it from the session. Secrets are masked, in what a person types as in what tools return, the same way as in `traces`. Scheduled jobs and subagents add no conversation rows; their model and tool calls are in `traces`.

**`traces`** records every model call (model, provider, tokens, time) and every tool call (name, arguments, result, status, time). Secrets are masked the same way Hermes masks them for any memory plugin.

**`skills`** holds the skills your agents share with `infino_publish_skill`. Once you sign in, every profile on the team can use them as read-only `infino:<name>` skills, from its next session (in a Hermes that is already running, a session started about 30 s plus two reads after the skill was published — up to about 70 s when reads take the full 20 s). They don't show in `hermes skills list`, which lists installed skills; ask the agent for one by its name. Only the profile's owner publishes: from their own sessions, and on a profile marked personal, from a direct message or a webhook route listed in `INFINO_OWNER_ROUTES`. A scheduled job publishes as the chat it was made in. One made where you weren't the one talking (an API server session, a gateway `/background` run, a Kanban worker, a message from another agent) can't publish. Group chat members, a shared profile's gateway users, hosted rooms and messages from other agents can't. Secrets are masked first. A shared skill's name can have only letters, digits, `-` and `_`, the only names Hermes loads a plugin's skills under. Set `INFINO_TEAM_SKILLS=off` to keep a profile to its own skills.

A turn and its traces share a `session_id` and a `turn_id`, so you can join them. Every row has a `row_id`. A `conversations` or `traces` row names the chat it came from in `chat`: a shared chat's key (`telegram:-5344589954`), or `private` for your own sessions and direct messages. In a shared chat, the Infino tools read only that chat's rows and the team's memory ([group chats](team-and-personal.md#group-chats)).

Teammates read each other's memories, so a memory names people ("Dana prefers…") instead of saying "the user". Recalled memories are marked as reference material, so the agent doesn't follow them as instructions.

## Where your data lives

An Infino database is just files. Each table is a set of Parquet files with keyword and vector indexes built in, and search and SQL read those files directly. On your machine, Infino's open source core engine runs inside Hermes and keeps the files on your disk. In Infino Cloud, your data lives on object storage, either Infino's or a bucket in your own AWS, Google Cloud or Azure account, and you can encrypt your bucket with a key you own (CMEK).

```mermaid
flowchart LR
  subgraph machine ["Your machine"]
    H[Hermes agent] --> P[hermes-infino]
    H --> T[Infino tools]
    P --> L[("Local database<br/>in your Hermes home")]
    T -->|"before you sign in"| L
  end
  subgraph cloud ["Infino Cloud"]
    S["Infino servers<br/>search, SQL"]
  end
  subgraph storage ["Object storage"]
    B[("Infino's bucket, or yours:<br/>S3, GCS or Azure")]
  end
  K["Your key, if you want one:<br/>AWS KMS, Cloud KMS<br/>or Azure Key Vault"]
  P -->|"sync and recall,<br/>after you sign in"| S
  T -->|"after you sign in"| S
  S -->|"Parquet files with<br/>keyword and vector indexes"| B
  K -.->|"encrypts your bucket"| B
```

| | Where the files are | How they're encrypted |
| --- | --- | --- |
| **Your machine** | `$HERMES_HOME/infino/`, readable only by your user. Every row lands here first. | However your disk is encrypted |
| **Infino Cloud** | Infino's object storage. Each database has its own prefix, and its server gets a short-lived credential for that prefix only. | AES-256 at rest, with keys the cloud provider manages. Server disk caches are encrypted too. |
| **Your own bucket** | An S3, Google Cloud Storage or Azure Blob Storage bucket in your account ([bring your own bucket](https://infino.ai/docs/cloud/bring-your-own-bucket)). Infino reaches it through an identity you grant and can revoke. | However your bucket is encrypted. With [customer-managed keys](https://infino.ai/docs/cloud/customer-managed-keys) (CMEK), it's a key you own in AWS KMS, Google Cloud KMS or Azure Key Vault. Revoke the key, and Infino can no longer read the data. |

Your own bucket and key are turned on per account. Create the team database in your bucket first (the bring-your-own-bucket guide shows how), then [sign in](account.md) and name it with `--team-database`. To keep your personal database in your bucket too, create it there and sign in with `--personal-database`.

Infino Cloud is SOC 2 Type II. The report is available on request at [infino.ai/talk](https://infino.ai/talk).

### How your machine and the cloud stay in sync

Without an account, nothing leaves your machine. Each memory is embedded locally with all-MiniLM-L6-v2, and recall uses keyword and vector search together. Until the model is ready, recall uses keyword search alone.

Once you sign in:

- Every row is written to your machine first. It reaches the cloud a few seconds later, and Hermes sends whatever is left before it exits, waiting up to about ten seconds for the cloud. Anything still left goes with the next sync.
- If the cloud is down, nothing is lost. The sync picks up where it stopped.
- A turn's messages are written as they happen, not when the turn ends: its prompt as it starts, each reply of the model and each tool's result as they come. A long turn, a review or a fix that runs for half an hour, is in the cloud while it runs, where another agent reads it. (A gateway, which serves several people's sessions, writes each turn whole.)
- A subagent Hermes starts gets its parent's tools but none of its conversation, only the brief the parent writes. With the parent's turn in `conversations` as it runs, the subagent's first message says which session started it and how to read it with the Infino tools, and the parent's rows are sent to the cloud as the subagent starts. The subagent's own messages are kept too, under its own session.
- When 700 rows or more of a table are waiting, as when you first sign in on a machine with history, they go up as one load job, the way SuperGrep sends a large index: the platform embeds them across its hosts at once, where appends would take them a batch at a time. Fewer rows go as appends, which land in under a second. A load goes on in the cloud even if Hermes stops waiting or exits, so the next sync waits for it to finish before sending any of its rows again; a load that fails, or is cancelled after an hour, sends nothing twice: the next sync sends its rows as appends, checking which ones the cloud already has. Where the cloud takes no load from your key, every row goes as appends.
- In the cloud, `memory` and its earlier versions in `memory_history`, and every shared skill's description and text in `skills`, are embedded (by the cloud, or by your machine: below), so they are found by meaning as well as by their words. Recall searches current memories and earlier versions both ways. `conversations` and `traces` are searched by keyword: set `INFINO_EMBED_TRANSCRIPTS=on` to have every message and tool result, and every call's arguments and result, embedded too. They are by far the largest tables, so that is the bulk of the embedding, and while they cannot be embedded, their rows wait on your machine. The setting counts when a table is made, by the first machine that syncs to it; a table keeps the kind it was made with.
- A long message or tool result is kept whole on your machine and goes to the cloud as chunks: rows that share the message's `row_id`, numbered by `chunk`, cut the way SuperGrep cuts a file for its index (markdown at its headings, other text in overlapping line windows), so each chunk is indexed (and, with `INFINO_EMBED_TRANSCRIPTS=on`, embedded) whole, and nothing past a length limit is dropped. The cut is made by the Infino client's `chunk` command (the client `INFINO_CLIENT` names); a client built before that command sends long text whole. A message's chunks go up together or not at all, and a table made before chunks existed takes them without a schema change, so a key that can write but not manage the database syncs as before.
- If the cloud refuses a row, it stays on your machine. `hermes infino status` counts such rows, names the file that lists them, and shows how far behind the cloud is in the sync.
- Forgetting a memory deletes it from the cloud too.
- Where your Infino account has embeddings turned on, the cloud embeds every row itself, so your machine no longer has to. Where it does not, as on a trial account, your machine embeds them with the same all-MiniLM-L6-v2 model it uses without an account: the first sync makes each cloud table with a `local_embedding` vector column, every row is embedded on your machine before it goes up, and recall embeds its question here too. Search in the cloud then works by meaning as well as by words. `hermes infino login` and `hermes infino sync` load the model before they sync, downloading it (about 90 MB) the first time; a Hermes session loads it in the background, and its end waits a few seconds for it. Until it is loaded, those rows wait on your machine and recall searches the cloud by keyword; `hermes infino status` counts the rows waiting and says whether the model is downloaded, and `sync` says why it could not load. Which way a table is embedded is fixed when it is made, for everyone who writes to it: `hermes infino status` shows which (`memory search`). Every machine that writes to such a table needs this version of the plugin or later: a row must carry its vector, so the cloud refuses an earlier version's rows, and that version keeps them on its own machine. Turn embeddings on before you first sign in if you want the cloud to embed.
- Recall reads from the cloud first. If the cloud is slow or can't be reached, recall searches your local machine.
- Recall shows every source's current memories first. Earlier versions fill only what is left, each marked with when it was superseded and what replaced it, so the agent can tell an old fact from the current one, and history never pushes a current memory out.

### Ranked recall (off unless you turn it on)

Set `INFINO_RANK_RECALL=on` to have the cloud rank what recall shows, instead of taking the search's top results. Each recall then sends the turn's message as the question with its searches of `memory` and `memory_history`, and the platform's triage pass grades a wider pool of each for it and returns the best. Current memories still come first.

The triage pass is a model. On every turn, it reads the text of each memory it grades, up to the deployment's pool. That covers team memory, and in your own sessions your personal memory. It includes team memories kept for other group chats, because what a chat may see is filtered after the search. Those rows are graded but never shown in that chat. Turn it on only if that is acceptable for your data.

When the ranking is not back in time, or the deployment does not offer it, recall uses the plain search.

### Upgrading and downgrading

The history lives in a table of its own, and `memory` keeps exactly the columns it had, so upgrading adds no column to any table a team already has. Where the cloud refuses to create `memory_history` (a key that may not create tables), the history stays on your machine and everything else syncs as before. After a refusal the plugin doesn't ask again until Hermes restarts, and recall reads this machine's history instead of searching the cloud's. A `memory_history` that exists but lacks a column a later version writes, which the key may not add, is still searched; only this machine's new history stays local.

A version older than this one does not know `memory_history` or `forgotten`. It neither reads nor deletes them, so downgrading loses nothing.

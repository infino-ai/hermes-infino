# Infino: Shared context for Hermes Fleets

`hermes-infino` is a [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that gives teams of agents a durable, shared context layer that scales. It captures, organizes, and retrieves all agent data together, including memory, conversations, traces and skills, with the appropriate access controls. Before each agent turn, the plugin gives the agent the context that matters for that turn, and the agent can search everything stored: the team's data in shared sessions and your personal data in your own sessions.

If you are not signed in to an Infino account, everything stays on your machine, in databases run by Infino's open source engine.

When you [sign in](#signing-in) to Infino, your agent data is synced with Infino Cloud, where collaboration and data automation are available. Work goes to a team database, and everyone who signs in to the same team database shares it, so every agent on the team can search what the others did. Personal memory, and any work you mark as personal, goes to a personal database of your own that is kept private.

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

**`conversations`** logs every message of every session a person has with the agent, and who sent it. Tool calls and tool results have their own columns, kept whole, and each tool result names the call it answers (`tool_call_id`) (up to a million characters a cell, a bound only against a pathological value). A message stays in the log even after context compression or `/undo` removes it from the session. Secrets are masked, in what a person types as in what tools return, the same way as in `traces`. Scheduled jobs and subagents add no conversation rows; their model and tool calls are in `traces`.

**`traces`** records every model call (model, provider, tokens, time) and every tool call (name, arguments, result, status, time). Secrets are masked the same way Hermes masks them for any memory plugin.

**`skills`** holds the skills your agents share with `infino_publish_skill`. Once you sign in, every profile on the team can use them as read-only `infino:<name>` skills, from its next session. They don't show in `hermes skills list`, which lists installed skills; ask the agent for one by its name. Only the profile's owner publishes: from their own sessions, and on a profile marked personal, from a direct message or a webhook route listed in `INFINO_OWNER_ROUTES`. A scheduled job publishes as the chat it was made in. One made where you weren't the one talking (an API server session, a gateway `/background` run, a Kanban worker, a message from another agent) can't publish. Group chat members, a shared profile's gateway users, hosted rooms and messages from other agents can't. Secrets are masked first. A shared skill's name can have only letters, digits, `-` and `_`, the only names Hermes loads a plugin's skills under. Set `INFINO_TEAM_SKILLS=off` to keep a profile to its own skills.

A turn and its traces share a `session_id` and a `turn_id`, so you can join them. Every row has a `row_id`.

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

Your own bucket and key are turned on per account. Create the team database in your bucket first (the bring-your-own-bucket guide shows how), then [sign in](#signing-in) and name it with `--team-database`. To keep your personal database in your bucket too, create it there and sign in with `--personal-database`.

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

## Install

You need:

- Hermes, installed with its installer: `curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash`. The plugin is tested on Hermes 0.22.6, 0.22.7 and 0.23.0.
- To share memory with a team: an Infino API key and the name of your team's database. Ask your Infino contact, or a teammate who has them. Without a key, everything works on your machine alone.

**1. Install the Infino tools.** They are two npm packages. The [Infino MCP server](https://github.com/infino-ai/infino-mcp), `@infino-ai/mcp-server`, is the tools the agent searches with. [SuperGrep](https://github.com/infino-ai/supergrep), `@infino-ai/code-context`, cuts long messages into chunks before they go to the cloud; without it they go whole. Both need Node.js 22.19 or newer. Hermes's installer puts one in `~/.hermes/tools/`.

```bash
export PATH="$(ls -d ~/.hermes/tools/node-*/bin | head -n 1):$PATH"
npm install --prefix ~/.hermes/infino-client @infino-ai/mcp-server@0.25.0 @infino-ai/code-context@0.6.0
```

This installs the server at `~/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js` and SuperGrep at `~/.hermes/infino-client/node_modules/@infino-ai/code-context/dist/cli.js`.

**2. Install the plugin.** Hermes installs its Python dependencies and makes it the memory provider.

```bash
hermes plugins install https://github.com/infino-ai/hermes-infino/tree/main/hermes_infino --enable --yes-deps
```

**3. Add the Infino tools**, with the two paths from step 1.

```bash
hermes config set mcp_servers.infino.command hermes
hermes config set mcp_servers.infino.args '["infino", "mcp"]'
hermes config set mcp_servers.infino.env.INFINO_TOOLS "$HOME/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js"
hermes config set mcp_servers.infino.env.INFINO_CLIENT "$HOME/.hermes/infino-client/node_modules/@infino-ai/code-context/dist/cli.js"
hermes config set mcp_servers.infino.connect_timeout 120
```

Hermes starts the tools inside its own environment, with the Node its installer keeps. To use another Node, set `INFINO_NODE` in the same `env` block.

**Upgrading from 0.5.** The tools used to be SuperGrep's own. Run the `npm install` of step 1 again and set `INFINO_TOOLS` as above; `INFINO_CLIENT` stays as it is. Until `INFINO_TOOLS` is set the tools don't start: `hermes infino status` says why, and so does Hermes's log (`~/.hermes/logs/mcp-stderr.log`). The tools' names changed with the move: see [The Infino tools](#the-infino-tools).

**4. Say who you are.** Teammates read each other's memories, and each memory names its author. The author is the profile's name unless you set one, so on a team where everyone uses the `default` profile, every memory is from "default". Set your name:

```bash
hermes config set INFINO_AUTHOR Dana
```

**5. Start `hermes`.** The first start downloads the embedding model in the background (about 90 MB, once). Until it's ready, recall uses keyword search.

## Signing in

`hermes infino login` creates a free account, on a platform that offers them, or joins your team with a key a teammate gives you. The default platform, `https://api.platform.infino.ws`, gives out no free accounts: sign in there with a key.

```bash
hermes infino login                                         # create a free account, where the platform offers them
hermes infino login --api-key-file KEY --team-database TEAM  # join a team with a key
hermes infino status                                        # how far behind the cloud is
hermes infino sync                                          # send what the cloud doesn't have yet
```

To use another Infino platform, such as staging, add `--url`:

```bash
hermes infino login --url https://api.platform.staging.infino.ai --api-key-file KEY --team-database TEAM --yes
```

- `login` shows what it will upload and asks before it creates or sends anything.
- Only a person at a terminal can agree to create an account.
- With a valid key, `--yes` agrees to the upload. The key is saved in `$HERMES_HOME/infino/credentials.json`, readable only by you. 
- A free account's key is given only once, so keep that file.
- To sign in again, save its `api_key` to a file first. Then remove `credentials.json` and run `hermes infino login` with `--api-key-file` and the saved key, `--team-database` and your team's database, and `--personal-database` and your personal database (or `--no-personal-database` if you have none), so your personal data stays in one database. Run `hermes infino login` while you're signed in and it prints that command.

If a URL, team database, personal database or key is set in the config block or `.env`, it takes precedence over a sign-in (see [Settings](#settings)). `login` uses the team and personal database set there. If one of those settings differs from what `login` would use, `login` stops before it creates or sends anything, and names the variable and where it's set. A personal database set to the team database counts as not set. A URL must start with `https://` or `http://`.

Once you're signed in, the plugin uploads what your machine has kept so far, then each new memory, conversation, trace and skill as it happens. Your machine keeps its own copy.

- `login` also creates your personal database and prints its name. Its name is the team's plus a random suffix, such as `hermes-team-personal-3f9a1c2e`, so it's never shared with anyone. If `INFINO_PERSONAL_DATABASE` or `--personal-database` names one, `login` uses that one instead, and creates it if it doesn't exist. 
- To use it from another machine, sign in there with `--personal-database` and that name. To keep personal data on this machine only, add `--no-personal-database`. Your personal database can't be the team database.
- If it can't be created, for example because your key may not create that database, you're still signed in, and personal data stays on your machine.
- To add one later without signing in again, run `hermes config set INFINO_PERSONAL_DATABASE <name>`, with a name that's yours alone. The next sync creates it, or uses it as it is if a database by that name already exists. A Hermes that's already running uses it after a restart.

A running Hermes picks up the sign-in within half a minute. The Infino tools switch to the cloud when Hermes restarts. Until then they search your machine's copy, which has everything too.

## Team memory and personal memory

A memory belongs to the team unless it's about one person. Nobody has to label it: the agent decides from what the memory says.

| Team memory | Personal memory |
| --- | --- |
| Decisions, conventions, fixes, who owns what, how things are set up | A person's preferences, credentials, schedule and private matters |
| Hermes's `MEMORY.md` | Hermes's `USER.md` |
| `infino_remember`, by default | `infino_remember`, when the agent marks it personal |

Personal memory lives in its own database. On your machine it's in `$HERMES_HOME/infino/personal`, and once you sign in it's in your personal database too. It never goes to the team database. When the agent saves a personal memory, `conversations` and `traces` record the tool call without the memory's text.

`conversations` keeps every message as it was written, including anything personal said in it. To keep a whole conversation out of the team database, [mark the work personal](#keeping-work-personal).

Personal memory belongs to the profile's owner. A shared profile on a gateway answers whoever writes to it, so it keeps no personal memory. On a profile that serves only you, such as your own bot, set `INFINO_PERSONAL_PROFILE=on`. Its chats can then keep your personal memory, and its conversations and traces stay personal too.

A scheduled job made in a gateway chat runs as that chat. It keeps no personal memory on a shared profile, and none on any profile if it was made in a group chat. Neither does a message another agent sends into your Bot Chat. A job made there gets no personal memory either, nor does any job made where you aren't the one talking and Hermes keeps no record of the chat: in an API server session (Open WebUI, a hosted room), a gateway `/background` run, or a Kanban worker. A job you make at the terminal, in the TUI or the Desktop, or with `hermes cron` is yours, and so is one made before this version.

## Keeping work personal

Conversations and traces go to the team database, so every agent can see what the others did. Some work is yours alone, such as a scheduled job that summarizes your email, or a profile for private errands. Mark it personal, and its conversations and traces go to your personal database instead, or stay on your machine if you don't have one.

| Setting | What becomes personal |
| --- | --- |
| `INFINO_PERSONAL_JOBS=email-digest,weekly-finances` | Every run of those scheduled jobs, named as `hermes cron list` shows them: every model call, tool call and subagent along the way, and the chat the output is delivered to |
| `INFINO_PERSONAL_PROFILE=on` | Every conversation and trace of the profile |

A subagent that Hermes runs as another profile keeps its traces personal on that profile, even for team work, since that profile can't tell whose work it is.

A chat becomes personal once a personal job's output is in its history, and stays personal from then on. The output gets there when the job uses `attach_to_session`, `cron.mirror_delivery` or a continuable thread, or posts to a group chat with `deliver: room:<id>`.

In a group chat, each member's turn runs on that member's own profile. List the job by its name on every member's profile, or once for the whole team through [Remote Config](#running-a-fleet): another profile sees only the job's name, never its id. If two of a profile's jobs share a name and either is listed, the output of both is personal. A member's turn is personal only when their profile lists the job and the turn still includes the job's post.

These settings don't change memory. A memory is still the team's unless it's about one person.

## Group chats

When Hermes is in a group chat through the gateway, memory belongs to that chat:

- What members ask the agent to remember is saved for that chat and credited to whoever said it. It never goes into anyone's personal memory.
- Recall in the group shows that chat's notes and the team's memory, never anyone's personal memory or other chats' notes.
- Recall anywhere else doesn't show that group's notes.
- Notes Hermes's background review saves after a group's turn stay with that chat, however long after the turn the review runs, and never go into anyone's personal memory. A note the reviews of several groups both saved shows in no chat's recall, and any of those chats can forget it. An entry you add to `MEMORY.md` or `USER.md` by hand is yours.
- Hermes keeps one `MEMORY.md` and one `USER.md` per profile and puts both in the prompt of every chat. So once Infino keeps a group's note for that chat, the plugin takes it out of `MEMORY.md`, and once it keeps what a group member asked to save about themselves, it takes that out of `USER.md`. The group still recalls both from Infino. An entry stays in its file when Infino keeps no copy of it for the chat (such as a member's fact Hermes's background review saved), when who wrote it can't be told, when several groups saved it, and when it was saved in a direct message (a `MEMORY.md` note there is the team's).

```mermaid
flowchart LR
  subgraph TD1 [Team database]
    TM[Team memory]
    OPS[Notes from the ops chat]
    SALES[Notes from the sales chat]
  end
  PM[(Dana's personal memory)]
  R1[Recall in the ops chat] --> TM
  R1 --> OPS
  R2[Recall in Dana's DM] --> TM
  R2 --> PM
```

Hermes tells the plugin which chat a message came from. Any chat that isn't a direct message counts as a group, including one whose type Hermes can't tell, and nobody writes to the owner's personal memory from a group. With Hermes's proposed channel memory ([#144822](https://github.com/NousResearch/hermes-agent/pull/144822)), its setting for each chat decides instead. A chat whose type Hermes can't tell may be your own direct message behind a relay. So asking for a personal memory there is refused instead of being saved for the chat, and a `USER.md` entry written there is kept nowhere.

**Webhooks.** A webhook route on Hermes's webhook platform (a GitHub event, an email, an alert) works like a group chat of its own. What the agent saves during one delivery is kept for that route and recalled in its later deliveries. It isn't recalled in other chats or routes, and never goes into anyone's personal memory, since a webhook's content comes from outside: asking for a personal memory there is refused. On a profile marked personal, list the routes whose events are your own business in `INFINO_OWNER_ROUTES`, such as `review-requested,my-alerts`. Their turns are then yours, with your personal memory, like a turn at the terminal.

**The Infino tools search the whole team database.** Recall keeps each chat's notes to that chat, but an agent can use the tools to read another chat's notes and conversations.

## The Infino tools

Hermes runs the [Infino MCP server](https://github.com/infino-ai/infino-mcp), started with `hermes infino mcp` from the `mcp_servers.infino` entry in `config.yaml`. Every tool's name starts with `infino_`, and none of them writes. Which ones there are depends on whether you're signed in:

- **Not signed in:** `infino_find`, `infino_read`, `infino_sql`, `infino_keyword_search`, `infino_semantic_search`, `infino_hybrid_search`, `infino_token_match`, `infino_exact_match`, `infino_count`, `infino_list_tables` and `infino_describe_table`, over the database on your machine. Memories are searched by meaning with `infino_hybrid_search` or `infino_semantic_search` on the `memory` table: a memory's vector is kept in a table of its own (`memory_vectors`), which the server pairs with `memory`. Only `memory` has vectors on your machine, so a search by meaning names it. `infino_read` gives a session's text back by its `session_id`. Rows the plugin writes while the server runs are read by the next call.
- **Signed in:** `infino_find` and the search, match, count, SQL and listing tools above, over your team's database in the cloud, and more on an account with Infino Cloud's agent tools ([below](#which-accounts-get-which-tools)). `memory`, `memory_history` and `skills` are searched by meaning where the account has embeddings; `conversations` and `traces` only if they were made with `INFINO_EMBED_TRANSCRIPTS=on`. The tools read only that database, whatever else your key can see.

In both modes:

- `infino_find` looks in every full-text column of a table: in `conversations`, a message's `content` and a tool's result (`tool_result`). Each match says which column held the words (`matched_in`).
- `infino_keyword_search`, `infino_token_match` and `infino_count` read one column. For `conversations` it is `content`, what was said, unless a call names `tool_result`: the launcher sets that. In the other tables the server picks the column when a call names none, so a call names it.
- `infino_hybrid_search` on a table without vectors ranks by keyword alone, and its result says so (`ranking: "keyword"`, and a `note`). `infino_semantic_search` is refused there.

The plugin tells the model which tables have vectors on this install, so it knows when a search by meaning is one, and what the text columns hold.

`infino_exact_match` needs a full-text indexed column: `content` and `tool_result` in `conversations`, `content` in `memory` and `memory_history`, `name` and `result` in `traces`, `description` and `content` in `skills`. Filter any other column, such as `author`, with `infino_sql`. A whole session is read back with `infino_sql` too:

```sql
SELECT seq, chunk, role, content, tool_name, tool_args, tool_result FROM conversations WHERE session_id = '<session id>' ORDER BY seq, chunk
```

### Which accounts get which tools

Signed in, the server asks Infino Cloud once, as it starts, whether the account has the agent tools on.

- **With the agent tools: 13 tools.** The nine base tools (`infino_keyword_search`, `infino_semantic_search`, `infino_hybrid_search`, `infino_token_match`, `infino_exact_match`, `infino_count`, `infino_sql`, `infino_list_tables` and `infino_describe_table`), and `infino_find`, `infino_join_keys`, `infino_describe_columns` and `infino_hydrate_status`. A table that has not been optimized since it was made has no card yet (Infino Cloud answers 404 for it), so `infino_join_keys` finds no keys for it and `infino_describe_columns` has only its schema to go by.
- **Without them:** the nine base tools and `infino_find`. What takes the agent tools is not offered: `infino_join_keys`, `infino_describe_columns` and `infino_hydrate_status`.

Either way `conversations` is the table a call reads when it names none, and the tools' descriptions are written from its columns. `infino_read` is listed only where the server finds a table that holds documents, and none of the plugin's tables does in the cloud; on an account without the agent tools the server does not look at the other tables, so it may be listed there and still has nothing to read. A session is read with the `infino_sql` statement above.

The agent tools are a setting of your account on Infino Cloud, and Infino turns it on. New Infino Cloud accounts have it on by default as of December 2026; for an older account, ask Infino.

The server is started with `INFINO_MCP_TABLE=conversations` (the table a call reads when it names none), `INFINO_MCP_TEXT_COLUMN=content` (the column a search or count of it reads when it names none), `INFINO_MCP_READ_ONLY=1`, and, signed in, `INFINO_MCP_SCOPE=database`. The launcher sets these itself, after everything else in the environment, so a setting in the `env` block can't widen them. The server's other settings, such as `INFINO_MCP_ASK`, can be added to the block.

The local database is written by the plugin with one release of the Infino engine and read by the server with a later one. The server only reads it. The server embeds a question for a search by meaning with the same model the plugin uses (all-MiniLM-L6-v2), on this machine's database and on a cloud table this machine embeds for. Its files are kept in `~/.hermes/cache/infino/embedding-model`, linked to the copy the plugin downloaded, so the server downloads nothing, and it starts loading the model as it starts wherever it will embed: on this machine's database, and on an account whose cloud tables this machine embeds for. On an account the cloud embeds for, the server never loads or downloads the model.

The Infino tools search the team database. Your personal data is searched with `infino_personal_search`, a tool of the plugin's own: keyword search over your personal memory, conversations and traces. The agent has it in your own sessions, and on a profile marked personal, but never in a group chat or on a shared profile. Once a session uses it, that session's conversation and traces stay personal. A memory the session saves still follows the memory rule: it's the team's unless it's about one person.

The API key reaches the server through its environment, never its command line. Hermes doesn't pass an MCP server's instructions to the model, so the plugin puts them in the system prompt, followed by its own note on the tables' columns and vectors.

Hermes's tool search, on by default, shows the model only the name and first sentence of each MCP tool until the model asks for more. To give the model the Infino tools' full descriptions up front, turn it off:

```bash
hermes config set tools.tool_search.enabled off
```

## Running a fleet

You don't need to run `login` on every machine. Put the team's settings in the `env` block of the Infino tools' entry in `config.yaml`, and the plugin and its tools both read them from there:

```yaml
memory:
  provider: infino
mcp_servers:
  infino:
    command: hermes
    args: [infino, mcp]
    env:
      INFINO_TOOLS: /home/agent/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js
      INFINO_CLIENT: /home/agent/.hermes/infino-client/node_modules/@infino-ai/code-context/dist/cli.js
      INFINO_FLEET_TEAM_DATABASE: support-team
      INFINO_FLEET_API_KEY: ${INFINO_API_KEY}    # a reference; the key itself is in the profile's .env
    connect_timeout: 120
```

In this block, write the key, team database and URL as `INFINO_FLEET_API_KEY`, `INFINO_FLEET_TEAM_DATABASE` and `INFINO_FLEET_URL`. Hermes starts the Infino tools with the block as their environment, and the tools then load the profile's `.env` over it, as every `hermes` command does. Nothing writes these names into `.env`, so the plugin and its tools both use the block's values, whatever else `.env` holds, with a config file or with Remote Config.

With Hermes's [Remote Config](https://github.com/NousResearch/hermes-agent/pull/122509) (Hermes 0.22.6 and later, turned on with `HERMES_CONFIG_BACKEND=remote`), these settings come from the config service instead of a file. An administrator sets the team database once, and every agent on the team starts with it. Remote Config won't store a key written out in full, so keep `INFINO_FLEET_API_KEY` as a `${INFINO_API_KEY}` reference and put the key in each profile's `.env`. `hermes infino status` shows where the settings came from.

Write every value in the `env` block as text. YAML reads a bare `on`, `off`, `yes`, `no`, `true` or `false` as a boolean, and reads numbers and lists as numbers and lists. Hermes passes them to the Infino tools as they are, and the tools won't start. So quote them, as in `INFINO_PERSONAL_PROFILE: "on"`, and write jobs as one string, as in `INFINO_PERSONAL_JOBS: "email-digest,weekly-finances"`. The plugin's log names any value that isn't text. `hermes config set` stores these values as booleans, numbers and lists too, so edit `config.yaml` instead, or put the setting in `.env`, for example with `hermes config set INFINO_PERSONAL_PROFILE on`.

A profile set up this way uses the personal database from its `login` only while its key is the one it signed in with. With another key, it has no personal database unless you name one with `INFINO_PERSONAL_DATABASE`. Without one, its personal memory and personal work stay on that machine.

## Smaller requests in long sessions

Hermes sends every model request with the session's whole history, so an agent that reads files and runs commands for many steps sends every earlier result again on each step, and near the model's context limit Hermes has a model summarize the history. The plugin already writes every message and tool result to `conversations` as it happens, so it is also the profile's context engine: it sends what Infino ranks as relevant to the agent's current step in place of that history, and never summarizes. It is on by default: when the plugin loads in a profile that has chosen no context engine, it sets

```yaml
context:
  engine: infino
```

in the profile's `config.yaml`, and Hermes uses it from the next session on.

Once a request passes about 240,000 characters, every request asks Infino for the agent's current step (its last message and the calls in it) and carries what Infino returns. The question is one SQL statement: a `hybrid_search` over `conversations`, filtered to this session's tool results in the same statement, so it ranks only this session's rows, graded for the step by the platform's triage pass (the same ranked search as `INFINO_RANK_RECALL`). Then, in that request only:

- Each earlier tool result Infino returned rows for is replaced by those rows, next to the call that produced it: for a long result, the chunks Infino ranked, in their order in the result. Best first, while the request stays within about 240,000 characters.
- Every other earlier result Infino holds is replaced by a line naming the call and the `infino_sql` query that reads its output back.
- The current step's results (the ones the agent hasn't seen yet), results under 2,000 characters, and results Infino doesn't hold yet stay as they are.

Each tool result is stored with the id of the call it answers (`tool_call_id`), which is how Infino's rows go back next to their calls. Nothing stays for being recent. Hermes's saved history isn't changed. Each search waits at most 5 seconds; one that fails or times out leaves the request as Hermes built it. On a deployment without the triage pass, the search's own order is used. A profile that isn't signed in searches nothing, and its requests go as Hermes built them.

If a session still nears the model's context limit, the engine compacts it with no model call: it makes the same replacement in the saved history, with what Infino returns for the current step, and if that isn't enough, leaves the oldest steps in Infino too, with a line on the last ask saying where they are. The system prompt, the last ask and the current step always stay. When Hermes moves a compacted session to a new id, the search still finds the results from before. The `compression` settings in `config.yaml` configure only Hermes's built-in engine and don't reach this one. To keep Hermes's built-in engine, set `context.engine: compressor`.

## Settings

Each setting comes from the first of these that has it:

1. the `env` block of `mcp_servers.infino` in the profile's config (a file or Remote Config)
2. the profile's own environment (`.env`). On a gateway that serves several profiles, or the desktop app serving another profile, each profile reads only its own `.env`, never that of the profile Hermes was started with.
3. the sign-in saved by `hermes infino login`

The key, team database and URL, under their `INFINO_FLEET_` names in the block, come first for the plugin and for the Infino tools alike, so both always use the same team, whatever `.env` says. Under their usual names in the block, the tools read them from `config.yaml` themselves. With Remote Config they can't: if `.env` sets the same name, the tools use the `.env` value while the plugin uses the block's. A `${VAR}` reference to a variable that isn't set counts as not set.

The sign-in's URL and personal database go with its key. They apply only when the key in use is the sign-in's, so another key, from the config block or `.env`, never goes to the sign-in's platform or writes to its personal database.

| Variable | What it is |
| --- | --- |
| `INFINO_API_KEY` | The Infino API key for this person or bot |
| `INFINO_TEAM_DATABASE` | The team's database |
| `INFINO_PERSONAL_DATABASE` | Your own database. `login` creates one. Leave it unset for bots and shared profiles. If it names the team database, it counts as not set. |
| `INFINO_AUTHOR` | Who this profile's messages and memories are from, when Hermes doesn't say (default: the profile's name, on every surface, never the machine's user id). In a chat, the sender is the author. |
| `INFINO_MCP_SERVER` | The Infino tools' name under `mcp_servers` (default `infino`). Environment only, since it names the config block. |
| `INFINO_TOOLS` | The path to the Infino MCP server's `dist/index.js`. Set it in the `env` block; the tools don't start without it. |
| `INFINO_CLIENT` | The path to SuperGrep's `dist/cli.js`, which cuts long messages into chunks for the cloud. Without it they go whole. |
| `INFINO_NODE` | The Node that runs both (default: the one Hermes's installer keeps). |
| `INFINO_URL` | The Infino Cloud URL (default `https://api.platform.infino.ws`) |
| `INFINO_TEAM_SKILLS` | `off` stops this profile loading the skills teammates publish (default on) |
| `INFINO_PERSONAL_PROFILE` | `on` keeps this profile's conversations and traces out of the team database, and lets its gateway chats keep personal memory (default off). Any value other than `off`, `false`, `no` or `0` counts as `on`. |
| `INFINO_PERSONAL_JOBS` | Scheduled jobs (names or ids, comma-separated) whose runs, and the chats their output is delivered to, stay out of the team database. On a profile other than the job's own, name the job, not its id. |
| `INFINO_OWNER_ROUTES` | On a profile marked personal, the webhook routes (comma-separated) whose events are your own: their turns read and write your personal memory. Ignored on a shared profile. |
| `INFINO_FLEET_API_KEY`, `INFINO_FLEET_TEAM_DATABASE`, `INFINO_FLEET_URL` | The key, team database and URL, written in the `env` block (see [Running a fleet](#running-a-fleet)). They come before every other setting of the same kind. |

## Development

From a Hermes checkout, with its environment activated (`source ./activate`) and pytest and the plugin's dependencies installed:

```bash
PYTHONPATH=$PWD:$PYTHONPATH python -m pytest tests
```

Each module has its own test file, `tests/test_<module>.py`. `tests/test_plugin.py` runs the plugin end to end, with Hermes's own `MemoryManager`, the real Infino engine for the local database, and a fake Infino Cloud.

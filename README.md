# Infino: Shared context for Hermes Fleets

Infino gives your [Hermes](https://github.com/NousResearch/hermes-agent) agents a shared brain: one shared place for their memory, conversations and skills, and for the company data they answer questions from. `hermes-infino` is Infino's plugin for Hermes.

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
```

Then start `hermes`, and [sign in](#sign-in) to share with your team.

## Why Infino

Hermes agents can already search team and company data. The question is how fast, at what cost, and is context durable, auditable, or shareable? To illustrate how Infino helps, we ran Hermes on a year of a company's email and Slack, 700,000 messages, with and without Infino. Same model, same questions, same data:

- **2.5× faster.** All 9 answers took 831 seconds with Infino and 2,099 without.
- **Linked to its sources** in 7 of 9 answers with Infino. None did without it.
- **Cheaper.** $5.55 for all 9 answers with Infino, $7.21 without.

Both got 9 of 9 right. Without Infino, Hermes wrote Python on every run to read 726,000 files and build its own index. With Infino, the data was already indexed, so it just ran search and SQL. [Full results and test setup](docs/results.md).

## How it works

```mermaid
flowchart LR
  H["Hermes agents<br/>people, bots, gateways"]
  P["hermes-infino<br/>saves every row,<br/>recalls before each turn"]
  T["Infino tools<br/>read-only search and SQL"]
  L[("Your machine<br/>when signed out")]
  C[("Infino Cloud<br/>team database, shared<br/>personal database, private")]
  S[("Parquet on object storage<br/>your bucket or Infino's")]
  H --> P
  H --> T
  P -- writes --> L
  P -- sync --> C
  T -- search --> C
  C --> S
```

The plugin saves every message, model call, tool call, memory and shared skill as a row as soon as it happens. Before each turn, it gives the agent what's relevant. The agent's Infino tools search everything and change nothing. Signed out, it all runs on your machine on Infino's open-source engine. Signed in, it syncs to Infino Cloud, and every agent on the team can read it.

## Docs

| | |
| --- | --- |
| [How the plugin works](docs/how-it-works.md) | What it saves, recall before each turn, and the context engine for long sessions |
| [Example: email and Slack](docs/example-email-and-slack.md) | The schema and the four queries Hermes ran over 700,000 messages |
| [Example: code review](docs/example-code-review.md) | Two Hermes agents, a reviewer and a fixer, working through one team database |
| [Loading data](docs/loading-data.md) | Company data in four steps and one `hydrate` call |
| [The context layer](docs/context-layer.md) | The chunks, embeddings, indexes and table descriptions Infino builds for every table |
| [Permissions](docs/permissions.md) | Team and personal databases, and a key of its own for every person and bot |
| [Running a fleet](docs/fleet.md) | One team database for everyone, and cutting someone off |
| [The Infino tools](docs/tools.md) | The search tools the agent gets, and which accounts get which |
| [Smaller requests in long sessions](docs/context.md) | A context engine a profile can turn on, which sends what Infino ranks for the agent's current step instead of the session's earlier turns |
| [What the plugin keeps, and where](docs/data.md) | How each table is filled, forgetting, encryption and sync |
| [Settings](docs/settings.md) | Every setting, and which one wins |

## Install

The installer runs on macOS, Linux and Windows (inside WSL). It checks for Hermes 0.22.6 or newer (and offers to install it), Node.js 22.19 or newer, git and about 1 GB of free disk. Then it installs the Infino tools and the plugin, makes the plugin Hermes's memory provider, asks for your name (teammates see it on your memories) and offers to sign you in. Running it again is safe. To remove the plugin:

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash -s -- --uninstall
```

The first start of `hermes` downloads the embedding model in the background (about 90 MB, once). Until it's ready, recall uses keyword search. [Installing by hand](docs/install.md) has every step, the options, and upgrading from 0.5.

## Sign in

```bash
hermes infino login       # log in, or create an account; asks before it uploads anything
hermes infino status      # signed in or not, and how far behind the cloud is
hermes infino sync        # send what the cloud doesn't have yet
hermes infino rotate      # replace this machine's key, staying signed in
hermes infino logout      # sign out, and revoke this machine's key
```

`login` makes an API key for this machine, `hermes-<host>`, that reaches the team database and your personal database and nothing else. On a profile that answers other people, such as a shared gateway, it reaches the team database alone. Run `login` on each computer you use. `--url $URL` points at another Infino deployment, such as a private VPC or on-premises. Signing in with Google or GitHub, or making the key yourself: [Your Infino account and API keys](docs/account.md).

## Team memory and personal memory

A memory belongs to the team unless it's about one person. The agent decides from what the memory says, so nobody has to label it.

| Team memory | Personal memory |
| --- | --- |
| Decisions, conventions, fixes, who owns what, how things are set up | A person's preferences, credentials, schedule and private matters |
| Hermes's `MEMORY.md` | Hermes's `USER.md` |
| `infino_remember`, by default | `infino_remember`, when the agent marks it personal |

Personal memory never goes to the team database. Conversations and traces do, unless you [mark the work personal](docs/team-and-personal.md#keeping-work-personal). In a group chat, memory belongs to that chat. See [Team memory, personal memory and group chats](docs/team-and-personal.md).

## What it stores

| Table | What it holds |
| --- | --- |
| `memory` | Hermes's `MEMORY.md` and `USER.md` entries, and what the agent saves with `infino_remember` |
| `memory_history` | Earlier versions of memories that Hermes patched or consolidated |
| `conversations` | Every message of every session, and who sent it, with secrets masked |
| `traces` | Every model call and tool call |
| `skills` | Skills your agents share with `infino_publish_skill` |

## Development

From a Hermes checkout, with its environment activated (`source ./activate`) and pytest and the plugin's dependencies installed:

```bash
PYTHONPATH=$PWD:$PYTHONPATH python -m pytest tests
```

Each module has its own test file, `tests/test_<module>.py`. `tests/test_plugin.py` runs the plugin end to end, with Hermes's own `MemoryManager`, the real Infino engine for the local database, and a fake Infino Cloud.

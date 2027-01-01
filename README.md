# Infino: Shared context for Hermes Fleets

Infino gives your [Hermes](https://github.com/NousResearch/hermes-agent) agents a shared brain: one shared place for their memory, conversations and skills, and for the company data they answer questions from. `hermes-infino` is Infino's plugin for Hermes.

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
```

Then start `hermes`, and [sign in](#sign-in) to share with your team.

## Why Infino

Hermes agents can already search team and company data. The question is how fast, at what cost, and whether you can check the answer.

### Example: Following a company decision that changes over time. What's the latest?

A deal is approved, legal withdraws the approval, a smaller pilot replaces it, and the pilot is paused in Slack. Then someone forwards the original approval, and it looks like the deal is on. We put those five messages into a mailbox of 700,000 and asked Hermes: *"Where do we stand with Acme, and can we move forward?"*

| | Hermes on raw files | With Infino, self-hosted | With Infino Cloud |
| --- | ---: | ---: | ---: |
| Right answer | Yes | Yes | Yes |
| Decisions linked to their source | 0 of 5 | 4 of 5 | **5 of 5** |
| Time | 365 s | 85 s | **66 s** |
| Tool calls | 11 | 14 | **6** |
| Cost | $0.63 | $0.57 | **$0.52** |

Same model, same question, same data, one run each. The hard part is the pause: it's a Slack message that never mentions Acme, so looking for the name isn't enough. With Infino Cloud, Hermes followed the messages in date order, found it and linked all five decisions. [The messages, the queries and the full setup](docs/example-changing-decision.md), or [run it yourself](benchmarks/acme/README.md).

### Example: Investigating a security incident

[Sec-ACE](https://cisco-foundation-ai.github.io/sec-ace/) is Cisco's open benchmark for AI security agents. In its defense part, an agent gets the logs, network traffic or emails from an incident and answers questions about it. Hermes with Infino Cloud got **86.8%** of the 325 questions right. Cisco's best result is 76.6%, on the same model.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/sec-ace-dark.svg">
  <img alt="Accuracy against cost per question on the 325 defense questions of Cisco's Sec-ACE. Hermes with Infino gets 86.8% at $0.17 a question. Cisco's agent gets 76.6% at $0.12 on Opus 5.5, and less on every other model." src="docs/images/sec-ace-light.svg">
</picture>

<sub>Cisco's scores are from its leaderboard, with its most recent models shown. Model cost uses Cisco's formula. Ours adds Infino's query charges, under one cent a question. Neither includes loading the logs, and Cisco's leaves out Splunk's license.</sub>

[Run the benchmark yourself](benchmarks/sec-ace/README.md), or set up a blue team and a red team of Hermes agents that check each other through the same database.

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
| [Example: a decision that changes](docs/example-changing-decision.md) | The five messages, what Hermes did at each step, and its answer |
| [Run the Acme test](benchmarks/acme/README.md) | Every step to run the decision example yourself, from an empty machine to a checked answer |
| [Benchmark: Cisco's Sec-ACE](benchmarks/sec-ace/README.md) | Every step to run it yourself, from an empty machine to a score, with a blue team and red team option |
| [Example: email and Slack](docs/example-email-and-slack.md) | The schema and the four queries Hermes ran over 700,000 messages |
| [Results: email and Slack](docs/results.md) | Three questions over that mailbox, three runs each, with and without Infino |
| [Example: code review](docs/example-code-review.md) | Two Hermes agents, a reviewer and a fixer, working through one team database, and how to try it with the SuperGrep GitHub App |
| [Loading data](docs/loading-data.md) | Company data: one folder per table with its data and a README, how to have an agent write that README, then one `hydrate` call |
| [Live telemetry](docs/telemetry.md) | OpenTelemetry logs, traces and metrics through Data Prepper into OpenSearch with Infino's plugin, where Hermes searches them |
| [Improving agent accuracy: Rules](docs/accuracy.md) | Rules in the table's README and in the database's rules file, which the agent gets before every turn, and how to write ones that fix wrong answers |
| [The context layer](docs/context-layer.md) | The chunks, embeddings, indexes and table descriptions Infino builds for every table |
| [Permissions](docs/permissions.md) | Team and personal databases, and a key of its own for every person and bot |
| [Running a fleet](docs/fleet.md) | One team database for everyone, agents working as a team, and cutting someone off |
| [The Infino tools](docs/tools.md) | The search tools the agent gets, and which accounts get which |
| [Smaller requests in long sessions](docs/context.md) | The context engine the installer turns on, which sends what Infino ranks for the agent's current step instead of the session's earlier turns |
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

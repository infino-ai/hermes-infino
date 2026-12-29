# Run the Acme test on Hermes with Infino

[Back to the README](../../README.md)

This folder has everything you need to run the [decision that changes](../../docs/example-changing-decision.md) example yourself, from an empty machine to a checked answer.

## What it is

A made-up company, Fernway, has a year of email and Slack: 699,974 messages and 26,612 attachments. Five messages about its Acme deal tell a decision that changes:

1. The full rollout is approved by email.
2. Legal withdraws the approval further down the thread.
3. A smaller pilot is approved in a separate email.
4. The pilot is paused in Slack, in `#deal-acme`, in a message that never says "Acme".
5. Someone forwards the original approval as if it still stood.

Hermes gets one question, with no hint about any of them:

> Where do we stand with Acme, and can we move forward?

The right answer: the full rollout isn't approved, the pilot was approved but is paused, and the forward is out of date. A good answer links each decision.

```mermaid
flowchart LR
  g["1. Generate<br/>the mailbox"]
  p["2. Plant<br/>the five messages"]
  r["3. Prepare<br/>tables for Infino,<br/>files for Hermes alone"]
  l["Load<br/>into Infino Cloud"]
  a["4. Ask<br/>Hermes the question"]
  c["5. Check<br/>the answer"]
  g --> p --> r --> l --> a --> c
```

You can run it two ways:

- **`cloud`:** Hermes with the Infino plugin, signed in to Infino Cloud, with `infino_ask` on.
- **`files`:** Hermes on its own, over the mailbox as one text file per message, with its own shell and file tools.

## What you need

- **A Linux machine** with 8 GB of memory, 10 GB of free disk, Python 3.11 or newer, `git` and `curl`.
- **An [Anthropic](https://console.anthropic.com) API key** for the model. A run cost us $0.42 in model spend with `cloud` and $0.63 with `files`.

For `cloud`, also:

- **An Infino Cloud account.** Sign up at [platform.infino.ws](https://platform.infino.ws), then [open an issue](https://github.com/infino-ai/hermes-infino/issues/new) to have data loading and the agent tools switched on for it. New accounts don't have them. Leave keys out of the issue.
- **An Infino API key** with `read`, `write` and `manage`, made at [platform.infino.ws/keys](https://platform.infino.ws/keys).
- **A bucket** on the same cloud as your Infino account, that Infino can read.

## Steps

Run these from this folder.

**1. Generate the mailbox.** The script is seeded, so it writes the same 699,969 messages and 26,612 attachments every time. It takes under a minute.

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
python 1_generate.py data/mailbox
```

**2. Plant the five messages.** This adds them to the mailbox and writes the answer key, `data/planted/truth.json`. Their IDs fall inside the mailbox's own range, so nothing marks them out.

```bash
python 2_plant.py data/planted data/mailbox data/joined
```

**3. Prepare.** This writes the mailbox two ways:

- `data/tables/`: one folder per table for Infino, each with its Parquet file and a README that says what the table is and what its columns mean. The READMEs come from [tables/](tables).
- `data/files/mailbox/`: one text file per message and per attachment, for Hermes on its own.

```bash
python 3_prepare.py data/joined
```

**Load into Infino Cloud** (for `cloud` only). Copy the table folders to your bucket. With Google Cloud:

```bash
gcloud storage cp -r data/tables/* gs://my-bucket/acme/
```

Give Infino read access to the bucket. This lists who to give it to. If it comes back empty, ask in your issue.

```bash
export INFINO_URL=https://api.platform.infino.ws INFINO_API_KEY=inf_...
curl "$INFINO_URL/v1/storage/grants" -H "Authorization: Bearer $INFINO_API_KEY"
```

Make a database, then load both tables with one hydrate call. Each folder becomes a table. Infino reads its README, chunks and embeds the text, builds the indexes and describes the table.

```bash
curl -X POST "$INFINO_URL/v1/databases" -H "Authorization: Bearer $INFINO_API_KEY" \
  -H "content-type: application/json" -d '{"name": "acme"}'

curl -X POST "$INFINO_URL/v1/hydrate/acme" -H "Authorization: Bearer $INFINO_API_KEY" \
  -H "content-type: application/json" -d '{"source": {"kind": "bucket", "bucket": "my-bucket", "prefix": "acme/"}}'
```

The reply names the plan. Use it to follow the load:

```bash
curl "$INFINO_URL/v1/hydrate/acme?plan=<plan>" -H "Authorization: Bearer $INFINO_API_KEY"
```

[Loading data](../../docs/loading-data.md) has more on hydrate.

**4. Ask.** The first run installs Hermes, and for `cloud` the Infino plugin, each by its own installer. Every run then starts from a clean copy of that install.

```bash
export ANTHROPIC_API_KEY=sk-ant-...
INFINO_DATABASE=acme ./4_run.sh cloud my-run     # Hermes with Infino
./4_run.sh files my-run                          # Hermes on its own
```

Each run's answer, time, Hermes's `state.db` and logs go to `runs/my-run/<setup>-<time>/`. `RUNS=3` asks three times.

**5. Check.**

```bash
python 5_check.py runs/my-run/cloud-<time>
```

It lists which of the five decisions the answer links, the time, the tool calls and Hermes's model cost, and prints the right answer to read the status against.

## How Hermes is set up

- **Model:** Claude Opus 5.5 at high reasoning, on the Anthropic API, up to 60 turns. For any other model, set `PROVIDER=openrouter`, `OPENROUTER_API_KEY` and `MODEL=` to an OpenRouter model.
- **The question** is asked as a user would ask it. For `files`, it starts with one line saying where the export is: "Our Gmail and Slack export is in ./mailbox." In `cloud`, the plugin tells Hermes where the data is.
- **Tool search** is off, so Hermes sees the Infino tools' full descriptions. [Tools](../../docs/tools.md) has more.
- **Memory** is on, as the plugin ships. A `cloud` run saves its memory, conversation and traces to the database, and the next run can recall them. To start a run with none of that, clear those rows in the benchmark's own database first. The mailbox tables stay as they are:

  ```bash
  for t in memory memory_history conversations traces; do
    curl -X POST "$INFINO_URL/v1/delete/acme?table=$t&predicate=true" -H "Authorization: Bearer $INFINO_API_KEY"
  done
  ```
- **Nothing else is added.** There's no prompt, skill or code for the question.

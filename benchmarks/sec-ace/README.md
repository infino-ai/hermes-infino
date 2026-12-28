# Run Cisco's Sec-ACE benchmark on Hermes with Infino

[Back to the README](../../README.md)

This folder has everything you need to run the benchmark yourself, from an empty machine to a score.

## What it is

[Sec-ACE](https://cisco-foundation-ai.github.io/sec-ace/) is Cisco's open benchmark for AI security agents. This runs its **defense** part: 325 scored questions about real and simulated attacks. The agent gets the logs, network traffic or emails from an incident, and has to work out what happened. For example: *"What is the likely IPv4 address of someone from the Po1s0n1vy group scanning imreallynotbatman.com for web application vulnerabilities?"*

| Part | Questions | What the agent gets |
| --- | ---: | --- |
| Splunk | 136 | Three companies' logs, from Splunk's Boss of the SOC exercise |
| Threat hunting | 98 | Windows logs from one attack technique at a time |
| Multi-stage attack | 31 | Windows logs from longer attacks |
| Network | 30 | Network traffic records |
| Phishing | 30 | A company mailbox |

- **[Hermes](https://hermes-agent.nousresearch.com)** is the agent. It decides what to look for, reads the results and answers.
- **[Infino](https://infino.ai)** holds the logs and gives Hermes the tools to search them.
- **Cisco's own grader** scores the answers.

```mermaid
flowchart LR
  d["1. Download<br/>logs, questions<br/>and Cisco's grader"]
  p["2. Prepare<br/>logs become<br/>Parquet tables"]
  l["3. Load<br/>into Infino Cloud"]
  r["4. Run<br/>one Hermes agent<br/>per question"]
  g["5. Grade<br/>with Cisco's grader"]
  d --> p --> l --> r --> g
```

## What you need

- **A Linux machine** with 16 GB of memory, 60 GB of free disk, Docker, Python 3.11 or newer, `git`, `curl` and `zstd`.
- **An Infino Cloud account.** Sign up at [platform.infino.ws](https://platform.infino.ws), then [open an issue](https://github.com/infino-ai/hermes-infino/issues/new) to have data loading and the agent tools switched on for it. New accounts don't have them. Leave keys out of the issue.
- **An Infino API key** with `read`, `write` and `manage`, made at [platform.infino.ws/keys](https://platform.infino.ws/keys).
- **A bucket** on the same cloud as your Infino account, that Infino can read.
- **An [OpenRouter](https://openrouter.ai) key** for the model. A full run took us about $0.17 a question, or $55.

## Steps

Run these from this folder.

**1. Download.** About 10 GB. It fetches Cisco's data and grader, and Splunk's logs.

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
./1_download.sh
```

**2. Prepare.** Turns every log into a Parquet table, and splits the benchmark into `questions.json`, which the agent sees, and `key.json`, which only the grader reads. Splunk isn't needed: the script reads its files directly and checks the event counts against Splunk's own.

```bash
python 2_prepare.py
```

**3. Load.** Put a README beside each table's data. It says what the table is and gives the rules for reading it.

```bash
for t in data/tables/sec_ace_splunk/*/; do cp context/splunk.md "$t/README.md"; done
for t in data/tables/sec_ace_investigations/*/; do cp context/investigations.md "$t/README.md"; done
```

Copy it all to your bucket, and give Infino read access. With Google Cloud:

```bash
gcloud storage cp -r data/tables gs://my-bucket/sec-ace/
export INFINO_URL=https://api.platform.infino.ws INFINO_API_KEY=inf_...
curl "$INFINO_URL/v1/storage/grants" -H "Authorization: Bearer $INFINO_API_KEY"   # who to give read access to
```

Then make one hydrate call per table. Infino reads the README, chunks and embeds the text that needs it, builds the indexes and describes the table.

```bash
call() { curl -sS -X POST "$INFINO_URL$1" -H "Authorization: Bearer $INFINO_API_KEY" -H "content-type: application/json" -d "$2"; echo; }

for db in sec_ace_splunk sec_ace_investigations; do
  call /v1/databases "{\"name\": \"$db\"}"
  for t in $(ls data/tables/$db); do
    call /v1/hydrate/$db "{\"table\": \"$t\", \"source\": {\"kind\": \"bucket\", \"bucket\": \"my-bucket\", \"prefix\": \"sec-ace/tables/$db/$t/\"}}"
  done
done
```

A table is ready once its description comes back:

```bash
curl "$INFINO_URL/v1/table_card/sec_ace_splunk?table=botsv1_sysmon&tier=enriched" -H "Authorization: Bearer $INFINO_API_KEY"
```

If `grants` comes back empty, ask for the identities in your issue. [Loading data](../../docs/loading-data.md) has more on hydrate.

**4. Run.** Build the agent's image once, then ask the questions, four at a time.

```bash
docker build -t sec-ace-hermes agent
export OPENROUTER_API_KEY=sk-or-...
python 4_run.py my-run --only botsv1-q101     # try one first
python 4_run.py my-run                        # then all of them
```

If it stops, run the same command again and it carries on.

**5. Grade.**

```bash
python 5_grade.py my-run
python 5_grade.py my-run --missed     # also list the wrong answers
```

## How the agent is set up

- **Model:** Claude Opus 5.5 at high reasoning, up to 30 turns and 20 minutes a question. `--model` takes any other OpenRouter model, such as `deepseek/deepseek-v4.1-flash-1214`.
- **The question** is Cisco's wording. The one change is where the logs are: in Infino, instead of in Splunk or a file.
- **No looking things up.** The agent has no web tools, and its container can only find the model and Infino. The answers never go into the container or into Infino.
- **Notes about the data.** Each database has a page that says how to read its logs, the way a security team would document its own. Infino reads it from beside the data, and Hermes reads it as its `AGENTS.md`: [Splunk logs](context/splunk.md) and [investigations](context/investigations.md). The pages say nothing about any particular question. Edit them to see what they change.
- **Memory.** The plugin saves each session to the database, so later agents can search it. Load into new databases before a second full run, or it starts with the first run's sessions.

## Set up a blue team and a red team

The agents share one Infino database, so a second agent can read everything the first one did. That makes a blue team and a red team one flag:

```bash
python 4_run.py teams --only 'botsv1-*' --red-team
python 5_grade.py teams                 # the blue team's answers
python 5_grade.py teams --agent red     # the answers after the red team's challenge
```

```mermaid
flowchart LR
  q["Question"] --> b["Blue team<br/>investigates as the defender<br/>and answers"]
  b -- "saves its session" --> i[("Infino<br/>logs and every<br/>agent's work")]
  i -- "reads what blue found" --> r["Red team<br/>thinks as the attacker and hunts<br/>for traces blue missed"]
  r --> a["Final answer"]
```

Each team is its own Hermes, and can use its own model: `--model` for blue, `--red-model` for red. The red team's instructions are the `RED_TEAM` text in [4_run.py](4_run.py). To add a team, give it its own instructions and call `ask()` again.

## Sources

- Sec-ACE's [code](https://github.com/cisco-foundation-ai/Sec-ACE) and [data](https://huggingface.co/datasets/fdtn-ai/Sec-ACE-release-dataset), by Cisco. See its [data terms](https://github.com/cisco-foundation-ai/Sec-ACE/blob/main/DATASET_TERMS.md).
- Boss of the SOC [v1](https://github.com/splunk/botsv1), [v2](https://github.com/splunk/botsv2) and [v3](https://github.com/splunk/botsv3), by Splunk, CC0.
- The format of Splunk's files follows [splunker](https://github.com/fionera/splunker), Apache-2.0.

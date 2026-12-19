# Hermes with and without Infino

[Back to the README](../README.md)

We ran Hermes on a year of a company's email and Slack, 700,000 messages, with and without Infino. The questions and queries are in [the email and Slack example](example-email-and-slack.md).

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

## Per question

| Question | Setup | Correct | Linked sources | Seconds | Tool calls | Model cost |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Acme | **With Infino** | 3 of 3 | 3 of 3, 6 to 7 links each | 68 | 7 | $0.39 |
| | Without | 3 of 3 | 0 of 3, message IDs only | 157 | 12.7 | $0.46 |
| Liability cap | **With Infino** | 3 of 3 (17/17 names and offers) | 1 of 3 (all 17 linked) | 104 | 11 | $0.61 |
| | Without | 3 of 3 (17/17 names and offers) | 0 of 3 | 341 | 25.3 | $1.16 |
| Unhappy | **With Infino** | 3 of 3 (24/24) | 3 of 3, all 24 linked | 105 | 11.7 | $0.61 |
| | Without | 3 of 3 (24/24) | 0 of 3 | 201 | 25.3 | $0.78 |

Model cost is what the model calls cost per run. Infino's cost is under [Test setup](#test-setup). Every number here was measured on these runs.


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

**And it gets more efficient over time.** Infino keeps one up-to-date copy of the data, already chunked, embedded and indexed, and adds new data to it as it lands. Every question after that reuses it. Without Infino, the agent redoes that work every time: in the test, Hermes rebuilt its own index of 726,000 files on every run. The same goes for long sessions. Infino is Hermes's [context engine](how-it-works.md#the-context-engine): the agent searches its earlier turns instead of re-sending them, so nothing is summarized away. That's what makes recall work.

On top of that, Infino builds a [context layer](context-layer.md) for every table: it chunks and embeds the text, indexes it, and tells every agent what's in the table and how to query it. That's what makes it a company-wide second brain.

## Test setup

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

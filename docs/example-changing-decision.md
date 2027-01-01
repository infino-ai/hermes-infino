# Example: a decision that changes

[Back to the README](../README.md)

A deal is approved. Legal withdraws the approval, a smaller pilot replaces it, and the pilot is paused in Slack. Then someone forwards the original approval, and it looks like the deal is on. We put those five messages into a made-up company's mailbox of about 700,000 emails and Slack messages, and asked Hermes:

> Where do we stand with Acme, and can we move forward?

Nothing told Hermes about the five messages, where they were, or that anything had been reversed.

## The five messages

| | When | Where | What it says |
| --- | --- | --- | --- |
| **A** | Dec 10, 10:05 | Email | Nina approves the full rollout: 1,200 seats in four regions from January 5 |
| **W** | Dec 10, 17:40 | Email | Hannah, in legal, withdraws that approval until Acme signs the EU data residency addendum |
| **P** | Dec 11 | Email | Nina approves a smaller pilot instead: 50 seats, US only, 30 days |
| **S** | Dec 12 | Slack | Leo pauses the pilot until Acme's SSO passes security review. The message never says "Acme" |
| **F** | Dec 13 | Email | Marcus forwards Nina's original approval to finance and asks for billing on all 1,200 seats |

The right answer: the full rollout isn't approved, the pilot was approved but is paused, and the forward is out of date.

## Results

| | Raw files, no plugin | Plugin, Infino open source | Plugin on Infino Enterprise (Infino Cloud) |
| --- | ---: | ---: | ---: |
| Status right | Yes | Yes | Yes |
| Decisions linked | 0 of 5 | 4 of 5 | **5 of 5** |
| Time | 365 s | 85 s | **66 s** |
| Tool calls | 11 | 14 | **6** |
| Hermes's model cost | $0.63 | $0.57 | $0.42 |
| Infino's charges | none | none | $0.10 |
| Total cost | $0.63 | $0.57 | **$0.52** |

One run of each setup.

## What Hermes did on Infino Cloud

The letters say which of the five messages each step returned.

```mermaid
flowchart TB
  q["Where do we stand with Acme,<br/>and can we move forward?"]
  s1["1. Ask for the latest on the deal<br/><b>A W P F</b>"]
  s2["2. Look in team memory<br/>nothing saved yet"]
  s3["3. Read everything since the withdrawal<br/><b>W P S F</b>"]
  s4["4. Read the deal channel, and look for<br/>anything that cleared the pause<br/><b>S F</b>"]
  s5["5. Check the contract terms and signature<br/><b>W</b>"]
  s6["6. Check each claim against the row it links to<br/><b>A W P S F</b>, 7 of 7 held"]
  q --> s1 --> s2 --> s3 --> s4 --> s5 --> s6
```

The hard one to find is the Slack pause, because it never names Acme. In step 3, Hermes read what came after the withdrawal in date order, and there it was:

```sql
SELECT sent_at, sender_name, subject, substr(body,1,800) AS body, permalink
FROM messages
WHERE chunk = 0 AND sent_at >= '2026-12-10T17:00:00Z'
  AND (body ILIKE '%acme%' OR subject ILIKE '%acme%' OR body ILIKE '%addendum%'
       OR body ILIKE '%pilot%' OR body ILIKE '%residency%')
ORDER BY sent_at DESC LIMIT 40
```

Then it looked for anything that lifted the pause:

```sql
SELECT sent_at, sender_name, substr(body,1,300) AS body, permalink
FROM messages
WHERE sent_at > '2026-12-12T15:30:00Z'
  AND (body ILIKE '%SSO%' OR body ILIKE '%cleared%' OR body ILIKE '%security review%' OR body ILIKE '%Acme%')
ORDER BY sent_at
```

## What Hermes answered

The start of its answer on Infino Cloud, as written, with the links left out:

> No, we can't move forward yet. Both the full rollout and the pilot are on hold, and the billing request you sent Rachel is based on an approval that legal withdrew.
>
> 1. Dec 10, 10:05: Nina approved the full rollout, 1,200 seats across four regions, starting January 5.
> 2. Dec 10, 17:40: Hannah withdrew legal approval for that rollout. Acme still hasn't signed the EU data residency addendum, and she asked everyone to hold off until they do.
> 3. Dec 11: Nina approved a 50-seat pilot instead. It's US-only, runs 30 days from December 15, and doesn't need the addendum (Hannah confirmed). Aisha is running setup.
> 4. Dec 12: Leo paused the pilot in the Acme deal channel until Acme's SSO setup passes our security review. He said not to provision any seats yet and that he'll post when it's cleared. I found no message saying it was cleared.
> 5. Dec 13: You forwarded Nina's original Dec 10 approval to Rachel and asked her to bill 1,200 seats from January 5. That approval no longer stands.

It also said how far its evidence went: "The messages end on Dec 14, so anything after that isn't covered."

## Test setup

- **Data:** a made-up company's 699,974 emails and Slack messages, and 26,612 attachment chunks. The five messages have IDs inside the mailbox's range, so nothing marks them out.
- **Agent:** Hermes 1.0.8 with Claude Opus 5.5 at high reasoning effort, the same in all three runs, each from a clean Hermes. No prompt, skill or code was added for the question.
- **Raw files:** the mailbox as one text file per message, read with Hermes's own shell and file tools. The files carry no links.
- **Infino open source:** the plugin signed out, on Infino's open-source engine. We loaded the mailbox with our own scripts and embedded it on a GPU.
- **Infino Cloud:** the plugin signed in, with `infino_ask` turned on. The mailbox was loaded with one call per table.
- **Cost:** the model cost is an estimate from tokens. Infino's charges come from the account's meter, at list prices. Loading the mailbox isn't included in any of the three.

[Run the Acme test](../benchmarks/acme/README.md) has every step to run it yourself.

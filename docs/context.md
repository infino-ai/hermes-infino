# Smaller requests in long sessions

[Back to the README](../README.md)

Hermes sends every model request with the session's whole history, so an agent that reads files and runs commands for many steps sends every earlier result again on each step, and near the model's context limit Hermes has a model summarize the history. The plugin already writes every message and tool result to `conversations` as it happens, so it can also be the profile's context engine: it sends what Infino ranks as relevant to the agent's current step in place of the session's earlier turns. It is off unless a profile turns it on, in its `config.yaml`:

```yaml
context:
  engine: infino
```

The installer sets it, and Hermes uses it from the next session on. Loading the plugin alone never sets it; without it, Hermes's built-in engine runs as before.

When a request would leave anything out, the engine first asks Infino for the agent's current step (its last message and the calls in it, or the ask it hasn't answered yet). The question is one SQL statement: a `hybrid_search` over `conversations`, filtered to this session in the same statement, graded for the step by the platform's triage pass (the same ranked search as `INFINO_RANK_RECALL`). The request is then:

- the system prompt, the previous exchange (the turn before this one, which may not have reached Infino yet) and the running turn (the ask the agent is working on and every step since), as Hermes built them;
- the session's earlier turns, as Hermes built them, until the session passes about 240,000 characters;
- once the previous exchange and the running turn pass about 240,000 characters, their oldest results are each replaced by a line naming the call, 120,000 characters at a time, so most requests start as the one before did and the provider's prompt cache holds;
- at the end, whenever anything was left out, what Infino returned for the step, best first, up to about 40,000 characters, leaving out what the request already carries.

Past that size the session's earlier turns are left in Infino, and the agent reads any of it back with `infino_sql`. Only what Infino holds is left out: a message whose row this machine wrote and the cloud has (checked by `row_id`), each earlier turn whole or not at all. A message withheld for privacy, a scheduled run's (Hermes writes none of its rows), rows that failed to write or haven't reached the cloud yet, and images (Infino keeps text) stay in the request; a result that is left out keeps its images. On a gateway, where a turn is written when it ends, the running turn goes whole and only the turns before the previous exchange are left out. A table without vectors is searched by keyword, in what tools returned and in what was said. Hermes's saved history isn't changed. Each search waits at most 5 seconds; one that fails, times out, or finds nothing of the session leaves the request as Hermes built it. On a deployment without the triage pass, the search's own order is used. On a deployment whose engine cannot run the statement's search relation, the same search goes through the older `/v1/hybrid_search` or `/v1/bm25_search` route, asking deeper and filtering to the session here. A profile that isn't signed in searches nothing, and its requests go as Hermes built them.

If a session still nears the model's context limit, the engine compacts it with no model call: it leaves the same earlier messages out of the saved history, with a line on the previous ask saying where they are, and more of the oldest results and steps until the session fits, only ever what Infino holds. The system prompt, the ask and the current step always stay. When Hermes moves a compacted session to a new id, the search still finds the results from before.

When Infino can't free anything and the session is still over the limit, Hermes's own compressor summarizes it with a model call, as it would without this engine, so the turn goes on. That happens when the profile isn't signed in, the cloud doesn't answer in time, a personal session has no personal database, Infino doesn't hold the messages yet, the session is a scheduled run, its images are what fills it, or a gateway's turn is too long on its own (it isn't in Infino until it ends). The compressor runs on the session's model with Hermes's default settings: the `compression` settings in `config.yaml` configure only the compressor Hermes builds itself.

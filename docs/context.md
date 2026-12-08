# Smaller requests in long sessions

[Back to the README](../README.md)

Hermes sends every model request with the session's whole history, so an agent that reads files and runs commands for many steps sends every earlier result again on each step, and near the model's context limit Hermes has a model summarize the history. The plugin already writes every message and tool result to `conversations` as it happens, so it is also the profile's context engine: it sends what Infino ranks as relevant to the agent's current step in place of that history, and never summarizes. It is on by default: when the plugin loads in a profile that has chosen no context engine, it sets

```yaml
context:
  engine: infino
```

in the profile's `config.yaml`, and Hermes uses it from the next session on.

When a request would leave anything out, the engine first asks Infino for the agent's current step (its last message and the calls in it, or the ask it hasn't answered yet). The question is one SQL statement: a `hybrid_search` over `conversations`, filtered to this session in the same statement, graded for the step by the platform's triage pass (the same ranked search as `INFINO_RANK_RECALL`). The request is then:

- the system prompt and the running turn (the ask the agent is working on and every step since), as Hermes built them;
- once the running turn passes about 240,000 characters, its oldest results are each replaced by a line naming the call, 120,000 characters at a time, so most requests start as the one before did and the provider's prompt cache holds;
- at the end, whenever anything was left out, what Infino returned for the step, best first, up to about 40,000 characters, leaving out what the request already carries.

The session's earlier turns are left in Infino, and the agent reads any of it back with `infino_sql`. On a gateway, where a turn is written when it ends, the running turn goes whole and only earlier turns are left out. Hermes's saved history isn't changed. Each search waits at most 5 seconds; one that fails, times out, or finds nothing of the session leaves the request as Hermes built it. On a deployment without the triage pass, the search's own order is used. A profile that isn't signed in searches nothing, and its requests go as Hermes built them.

If a session still nears the model's context limit, the engine compacts it with no model call: it leaves the same earlier messages out of the saved history, with a line on the ask saying where they are, once Infino holds the session. The system prompt, the ask and the current step always stay. When Hermes moves a compacted session to a new id, the search still finds the results from before. The `compression` settings in `config.yaml` configure only Hermes's built-in engine and don't reach this one. To keep Hermes's built-in engine, set `context.engine: compressor`.

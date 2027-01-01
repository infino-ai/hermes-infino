# Example: code review with two Hermes agents

[Back to the README](../README.md)

*Internal case study at Infino.* SuperGrep is Infino's PR reviewer. It runs two Hermes agents at once, each with its own checkout of the pull request. The reviewer posts findings as review threads. The fixer picks up each thread as it opens, fixes the code and pushes. Each new push gets reviewed again, and CI decides whether a fix holds. The two agents work together through Infino, not by passing context to each other.

```mermaid
flowchart TB
  SG["SuperGrep, for code<br/>find, read and run SQL on each agent's checkout;<br/>search the repo's index on Infino by what the code does"]
  R["Reviewer (Hermes)<br/>reviews every new push,<br/>accepts or disputes fixes"]
  PR["Pull request<br/>threads, pushes, CI"]
  F["Fixer (Hermes)<br/>takes each open thread,<br/>fixes it, replies, pushes"]
  DB[("hermes-infino: the repo's team database<br/>conversations, traces and memory from both agents, every run")]
  R -- code --> SG
  F -- code --> SG
  R -- findings --> PR
  PR -- pushes --> R
  F -- fixes --> PR
  PR -- threads --> F
  R <-- "saves; reads the fixer's reasons" --> DB
  F <-- "saves; reads the reviewer's reasons" --> DB
```

Each agent call starts a new Hermes session, and its prompt lists the earlier sessions. The agent looks up what it needs from them in Infino, instead of sending the whole growing history with every model call.

- **Shared notes, separate context.** hermes-infino saves each message as it happens. The reviewer reads why the fixer made a change before it accepts or disputes it, and the fixer reads the reviewer's reasoning before it starts.
- **Context engine.** Long review turns don't re-send their whole history on every step. Each agent searches its earlier turns in Infino for what the current step needs (see [The context engine](how-it-works.md#the-context-engine)).
- **Memory across runs.** Earlier runs on the same repo are in the same tables, so a new review can look up how a similar finding was handled before.
- **One index per repo.** The main branch is indexed once, then updated file by file. Every PR's run reads that index and never changes it.
- **More than code.** The same database can hold the service's logs, metrics and traces, so a review can check a change against how the code actually behaves in production.

## Try it

Install the [SuperGrep GitHub App](https://github.com/apps/supergrep) on a repository and it reviews every pull request. It's one click and starts a free trial, or you can use your own Infino key. To give your own Hermes SuperGrep's code search, use its [Hermes plugin](https://github.com/infino-ai/supergrep#hermes).

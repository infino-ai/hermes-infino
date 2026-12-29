# How the plugin works

[Back to the README](../README.md)

`hermes-infino` is a memory plugin for Hermes. It saves every message, model call, tool call, memory and shared skill as a row as soon as it happens. Before each turn, it looks up what's relevant and gives it to the agent. The agent also gets the Infino MCP tools, which can search everything but can't change anything. If you're not signed in, all of this runs on your machine on Infino's open-source engine. When you sign in, the same tables sync to Infino Cloud, and every agent on the team can read them.

```mermaid
flowchart LR
  subgraph H["Hermes agent: one per person, bot or gateway"]
    P["hermes-infino<br/>memory plugin: saves every row,<br/>looks up memory before each turn"]
    T["Infino MCP tools<br/>read-only: find, SQL, keyword,<br/>semantic and hybrid search"]
  end
  L[("Local database<br/>Infino open-source engine<br/>in the Hermes home<br/>every row is saved here first;<br/>the tools read it when signed out")]
  C[("Infino Cloud<br/>team database, shared<br/>personal database, private<br/>search, SQL, context layer,<br/>server-side embeddings")]
  S[("Object storage<br/>Parquet files with keyword and<br/>vector indexes built in<br/>Infino's bucket or yours:<br/>S3, GCS, Azure; CMEK")]
  P -- writes --> L
  P -- "sync, recall" --> C
  T -- search --> C
  C -- reads --> S
```

The plugin writes and the tools only read. Infino Cloud searches the Parquet files in object storage directly, so there's no separate search cluster to size or keep in sync. [What it stores](../README.md#what-it-stores) lists the tables the plugin writes. A memory is shared with the team unless it's about one person. The agent decides this from what the memory says, so nobody has to label it. `infino_forget` deletes a memory and all its older versions, on every machine.

## The context engine

Hermes sends the whole session history with every model request. An agent that runs for many steps sends every earlier result again on each step, and near the model's limit Hermes has a model summarize the history, which loses whatever the summary leaves out. In one long review turn in [our code review](example-code-review.md), a reviewer sent 8.3 million input tokens over 68 model calls, about 123,000 per call.

**This is what makes recall work in long sessions.** Every earlier turn stays whole in Infino, so the agent can find the detail it needs many steps later.

**Each turn also starts with the tables it needs.** Signed in, before the model's first call, the plugin searches your team database's own tables with the message and puts the best few in front of the model: what a row is, the rules for reading the table, and, when the search ranked the cards for the message, the columns the message needs first. So the rules your team writes reach every question, not only the ones where the agent asks for a table's description. If the search doesn't answer in time, the model is told so and which call returns the rules.

On top of memory, the plugin can also be Hermes's context engine, in place of Hermes's built-in one. Every message and tool result is already in Infino, so each request carries the system prompt, the previous exchange and the current turn, plus what Infino finds for the current step. Older turns stay in Infino and are searched, not re-sent. It runs in [our code reviewer](example-code-review.md), and the installer turns it on (`context.engine: infino`).

```mermaid
flowchart LR
  subgraph A["Hermes on its own: every model request grows every step"]
    direction LR
    a1["system prompt"] --- a2["every earlier turn,<br/>tool results included"] --- a3["previous exchange"] --- a4["current turn"]
  end
  subgraph B["With the context engine: earlier turns aren't re-sent"]
    direction LR
    b1["system prompt"] --- b2["previous exchange"] --- b3["current turn"] --- b4["found for this step"]
  end
  I[("Infino<br/>every earlier turn,<br/>searched, not re-sent")] --> b4
```

Near the model's limit, Hermes on its own has a model summarize the history and detail is lost. With the context engine, earlier turns stay whole in Infino.

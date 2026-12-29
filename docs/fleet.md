# Running a fleet

[Back to the README](../README.md)

A team shares one team database. Every person and every bot has **its own key**, with the least access it needs, so any one of them can be cut off without touching the others.

| Who | Their key | Capabilities | Databases it reaches |
| --- | --- | --- | --- |
| A person, on each of their machines | `hermes-<host>`, made by `hermes infino login` | `read`, `write`, `manage` | The team database, and their own personal database; the team database alone on a profile that answers other people |
| A bot or shared gateway profile | One per bot, made by an admin in the [console](https://platform.infino.ws/keys) | `read`, `write` | The team database only |

An agent can read any key kept on its machine. So on a profile that answers people other than its owner, such as a shared gateway profile, `hermes infino login` makes a key that reaches the team database alone, and refuses a key that reaches any other database (see [Account](account.md#on-a-profile-that-answers-other-people)).

A bot keeps no personal database, so its key needs no `manage` once the team's tables exist. They exist once anyone has synced to the team database; until then, give the first key that syncs `manage` too, or sign in once yourself first.

## Setting the team database for everyone

Put the team's settings in the `env` block of the Infino tools' entry in `config.yaml`, and the plugin and its tools both read them from there. The block names the team database, and never holds a key:

```yaml
memory:
  provider: infino
mcp_servers:
  infino:
    command: hermes
    args: [infino, mcp]
    env:
      INFINO_TOOLS: /home/agent/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js
      INFINO_CLIENT: /home/agent/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/cli.js
      INFINO_FLEET_TEAM_DATABASE: support-team
    connect_timeout: 120
```

Then each profile gets its own key:

- **People** run `hermes infino login` on each machine. It signs them in with their own account, uses the team database the block names, and makes their personal database.
- **Bots** sign in with the key an admin made for them, from a file readable only by the bot's user, so the key never lands in shell history or a process list:

  ```bash
  hermes infino login --api-key-file /path/to/bot.key --team-database support-team --no-personal-database --yes
  ```

  Or put `INFINO_API_KEY=inf_...` in the profile's own `.env` with an editor.

In this block, write the team database and URL as `INFINO_FLEET_TEAM_DATABASE` and `INFINO_FLEET_URL`. Hermes starts the Infino tools with the block as their environment, and the tools then load the profile's `.env` over it, as every `hermes` command does. Nothing writes these names into `.env`, so the plugin and its tools both use the block's values, whatever else `.env` holds, with a config file or with Remote Config.

With Hermes's [Remote Config](https://github.com/NousResearch/hermes-agent/pull/122509) (Hermes 0.22.6 and later, turned on with `HERMES_CONFIG_BACKEND=remote`), these settings come from the config service instead of a file. An administrator sets the team database once, and every agent on the team starts with it. Remote Config won't store a key written out in full, and a key belongs to one profile anyway: keep each key in its own profile's `.env` (`INFINO_API_KEY`), or in its own sign-in. `hermes infino status` shows where the settings came from.

Write every value in the `env` block as text. YAML reads a bare `on`, `off`, `yes`, `no`, `true` or `false` as a boolean, and reads numbers and lists as numbers and lists. Hermes passes them to the Infino tools as they are, and the tools won't start. So quote them, as in `INFINO_PERSONAL_PROFILE: "on"`, and write jobs as one string, as in `INFINO_PERSONAL_JOBS: "email-digest,weekly-finances"`. The plugin's log names any value that isn't text. `hermes config set` stores these values as booleans, numbers and lists too, so edit `config.yaml` instead, or put the setting in `.env`, for example with `hermes config set INFINO_PERSONAL_PROFILE on`.

A profile uses the personal database from its `login` only while its key is the one it signed in with. With another key, it has no personal database unless you name one with `INFINO_PERSONAL_DATABASE`. Without one, its personal memory and personal work stay on that machine.

## Working as a team

Agents on one team database can split a job: one agent acts, and others look things up or check its work. Every message and tool call of every agent is in the team's `conversations` table as it happens, so the agents need nothing but their own work to share it. What they do need is to **read each other's work**: the plugin puts the relevant memories and table descriptions in front of each turn, and the context engine searches the agent's own session, but a teammate's conversation reaches an agent only when the agent queries it with the Infino tools. So each agent's instructions name its teammates and their sessions, and tell it when to read them.

```mermaid
flowchart LR
  M["customer message"] --> R["policy reader<br/>writes out the procedure"]
  R --> A["support agent<br/>reads what's new, replies, acts"]
  A -- "after a turn that<br/>changed a record" --> C["checker<br/>reviews what's new"]
  C -. "read before the next turn" .-> A
  R & A & C --- I[("team database<br/>conversations")]
```

**Each agent keeps one session for the whole job.** Start each call with `hermes chat --resume <its session>`, so the agent remembers what it has already read and done, and only reads what is new. A new session per call starts with nothing, and reads everything again each time. A new session per call fits work that arrives as separate jobs, such as each new commit in [our code review](example-code-review.md), with the earlier sessions named in the prompt.

**The agent that acts waits for the answers it needs.** In the example below, the support agent's turn on each message waits for the policy reader's answer on that message, and for the checker's review of its previous turn.

**Name the team, the sessions and the reading in every prompt.** Give each agent its own key and its own `INFINO_AUTHOR` (see [Settings](settings.md#who-you-are-and-where-your-data-goes)). Then start each prompt with the team, each agent's job and the sessions, and say what to read before acting. An instruction to read "what you need" leaves it to the model, and it often doesn't look. For a support desk where one agent serves customers, one finds the procedures and one checks changes to accounts:

Every prompt starts with:

```text
You are the <policy reader | support agent | checker> on a support team of three Hermes agents that share the team's
Infino database, where every message and tool call of each agent is kept as it happens. The support agent serves the
customer and acts on accounts; the policy reader finds the procedure for each request the customer raises; the checker
reviews each support-agent turn that changes a record.

The team's sessions on this conversation: support agent <session>; policy reader <session>; checker <session>. Read what
is new in them since you last looked in the team's Infino database (SELECT seq, chunk, role, content, tool_name,
tool_args, tool_result FROM conversations WHERE session_id = '<session>' ORDER BY seq, chunk).
```

Then each agent's own part:

- **Policy reader**, on each customer message: `The customer just said: <message>. For each request in this message that you or the team have not already covered, find the procedure in the team's policy library and write it out: the ids of the governing documents, every step in order, each eligibility criterion to check against the customer's records, and the exact tool names and values the procedure gives. If the message raises no new request, say so. You never talk to the customer and never act on accounts.`
- **Support agent**, on each customer message, after the policy reader: `Before you reply to this message or call a tool, read what is new in the policy reader's and the checker's sessions, and follow the procedures and corrections they give.` followed by the customer's message.
- **Checker**, after each support-agent turn that changed a record: `Review what the support agent has done since your last review (all of it, if this is your first): tool calls that break a procedure, that nobody asked for or that use a wrong value, and requests not yet carried out. Write out what the support agent must fix or still do, or say that everything is right. You never talk to the customer and never act on accounts.`

Only the support agent has the tools that change accounts. The policy reader and the checker have the Infino tools alone.

## Cutting someone off

Revoke their key in the console, or have them run `hermes infino logout` on each machine. Their other machines, and everyone else's keys, keep working. To replace a key that may have leaked without signing out, run `hermes infino rotate`.

## What the platform does not enforce yet

Separate keys make each person's access their own to revoke, and each key reaches only the databases it names. Two things are not enforced by the Infino platform today:

- **Authorship.** Each row's `author` is written by the plugin, so any key that may write to the team database can write a row that names someone else as its author. The platform does not yet tie a row to the key that wrote it.
- **Who may make keys.** A member of an Infino organization can make a key in the console that reaches every database of the organization, personal databases included. A personal database is kept out of teammates' agents and recall, not out of reach of a teammate who makes such a key.

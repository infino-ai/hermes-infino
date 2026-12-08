# Team memory, personal memory and group chats

[Back to the README](../README.md)

## Team memory and personal memory

A memory belongs to the team unless it's about one person. Nobody has to label it: the agent decides from what the memory says.

| Team memory | Personal memory |
| --- | --- |
| Decisions, conventions, fixes, who owns what, how things are set up | A person's preferences, credentials, schedule and private matters |
| Hermes's `MEMORY.md` | Hermes's `USER.md` |
| `infino_remember`, by default | `infino_remember`, when the agent marks it personal |

Personal memory lives in its own database. On your machine it's in `$HERMES_HOME/infino/personal`, and once you sign in it's in your personal database too. It never goes to the team database. When the agent saves a personal memory, `conversations` and `traces` record the tool call without the memory's text.

`conversations` keeps every message as it was written, including anything personal said in it. To keep a whole conversation out of the team database, [mark the work personal](#keeping-work-personal).

Personal memory belongs to the profile's owner. A shared profile on a gateway answers whoever writes to it, so it keeps no personal memory. On a profile that serves only you, such as your own bot, set `INFINO_PERSONAL_PROFILE=on`. Its chats can then keep your personal memory, and its conversations and traces stay personal too.

A scheduled job made in a gateway chat runs as that chat. It keeps no personal memory on a shared profile, and none on any profile if it was made in a group chat. Neither does a message another agent sends into your Bot Chat. A job made there gets no personal memory either, nor does any job made where you aren't the one talking and Hermes keeps no record of the chat: in an API server session (Open WebUI, a hosted room), a gateway `/background` run, or a Kanban worker. A job you make at the terminal, in the TUI or the Desktop, or with `hermes cron` is yours, and so is one made before this version.

## Keeping work personal

Conversations and traces go to the team database, so every agent can see what the others did. Some work is yours alone, such as a scheduled job that summarizes your email, or a profile for private errands. Mark it personal, and its conversations and traces go to your personal database instead, or stay on your machine if you don't have one.

| Setting | What becomes personal |
| --- | --- |
| `INFINO_PERSONAL_JOBS=email-digest,weekly-finances` | Every run of those scheduled jobs, named as `hermes cron list` shows them: every model call, tool call and subagent along the way, and the chat the output is delivered to |
| `INFINO_PERSONAL_PROFILE=on` | Every conversation and trace of the profile |

A subagent that Hermes runs as another profile keeps its traces personal on that profile, even for team work, since that profile can't tell whose work it is.

A chat becomes personal once a personal job's output is in its history, and stays personal from then on. The output gets there when the job uses `attach_to_session`, `cron.mirror_delivery` or a continuable thread, or posts to a group chat with `deliver: room:<id>`.

In a group chat, each member's turn runs on that member's own profile. List the job by its name on every member's profile, or once for the whole team through [Remote Config](fleet.md): another profile sees only the job's name, never its id. If two of a profile's jobs share a name and either is listed, the output of both is personal. A member's turn is personal only when their profile lists the job and the turn still includes the job's post.

These settings don't change memory. A memory is still the team's unless it's about one person.

## Group chats

When Hermes is in a group chat through the gateway, memory belongs to that chat:

- What members ask the agent to remember is saved for that chat and credited to whoever said it. It never goes into anyone's personal memory.
- Recall in the group shows that chat's notes and the team's memory, never anyone's personal memory or other chats' notes.
- Recall anywhere else doesn't show that group's notes.
- Notes Hermes's background review saves after a group's turn stay with that chat, however long after the turn the review runs, and never go into anyone's personal memory. A note the reviews of several groups both saved shows in no chat's recall, and any of those chats can forget it. An entry you add to `MEMORY.md` or `USER.md` by hand is yours.
- Hermes keeps one `MEMORY.md` and one `USER.md` per profile and puts both in the prompt of every chat. So once Infino keeps a group's note for that chat, the plugin takes it out of `MEMORY.md`, and once it keeps what a group member asked to save about themselves, it takes that out of `USER.md`. The group still recalls both from Infino. An entry stays in its file when Infino keeps no copy of it for the chat (such as a member's fact Hermes's background review saved), when who wrote it can't be told, when several groups saved it, and when it was saved in a direct message (a `MEMORY.md` note there is the team's).

```mermaid
flowchart LR
  subgraph TD1 [Team database]
    TM[Team memory]
    OPS[Notes from the ops chat]
    SALES[Notes from the sales chat]
  end
  PM[(Dana's personal memory)]
  R1[Recall in the ops chat] --> TM
  R1 --> OPS
  R2[Recall in Dana's DM] --> TM
  R2 --> PM
```

Hermes tells the plugin which chat a message came from. Any chat that isn't a direct message counts as a group, including one whose type Hermes can't tell, and nobody writes to the owner's personal memory from a group. With Hermes's proposed channel memory ([#144822](https://github.com/NousResearch/hermes-agent/pull/144822)), its setting for each chat decides instead. A chat whose type Hermes can't tell may be your own direct message behind a relay. So asking for a personal memory there is refused instead of being saved for the chat, and a `USER.md` entry written there is kept nowhere.

**Webhooks.** A webhook route on Hermes's webhook platform (a GitHub event, an email, an alert) works like a group chat of its own. What the agent saves during one delivery is kept for that route and recalled in its later deliveries. It isn't recalled in other chats or routes, and never goes into anyone's personal memory, since a webhook's content comes from outside: asking for a personal memory there is refused. On a profile marked personal, list the routes whose events are your own business in `INFINO_OWNER_ROUTES`, such as `review-requested,my-alerts`. Their turns are then yours, with your personal memory, like a turn at the terminal.

**The Infino tools in a shared chat read what recall there shows.** A shared chat is a gateway group or channel and its threads, a chat Hermes reports with no type, a webhook route (other than one a personal profile lists in `INFINO_OWNER_ROUTES`), a Hermes Group Chat room, a turn another profile forwards or another agent wrote, and the run of a scheduled job made in a group. There, every Infino tool call reads only the team's rows and that chat's own: the team's memory and the chat's notes, and the chat's own conversations and traces. No other chat's notes or messages, and no teammate's own CLI, TUI, Desktop, editor or direct-message conversations. Subagents of a shared chat's turn read what the turn does. In your own sessions the tools read the whole team database.

How it works: every row of `memory`, `memory_history`, `conversations` and `traces` names its chat in a `chat` column (`""` for team memory, `private` for a conversation in no shared chat). Before each Infino tool call in a shared chat, the plugin sets the call's `scope` to `""` and the chat's key, over any scope the model wrote, and the Infino MCP server reads every table through that filter, SQL included. The server must take `scope` for this (`INFINO_MCP_ROW_SCOPE_COLUMN`, which the launcher sets): a tool whose schema has no `scope` is refused in a shared chat, and so is a call whose chat can't be told. Rows written by an earlier version have no `chat`, and a shared chat's tools read none of them; neither do they read `skills`, which has no `chat` (the team's skills load as skills there instead).

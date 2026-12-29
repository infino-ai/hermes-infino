# Settings

[Back to the README](../README.md)

Signing in with `hermes infino login` sets the key, team database and URL, and the installer sets the paths to the Infino tools. Everything else is optional.

## Off unless you turn them on

| What you get | How to turn it on | What it costs |
| --- | --- | --- |
| **The ask tool.** The agent can hand a question in plain language to `infino_ask`. Infino chooses and runs the searches over the team database, and returns the rows it found. See [Tools](tools.md). | `INFINO_MCP_ASK: "1"` in the `env` block | Each call runs a model billed to your account. It needs an account with Infino Cloud's agent tools. |
| **The context engine.** Hermes sends what Infino ranks for the agent's current step, instead of the session's whole history. See [Smaller requests in long sessions](context.md). | `engine: infino` under `context:` in the profile's config | Each step that would leave something out asks Infino first. |

`INFINO_MCP_ASK` takes `1`, `true` or `yes`.

## On unless you turn them off

| What you get | How to turn it off | What it costs |
| --- | --- | --- |
| **Ranked recall.** Signed in, Infino ranks the memories recall shows for each turn's message, instead of taking the search's top results. See [Ranked recall](data.md#ranked-recall). | `INFINO_RANK_RECALL=off` | A model reads the text of each memory it grades, on every turn. |
| **Sessions found by meaning.** `conversations` and `traces` get an embedding column, so a search finds a message or tool result by meaning as well as by its words. | `INFINO_EMBED_TRANSCRIPTS=off` | They're the largest tables, so this is most of the embedding. It counts when a table is made, by the first machine that syncs to it. A table keeps the kind it was made with. |
| **Team skills.** This profile loads the skills teammates publish. | `INFINO_TEAM_SKILLS=off` | — |

`off`, `false`, `no` and `0` all turn a setting off.

## Who you are and where your data goes

| Variable | What it is |
| --- | --- |
| `INFINO_API_KEY` | The Infino API key for this person or bot. |
| `INFINO_TEAM_DATABASE` | The team's database. |
| `INFINO_PERSONAL_DATABASE` | Your own database. `login` creates one. Leave it unset for bots and shared profiles. If it names the team database, it counts as not set. |
| `INFINO_URL` | The Infino platform URL (default Infino Cloud, `https://api.platform.infino.ws`). A self-hosted install on a private network may serve `http://` on a private address: the Infino tools then use that address over http too. |
| `INFINO_AUTHOR` | Who this profile's messages and memories are from, when Hermes doesn't say (default: the profile's name, on every surface, never the machine's user id). In a chat, the sender is the author. |
| `INFINO_FLEET_API_KEY`, `INFINO_FLEET_TEAM_DATABASE`, `INFINO_FLEET_URL` | The key, team database and URL, written in the `env` block (see [Running a fleet](fleet.md)). They come before every other setting of the same kind. A key here is used by every profile that reads the block, so give each person and bot a key of its own instead. |

## What stays personal

| Variable | What it is |
| --- | --- |
| `INFINO_PERSONAL_PROFILE` | `on` keeps this profile's conversations and traces out of the team database, and lets its gateway chats keep personal memory (default off). Any value other than `off`, `false`, `no` or `0` counts as `on`. |
| `INFINO_PERSONAL_JOBS` | Scheduled jobs (names or ids, comma-separated) whose runs, and the chats their output is delivered to, stay out of the team database. On a profile other than the job's own, name the job, not its id. |
| `INFINO_OWNER_ROUTES` | On a profile marked personal, the webhook routes (comma-separated) whose events are your own: their turns read and write your personal memory. Ignored on a shared profile. |

## Set by the installer, or left at their defaults

You don't need to set these yourself.

| Variable | What it is |
| --- | --- |
| `INFINO_TOOLS` | The path to the Infino MCP server's `dist/index.js`. The installer sets it in the `env` block; the tools don't start without it. |
| `INFINO_CLIENT` | The path to the Infino MCP server's `dist/cli.js`, whose `chunk` command cuts long messages into chunks for the cloud. The installer sets it in the `env` block. Without it, long messages go whole. |
| `INFINO_NODE` | The Node that runs both (default: the one Hermes's installer keeps). |
| `INFINO_MCP_SERVER` | The Infino tools' name under `mcp_servers` (default `infino`). Environment only, since it names the config block. |

The plugin also starts the Infino tools read-only and, signed in, limited to the team database (`INFINO_MCP_READ_ONLY`, `INFINO_MCP_SCOPE`). A setting in the `env` block can't widen them.

## Which one wins

Each setting comes from the first of these that has it:

1. the `env` block of `mcp_servers.infino` in the profile's config (a file or Remote Config)
2. the profile's own environment (`.env`). On a gateway that serves several profiles, or the desktop app serving another profile, each profile reads only its own `.env`, never that of the profile Hermes was started with.
3. the sign-in saved by `hermes infino login`

The `env` block holds only text, so quote a value YAML would read as something else: `"on"`, not `on`.

The key, team database and URL, under their `INFINO_FLEET_` names in the block, come first for the plugin and for the Infino tools alike, so both always use the same team, whatever `.env` says. Under their usual names in the block, the tools read them from `config.yaml` themselves. With Remote Config they can't: if `.env` sets the same name, the tools use the `.env` value while the plugin uses the block's. A `${VAR}` reference to a variable that isn't set counts as not set.

The sign-in's URL and personal database go with its key. They apply only when the key in use is the sign-in's, so another key, from the config block or `.env`, never goes to the sign-in's platform or writes to its personal database.

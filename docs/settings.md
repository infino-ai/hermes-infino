# Settings

[Back to the README](../README.md)


Each setting comes from the first of these that has it:

1. the `env` block of `mcp_servers.infino` in the profile's config (a file or Remote Config)
2. the profile's own environment (`.env`). On a gateway that serves several profiles, or the desktop app serving another profile, each profile reads only its own `.env`, never that of the profile Hermes was started with.
3. the sign-in saved by `hermes infino login`

The key, team database and URL, under their `INFINO_FLEET_` names in the block, come first for the plugin and for the Infino tools alike, so both always use the same team, whatever `.env` says. Under their usual names in the block, the tools read them from `config.yaml` themselves. With Remote Config they can't: if `.env` sets the same name, the tools use the `.env` value while the plugin uses the block's. A `${VAR}` reference to a variable that isn't set counts as not set.

The sign-in's URL and personal database go with its key. They apply only when the key in use is the sign-in's, so another key, from the config block or `.env`, never goes to the sign-in's platform or writes to its personal database.

| Variable | What it is |
| --- | --- |
| `INFINO_API_KEY` | The Infino API key for this person or bot |
| `INFINO_TEAM_DATABASE` | The team's database |
| `INFINO_PERSONAL_DATABASE` | Your own database. `login` creates one. Leave it unset for bots and shared profiles. If it names the team database, it counts as not set. |
| `INFINO_AUTHOR` | Who this profile's messages and memories are from, when Hermes doesn't say (default: the profile's name, on every surface, never the machine's user id). In a chat, the sender is the author. |
| `INFINO_MCP_SERVER` | The Infino tools' name under `mcp_servers` (default `infino`). Environment only, since it names the config block. |
| `INFINO_TOOLS` | The path to the Infino MCP server's `dist/index.js`. Set it in the `env` block; the tools don't start without it. |
| `INFINO_CLIENT` | The path to the Infino MCP server's `dist/cli.js`, whose `chunk` command cuts long messages into chunks for the cloud. Without it they go whole. |
| `INFINO_NODE` | The Node that runs both (default: the one Hermes's installer keeps). |
| `INFINO_URL` | The Infino Cloud URL (default `https://api.platform.infino.ws`) |
| `INFINO_TEAM_SKILLS` | `off` stops this profile loading the skills teammates publish (default on) |
| `INFINO_PERSONAL_PROFILE` | `on` keeps this profile's conversations and traces out of the team database, and lets its gateway chats keep personal memory (default off). Any value other than `off`, `false`, `no` or `0` counts as `on`. |
| `INFINO_PERSONAL_JOBS` | Scheduled jobs (names or ids, comma-separated) whose runs, and the chats their output is delivered to, stay out of the team database. On a profile other than the job's own, name the job, not its id. |
| `INFINO_OWNER_ROUTES` | On a profile marked personal, the webhook routes (comma-separated) whose events are your own: their turns read and write your personal memory. Ignored on a shared profile. |
| `INFINO_FLEET_API_KEY`, `INFINO_FLEET_TEAM_DATABASE`, `INFINO_FLEET_URL` | The key, team database and URL, written in the `env` block (see [Running a fleet](fleet.md)). They come before every other setting of the same kind. A key here is used by every profile that reads the block, so give each person and bot a key of its own instead. |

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
      INFINO_CLIENT: /home/agent/.hermes/infino-client/node_modules/@infino-ai/code-context/dist/cli.js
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

## Cutting someone off

Revoke their key in the console, or have them run `hermes infino logout` on each machine. Their other machines, and everyone else's keys, keep working. To replace a key that may have leaked without signing out, run `hermes infino rotate`.

## What the platform does not enforce yet

Separate keys make each person's access their own to revoke, and each key reaches only the databases it names. Two things are not enforced by the Infino platform today:

- **Authorship.** Each row's `author` is written by the plugin, so any key that may write to the team database can write a row that names someone else as its author. The platform does not yet tie a row to the key that wrote it.
- **Who may make keys.** A member of an Infino organization can make a key in the console that reaches every database of the organization, personal databases included. A personal database is kept out of teammates' agents and recall, not out of reach of a teammate who makes such a key.

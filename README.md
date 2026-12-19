# Infino: Shared context for Hermes Fleets

`hermes-infino` is a [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that gives teams of agents a durable, shared context layer that scales. It captures, organizes, and retrieves all agent data together, including memory, conversations, traces and skills, with the appropriate access controls. Before each agent turn, the plugin gives the agent the context that matters for that turn, and the agent can search everything stored: the team's data in shared sessions and your personal data in your own sessions.

If you are not signed in to an Infino account, everything stays on your machine, in databases run by Infino's open source engine.

When you [sign in](#sign-in) to Infino, your agent data is synced with Infino Cloud, where collaboration and data automation are available. Work goes to a team database, and everyone who signs in to the same team database shares it, so every agent on the team can search what the others did. Personal memory, and any work you mark as personal, goes to a personal database of your own that is kept private.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
```

The installer runs on macOS, Linux and Windows (inside WSL). It:

1. checks that Hermes is installed and recent enough (0.22.6 or newer, and offers to install it if it is missing), that Node.js is 22.19 or newer, that git is there, that there is about 1 GB of free disk, and that it can reach npm, GitHub and PyPI;
2. installs the Infino tools, then the plugin, and makes the plugin Hermes's memory provider;
3. asks for your full name (default: `$USER`), which teammates see on your memories;
4. offers to sign you in.

Running it again is safe: it changes nothing that is already right. To remove the plugin, run it with `--uninstall`:

```bash
curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash -s -- --uninstall
```

Then start `hermes`. The first start downloads the embedding model in the background (about 90 MB, once). Until it's ready, recall uses keyword search.

[Installing by hand](docs/install.md) lists every step the installer takes, its options, and how to upgrade from 0.5.

## Sign in

```bash
hermes infino login
```

`login` asks whether to log in with an existing Infino account or create a new one, then shows what it will upload and asks before it sends anything.

With an existing account, give your email and password. `login` makes an API key for this machine, named `hermes-<host>`, that can read and write the team database and your personal database and create their tables, and nothing else. On a profile that answers other people, such as a shared gateway, the key reaches the team database alone. To use more than one computer, run `hermes infino login` on each.

```bash
hermes infino status      # signed in or not, and how far behind the cloud is
hermes infino sync        # send what the cloud doesn't have yet
hermes infino rotate      # replace this machine's key, staying signed in
hermes infino logout      # sign out, and revoke this machine's key
```

An alternate URL for the Infino cloud platform, such as a private VPC or on-premises deployment, can be specified with `--url $URL`.

If you sign in to Infino with Google or GitHub, or want to make the key yourself, see [Your Infino account and API keys](docs/account.md): which permissions a key needs, the key file's format, and how signing out and rotating work.

## Team memory and personal memory

A memory belongs to the team unless it's about one person. Nobody has to label it: the agent decides from what the memory says.

| Team memory | Personal memory |
| --- | --- |
| Decisions, conventions, fixes, who owns what, how things are set up | A person's preferences, credentials, schedule and private matters |
| Hermes's `MEMORY.md` | Hermes's `USER.md` |
| `infino_remember`, by default | `infino_remember`, when the agent marks it personal |

Personal memory never goes to the team database. Conversations and traces go to the team database unless you [mark the work personal](docs/team-and-personal.md#keeping-work-personal). In a group chat, memory belongs to that chat. See [Team memory, personal memory and group chats](docs/team-and-personal.md).

## What it stores

| Table | What it holds |
| --- | --- |
| `memory` | Hermes's `MEMORY.md` and `USER.md` entries, and what the agent saves with `infino_remember` |
| `memory_history` | Earlier versions of memories that Hermes patched or consolidated |
| `conversations` | Every message of every session, and who sent it, with secrets masked |
| `traces` | Every model call and tool call |
| `skills` | Skills your agents share with `infino_publish_skill` |

How each table is filled, how forgetting works, where the files live and how they are encrypted, and how your machine and the cloud stay in sync: [What the plugin keeps, and where](docs/data.md).

## More

- [Running a fleet](docs/fleet.md): one team database, a key of its own for every person and bot.
- [The Infino tools](docs/tools.md): the search tools the agent gets, and which accounts get which.
- [Smaller requests in long sessions](docs/context.md): a context engine a profile can turn on, which sends what Infino ranks for the agent's current step instead of the session's earlier turns.
- [Settings](docs/settings.md): every setting, and which one wins.

## Development

From a Hermes checkout, with its environment activated (`source ./activate`) and pytest and the plugin's dependencies installed:

```bash
PYTHONPATH=$PWD:$PYTHONPATH python -m pytest tests
```

Each module has its own test file, `tests/test_<module>.py`. `tests/test_plugin.py` runs the plugin end to end, with Hermes's own `MemoryManager`, the real Infino engine for the local database, and a fake Infino Cloud.

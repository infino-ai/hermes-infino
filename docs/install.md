# Installing by hand

[Back to the README](../README.md)

`install.sh` does all of this in one step (see the [README](../README.md#install)). These are the same steps, for when you want to run them yourself.

You need:

- Hermes 0.22.6 or newer, installed with its installer: `curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash`. The plugin is tested on Hermes 0.22.6, 0.22.7, 0.23.0, 0.23.6, 1.0.0 and 1.0.6, and every day against the newest Hermes release.
- Node.js 22.19 or newer (Hermes's installer puts one in `~/.hermes/tools/`), git, and about 1 GB of free disk for the plugin's dependencies, the Infino tools and the embedding model.
- macOS, Linux, or Windows inside WSL.

**1. Install the Infino tools.** They are one npm package, the [Infino MCP server](https://github.com/infino-ai/infino-mcp), `@infino-ai/mcp-server`. It is the tools the agent searches with, and its `chunk` command cuts long messages into chunks before they go to the cloud; without it they go whole. It needs Node.js 22.19 or newer. Hermes's installer puts one in `~/.hermes/tools/`.

```bash
export PATH="$(ls -d ~/.hermes/tools/node-*/bin | head -n 1):$PATH"
npm install --prefix ~/.hermes/infino-client @infino-ai/mcp-server@0.32.0
```

This installs the server at `~/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js` and its commands, `chunk` among them, at `dist/cli.js` beside it.

**2. Install the plugin.** Hermes installs its Python dependencies and makes it the memory provider.

```bash
hermes plugins install https://github.com/infino-ai/hermes-infino/tree/main/hermes_infino --enable --yes-deps
```

**3. Add the Infino tools**, with the two paths from step 1: the server, and the commands beside it that cut long messages.

```bash
hermes config set mcp_servers.infino.command hermes
hermes config set mcp_servers.infino.args '["infino", "mcp"]'
hermes config set mcp_servers.infino.env.INFINO_TOOLS "$HOME/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/index.js"
hermes config set mcp_servers.infino.env.INFINO_CLIENT "$HOME/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/cli.js"
hermes config set mcp_servers.infino.connect_timeout 120
hermes config set mcp_servers.infino.supports_parallel_tool_calls true
```

Then have Hermes work from Infino: the tools' whole descriptions up front (Hermes's tool search off), Infino as the [context engine](context.md), and conversations and traces found by meaning as well as by their words.

```bash
hermes config set tools.tool_search.enabled off
hermes config set context.engine infino
hermes config set INFINO_EMBED_TRANSCRIPTS on
```

Hermes starts the tools inside its own environment, with the Node its installer keeps. To use another Node, set `INFINO_NODE` in the same `env` block.

**Upgrading from 0.5.** The tools used to be SuperGrep's own. Run the `npm install` of step 1 again and set `INFINO_TOOLS` and `INFINO_CLIENT` as above. Until `INFINO_TOOLS` is set the tools don't start: `hermes infino status` says why, and so does Hermes's log (`~/.hermes/logs/mcp-stderr.log`). The tools' names changed with the move: see [The Infino tools](tools.md).

**Upgrading an install that has `@infino-ai/code-context`.** Long messages used to be cut by SuperGrep, a second package. That install keeps working as it is. To move it to the one package, run the installer again, or run the `npm install` of step 1, set `INFINO_CLIENT` as above, and remove the old package with `npm uninstall --prefix ~/.hermes/infino-client @infino-ai/code-context`. The chunks are cut the same way by both.

**4. Say who you are.** Teammates read each other's memories, and each memory names its author. The author is the profile's name unless you set one, so on a team where everyone uses the `default` profile, every memory is from "default". Set your name:

```bash
hermes config set INFINO_AUTHOR Dana
```

**5. Start `hermes`.** The first start downloads the embedding model in the background (about 90 MB, once). Until it's ready, recall uses keyword search.

## What `install.sh` checks and does

1. Checks the system (macOS, Linux or WSL), `git` and `curl`, free disk under `$HERMES_HOME` (about 1 GB), and that npm, GitHub and PyPI answer.
2. Finds Hermes (`hermes` on `PATH`, or in `~/.local/bin`), or offers to install it with its installer (without its setup, which step 6 runs), and checks it is 0.22.6 or newer. A release newer than the newest the plugin is tested on gets a warning.
3. Finds Node.js 22.19 or newer (Hermes's own first, then `node` on `PATH`), or asks Hermes to install its Node.
4. Steps 1 to 4 above. Step 4 asks for your full name, defaulting to the one set before, else `$USER`.
5. Runs `hermes infino status` to check the plugin loads, and offers to sign in (`hermes infino login`).
6. If it installed Hermes, offers `hermes setup` to choose a model, then Hermes's gateway service question, last, so Hermes's questions do not stop the install halfway. A run that stops before this step offers it again next time. With `--yes` or without a terminal, it ends by saying to run `hermes setup`.

Hermes's installer runs here without its questions (`--non-interactive`), so this installer asks the two it would have asked first: on a Mac without Apple's Command Line Tools (which give macOS its `git`), it starts Apple's installer and waits for it; on a minimal Linux without `libatomic`, which Hermes's Node needs, it asks for your sudo password so Hermes can install it.

Running it again changes nothing that is already right: the tools are installed again at the same versions, the plugin is reinstalled from main (`--force`), the settings are set to the same values, and the name you gave before is the default.

Options, after `bash -s --` when piped from curl:

| Option | |
| --- | --- |
| `--name NAME` | Your full name, without asking |
| `--yes` | Ask nothing and take every default, for scripts and CI. Installs Hermes if it is missing. |
| `--login`, `--no-login` | Sign in at the end, or don't offer to |
| `--ref REF` | Install the plugin from this branch, tag or commit SHA, pinned to that commit. To try a branch, fetch the installer from it too: `curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/BRANCH/install.sh \| bash -s -- --ref BRANCH`. Run the installer again without `--ref` to go back to main: it unpins the plugin, which then follows main's updates again. |
| `--uninstall` | Remove the plugin, the Infino tools and their settings, offering to sign out first (which revokes this machine's key). This machine's database stays. |
| `--uninstall --purge` | Also delete `$HERMES_HOME/infino`: this machine's copy of memory, conversations and traces |

A [CI workflow](../.github/workflows/install.yml) runs the installer on macOS, Linux and Windows (WSL), on a runner without Hermes: it installs, runs again, and uninstalls.

## Uninstalling by hand

```bash
hermes infino logout                     # revokes this machine's key
hermes plugins remove infino
hermes config unset mcp_servers.infino
rm -rf ~/.hermes/infino-client
rm -rf ~/.hermes/infino                  # only to delete this machine's copy of your data
```

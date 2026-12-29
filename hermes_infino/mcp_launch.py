"""The Infino MCP server as Hermes's tools, reading what this profile reads.

Hermes starts one command for `mcp_servers.infino`:

    mcp_servers:
      infino:
        command: hermes
        args: [infino, mcp]
        env:
          INFINO_TOOLS: <path to the server's dist/index.js>

The server is the Infino MCP server, published on npm as @infino-ai/mcp-server.
It takes every setting from its environment and none on its command line.

`hermes infino mcp` (cli.py) runs `launch` inside Hermes's own environment,
where the plugin's dependencies are installed; a standard Hermes install keeps
that environment at a path that changes with its dependencies, so no fixed
Python path could name it. This file also runs as a script, under a Python
that has the dependencies (a development checkout's venv).

At each start it reads the profile's sign-in and runs the server over the
local database (no account) or the team's cloud database (signed in), so
signing in moves the agent's tools to the cloud at the next start with no
config to edit. The key reaches the server in its environment
(INFINO_API_KEY), never on its command line, where any process could read it.
Hermes hands an MCP server only an allowlist of its environment plus the
entry's `env`, so a deployment that signs in through config names the team
database and the key in that block, as INFINO_FLEET_TEAM_DATABASE and
`INFINO_FLEET_API_KEY: ${INFINO_API_KEY}` (config.FLEET_NAMES): names the
profile's `.env` never sets, so they reach this launcher as the block has them
on every deployment, Remote Config included, and the plugin reads them too.

Before the server starts, the local tables are created: the server writes its
tools' descriptions from the tables' columns once, at its start, and a
first session's plugin may not have made the tables yet.

The server reads the local database with its own copy of the Infino engine,
a later release than the one this plugin writes with (plugin.yaml). It only
reads: the plugin is the one writer.

Run as a script by Hermes, so the plugin's modules are imported under a name
of their own (`hermes_infino_launch`): the folder is named `infino`, and the
Infino engine the local database needs is a package of that name too.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from pathlib import Path

# The server's settings for each mode. No fixed table: the team database may
# hold the team's own data beside the plugin's tables (a mailbox, tickets,
# documents), and the server writes its instructions for every table it
# reaches, searches by meaning and the service's grader included, where a
# fixed table would have them written from conversations alone. In both
# modes it offers no tool that writes
# (INFINO_MCP_READ_ONLY): the plugin writes, the tools read. Signed in, it
# reaches the team database only (INFINO_MCP_SCOPE), not every database the
# key may see, so never the personal one. Not signed in, it is pointed at the
# team tables' folder, and the personal folder beside it is not in its reach.
LOCAL_ENV = {"INFINO_MCP_READ_ONLY": "1"}
# The server's extras every start turns on: `infino_ask`, which the server
# offers only an account with the agent tools. A default the `env` block may
# turn off (INFINO_MCP_ASK: "0"), unlike the settings above.
DEFAULT_ENV = {"INFINO_MCP_ASK": "1"}
CLOUD_ENV = {**LOCAL_ENV, "INFINO_MCP_SCOPE": "database"}
# The setting naming the server's `dist/index.js`, and the one that named the
# tools' server before it (now the chunker alone, chunks.py).
SERVER_ENV = "INFINO_TOOLS"
OLD_SERVER_ENV = "INFINO_CLIENT"
PACKAGE = "hermes_infino_launch"
# Where the server keeps its embedding model's files, under the Hermes home:
# outside its npm package, so reinstalling the tools does not download the
# model again.
MODEL_CACHE_DIR = Path("cache") / "infino" / "embedding-model"
# The local model's files the server reads, laid out under that folder as
# transformers.js keeps them (<model>/<file>): the two large ones the plugin
# downloads itself (embed.py), and two small ones only the server reads.
MODEL_FILES_KEPT = ("onnx/model.onnx", "tokenizer.json")
MODEL_FILES_SMALL = ("config.json", "tokenizer_config.json")


def _load_plugin():
    """The plugin's package, imported from this file's folder under PACKAGE."""
    here = Path(__file__).resolve().parent
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(PACKAGE, here / "__init__.py",
                                                      submodule_search_locations=[str(here)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return importlib.import_module(f"{PACKAGE}.config"), importlib.import_module(f"{PACKAGE}.local")


def server_command(settings, server_js: str, node: str, local_db: str) -> tuple[list[str], dict[str, str]]:
    """The server's command line and the environment it adds, for `settings`;
    `local_db` is the team tables' local database, which it reads in local mode.
    Everything the server is told is in the environment: the command line
    names the program alone."""
    if settings.signed_in:
        env = {**CLOUD_ENV, "INFINO_MCP_URI": f"{settings.url.rstrip('/')}/{settings.team_database}",
               "INFINO_API_KEY": settings.api_key}
        # A platform named with http:// is a self-hosted install on a private
        # network with no TLS: the plugin already sends the key to it over
        # http, and the server refuses http:// to any host but this machine
        # unless told it may (INFINO_MCP_ALLOW_HTTP), so it is told.
        if settings.url.lower().startswith("http://"):
            env["INFINO_MCP_ALLOW_HTTP"] = "1"
    else:
        env = {**LOCAL_ENV, "INFINO_MCP_URI": local_db}
    return [node, server_js], env


def node_command() -> str:
    """INFINO_NODE, else the Node Hermes's installer keeps, else `node` on PATH."""
    if os.environ.get("INFINO_NODE"):
        return os.environ["INFINO_NODE"]
    try:  # inside Hermes only; a script run outside it has no hermes_constants
        from hermes_constants import with_hermes_node_path
    except ImportError:
        return "node"
    return shutil.which("node", path=with_hermes_node_path({"PATH": ""})["PATH"]) or "node"


def no_server(env) -> str:
    """Why the tools do not start with the settings in `env`, which lacks
    SERVER_ENV: what the launcher stops with, and what `hermes infino status`
    says of an install from before the tools moved (cli.py)."""
    before = (f" {OLD_SERVER_ENV} is set, by an install from before the tools moved to that package: it "
              "still cuts long text into chunks, and no longer runs the tools." if env.get(OLD_SERVER_ENV) else "")
    return (f"{SERVER_ENV} is not set: the path to the Infino MCP server's dist/index.js "
            f"(npm install @infino-ai/mcp-server, then name the file in the `env` block).{before}")


def model_env(settings, embed=None) -> dict[str, str]:
    """How the server keeps and loads its local embedding model, which embeds
    a question for a search by meaning on this machine's database and on a
    cloud table this machine embeds for (`local_embedding`). Its files are
    kept under the Hermes home (INFINO_MCP_EMBED_CACHE), linked to the copy
    the plugin downloaded where there is one (link_model), so the server
    downloads nothing. It is loaded as the server starts
    (INFINO_MCP_EMBED_WARM), so the first search does not wait for it, where
    the server will embed: on this machine's database, or where the plugin
    has the model, which it downloads only for a cloud table it embeds for. On
    an account the cloud embeds for, nothing is loaded or downloaded. These
    are defaults the `env` block may override; a server too old to know them
    ignores them."""
    cache = settings.home / MODEL_CACHE_DIR
    env = {"INFINO_MCP_EMBED_CACHE": str(cache)}
    if link_model(cache, embed) or not settings.signed_in:
        env["INFINO_MCP_EMBED_WARM"] = "1"
    return env


def link_model(cache: Path, embed=None) -> bool:
    """Lay the plugin's downloaded copy of its embedding model out under
    `cache` as the server reads it: links to the large files, and the small
    ones fetched beside them. Whether every file is there; False, changing
    nothing, when the plugin has not downloaded the model (the server then
    downloads it, if it needs it)."""
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        return False
    model = embed.MODEL if embed is not None else "Xenova/all-MiniLM-L6-v2"
    target = cache / model
    try:
        kept = {f: Path(hf_hub_download(model, f, local_files_only=True)) for f in MODEL_FILES_KEPT}
    except Exception:
        return False
    try:
        for name in MODEL_FILES_KEPT + MODEL_FILES_SMALL:
            dest = target / name
            if dest.exists():
                continue
            source = kept.get(name) or Path(hf_hub_download(model, name))
            dest.parent.mkdir(parents=True, exist_ok=True)
            fresh = dest.with_name(dest.name + ".link")
            fresh.unlink(missing_ok=True)
            fresh.symlink_to(source.resolve())
            os.replace(fresh, dest)
    except Exception:  # offline, or a folder it cannot write: the server fetches what it lacks
        return all((target / name).exists() for name in MODEL_FILES_KEPT + MODEL_FILES_SMALL)
    return True


def _embed_of(config):
    """The plugin's embed module, beside the `config` module launch was given."""
    import importlib

    return importlib.import_module(f"{config.__name__.rsplit('.', 1)[0]}.embed")


def launch(config, local, *, from_config: bool = True) -> None:
    """Create the local tables, then become the server (never returns).

    Hermes starts this process with the config's `env` block as its
    environment. As `hermes infino mcp`, it is Hermes's own command line, which
    loads the profile's `.env` over that environment as it starts: the block's
    fleet names (config.FLEET_NAMES), which `.env` never sets, still hold what
    the block says, and its usual names are read from the config, as the
    plugin reads them, where this process can read it (a file; it starts
    without Remote Config's settings). Run as a script (`from_config=False`),
    nothing loads `.env`, and the block is read from the environment Hermes
    gave it."""
    settings = config.load(from_config=from_config)
    store = local.LocalStore.under(config.state_dir(settings.home))
    store.ensure_tables(with_vectors=not settings.signed_in)
    server_js = os.environ.get(SERVER_ENV) or ""
    if not server_js:
        sys.exit(no_server(os.environ))
    argv, env = server_command(settings, server_js, node_command(), str(store.path))
    sys.stdout.flush()
    # The extras and the model's settings are defaults the environment may override; the
    # launcher's own come last: nothing in the environment it was started
    # with widens what the server reaches or lets it write.
    os.execvpe(argv[0], argv, {**DEFAULT_ENV, **model_env(settings, _embed_of(config)), **os.environ, **env})


def main() -> None:
    # Run as a script, this folder is first on the import path, where its
    # modules (config, client, local...) would shadow any library's of the
    # same name; the plugin's are reached through PACKAGE instead.
    here = str(Path(__file__).resolve().parent)
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != Path(here)]
    launch(*_load_plugin(), from_config=False)


if __name__ == "__main__":
    main()

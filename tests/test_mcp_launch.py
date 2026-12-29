"""The tools' launcher: what it starts, with which settings, in each mode."""

from __future__ import annotations

import os
import sys

import pytest
from hermes_cli.env_loader import load_hermes_dotenv
from plugins.config_backends.remote.values import secret_literal_path
from tools.mcp_tool_config import _build_safe_env, _load_mcp_config

from hermes_infino import config, local, mcp_launch, tables

from .helpers import TEAM_DB, sign_in, write_tools_setting

SERVER_JS = "/opt/infino/client/node_modules/@infino-ai/mcp-server/dist/index.js"
NODE = "/opt/node/bin/node"
# A profile's .env left by an earlier setup: the key, as Remote Config asks it
# kept, and a team database from before the fleet's.
LEFT_IN_ENV_FILE = {"INFINO_API_KEY": "test-key", "INFINO_TEAM_DATABASE": "hermes-team"}


def fleet_entry(platform) -> dict:
    """The Infino tools' entry as the README's "Running a fleet" writes it."""
    return {"command": "hermes", "args": ["infino", "mcp"],
            "env": {"INFINO_TOOLS": SERVER_JS, "INFINO_NODE": NODE, "INFINO_FLEET_TEAM_DATABASE": TEAM_DB,
                    "INFINO_FLEET_URL": platform.url, "INFINO_FLEET_API_KEY": "${INFINO_API_KEY}"}}


def become_the_tools(monkeypatch, home_dir) -> None:
    """Turn this process into the Infino tools as Hermes starts them: the
    environment Hermes hands a stdio server (`_build_safe_env` over the entry's
    `env`, read from the config Hermes reads), with the profile's .env loaded
    over it, as `hermes infino mcp` loads it as it starts."""
    started_with = _build_safe_env(_load_mcp_config()["infino"]["env"])
    for name in list(os.environ):
        if name not in started_with:
            monkeypatch.delenv(name)
    for name, value in started_with.items():
        monkeypatch.setenv(name, str(value))
    load_hermes_dotenv(hermes_home=home_dir)


@pytest.fixture
def started(home, monkeypatch):
    """The command the launcher would exec, captured instead."""
    out = {}

    def execvpe(path, argv, env):
        out.update(path=path, argv=argv, env=env)

    monkeypatch.setattr(mcp_launch.os, "execvpe", execvpe)
    home.setenv("INFINO_TOOLS", SERVER_JS)
    home.setenv("INFINO_NODE", NODE)
    for name in SERVER_SETTINGS:  # nothing of this machine's own environment reaches the checks
        home.delenv(name, raising=False)
    return out


# The settings of the server the launcher decides.
SERVER_SETTINGS = ("INFINO_MCP_URI", "INFINO_MCP_TABLE", "INFINO_MCP_TEXT_COLUMN", "INFINO_MCP_SCOPE",
                   "INFINO_MCP_READ_ONLY")


def server_settings(env: dict) -> dict:
    return {k: env[k] for k in SERVER_SETTINGS if k in env}


def test_local_mode_starts_the_server_on_this_machines_database(started, tmp_path):
    mcp_launch.launch(config, local)
    # The server takes no arguments: everything it is told is in its environment.
    assert started["argv"] == [NODE, SERVER_JS]
    # The team tables' folder alone, never the personal one beside it, and no tool that writes.
    assert server_settings(started["env"]) == {"INFINO_MCP_URI": str(tmp_path / "infino" / "db"),
                                               "INFINO_MCP_READ_ONLY": "1"}
    assert started["env"]["INFINO_MCP_URI"] != str(local.LocalStore.under(config.state_dir(tmp_path),
                                                                         local.PERSONAL_DB_DIR).path)
    assert "INFINO_API_KEY" not in started["env"]
    store = local.LocalStore.under(config.state_dir(tmp_path))
    assert set(tables.ALL) <= set(store.list_tables()) and store.has_vectors()


def test_signed_in_through_the_environment_starts_it_on_the_cloud(started, home, platform, tmp_path):
    # Hermes starts the launcher with the config's `env` block as its environment.
    home.setenv("INFINO_API_KEY", "the-key")
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
    home.setenv("INFINO_URL", platform.url + "/")
    mcp_launch.launch(config, local)
    assert started["argv"] == [NODE, SERVER_JS]
    # The tools reach the team database only, and none of them writes.
    assert server_settings(started["env"]) == {"INFINO_MCP_URI": f"{platform.url}/{TEAM_DB}",
                                               "INFINO_MCP_SCOPE": "database", "INFINO_MCP_READ_ONLY": "1"}
    # The key is in the environment, never on the command line.
    assert started["env"]["INFINO_API_KEY"] == "the-key" and "the-key" not in " ".join(started["argv"])
    assert not local.LocalStore.under(config.state_dir(tmp_path)).has_vectors()


@pytest.mark.parametrize("url, allowed", [("http://10.128.0.50:9100", "1"), ("https://api.platform.infino.ws", None)])
def test_a_platform_named_with_http_lets_the_server_use_http(started, home, url, allowed):
    """A self-hosted install on a private network serves plain http on a
    private address; the server refuses that unless told it may, and the
    plugin already talks to the URL it was given."""
    home.delenv("INFINO_MCP_ALLOW_HTTP", raising=False)
    home.setenv("INFINO_API_KEY", "the-key")
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
    home.setenv("INFINO_URL", url)
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_URI"] == f"{url}/{TEAM_DB}"
    assert started["env"].get("INFINO_MCP_ALLOW_HTTP") == allowed


@pytest.mark.parametrize("signed_in", [False, True])
def test_the_environment_cannot_widen_what_the_server_reaches(started, home, platform, tmp_path, signed_in):
    """The `env` block reaches the server too (the block may turn on one of its
    extras), but never over the launcher's own settings."""
    if signed_in:
        sign_in(tmp_path, platform)
    home.setenv("INFINO_MCP_URI", f"{platform.url}/someone-elses")
    home.setenv("INFINO_MCP_SCOPE", "account")
    home.setenv("INFINO_MCP_READ_ONLY", "0")
    home.setenv("INFINO_MCP_ASK", "1")
    mcp_launch.launch(config, local)
    env = started["env"]
    assert env["INFINO_MCP_READ_ONLY"] == "1"
    assert env["INFINO_MCP_URI"] == (f"{platform.url}/{TEAM_DB}" if signed_in else str(tmp_path / "infino" / "db"))
    assert env.get("INFINO_MCP_SCOPE") == ("database" if signed_in else "account")
    assert env["INFINO_MCP_ASK"] == "1"


def test_the_ask_tool_is_on_unless_the_block_turns_it_off(started, home):
    """Every start offers `infino_ask` (where the account has the agent
    tools); the `env` block may turn it off."""
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_ASK"] == "1"
    home.setenv("INFINO_MCP_ASK", "0")
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_ASK"] == "0"


def test_the_config_block_wins_over_the_profiles_env_file_for_the_tools_too(started, home, tmp_path):
    """`hermes infino mcp` is Hermes's own command line: as it starts, it loads
    the profile's .env over the environment Hermes started it with (the config
    block). The tools still read the team the block names, as the plugin does."""
    write_tools_setting(tmp_path, f"INFINO_TEAM_DATABASE: {TEAM_DB}")
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)  # the block, as Hermes passes it to the tools
    home.setenv("INFINO_API_KEY", "k")
    (tmp_path / ".env").write_text("INFINO_TEAM_DATABASE=hermes-team\n")  # left by an earlier setup
    load_hermes_dotenv(hermes_home=tmp_path)  # what `hermes` does as it starts
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_URI"].endswith(f"/{TEAM_DB}")
    assert config.load(tmp_path).team_database == TEAM_DB


def test_on_remote_config_the_tools_read_the_settings_the_plugin_reads(started, remote, home, platform, tmp_path,
                                                                       monkeypatch):
    """Hermes on Remote Config: the tools' entry comes from the config service,
    and the tools, started without the service's settings, read none of it
    themselves. They still search the team the plugin writes to."""
    remote.upper = {"memory": {"provider": "infino"}, "mcp_servers": {"infino": fleet_entry(platform)}}
    key_path = ("mcp_servers", "infino", "env", config.FLEET_NAMES[config.KEY_ENV])
    assert secret_literal_path(key_path, "test-key") is not None  # the service takes the key as a reference only
    assert secret_literal_path(key_path, "${INFINO_API_KEY}") is None
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in LEFT_IN_ENV_FILE.items()))
    for name, value in LEFT_IN_ENV_FILE.items():  # Hermes loaded that .env as it started
        home.setenv(name, value)
    plugin = config.load(tmp_path)
    assert (plugin.team_database, plugin.url) == (TEAM_DB, platform.url)
    become_the_tools(monkeypatch, tmp_path)
    assert "HERMES_CONFIG_BACKEND" not in os.environ  # the tools cannot read Remote Config
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_URI"] == f"{plugin.url}/{plugin.team_database}"
    assert started["env"]["INFINO_API_KEY"] == plugin.api_key


def test_signed_in_through_the_sign_in_file(started, platform, tmp_path):
    sign_in(tmp_path, platform)
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_URI"] == f"{platform.url}/{TEAM_DB}" and started["env"]["INFINO_API_KEY"] == "k"


def test_without_the_servers_path_it_stops_with_the_reason(started, monkeypatch):
    monkeypatch.delenv("INFINO_TOOLS")
    with pytest.raises(SystemExit, match="INFINO_TOOLS is not set") as stopped:
        mcp_launch.launch(config, local)
    assert "INFINO_CLIENT" not in str(stopped.value) and started == {}


def test_an_install_from_before_the_move_is_told_what_changed(started, monkeypatch):
    monkeypatch.delenv("INFINO_TOOLS")
    monkeypatch.setenv("INFINO_CLIENT", "/opt/client/dist/cli.js")
    with pytest.raises(SystemExit, match="INFINO_CLIENT is set, by an install from before"):
        mcp_launch.launch(config, local)
    assert started == {}


def test_as_a_script_its_modules_load_under_their_own_name(monkeypatch):
    for name in [n for n in sys.modules if n.startswith(mcp_launch.PACKAGE)]:
        monkeypatch.delitem(sys.modules, name)
    cfg, loc = mcp_launch._load_plugin()
    assert cfg.__name__ == f"{mcp_launch.PACKAGE}.config" and loc.__name__ == f"{mcp_launch.PACKAGE}.local"
    assert cfg is not config  # never the package the test imported
    for name in [n for n in sys.modules if n.startswith(mcp_launch.PACKAGE)]:
        monkeypatch.delitem(sys.modules, name)


@pytest.mark.parametrize("signed_in,linked,warm", [(False, False, True), (True, True, True), (True, False, False)])
def test_the_server_loads_its_model_as_it_starts_where_it_will_embed(started, home, platform, tmp_path, monkeypatch,
                                                                    signed_in, linked, warm):
    # Otherwise the first search by meaning waits for the model's download.
    # Signed in, the server embeds only for a cloud table this machine embeds
    # for, and only then has the plugin downloaded the model: an account the
    # cloud embeds for loads and downloads nothing.
    monkeypatch.setattr(mcp_launch, "link_model", lambda cache, embed=None: linked)
    if signed_in:
        home.setenv("INFINO_API_KEY", "the-key")
        home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
        home.setenv("INFINO_URL", platform.url)
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_EMBED_CACHE"] == str(tmp_path / "cache" / "infino" / "embedding-model")
    assert started["env"].get("INFINO_MCP_EMBED_WARM") == ("1" if warm else None)


def test_the_plugins_model_is_laid_out_for_the_server_with_no_second_download(tmp_path, monkeypatch):
    hub = tmp_path / "hub"
    for name in ("onnx/model.onnx", "tokenizer.json", "config.json", "tokenizer_config.json"):
        (hub / name).parent.mkdir(parents=True, exist_ok=True)
        (hub / name).write_text(name)
    asked = []

    def hf_hub_download(model, name, local_files_only=False):
        asked.append((name, local_files_only))
        return str(hub / name)

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", hf_hub_download)
    cache = tmp_path / "cache"
    assert mcp_launch.link_model(cache)
    model = cache / "Xenova" / "all-MiniLM-L6-v2"
    assert (model / "onnx" / "model.onnx").resolve() == (hub / "onnx" / "model.onnx").resolve()
    assert (model / "config.json").read_text() == "config.json"
    # The large files are only ever looked up on this machine.
    assert ("onnx/model.onnx", True) in asked and ("onnx/model.onnx", False) not in asked
    assert mcp_launch.link_model(cache)  # again: nothing to do


def test_without_the_plugins_model_nothing_is_laid_out(tmp_path, monkeypatch):
    def not_downloaded(model, name, local_files_only=False):
        raise FileNotFoundError(name)

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", not_downloaded)
    assert not mcp_launch.link_model(tmp_path / "cache")
    assert not (tmp_path / "cache").exists()


def test_the_env_block_may_set_how_the_model_is_kept(started, home, tmp_path):
    home.setenv("INFINO_MCP_EMBED_WARM", "0")
    home.setenv("INFINO_MCP_EMBED_CACHE", str(tmp_path / "models"))
    mcp_launch.launch(config, local)
    assert started["env"]["INFINO_MCP_EMBED_WARM"] == "0"
    assert started["env"]["INFINO_MCP_EMBED_CACHE"] == str(tmp_path / "models")


@pytest.mark.parametrize("signed_in", [False, True])
def test_no_table_is_fixed_so_the_instructions_cover_every_table(started, platform, tmp_path, signed_in):
    """The team database may hold the team's own data beside the plugin's
    tables: with no fixed table the server writes its instructions for all of
    them, not from conversations alone."""
    if signed_in:
        sign_in(tmp_path, platform)
    mcp_launch.launch(config, local)
    assert "INFINO_MCP_TABLE" not in started["env"] and "INFINO_MCP_TEXT_COLUMN" not in started["env"]

"""install.sh's own checks, run in bash as the installer runs them."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).resolve().parent.parent / "install.sh"
# Older than the oldest Node the Infino tools take.
OLD_NODE = "18.19.0"
# One they take.
NEW_NODE = "26.12.1"


def fake_node(path: Path, version: str) -> Path:
    """A `node` that only says its version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho v{version}\n")
    path.chmod(0o755)
    return path


def find_node(tmp_path: Path, hermes_home: Path, path_dir: Path) -> str:
    """What install.sh's `find_node` picks: `<version> <path>`, or `none`."""
    script = INSTALL_SH.read_text()
    assert script.rstrip().endswith("\nmain")
    # Its functions alone: everything but the closing `main`.
    functions = tmp_path / "install_functions.sh"
    functions.write_text(script.rstrip()[: -len("main")])
    # Named in the environment, not as an argument: the script reads its own.
    env = {**os.environ, "HERMES_HOME": str(hermes_home), "PATH": f"{path_dir}:/usr/bin:/bin",
           "INSTALL_FUNCTIONS": str(functions)}
    run = subprocess.run(
        ["bash", "-c", 'source "$INSTALL_FUNCTIONS"; if find_node; then echo "$NODE_VERSION $NODE"; else echo none; fi'],
        env=env, capture_output=True, text=True, check=True)
    return run.stdout.strip()


@pytest.mark.parametrize("home", ["home", "home with spaces"])
def test_hermes_own_node_is_found_wherever_its_home_is(tmp_path, home):
    hermes_home = tmp_path / home / ".hermes"
    fake_node(hermes_home / "tools" / "node-20.1.0" / "bin" / "node", "20.1.0")
    managed = fake_node(hermes_home / "tools" / f"node-{NEW_NODE}" / "bin" / "node", NEW_NODE)
    on_path = fake_node(tmp_path / "bin" / "node", OLD_NODE).parent

    assert find_node(tmp_path, hermes_home, on_path) == f"{NEW_NODE} {managed}"


def test_a_node_too_old_everywhere_is_not_taken(tmp_path):
    hermes_home = tmp_path / "home with spaces" / ".hermes"
    fake_node(hermes_home / "tools" / "node-20.1.0" / "bin" / "node", "20.1.0")
    on_path = fake_node(tmp_path / "bin" / "node", OLD_NODE).parent

    assert find_node(tmp_path, hermes_home, on_path) == "none"


def test_the_node_on_path_is_taken_when_hermes_has_none(tmp_path):
    hermes_home = tmp_path / "home with spaces" / ".hermes"
    on_path = fake_node(tmp_path / "bin" / "node", NEW_NODE)

    assert find_node(tmp_path, hermes_home, on_path.parent) == f"{NEW_NODE} {on_path}"


def test_a_ref_that_is_no_name_or_sha_is_refused_before_anything_runs(tmp_path):
    run = subprocess.run(["bash", str(INSTALL_SH), "--ref", "main; rm -rf /", "--yes"], capture_output=True,
                         text=True, env={**os.environ, "HOME": str(tmp_path), "HERMES_HOME": str(tmp_path / ".hermes")})
    assert run.returncode != 0
    assert "--ref takes a branch, a tag or a commit SHA" in run.stdout + run.stderr
    assert not (tmp_path / ".hermes").exists()


def test_the_network_check_asks_for_small_pages_only():
    # PyPI's whole index (pypi.org/simple/) is ~50 MB: a 20-second check of it
    # failed on ordinary connections, before anything was installed.
    script = INSTALL_SH.read_text()
    check = script[script.index("check_network() {"):script.index("}", script.index("check_network() {"))]
    assert "https://pypi.org/simple/pip/" in check
    assert "https://pypi.org/simple/;" not in check and "https://pypi.org/simple/ " not in check


def hermes_argv(tmp_path: Path, hermes_home: Path, *argv: str) -> str:
    """The arguments install.sh's `run_hermes` gives `hermes` for `argv`."""
    script = INSTALL_SH.read_text()
    functions = tmp_path / "install_functions.sh"
    functions.write_text(script.rstrip()[: -len("main")])
    hermes = tmp_path / "bin" / "hermes"
    hermes.parent.mkdir(parents=True, exist_ok=True)
    hermes.write_text('#!/bin/sh\necho "$@"\n')
    hermes.chmod(0o755)
    # Named in the environment, not as arguments: the script parses its own.
    env = {**os.environ, "HERMES_HOME": str(hermes_home), "INSTALL_FUNCTIONS": str(functions),
           "FAKE_HERMES": str(hermes), "HERMES_ARGV": " ".join(argv)}
    run = subprocess.run(["bash", "-c", 'source "$INSTALL_FUNCTIONS"; HERMES="$FAKE_HERMES"; run_hermes $HERMES_ARGV'],
                         env=env, capture_output=True, text=True, check=True)
    return run.stdout.strip()


def test_hermes_is_told_the_default_profile_when_another_is_sticky(tmp_path):
    # `hermes profile use dana` makes every bare `hermes` act on dana, while the
    # installer's paths are the default profile's: a mix removed dana's plugin
    # and the default profile's tools.
    root = tmp_path / ".hermes"
    root.mkdir()
    (root / "active_profile").write_text("dana\n")
    assert hermes_argv(tmp_path, root, "plugins", "remove", "infino") == "-p default plugins remove infino"


@pytest.mark.parametrize("sticky", [None, "default\n", ""])
def test_hermes_is_run_as_it_is_when_the_default_profile_is_active(tmp_path, sticky):
    root = tmp_path / ".hermes"
    root.mkdir()
    if sticky is not None:
        (root / "active_profile").write_text(sticky)
    assert hermes_argv(tmp_path, root, "config", "path") == "config path"


def test_a_hermes_home_that_names_a_profile_is_left_to_hermes(tmp_path):
    # Hermes takes a HERMES_HOME under profiles/ as that profile, sticky or not.
    root = tmp_path / ".hermes"
    (root / "profiles" / "dana").mkdir(parents=True)
    (root / "active_profile").write_text("ravi\n")
    assert hermes_argv(tmp_path, root / "profiles" / "dana", "config", "path") == "config path"


def npm_calls(tmp_path: Path, old_chunker: bool) -> list[str]:
    """The npm calls and configuration step of install.sh's `install`."""
    script = INSTALL_SH.read_text()
    assert script.rstrip().endswith("\nmain")
    functions = tmp_path / "install_functions.sh"
    functions.write_text(script.rstrip()[: -len("main")])
    hermes_home = tmp_path / ".hermes"
    client_dir = hermes_home / "infino-client"
    log = tmp_path / "npm.log"
    npm = tmp_path / "bin" / "npm"
    npm.parent.mkdir(parents=True, exist_ok=True)
    npm.write_text('#!/bin/sh\necho "$*" >> "$FAKE_NPM_LOG"\n')
    npm.chmod(0o755)
    dist = client_dir / "node_modules" / "@infino-ai" / "mcp-server" / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.js").write_text("")
    (dist / "cli.js").write_text("")
    if old_chunker:
        (client_dir / "node_modules" / "@infino-ai" / "code-context").mkdir(parents=True)
    env = {**os.environ, "HERMES_HOME": str(hermes_home), "INSTALL_FUNCTIONS": str(functions),
           "FAKE_NPM": str(npm), "FAKE_NPM_LOG": str(log)}
    command = (
        'source "$INSTALL_FUNCTIONS"; '
        'detect_platform() { :; }; check_tools() { :; }; check_disk() { :; }; '
        'check_network() { :; }; ensure_hermes() { :; }; ensure_node() { :; }; '
        'install_plugin() { :; }; '
        'configure_tools() { echo configure_tools >> "$FAKE_NPM_LOG"; }; '
        'configure_agent() { :; }; '
        'set_name() { :; }; check_install() { :; }; offer_login() { :; }; setup_hermes() { :; }; '
        'NPM="$FAKE_NPM"; install')
    subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True, check=True)
    return log.read_text().splitlines()


def test_an_installed_old_chunker_package_is_uninstalled(tmp_path):
    calls = npm_calls(tmp_path, old_chunker=True)
    uninstall = next(i for i, call in enumerate(calls) if call.startswith("uninstall"))
    assert calls[uninstall] == (
        f"uninstall --prefix {tmp_path / '.hermes' / 'infino-client'} "
        "--no-audit --no-fund --loglevel=error @infino-ai/code-context")
    assert calls.index("configure_tools") < uninstall


def test_no_old_chunker_package_means_no_uninstall(tmp_path):
    calls = npm_calls(tmp_path, old_chunker=False)
    assert any(call.startswith("install ") for call in calls)
    assert "configure_tools" in calls
    assert not any(call.startswith("uninstall") for call in calls)


def hermes_calls(tmp_path: Path, *steps: str) -> list[str]:
    """What install.sh asks `hermes` to do in `steps`, one line a call."""
    script = INSTALL_SH.read_text()
    functions = tmp_path / "install_functions.sh"
    functions.write_text(script.rstrip()[: -len("main")])
    log = tmp_path / "hermes.log"
    hermes = tmp_path / "bin" / "hermes"
    hermes.parent.mkdir(parents=True, exist_ok=True)
    hermes.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    hermes.chmod(0o755)
    home = tmp_path / ".hermes"
    home.mkdir(exist_ok=True)
    env = {**os.environ, "HERMES_HOME": str(home), "INSTALL_FUNCTIONS": str(functions), "FAKE_HERMES": str(hermes)}
    subprocess.run(["bash", "-c", 'source "$INSTALL_FUNCTIONS"; HERMES="$FAKE_HERMES"; ' + "; ".join(steps)],
                   env=env, capture_output=True, text=True, check=True)
    return log.read_text().splitlines()


def test_the_install_sets_hermes_up_to_work_from_infino(tmp_path):
    """The settings every install gets: the Infino tools' calls in parallel,
    their whole descriptions up front, Infino as the context engine, and
    conversations and traces found by meaning."""
    calls = hermes_calls(tmp_path, "configure_tools", "configure_agent")
    for setting in ("config set mcp_servers.infino.supports_parallel_tool_calls true",
                    "config set tools.tool_search.enabled off",
                    "config set context.engine infino",
                    "config set INFINO_EMBED_TRANSCRIPTS on"):
        assert setting in calls


def test_the_uninstall_puts_back_what_the_install_set(tmp_path):
    calls = hermes_calls(tmp_path, 'find_hermes() { HERMES="$FAKE_HERMES"; }', "ASSUME_YES=true", "uninstall")
    for key in ("context.engine", "tools.tool_search.enabled", "INFINO_EMBED_TRANSCRIPTS", "mcp_servers.infino"):
        assert f"config unset {key}" in calls

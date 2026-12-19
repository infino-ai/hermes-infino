"""`hermes infino status | login | sync`, as a person at a terminal runs them."""

from __future__ import annotations

import argparse
import io
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_infino import cli, config, embed, mcp_launch, tables
from hermes_infino import client as client_mod

from .helpers import (PERSONAL_DB, TEAM_DB, fake_embed, local, make_manager, personal_rows, sign_in,
                      write_tools_setting)

# An Infino account the fake platform knows, and its password.
EMAIL = "dana@example.com"
PASSWORD = "correct horse battery staple"
# Seconds a command run beside another is given to finish, had nothing held it off.
BESIDE_S = 2.0
# A port nothing listens on.
DEAD_URL = "http://127.0.0.1:9"
# A platform URL written without its scheme.
NO_SCHEME_URL = "api.platform.infino.ws"
# A row carrying this text is refused by the fake platform, when told to.
REFUSED_TEXT = "refuse-this-row"
# "Too large": a refusal that sets the row aside rather than stopping the sync.
TOO_LARGE = 413
# The plugin's description, which Hermes shows atop `hermes infino --help`.
PLUGIN_DESCRIPTION = next(line.split(":", 1)[1].strip().strip('"')
                          for line in (Path(cli.__file__).parent / "plugin.yaml").read_text().splitlines()
                          if line.startswith("description:"))


def run(*argv: str) -> int:
    parser = argparse.ArgumentParser()
    cli.register_cli(parser)
    return cli.infino_command(parser.parse_args(list(argv)))


@pytest.fixture
def terminal(monkeypatch):
    """A terminal whose person gives `answers` to the questions, in order (the
    last one again after that), and `password` to every hidden one."""
    def at(*answers: str, password: str = PASSWORD):
        queue = list(answers)
        monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr("builtins.input", lambda _q: queue.pop(0) if len(queue) > 1 else queue[0])
        monkeypatch.setattr(cli.getpass, "getpass", lambda _q: password)
    return at


@pytest.fixture
def no_terminal(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "team.key"
    path.write_text("team-key\n")
    return path


def test_no_action_is_status(home, capsys):
    assert run() == 0
    assert "signed in        no" in capsys.readouterr().out


def test_status_counts_what_is_kept_here(home, tmp_path, capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "the deploy freeze starts December 20"})
    m.handle_tool_call("infino_remember", {"content": "my dentist is Tuesday", "scope": "personal"})
    assert run("status") == 0
    out = capsys.readouterr().out
    team, personal = out.split("\npersonal ", 1)  # the person's own tables come second
    assert "memory         1 rows" in team
    assert "memory         1 rows" in personal and "conversations  0 rows" in personal
    assert "memory vectors on (local model)" in out


@pytest.mark.parametrize("signed_in", [False, True])
def test_status_says_why_the_tools_of_an_install_from_before_the_move_do_not_start(home, platform, tmp_path, capsys,
                                                                                  signed_in):
    """An upgrade from 0.5 has INFINO_CLIENT in the tools' block and no
    INFINO_TOOLS: the launcher stops, and Hermes shows its reason only in a
    log. `status` gives the launcher's own words."""
    if signed_in:
        sign_in(tmp_path, platform)
    write_tools_setting(tmp_path, "INFINO_CLIENT: /opt/client/dist/cli.js")
    assert run("status") == 0
    out = capsys.readouterr().out
    said_by_the_launcher = mcp_launch.no_server({"INFINO_CLIENT": "/opt/client/dist/cli.js"})
    assert "INFINO_TOOLS is not set" in said_by_the_launcher and "INFINO_CLIENT is set" in said_by_the_launcher
    assert f"tools            not started: {said_by_the_launcher}" in out
    # With the server's path set, or on an install that never had the tools, there is nothing to say.
    (tmp_path / "config.yaml").write_text(
        "mcp_servers:\n  infino:\n    command: hermes\n    env:\n"
        "      INFINO_CLIENT: /opt/client/dist/cli.js\n      INFINO_TOOLS: /opt/server/dist/index.js\n")
    assert run("status") == 0 and "not started" not in capsys.readouterr().out
    (tmp_path / "config.yaml").unlink()
    assert run("status") == 0 and "not started" not in capsys.readouterr().out


def test_status_signed_in_says_how_far_behind_the_cloud_is(home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform)
    m, _ = make_manager(tmp_path)
    capsys.readouterr()
    assert run("status") == 0
    out = capsys.readouterr().out
    assert f"signed in        {platform.url} / {TEAM_DB}, from the sign-in" in out
    assert f"rows not in {TEAM_DB} yet" in out
    assert "personal memory stays on this machine" in out


def test_status_shows_why_the_last_sync_stopped(home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform)
    _, p = make_manager(tmp_path)
    p._backend.local.append(tables.MEMORY, [{"content": "x"}])
    platform.failed_appends = 1
    with pytest.raises(Exception):
        p._backend.mirror.sync(wait=True)
    run("status")
    assert "last sync        stopped: InfinoError: HTTP 500" in capsys.readouterr().out


def _status_after_a_sync(tmp_path, platform, capsys) -> str:
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "deploys go out on Tuesdays"})
    sign_in(tmp_path, platform)
    assert run("sync") == 0
    capsys.readouterr()
    assert run("status") == 0
    return capsys.readouterr().out


def test_status_says_the_cloud_searches_memory_by_vector(home, platform, tmp_path, capsys):
    out = _status_after_a_sync(tmp_path, platform, capsys)
    assert "memory search  keyword and vector (the cloud embeds memories)" in out


def test_status_says_when_this_machine_embeds_for_the_cloud(home, platform, tmp_path, capsys):
    # An account the platform gives no embeddings: `memory` is made with the
    # column this machine fills, and status must not claim the cloud embeds.
    platform.no_embedder = True
    out = _status_after_a_sync(tmp_path, platform, capsys)
    assert "memory search  keyword and vector (this machine embeds memories" in out
    assert "the cloud embeds" not in out


def _remembered_then_signed_in_without_the_model(tmp_path, platform, monkeypatch, load) -> None:
    """A memory kept before sign-in, on an account the platform embeds nothing
    for, in a process whose local model is not loaded: `load` stands in for
    loading it, and nothing is downloaded yet."""
    platform.no_embedder = True
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "deploys go out on Tuesdays"})
    sign_in(tmp_path, platform)
    embed.use(None)
    monkeypatch.setattr(embed, "_load", load)
    monkeypatch.setattr(embed, "cached", lambda: False)


def test_sync_loads_the_model_this_machine_embeds_with_before_it_pushes(home, platform, tmp_path, capsys,
                                                                        monkeypatch):
    # A one-shot process ends before a background load would: sync loads the
    # model first, so the rows it embeds go now, not never.
    _remembered_then_signed_in_without_the_model(tmp_path, platform, monkeypatch, lambda: fake_embed)
    assert run("sync") == 0
    out = capsys.readouterr().out
    assert "Downloading the embedding model" in out
    assert "(1 rows pushed)" in out and "could not load" not in out
    [row] = platform.rows(TEAM_DB, tables.MEMORY)
    assert row[tables.LOCAL_EMBEDDING_COLUMN] == fake_embed(["deploys go out on Tuesdays"])[0]


def test_sync_says_the_rows_wait_when_the_model_cannot_load_and_status_counts_them(home, platform, tmp_path,
                                                                                   capsys, monkeypatch):
    def offline():
        raise OSError("no network")

    _remembered_then_signed_in_without_the_model(tmp_path, platform, monkeypatch, offline)
    monkeypatch.setattr(embed, "cached", lambda: False)
    assert run("sync") == 1
    out = capsys.readouterr().out
    assert "The cloud has everything kept here (" not in out
    assert "the embedding model could not load (no network); `hermes infino sync` tries again" in out
    assert platform.rows(TEAM_DB, tables.MEMORY) == []
    assert run("status") == 0
    out = capsys.readouterr().out
    assert f"memory         1 rows not in {TEAM_DB} yet (they wait for the local model: below)" in out
    assert "local model    not downloaded yet" in out


def test_rows_waiting_for_the_cloud_are_not_said_to_wait_for_the_model(home, platform, tmp_path, capsys,
                                                                        monkeypatch):
    # The model is downloaded; the rows wait because the cloud did not take
    # them. `status` must not send the person after the model.
    def offline():
        raise OSError("no network")

    _remembered_then_signed_in_without_the_model(tmp_path, platform, monkeypatch, offline)
    run("sync")
    monkeypatch.setattr(embed, "cached", lambda: True)
    capsys.readouterr()
    assert run("status") == 0
    out = capsys.readouterr().out
    assert f"memory         1 rows not in {TEAM_DB} yet" in out
    assert "they wait for the local model" not in out
    assert "local model    downloaded" in out
    assert "next sync" in " ".join(out.split()) and "embeds the waiting rows" not in out  # not blamed on the model


def test_status_before_the_first_sync_does_not_guess_the_cloud_search(home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform)
    capsys.readouterr()
    assert run("status") == 0
    assert "memory search  not known yet (the first sync makes the table)" in capsys.readouterr().out


def test_status_still_answers_when_the_cloud_cannot_be_reached(home, tmp_path, capsys):
    sign_in(tmp_path, SimpleNamespace(url=DEAD_URL))
    capsys.readouterr()
    assert run("status") == 0
    out = capsys.readouterr().out
    assert "memory search  unknown (could not reach the platform" in out
    assert "rows not in" in out


def test_sync_without_an_account_says_so(home, capsys):
    assert run("sync") == 0
    assert "Not signed in" in capsys.readouterr().out


def test_sync_pushes_and_reports(home, platform, tmp_path, capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "kept before sign-in"})
    sign_in(tmp_path, platform)
    assert run("sync") == 0
    assert "(1 rows pushed)" in capsys.readouterr().out
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["kept before sign-in"]


def test_sync_moves_an_older_versions_personal_memory_before_it_pushes(home, platform, tmp_path):
    sign_in(tmp_path, platform)
    # A personal memory as an older version kept it: in the team's local table.
    team = local(tmp_path)
    team.ensure_tables(with_vectors=False)
    team.append(tables.MEMORY, [{tables.ROW_ID: "p1", "content": "my salary", "scope": "personal"}])
    assert run("sync") == 0
    assert [r for r in platform.rows(TEAM_DB, tables.MEMORY)
            if r[tables.ROW_ID] == "p1" or r["scope"] == "personal"] == []
    assert [r["content"] for r in personal_rows(tmp_path)] == ["my salary"]


def test_sync_reports_a_cloud_that_stops_accepting(home, platform, tmp_path, capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "x"})
    sign_in(tmp_path, platform)
    platform.failed_appends = 1
    assert run("sync") == 1
    assert "`hermes infino sync` resumes" in capsys.readouterr().err


def test_login_when_already_signed_in_changes_nothing(home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform)
    assert run("login") == 0
    out = capsys.readouterr().out
    assert "Already signed in" in out and platform.trials == 0 and platform.minted == {}
    assert "hermes infino logout" in out and "hermes infino rotate" in out


def test_login_with_a_given_key_and_yes_needs_no_terminal(home, platform, tmp_path, no_terminal, key_file):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "kept before sign-in"})
    assert run("login", "--url", platform.url, "--api-key-file", str(key_file), "--team-database", TEAM_DB, "--yes") == 0
    creds = config.read_credentials(tmp_path)
    assert (creds["api_key"], creds["team_database"], creds["url"]) == ("team-key", TEAM_DB, platform.url)
    assert platform.trials == 0 and "team-key" in platform.keys_seen
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["kept before sign-in"]


def test_login_with_a_given_key_asks_without_yes(home, platform, tmp_path, no_terminal, key_file):
    assert run("login", "--url", platform.url, "--api-key-file", str(key_file), "--team-database", TEAM_DB) == 1
    assert config.read_credentials(tmp_path) == {}


def test_login_with_a_key_the_platform_refuses_stores_nothing(home, platform, tmp_path, no_terminal, key_file, capsys):
    platform.valid_keys = {"some-other-key"}
    assert run("login", "--url", platform.url, "--api-key-file", str(key_file), "--team-database", TEAM_DB, "--yes") == 1
    assert "HTTP 401" in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {}


@pytest.mark.parametrize("held", ['INFINO_API_KEY=team-key', '{"api_key": "team-key"}', '"team-key"',
                                  'team-key\nsomething else'])
def test_a_key_file_holding_more_than_the_key_is_refused_unquoted(home, platform, tmp_path, no_terminal, capsys,
                                                                   held):
    path = tmp_path / "team.key"
    path.write_text(held)
    assert run("login", "--url", platform.url, "--api-key-file", str(path), "--team-database", TEAM_DB, "--yes") == 1
    err = capsys.readouterr().err
    assert "the API key alone" in err and "team-key" not in err  # a key is never printed
    assert config.read_credentials(tmp_path) == {} and platform.requests == []


def test_login_without_a_terminal_or_a_key_makes_nothing(home, platform, tmp_path, no_terminal, capsys):
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 1
    assert "--api-key-file" in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {} and platform.requests == []


def test_login_with_an_account_mints_a_key_for_this_machine_and_its_databases(home, platform, tmp_path, terminal,
                                                                               capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "kept before sign-in"})
    platform.add_account(EMAIL, PASSWORD)
    terminal("1", EMAIL, "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    creds = config.read_credentials(tmp_path)
    personal = cli._personal_name_of(TEAM_DB, platform.accounts[EMAIL]["user_id"])
    assert creds["personal_database"] == personal and creds["email"] == EMAIL
    (key_id, minted), = platform.minted.items()
    assert creds["api_key"] == minted["api_key"] and cli.key_id_of(creds["api_key"]) == key_id
    # Named for this machine; it reads, writes and makes the team's and the person's databases, and no other.
    assert minted["name"] == creds["key_name"] == cli.key_name() and minted["name"].startswith("hermes-")
    assert minted["capabilities"] == ["read", "write", "manage"]
    for database, reaches in ((TEAM_DB, True), (personal, True), ("someone-elses", False),
                              (TEAM_DB + "x", False), (TEAM_DB + cli.PERSONAL_PART + "0" * 8, False)):
        assert platform.key_reaches(minted["api_key"], database) is reaches
    assert set(platform.databases) == {TEAM_DB, personal}
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["kept before sign-in"]
    assert f"Made the API key {cli.key_name()}" in capsys.readouterr().out


def test_login_with_an_email_asks_only_for_the_password(home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    assert config.read_credentials(tmp_path)["api_key"].startswith("inf_")


def test_signing_in_on_another_machine_finds_the_same_personal_database(home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    first = config.read_credentials(tmp_path)
    config.remove_credentials(tmp_path)  # as another machine starts out
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    again = config.read_credentials(tmp_path)
    assert again["personal_database"] == first["personal_database"] and again["api_key"] != first["api_key"]
    assert set(platform.databases) == {TEAM_DB, first["personal_database"]}
    assert len(platform.minted) == 2  # a key for each machine


def test_another_person_on_the_team_gets_another_personal_database(home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, PASSWORD)
    platform.add_account("lee@example.com", PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    first = personal_database_of(tmp_path)
    config.remove_credentials(tmp_path)
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", "lee@example.com") == 0
    second = personal_database_of(tmp_path)
    assert second != first
    lee = config.read_credentials(tmp_path)["api_key"]
    assert platform.key_reaches(lee, second) and not platform.key_reaches(lee, first)


def test_a_password_is_sent_as_typed_spaces_and_all(home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, f" {PASSWORD} ")
    terminal("y", password=f" {PASSWORD} ")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    assert platform.wrong_passwords == 0 and config.read_credentials(tmp_path)["api_key"].startswith("inf_")


def test_a_wrong_password_is_asked_again_then_nothing_is_made(home, platform, tmp_path, terminal, capsys):
    platform.add_account(EMAIL, PASSWORD)
    terminal("y", password="not it")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 1
    assert platform.wrong_passwords == cli.PASSWORD_TRIES
    assert "did not match" in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {} and platform.minted == {} and platform.databases == {}


def test_a_platform_without_passwords_points_to_a_key(home, platform, tmp_path, terminal, capsys):
    platform.password_enabled = False
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 1
    err = capsys.readouterr().err
    assert "takes no password sign-in" in err and "--api-key-file" in err
    assert config.read_credentials(tmp_path) == {}


@pytest.mark.parametrize("status, said", [(402, "payment method"), (403, "member's role")])
def test_a_key_the_platform_will_not_mint_leaves_nothing_saved(home, platform, tmp_path, terminal, capsys, status,
                                                               said):
    platform.add_account(EMAIL, PASSWORD)
    platform.mint_status = status
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 1
    assert said in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {}


def test_an_empty_email_takes_a_pasted_key(home, platform, tmp_path, terminal):
    terminal("1", "", "y", password=" team-key\n")  # what pasting leaves around a key is not part of it
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    creds = config.read_credentials(tmp_path)
    assert creds["api_key"] == "team-key" and "key_name" not in creds and platform.minted == {}


def test_no_choice_makes_nothing(home, platform, tmp_path, terminal, capsys):
    terminal("maybe")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 1
    assert config.read_credentials(tmp_path) == {} and platform.requests == []


def test_a_new_account_is_made_only_when_chosen_and_its_link_followed(home, platform, tmp_path, terminal, capsys,
                                                                      monkeypatch):
    answers = ["2", "y", EMAIL]
    linked = []

    def person(question):
        if question.startswith("Press Enter"):
            # Nothing signs in before the person has chosen a password at the mailed link.
            assert platform.sessions == {} and platform.wrong_passwords == 0
            platform.add_account(EMAIL, PASSWORD)
            linked.append(question)
            return ""
        return answers.pop(0) if answers else ""

    terminal()
    monkeypatch.setattr("builtins.input", person)
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    assert len(linked) == 1 and platform.wrong_passwords == 0
    assert platform.signups == [EMAIL]
    assert f"sent a link to {EMAIL}" in capsys.readouterr().out
    assert config.read_credentials(tmp_path)["api_key"].startswith("inf_")


def test_a_new_account_where_addresses_are_taken_on_trust(home, platform, tmp_path, terminal):
    platform.verify_email = False
    terminal("2", "y", EMAIL)
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    assert platform.accounts[EMAIL]["password"] == PASSWORD
    assert config.read_credentials(tmp_path)["email"] == EMAIL


def test_a_new_account_where_the_platform_gives_free_accounts(home, platform, tmp_path, terminal):
    platform.password_enabled = False
    terminal("2", "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    assert platform.trials == 1 and config.read_credentials(tmp_path)["api_key"] == "trial-key-1"


@pytest.mark.parametrize("status", [404, 405, 501])
def test_a_platform_with_no_sign_in_settings_route_gives_a_free_account(home, platform, tmp_path, terminal, status):
    platform.auth_config_status = status
    terminal("2", "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    assert platform.trials == 1 and config.read_credentials(tmp_path)["api_key"] == "trial-key-1"


@pytest.mark.parametrize("status", [500, 503, 401])
def test_a_platform_that_fails_to_say_how_to_sign_in_makes_no_account(home, platform, tmp_path, terminal, capsys,
                                                                       status):
    platform.auth_config_status = status
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--new-account", "--email", EMAIL) == 1
    assert "the platform refused" in capsys.readouterr().err
    assert platform.trials == 0 and platform.signups == [] and platform.minted == {}
    assert config.read_credentials(tmp_path) == {}


@pytest.mark.parametrize("status, why", [(501, "makes no accounts from here"), (404, "makes no accounts from here"),
                                         (409, "already gave this network its trial account")])
def test_login_where_no_free_account_is_given_says_so(home, platform, tmp_path, terminal, capsys, status, why):
    platform.password_enabled = False
    platform.trial_status = status
    terminal("2", "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 1
    err = capsys.readouterr().err
    assert why in err and "nothing was sent" in err
    assert config.read_credentials(tmp_path) == {}


def test_login_keeps_a_personal_database(home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL,
               "--personal-database", "me") == 0
    assert config.read_credentials(tmp_path)["personal_database"] == "me"
    assert set(platform.databases["me"]) == {*tables.PERSONAL, *tables.CLOUD_ONLY}


def test_a_sign_in_stopped_after_its_key_is_made_keeps_its_personal_database(home, platform, tmp_path, terminal,
                                                                              monkeypatch, capsys):
    ensure = cli.InfinoClient.ensure_database
    failures = [cli.InfinoError(500, "try again")]  # the team database, just after the key is saved

    def fails_once(client, name):
        if failures:
            raise failures.pop()
        return ensure(client, name)

    monkeypatch.setattr(cli.InfinoClient, "ensure_database", fails_once)
    platform.add_account(EMAIL, PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 1
    assert "HTTP 500" in capsys.readouterr().err
    personal = cli._personal_name_of(TEAM_DB, platform.accounts[EMAIL]["user_id"])
    assert personal_database_of(tmp_path) == personal and personal not in platform.databases
    # The next sync makes it with the key already made, and signing in again mints none.
    assert run("sync") == 0
    assert set(platform.databases[personal]) == {*tables.PERSONAL, *tables.CLOUD_ONLY}
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    assert personal_database_of(tmp_path) == personal and len(platform.minted) == 1


def test_an_accounts_personal_database_the_platform_refuses_is_not_kept(home, platform, tmp_path, terminal, capsys):
    platform.add_account(EMAIL, PASSWORD)
    personal = cli._personal_name_of(TEAM_DB, platform.accounts[EMAIL]["user_id"])
    platform.refused_databases.add(personal)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    assert personal_database_of(tmp_path) == "" and set(platform.databases) == {TEAM_DB}
    assert "No personal database" in capsys.readouterr().err


def personal_database_of(home_dir) -> str:
    """The personal database a sign-in saved ("" for none)."""
    return config.read_credentials(home_dir).get("personal_database", "")


def login_with_key(platform, key_file, *extra: str) -> int:
    return run("login", "--url", platform.url, "--api-key-file", str(key_file), "--team-database", TEAM_DB, "--yes",
               *extra)


# A key of the platform's shape, whose id (its middle part) the note is kept by.
SHAPED_KEY = "inf_0123456789abcdef_secret1"
OTHER_SHAPED_KEY = "inf_fedcba9876543210_secret2"


@pytest.fixture
def shaped_key_file(tmp_path):
    path = tmp_path / "shaped.key"
    path.write_text(SHAPED_KEY + "\n")
    return path


def test_signing_in_again_with_the_same_key_keeps_its_personal_database(home, platform, tmp_path, no_terminal,
                                                                        shaped_key_file):
    # Before the note, each sign-in made a new personal database and left the
    # last one behind in the cloud.
    key_file = shaped_key_file
    assert login_with_key(platform, key_file) == 0
    first = personal_database_of(tmp_path)
    assert run("logout", "--keep-key") == 0
    assert login_with_key(platform, key_file) == 0
    assert personal_database_of(tmp_path) == first
    assert sorted(platform.databases) == sorted([TEAM_DB, first])


def test_a_noted_personal_database_the_key_cannot_see_is_not_used(home, platform, tmp_path, no_terminal,
                                                                   shaped_key_file):
    key_file = shaped_key_file
    assert login_with_key(platform, key_file) == 0
    first = personal_database_of(tmp_path)
    assert run("logout", "--keep-key") == 0
    del platform.databases[first]  # dropped, or out of this key's reach
    assert login_with_key(platform, key_file) == 0
    second = personal_database_of(tmp_path)
    assert second and second != first


def test_another_team_gets_its_own_personal_database(home, platform, tmp_path, no_terminal, shaped_key_file):
    key_file = shaped_key_file
    assert login_with_key(platform, key_file) == 0
    first = personal_database_of(tmp_path)
    assert run("logout", "--keep-key") == 0
    assert run("login", "--url", platform.url, "--api-key-file", str(key_file), "--team-database", "other-team",
               "--yes") == 0
    second = personal_database_of(tmp_path)
    assert second.startswith("other-team" + cli.PERSONAL_PART) and second != first


def test_a_key_someone_gave_gets_a_personal_database_too(home, platform, tmp_path, no_terminal, key_file, capsys):
    assert login_with_key(platform, key_file) == 0
    personal = personal_database_of(tmp_path)
    assert personal.startswith(TEAM_DB + cli.PERSONAL_PART) and set(platform.databases) == {TEAM_DB, personal}
    assert set(platform.databases[personal]) == {*tables.PERSONAL, *tables.CLOUD_ONLY}
    assert f"Your personal database is '{personal}'" in capsys.readouterr().out


def test_a_rotated_key_keeps_the_personal_database_of_the_key_it_replaced(home, platform, tmp_path, terminal):
    creds = signed_in_with_account(platform, terminal)
    old_id = cli.key_id_of(creds["api_key"])
    config.remember_personal(platform.url, TEAM_DB, old_id, creds["personal_database"], tmp_path)  # a key-file note
    assert run("rotate") == 0
    new = config.read_credentials(tmp_path)
    assert config.remembered_personal(platform.url, TEAM_DB, cli.key_id_of(new["api_key"]),
                                      tmp_path) == creds["personal_database"]


def test_a_password_sign_in_notes_nothing(home, platform, tmp_path, terminal):
    # It names its personal database from the account and never reads a note,
    # so a note would be an entry no sign-in reads.
    creds = signed_in_with_account(platform, terminal)
    assert run("rotate") == 0
    assert not (config.state_dir(tmp_path) / config.PERSONAL_NOTE_FILE).exists()
    assert creds["personal_database"]


def test_a_key_signed_in_with_a_named_personal_database_goes_back_to_it(home, platform, tmp_path, no_terminal,
                                                                        shaped_key_file):
    assert login_with_key(platform, shaped_key_file, "--personal-database", "shared-notes") == 0
    assert run("logout", "--keep-key") == 0
    assert login_with_key(platform, shaped_key_file) == 0
    assert personal_database_of(tmp_path) == "shared-notes"



def test_a_sign_in_with_another_key_gets_a_new_personal_database(home, platform, tmp_path, no_terminal,
                                                                  shaped_key_file):
    assert login_with_key(platform, shaped_key_file) == 0
    first = personal_database_of(tmp_path)
    (config.state_dir(tmp_path) / config.CREDENTIALS_FILE).unlink()  # signed out; someone else signs in
    shaped_key_file.write_text(OTHER_SHAPED_KEY + "\n")
    assert login_with_key(platform, shaped_key_file) == 0
    assert personal_database_of(tmp_path) not in ("", first)


def test_a_key_of_another_shape_gets_a_new_personal_database_each_time(home, platform, tmp_path, no_terminal,
                                                                       key_file):
    # No id to know it by, so nothing is noted for it.
    assert login_with_key(platform, key_file) == 0
    first = personal_database_of(tmp_path)
    (config.state_dir(tmp_path) / config.CREDENTIALS_FILE).unlink()
    assert login_with_key(platform, key_file) == 0
    assert personal_database_of(tmp_path) not in ("", first)


def test_a_new_personal_database_is_never_one_that_exists(home, platform, tmp_path, no_terminal, key_file,
                                                         monkeypatch, capsys):
    monkeypatch.setattr(cli.secrets, "token_hex", lambda n: "0" * 2 * n)
    taken = TEAM_DB + cli.PERSONAL_PART + "0" * 2 * cli.PERSONAL_RANDOM_BYTES
    platform.databases[taken] = {}  # someone else's
    assert login_with_key(platform, key_file) == 0
    assert personal_database_of(tmp_path) == "" and platform.databases[taken] == {}
    assert "No personal database" in capsys.readouterr().err


def test_a_long_team_name_still_makes_a_name_the_platform_takes():
    for name in (cli._new_personal_name("t" * cli.MAX_DATABASE_NAME),
                 cli._personal_name_of("t" * cli.MAX_DATABASE_NAME, "user-1")):
        assert len(name) == cli.MAX_DATABASE_NAME and cli.PERSONAL_PART in name


def test_no_personal_database_keeps_what_is_personal_here(home, platform, tmp_path, no_terminal, key_file, capsys):
    assert login_with_key(platform, key_file, "--no-personal-database") == 0
    assert personal_database_of(tmp_path) == "" and set(platform.databases) == {TEAM_DB}
    assert "nowhere: it stays on this machine" in capsys.readouterr().out


@pytest.mark.parametrize("named", [[], ["--personal-database", "mine"]])
def test_a_personal_database_the_platform_refuses_leaves_the_sign_in_working(home, platform, tmp_path, no_terminal,
                                                                             key_file, capsys, named):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "kept before sign-in"})
    platform.database_limit = 1  # a key that may make no database past the team's
    assert login_with_key(platform, key_file, *named) == 0
    assert personal_database_of(tmp_path) == "" and set(platform.databases) == {TEAM_DB}
    assert "No personal database" in capsys.readouterr().err
    # Without a personal database saved, nothing stops the team's sync.
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["kept before sign-in"]


def test_the_upload_notice_says_what_goes_and_what_stays():
    notice = cli._upload_notice("https://x", TEAM_DB, {"memory": 3, "traces": 9}, new_account=True)
    assert "creates an Infino account on https://x" in notice
    assert f"database '{TEAM_DB}'" in notice and "3 memory, 9 traces" in notice
    assert "personal memory" in notice and "It stays on this machine too." in notice
    assert "nothing yet" in cli._upload_notice("https://x", TEAM_DB, {}, new_account=False)


def test_login_to_an_unreachable_platform_reports_it(home, tmp_path, no_terminal, key_file, capsys):
    assert run("login", "--url", DEAD_URL, "--api-key-file", str(key_file), "--team-database", TEAM_DB, "--yes") == 1
    assert "could not reach the platform" in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {}


def test_login_with_a_key_file_that_is_not_there(home, platform, tmp_path, no_terminal, capsys):
    assert run("login", "--url", platform.url, "--api-key-file", str(tmp_path / "missing.key"),
               "--team-database", TEAM_DB, "--yes") == 1
    assert "cannot use the key file" in capsys.readouterr().err


def test_sync_to_an_unreachable_platform_reports_it(home, tmp_path, capsys):
    config.write_credentials({"url": DEAD_URL, "api_key": "k", "team_database": TEAM_DB}, tmp_path)
    assert run("sync") == 1
    assert "could not reach the platform" in capsys.readouterr().err


def test_sync_names_the_request_the_platform_did_not_answer(home, platform, tmp_path, monkeypatch, capsys):
    def no_answer(client, name):
        raise client_mod._no_answer("POST", f"/v1/create_database/{name}", 20.0)

    monkeypatch.setattr(cli.InfinoClient, "create_database", no_answer)
    sign_in(tmp_path, platform)
    assert run("sync") == 1
    assert f"infino: the platform did not answer POST /v1/create_database/{TEAM_DB} within 20 s" in \
        capsys.readouterr().err


@pytest.mark.parametrize("failure", [urllib.error.URLError("connection reset"), TimeoutError("timed out")])
def test_a_new_accounts_key_is_kept_whatever_stops_the_personal_database(home, platform, tmp_path, terminal,
                                                                         monkeypatch, capsys, failure):
    # The platform gives one trial account per network, and its key only once.
    def fail(client, name):
        raise failure

    monkeypatch.setattr(cli.InfinoClient, "create_database", fail)
    platform.password_enabled = False
    terminal("2", "y")
    code = run("login", "--url", platform.url, "--team-database", TEAM_DB)
    creds = config.read_credentials(tmp_path)
    assert (creds.get("api_key"), creds.get("team_database"), creds.get("url")) == ("trial-key-1", TEAM_DB,
                                                                                    platform.url)
    assert "personal_database" not in creds and "No personal database" in capsys.readouterr().err
    assert code == 0


def test_login_refuses_a_personal_database_that_is_the_team_database(home, platform, tmp_path, no_terminal,
                                                                     key_file, capsys):
    assert login_with_key(platform, key_file, "--personal-database", TEAM_DB) == 1
    assert config.read_credentials(tmp_path) == {} and platform.databases == {}
    assert f"'{TEAM_DB}' is the team database" in capsys.readouterr().err


def test_login_names_the_team_database_already_set(home, platform, tmp_path, no_terminal, key_file, capsys):
    home.setenv("INFINO_TEAM_DATABASE", "ops")
    assert run("login", "--url", platform.url, "--api-key-file", str(key_file), "--yes") == 0
    assert "database 'ops'" in capsys.readouterr().out
    assert config.read_credentials(tmp_path)["team_database"] == "ops"
    assert cli.DEFAULT_DATABASE not in platform.databases


def test_already_signed_in_with_a_key_set_elsewhere_says_where_to_change_it(home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform)
    home.setenv("INFINO_API_KEY", "a-fleet-key")
    assert run("login") == 0
    out = capsys.readouterr().out
    assert "environment" in out and "mcp_servers.infino" in out and "a-fleet-key" not in out


@pytest.mark.parametrize("asked, made", [([], "a new one"), (["--personal-database", "mine"], "mine"),
                                         (["--no-personal-database"], "")])
def test_a_personal_database_set_to_the_team_database_never_refuses_a_sign_in(home, platform, tmp_path, no_terminal,
                                                                              key_file, asked, made):
    # Set to the team database, a personal database counts as unset (config.load): it holds nothing up.
    home.setenv("INFINO_PERSONAL_DATABASE", TEAM_DB)
    assert login_with_key(platform, key_file, *asked) == 0
    personal = personal_database_of(tmp_path)
    if made == "a new one":
        assert personal.startswith(TEAM_DB + cli.PERSONAL_PART)
    else:
        assert personal == made
    # What `login` saved is the personal database in use.
    assert config.load(tmp_path).personal_database == (personal or None)


def test_login_to_a_url_without_its_scheme_says_so(home, tmp_path, no_terminal, key_file, capsys):
    assert run("login", "--url", NO_SCHEME_URL, "--api-key-file", str(key_file), "--team-database", TEAM_DB,
               "--yes") == 1
    err = capsys.readouterr().err
    assert NO_SCHEME_URL in err and "https://" in err
    assert config.read_credentials(tmp_path) == {}


# -- a sign-in the config block or the environment would override ----------------

@pytest.mark.parametrize("where", ["environment", "config"])
def test_login_refuses_a_url_set_otherwise_where_it_takes_precedence(home, platform, tmp_path, no_terminal, key_file,
                                                                    capsys, where):
    # `hermes memory setup` wrote the default URL into .env; the person signs in to another platform.
    if where == "config":
        write_tools_setting(tmp_path, f"INFINO_URL: {DEAD_URL}")
    else:
        home.setenv("INFINO_URL", DEAD_URL)
    assert login_with_key(platform, key_file) == 1
    err = capsys.readouterr().err
    assert "INFINO_URL" in err and DEAD_URL in err and where in err and "Nothing was created or sent" in err
    assert config.read_credentials(tmp_path) == {} and platform.requests == []


def test_login_refuses_a_team_database_set_otherwise_in_the_environment(home, platform, tmp_path, no_terminal,
                                                                       key_file, capsys):
    home.setenv("INFINO_TEAM_DATABASE", "ops")
    assert login_with_key(platform, key_file) == 1  # --team-database TEAM_DB
    err = capsys.readouterr().err
    assert "INFINO_TEAM_DATABASE" in err and "'ops'" in err and "environment" in err
    assert config.read_credentials(tmp_path) == {} and platform.databases == {}


def test_a_refusal_names_the_variable_as_the_config_sets_it(home, platform, tmp_path, no_terminal, key_file,
                                                            capsys):
    write_tools_setting(tmp_path, "INFINO_FLEET_TEAM_DATABASE: ops")
    assert login_with_key(platform, key_file) == 1  # --team-database TEAM_DB
    err = capsys.readouterr().err
    assert "INFINO_FLEET_TEAM_DATABASE is 'ops'" in err and "mcp_servers.infino" in err
    assert config.read_credentials(tmp_path) == {} and platform.databases == {}


def test_login_mints_no_key_that_another_key_would_replace(home, platform, tmp_path, terminal, capsys):
    platform.add_account(EMAIL, PASSWORD)
    home.setenv("INFINO_API_KEY", "a-fleet-key")
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 1
    err = capsys.readouterr().err
    assert "INFINO_API_KEY" in err and "a-fleet-key" not in err  # a key is never printed
    assert platform.minted == {} and platform.sessions == {} and config.read_credentials(tmp_path) == {}


def test_login_with_the_same_settings_set_elsewhere_goes_on(home, platform, tmp_path, no_terminal, key_file):
    home.setenv("INFINO_URL", platform.url + "/")
    home.setenv("INFINO_API_KEY", "team-key")  # the key in the key file
    assert login_with_key(platform, key_file, "--no-personal-database") == 0
    assert config.read_credentials(tmp_path)["team_database"] == TEAM_DB


def test_login_uses_the_personal_database_the_environment_names(home, platform, tmp_path, no_terminal, key_file,
                                                               capsys):
    home.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    assert login_with_key(platform, key_file) == 0
    assert f"your personal database '{PERSONAL_DB}'" in capsys.readouterr().out
    assert set(platform.databases) == {TEAM_DB, PERSONAL_DB}


@pytest.mark.parametrize("asked", [["--personal-database", "mine"], ["--no-personal-database"]])
def test_login_refuses_a_personal_database_choice_the_environment_overrides(home, platform, tmp_path, no_terminal,
                                                                           key_file, capsys, asked):
    home.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    assert login_with_key(platform, key_file, *asked) == 1
    assert "INFINO_PERSONAL_DATABASE" in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {} and platform.databases == {}


# -- logout and rotate -----------------------------------------------------------

def signed_in_with_account(platform, terminal) -> dict:
    """Signed in as EMAIL with a key `login` minted; the saved sign-in."""
    platform.add_account(EMAIL, PASSWORD)
    terminal("y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB, "--email", EMAIL) == 0
    return config.read_credentials()


def test_logout_revokes_the_key_and_removes_the_sign_in(home, platform, tmp_path, terminal, capsys):
    creds = signed_in_with_account(platform, terminal)
    terminal("")  # yes, revoke it (the default)
    assert run("logout") == 0
    assert config.read_credentials(tmp_path) == {} and platform.minted == {}
    assert f"Revoked {creds['key_name']}" in capsys.readouterr().out
    assert not config.load(tmp_path).signed_in


def test_logout_keep_key_leaves_it_working(home, platform, tmp_path, terminal, capsys):
    signed_in_with_account(platform, terminal)
    assert run("logout", "--keep-key") == 0
    assert config.read_credentials(tmp_path) == {} and len(platform.minted) == 1
    assert "still works" in capsys.readouterr().out


@pytest.mark.parametrize("email", [[], ["--email", EMAIL]])
def test_logout_without_a_terminal_signs_out_and_says_the_key_still_works(home, platform, tmp_path, terminal,
                                                                          monkeypatch, capsys, email):
    signed_in_with_account(platform, terminal)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    def no_one_to_ask(_q):
        raise AssertionError("asked for a password with no terminal")
    monkeypatch.setattr(cli.getpass, "getpass", no_one_to_ask)
    assert run("logout", *email) == 0
    assert config.read_credentials(tmp_path) == {} and len(platform.minted) == 1
    assert "still works" in capsys.readouterr().out


@pytest.mark.parametrize("email", [[], ["--email", EMAIL]])
def test_logout_does_not_revoke_by_default_a_key_login_did_not_make(home, platform, tmp_path, terminal, capsys,
                                                                   monkeypatch, email):
    # A key someone gave you may be in use elsewhere too: Enter keeps it working.
    platform.add_account(EMAIL, PASSWORD)
    given = tmp_path / "given.key"
    given.write_text("inf_00000000000000aa_given\n")
    terminal("")
    assert login_with_key(platform, given, "--no-personal-database") == 0
    capsys.readouterr()
    asked = []
    monkeypatch.setattr("builtins.input", lambda question: asked.append(question) or "")
    assert run("logout", *email) == 0
    out = capsys.readouterr().out
    assert "revoking it stops it there too" in "".join(asked)
    assert "Revoked" not in out and "still works" in out
    assert config.read_credentials(tmp_path) == {}


def test_logout_never_says_revoked_when_the_platform_does_not_know_the_key(home, platform, tmp_path, terminal,
                                                                         capsys):
    signed_in_with_account(platform, terminal)
    platform.minted.clear()  # revoked elsewhere already, or a key of another account
    terminal("")
    capsys.readouterr()
    assert run("logout") == 0
    captured = capsys.readouterr()
    assert "Revoked" not in captured.out and "not found under this account" in captured.err
    assert "still works" in captured.out


def test_logout_with_a_wrong_password_stays_signed_in(home, platform, tmp_path, terminal, capsys):
    signed_in_with_account(platform, terminal)
    terminal("y", password="not it")
    assert run("logout") == 1
    assert config.read_credentials(tmp_path)["api_key"] and len(platform.minted) == 1
    assert "--keep-key" in capsys.readouterr().err


def test_logout_when_not_signed_in_says_so(home, capsys):
    assert run("logout") == 0
    assert "Not signed in" in capsys.readouterr().out


@pytest.mark.parametrize("action", ["logout", "rotate"])
def test_logout_and_rotate_leave_a_key_set_elsewhere_alone(home, platform, tmp_path, capsys, action):
    home.setenv("INFINO_API_KEY", "inf_0000000000000001_secret")
    home.setenv("INFINO_URL", platform.url)
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
    assert run(action) == 1
    err = capsys.readouterr().err
    assert "not by `hermes infino login`" in err and "inf_0000000000000001" not in err


@pytest.mark.parametrize("action", [["logout"], ["logout", "--keep-key"], ["rotate"]])
@pytest.mark.parametrize("where", ["environment", "config"])
def test_logout_and_rotate_leave_the_sign_ins_key_alone_when_set_elsewhere_too(home, platform, tmp_path, terminal,
                                                                             capsys, action, where):
    creds = signed_in_with_account(platform, terminal)
    if where == "environment":
        home.setenv("INFINO_API_KEY", creds["api_key"])
    else:
        write_tools_setting(tmp_path, f"INFINO_API_KEY: {creds['api_key']}")
    minted = {key_id: dict(key) for key_id, key in platform.minted.items()}
    terminal("y")
    assert run(*action) == 1
    assert "not by `hermes infino login`" in capsys.readouterr().err
    # The sign-in, its personal database among it, and the key on the platform are as they were.
    assert config.read_credentials(tmp_path) == creds and platform.minted == minted
    assert config.load(tmp_path).personal_database == creds["personal_database"]


def test_signed_in_again_with_the_key_set_elsewhere_points_there(home, platform, tmp_path, terminal, capsys):
    creds = signed_in_with_account(platform, terminal)
    capsys.readouterr()
    assert run("login") == 0
    assert "`hermes infino logout` signs out" in capsys.readouterr().out
    home.setenv("INFINO_API_KEY", creds["api_key"])
    assert run("login") == 0
    out = capsys.readouterr().out
    assert "take precedence over a sign-in" in out and "`hermes infino logout`" not in out


def test_logout_revokes_a_sign_ins_key_whose_team_database_the_config_names(home, platform, tmp_path, terminal):
    write_tools_setting(tmp_path, f"INFINO_FLEET_TEAM_DATABASE: {TEAM_DB}")
    signed_in_with_account(platform, terminal)
    assert config.load(tmp_path).source != config.FROM_SIGN_IN  # the team from the config, the key from login
    terminal("")
    assert run("logout") == 0
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}


def test_rotate_replaces_the_key_and_keeps_its_name_and_reach(home, platform, tmp_path, terminal, capsys):
    creds = signed_in_with_account(platform, terminal)
    old_id = cli.key_id_of(creds["api_key"])
    assert run("rotate") == 0
    new = config.read_credentials(tmp_path)
    assert new["api_key"] != creds["api_key"] and new["personal_database"] == creds["personal_database"]
    old, replacement = platform.minted[old_id], platform.minted[cli.key_id_of(new["api_key"])]
    assert old["status"] == "expiring"  # it works out the platform's grace window
    assert (replacement["name"], replacement["db_pattern"]) == (old["name"], old["db_pattern"])
    assert "keeps working for a day" in capsys.readouterr().out


def test_rotate_now_revokes_the_old_key(home, platform, tmp_path, terminal):
    creds = signed_in_with_account(platform, terminal)
    assert run("rotate", "--now") == 0
    assert cli.key_id_of(creds["api_key"]) not in platform.minted and len(platform.minted) == 1


def test_logout_also_revokes_the_keys_rotate_left_working(home, platform, tmp_path, terminal, capsys):
    signed_in_with_account(platform, terminal)
    assert run("rotate") == 0 and run("rotate") == 0  # two keys in their grace window, and the current one
    assert len(platform.minted) == 3
    terminal("")  # yes, revoke (the default)
    assert run("logout") == 0
    assert platform.minted == {}  # none of this sign-in's keys works any more
    assert "the keys `rotate` replaced" in capsys.readouterr().out


def test_logout_does_not_mind_a_replaced_key_gone_already(home, platform, tmp_path, terminal):
    creds = signed_in_with_account(platform, terminal)
    assert run("rotate") == 0
    del platform.minted[cli.key_id_of(creds["api_key"])]  # expired, or revoked in the console
    terminal("")
    assert run("logout") == 0
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}


def test_a_logout_stopped_while_revoking_a_replaced_key_finishes_when_run_again(home, platform, tmp_path, terminal,
                                                                               monkeypatch, capsys):
    creds = signed_in_with_account(platform, terminal)
    old_id = cli.key_id_of(creds["api_key"])
    assert run("rotate") == 0
    revoke = cli.Console.revoke_key

    def fails_on_the_replaced_key(console, key_id):
        if key_id == old_id:
            raise cli.InfinoError(500, "try again")
        revoke(console, key_id)
    monkeypatch.setattr(cli.Console, "revoke_key", fails_on_the_replaced_key)
    terminal("")
    assert run("logout") == 1
    # The current key is gone, the replaced one still works: the sign-in that names it stays.
    assert set(platform.minted) == {old_id} and config.read_credentials(tmp_path)[cli.REPLACED_KEYS] == [old_id]
    monkeypatch.setattr(cli.Console, "revoke_key", revoke)
    terminal("")
    assert run("logout") == 0  # the current key is a 404 now
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}
    assert "the key `rotate` replaced" in capsys.readouterr().out


def test_logout_revokes_the_replaced_keys_of_a_key_revoked_in_the_console(home, platform, tmp_path, terminal, capsys):
    signed_in_with_account(platform, terminal)
    assert run("rotate") == 0
    del platform.minted[cli.key_id_of(config.read_credentials(tmp_path)["api_key"])]  # revoked in the console
    assert len(platform.minted) == 1  # the replaced key, in its grace window
    terminal("")
    assert run("logout") == 0
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}
    assert "not found under this account" in capsys.readouterr().err


@pytest.mark.parametrize("now", [[], ["--now"]])
def test_rotate_says_to_restart_hermes_for_its_infino_tools(home, platform, tmp_path, terminal, capsys, now):
    # The Infino tools take the key once, as they start: a revoked or expired
    # old key fails their every call until Hermes restarts them.
    signed_in_with_account(platform, terminal)
    assert run("rotate", *now) == 0
    assert "hermes gateway restart" in " ".join(capsys.readouterr().out.split())


def test_logout_keep_key_says_the_keys_rotate_replaced_still_work(home, platform, tmp_path, terminal, capsys):
    signed_in_with_account(platform, terminal)
    assert run("rotate") == 0 and run("rotate") == 0
    capsys.readouterr()
    assert run("logout", "--keep-key") == 0
    assert len(platform.minted) == 3 and config.read_credentials(tmp_path) == {}  # nothing revoked, no password
    out = " ".join(capsys.readouterr().out.split())
    assert "So do the 2 keys `rotate` replaced here" in out


def test_rotate_now_leaves_nothing_for_logout_to_revoke(home, platform, tmp_path, terminal):
    signed_in_with_account(platform, terminal)
    assert run("rotate", "--now") == 0
    assert cli.REPLACED_KEYS not in config.read_credentials(tmp_path)


def test_a_rotate_now_whose_revoke_fails_leaves_the_old_key_for_logout(home, platform, tmp_path, terminal,
                                                                       monkeypatch):
    creds = signed_in_with_account(platform, terminal)
    old_id = cli.key_id_of(creds["api_key"])
    revoke = cli.Console.revoke_key

    def fails(console, key_id):
        raise cli.InfinoError(500, "try again")
    monkeypatch.setattr(cli.Console, "revoke_key", fails)
    assert run("rotate", "--now") == 1
    saved = config.read_credentials(tmp_path)
    # The new key is saved, and the old one, still working, is recorded for `logout`.
    assert saved["api_key"] != creds["api_key"] and saved[cli.REPLACED_KEYS] == [old_id]
    assert old_id in platform.minted
    monkeypatch.setattr(cli.Console, "revoke_key", revoke)
    terminal("")
    assert run("logout") == 0
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}


class Beside(threading.Thread):
    """`hermes infino <argv>` run beside the command under way, as from another
    terminal: a thread, which the sign-in lock holds off as it does another
    process (a lock on a file is per open of it). Its exit code is `code`."""

    def __init__(self, *argv: str):
        super().__init__(daemon=True)
        self.argv, self.code = argv, None

    def run(self) -> None:
        self.code = run(*self.argv)


def started_beside(*argv: str) -> Beside:
    thread = Beside(*argv)
    thread.start()
    thread.join(BESIDE_S)
    return thread


def test_a_rotation_beside_another_waits_and_leaves_the_saved_key_working(home, platform, tmp_path, terminal,
                                                                          monkeypatch, capsys):
    signed_in_with_account(platform, terminal)
    revoke = cli.Console.revoke_key
    beside = []
    first = threading.current_thread()

    def another_rotation_meanwhile(console, key_id):
        if threading.current_thread() is first:  # a second `rotate --now` while the first waits on its revoke
            beside.append(started_beside("rotate", "--now"))
        revoke(console, key_id)
    monkeypatch.setattr(cli.Console, "revoke_key", another_rotation_meanwhile)
    assert run("rotate", "--now") == 0
    beside[0].join()
    assert beside[0].code == 0
    # The second rotated the first's new key: the one saved is the one that works.
    saved = config.read_credentials(tmp_path)
    assert list(platform.minted) == [cli.key_id_of(saved["api_key"])] and cli.REPLACED_KEYS not in saved
    assert "Waiting for another" in capsys.readouterr().err


def test_a_logout_beside_a_rotation_waits_and_revokes_its_new_key_too(home, platform, tmp_path, terminal,
                                                                      monkeypatch):
    signed_in_with_account(platform, terminal)
    rotate = cli.Console.rotate_key
    beside = []

    def logout_meanwhile(console, key_id):
        new_key = rotate(console, key_id)  # made on the platform, not saved yet
        beside.append(started_beside("logout"))
        return new_key
    monkeypatch.setattr(cli.Console, "rotate_key", logout_meanwhile)
    terminal("")  # logout: yes, revoke (the default)
    assert run("rotate") == 0
    beside[0].join()
    assert beside[0].code == 0
    # Signed out, with neither the new key nor the one it replaced left working.
    assert platform.minted == {} and config.read_credentials(tmp_path) == {}


def test_commands_that_only_read_the_sign_in_do_not_wait_for_one_that_changes_it(home, platform, tmp_path,
                                                                                  terminal):
    signed_in_with_account(platform, terminal)
    with config.sign_in_lock():
        status = started_beside("status")
        assert not status.is_alive() and status.code == 0
        login = started_beside("login")  # already signed in, but it reads the sign-in to say so
        assert login.is_alive()
    login.join()
    assert login.code == 0


def test_two_accounts_never_share_a_personal_database():
    # Eight hex characters of the id gave user-20491 and user-32057 one database,
    # and the second account read the first's private conversations.
    assert cli._personal_name_of(TEAM_DB, "user-20491") != cli._personal_name_of(TEAM_DB, "user-32057")
    assert len(cli._personal_name_of(TEAM_DB, "user-1").rsplit("-", 1)[1]) == cli.PERSONAL_ID_CHARS == 32


def test_rotate_without_a_terminal_changes_nothing(home, platform, tmp_path, terminal, monkeypatch, capsys):
    creds = signed_in_with_account(platform, terminal)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert run("rotate") == 1
    assert config.read_credentials(tmp_path)["api_key"] == creds["api_key"]


# -- output width ----------------------------------------------------------------

@pytest.mark.parametrize("columns", ["40", "80", "120"])
def test_output_wraps_to_the_terminals_width(monkeypatch, columns):
    monkeypatch.setenv("COLUMNS", columns)
    notice = cli._upload_notice("https://x", TEAM_DB, {"memory": 3, "traces": 9}, new_account=False)
    lines = cli.wrap(notice).splitlines()
    assert max(map(len, lines)) <= int(columns) and len(lines) > len(notice.splitlines())
    assert [line for line in lines if line.startswith("  - ")]  # list items keep their marker


@pytest.mark.parametrize("columns", ["60", "80"])
@pytest.mark.parametrize("action", [(), ("login",), ("logout",)])
def test_help_fits_the_terminals_width(monkeypatch, capsys, columns, action):
    monkeypatch.setenv("COLUMNS", columns)
    # As Hermes attaches the command: its raw formatter, the plugin's description.
    parser = argparse.ArgumentParser(prog="hermes infino", description=PLUGIN_DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.register_cli(parser)
    with pytest.raises(SystemExit):
        parser.parse_args([*action, "--help"])
    for line in capsys.readouterr().out.splitlines():
        assert len(line) <= int(columns), line


def test_wrapping_keeps_a_path_whole(monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    path = "/home/someone/.hermes/infino/credentials.json"
    assert path in cli.wrap(f"Signed in; the key is in {path} (owner-only).").splitlines()[1]


def test_status_fits_80_columns(home, platform, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    sign_in(tmp_path, platform)
    assert run("status") == 0
    for line in capsys.readouterr().out.splitlines():
        # Only a path, which is never broken, may run past the edge.
        assert len(line) <= 80 or str(tmp_path) in line, line


# -- a platform answering with something else ------------------------------------

class ProxyPage(BaseHTTPRequestHandler):
    """A captive or corporate proxy: an HTML page, 200, for every request."""

    def do_GET(self):
        self._page()

    def do_POST(self):
        self._page()

    def _page(self):
        page = b"<html><body>Sign in to the network</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args):  # quiet
        pass


class Hangup(BaseHTTPRequestHandler):
    """A server that closes the connection without an answer."""

    def handle(self):
        pass


@pytest.fixture(params=[(ProxyPage, "did not answer as the Infino platform does"),
                        (Hangup, "could not reach the platform")])
def not_the_platform(request):
    """A URL where something else answers, and what `login` says of it."""
    handler, said = request.param
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", said
    server.shutdown()


def test_login_to_something_that_is_not_the_platform_says_so(home, tmp_path, no_terminal, key_file,
                                                             not_the_platform, capsys):
    url, said = not_the_platform
    assert run("login", "--url", url, "--api-key-file", str(key_file), "--team-database", TEAM_DB, "--yes") == 1
    assert said in capsys.readouterr().err
    assert config.read_credentials(tmp_path) == {}


def test_status_before_hermes_has_run_says_no_vectors_yet(home, capsys):
    assert run("status") == 0
    out = capsys.readouterr().out
    assert "the cloud embeds" not in out and "memory vectors not made yet" in out


def test_sync_without_a_personal_database_says_what_stays_here(home, platform, tmp_path, capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "the deploy freeze starts December 20"})
    m.handle_tool_call("infino_remember", {"content": "my dentist is Tuesday", "scope": "personal"})
    sign_in(tmp_path, platform)
    assert run("sync") == 0
    out = capsys.readouterr().out
    assert "The cloud has everything kept here (" not in out
    assert "what is personal" in out and "no personal database" in out


def test_sync_counts_the_rows_the_cloud_refused(home, platform, tmp_path, capsys):
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": f"too large to take: {REFUSED_TEXT}"})
    sign_in(tmp_path, platform, personal_database=PERSONAL_DB)
    platform.refused_marker, platform.refused_status = REFUSED_TEXT, TOO_LARGE
    assert run("sync") == 0
    out = capsys.readouterr().out
    assert "The cloud has everything kept here (" not in out
    assert "1 rows the cloud would not take" in out


def remember_team_and_personal(tmp_path) -> None:
    m, _ = make_manager(tmp_path)
    m.handle_tool_call("infino_remember", {"content": "the deploy freeze starts December 20"})
    m.handle_tool_call("infino_remember", {"content": "my dentist is Tuesday", "scope": "personal"})


def test_sync_pushes_the_teams_rows_past_a_personal_database_out_of_reach(home, platform, tmp_path, capsys):
    remember_team_and_personal(tmp_path)
    sign_in(tmp_path, platform, personal_database=PERSONAL_DB)
    platform.refused_databases = {PERSONAL_DB}  # a key limited to other databases
    assert run("sync") == 1
    out = capsys.readouterr().out
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["the deploy freeze starts December 20"]
    assert PERSONAL_DB not in platform.databases
    assert f"what is personal: '{PERSONAL_DB}' could not be made ready" in out and "403" in out
    assert "The cloud has everything kept here (" not in out
    # Once it can be made, the next sync sends what is personal.
    platform.refused_databases = set()
    assert run("sync") == 0
    assert [r["content"] for r in platform.rows(PERSONAL_DB, tables.MEMORY)] == ["my dentist is Tuesday"]
    assert len(platform.rows(TEAM_DB, tables.MEMORY)) == 1


def test_sync_says_the_team_push_failed_while_the_personal_database_is_out_of_reach(home, platform, tmp_path,
                                                                                    capsys):
    remember_team_and_personal(tmp_path)
    sign_in(tmp_path, platform, personal_database=PERSONAL_DB)
    platform.refused_databases = {PERSONAL_DB}
    platform.failed_appends = 1
    assert run("sync") == 1
    err = capsys.readouterr().err
    assert "The cloud stopped accepting rows: " in err and "HTTP 500" in err


def test_sync_where_no_database_can_be_made_ready_says_why(home, platform, tmp_path, capsys):
    remember_team_and_personal(tmp_path)
    sign_in(tmp_path, platform, personal_database=PERSONAL_DB)
    platform.refused_databases = {TEAM_DB, PERSONAL_DB}
    assert run("sync") == 1
    assert "the platform refused" in capsys.readouterr().err
    assert platform.databases == {}


def test_the_upload_notice_never_counts_an_older_versions_personal_memory_as_the_teams(home, tmp_path):
    # An older version kept personal memory in the team's table: it moves to the personal one, never to the team.
    store = local(tmp_path)
    store.ensure_tables(with_vectors=False)
    store.append(tables.MEMORY, [{"content": "the deploy freeze starts December 20", "scope": "team"},
                                 {"content": "my salary", "scope": "personal"}])
    assert cli._local_counts()[tables.MEMORY] == 1

"""A profile that answers people other than its owner holds a key to the team
database alone (config.answers_others): its agent works for whoever writes
to it and can read any key on the machine, so the key itself is what keeps
the owner's personal data out of its reach."""

from __future__ import annotations

import logging

import pytest

from hermes_infino import config

from .helpers import DM, GROUP, TEAM_DB, in_session, make_manager, sign_in
from .test_cli import (EMAIL, PASSWORD, key_file, login_with_key, no_terminal, personal_database_of,  # noqa: F401
                       run, terminal)


def mark(home_dir, name: str, *lines: str) -> None:
    """A mark the provider leaves beside the plugin's databases."""
    path = config.state_dir(home_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines))


@pytest.mark.parametrize("marks, personal_profile, expected", [
    ([], False, []),
    ([(config.GATEWAY_MARK, "telegram")], False, ["telegram"]),
    ([(config.GATEWAY_MARK,)], False, ["a gateway"]),  # left empty by an earlier version
    # A profile that is one person's: its gateway chats are the owner's own...
    ([(config.GATEWAY_MARK, "telegram")], True, []),
    # ...but not a group chat's turn, nor another agent's.
    ([(config.GATEWAY_MARK, "telegram"), (config.OTHERS_MARK, "group-chat")], True, ["group-chat"]),
    ([(config.OTHERS_MARK, "another-agent", "bot_room")], False, ["another-agent", "bot_room"]),
])
def test_what_makes_a_profile_one_that_answers_others(home, tmp_path, marks, personal_profile, expected):
    if personal_profile:
        home.setenv("INFINO_PERSONAL_PROFILE", "on")
    for name, *lines in marks:
        mark(tmp_path, name, *lines)
    assert config.answers_others(config.load(tmp_path)) == expected


@pytest.mark.parametrize("name", [config.GATEWAY_MARK, config.OTHERS_MARK])
@pytest.mark.parametrize("unreadable", ["a directory", "not UTF-8"])
def test_an_unreadable_mark_still_counts_as_answering_others(home, tmp_path, name, unreadable):
    path = config.state_dir(tmp_path) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if unreadable == "a directory":
        path.mkdir()
    else:
        path.write_bytes(b"\xff\xfe")
    assert config.answers_others(config.load(tmp_path)) == ["a gateway"]


def test_an_account_sign_in_on_a_profile_that_answers_others_mints_a_team_only_key(
        home, platform, tmp_path, terminal, capsys):
    mark(tmp_path, config.GATEWAY_MARK, "telegram")
    platform.add_account(EMAIL, PASSWORD)
    terminal("1", EMAIL, "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    (_, minted), = platform.minted.items()
    assert minted["db_pattern"] == TEAM_DB
    assert personal_database_of(tmp_path) == "" and set(platform.databases) == {TEAM_DB}
    out = capsys.readouterr().out
    assert "answers people other than you (telegram)" in out and f"it reaches '{TEAM_DB}' alone" in out


def test_the_same_sign_in_on_a_profile_only_its_owner_uses_reaches_the_personal_database(
        home, platform, tmp_path, terminal):
    platform.add_account(EMAIL, PASSWORD)
    terminal("1", EMAIL, "y")
    assert run("login", "--url", platform.url, "--team-database", TEAM_DB) == 0
    (_, minted), = platform.minted.items()
    assert personal_database_of(tmp_path) and personal_database_of(tmp_path) in minted["db_pattern"]


def test_a_personal_database_named_for_a_profile_that_answers_others_is_refused(
        home, platform, tmp_path, no_terminal, key_file, capsys):
    mark(tmp_path, config.OTHERS_MARK, "group-chat")
    assert login_with_key(platform, key_file, "--personal-database", "mine") == 1
    assert not config.credentials_path(tmp_path).exists() and platform.databases == {}
    err = capsys.readouterr().err
    assert "answers people other than you (group-chat)" in err and "--personal-database cannot name one" in err


def test_a_given_key_that_reaches_more_than_the_team_database_is_refused_there(
        home, platform, tmp_path, no_terminal, key_file, capsys):
    mark(tmp_path, config.GATEWAY_MARK, "slack")
    platform.databases["dana-personal"] = {}  # the given key reaches it too
    assert login_with_key(platform, key_file) == 1
    assert not config.credentials_path(tmp_path).exists()
    assert set(platform.databases) == {"dana-personal"}  # nothing made
    assert "also reaches 'dana-personal'" in capsys.readouterr().err


def test_a_given_key_that_reaches_the_team_database_alone_signs_in_with_no_personal_database(
        home, platform, tmp_path, no_terminal, key_file):
    mark(tmp_path, config.GATEWAY_MARK, "slack")
    assert login_with_key(platform, key_file) == 0
    assert personal_database_of(tmp_path) == "" and set(platform.databases) == {TEAM_DB}


def test_a_profile_that_answers_others_and_holds_a_personal_key_is_told_how_to_fix_it(
        home, platform, tmp_path, capsys):
    sign_in(tmp_path, platform, personal_database="dana-personal")
    mark(tmp_path, config.GATEWAY_MARK, "telegram")
    reach = config.personal_reach(config.load(tmp_path))
    assert "its key reaches your personal database 'dana-personal'" in reach
    assert "`hermes infino logout`" in reach
    assert run("status") == 0
    assert "reaches too much" in capsys.readouterr().out
    assert run("login") == 1  # signed in already: says it, and fails
    assert "dana-personal" in capsys.readouterr().err


def test_a_key_set_for_the_profile_is_told_to_be_replaced_not_logged_out(home, platform, tmp_path):
    home.setenv("INFINO_API_KEY", "k")
    home.setenv("INFINO_URL", platform.url)
    home.setenv("INFINO_TEAM_DATABASE", TEAM_DB)
    home.setenv("INFINO_PERSONAL_DATABASE", "dana-personal")
    mark(tmp_path, config.OTHERS_MARK, "group-chat")
    reach = config.personal_reach(config.load(tmp_path))
    assert "Replace the INFINO_API_KEY" in reach and "logout" not in reach


def test_nothing_is_said_where_the_key_reaches_no_personal_database(home, platform, tmp_path):
    sign_in(tmp_path, platform)
    mark(tmp_path, config.GATEWAY_MARK, "telegram")
    assert config.personal_reach(config.load(tmp_path)) == ""


def test_the_plugin_logs_it_when_the_profile_first_answers_others(home, platform, tmp_path, monkeypatch, caplog):
    sign_in(tmp_path, platform, personal_database="dana-personal")
    in_session(monkeypatch, DM)
    with caplog.at_level(logging.ERROR, logger="hermes_infino.provider"):
        make_manager(tmp_path, platform="telegram", session_id="d1")
    assert any("dana-personal" in r.getMessage() for r in caplog.records)
    caplog.clear()
    in_session(monkeypatch, GROUP)
    with caplog.at_level(logging.ERROR, logger="hermes_infino.provider"):
        make_manager(tmp_path, platform="telegram", session_id="g1")
    assert not any("dana-personal" in r.getMessage() for r in caplog.records)  # said once per process

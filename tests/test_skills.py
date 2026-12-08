"""The team's skills: reading a SKILL.md, picking versions, and loading
them into a profile."""

from __future__ import annotations

import fcntl
import json
import time

import hermes_constants
import pytest

from hermes_infino import backend, config, skills, tables
from hermes_infino.client import InfinoClient

from .helpers import SKILL_MD, TEAM_DB, local_rows, make_manager, requests_to, sign_in


class Ctx:
    """Hermes's plugin context, as far as the skills loader uses it."""

    def __init__(self, refuse: tuple[str, ...] = ()):
        self.registered: list[tuple[str, str, str]] = []
        self._refuse = refuse

    def register_skill(self, name, path, description=""):
        if name in self._refuse:
            raise ValueError(f"{name} clashes with a built-in skill")
        self.registered.append((name, path.read_text(), description))


def new_process() -> None:
    """Forget this process's loads and refresh threads, as a new process starts."""
    skills._loaded_at.clear()
    skills._refreshers.clear()


def publish(platform, *rows: dict, team: str = TEAM_DB) -> None:
    c = InfinoClient("k", platform.url)
    tables.ensure_all(c, team)
    c.append(team, tables.SKILLS, list(rows))


def write_skill(path, text: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(text)


@pytest.mark.parametrize("md, description", [
    (SKILL_MD, "Steps before a release."),
    ("---\nname: x\ndescription: \"Quoted: with a colon\"\n---\nbody", "Quoted: with a colon"),
    ("---\nname: x\n---\nbody", ""),
    ("no frontmatter at all\ndescription: not this", ""),
    ("", ""),
])
def test_the_description_comes_from_the_frontmatter(md, description):
    assert skills.description_of(md) == description


def test_a_published_row_carries_who_and_when(home):
    row = skills.skill_row("release-checklist", SKILL_MD, "alice", "ops")
    assert (row["name"], row["author"], row["profile"], row["content"]) == ("release-checklist", "alice", "ops", SKILL_MD)
    assert row["description"] == "Steps before a release." and row["created_ms"] > 0


def test_names_hermes_would_refuse_and_empty_skills_are_skipped():
    rows = [{"name": n, "content": "x", "created_ms": 1} for n in ("../escape", "a/b", "has space", "", "ok_name-2")]
    rows.append({"name": "empty", "content": "", "created_ms": 1})
    assert list(skills.latest(rows)) == ["ok_name-2"]


def test_a_tie_keeps_the_first_row_read():
    rows = [{"name": "a", "content": "first", "created_ms": 5}, {"name": "a", "content": "second", "created_ms": 5}]
    assert skills.latest(rows)["a"]["content"] == "first"


def test_a_local_skill_is_found_at_any_depth(home, tmp_path):
    deep = tmp_path / "skills" / "team" / "ops" / "release-checklist" / "SKILL.md"
    deep.parent.mkdir(parents=True)
    deep.write_text(SKILL_MD)
    assert skills.find_local_skill("release-checklist", tmp_path) == deep
    assert skills.find_local_skill("release", tmp_path) is None


def test_a_profile_without_skills_has_none(home, tmp_path):
    assert skills.find_local_skill("anything", tmp_path) is None


def test_a_copy_the_curator_archived_is_never_the_skill_found(home, tmp_path):
    # Hermes's curator moves a skill it retires to skills/.archive/<name>; Hermes skips that folder.
    write_skill(tmp_path / "skills" / ".archive" / "release-checklist" / "SKILL.md", "old")
    write_skill(tmp_path / "skills" / "devops" / "release-checklist" / "SKILL.md", SKILL_MD)
    assert skills.find_local_skill("release-checklist", tmp_path).read_text() == SKILL_MD


def test_a_skill_is_found_by_the_name_skills_list_shows(home, tmp_path):
    # skills_list names a skill by its frontmatter; its folder may be named otherwise.
    skill = tmp_path / "skills" / "release" / "SKILL.md"
    write_skill(skill, SKILL_MD)  # name: release-checklist
    assert skills.find_local_skill("release-checklist", tmp_path) == skill
    assert skills.find_local_skill("release", tmp_path) == skill  # the folder's name still finds it


def test_a_skill_named_as_hermes_never_loads_a_team_skill_is_refused_at_publish(home, tmp_path):
    # Hermes's own skill tool takes dots in a name; a plugin's skills may have none.
    write_skill(tmp_path / "skills" / "deploy.v2" / "SKILL.md", "---\nname: deploy.v2\ndescription: Ship.\n---\nbody\n")
    m, _ = make_manager(tmp_path)
    out = json.loads(m.handle_tool_call("infino_publish_skill", {"name": "deploy.v2"}))
    assert out["ok"] is False and "'deploy.v2'" in out["error"] and "letters" in out["error"]
    assert local_rows(tmp_path, tables.SKILLS) == []


def test_without_an_account_nothing_is_loaded_or_asked(home, platform, tmp_path):
    assert skills.register_team_skills(Ctx(), config.load(tmp_path), home=tmp_path) == []
    assert platform.requests == []


def test_a_signed_in_team_with_no_skills_table_loads_none(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    platform.databases[TEAM_DB] = {}
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == []
    assert requests_to(platform, "query_sql") == 1  # one request, no list of tables first


def test_the_newest_version_of_each_skill_is_written_and_registered(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v1", "created_ms": 1},
            {"name": "deploy", "content": "v2", "description": "Ship it.", "author": "alice", "created_ms": 2},
            {"name": "triage", "content": "t1", "created_ms": 1})
    ctx = Ctx()
    assert skills.register_team_skills(ctx, settings, home=tmp_path) == ["deploy", "triage"]
    assert ctx.registered == [("deploy", "v2", "Ship it. (team skill published by alice)"),
                              ("triage", "t1", "(team skill)")]
    assert (skills.cache_root(settings, tmp_path) / "deploy" / "SKILL.md").read_text() == "v2"


def test_a_platform_that_does_not_answer_loads_the_last_copies(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "description": "Ship it.", "author": "alice",
                       "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    platform.close()
    new_process()  # a new process
    ctx = Ctx()
    assert skills.register_team_skills(ctx, settings, home=tmp_path) == ["deploy"]
    assert ctx.registered == [("deploy", "v2", "Ship it. (team skill published by alice)")]


def test_a_copy_without_its_note_reads_the_description_from_the_skill(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    copy = skills.cache_root(settings, tmp_path) / "release-checklist" / "SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_text(SKILL_MD)
    platform.close()
    ctx = Ctx()
    skills.register_team_skills(ctx, settings, home=tmp_path)
    assert ctx.registered == [("release-checklist", SKILL_MD, "Steps before a release. (team skill)")]


def test_team_skills_turned_off_load_nothing_and_ask_nothing(home, platform, tmp_path):
    home.setenv("INFINO_TEAM_SKILLS", "off")
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    before = requests_to(platform, "query_sql")
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == []
    assert requests_to(platform, "query_sql") == before


def test_agents_built_soon_after_reuse_the_load(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    before = requests_to(platform, "query_sql")
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    assert requests_to(platform, "query_sql") == before


def wait_for_copy(settings, tmp_path, name: str, timeout_s: float = 10.0) -> bool:
    copy = skills.cache_root(settings, tmp_path) / name / "SKILL.md"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if copy.exists():
            return True
        time.sleep(0.05)
    return False


def test_a_skill_published_after_the_load_reaches_a_session_started_a_refresh_later(home, platform, tmp_path,
                                                                                   monkeypatch):
    # One process (a gateway, which serves the CLI's sessions too on Hermes
    # 0.23.6) reuses its load for REFRESH_S; its refresh thread re-reads the
    # table meanwhile, so a teammate's new skill is in the next session
    # started a refresh after it was published, and no session waits for it.
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    publish(platform, {"name": "drain-node", "content": "cordon, drain", "author": "savan", "created_ms": 3})
    assert wait_for_copy(settings, tmp_path, "drain-node"), "the refresh thread wrote the new skill's copy"
    ctx = Ctx()
    assert skills.register_team_skills(ctx, settings, home=tmp_path) == ["deploy", "drain-node"]
    assert ("drain-node", "cordon, drain", "(team skill published by savan)") in ctx.registered


def test_agent_builds_inside_the_window_never_ask_the_platform(home, platform, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 3600.0)  # the refresh thread does not read here
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    before = requests_to(platform, "query_sql")
    for _ in range(5):
        assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    assert requests_to(platform, "query_sql") == before


def test_an_older_read_never_writes_over_a_newer_copy(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    root = skills.cache_root(settings, tmp_path)
    old_ask = time.time_ns()
    skills._write_copies(None, root, {"deploy": {"name": "deploy", "content": "v3"}}, time.time_ns(), [])
    # A read that asked before that write lands after it: its older rows stay out.
    skills._write_copies(None, root, {"deploy": {"name": "deploy", "content": "v2"}}, old_ask, [])
    assert (root / "deploy" / "SKILL.md").read_text() == "v3"


def test_an_older_read_never_brings_back_a_skill_a_newer_read_removed(home, platform, tmp_path):
    # Read A asks while X is in the table; X is removed; read B asks, and
    # removes X's copy; A's answer lands last. It must not write X back.
    settings = sign_in(tmp_path, platform)
    root = skills.cache_root(settings, tmp_path)
    a_asked = time.time_ns()
    b_asked = a_asked + 1
    skills._write_copies(None, root, {"deploy": {"name": "deploy", "content": "d"}}, b_asked, [])
    ctx = Ctx()
    registered = []
    skills._write_copies(ctx, root, {"deploy": {"name": "deploy", "content": "d"},
                                     "x": {"name": "x", "content": "removed since"}}, a_asked, registered)
    assert not (root / "x").exists() and registered == ["deploy"]


def wait_until(check, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


def test_the_refresh_thread_never_retires_the_backend_of_a_newer_sign_in(home, platform, tmp_path, monkeypatch):
    # The provider picks up a sign-in made while the process runs; a thread
    # still reading with the first load's settings would build a backend for
    # them and retire the provider's (backend.for_settings).
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    sign_in(tmp_path, platform, api_key="k2")  # signed in again: a new key, the same team
    current = backend.for_settings(config.load(tmp_path))  # as the provider binds it
    before = requests_to(platform, "query_sql")
    assert wait_until(lambda: requests_to(platform, "query_sql") >= before + 2), "the thread read twice since"
    assert current._successor is None, "the provider's backend was retired"
    assert backend.for_settings(config.load(tmp_path)) is current


def test_the_refresh_thread_reads_the_profile_a_gateway_serves_under_a_home_override(home, platform, tmp_path,
                                                                                      monkeypatch):
    # A gateway serves a profile by binding Hermes's home override for it; a
    # thread that did not carry that context would resolve another home, find
    # the sign-in names no team there, and stop.
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    served = tmp_path / "profile-b"
    served.mkdir()
    token = hermes_constants.set_hermes_home_override(str(served))
    try:
        settings = sign_in(served, platform)
        publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
        assert skills.register_team_skills(Ctx(), settings) == ["deploy"]  # home from the override
    finally:
        hermes_constants.reset_hermes_home_override(token)
    key = str(skills.cache_root(settings).resolve())
    publish(platform, {"name": "drain-node", "content": "cordon, drain", "created_ms": 3})
    assert wait_until(lambda: (skills.cache_root(settings) / "drain-node" / "SKILL.md").exists()), \
        "the thread read the served profile's skills"
    assert skills._refreshing(key)


def test_the_refresh_thread_never_builds_or_retires_a_backend(home, platform, tmp_path, monkeypatch):
    # The thread's context freezes the secret scope it started under: a key
    # changed in a gateway-served profile's .env is invisible to it. Reading
    # through its own client, it never touches the provider's backends.
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    built = []
    real = backend.for_settings
    monkeypatch.setattr(backend, "for_settings", lambda s: built.append(s) or real(s))
    before = requests_to(platform, "query_sql")
    assert wait_until(lambda: requests_to(platform, "query_sql") >= before + 3), "the thread read three times"
    assert built == []


def test_the_refresh_thread_reads_whole_rows_only_when_a_skill_changed(home, platform, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    sqls = []
    real = InfinoClient.query_sql
    monkeypatch.setattr(InfinoClient, "query_sql", lambda self, db, sql: sqls.append(sql) or real(self, db, sql))
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    whole = lambda: sum("content" in q for q in sqls)  # noqa: E731
    assert wait_until(lambda: sum("content" not in q for q in sqls) >= 4), "the thread kept checking"
    assert whole() == 2  # the load's read, and the thread's first, which had nothing to compare with
    publish(platform, {"name": "drain-node", "content": "cordon, drain", "created_ms": 3})
    assert wait_for_copy(settings, tmp_path, "drain-node")
    assert whole() == 3


def test_a_marker_ahead_of_the_clock_never_stops_the_writes(home, platform, tmp_path):
    # Written while the clock ran ahead, then stepped back: no read on this
    # clock asked that late, so the marker is not trusted.
    settings = sign_in(tmp_path, platform)
    root = skills.cache_root(settings, tmp_path)
    root.parent.mkdir(parents=True, exist_ok=True)
    root.with_suffix(skills.ASKED_SUFFIX).write_text(str(time.time_ns() + 3600 * 10**9))
    skills._write_copies(None, root, {"deploy": {"name": "deploy", "content": "v2"}}, time.time_ns(), [])
    assert (root / "deploy" / "SKILL.md").read_text() == "v2"


def test_the_refresh_thread_stops_once_the_sign_in_names_another_team(home, platform, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform, team="team-a")
    publish(platform, {"name": "deploy", "content": "a", "created_ms": 1}, team="team-a")
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    key = str(skills.cache_root(settings, tmp_path).resolve())
    sign_in(tmp_path, platform, team="team-b")
    assert wait_until(lambda: not skills._refreshing(key)), "the thread stopped"


def test_signing_back_in_to_the_same_team_starts_a_refresh_thread_again(home, platform, tmp_path, monkeypatch):
    # The thread that exits takes the load's time with it: signing out and
    # back in inside REFRESH_S must not leave the copies with no thread.
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 0.05)
    settings = sign_in(tmp_path, platform, team="team-a")
    publish(platform, {"name": "deploy", "content": "a", "created_ms": 1}, team="team-a")
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    key = str(skills.cache_root(settings, tmp_path).resolve())
    assert skills._refreshing(key)
    sign_in(tmp_path, platform, team="team-b")
    assert wait_until(lambda: not skills._refreshing(key)), "the thread stopped"
    settings = sign_in(tmp_path, platform, team="team-a")
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    assert skills._refreshing(key), "a load inside REFRESH_S started a new thread"


def test_while_the_refresh_thread_runs_builds_never_ask_the_platform(home, platform, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "BACKGROUND_REFRESH_S", 3600.0)  # the thread is alive and not reading
    monkeypatch.setattr(skills, "REFRESH_S", 0.0)  # past the reuse window at once
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)
    before = requests_to(platform, "query_sql")
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    assert requests_to(platform, "query_sql") == before


def test_an_unchanged_copy_is_not_rewritten(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    root = skills.cache_root(settings, tmp_path)
    row = {"deploy": {"name": "deploy", "content": "v2", "description": "Ship it.", "author": "alice"}}
    skills._write_copies(None, root, row, time.time_ns(), [])
    note = root / "deploy" / skills.ABOUT_FILE
    written = json.loads(note.read_text())[skills.WRITTEN_KEY]
    skills._write_copies(None, root, row, time.time_ns(), [])
    assert json.loads(note.read_text())[skills.WRITTEN_KEY] == written
    assert not list((root / "deploy").glob(".*.tmp")), "no temporary file left behind"


def test_a_load_does_not_wait_long_for_a_held_lock(home, platform, tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "LOCK_WAIT_S", 0.2)
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "v2", "created_ms": 2})
    skills.register_team_skills(Ctx(), settings, home=tmp_path)  # the copies exist
    new_process()  # a new process
    root = skills.cache_root(settings, tmp_path)
    with open(root.with_suffix(skills.LOCK_SUFFIX), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # another process rewriting the copies
        started = time.monotonic()
        assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
        assert time.monotonic() - started < 2.0
        fcntl.flock(f, fcntl.LOCK_UN)


def test_the_load_waits_briefly(home, platform, tmp_path, monkeypatch):
    waits = []
    settings = sign_in(tmp_path, platform)

    real_init = InfinoClient.__init__

    def init(self, *args, timeout=None, **kwargs):
        waits.append(timeout)
        real_init(self, *args, timeout=timeout, **kwargs)

    def query(self, database, sql):
        raise TimeoutError("slow platform")

    monkeypatch.setattr(InfinoClient, "__init__", init)
    monkeypatch.setattr(InfinoClient, "query_sql", query)
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == []
    assert waits == [skills.LOAD_TIMEOUT_S] and skills.LOAD_TIMEOUT_S <= 2.0


def test_one_refused_skill_does_not_stop_the_rest(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "d", "created_ms": 1},
            {"name": "triage", "content": "t", "created_ms": 1})
    assert skills.register_team_skills(Ctx(refuse=("deploy",)), settings, home=tmp_path) == ["triage"]


def test_a_skill_name_never_writes_outside_the_cache(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "../../escape", "content": "owned", "created_ms": 1})
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == []
    assert not (tmp_path / "escape").exists() and not (tmp_path.parent / "escape").exists()


def test_after_a_team_switch_the_last_teams_skills_never_load(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform, team="team-a")
    publish(platform, {"name": "deploy", "content": "team a's", "created_ms": 1}, team="team-a")
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    settings = sign_in(tmp_path, platform, team="team-b")  # no skills table there yet
    new_process()  # a new process
    ctx = Ctx()
    assert skills.register_team_skills(ctx, settings, home=tmp_path) == []
    assert ctx.registered == []


def test_a_skill_gone_from_the_teams_table_never_loads_from_its_copy(home, platform, tmp_path):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "d", "created_ms": 1},
            {"name": "triage", "content": "t", "created_ms": 1})
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy", "triage"]
    platform.databases[TEAM_DB][tables.SKILLS] = [r for r in platform.rows(TEAM_DB, tables.SKILLS)
                                                  if r["name"] == "deploy"]  # triage deleted from the table
    new_process()
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]
    platform.close()
    new_process()
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy"]


def test_a_copy_another_load_wrote_after_this_ones_query_is_kept(home, platform, tmp_path, monkeypatch):
    settings = sign_in(tmp_path, platform)
    publish(platform, {"name": "deploy", "content": "d", "created_ms": 1})
    real_query = InfinoClient.query_sql
    other = Ctx()
    queries = []

    def query(self, database, sql):
        queries.append(sql)
        rows = real_query(self, database, sql)  # this load's answer: deploy alone
        if len(queries) == 1:
            # Meanwhile a skill is published, and another process's load (the
            # gateway's, say, with this profile's CLI) reads it, writes its
            # copy and registers it.
            publish(platform, {"name": "fresh", "content": "f", "created_ms": 2})
            new_process()  # that process has no load of its own yet
            assert skills.register_team_skills(other, settings, home=tmp_path) == ["deploy", "fresh"]
        return rows

    monkeypatch.setattr(InfinoClient, "query_sql", query)
    # This load's answer is the older one: it writes nothing, and registers
    # the copies the newer load wrote.
    assert skills.register_team_skills(Ctx(), settings, home=tmp_path) == ["deploy", "fresh"]
    # The copy the other process registered is still there for Hermes to load.
    assert (skills.cache_root(settings, tmp_path) / "fresh" / "SKILL.md").read_text() == "f"

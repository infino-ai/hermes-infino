"""The platform client: routes, retries, and how refusals surface."""

from __future__ import annotations

import re

import pytest

from hermes_infino import client as client_mod, tables
from hermes_infino.client import (BACKOFF_BASE_S, MAX_RETRIES, MAX_RETRY_WAIT_S, USER_AGENT, InfinoClient,
                                  Console, InfinoError, exact_databases, key_id_of, request_trial)

from .helpers import TEAM_DB, requests_to

# A database name that must be escaped in a URL path.
AWKWARD_DB = "team a/b"
# Text whose SQL literal needs its quotes doubled.
QUOTED = "it's Bob's"


@pytest.fixture
def no_sleep(monkeypatch):
    """The client's waits, recorded instead of slept."""
    waits = []
    monkeypatch.setattr(client_mod.time, "sleep", waits.append)
    return waits


@pytest.fixture
def team(platform):
    """A client with the team database and its memory table made."""
    c = InfinoClient("k", platform.url)
    c.ensure_database(TEAM_DB)
    c.ensure_table(TEAM_DB, tables.MEMORY, tables.MEMORY_SCHEMA, tables.MEMORY_INDEXES)
    return c


# A Retry-After longer than every backoff wait but within MAX_RETRY_WAIT_S.
LONG_RETRY_AFTER = "7"


@pytest.mark.parametrize("header, wait", [
    (None, 0.0),
    ("", 0.0),
    ("soon", 0.0),
    ("2.5", 2.5),
    ("-3", 0.0),
])
def test_retry_after_reads_seconds(header, wait):
    assert client_mod._retry_after(header) == wait


@pytest.mark.parametrize("pick, waits", [
    (max, [min(BACKOFF_BASE_S * 2 ** n, MAX_RETRY_WAIT_S) for n in range(MAX_RETRIES)]),
    (min, [min(BACKOFF_BASE_S * 2 ** n, MAX_RETRY_WAIT_S) / 2 for n in range(MAX_RETRIES)]),
])
def test_the_wait_doubles_with_each_retry_within_its_jitter(monkeypatch, pick, waits):
    # The jitter's draw at each end of its range: the longest and shortest waits.
    monkeypatch.setattr(client_mod.random, "uniform", lambda a, b: pick(a, b))
    assert [client_mod._retry_wait(n, None) for n in range(MAX_RETRIES)] == waits
    assert waits[-1] <= MAX_RETRY_WAIT_S and waits[1] == 2 * waits[0]


def test_the_wait_is_never_shorter_than_retry_after(monkeypatch):
    monkeypatch.setattr(client_mod.random, "uniform", lambda a, b: a)
    assert client_mod._retry_wait(0, LONG_RETRY_AFTER) == float(LONG_RETRY_AFTER)


def test_a_huge_retry_after_is_capped(monkeypatch):
    monkeypatch.setattr(client_mod.random, "uniform", lambda a, b: a)
    assert client_mod._retry_wait(0, "86400") == MAX_RETRY_WAIT_S


def test_retries_of_the_same_attempt_are_spread_out():
    # Jobs refused together must not all come back at the same moment.
    assert len({client_mod._retry_wait(MAX_RETRIES - 1, "1") for _ in range(20)}) > 1


@pytest.mark.parametrize("out, rows", [
    ({"data": [{"a": 1}]}, [{"a": 1}]),
    ([{"a": 1}], [{"a": 1}]),
    ({}, []),
    (None, []),
    ({"data": None}, []),
])
def test_search_responses_in_either_shape_become_rows(out, rows):
    assert client_mod._rows(out) == rows


def test_a_database_name_is_escaped_in_the_path(platform):
    c = InfinoClient("k", platform.url)
    c.ensure_database(AWKWARD_DB)
    c.ensure_table(AWKWARD_DB, tables.SKILLS, tables.SKILLS_SCHEMA, tables.SKILLS_INDEXES)
    assert tables.SKILLS in platform.databases[AWKWARD_DB]
    assert any(path == "/v1/create_table/team%20a%2Fb" for path, _ in platform.requests)


def test_every_request_carries_the_key(platform):
    InfinoClient("the-key", platform.url).list_databases()
    assert platform.keys_seen == ["the-key"]


def test_a_trailing_slash_on_the_url_is_dropped(platform):
    InfinoClient("k", platform.url + "/").ensure_database(TEAM_DB)
    assert all(not path.startswith("//") for path, _ in platform.requests)


def test_an_existing_database_is_not_created_again(platform):
    platform.databases[TEAM_DB] = {}
    InfinoClient("k", platform.url).ensure_database(TEAM_DB)
    assert requests_to(platform, "databases") == 1  # the list, no create


def test_an_existing_table_is_not_created_again(team, platform):
    team.ensure_table(TEAM_DB, tables.MEMORY, tables.MEMORY_SCHEMA, tables.MEMORY_INDEXES)
    assert requests_to(platform, "create_table") == 1


def test_a_table_made_by_someone_else_meanwhile_counts_as_made(team, platform, monkeypatch):
    # The list says no, the create says it exists: another writer made it in between.
    lists = iter([[], [tables.TRACES]])
    monkeypatch.setattr(team, "list_tables", lambda db: next(lists))
    platform.databases[TEAM_DB][tables.TRACES] = []
    team.ensure_table(TEAM_DB, tables.TRACES, tables.TRACES_SCHEMA, tables.TRACES_INDEXES)


def test_a_create_refused_for_another_reason_raises(team, platform):
    bad = [{"name": "content", "type": "utf8"}]  # FTS on utf8: the platform refuses it
    with pytest.raises(InfinoError) as e:
        team.ensure_table(TEAM_DB, "notes", bad, {"fts": ["content"]})
    assert e.value.status == 400 and "LargeUtf8" in e.value.message


def test_a_busy_table_past_every_retry_raises_409(team, platform, no_sleep):
    platform.busy_appends = MAX_RETRIES + 1
    with pytest.raises(InfinoError) as e:
        team.append(TEAM_DB, tables.MEMORY, [{"content": "x"}])
    assert e.value.status == 409
    assert requests_to(platform, "append") == MAX_RETRIES + 1
    assert platform.rows(TEAM_DB, tables.MEMORY) == []


def test_a_rate_limited_request_is_retried_with_growing_waits(team, platform, no_sleep, monkeypatch):
    monkeypatch.setattr(client_mod.random, "uniform", lambda a, b: b)
    platform.rate_limited = 3
    team.append(TEAM_DB, tables.MEMORY, [{"content": "x"}])
    assert requests_to(platform, "append") == 4
    assert no_sleep == [BACKOFF_BASE_S, 2 * BACKOFF_BASE_S, 4 * BACKOFF_BASE_S]
    assert [r["content"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["x"]


def test_rate_limited_past_every_retry_raises_429(team, platform, no_sleep):
    platform.rate_limited = MAX_RETRIES + 1
    with pytest.raises(InfinoError) as e:
        team.append(TEAM_DB, tables.MEMORY, [{"content": "x"}])
    assert e.value.status == 429
    assert requests_to(platform, "append") == MAX_RETRIES + 1
    assert len(no_sleep) == MAX_RETRIES


def test_a_client_with_no_retries_gives_up_at_once(team, platform, no_sleep):
    platform.busy_appends = 1
    quick = InfinoClient("k", platform.url, retries=0)
    with pytest.raises(InfinoError):
        quick.append(TEAM_DB, tables.MEMORY, [{"content": "x"}])
    assert no_sleep == []


def test_a_server_error_is_not_retried(team, platform, no_sleep):
    platform.failed_appends = 1
    with pytest.raises(InfinoError) as e:
        team.append(TEAM_DB, tables.MEMORY, [{"content": "x"}])
    assert e.value.status == 500 and requests_to(platform, "append") == 1


def test_an_empty_append_sends_nothing(team, platform):
    before = len(platform.requests)
    team.append(TEAM_DB, tables.MEMORY, [])
    assert len(platform.requests) == before


def test_a_delete_reports_what_it_matched(team, platform):
    team.append(TEAM_DB, tables.MEMORY, [{"row_id": "a", "content": QUOTED}, {"row_id": "b", "content": "x"}])
    out = team.delete(TEAM_DB, tables.MEMORY, f"content = {tables.sql_string(QUOTED)}")
    assert out["matched"] == 1
    assert [r["row_id"] for r in platform.rows(TEAM_DB, tables.MEMORY)] == ["b"]


def test_an_unknown_key_is_refused_with_its_status(platform):
    platform.valid_keys = {"good"}
    with pytest.raises(InfinoError) as e:
        InfinoClient("bad", platform.url).list_databases()
    assert e.value.status == 401


def test_list_responses_in_either_shape(platform, monkeypatch):
    c = InfinoClient("k", platform.url)
    monkeypatch.setattr(c, "_request", lambda *a, **k: {"databases": ["a", {"name": "b"}]})
    assert c.list_databases() == ["a", "b"]
    monkeypatch.setattr(c, "_request", lambda *a, **k: {"tables": [{"name": "memory"}]})
    assert c.list_tables("a") == ["memory"]
    monkeypatch.setattr(c, "_request", lambda *a, **k: {"fields": [{"name": "content"}, "junk"]})
    assert c.column_names("a", "memory") == ["content"]


def test_a_trial_returns_its_key(platform):
    out = request_trial(platform.url, TEAM_DB)
    assert out["api_key"] == "trial-key-1" and out["database"] == TEAM_DB


@pytest.mark.parametrize("status", [409, 501])
def test_a_refused_trial_raises_with_its_status(platform, status):
    platform.trial_status = status
    with pytest.raises(InfinoError) as e:
        request_trial(platform.url, TEAM_DB)
    assert e.value.status == status


def test_a_trial_answer_without_a_key_is_refused(platform):
    platform.trial_without_key = True
    with pytest.raises(InfinoError, match="no api_key"):
        request_trial(platform.url, TEAM_DB)


def test_every_request_names_the_client(platform):
    """A front that screens clients by their signature refuses urllib's default
    agent before the platform sees the request, so each kind of request - the
    trial, a keyed call, and an upload session's PUT - names this plugin."""
    request_trial(platform.url, TEAM_DB)
    c = InfinoClient("k", platform.url)
    c.ensure_database(TEAM_DB)
    c._put(platform.url + "/upload/rows/part-0", b"{}")
    assert len(platform.user_agents) >= 3
    assert set(platform.user_agents) == {USER_AGENT}
    assert USER_AGENT.startswith("hermes-infino/")


@pytest.mark.parametrize("key, key_id", [("inf_0123456789abcdef_c0ffee", "0123456789abcdef"),
                                         ("  inf_0123456789abcdef_c0ffee\n", "0123456789abcdef"),
                                         ("team-key", ""), ("inf_only", ""), ("sk_0123_x", "")])
def test_a_keys_id_is_read_from_the_key(key, key_id):
    assert key_id_of(key) == key_id


def test_a_database_pattern_names_exactly_the_databases_given():
    pattern = exact_databases("team.a", "team.a-personal-1f", "")
    assert pattern == "team\\.a|team\\.a-personal-1f"
    for name, matches in (("team.a", True), ("team.a-personal-1f", True), ("teamxa", False), ("team.a2", False)):
        assert (re.fullmatch(f"(?:{pattern})", name) is not None) is matches


def test_a_console_call_that_meets_a_concurrent_change_is_retried_with_backoff(platform, no_sleep, monkeypatch):
    # The account routes answer 412 when a change raced this one; the call is
    # made again, with the same backoff as every other retry.
    monkeypatch.setattr(client_mod.random, "uniform", lambda a, b: b)
    platform.add_account("dana@example.com", "pw")
    console = Console(platform.url)
    console.sign_in("dana@example.com", "pw")
    platform.console_conflicts = 2
    assert console.whoami()["email"] == "dana@example.com"
    assert no_sleep == [BACKOFF_BASE_S, 2 * BACKOFF_BASE_S]


def test_a_request_with_no_answer_names_the_request(platform):
    # A request that was sent and never answered says which one it was, so the
    # slow route can be found in the platform's logs.
    platform.rerank_delay_s = 1.0
    c = InfinoClient("k", platform.url, timeout=0.2, retries=0)
    with pytest.raises(TimeoutError, match=re.escape(f"did not answer POST /v1/bm25_search/{TEAM_DB} within 0.2 s")):
        c.bm25_search(TEAM_DB, tables.MEMORY, "which one", field="content", k=8, rerank="which one")


def test_an_upload_with_no_answer_does_not_name_its_session(platform, monkeypatch):
    # An upload session's URL is its credential: the timeout says only that
    # an upload session's PUT had no answer, never the URL.
    monkeypatch.setattr(client_mod, "UPLOAD_TIMEOUT_S", 0.2)
    platform.upload_delay_s = 1.0
    url = platform.url + "/upload/rows/part-0?signature=the-session-credential"
    c = InfinoClient("k", platform.url, timeout=0.2, retries=0)
    with pytest.raises(TimeoutError) as raised:
        c._put(url, b"{}")
    assert str(raised.value) == "the platform did not answer PUT to an upload session within 0.2 s"
    assert "the-session-credential" not in str(raised.value) and "/upload/" not in str(raised.value)

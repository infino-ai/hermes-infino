"""The Infino context engine against Hermes's own engine loading and request
selection, and a fake platform: older tool output leaves a large request, the
newest stays whole, the replaced part moves in steps so the request's start
stays the same, and what Infino finds for the current step, ranked by the
platform's triage pass, goes at the end."""

from __future__ import annotations

import copy
import time
from unittest.mock import MagicMock

import pytest

from agent.conversation_loop import _apply_context_engine_selection
from plugins.context_engine import _EngineCollector

import hermes_infino
from hermes_infino import context, privacy, tables
from hermes_infino.context import ELIDE_STEP, FOUND_ROWS, KEEP_RESULTS, MIN_ELIDE_CHARS, InfinoContextEngine

from .helpers import PERSONAL_DB, TEAM_DB

SESSION = "20261204_221500_abc123"
RESULT_CHARS = 30_000  # one file read: 30 results pass ELIDE_FROM_CHARS


def request(results: int, chars: int = RESULT_CHARS) -> list[dict]:
    """A request as Hermes assembles it: the prompt, the task, then `results` tool steps."""
    messages: list[dict] = [
        {"role": "system", "content": "You review pull requests."},
        {"role": "user", "content": "Review PR 144."},
    ]
    for i in range(results):
        call = f"call_{i}"
        messages.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": call, "type": "function",
             "function": {"name": "read_file", "arguments": f'{{"path": "src/file{i}.ts"}}'}}]})
        messages.append({"role": "tool", "tool_call_id": call, "content": f"{i}:" + "x" * chars})
    return messages


def tool_contents(messages: list[dict]) -> list[str]:
    return [m["content"] for m in messages if m["role"] == "tool"]


def is_whole(content: str) -> bool:
    return content.endswith("x" * 100)


def test_a_small_request_goes_as_built():
    assert context.select(request(results=30, chars=100), SESSION) is None
    assert context.select(request(results=3), SESSION) is None


def test_older_results_leave_a_large_request_and_the_newest_stay_whole():
    messages = request(results=30)
    before = copy.deepcopy(messages)
    out = context.select(messages, SESSION)
    assert messages == before  # the request Hermes built is not changed in place
    assert len(out) == len(messages)
    contents = tool_contents(out)
    older = 30 - KEEP_RESULTS
    replaced = older - older % ELIDE_STEP
    assert [is_whole(c) for c in contents] == [False] * replaced + [True] * (30 - replaced)
    # Every replaced result keeps its call id, names its call, and says how to read it back.
    first = out[3]
    assert first["role"] == "tool" and first["tool_call_id"] == "call_0"
    assert 'read_file({"path": "src/file0.ts"})' in first["content"]
    assert f"{RESULT_CHARS + 2:,} characters" in first["content"]
    assert tables.session_sql(tables.sql_string(SESSION)) in first["content"]
    # The prompt, the task and every assistant step go as they were.
    assert [m for m in out if m["role"] != "tool"] == [m for m in messages if m["role"] != "tool"]


def test_the_replaced_part_moves_in_steps():
    """Results added within one step leave the start of the request as it was,
    so the provider's cache still covers it."""
    first = context.select(request(results=30), SESSION)
    next_ = context.select(request(results=31), SESSION)
    assert next_[: len(first)] == first
    older = 30 - KEEP_RESULTS
    later = context.select(request(results=30 + ELIDE_STEP), SESSION)
    replaced = older - older % ELIDE_STEP + ELIDE_STEP
    assert sum(not is_whole(c) for c in tool_contents(later)) == replaced


def test_a_short_result_stays_whole():
    messages = request(results=30)
    messages[3]["content"] = "ok"
    assert len("ok") < MIN_ELIDE_CHARS
    out = context.select(messages, SESSION)
    assert out[3]["content"] == "ok"
    assert not is_whole(out[5]["content"])


def test_hermes_loads_the_engine_from_the_plugin_directory():
    collector = _EngineCollector(engine_name="infino")
    hermes_infino.register(collector)
    assert isinstance(collector.engine, InfinoContextEngine)
    assert collector.engine.name == "infino"


def found_row(seq: int, result: str, session: str = SESSION) -> dict:
    return {"session_id": session, "seq": seq, "chunk": 0, "role": "tool", "tool_name": "read_file",
            "tool_args": "", "tool_result": result}


def test_what_infino_finds_for_the_step_goes_at_the_end():
    messages = request(results=30)
    asked = []

    def search(query, session):
        asked.append((query, session))
        return [found_row(4, "export function recordApplied() {}"),
                found_row(5, messages[-1]["content"]),  # still whole in the request: not repeated
                *[found_row(10 + i, f"older result {i}") for i in range(FOUND_ROWS + 2)]]

    out = context.select(messages, SESSION, search)
    # Asked with the agent's current step: its last call.
    assert asked == [('read_file {"path": "src/file29.ts"}', SESSION)]
    last = out[-1]["content"]
    assert last.startswith(messages[-1]["content"])  # the newest result, whole, then what was found
    assert "[Found in Infino for this step" in last
    assert "export function recordApplied() {}" in last
    assert last.count("--- read_file") == FOUND_ROWS
    assert out[:-1] == context.select(messages, SESSION)[:-1]  # everything before it as without a search


def test_a_found_result_is_left_out_only_when_the_request_carries_it_whole():
    """Two file reads that open with the same header are two results: the
    older one, replaced, is found and carried; the newest, whole, is not
    repeated, nor is one chunk of it."""
    header = "// Copyright 2026 Infino Authors. Licensed under the Apache License, Version 2.0.\n" * 4
    messages = request(results=30)
    messages[-1]["content"] = header + "export function recordApplied() {}\n" + "x" * RESULT_CHARS
    older = header + "export function markUnapplied() {}\n"
    newest = messages[-1]["content"]
    out = context.select(messages, SESSION, lambda query, session: [
        found_row(4, older), found_row(59, newest), found_row(59, newest[len(header):len(header) + 3_000])])
    last = out[-1]["content"]
    assert "export function markUnapplied() {}" in last
    assert last.count("--- read_file") == 1


def test_a_failed_search_leaves_the_replaced_lines_alone():
    def search(query, session):
        raise TimeoutError("no answer")

    assert context.select(request(results=30), SESSION, search) == context.select(request(results=30), SESSION)


def test_the_step_is_scrubbed_before_it_is_searched_with():
    """The query and its rerank question leave for the platform: a secret in the
    step is masked there as it is in the conversation rows, cut or not."""
    secret = "sk-ant-api03-" + "A1b2C3d4E5f6G7h8I9j0" * 4
    asked = []

    def search(query, session):
        asked.append(query)
        return []

    called = request(results=30)
    called[-2]["tool_calls"][0]["function"]["arguments"] = f'{{"command": "export KEY={secret}"}}'
    told = request(results=30) + [{"role": "user", "content": f"my key is {secret}"}]
    cut = request(results=30)
    cut[-2]["tool_calls"][0]["function"]["arguments"] = "x" * (context.QUERY_CHARS - 40) + " " + secret
    for messages in (called, told, cut):
        context.select(messages, SESSION, search)
    assert len(asked) == 3
    assert not any("A1b2C3d4" in q for q in asked)
    assert "export KEY=" in asked[0] and asked[1].startswith("my key is ")
    assert len(asked[2]) <= context.QUERY_CHARS


def test_the_engine_searches_this_session_ranked_for_the_step(env, platform):
    platform.databases.setdefault(TEAM_DB, {})[tables.CONVERSATIONS] = [
        found_row(4, "recordApplied writes the record after the load"),
        found_row(6, "recordApplied in another session", session="another-session"),
        found_row(8, "recordApplied marks paths unapplied first"),
    ]
    platform.schemas[(TEAM_DB, tables.CONVERSATIONS)] = tables.keyword_only(tables.CONVERSATIONS_SCHEMA)
    platform.rerank_supported = True
    platform.grade = lambda question, row: float(row["seq"])  # the triage pass prefers later messages
    rows = InfinoContextEngine()._search("recordApplied", SESSION)
    assert [r["seq"] for r in rows] == [8, 4]  # this session's, in the grader's order
    assert platform.reranked[-1]["rerank"]["question"] == "recordApplied"


@pytest.mark.parametrize("triage", [True, False])
def test_the_search_and_its_fallbacks_share_one_timeout(env, platform, monkeypatch, triage):
    """Each fallback request gets what is left of SEARCH_TIMEOUT_S, not all of it.
    With the triage pass, the keyword fallback's ranked search would answer only
    after the time is spent, so the request goes without it; without it, the
    plain search answers in what is left and still goes in."""
    keyword_conversations(platform, TEAM_DB, [found_row(4, "recordApplied writes the record after the load")])
    platform.rerank_supported = triage
    platform.rerank_delay_s = 0.4  # every ranked search: the vector leg's and the keyword fallback's
    monkeypatch.setattr(context, "SEARCH_TIMEOUT_S", 0.6)
    messages = request(results=30) + [{"role": "user", "content": "Where is recordApplied?"}]
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    start = time.monotonic()
    out = engine.select_context(messages)
    elapsed = time.monotonic() - start
    assert elapsed < 0.75  # two ranked searches in a row take 0.8 s
    assert ("recordApplied writes the record" in out[-1]["content"]) is not triage


def keyword_conversations(platform, database: str, rows: list[dict]) -> None:
    platform.databases.setdefault(database, {})[tables.CONVERSATIONS] = rows
    platform.schemas[(database, tables.CONVERSATIONS)] = tables.keyword_only(tables.CONVERSATIONS_SCHEMA)


def searched(platform) -> set[str]:
    return {path.rsplit("/", 1)[-1] for path, _ in platform.requests if "_search/" in path}


@pytest.mark.parametrize("how", ["personal profile", "personal search", "personal job's delivery"])
def test_a_personal_session_is_searched_where_its_rows_go(env, platform, how):
    """A session whose rows are written to the person's own database (privacy.py)
    is searched there, however it became personal."""
    env.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    keyword_conversations(platform, TEAM_DB, [found_row(6, "recordApplied as the team's tables hold it")])
    keyword_conversations(platform, PERSONAL_DB, [found_row(4, "recordApplied in the person's own tables")])
    messages = request(results=30)
    messages.append({"role": "user", "content": "Where is recordApplied?"})
    if how == "personal profile":
        env.setenv("INFINO_PERSONAL_PROFILE", "on")
    elif how == "personal search":
        privacy.note_personal(SESSION)  # as a call of infino_personal_search notes it
    else:
        env.setenv("INFINO_PERSONAL_JOBS", "email-digest")
        messages[1]["content"] = ("Cronjob Response: email-digest\n(job_id: a1b2c3)\n-------------\n\n"
                                  "Dr. Lee wrote about the visit.")
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    out = engine.select_context(messages)
    assert "recordApplied in the person's own tables" in out[-1]["content"]
    assert "as the team's tables hold it" not in out[-1]["content"]
    assert searched(platform) == {PERSONAL_DB}


def test_a_team_session_is_searched_in_the_teams_database(env, platform):
    env.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    env.setenv("INFINO_PERSONAL_JOBS", "email-digest")
    keyword_conversations(platform, TEAM_DB, [found_row(6, "recordApplied as the team's tables hold it")])
    keyword_conversations(platform, PERSONAL_DB, [found_row(4, "recordApplied in the person's own tables")])
    messages = request(results=30)
    messages[1]["content"] = ("Cronjob Response: weekly-report\n(job_id: d4e5f6)\n-------------\n\n"
                              "12 deploys.")  # a job not listed as personal
    messages.append({"role": "user", "content": "Where is recordApplied?"})
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    out = engine.select_context(messages)
    assert "as the team's tables hold it" in out[-1]["content"]
    assert searched(platform) == {TEAM_DB}


def test_a_personal_session_without_a_personal_database_is_not_searched(env, platform):
    """Its rows stay on this machine, so the team's database holds none of them."""
    keyword_conversations(platform, TEAM_DB, [found_row(6, "recordApplied as the team's tables hold it")])
    privacy.note_personal(SESSION)
    assert InfinoContextEngine()._search("recordApplied", SESSION) == []
    assert searched(platform) == set()


def test_hermes_sends_what_the_engine_selects(home):
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.bind_session_state(session_id=SESSION)
    agent = MagicMock()
    agent.session_id = SESSION
    agent.context_compressor = engine
    messages = request(results=30)
    history = copy.deepcopy(messages[1:])
    out = _apply_context_engine_selection(agent, messages, history, messages[1], logger=MagicMock())
    assert out is not messages
    assert out == context.select(messages, SESSION)
    assert history == messages[1:]  # Hermes's saved history is untouched


def test_the_engine_is_on_by_default_and_a_chosen_one_stays(home, tmp_path):
    from hermes_cli.config import load_config_readonly

    context.ensure_engine()  # a profile that has chosen no engine
    assert load_config_readonly()["context"]["engine"] == "infino"
    (tmp_path / "config.yaml").write_text("context:\n  engine: compressor\n")
    context.ensure_engine()  # one that chose Hermes's built-in engine keeps it
    assert load_config_readonly()["context"]["engine"] == "compressor"

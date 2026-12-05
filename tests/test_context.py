"""The Infino context engine against Hermes's own engine loading and request
selection, and a fake platform: every tool result but the current step's
leaves a large request, the request's start stays as the last one's, what
Infino finds for the current step, ranked by the platform's triage pass, goes
at the end, and compaction makes no model call."""

from __future__ import annotations

import copy
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agent.conversation_loop import _apply_context_engine_selection
from plugins.context_engine import _EngineCollector

import hermes_infino
from hermes_infino import context, privacy, tables
from agent.context_compressor import ContextCompressor
from agent.context_engine import ContextEngine
from hermes_state_registry import acquire, release_or_close

from hermes_infino.context import FOUND_ROWS, MIN_ELIDE_CHARS, InfinoContextEngine

from .helpers import PERSONAL_DB, TEAM_DB, local_rows, make_manager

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


def test_every_result_but_the_current_steps_leaves_a_large_request():
    """Nothing stays for being recent: the agent's current step, whose results
    it has not seen yet, goes whole, and Infino finds the rest."""
    messages = request(results=30)
    before = copy.deepcopy(messages)
    out = context.select(messages, SESSION)
    assert messages == before  # the request Hermes built is not changed in place
    assert len(out) == len(messages)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 29 + [True]
    # Every replaced result keeps its call id, names its call, and says how to read it back.
    first = out[3]
    assert first["role"] == "tool" and first["tool_call_id"] == "call_0"
    assert 'read_file({"path": "src/file0.ts"})' in first["content"]
    assert f"{RESULT_CHARS + 2:,} characters" in first["content"]
    assert tables.session_sql(tables.sql_string(SESSION)) in first["content"]
    # The prompt, the task and every assistant step go as they were.
    assert [m for m in out if m["role"] != "tool"] == [m for m in messages if m["role"] != "tool"]


def test_a_request_starts_as_the_last_one_did():
    """A step's results are replaced on the next step, where the new request
    differs from the last one anyway, so the provider's cache still covers
    everything before them."""
    first = context.select(request(results=30), SESSION)
    next_ = context.select(request(results=31), SESSION)
    assert next_[: len(first) - 1] == first[:-1]
    assert is_whole(first[-1]["content"]) and not is_whole(next_[len(first) - 1]["content"])


def test_parallel_calls_of_the_current_step_all_go_whole():
    messages = request(results=30)
    messages[-2]["tool_calls"].append({"id": "call_29b", "type": "function",
                                       "function": {"name": "terminal", "arguments": '{"command": "npm test"}'}})
    messages.append({"role": "tool", "tool_call_id": "call_29b", "content": "29b:" + "x" * RESULT_CHARS})
    out = context.select(messages, SESSION)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 29 + [True, True]


def test_a_new_ask_leaves_every_result_in_infino():
    """The turn ended with the agent's reply, so it has seen every result."""
    messages = request(results=30) + [{"role": "assistant", "content": "Reviewed."},
                                      {"role": "user", "content": "Now fix it."}]
    assert not any(is_whole(c) for c in tool_contents(context.select(messages, SESSION)))


def running_turn(results: int = 3) -> list[dict]:
    """A request whose first turn ended with the agent's reply, then a new
    ask and `results` steps of the turn that answers it."""
    messages = request(results=30) + [{"role": "assistant", "content": "Reviewed."},
                                      {"role": "user", "content": "Now fix it."}]
    for i in range(results):
        call = f"fix_{i}"
        messages.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": call, "type": "function",
             "function": {"name": "read_file", "arguments": f'{{"path": "src/fix{i}.ts"}}'}}]})
        messages.append({"role": "tool", "tool_call_id": call, "content": f"fix{i}:" + "x" * RESULT_CHARS})
    return messages


def test_a_gateways_running_turn_stays_whole():
    """A gateway's turn is written to Infino when it ends, not as it runs:
    until then its results are in Infino nowhere, so none of them is replaced.
    The earlier turn's are."""
    messages = running_turn()
    out = context.select(messages, SESSION, gateway=True)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 30 + [True] * 3
    # Elsewhere every result is in Infino as it happens: only the current step's stays.
    assert [is_whole(c) for c in tool_contents(context.select(messages, SESSION))] == [False] * 32 + [True]
    # A correction made while the turn ran carries the turn on; it starts no new one.
    corrected = messages[:-2] + [
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "Use the other file.",
         "api_content": context.CORRECTION_MARK + "\n\nUse the other file."},
    ] + messages[-2:]
    assert [is_whole(c) for c in tool_contents(context.select(corrected, SESSION, gateway=True))] == \
        [False] * 30 + [True] * 3
    request_form = [{**m, "content": m["api_content"]} if "api_content" in m else m for m in corrected]
    assert [is_whole(c) for c in tool_contents(context.select(request_form, SESSION, gateway=True))] == \
        [False] * 30 + [True] * 3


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
    assert asked == [("read_file { path :  src/file29.ts }", SESSION)]
    last = out[-1]["content"]
    assert last.startswith(messages[-1]["content"])  # the current step's result, whole, then what was found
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


APPOINTMENT = "Dentist appointment with Dr. Lee on Tuesday at 3pm"


@pytest.mark.parametrize("name,arguments", [
    ("infino_remember", {"content": APPOINTMENT, "scope": "personal"}),
    ("infino_forget", {"content": APPOINTMENT}),
    ("memory", {"action": "add", "target": "user", "content": APPOINTMENT}),
    ("infino_personal_search", {"query": APPOINTMENT}),
])
def test_a_personal_calls_text_is_not_searched_with(name, arguments):
    """The query and its rerank question go to the team's search: a call's
    personal text is withheld there as it is in the team's rows."""
    messages = request(results=30)
    messages[-2]["tool_calls"][0]["function"] = {"name": name, "arguments": json.dumps(arguments)}
    query = context.step_query(messages)
    assert name in query and "Dr. Lee" not in query and "Tuesday" not in query


@pytest.mark.parametrize("name,arguments", [
    ("infino_remember", {"content": APPOINTMENT}),
    ("infino_remember", {"content": APPOINTMENT, "scope": "team"}),
    ("memory", {"action": "add", "target": "memory", "content": APPOINTMENT}),
])
def test_a_team_calls_text_is_searched_with(name, arguments):
    messages = request(results=30)
    messages[-2]["tool_calls"][0]["function"] = {"name": name, "arguments": json.dumps(arguments)}
    assert "Dr. Lee on Tuesday" in context.step_query(messages)


def test_the_ask_is_searched_with_as_said_not_with_what_memory_recalled(home):
    """The request's copy of the ask carries the memory Hermes recalled for
    the turn, personal memory included; the search is asked with what was
    said, from the history Hermes hands the engine, or without it, with the
    request's ask up to the recall's fence."""
    from agent.turn_context import compose_multimodal_context_part, compose_user_api_content

    ask = "Where is recordApplied?"
    history = request(results=30)[1:] + [{"role": "user", "content": ask}]
    sent = [{"role": "system", "content": "You review pull requests."}, *copy.deepcopy(history)]
    sent[-1]["content"] = compose_user_api_content(ask, APPOINTMENT, "")
    multimodal = copy.deepcopy(sent)
    multimodal[-1]["content"] = [{"type": "text", "text": ask},
                                 {"type": "text", "text": compose_multimodal_context_part(APPOINTMENT, "")}]
    unfenced = copy.deepcopy(sent)  # a plugin's context alone has no fence: only the history tells it apart
    unfenced[-1]["content"] = compose_user_api_content(ask, "", APPOINTMENT)
    asked = []
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.bind_session_state(session_id=SESSION)
    engine._search = lambda query, session, messages=None: asked.append(query) or []
    agent = MagicMock()
    agent.session_id = SESSION
    agent.context_compressor = engine
    for request_messages in (sent, multimodal, unfenced):
        _apply_context_engine_selection(agent, request_messages, history, history[-1], logger=MagicMock())
    for request_messages in (sent, multimodal):
        context.select(request_messages, SESSION, lambda query, session: asked.append(query) or [])
    assert APPOINTMENT in sent[-1]["content"]  # what the request carries
    assert [q.strip() for q in asked] == [ask] * 5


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


@pytest.fixture
def installed(home, tmp_path, monkeypatch):
    """The plugin's directory installed in the profile as Hermes installs it;
    the modules Hermes's loaders import from it are removed after."""
    import hermes_cli.plugins

    monkeypatch.setattr(hermes_cli.plugins, "_plugin_managers_by_home", {})
    shutil.copytree(Path(hermes_infino.__file__).parent, tmp_path / "plugins" / "infino",
                    ignore=shutil.ignore_patterns("__pycache__"))
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if "infino" in name:
            module = sys.modules.pop(name)
            if name.endswith(".backend"):
                module._backends.clear()


def test_the_engine_hermes_loads_apart_from_the_provider_searches_where_the_provider_keeps_the_session(
        env, platform, installed):
    """Hermes imports the directory twice, once as the memory provider and once
    as the context engine. A session the provider made personal after the
    engine's first search (a personal search, here) is searched where its rows
    go from then on, not in the team's database."""
    from plugins.context_engine import load_context_engine
    from plugins.memory import load_memory_provider

    env.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    keyword_conversations(platform, TEAM_DB, [found_row(6, "recordApplied as the team's tables hold it")])
    keyword_conversations(platform, PERSONAL_DB, [found_row(4, "recordApplied in the person's own tables")])
    provider = load_memory_provider("infino")
    engine = load_context_engine("infino")
    assert provider is not None and engine is not None
    provider_package = type(provider).__module__.rsplit(".", 1)[0]
    assert provider_package != type(engine).__module__.rsplit(".", 1)[0]  # two copies of the plugin
    engine.bind_session_state(session_id=SESSION)
    messages = request(results=30) + [{"role": "user", "content": "Where is recordApplied?"}]
    assert "as the team's tables hold it" in engine.select_context(messages)[-1]["content"]
    sys.modules[f"{provider_package}.privacy"].note_personal(SESSION)  # as the provider's personal search notes it
    platform.requests.clear()
    out = engine.select_context(messages)
    assert "recordApplied in the person's own tables" in out[-1]["content"]
    assert searched(platform) == {PERSONAL_DB}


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


def test_the_engine_is_not_hermess_compressor():
    """Nothing is summarized: everything is in Infino, ranked for each step."""
    engine = InfinoContextEngine()
    assert isinstance(engine, ContextEngine) and not isinstance(engine, ContextCompressor)


def test_compaction_leaves_older_steps_in_infino():
    """Hermes compacts only when a request would not fit the model's context.
    The engine then leaves the results, and if need be the oldest steps, in
    Infino: no call is parted from its result, and the system prompt, the
    last ask and the current step stay."""
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    engine.update_from_response({"prompt_tokens": engine.threshold_tokens, "completion_tokens": 10,
                                 "total_tokens": engine.threshold_tokens + 10})
    assert engine.should_compress()
    messages = request(results=30)
    before = copy.deepcopy(messages)
    out = engine.compress(messages)
    assert messages == before
    assert out[0] == messages[0]  # the system prompt
    assert out[1]["content"].startswith("Review PR 144.") and "left in Infino" in out[1]["content"]
    assert tables.session_sql(tables.sql_string(SESSION)) in out[1]["content"]
    assert out[-2:] == messages[-2:]  # the current step, whole
    assert len(out) < len(messages)
    ids = {c["id"] for m in out if m["role"] == "assistant" for c in m.get("tool_calls") or ()}
    assert ids == {m["tool_call_id"] for m in out if m["role"] == "tool"}
    assert engine.compression_count == 1


@pytest.mark.parametrize("payload", ["arguments", "reasoning"])
def test_compaction_counts_what_the_calls_send_too(payload):
    """A step's size is its calls' arguments and replayed reasoning as well as
    its results: code an `execute_code` ran is sent again with every request.
    Compaction brings a session of large steps and short results within the
    threshold, by Hermes's own estimate."""
    from agent.model_metadata import estimate_messages_tokens_rough

    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    messages = request(results=30, chars=10)
    for i, m in enumerate(messages):
        for call in m.get("tool_calls") or ():
            if payload == "arguments":
                call["function"] = {"name": "execute_code",
                                    "arguments": json.dumps({"code": f"# {i}\n" + "y" * 25_000})}
            else:
                m["reasoning_content"] = f"{i}: " + "z" * 25_000
    assert estimate_messages_tokens_rough(messages) > engine.threshold_tokens
    out = engine.compress(messages)
    assert estimate_messages_tokens_rough(out) <= engine.threshold_tokens
    assert out[-2:] == messages[-2:]  # the current step, whole
    assert "left in Infino" in out[1]["content"]
    ids = {c["id"] for m in out if m["role"] == "assistant" for c in m.get("tool_calls") or ()}
    assert ids == {m["tool_call_id"] for m in out if m["role"] == "tool"}
    # Calls that fit keep every step.
    small = request(results=30, chars=10)
    assert engine.compress(small) == small


@pytest.mark.parametrize("where", ["telegram", "cli"])
def test_compaction_on_a_gateway_keeps_the_turn_its_provider_has_not_written(home, tmp_path, where):
    """A gateway's provider writes the turn when it ends, from the history
    Hermes compacted: the turn's results reach Infino whole only if compaction
    left them so. Elsewhere they were written as they happened."""
    _, provider = make_manager(tmp_path, platform=where)
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    engine.on_session_start(SESSION, platform=where)
    messages = running_turn()
    out = engine.compress(messages)
    whole = [c for c in tool_contents(out) if is_whole(c)]
    if where == "cli":
        assert whole == [messages[-1]["content"]]
        return
    assert out[-6:] == messages[-6:]  # the turn, as it was
    assert out[-7]["content"].startswith("Now fix it.")  # its ask, with a line on the steps left in Infino
    assert len(out) < len(messages)  # the earlier turn's steps are left in Infino
    provider.sync_turn("Now fix it.", "Fixed.", session_id=SESSION, messages=out[1:])
    provider._drain()
    rows = sorted(local_rows(tmp_path, tables.CONVERSATIONS), key=lambda r: r["seq"])
    stored = [r["tool_result"] for r in rows if r["role"] == "tool"]
    assert stored == [f"fix{i}:" + "x" * RESULT_CHARS for i in range(3)]


@pytest.mark.parametrize("chars, budget", [(RESULT_CHARS, 1_000_000), (1_000, 10_000)],
                         ids=["results replaced", "steps left out"])
def test_a_compacted_history_is_searched_however_small(chars, budget):
    """What compaction left in Infino is in the request nowhere else, so the
    next request is searched though it is too small to replace anything."""
    compacted = context.fit(request(results=30, chars=chars), SESSION, budget_chars=budget)
    replaced = any(c.startswith(context.ELIDED_MARK) for c in tool_contents(compacted))
    assert replaced is (chars == RESULT_CHARS) and (len(compacted) < 62) is (chars != RESULT_CHARS)
    compacted.append({"role": "user", "content": "Where is recordApplied?"})
    assert context._chars(compacted) < context.ELIDE_FROM_CHARS
    asked = []

    def search(query, session):
        asked.append((query, session))
        return [found_row(4, "export function recordApplied() {}")]

    out = context.select(compacted, SESSION, search)
    assert asked == [("Where is recordApplied?", SESSION)]
    assert out[:-1] == compacted[:-1]
    assert out[-1]["content"].startswith("Where is recordApplied?")
    assert "export function recordApplied() {}" in out[-1]["content"]
    # Nothing found: the request goes as built.
    assert context.select(compacted, SESSION, lambda query, session: []) is None
    # A small history never compacted is not searched.
    small = request(results=3) + [{"role": "user", "content": "Where is recordApplied?"}]
    assert context.select(small, SESSION, search) is None and len(asked) == 1


def test_the_engine_searches_after_its_compaction(env, platform):
    keyword_conversations(platform, TEAM_DB, [found_row(4, "recordApplied writes the record after the load")])
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.bind_session_state(session_id=SESSION)
    compacted = engine.compress(request(results=30))
    compacted.append({"role": "user", "content": "Where is recordApplied?"})
    assert context._chars(compacted) < context.ELIDE_FROM_CHARS
    out = engine.select_context(compacted)
    assert "recordApplied writes the record after the load" in out[-1]["content"]
    assert searched(platform) == {TEAM_DB}


def test_a_session_within_the_threshold_is_not_compacted():
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.update_from_response({"prompt_tokens": 1_000, "completion_tokens": 10, "total_tokens": 1_010})
    assert not engine.should_compress()


def test_compaction_that_needs_no_step_dropped_keeps_every_step():
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=1_000_000)
    engine.bind_session_state(session_id=SESSION)
    out = engine.compress(request(results=30))
    assert out == context.select(request(results=30), SESSION)


def test_a_session_hermes_moved_to_a_new_id_still_finds_its_earlier_results(env, platform):
    """Hermes gives a session it compacts a new id; the results from before
    keep the old one, and the search still finds them."""
    child = SESSION + "-2"
    keyword_conversations(platform, TEAM_DB, [
        found_row(4, "recordApplied writes the record after the load"),
        found_row(2, "recordApplied after the compaction", session=child),
        found_row(6, "recordApplied in another session", session="another-session"),
    ])
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    engine.on_session_start(child, boundary_reason="compression", old_session_id=SESSION)
    rows = engine._search("recordApplied", child)
    assert sorted(r["seq"] for r in rows) == [2, 4]
    engine.on_session_start("a-new-session")  # /new: nothing carries on
    assert engine._search("recordApplied", "a-new-session") == []


def session_store(tmp_path):
    """Hermes's session store with SESSION compacted into SESSION-2, and a
    /branch, a /new and a delegate's run started from SESSION, as Hermes
    marks them."""
    db = acquire(tmp_path / "state.db")
    db.create_session(SESSION, "cli")
    db.end_session(SESSION, "compression")
    db.create_session(SESSION + "-2", "cli", parent_session_id=SESSION)
    for fork, marker in (("branch", "_branched_from"), ("new", "_reset_from"), ("delegate", "_delegate_from")):
        db.create_session(fork, "cli", parent_session_id=SESSION, model_config={marker: SESSION})
    return db


def test_a_resumed_session_finds_the_results_of_the_sessions_it_was_compacted_from(env, platform, tmp_path):
    keyword_conversations(platform, TEAM_DB, [
        found_row(4, "recordApplied writes the record after the load"),
        found_row(2, "recordApplied after the compaction", session=SESSION + "-2"),
    ] + [found_row(6, f"recordApplied in the {fork}", session=fork) for fork in ("branch", "new", "delegate")])
    db = session_store(tmp_path)
    try:
        # A new process, or a gateway's agent built for the next message.
        engine = InfinoContextEngine()
        engine.bind_session_state(db, SESSION + "-2")
        assert sorted(r["tool_result"] for r in engine._search("recordApplied", SESSION + "-2")) == [
            "recordApplied after the compaction", "recordApplied writes the record after the load"]
        # /resume on a running agent starts the session without binding it.
        engine.on_session_start("another-session")
        assert engine._search("recordApplied", "another-session") == []
        engine.on_session_start(SESSION + "-2", old_session_id="another-session")
        assert len(engine._search("recordApplied", SESSION + "-2")) == 2
        # A /branch, a /new and a delegate's run carry nothing of SESSION on.
        for fork in ("branch", "new", "delegate"):
            fresh = InfinoContextEngine()
            fresh.bind_session_state(db, fork)
            assert [r["tool_result"] for r in fresh._search("recordApplied", fork)] == [f"recordApplied in the {fork}"]
    finally:
        release_or_close(db)


def test_a_store_that_cannot_be_read_still_finds_the_sessions_own_results(env, platform, tmp_path, monkeypatch):
    keyword_conversations(platform, TEAM_DB, [
        found_row(4, "recordApplied writes the record after the load"),
        found_row(2, "recordApplied after the compaction", session=SESSION + "-2"),
    ])
    db = session_store(tmp_path)
    try:
        def busy(self, session_id):
            raise sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(type(db), "get_compression_lineage", busy)
        engine = InfinoContextEngine()
        engine.bind_session_state(db, SESSION + "-2")
        assert [r["tool_result"] for r in engine._search("recordApplied", SESSION + "-2")] == [
            "recordApplied after the compaction"]
    finally:
        release_or_close(db)


def test_the_query_has_no_phrase_in_it():
    """A call's JSON arguments are quoted; a quoted part of a query is a phrase,
    which a `tool_result` index without token positions refuses (HTTP 400), so
    every search failed and nothing Infino found went into a request."""
    messages = request(results=30)
    messages[-2]["content"] = 'Reading "the loader" next.'
    query = context.step_query(messages)
    assert '"' not in query
    assert "read_file" in query and "src/file29.ts" in query and "the loader" in query

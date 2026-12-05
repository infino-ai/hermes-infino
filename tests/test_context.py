"""The Infino context engine against Hermes's own engine loading and request
selection, and a fake platform: once a request is large, every request asks
Infino for the current step (one statement over this session's results, graded
by the platform's triage pass) and carries what Infino returns, in place of
the earlier results it holds, and compaction makes no model call."""

from __future__ import annotations

import copy
import json
from typing import Callable, Optional
import sqlite3
import time
from unittest.mock import MagicMock

import pytest

from agent.conversation_loop import _apply_context_engine_selection
from plugins.context_engine import _EngineCollector

import hermes_infino
from hermes_infino import context, privacy, tables
from agent.context_compressor import ContextCompressor
from agent.context_engine import ContextEngine
from agent.model_metadata import estimate_messages_tokens_rough
from hermes_state_registry import acquire, release_or_close

from hermes_infino.context import MIN_ELIDE_CHARS, InfinoContextEngine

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


# Every call id a test request has: Infino holds all their results.
HELD = frozenset([f"call_{i}" for i in range(100)] + [f"fix_{i}" for i in range(10)] + ["call_29b"])


def nothing(query: str, session: str, messages: Optional[list] = None) -> context.Found:
    """Infino holds every earlier result and ranks none for the step."""
    return context.Found([], HELD)


def answer(*rows: dict) -> Callable:
    """A search that answers with `rows`, Infino holding every earlier result."""
    return lambda query, session, messages=None: context.Found(list(rows), HELD)


def ranked(content: str) -> bool:
    return content.startswith(context.RANKED_MARK)


def test_a_small_request_goes_as_built():
    assert context.select(request(results=30, chars=100), SESSION, nothing) is None
    assert context.select(request(results=3), SESSION, nothing) is None


def test_without_an_answer_from_infino_the_request_goes_as_built():
    """No search, one that failed, or one that cannot say what Infino holds."""
    def failed(query, session):
        raise TimeoutError("no answer")

    assert context.select(request(results=30), SESSION) is None
    assert context.select(request(results=30), SESSION, failed) is None
    assert context.select(request(results=30), SESSION, lambda query, session: context.Found([], None)) is None


def test_a_result_infino_does_not_hold_yet_goes_as_it_is():
    """A result not in Infino yet (written a moment ago, not synced) is in the
    request whole: a line pointing to Infino would point at nothing."""
    out = context.select(request(results=30), SESSION,
                         lambda query, session: context.Found([], HELD - {"call_3", "call_8"}))
    assert [i for i, c in enumerate(tool_contents(out)) if is_whole(c)] == [3, 8, 29]


def test_what_infino_does_not_rank_leaves_a_large_request():
    """Nothing stays for being recent: only the agent's current step, whose
    results it has not seen yet, goes whole; what Infino returns for the step
    takes the place of the rest."""
    messages = request(results=30)
    before = copy.deepcopy(messages)
    out = context.select(messages, SESSION, nothing)
    assert messages == before  # the request Hermes built is not changed in place
    assert len(out) == len(messages)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 29 + [True]
    # Every replaced result keeps its call id, names its call, and says how to read it back.
    first = out[3]
    assert first["role"] == "tool" and first["tool_call_id"] == "call_0"
    assert 'read_file({"path": "src/file0.ts"})' in first["content"]
    assert f"{RESULT_CHARS + 2:,} characters" in first["content"]
    assert tables.session_sql(tables.sql_string(SESSION)) in first["content"]
    assert "call again" not in first["content"]
    # The prompt, the task and every assistant step go as they were.
    assert [m for m in out if m["role"] != "tool"] == [m for m in messages if m["role"] != "tool"]


def test_a_request_starts_as_the_last_one_did():
    """A step's results are replaced on the next step, where the new request
    differs from the last one anyway, so the provider's cache still covers
    everything before them."""
    first = context.select(request(results=30), SESSION, nothing)
    next_ = context.select(request(results=31), SESSION, nothing)
    assert next_[: len(first) - 1] == first[:-1]
    assert is_whole(first[-1]["content"]) and not is_whole(next_[len(first) - 1]["content"])


def test_parallel_calls_of_the_current_step_all_go_whole():
    messages = request(results=30)
    messages[-2]["tool_calls"].append({"id": "call_29b", "type": "function",
                                       "function": {"name": "terminal", "arguments": '{"command": "npm test"}'}})
    messages.append({"role": "tool", "tool_call_id": "call_29b", "content": "29b:" + "x" * RESULT_CHARS})
    out = context.select(messages, SESSION, nothing)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 29 + [True, True]


def test_a_new_ask_leaves_every_result_in_infino():
    """The turn ended with the agent's reply, so it has seen every result."""
    messages = request(results=30) + [{"role": "assistant", "content": "Reviewed."},
                                      {"role": "user", "content": "Now fix it."}]
    assert not any(is_whole(c) for c in tool_contents(context.select(messages, SESSION, nothing)))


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
    out = context.select(messages, SESSION, nothing, gateway=True)
    assert [is_whole(c) for c in tool_contents(out)] == [False] * 30 + [True] * 3
    # Elsewhere every result is in Infino as it happens: only the current step's stays.
    assert [is_whole(c) for c in tool_contents(context.select(messages, SESSION, nothing))] == [False] * 32 + [True]
    # A correction made while the turn ran carries the turn on; it starts no new one.
    corrected = messages[:-2] + [
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "Use the other file.",
         "api_content": context.CORRECTION_MARK + "\n\nUse the other file."},
    ] + messages[-2:]
    assert [is_whole(c) for c in tool_contents(context.select(corrected, SESSION, nothing, gateway=True))] == \
        [False] * 30 + [True] * 3
    request_form = [{**m, "content": m["api_content"]} if "api_content" in m else m for m in corrected]
    assert [is_whole(c) for c in tool_contents(context.select(request_form, SESSION, nothing, gateway=True))] == \
        [False] * 30 + [True] * 3


def test_a_short_result_stays_whole():
    messages = request(results=30)
    messages[3]["content"] = "ok"
    assert len("ok") < MIN_ELIDE_CHARS
    out = context.select(messages, SESSION, nothing)
    assert out[3]["content"] == "ok"
    assert not is_whole(out[5]["content"])


def test_hermes_loads_the_engine_from_the_plugin_directory():
    collector = _EngineCollector(engine_name="infino")
    hermes_infino.register(collector)
    assert isinstance(collector.engine, InfinoContextEngine)
    assert collector.engine.name == "infino"


def found_row(seq: int, result: str, session: str = SESSION, call: str = "", chunk: int = 0) -> dict:
    return {"session_id": session, "seq": seq, "chunk": chunk, "role": "tool", "tool_name": "read_file",
            "tool_args": "", "tool_result": result, "tool_call_id": call or f"call_{seq}"}


def test_what_infino_returns_for_the_step_is_the_context():
    """Each request asks Infino for the current step and carries what it
    returns: a result it ranked becomes Infino's text for it, next to its call;
    the others become a line. Nothing else changes."""
    messages = request(results=30)
    asked = []

    def search(query, session):
        asked.append((query, session))
        return context.Found([found_row(7, "export function recordApplied() {}"),
                              found_row(2, "def fit(messages): ...")], HELD)

    out = context.select(messages, SESSION, search)
    # Asked with the agent's current step: its last call.
    assert asked == [("read_file { path :  src/file29.ts }", SESSION)]
    contents = tool_contents(out)
    assert [i for i, c in enumerate(contents) if ranked(c)] == [2, 7]
    assert contents[7].endswith("\nexport function recordApplied() {}")
    assert 'read_file({"path": "src/file7.ts"})' in contents[7].splitlines()[0]
    assert [i for i, c in enumerate(contents) if is_whole(c)] == [29]  # the current step
    assert all(c.startswith(context.ELIDED_MARK) for i, c in enumerate(contents) if i not in (2, 7, 29))
    assert [m for m in out if m["role"] != "tool"] == [m for m in messages if m["role"] != "tool"]
    assert [m["tool_call_id"] for m in out if m["role"] == "tool"] == \
        [m["tool_call_id"] for m in messages if m["role"] == "tool"]


def test_a_long_results_ranked_chunks_go_in_their_order():
    """A long result is in Infino as chunks: the chunks Infino returns for the
    step go next to its call, in their order in the result, each once."""
    first, third = "def select(messages):\n    ...", "def fit(messages):\n    ..."
    out = context.select(request(results=30), SESSION, answer(
        found_row(5, third, chunk=2), found_row(5, first, chunk=0), found_row(5, third, chunk=2)))
    assert tool_contents(out)[5].endswith(f"\n{first}\n…\n{third}")


def test_ranked_results_go_in_best_first_within_the_budget():
    """What Infino returns goes in, best first, while the request stays within
    ELIDE_FROM_CHARS; the rest of it stays a line."""
    messages = request(results=30)
    out = context.select(messages, SESSION, answer(
        *[found_row(i, f"{i}:" + "z" * 20_000) for i in range(28, -1, -1)]))  # the newest best
    carried_ = [i for i, c in enumerate(tool_contents(out)) if ranked(c)]
    assert context._chars(out) <= context.ELIDE_FROM_CHARS
    assert carried_ == list(range(29 - len(carried_), 29)) and 2 < len(carried_) < 29


def test_the_step_is_scrubbed_before_it_is_searched_with():
    """The query and its rerank question leave for the platform: a secret in the
    step is masked there as it is in the conversation rows, cut or not."""
    secret = "sk-ant-api03-" + "A1b2C3d4E5f6G7h8I9j0" * 4
    asked = []

    def search(query, session):
        asked.append(query)
        return context.Found([], HELD)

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
    rows = InfinoContextEngine()._search("recordApplied", SESSION).rows
    assert [r["seq"] for r in rows] == [8, 4]  # this session's, in the grader's order
    assert platform.reranked[-1]["rerank"]["question"] == "recordApplied"
    assert set(platform.sql_searches) == {TEAM_DB}  # hybrid, refused for a keyword-only table, then keyword


def test_the_search_is_one_statement_filtered_to_the_session():
    """The session is in the statement's WHERE, which scopes the search before
    it ranks: in a team database the top rows are this session's, not the
    team's with this session's few left after."""
    sql = context.search_sql("it's recordApplied", (SESSION, "earlier"))
    assert sql.startswith("SELECT session_id, seq, chunk, role, tool_name, tool_args, tool_result, tool_call_id, score FROM ")
    assert ("FROM hybrid_search('conversations', 'tool_result', 'it''s recordApplied', 'embedding', "
            '{{q:"it\'s recordApplied"}}, 50) ') in sql
    assert f"WHERE session_id IN ('{SESSION}', 'earlier') AND role = 'tool'" in sql
    keyword = context.search_sql("recordApplied", (SESSION,), vector=False)
    assert "FROM bm25_search('conversations', 'tool_result', 'recordApplied', 50) " in keyword


@pytest.mark.parametrize("triage", [True, False])
def test_the_search_and_its_fallbacks_share_one_timeout(env, platform, monkeypatch, triage):
    """Each fallback request gets what is left of SEARCH_TIMEOUT_S, not all of it.
    With the triage pass, the keyword fallback's ranked search would answer only
    after the time is spent, so the request goes without it; without it, the
    plain search answers in what is left and still goes in."""
    text = "recordApplied writes the record after the load" + BIG
    keyword_conversations(platform, TEAM_DB, [found_row(4, text, call="call_0")])
    platform.rerank_supported = triage
    platform.rerank_delay_s = 0.4  # every ranked search: the vector leg's and the keyword fallback's
    monkeypatch.setattr(context, "SEARCH_TIMEOUT_S", 0.6)
    messages = ranked_request(text)
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    start = time.monotonic()
    out = engine.select_context(messages)
    elapsed = time.monotonic() - start
    assert elapsed < 0.75  # two ranked searches in a row take 0.8 s
    # With the triage pass the time runs out: no ranking, the request goes as built.
    assert (out is None) is triage
    assert triage or carried(out, text)


BIG = "\n" + "y" * 3_000  # a result long enough to be left out


def ranked_request(*results: str) -> list[dict]:
    """A large request whose first results are `results`, then an ask."""
    messages = request(results=30)
    for k, text in enumerate(results):
        messages[3 + 2 * k]["content"] = text
    return messages + [{"role": "user", "content": "Where is recordApplied?"}]


def carried(out: list[dict], text: str) -> bool:
    """Whether `out` carries `text` as Infino returned it for the step."""
    return any(m["role"] == "tool" and ranked(m["content"]) and m["content"].endswith("\n" + text) for m in out)


def keyword_conversations(platform, database: str, rows: list[dict]) -> None:
    """`database`'s conversations as `rows`, and a row for each other result of
    a ranked_request, as Infino holds every result written as it happened;
    those rows match none of the tests' questions."""
    given = {r["tool_call_id"] for r in rows}
    held = [found_row(100 + i, f"{i}: an earlier result", call=f"call_{i}")
            for i in range(30) if f"call_{i}" not in given]
    platform.databases.setdefault(database, {})[tables.CONVERSATIONS] = rows + held
    platform.schemas[(database, tables.CONVERSATIONS)] = tables.keyword_only(tables.CONVERSATIONS_SCHEMA)


def searched(platform) -> set[str]:
    return set(platform.sql_searches)


@pytest.mark.parametrize("how", ["personal profile", "personal search", "personal job's delivery"])
def test_a_personal_session_is_searched_where_its_rows_go(env, platform, how):
    """A session whose rows are written to the person's own database (privacy.py)
    is searched there, however it became personal."""
    env.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    team, own = "recordApplied as the team's tables hold it" + BIG, "recordApplied in the person's own tables" + BIG
    keyword_conversations(platform, TEAM_DB, [found_row(6, team, call="call_0")])
    keyword_conversations(platform, PERSONAL_DB, [found_row(4, own, call="call_1")])
    messages = ranked_request(team, own)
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
    assert carried(out, own) and not carried(out, team)
    assert searched(platform) == {PERSONAL_DB}


def test_a_team_session_is_searched_in_the_teams_database(env, platform):
    env.setenv("INFINO_PERSONAL_DATABASE", PERSONAL_DB)
    env.setenv("INFINO_PERSONAL_JOBS", "email-digest")
    team, own = "recordApplied as the team's tables hold it" + BIG, "recordApplied in the person's own tables" + BIG
    keyword_conversations(platform, TEAM_DB, [found_row(6, team, call="call_0")])
    keyword_conversations(platform, PERSONAL_DB, [found_row(4, own, call="call_1")])
    messages = ranked_request(team, own)
    messages[1]["content"] = ("Cronjob Response: weekly-report\n(job_id: d4e5f6)\n-------------\n\n"
                              "12 deploys.")  # a job not listed as personal
    engine = InfinoContextEngine()
    engine.bind_session_state(session_id=SESSION)
    out = engine.select_context(messages)
    assert carried(out, team) and not carried(out, own)
    assert searched(platform) == {TEAM_DB}


def test_a_personal_session_without_a_personal_database_is_not_searched(env, platform):
    """Its rows stay on this machine, so the team's database holds none of them."""
    keyword_conversations(platform, TEAM_DB, [found_row(6, "recordApplied as the team's tables hold it")])
    privacy.note_personal(SESSION)
    assert InfinoContextEngine()._search("recordApplied", SESSION).rows == []
    assert searched(platform) == set()


def test_hermes_sends_what_the_engine_selects(home):
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.bind_session_state(session_id=SESSION)
    agent = MagicMock()
    agent.session_id = SESSION
    agent.context_compressor = engine
    engine._search = nothing  # Infino holds every result and ranks none
    messages = request(results=30)
    history = copy.deepcopy(messages[1:])
    out = _apply_context_engine_selection(agent, messages, history, messages[1], logger=MagicMock())
    assert out is not messages
    assert out == context.select(messages, SESSION, nothing)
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


def kept_here(provider, messages: list[dict]) -> None:
    """`messages` in this machine's tables, each turn written as the provider
    writes it: where Infino holds a session when the profile is not signed in."""
    asks = [i for i, m in enumerate(messages) if m["role"] == "user"]
    for k, i in enumerate(asks):
        end = asks[k + 1] if k + 1 < len(asks) else len(messages)
        provider.sync_turn(messages[i]["content"], "", session_id=SESSION, messages=messages[1:end])
    provider._drain()


def test_compaction_leaves_older_steps_in_infino(home, tmp_path):
    """Hermes compacts only when a request would not fit the model's context.
    The engine then leaves the results, and if need be the oldest steps, in
    Infino: no call is parted from its result, and the system prompt, the
    last ask and the current step stay."""
    _, provider = make_manager(tmp_path)
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    engine.update_from_response({"prompt_tokens": engine.threshold_tokens, "completion_tokens": 10,
                                 "total_tokens": engine.threshold_tokens + 10})
    assert engine.should_compress()
    messages = request(results=30)
    kept_here(provider, messages)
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


def written(i: int) -> list[dict]:
    """A step whose call carries the cost: a file written, answered with a short line."""
    return [{"role": "assistant", "content": "", "tool_calls": [
                {"id": f"call_{i}", "type": "function",
                 "function": {"name": "write_file", "arguments": json.dumps(
                     {"path": f"src/file{i}.ts", "content": "x" * 10_000})}}]},
            {"role": "tool", "tool_call_id": f"call_{i}", "content": "Wrote it."}]


def screenshot(i: int) -> list[dict]:
    """A step whose result carries the cost: an image, with a short line of text."""
    return [{"role": "assistant", "content": "", "tool_calls": [
                {"id": f"call_{i}", "type": "function",
                 "function": {"name": "browser_screenshot", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"call_{i}", "content": [
                {"type": "text", "text": "The page."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]}]


@pytest.mark.parametrize("step", [written, screenshot], ids=["call arguments", "images"])
def test_compaction_counts_the_session_as_hermes_does(home, tmp_path, step):
    """Hermes compacts when its estimate passes the threshold, and that
    estimate counts each call's arguments and each image: a session whose cost
    is there, not in its messages' text, is brought within the threshold too."""
    _, provider = make_manager(tmp_path)
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    messages = request(results=0) + [m for i in range(30) for m in step(i)]
    kept_here(provider, messages)
    assert estimate_messages_tokens_rough(messages) > engine.threshold_tokens
    out = engine.compress(messages)
    assert estimate_messages_tokens_rough(out) <= engine.threshold_tokens * context.FIT_TO_THRESHOLD
    assert out[1]["content"].startswith("Review PR 144.") and context.LEFT_OUT_MARK in out[1]["content"]
    assert out[-2:] == messages[-2:]  # the current step, whole
    # Within the budget, nothing is left out: every step stays.
    assert context.fit(messages, SESSION, estimate_messages_tokens_rough(messages), found=nothing("", SESSION)) == \
        messages


def test_compaction_leaves_in_infino_only_what_it_holds(home, tmp_path):
    """Compaction leaves out only what Infino is known to hold: with no answer
    from Infino (a failed search, or one that does not know what it holds),
    or on a machine whose tables do not hold the session, the history stays
    as it is. A step whose result Infino does not hold stays, and so does
    every step after the last result it holds."""
    messages = request(results=30)
    budget = estimate_messages_tokens_rough(messages) // 10
    assert context.fit(messages, SESSION, budget) == messages
    assert context.fit(messages, SESSION, budget, found=context.Found([], None)) == messages
    assert context.fit(messages, SESSION, budget, found=context.Found([], frozenset())) == messages

    def failed(query, session, messages=None):
        raise TimeoutError("no answer")

    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=20_000)
    engine.bind_session_state(session_id=SESSION)
    engine._search = failed
    assert engine.compress(messages) == messages
    del engine._search
    assert engine.compress(messages) == messages  # not signed in, and this machine holds none of it

    out = context.fit(messages, SESSION, budget, found=context.Found([], HELD - {"call_3", "call_20"}))
    kept = {m["tool_call_id"]: m["content"] for m in out if m["role"] == "tool"}
    assert is_whole(kept["call_3"]) and is_whole(kept["call_20"])  # not in Infino: whole, with their calls
    assert "call_0" not in kept and context.LEFT_OUT_MARK in out[1]["content"]
    # A message after the last result Infino holds may not be in Infino yet.
    later = {f"call_{i}" for i in range(25, 30)}
    at = next(i for i, m in enumerate(messages) if m.get("tool_call_id") == "call_26") + 1
    messages = messages[:at] + [{"role": "assistant", "content": "Still reading."}] + messages[at:]
    out = context.fit(messages, SESSION, 1, found=context.Found([], HELD - later - {"call_3"}))
    kept = {m["tool_call_id"]: m["content"] for m in out if m["role"] == "tool"}
    assert set(kept) == later | {"call_3"} and all(is_whole(c) for c in kept.values())
    assert {"role": "assistant", "content": "Still reading."} in out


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
    # The earlier turn was written when it ended; elsewhere, the running one as it ran too.
    kept_here(provider, messages if where == "cli" else messages[:-7])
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
    assert stored == [f"{i}:" + "x" * RESULT_CHARS for i in range(30)] + \
        [f"fix{i}:" + "x" * RESULT_CHARS for i in range(3)]


def test_compaction_keeps_what_infino_ranks_whole(env, platform):
    """Compaction is the same choice made in the saved history: a result
    Infino ranks for the step stays whole there; the rest is left in Infino."""
    text = "recordApplied writes the record after the load" + BIG
    keyword_conversations(platform, TEAM_DB, [found_row(4, text, call="call_0")])
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.bind_session_state(session_id=SESSION)
    messages = ranked_request(text)
    out = engine.compress(messages)
    assert carried(out, text)
    assert sum(is_whole(c) for c in tool_contents(out)) == 1  # the current step's; every other earlier result is a line
    assert sum(c.startswith(context.ELIDED_MARK) for c in tool_contents(out)) == 28
    assert searched(platform) == {TEAM_DB}


def test_a_session_within_the_threshold_is_not_compacted():
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=200_000)
    engine.update_from_response({"prompt_tokens": 1_000, "completion_tokens": 10, "total_tokens": 1_010})
    assert not engine.should_compress()


def test_compaction_that_needs_no_step_dropped_keeps_every_step(home, tmp_path):
    _, provider = make_manager(tmp_path)
    kept_here(provider, request(results=30))
    engine = InfinoContextEngine()
    engine.update_model(model="test-model", context_length=1_000_000)
    engine.bind_session_state(session_id=SESSION)
    out = engine.compress(request(results=30))
    assert out == context.select(request(results=30), SESSION, nothing)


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
    rows = engine._search("recordApplied", child).rows
    assert sorted(r["seq"] for r in rows) == [2, 4]
    engine.on_session_start("a-new-session")  # /new: nothing carries on
    assert engine._search("recordApplied", "a-new-session").rows == []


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
        assert sorted(r["tool_result"] for r in engine._search("recordApplied", SESSION + "-2").rows) == [
            "recordApplied after the compaction", "recordApplied writes the record after the load"]
        # /resume on a running agent starts the session without binding it.
        engine.on_session_start("another-session")
        assert engine._search("recordApplied", "another-session").rows == []
        engine.on_session_start(SESSION + "-2", old_session_id="another-session")
        assert len(engine._search("recordApplied", SESSION + "-2").rows) == 2
        # A /branch, a /new and a delegate's run carry nothing of SESSION on.
        for fork in ("branch", "new", "delegate"):
            fresh = InfinoContextEngine()
            fresh.bind_session_state(db, fork)
            assert [r["tool_result"] for r in fresh._search("recordApplied", fork).rows] == [f"recordApplied in the {fork}"]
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
        assert [r["tool_result"] for r in engine._search("recordApplied", SESSION + "-2").rows] == [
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


def test_the_query_withholds_what_a_personal_call_says():
    """The query leaves the agent for the team's search: a call that writes the
    person's own memory says it there as it does in the team's tables, withheld;
    a call that writes the team's memory says it whole."""
    def step(target: str) -> list[dict]:
        messages = request(results=2)
        messages.append({"role": "assistant", "content": "Noting that.", "tool_calls": [
            {"id": "mem", "type": "function", "function": {"name": "memory", "arguments": json.dumps(
                {"action": "add", "target": target, "content": "Dr. Lee moved the cardiology visit"})}}]})
        return messages

    personal = context.step_query(step("user"))
    assert "Dr. Lee" not in personal and "cardiology" not in personal
    assert privacy.WITHHELD in personal and "memory" in personal and "Noting that." in personal
    team = context.step_query(step("memory"))
    assert "Dr. Lee moved the cardiology visit" in team and privacy.WITHHELD not in team

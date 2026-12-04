"""The Infino context engine against Hermes's own engine loading and request
selection: older tool output leaves a large request, the newest stays whole,
and the replaced part moves in steps so the request's start stays the same."""

from __future__ import annotations

import copy
from unittest.mock import MagicMock

from agent.conversation_loop import _apply_context_engine_selection
from plugins.context_engine import _EngineCollector

import hermes_infino
from hermes_infino import context, tables
from hermes_infino.context import ELIDE_STEP, KEEP_RESULTS, MIN_ELIDE_CHARS, InfinoContextEngine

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


def test_hermes_sends_what_the_engine_selects():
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

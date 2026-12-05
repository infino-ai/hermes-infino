"""A long session replayed through the context engine one request at a time, as
Hermes would send it, checked for what Hermes and the providers rely on:

- every request keeps Hermes's messages, roles and order, and each tool result
  its call id, so each call still has its result;
- the prompt, the task and every assistant message go unchanged; the current
  step's results go whole; each older result is replaced, in the request only,
  by what Infino returned for it or by a line; nothing is added;
- each request starts as the one before did, so the provider's cache holds;
- Hermes's own converters turn every request into a valid Anthropic and
  Responses request: each tool_use / function_call keeps its result.
"""

from __future__ import annotations

import copy
import json

import pytest

from hermes_infino import context

SESSION = "20261204_231500_replay"
STEPS = 70
# Parallel calls every few steps, as agents make them.
PARALLEL_EVERY = 5
# Result sizes vary as file reads, test runs and searches do.
SIZES = (40_000, 300, 12_000, 1_500, 25_000, 6_000, 80)


def call_id(step: int, k: int) -> str:
    return f"call_{step}_{k}"


def session(steps: int) -> list[dict]:
    """The request Hermes builds after `steps` steps of one long turn."""
    messages: list[dict] = [
        {"role": "system", "content": "You review pull requests."},
        {"role": "user", "content": "Review PR 144."},
    ]
    for step in range(steps):
        n = 2 if step % PARALLEL_EVERY == 0 else 1
        calls = [{"id": call_id(step, k), "type": "function",
                  "function": {"name": "read_file" if k == 0 else "terminal",
                               "arguments": json.dumps({"path": f"src/f{step}_{k}.ts"})}}
                 for k in range(n)]
        messages.append({"role": "assistant", "content": f"Step {step}: reading.", "tool_calls": calls})
        for k in range(n):
            size = SIZES[(step + k) % len(SIZES)]
            body = f"{step}.{k}:" + "x" * size
            # Some tools answer with content parts rather than a string.
            content = [{"type": "text", "text": body}] if (step + k) % 11 == 0 else body
            messages.append({"role": "tool", "tool_call_id": call_id(step, k), "content": content})
    return messages


RANKED = "export function recordApplied() {}"


def found(query: str, session_id: str) -> context.Found:
    """Infino's answer for each step: it holds every result and ranks step 4's file read."""
    held = frozenset(call_id(step, k) for step in range(STEPS) for k in range(2))
    return context.Found([{"session_id": session_id, "seq": 9, "chunk": 0, "role": "tool", "tool_name": "read_file",
                           "tool_args": "", "tool_result": RANKED, "tool_call_id": call_id(4, 0)}], held)


def replay() -> list[tuple[list[dict], list[dict]]]:
    """(the request Hermes built, the one the engine sends) for each step."""
    pairs = []
    for steps in range(1, STEPS + 1):
        built = session(steps)
        before = copy.deepcopy(built)
        sent = context.select(built, SESSION, found)
        assert built == before  # Hermes's own list is never changed in place
        pairs.append((built, sent if sent is not None else built))
    return pairs


def text(m: dict) -> str:
    return context._text(m.get("content"))


def test_every_request_keeps_hermes_messages_roles_and_call_ids():
    selected = 0
    for built, sent in replay():
        assert len(sent) == len(built)
        for b, s in zip(built, sent):
            assert s["role"] == b["role"]
            assert s.get("tool_call_id") == b.get("tool_call_id")
            if b["role"] != "tool":
                assert s == b  # prompt, task and assistant steps (with their calls) go unchanged
            assert set(s) == set(b)  # no key added or dropped
        # The current step's results go whole.
        for i in range(context._current(built), len(built)):
            assert text(sent[i]).startswith(text(built[i]))
        # Each call's result is still right after its call, under its id.
        ids = {c["id"] for m in sent if m["role"] == "assistant" for c in m.get("tool_calls") or ()}
        assert ids == {m["tool_call_id"] for m in sent if m["role"] == "tool"}
        selected += sent is not built
    assert selected > STEPS // 2  # most of a long turn is selected


def test_what_infino_returns_takes_its_results_place():
    replaced = 0
    for built, sent in replay():
        for b, s in zip(built, sent):
            if b.get("tool_call_id") == call_id(4, 0) and s is not b:
                assert text(s).startswith(context.RANKED_MARK) and text(s).endswith("\n" + RANKED)
                replaced += 1
    assert replaced


def test_each_request_starts_as_the_one_before_did():
    """A request's messages before the previous step's results are the
    previous request's, so the provider's prompt cache covers them. Only the
    first request that is replaced at all starts differently."""
    pairs = replay()
    moved = 0
    for (prev_built, prev), (_, sent) in zip(pairs, pairs[1:]):
        shared = context._current(prev_built)
        if sent[:shared] != prev[:shared]:
            moved += 1
    assert moved <= 1


def test_hermes_converts_every_request_for_anthropic():
    convert = pytest.importorskip("agent.anthropic_message_convert").convert_messages_to_anthropic
    for built, sent in replay():
        _, original = convert(copy.deepcopy(built))
        _, converted = convert(copy.deepcopy(sent))
        assert len(converted) == len(original)
        uses = [b["id"] for m in converted if m["role"] == "assistant" for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "tool_use"]
        results = [b["tool_use_id"] for m in converted if m["role"] == "user" and isinstance(m["content"], list)
                   for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
        assert uses and sorted(uses) == sorted(results)


def test_hermes_converts_every_request_for_responses():
    adapter = pytest.importorskip("agent.codex_responses_adapter")
    to_input = getattr(adapter, "_chat_messages_to_responses_input", None)
    preflight = getattr(adapter, "_preflight_codex_input_items", None)
    if to_input is None or preflight is None:
        pytest.skip("this Hermes release converts Responses input elsewhere")
    for built, sent in replay():
        items = preflight(to_input(copy.deepcopy(sent)))  # raises on an invalid request
        assert len(items) == len(preflight(to_input(copy.deepcopy(built))))
        calls = [i["call_id"] for i in items if i.get("type") == "function_call"]
        outputs = [i["call_id"] for i in items if i.get("type") == "function_call_output"]
        assert calls and sorted(calls) == sorted(outputs)

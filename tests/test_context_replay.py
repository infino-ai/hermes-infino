"""A long session replayed through the context engine one request at a time, as
Hermes would send it, checked for what Hermes and the providers rely on:

- every request keeps Hermes's messages, roles, order and call ids: the
  prompt, the task and every assistant message go unchanged, the current
  step's results go whole, an older result is whole or a line, and the
  request ends with what Infino returned;
- each request starts as the one before did, except when the turn has grown
  by another ELIDE_STEP_CHARS, so the provider's prompt cache holds;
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


def found(query: str, session_id: str) -> list[dict]:
    """Infino's answer for each step: step 4's file read."""
    return [{"session_id": session_id, "seq": 9, "chunk": 0, "role": "tool", "content": "",
             "tool_name": "read_file", "tool_args": "", "tool_result": RANKED}]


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


def test_every_request_keeps_hermes_messages_and_ends_with_what_infino_returned():
    selected = 0
    for built, sent in replay():
        if sent is built:
            continue
        selected += 1
        assert len(sent) == len(built) + 1
        for b, s in zip(built, sent):
            assert s["role"] == b["role"] and s.get("tool_call_id") == b.get("tool_call_id")
            if b["role"] != "tool":
                assert s == b  # prompt, task and assistant steps (with their calls) go unchanged
            else:
                assert s == b or text(s).startswith(context.ELIDED_MARK)
        for i in range(context._current(built), len(built)):
            assert sent[i] == built[i]  # the current step's results go whole
        assert sent[-1]["role"] == "user" and text(sent[-1]).startswith(context.CONTEXT_MARK)
        assert text(sent[-1]).endswith("\n" + RANKED)
    assert STEPS // 3 < selected < STEPS  # the turn goes whole until it is large


def test_each_request_starts_as_the_one_before_did():
    pairs = replay()
    moved = 0
    for (prev_built, prev), (_, sent) in zip(pairs, pairs[1:]):
        if prev is prev_built or sent[:len(prev_built)] != prev[:len(prev_built)]:
            moved += prev is not prev_built
    assert moved <= 1 + sum(len(text(m)) for m in session(STEPS)) // context.ELIDE_STEP_CHARS
    assert moved < STEPS // 5


def test_hermes_converts_every_request_for_anthropic():
    convert = pytest.importorskip("agent.anthropic_message_convert").convert_messages_to_anthropic
    for _, sent in replay():
        _, converted = convert(copy.deepcopy(sent))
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
    for _, sent in replay():
        items = preflight(to_input(copy.deepcopy(sent)))  # raises on an invalid request
        calls = [i["call_id"] for i in items if i.get("type") == "function_call"]
        outputs = [i["call_id"] for i in items if i.get("type") == "function_call_output"]
        assert calls and sorted(calls) == sorted(outputs)

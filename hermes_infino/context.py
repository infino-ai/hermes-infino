"""The Infino context engine: a long session's requests carry its recent steps
whole and leave its older tool output in Infino.

Hermes builds every model request from the session's whole history, so an
agent that reads files and runs commands for many steps sends every earlier
result again on each step. Within one turn nothing shortens them: the built-in
compressor prunes tool output only from turns that have ended, and summarizes
only near the context limit. This plugin already writes every tool result to
Infino's `conversations` table as it happens, whole (live.py), and the agent
reads that table with the Infino tools, so older output does not have to ride
on every request.

The engine is Hermes's own ContextCompressor (compaction near the context
limit, unchanged) plus `select_context()`, which Hermes calls before every
model request. Once a request is large (ELIDE_FROM_CHARS), each tool result
older than the newest KEEP_RESULTS is replaced, in that request only, by a
line naming the call and the query that reads its output back from Infino. Hermes's saved history
is untouched, so a later request can still carry any result whole.

The provider caches the start of each request, and a request whose start
changes is billed again in full from the change on. So the line between kept
and replaced moves in steps of ELIDE_STEP results, not one result per request:
for ELIDE_STEP requests in a row the replaced part is the same, and only the
new steps are billed in full.

Selected with `context.engine: infino` in the profile's config.yaml. Without
that line Hermes keeps its built-in compressor and this module is not used.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from agent.context_compressor import ContextCompressor

from . import tables

ENGINE_NAME = "infino"

# A request below this many characters of message text (about 60,000 tokens)
# goes out as Hermes built it.
ELIDE_FROM_CHARS = 240_000
# The newest tool results, which the agent is working from, always go whole.
KEEP_RESULTS = 12
# The kept/replaced line moves this many results at a time (the provider's cache).
ELIDE_STEP = 8
# A result shorter than this costs less than the line that would replace it.
MIN_ELIDE_CHARS = 2_000
# How much of the call's arguments the replacing line repeats.
ARGS_CHARS = 300


def _text(content: Any) -> str:
    """A message's text: a string, or the text parts of a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _calls(messages: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Each tool call's id: its tool's name and its arguments, as the assistant wrote them."""
    calls: dict[str, tuple[str, str]] = {}
    for m in messages:
        for call in m.get("tool_calls") or ():
            if not isinstance(call, dict):
                continue
            fn = call.get("function") or {}
            args = fn.get("arguments", "")
            calls[str(call.get("id", ""))] = (
                str(fn.get("name", "")),
                args if isinstance(args, str) else json.dumps(args, default=str),
            )
    return calls


def elided(name: str, args: str, chars: int, session: str) -> str:
    """What a replaced result says instead: the call, its size, and how to read it from Infino."""
    shown = args if len(args) <= ARGS_CHARS else args[:ARGS_CHARS] + "…"
    where = (
        f"Its full result is in Infino; read it with `infino_sql`: {tables.session_sql(tables.sql_string(session))}"
        if session else "This session's messages and tool results are in Infino's `conversations` table."
    )
    return (
        f"[Output of an earlier call, left out of this request to keep it small: {name or 'tool'}({shown}), "
        f"{chars:,} characters. {where} Or make the call again.]"
    )


def select(messages: list[dict[str, Any]], session: str = "") -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is;
    `session` is the Hermes session the request belongs to."""
    if sum(len(_text(m.get("content"))) for m in messages) < ELIDE_FROM_CHARS:
        return None
    results = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    older = len(results) - KEEP_RESULTS
    if older < ELIDE_STEP:
        return None
    calls = _calls(messages)
    out = list(messages)
    changed = False
    for i in results[: older - older % ELIDE_STEP]:
        m = out[i]
        chars = len(_text(m.get("content")))
        if chars < MIN_ELIDE_CHARS:
            continue
        name, args = calls.get(str(m.get("tool_call_id", "")), ("", ""))
        out[i] = {**m, "content": elided(name, args, chars, session)}
        changed = True
    return out if changed else None


class InfinoContextEngine(ContextCompressor):
    """Hermes's ContextCompressor, whose requests leave older tool output in Infino."""

    def __init__(self) -> None:
        # Hermes sets the model, its context length and the provider with
        # update_model() once it has chosen this engine.
        super().__init__(model="", quiet_mode=True)

    @property
    def name(self) -> str:
        return ENGINE_NAME

    def select_context(
        self, request_messages: list[dict[str, Any]], *, conversation_messages: list[dict[str, Any]] | None = None,
        incoming_message: dict[str, Any] | None = None, budget_tokens: int = 0,
    ) -> list[dict[str, Any]] | None:
        # ContextCompressor.bind_session_state keeps the session Hermes runs it in.
        return select(request_messages, getattr(self, "_session_id", "") or "")

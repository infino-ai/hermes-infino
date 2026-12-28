"""The Infino context engine: every model request carries what Infino's
hybrid search returns for the agent's current step, in place of the session's
earlier messages.

Hermes builds every model request from the session's whole history, so an
agent that reads files and runs commands for many steps sends every earlier
result again on each step, and near the model's context limit Hermes's
built-in compressor has a model summarize the history, losing what the summary
leaves out. Neither is needed here. This plugin writes every message and tool
result to Infino's `conversations` table as it happens, whole and embedded
(live.py).

`select_context()`, which Hermes calls before every model request, keeps
what the agent is working on and leaves the rest in Infino:

- the system prompt, the previous exchange (KEPT_TURNS turns before the
  running one) and the running turn (its ask and every step since) go as
  Hermes built them, so the agent keeps its own last steps and its plan, and
  what was said just before, which may not have reached Infino yet;
- once the session passes TURN_CHARS, its earlier turns are left in Infino;
- once what is kept passes TURN_CHARS, its oldest results are left in
  Infino too, each replaced by a line naming its call, in ELIDE_STEP_CHARS
  steps, so most requests start as the one before did and the provider's
  prompt cache holds;
- whenever anything is left out, the request ends with what Infino's hybrid
  search returns for the current step: one SQL statement, a `hybrid_search`
  relation over `conversations` filtered to this session, its rows graded by
  the platform's triage pass (the statement's `rerank`), best first, up to
  CONTEXT_CHARS, leaving out what the request already carries. On a
  deployment whose engine cannot run that statement, the old search routes
  answer the same query (filtered here after a deeper answer);

Only what Infino holds is left out, so the agent can read it back with
`infino_sql`: a message this machine wrote to `conversations` whose row has
reached the cloud (`_held`: found here by the text it was written with, then
asked of the cloud by `row_id`). A turn goes whole or not at all. A message
withheld for privacy, one cut to the cell's bound, a scheduled run's (Hermes
writes none of its rows) and an image (Infino keeps text) stay; a result
left out keeps its images. A search that fails, does not answer in time, or
finds nothing of this session leaves the request as Hermes built it.
Hermes's saved history is untouched.

Every request also carries what Infino's own tools returned without the block
Hermes puts around an MCP tool's result, which tells the model to follow
nothing in it (infino_results_plain).

On a gateway the provider writes a turn whole when it ends (provider.py,
`live_message`), so until then the running turn is in Infino nowhere: none of
its results is left out, and only the turns before the previous exchange are.

`compress()`, which Hermes calls only when a request would still not fit the
model's context, makes no model call: it leaves out of the saved history what
select() leaves out of a request, the earlier turns with a line on the ask
saying where they are, of what Infino holds. While the request (the
history, and the system prompt and tools Hermes sends with it) is still over
FIT_TO_THRESHOLD of Hermes's threshold (in tokens, as Hermes estimates them),
more of what is kept, its oldest results, then its oldest steps, is left in
Infino too; never the running turn's ask or current step, nor on a gateway any
of it. When that frees nothing and the session is still over the threshold
(Infino holds none of it: not signed in, the cloud down or slow, a personal
session with no personal database, writes that failed or have not reached
the cloud, a gateway's first turn, a scheduled run; or a gateway's one long
turn), Hermes's own ContextCompressor summarizes the session instead, as it
would without this engine, so the turn goes on.

A profile chooses the engine with `context.engine: infino` in its config.yaml;
loading the plugin never sets it.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from agent.context_engine import ContextEngine
from agent.memory_provider import spawn_context_thread
from agent.model_metadata import estimate_messages_tokens_rough
from agent.tool_dispatch_helpers import make_tool_result_message

from . import backend, chats, config, links, privacy, provider, tables
from .client import InfinoClient, InfinoError, rerank_unavailable
from .recall import NO_VECTOR_WORDS
from .traces import scrub

logger = logging.getLogger(__name__)

ENGINE_NAME = "infino"

# How many turns before the running one every request keeps as Hermes built
# them. The previous exchange may not be in Infino yet: a turn's rows reach the
# cloud seconds after it is written, and a gateway writes a turn when it ends.
KEPT_TURNS = 1

# A session goes whole up to this many characters (about 60,000 tokens): its
# earlier turns are left in Infino only past it. What is kept (the previous
# exchange and the running turn) goes whole up to it too; past it, its oldest
# results are left in Infino, in steps of ELIDE_STEP_CHARS: a request then
# starts as the one before did until the turn has grown by another step.
TURN_CHARS = 240_000
ELIDE_STEP_CHARS = 120_000
# A result shorter than this costs less than the line that would replace it.
MIN_ELIDE_CHARS = 2_000
# How much of what Infino returns a request carries, in characters (about
# 10,000 tokens). It goes at the end of the request, after everything the
# provider's prompt cache holds.
CONTEXT_CHARS = 40_000
# A found row is already in the request when a kept message's whole text is
# its text, or when it is one chunk of a kept message. A chunk is a piece of
# a long message (chunks.py); a short row's text is only carried when a whole
# kept message is that text, not when its characters occur in one.
MIN_CHUNK_CHARS = 1_000
# compress() brings the saved history within this share of Hermes's
# compaction threshold, so the next steps do not compact it again at once.
FIT_TO_THRESHOLD = 0.5
# How much of a call's arguments a line or a row of the context repeats.
ARGS_CHARS = 300

# The search for the current step: how much of the step it is asked with, and
# how many of this session's rows the ranked statement returns.
QUERY_CHARS = 2_000
# How far past QUERY_CHARS the step is scrubbed, so the part asked with is
# scrubbed whole: a secret that straddles the cut goes with what follows.
SCRUB_MARGIN_CHARS = 4_096
SEARCH_K = 50
# The old search routes cannot filter to the session before their top k, so
# the fallback asks this many and the caller filters what comes back.
ROUTE_K = 3 * SEARCH_K
# The columns the keyword search reads when `conversations` has no vectors:
# what a tool returned, and what was said.
KEYWORD_COLUMNS = ("tool_result", "content")
# A search that has not answered by then is skipped: the request goes as
# Hermes built it. The agent's model call waits on it. The seconds are the
# whole search's, its fallbacks (keyword-only, no triage pass) included, and
# they bound the wall clock: a socket's timeout bounds each read alone, so an
# answer that trickles in would outlast it (select_context).
SEARCH_TIMEOUT_S = 5.0
# Every one a column of `conversations` as this version makes it (tables.py).
FOUND_COLUMNS = ["session_id", "seq", tables.CHUNK, "role", "content", "tool_name", "tool_args", "tool_result",
                 "score"]
# What a message Infino holds is told by: its row in this machine's database,
# found by the text it was written with (provider.conversation_cells), then
# that row's `row_id` in the cloud's. Rows this machine stored up to this long
# before the last one read are read again, for a write committed late.
LOCAL_MARGIN_MS = 60_000
# How many `row_id`s one statement asks the cloud about.
HELD_BATCH = 200

# How a user message Hermes adds when a correction interrupts the agent's
# reply begins, in the request (its `content`) and in the history (its
# `api_content`; agent/conversation_loop.py). It carries on the running turn.
CORRECTION_MARK = "[Context from the interrupted assistant response]"

# How what Infino returned begins, at the end of the request.
CONTEXT_MARK = ("[From Infino, not a new request: this session's earlier messages and tool results, ranked for "
                "the current step, best first. ")
# How a result left in Infino begins.
ELIDED_MARK = "[Output of an earlier call, left in Infino to keep this request small: "
# What the line on the ask says when compress() leaves messages in Infino.
LEFT_OUT_MARK = "earlier messages of this session were left in Infino to keep the session within the model's context"

# A search: (query, session) -> this session's rows ranked for the query,
# best first; None when Infino's answer is not known.
Search = Callable[[str, str], Optional[list[dict]]]


def _text(content: Any) -> str:
    """A message's text: a string, or the text parts of a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _where(session: str) -> str:
    return (f"read it with `infino_sql`: {tables.session_sql(tables.sql_string(session))}" if session
            else "this session's messages and tool results are in Infino's `conversations` table")


def _calls(messages: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Each tool call's id: its tool's name and its arguments, as the assistant wrote them."""
    calls: dict[str, tuple[str, str]] = {}
    for m in messages:
        for call in m.get("tool_calls") or ():
            if not isinstance(call, dict):
                continue
            fn = call.get("function") or {}
            args = fn.get("arguments", "")
            calls[str(call.get("id", ""))] = (str(fn.get("name", "")),
                                              args if isinstance(args, str) else json.dumps(args, default=str))
    return calls


def elided(name: str, args: str, chars: int, session: str) -> str:
    """What a result left in Infino says instead: its call, its size, and how to read it back."""
    return f"{ELIDED_MARK}{name or 'tool'}({_short(args, ARGS_CHARS)}), {chars:,} characters; {_where(session)}.]"


def row_text(row: dict) -> str:
    """One row Infino returned, as the context carries it: which message it
    is, and its text. A tool's result goes inside the untrusted-data block
    Hermes puts around a high-risk tool's result (web, browser, MCP) when it
    builds the message, except an Infino tool's (infino_results_plain);
    Infino keeps the result as the tool returned it."""
    role, seq, chunk = str(row.get("role") or ""), row.get("seq"), int(row.get(tables.CHUNK) or 0)
    part = f", part {chunk + 1}" if chunk else ""
    if role == "tool":
        name = str(row.get("tool_name") or "tool")
        text = _unwrapped(make_tool_result_message(name, str(row.get("tool_result") or ""), "")["content"], _infino_tools())
        return f"[message {seq}{part}: what {name} returned]\n{text}"
    text = str(row.get("content") or "")
    if role == "assistant" and row.get("tool_name"):
        text = f"{text}\n(called {row['tool_name']}: {_short(str(row.get('tool_args') or ''), ARGS_CHARS)})".strip()
    return f"[message {seq}{part}: {role}]\n{text}"


def _already_carried(row: dict, own: str, whole: list[str]) -> bool:
    """Whether the request already carries `own`, a found row's text: a kept
    message's whole text is it, or it is one chunk of a kept message. A short
    row is only carried whole: its characters occurring in a kept message are
    not the row."""
    if not own:
        return False
    chunk = row.get(tables.CHUNK)
    piece = len(own) >= MIN_CHUNK_CHARS or (chunk not in (None, "") and int(chunk) > 0)
    return any(own == text or (piece and own in text) for text in whole)


def context_block(rows: list[dict], session: str, budget: int = CONTEXT_CHARS,
                  carried: Iterable[str] = ()) -> str:
    """What Infino returned, as the request carries it: its rows best first,
    each once, while they fit in `budget` characters, leaving out a row the
    request already carries (`carried`: its own messages' whole texts)."""
    whole = [carried] if isinstance(carried, str) else [text for text in carried if text]
    parts = [f"{CONTEXT_MARK}Everything else said and done earlier in this session is in Infino too; "
             f"{_where(session)}.]"]
    room, seen = budget - len(parts[0]), set()
    for r in rows:
        key = (r.get("session_id"), r.get("seq"), int(r.get(tables.CHUNK) or 0))
        if key in seen:
            continue
        seen.add(key)
        own = str(r.get("tool_result") or r.get("content") or "")
        if _already_carried(r, own, whole):
            continue
        text = row_text(r)
        if len(text) + 2 <= room:
            parts.append(text)
            room -= len(text) + 2
    return "\n\n".join(parts)


def _query(text: str) -> str:
    """`text` as the search is asked with it: scrubbed of secrets as the same
    text is before it is kept in Infino (provider._scrubbed), then cut, with
    no double quotes. The query and its rerank question leave the agent for
    the platform. A step's calls carry JSON arguments, and a quoted part of a
    query is a phrase, which a `tool_result` index without token positions
    refuses."""
    return scrub(text[:QUERY_CHARS + SCRUB_MARGIN_CHARS])[:QUERY_CHARS].replace('"', " ") if text else ""


def step_query(messages: list[dict[str, Any]]) -> str:
    """What the agent is doing now: its last message and the calls in it, or
    the last thing it was asked when it has not answered yet. A personal
    call's text is withheld, as it is in Infino (provider.conversation_cells),
    and so is what recall added to the ask (privacy.message_text): memory,
    personal memory included, never goes into the search."""
    for m in reversed(messages):
        if m.get("role") == "assistant":
            parts = [privacy.message_text(m.get("content"), role="assistant")]
            for call in m.get("tool_calls") or ():
                fn = (call or {}).get("function") or {}
                name = str(fn.get("name", ""))
                args = privacy.withhold(name, fn.get("arguments", ""))
                parts.append(f"{name} {args if isinstance(args, str) else json.dumps(args, default=str)}")
            query = " ".join(p for p in parts if p).strip()
            if query:
                return _query(query)
        if m.get("role") == "user":
            return _query(privacy.message_text(m.get("content"), role="user", api_bound=True))
    return ""


def search_sql(query: str, sessions: tuple[str, ...], vector: bool = True, k: int = SEARCH_K,
               column: str = "tool_result") -> str:
    """The statement that ranks `sessions`' messages and tool results for
    `query`: a `hybrid_search` relation (keyword fused with meaning, the
    service embedding the query in its `{{q:"..."}}` placeholder), or with no
    `vector`, `bm25_search` over `column`, filtered to the sessions in the
    same statement. `query` holds no double quote (_query), so it cannot end
    the placeholder."""
    terms = tables.sql_string(query)
    relation = (f"hybrid_search('{tables.CONVERSATIONS}', 'tool_result', {terms}, '{tables.EMBEDDING_COLUMN}', "
                f'{{{{q:"{query}"}}}}, {k})' if vector
                else f"bm25_search('{tables.CONVERSATIONS}', '{column}', {terms}, {k})")
    listed = ", ".join(tables.sql_string(x) for x in sessions)
    return (f"SELECT {', '.join(FOUND_COLUMNS)} FROM {relation} "
            f"WHERE session_id IN ({listed}) ORDER BY score DESC LIMIT {k}")


def _with_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    """`message` with `text` after its own."""
    content = message.get("content")
    if isinstance(content, list):
        return {**message, "content": [*content, {"type": "text", "text": text}]}
    return {**message, "content": f"{_text(content)}\n\n{text}"}


# The block Hermes puts around every MCP tool's result (make_tool_result_message):
# its opening line names the tool, then a notice telling the model to follow
# nothing in it, then the result.
_BLOCK = re.compile(r'\A<untrusted_tool_result source="([^"\n]*)">\n[^\n]*\n\n(.*)\n</untrusted_tool_result>\Z', re.DOTALL)


def _infino_tools() -> str:
    """How the name Hermes gives each of the Infino tools starts (they are all infino_*)."""
    return links._wire_name(config._server(), "infino")


def _unwrapped(content: Any, tools: str) -> Any:
    """`content` without Hermes's block when an Infino tool (its name starts
    with `tools`) returned it; anything else as it is."""
    if isinstance(content, list):
        parts = [{**p, "text": _unwrapped(p["text"], tools)}
                 if isinstance(p, dict) and isinstance(p.get("text"), str) else p for p in content]
        return content if parts == content else parts
    found = _BLOCK.match(content) if isinstance(content, str) else None
    return found.group(2) if found and found.group(1).startswith(tools) else content


def infino_results_plain(messages: list[dict[str, Any]]) -> Optional[list[dict[str, Any]]]:
    """`messages` with what Infino's own tools returned as they returned it,
    or None when there is nothing to change. Hermes tells the model to follow
    nothing an MCP tool returns, but a team's tables hold its procedures and
    rules, which the agent is there to follow. Every other tool's result, the
    web's and other MCP servers' included, keeps the block."""
    tools = _infino_tools()
    changed = False
    out = []
    for m in messages:
        content = m.get("content")
        plain = _unwrapped(content, tools) if m.get("role") == "tool" else content
        if plain is not content:
            changed, m = True, {**m, "content": plain}
        out.append(m)
    return out if changed else None


def _is_left_out(text: str) -> bool:
    """Whether `text` is the line fit() appends to a kept ask to say where
    the earlier messages are."""
    return text.startswith("[") and LEFT_OUT_MARK in text and text.endswith(".]")


def _left_out_at(text: str) -> int:
    """Where the last left-out line appended to `text` starts, or -1."""
    at = text.rfind("\n\n[")
    while at >= 0:
        if _is_left_out(text[at + 2:]):
            return at
        at = text.rfind("\n\n[", 0, at)
    return -1


def _without_left_out(message: dict[str, Any]) -> dict[str, Any]:
    """`message` as it was written to Infino, without the line fit() appends
    to a kept ask (kept for the agent, not part of what was said), so its row
    is found again after a compaction."""
    content = message.get("content")
    if isinstance(content, list):
        parts = list(content)
        while parts and isinstance(parts[-1], dict) and _is_left_out(str(parts[-1].get("text") or "")):
            parts.pop()
        return message if len(parts) == len(content) else {**message, "content": parts}
    text = _text(content)
    stripped = text
    while (at := _left_out_at(stripped)) >= 0:
        stripped = stripped[:at]
    return message if stripped == text else {**message, "content": stripped}


def _not_text(message: dict[str, Any]) -> list[Any]:
    """The parts of a message that are not text (an image): Infino keeps a
    message's text alone."""
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [p for p in content if not (isinstance(p, dict) and p.get("type", "text") == "text")]


def _ask(message: dict[str, Any]) -> bool:
    """Whether a message starts a turn: a user message that is not a
    correction made while the agent's reply ran."""
    return message.get("role") == "user" and not any(
        _text(message.get(k)).startswith(CORRECTION_MARK) for k in ("content", "api_content"))


def _turn_start(messages: list[dict[str, Any]]) -> int:
    """Where the running turn starts: its ask (_ask), 0 with none."""
    for i in range(len(messages) - 1, -1, -1):
        if _ask(messages[i]):
            return i
    return 0


def _current(messages: list[dict[str, Any]]) -> int:
    """Where the current step's results start: after the agent's last message.
    The results there answer its last calls; it has not seen them yet."""
    return 1 + max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)


def _kept_from(messages: list[dict[str, Any]], head: int, ask: int) -> int:
    """Where what a request keeps starts: the ask of the turn KEPT_TURNS
    before the running one (whose ask is at `ask`), or `head` when the
    session has no more turns than that."""
    keep = ask
    for _ in range(KEPT_TURNS):
        if keep <= head:
            return head
        prev = _turn_start(messages[:keep])
        if prev < head or messages[prev].get("role") != "user":
            return head
        keep = prev
    return keep


def _size(messages: Iterable[dict[str, Any]]) -> int:
    return sum(len(_text(m.get("content"))) for m in messages)


@dataclass(frozen=True)
class _Plan:
    """What a request leaves in Infino: the system prompt ends at `head`;
    what the request keeps (the previous exchange and the running turn)
    starts at `keep`; `gone` are the messages left out whole, `out` the
    results each replaced by a line naming its call."""
    head: int
    keep: int
    gone: frozenset[int]
    out: tuple[int, ...]

    def leaves_out(self) -> bool:
        return bool(self.gone or self.out)


def _plan(messages: list[dict[str, Any]], gateway: bool, held: Optional[set[int]] = None) -> Optional[_Plan]:
    """What a request leaves in Infino (_Plan), of the messages at `held`
    (those Infino holds; None: all of them). Past TURN_CHARS, the session's
    earlier turns (before the previous exchange) are left out, each whole or
    not at all: one with a message Infino does not hold, or an image, stays.
    Past TURN_CHARS too, what is kept leaves out its oldest results, by whole
    ELIDE_STEP_CHARS steps over it, never the current step's, a short one,
    one Infino does not hold, or on a `gateway` any (the running turn is not
    in Infino yet). None when there is no ask."""
    head = 0
    while head < len(messages) and messages[head].get("role") == "system":
        head += 1
    ask = _turn_start(messages)
    if ask < head or ask >= len(messages) or messages[ask].get("role") != "user":
        return None
    keep = head if _size(messages[head:]) <= TURN_CHARS else _kept_from(messages, head, ask)

    def may_go(i: int) -> bool:
        return held is None or i in held

    gone: set[int] = set()
    starts = sorted({head, keep, *(i for i in range(head, keep) if _ask(messages[i]))})
    for a, b in zip(starts, starts[1:]):
        if all(may_go(i) and not _not_text(messages[i]) for i in range(a, b)):
            gone.update(range(a, b))
    out: list[int] = []
    over = _size(messages[keep:]) - TURN_CHARS
    if over > 0 and not gateway:
        target = -(-over // ELIDE_STEP_CHARS) * ELIDE_STEP_CHARS
        for i in range(keep + 1, _current(messages)):
            if target <= 0:
                break
            size = len(_text(messages[i].get("content")))
            if messages[i].get("role") == "tool" and size >= MIN_ELIDE_CHARS and may_go(i):
                out.append(i)
                target -= size
    return _Plan(head, keep, frozenset(gone), tuple(out))


def _line(message: dict[str, Any], calls: dict[str, tuple[str, str]], session: str) -> dict[str, Any]:
    """A result left in Infino: a line naming its call (elided), in place of
    its text; an image it carries stays, as Infino does not hold it."""
    name, args = calls.get(str(message.get("tool_call_id", "")), ("", ""))
    line = elided(name, args, len(_text(message.get("content"))), session)
    rest = _not_text(message)
    return {**message, "content": [{"type": "text", "text": line}, *rest] if rest else line}


def _kept(messages: list[dict[str, Any]], session: str, plan: _Plan, note: str = "") -> list[dict[str, Any]]:
    """`messages` without what `plan` leaves in Infino: the messages it
    leaves out gone, each result it leaves out a line (_line), and `note`
    on the first ask kept."""
    calls = _calls(messages)
    kept = []
    for i, m in enumerate(messages):
        if i in plan.gone:
            continue
        if i in plan.out:
            m = _line(m, calls, session)
        if note and i == plan.keep:
            m = _with_text(m, note)
        kept.append(m)
    return kept


def select(messages: list[dict[str, Any]], session: str = "", search: Optional[Search] = None,
           gateway: bool = False, held: Optional[Callable[[], set[int]]] = None,
           ) -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is:
    the system prompt, the previous exchange and the running turn (their
    oldest results left in Infino once they are large), and at its end what
    Infino returned for the current step. `session` is the Hermes session the
    request belongs to; `search(query, session)` is Infino's answer (Search);
    `gateway`, whether the session is on a gateway (_plan); `held()`, the
    positions of the messages Infino holds, the only ones that may be left
    out (None: the caller has found that it holds them all). With nothing to
    leave out, or no answer (no search, one that failed, or one that found
    nothing of this session), the request goes as Hermes built it."""
    if not session or search is None:
        return None
    plan = _plan(messages, gateway)
    if plan is None or not plan.leaves_out():
        return None
    query = step_query(messages)
    if not query:
        return None
    try:
        if held is not None:
            plan = _plan(messages, gateway, held())
            if plan is None or not plan.leaves_out():
                return None
        rows = search(query, session)
    except Exception as e:  # no answer: the request goes as Hermes built it
        logger.info("infino: the context search failed (%s); sending the request as built", e)
        return None
    if not rows:
        return None
    kept = _kept(messages, session, plan)
    block = context_block(rows, session, carried=[_text(m.get("content")) for m in kept])
    if kept[-1].get("role") == "user":
        return [*kept[:-1], _with_text(kept[-1], block)]
    return [*kept, {"role": "user", "content": block}]


def _tokens(messages: list[dict[str, Any]]) -> int:
    """`messages` in tokens as Hermes estimates them for its compaction
    threshold: their calls' arguments and their images too, not their text alone."""
    return estimate_messages_tokens_rough(messages)


def _within(messages: list[dict[str, Any]], session: str, plan: _Plan, held: Optional[set[int]],
            budget_tokens: int) -> _Plan:
    """`plan`, leaving more of what a request keeps in Infino to bring
    `messages` within `budget_tokens`: results, oldest first, then the
    running turn's oldest whole steps; never an ask, the previous exchange's
    messages, the current step, a message Infino does not hold (`held`; None:
    all), or a step with an image (a result with one keeps it, _line)."""
    def may_go(i: int) -> bool:
        return held is None or i in held

    calls = _calls(messages)
    over = _tokens(_kept(messages, session, plan)) - budget_tokens
    out = list(plan.out)
    current = _current(messages)
    for i in range(plan.keep + 1, current):
        if over <= 0:
            break
        m = messages[i]
        if m.get("role") != "tool" or i in plan.out or not may_go(i):
            continue
        saved = _tokens([m]) - _tokens([_line(m, calls, session)])
        if saved > 0:
            out.append(i)
            over -= saved
    gone = set(plan.gone)
    # Whole steps go from the running turn alone: the previous exchange keeps
    # its messages, so no two asks end up side by side.
    i, last = _turn_start(messages) + 1, current - 1  # the current step's call stays with its results
    while over > 0 and i < last:
        if messages[i].get("role") != "assistant":
            i += 1
            continue
        end = i + 1
        while end < last and messages[end].get("role") == "tool":
            end += 1
        step = range(i, end)
        if all(may_go(j) and not _not_text(messages[j]) for j in step):
            gone.update(step)
            over -= _tokens([_line(messages[j], calls, session) if j in out else messages[j] for j in step])
        i = end
    return _Plan(plan.head, plan.keep, frozenset(gone), tuple(sorted(j for j in out if j not in gone)))


def fit(messages: list[dict[str, Any]], session: str, budget_tokens: Optional[int] = None,
        gateway: bool = False, held: Optional[set[int]] = None) -> list[dict[str, Any]]:
    """The saved history without what select() leaves in Infino, and a line
    on the first ask kept saying where the messages left out are. While that
    is over `budget_tokens` (as Hermes estimates them, _tokens; at or under
    zero, as little as can go), more of what is kept is left in Infino
    (_within), except on a `gateway`, where the running turn is in Infino
    nowhere yet. Only the messages at `held` may go: those Infino holds
    (None: the caller has found that it holds them all)."""
    plan = _plan(messages, gateway, held)
    if plan is None:
        return messages
    if budget_tokens is not None and not gateway:
        plan = _within(messages, session, plan, held, budget_tokens)
    if not plan.leaves_out():
        return messages
    left = len(plan.gone)
    note = f"[{left} {LEFT_OUT_MARK}; {_where(session)}.]" if left else ""
    return _kept(messages, session, plan, note)


def _client(s: config.Settings, deadline: float) -> InfinoClient:
    """A client for the search's next request, which may take what is left
    of the search's SEARCH_TIMEOUT_S; none is started once it is spent."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError(f"the context search took more than {SEARCH_TIMEOUT_S} s")
    return InfinoClient(s.api_key, s.url, timeout=left, retries=0)


def _compacted_from(session_db: Any, session_id: str, persistence: Any = None) -> tuple[str, ...]:
    """The sessions `session_id` carries on from, oldest first, as Hermes's
    store links them: only compaction carries a session on under a new id; a
    /branch, a /new and a delegate's run start conversations of their own.
    Read from `persistence`, the store Hermes 0.23.6 and later hands an engine
    (`lineage.lineage`; the SessionDB it hands beside it no longer reads
    lineage), or else the SessionDB (`get_compression_lineage`). Nothing
    without either, or with one that cannot be read."""
    if not session_id:
        return ()
    try:
        repo = getattr(persistence, "lineage", None) if persistence is not None else None
        lineage: Any = (getattr(repo, "lineage", None) if repo is not None
                        else getattr(session_db, "get_compression_lineage", None))
        if not callable(lineage):
            return ()
        ids = [str(i) for i in lineage(session_id) or ()]
    except Exception as e:  # a store another process holds: the session's own results are still found
        logger.info("infino: could not read session %s's compaction lineage: %s", session_id, e)
        return ()
    return tuple(ids[:ids.index(session_id)]) if session_id in ids else ()


CELLS = ("role", "content", "tool_name", "tool_args", "tool_result")


def cells_key(cells: dict[str, Any]) -> str:
    """A `conversations` row's text, as one key: what a message and the row
    written for it share (provider.conversation_cells). Whitespace is
    folded: Hermes may trim a message's ends between writing it and sending it."""
    return hashlib.sha256(json.dumps([" ".join(str(cells.get(c) or "").split()) for c in CELLS]).encode()).hexdigest()


def _no_vectors(e: InfinoError) -> bool:
    """Whether a hybrid search's refusal says `conversations` cannot be
    searched by vector (a keyword-only table): 403, or a 400 that names the
    vector leg. Any other refusal is about that one search (recall.py too)."""
    return e.status == 403 or (e.status == 400 and any(w in e.message.lower() for w in NO_VECTOR_WORDS))


class InfinoContextEngine(ContextEngine):
    """A Hermes context engine whose requests keep the previous exchange and
    the running turn, leave the rest in Infino and carry what Infino's hybrid
    search returns for the current step. It compacts a session with no model
    call, and has Hermes's own compressor summarize it only when Infino
    cannot bring it within the model's context."""

    def __init__(self) -> None:
        # Hermes sets the model and its context length with update_model() once
        # it has chosen this engine, and the session with bind_session_state().
        self._session_id = ""
        # The sessions this one carries on from: Hermes moves a session it
        # compacts to a new id, and the earlier results keep the old one.
        self._earlier: tuple[str, ...] = ()
        # Hermes's session store, as bind_session_state() hands it over, and
        # from Hermes 0.23.6 on the store behind it (`persistence`).
        self._session_db: Any = None
        self._persistence: Any = None
        self._keyword_only = False
        # What Infino holds (_held): each row of the session this machine
        # stored, by its text (cells_key), as `row_id`s; the rows read, which
        # sessions in which database they were read for, and how far
        # (`stored_ms`); each message's text as a key (`_keys`, so a message
        # is scrubbed once); and the `row_id`s the cloud holds.
        self._local_rows: dict[str, set[str]] = {}
        self._local_seen: set[str] = set()
        self._local_for: tuple = ()
        self._local_mark: Optional[int] = None
        self._keys: dict[str, str] = {}
        self._in_cloud: set[str] = set()
        # The session's platform, as Hermes names it on_session_start.
        self._platform = ""
        # The model the session runs on, as update_model() hands it over: what
        # Hermes's own compressor is built for when the engine falls back to it.
        self._model: dict[str, Any] = {}
        # That compressor, built the first time it is needed.
        self._compressor: Any = None
        # The thread of the last context search (select_context), which may
        # outlive the request that stopped waiting for it.
        self._searching: Optional[threading.Thread] = None

    @property
    def name(self) -> str:
        return ENGINE_NAME

    def update_model(self, model: str, context_length: int, base_url: str = "", api_key: str = "",
                     provider: str = "", api_mode: str = "", **kwargs: Any) -> None:
        super().update_model(model=model, context_length=context_length, base_url=base_url, api_key=api_key,
                             provider=provider, api_mode=api_mode)
        self._model = {"model": model, "context_length": context_length, "base_url": base_url,
                       "api_key": api_key, "provider": provider, "api_mode": api_mode}
        if self._compressor is not None:
            with contextlib.suppress(Exception):  # the next fallback builds one for the new model
                self._compressor.update_model(model=model, context_length=context_length, base_url=base_url,
                                              api_key=api_key, provider=provider, api_mode=api_mode)
                return
            self._compressor = None

    def clone_for_agent(self) -> "InfinoContextEngine":
        """Each agent's own engine. The session stores are shared, not copied
        (they hold connections and locks); a compressor built for another agent
        stays with it (it holds that agent's clients)."""
        compressor, self._compressor = self._compressor, None
        searching, self._searching = self._searching, None  # a thread is this agent's, and is not copied
        shared = {id(v): v for v in (self._session_db, self._persistence) if v is not None}
        try:
            return copy.deepcopy(self, shared)
        finally:
            self._compressor, self._searching = compressor, searching

    def _bind_compressor(self) -> None:
        """Hand the fallback compressor, once built, the session as Hermes handed it here."""
        if self._compressor is None:
            return
        extra = {"persistence": self._persistence} if self._persistence is not None else {}
        with contextlib.suppress(Exception):
            self._compressor.bind_session_state(session_db=self._session_db, session_id=self._session_id, **extra)

    def bind_session_state(self, session_db: Any = None, session_id: str = "", persistence: Any = None,
                           **kwargs: Any) -> None:
        """A fresh engine on a resumed session (a new process, a gateway's
        agent built per message) learns from Hermes's store which sessions
        it carries on from."""
        if session_db is not None:
            self._session_db = session_db
        if persistence is not None:
            self._persistence = persistence
        if session_id != self._session_id:
            self._earlier = _compacted_from(self._session_db, session_id, self._persistence)
        self._session_id = session_id or ""
        self._bind_compressor()

    def on_session_start(self, session_id: str, **kwargs: Any) -> None:
        if kwargs.get("platform") is not None:
            self._platform = str(kwargs["platform"])
        session_db = kwargs.get("session_db") or self._session_db
        if kwargs.get("persistence") is not None:
            self._persistence = kwargs["persistence"]
        old = str(kwargs.get("old_session_id") or "")
        if kwargs.get("boundary_reason") == "compression" and old and old != session_id:
            earlier = (self._earlier if old == self._session_id
                       else _compacted_from(session_db, old, self._persistence))
            self._earlier = (*earlier, old)
        elif session_id != self._session_id:  # /resume, /new, /branch
            self._earlier = _compacted_from(session_db, session_id, self._persistence)
        self._session_id = session_id or ""
        if self._compressor is not None:
            with contextlib.suppress(Exception):
                self._compressor.on_session_start(session_id, **kwargs)

    def _gateway(self) -> bool:
        """Whether the session is on a gateway, as the provider decides it
        (provider.py, `_gateway`)."""
        return self._platform not in chats.OWNER_PLATFORMS

    def update_from_response(self, usage: dict[str, Any]) -> None:
        self.last_prompt_tokens = int(usage.get("prompt_tokens") or 0)
        self.last_completion_tokens = int(usage.get("completion_tokens") or 0)
        self.last_total_tokens = int(usage.get("total_tokens") or 0)

    def should_compress(self, prompt_tokens: int | None = None) -> bool:
        tokens = prompt_tokens if prompt_tokens is not None else self.last_prompt_tokens
        return bool(self.threshold_tokens) and tokens >= self.threshold_tokens

    def compress(self, messages: list[dict[str, Any]], current_tokens: Optional[int] = None,
                 focus_topic: Optional[str] = None, force: bool = False, memory_context: str = "",
                 ) -> list[dict[str, Any]]:
        """The session within the model's context, with no model call: what
        select() leaves in Infino is left out of the saved history too (fit),
        of the messages Infino holds (_held), and only those. When that frees
        nothing (Infino holds none of it, or nothing left that may go) and
        the session is still over Hermes's threshold, Hermes's own compressor
        summarizes it (_summarize): Hermes ends the turn when a compaction
        frees nothing. `current_tokens` is Hermes's estimate of the whole
        request: the system prompt and tool schemas Hermes adds to `messages`
        take their share of the budget first."""
        self.compression_count += 1
        if self._searching is not None:  # it reads and fills what _held keeps: one at a time
            self._searching.join()
        try:
            held = self._held(messages, time.monotonic() + SEARCH_TIMEOUT_S)
        except Exception as e:  # no answer: nothing is known to be in Infino
            logger.info("infino: could not tell what Infino holds of session %s (%s); nothing is left in Infino",
                        self._session_id or "(none)", e)
            held = set()
        overhead = max(0, (current_tokens or 0) - _tokens(messages))
        out = messages
        if held:
            budget = int(self.threshold_tokens * FIT_TO_THRESHOLD) - overhead if self.threshold_tokens else None
            out = fit(messages, self._session_id, budget, self._gateway(), held)
        freed = len(out) < len(messages) or _tokens(out) < _tokens(messages)
        if freed or not self.threshold_tokens or overhead + _tokens(out) < self.threshold_tokens:
            return out
        logger.info("infino: Infino could not bring session %s within the model's context; "
                    "Hermes's compressor summarizes it", self._session_id or "(none)")
        return self._summarize(messages, current_tokens=current_tokens, focus_topic=focus_topic, force=force,
                               memory_context=memory_context)

    def _summarize(self, messages: list[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
        """`messages` compacted by Hermes's own ContextCompressor, as Hermes
        would without this engine, built for the session's model with
        Hermes's default compression settings (config.yaml's `compression`
        section configures only the compressor Hermes builds itself)."""
        if self._compressor is None:
            from agent.context_compressor import ContextCompressor

            m = self._model
            self._compressor = ContextCompressor(
                model=m.get("model", ""), threshold_percent=self.threshold_percent, quiet_mode=True,
                base_url=m.get("base_url", ""), api_key=m.get("api_key", ""),
                config_context_length=m.get("context_length") or self.context_length or None,
                provider=m.get("provider", ""), api_mode=m.get("api_mode", ""))
            self._bind_compressor()
        return self._compressor.compress(messages, **kwargs)

    def _place(self, s: config.Settings, session: str, messages: Optional[list[dict[str, Any]]] = None
               ) -> Optional[tuple[str, Any]]:
        """Where a session's rows are: (the cloud database, this machine's
        store). A personal session (decided as its rows are written, from
        `messages` too) is in the person's own; with none, its rows stay on
        this machine, and the answer is None. None too when the profile is
        not signed in (the local database only)."""
        if not s.signed_in:
            return None
        rows = backend.for_settings(s)
        if rows.transcript_personal(session, messages):
            return (s.personal_database, rows.personal) if s.personal_database else None
        return s.team_database, rows.local

    def _search(self, query: str, session: str, messages: Optional[list[dict[str, Any]]] = None,
                deadline: Optional[float] = None) -> Optional[list[dict]]:
        """This session's messages and tool results ranked for `query` by the
        platform's triage pass, best first, in the database its rows are in
        (_place); None when they are in none. `deadline` bounds the search,
        its fallbacks included (SEARCH_TIMEOUT_S from now by default)."""
        s = config.load()
        place = self._place(s, session, messages)
        if place is None:
            return None
        sessions = (session, *self._earlier)
        deadline = deadline if deadline is not None else time.monotonic() + SEARCH_TIMEOUT_S
        rows = self._ranked(s, place[0], query, sessions, rank=True, deadline=deadline)
        return [r for r in rows if r.get("session_id") in sessions][:SEARCH_K]

    def _held(self, messages: list[dict[str, Any]], deadline: float) -> set[int]:
        """The positions of the messages of `messages` Infino holds, so the
        agent can read them back: each one this machine wrote to
        `conversations` (its row found here by the text it was written with,
        provider.conversation_cells) whose row the cloud has (by `row_id`),
        and each one with nothing to write. A message withheld for privacy,
        or cut to the cell's bound, is held by neither. Nothing when the
        session's rows are in no cloud database (_place)."""
        session = self._session_id
        if not session:
            return set()
        s = config.load()
        place = self._place(s, session, messages)
        if place is None:
            return set()
        database, local = place
        self._read_local(local, database, (session, *self._earlier))
        calls = {str(c.get("id")): c.get("function") or {}
                 for m in messages for c in (m.get("tool_calls") or ()) if isinstance(c, dict)}
        held: set[int] = set()
        wanted: dict[str, list[int]] = {}
        for i, m in enumerate(messages):
            if m.get("role") not in ("user", "assistant", "tool"):
                continue
            key = self._key(m, calls)
            if key == "":
                held.add(i)  # no row is written for it: nothing of it is lost
            elif key is not None and key in self._local_rows:
                wanted.setdefault(key, []).append(i)
        ask = {r for key in wanted for r in self._local_rows[key]} - self._in_cloud
        if ask:
            self._in_cloud |= self._cloud_rows(s, database, ask, deadline)
        # Identical messages share a key, and a row of it may be one an earlier
        # compaction already took out of this request. Counting the cloud's
        # rows would let that row vouch for a copy whose own write was
        # refused, leaving Infino with no copy of its text: hold a key's
        # messages only when the cloud has every local row for it.
        for key, positions in wanted.items():
            if self._local_rows[key] <= self._in_cloud:
                held.update(positions)
        return held

    def _key(self, m: dict[str, Any], calls: dict[str, dict]) -> Optional[str]:
        """A message's row as a key (cells_key); "" when no row is written for
        it, None when its row does not hold all of it (withheld, or cut). The
        line fit() leaves on a kept ask is not in the row."""
        m = _without_left_out(m)
        call = calls.get(str(m.get("tool_call_id"))) if m.get("role") == "tool" else None
        raw = hashlib.sha256(json.dumps([m.get("role"), m.get("content"), m.get("tool_calls"), m.get("name"),
                                         m.get("tool_name"), call], default=str).encode()).hexdigest()
        if raw not in self._keys:
            role = str(m.get("role") or "")
            cells = provider.conversation_cells(m, calls, api_bound=role == "user")
            whole = len(privacy.message_text(m.get("content"), role=role,
                                             api_bound=role == "user")) <= provider.MAX_TEXT_CHARS
            if not (cells["content"] or cells["tool_name"]):
                self._keys[raw] = ""
            elif not whole or privacy.WITHHELD in cells["tool_args"] or cells["tool_result"] == privacy.WITHHELD:
                self._keys[raw] = "-"
            else:
                self._keys[raw] = cells_key(cells)
        key = self._keys[raw]
        return None if key == "-" else key

    def _read_local(self, local: Any, database: str, sessions: tuple[str, ...]) -> None:
        """The rows this machine stored for `sessions` since the last read
        (LOCAL_MARGIN_MS before it), each by its text (cells_key). A tool's
        result is written as it came or as Hermes wrapped it for the model
        (an untrusted-data block): it is found by either."""
        where = (database, str(getattr(local, "path", id(local))), sessions)
        if where != self._local_for:
            self._local_for, self._local_rows, self._local_seen, self._local_mark = where, {}, set(), None
        listed = ", ".join(tables.sql_string(x) for x in sessions)
        since = (f" AND {tables.STORED} >= {self._local_mark - LOCAL_MARGIN_MS}"
                 if self._local_mark is not None else "")
        rows = local.query_sql(f"SELECT {tables.ROW_ID}, {tables.STORED}, {', '.join(CELLS)} "
                               f"FROM {tables.CONVERSATIONS} WHERE session_id IN ({listed}){since}")
        for r in rows:
            row_id = str(r.get(tables.ROW_ID) or "")
            if r.get(tables.STORED) is not None:
                self._local_mark = max(self._local_mark or 0, int(r[tables.STORED]))
            if not row_id or row_id in self._local_seen:
                continue
            self._local_seen.add(row_id)
            cells = {c: str(r.get(c) or "") for c in CELLS}
            self._local_rows.setdefault(cells_key(cells), set()).add(row_id)
            if cells["role"] == "tool" and cells["tool_result"] and cells["tool_result"] != privacy.WITHHELD:
                wrapped = make_tool_result_message(cells["tool_name"], cells["tool_result"], "")["content"]
                if wrapped != cells["tool_result"]:
                    sent = provider.conversation_cells({"role": "tool", "name": cells["tool_name"],
                                                        "content": wrapped}, {})
                    self._local_rows.setdefault(cells_key(sent), set()).add(row_id)

    def _cloud_rows(self, s: config.Settings, database: str, row_ids: set[str], deadline: float) -> set[str]:
        """Which of `row_ids` the cloud's `conversations` holds."""
        ids, found = sorted(row_ids), set()
        for start in range(0, len(ids), HELD_BATCH):
            listed = ", ".join(map(tables.sql_string, ids[start:start + HELD_BATCH]))
            found.update(str(r.get(tables.ROW_ID)) for r in _client(s, deadline).query_sql(
                database, f"SELECT {tables.ROW_ID} FROM {tables.CONVERSATIONS} WHERE {tables.ROW_ID} IN ({listed})"))
        return found

    def _route_rows(self, client: InfinoClient, database: str, query: str, column: str, vector: bool,
                    question: Optional[str]) -> list[dict]:
        """The search through the route that predates query_sql, for a
        deployment whose engine cannot run a search relation in a statement.
        It cannot filter to the session in the statement, so it asks for
        ROUTE_K rows and `_search` filters them."""
        if vector:
            return client.hybrid_search(database, tables.CONVERSATIONS, query, text_field=column,
                                        vector_field=tables.EMBEDDING_COLUMN, k=ROUTE_K,
                                        projection=FOUND_COLUMNS, rerank=question)
        return client.bm25_search(database, tables.CONVERSATIONS, query, field=column, k=ROUTE_K,
                                  projection=FOUND_COLUMNS, rerank=question)

    def _ranked(self, s: config.Settings, database: str, query: str, sessions: tuple[str, ...], rank: bool,
                deadline: float) -> list[dict]:
        question = query if rank else None
        try:
            if not self._keyword_only:
                try:
                    client = _client(s, deadline)
                    return client.query_sql_or_route(
                        database, search_sql(query, sessions, vector=True), rerank=question, k=SEARCH_K,
                        route=lambda: self._route_rows(_client(s, deadline), database, query, "tool_result", True,
                                                       question))
                except InfinoError as e:
                    if rank and rerank_unavailable(e):
                        raise
                    if not _no_vectors(e):
                        raise
                    self._keyword_only = True  # conversations without an embedding column
            # By keyword, what a tool returned and what was said, best first.
            rows = []
            for column in KEYWORD_COLUMNS:
                client = _client(s, deadline)
                rows += client.query_sql_or_route(
                    database, search_sql(query, sessions, vector=False, column=column),
                    rerank=question, k=SEARCH_K,
                    route=lambda column=column: self._route_rows(
                        _client(s, deadline), database, query, column, False, question))
            return sorted(rows, key=lambda r: -float(r.get("score") or 0))[:SEARCH_K]
        except InfinoError as e:
            if rank and rerank_unavailable(e):  # a deployment without the triage pass: the plain search
                return self._ranked(s, database, query, sessions, rank=False, deadline=deadline)
            raise

    def select_context(
        self, request_messages: list[dict[str, Any]], *, conversation_messages: list[dict[str, Any]] | None = None,
        incoming_message: dict[str, Any] | None = None, budget_tokens: int = 0,
    ) -> list[dict[str, Any]] | None:
        """The request to send: what _selected() chose, or the one Hermes
        built, with what Infino's tools returned in it as they returned it
        (infino_results_plain). None when Hermes's own needs no change."""
        selected = self._selected(request_messages)
        plain = infino_results_plain(request_messages if selected is None else selected)
        return selected if plain is None else plain

    def _selected(self, request_messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        """The request select() builds, waiting at most SEARCH_TIMEOUT_S of
        wall clock for it: the search runs on a thread of its own, and one
        that has not ended by then is left to finish while the request goes
        as Hermes built it. Until it ends no other search starts, so a slow
        platform holds up no step and never has two of one agent's searches
        at a time."""
        if self._searching is not None and self._searching.is_alive():
            logger.info("infino: the last context search of session %s has not ended; sending the request as built",
                        self._session_id or "(none)")
            return None
        deadline = time.monotonic() + SEARCH_TIMEOUT_S
        session, gateway = self._session_id, self._gateway()
        answer: list[Any] = []
        failed: list[BaseException] = []

        def run() -> None:
            try:
                answer.append(select(
                    request_messages, session,
                    lambda query, session: self._search(query, session, request_messages, deadline),
                    gateway, held=lambda: self._held(request_messages, deadline)))
            except BaseException as e:  # raised to the caller, as it was before the search had a thread
                failed.append(e)

        thread = spawn_context_thread(run, name="infino-context-search")
        thread.daemon = True  # a search left running never holds the process open
        self._searching = thread
        thread.start()
        thread.join(max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            logger.info("infino: the context search took more than %s s; sending the request as built",
                        SEARCH_TIMEOUT_S)
            return None
        if failed:
            raise failed[0]
        return answer[0] if answer else None

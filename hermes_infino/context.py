"""The Infino context engine: once a session's requests are large, Infino's
ranking for the agent's current step decides which earlier tool results each
request carries.

Hermes builds every model request from the session's whole history, so an
agent that reads files and runs commands for many steps sends every earlier
result again on each step, and near the model's context limit Hermes's
built-in compressor has a model summarize the history, losing what the summary
leaves out. Neither is needed here. This plugin writes every message and tool
result to Infino's `conversations` table as it happens, whole and embedded
(live.py), so nothing has to ride on every request or be summarized.

`select_context()`, which Hermes calls before every model request, does it.
Below ELIDE_FROM_CHARS a request goes as Hermes built it. Past it, every
request asks Infino for the agent's current step (its last message and the
calls in it) with one SQL statement: a `hybrid_search` relation over
`conversations`, filtered to this session's tool results in the same
statement, its rows graded for the step by the platform's triage pass (the
statement's `rerank`). The request carries what Infino returns:

- each earlier result Infino returned rows for is replaced by those rows,
  next to the call that produced it (rows carry `tool_call_id`): for a long
  result, its ranked chunks in their order, best first while the request
  stays within ELIDE_FROM_CHARS;
- every other earlier result Infino holds becomes a line naming the call and
  the statement that reads it back;
- the current step's results (the ones the agent is about to act on), short
  results, and results Infino does not hold yet stay as they are.

Nothing stays for being recent. A search that fails or does not answer in
time leaves the request as Hermes built it.

Hermes's saved history is untouched, so a later request can carry any result
whole again when Infino ranks it for that step.

On a gateway the provider writes a turn whole when it ends (provider.py,
`live_message`), so until then the running turn is in Infino nowhere: from its
ask on, nothing of it is replaced or left out, by either hook.

`compress()`, which Hermes calls only when a request would still not fit the
model's context, makes no model call: it does what `select_context()` does to
the saved history, within FIT_TO_THRESHOLD of Hermes's threshold, and if that
is not enough, leaves the oldest steps in Infino too, with a line saying where
they are. It leaves there only what Infino is known to hold: with no answer
from Infino, the history stays as it is.

It is the profile's engine by default: loading the plugin sets `context.engine:
infino` in the profile's config.yaml when the profile has chosen no engine
(ensure_engine). A profile that names another engine keeps it.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from agent.context_engine import ContextEngine
from agent.model_metadata import estimate_messages_tokens_rough

from . import backend, chats, config, privacy, tables
from .client import InfinoClient, InfinoError, rerank_unavailable
from .traces import scrub

logger = logging.getLogger(__name__)

ENGINE_NAME = "infino"

# A request below this many characters of message text (about 60,000 tokens)
# goes out as Hermes built it.
ELIDE_FROM_CHARS = 240_000
# A result shorter than this costs less than the line that would replace it.
MIN_ELIDE_CHARS = 2_000
# How much of a call's arguments a line repeats.
ARGS_CHARS = 300
# What compress() brings the history down to, as a share of Hermes's
# compaction threshold: far enough under it that the next steps do not ask
# for another compaction at once.
FIT_TO_THRESHOLD = 0.5

# The search for the current step: how much of the step it is asked with, and
# how many of this session's result rows the ranked statement returns.
QUERY_CHARS = 2_000
# How far past QUERY_CHARS the step is scrubbed, so the part asked with is
# scrubbed whole: a secret that straddles the cut goes with what follows.
SCRUB_MARGIN_CHARS = 4_096
SEARCH_K = 50
# A search that has not answered by then is skipped: the request goes as
# Hermes built it. The agent's model call waits on it. The seconds are the
# whole search's, its fallbacks (keyword-only, no triage pass) included.
SEARCH_TIMEOUT_S = 5.0
FOUND_COLUMNS = ["session_id", "seq", tables.CHUNK, "role", "tool_name", "tool_args", "tool_result", "tool_call_id",
                 "score"]
# Statuses a hybrid search answers when the table cannot be searched by vector
# (keyword-only conversations): from then on the engine searches by keyword.
NO_VECTOR_STATUSES = (400, 403)

# How a user message Hermes adds when a correction interrupts the agent's
# reply begins, in the request (its `content`) and in the history (its
# `api_content`; agent/conversation_loop.py). It carries on the running turn.
CORRECTION_MARK = "[Context from the interrupted assistant response]"

# How a result left in Infino begins, and what the line on the last ask says
# when compress() leaves steps there too.
ELIDED_MARK = "[Output of an earlier call, left out of this request to keep it small: "
# How a result Infino ranked for the step begins: what follows is Infino's text.
RANKED_MARK = "[From Infino, ranked for the current step: "
LEFT_OUT_MARK = "earlier messages of this session were left in Infino to keep the session within the model's context"



@dataclass(frozen=True)
class Found:
    """What Infino answered for a step: this session's tool-result rows ranked
    for it, best first (a row is a whole result or one chunk of a long one),
    and the call ids whose results Infino holds (None: not known)."""
    rows: list[dict]
    held: Optional[frozenset[str]]


# A search: (query, session) -> Found.
Search = Callable[[str, str], Found]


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


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _where(session: str) -> str:
    return (f"read it with `infino_sql`: {tables.session_sql(tables.sql_string(session))}" if session
            else "this session's messages and tool results are in Infino's `conversations` table")


def elided(name: str, args: str, chars: int, session: str) -> str:
    """What a replaced result says instead: the call, its size, and how to read it from Infino."""
    return f"{ELIDED_MARK}{name or 'tool'}({_short(args, ARGS_CHARS)}), {chars:,} characters. In Infino; {_where(session)}.]"


def ranked_text(name: str, args: str, text: str, session: str) -> str:
    """What a result Infino ranked for the step says: Infino's text for it."""
    return f"{RANKED_MARK}{name or 'tool'}({_short(args, ARGS_CHARS)}); the whole result is in Infino, {_where(session)}.]\n{text}"


def _query(text: str) -> str:
    """`text` as the search is asked with it: scrubbed of secrets as the same
    text is before it is kept in Infino (provider._scrubbed), then cut, with
    no double quotes. The query and its rerank question leave the agent for
    the platform. A step's calls carry JSON arguments, and a quoted part of a
    query is a phrase, which a `tool_result` index without token positions
    refuses: every search then failed, and none of what Infino found went in."""
    return scrub(text[:QUERY_CHARS + SCRUB_MARGIN_CHARS])[:QUERY_CHARS].replace('"', " ") if text else ""


def step_query(messages: list[dict[str, Any]]) -> str:
    """What the agent is doing now: its last message and the calls in it, or
    the last thing it was asked when it has not answered yet."""
    for m in reversed(messages):
        if m.get("role") == "assistant":
            parts = [_text(m.get("content"))]
            for call in m.get("tool_calls") or ():
                fn = (call or {}).get("function") or {}
                # a personal call's text stays here, as it does from Infino (provider._conversation_row)
                args = privacy.withhold(str(fn.get("name", "")), fn.get("arguments", ""))
                parts.append(f"{fn.get('name', '')} {args if isinstance(args, str) else json.dumps(args)}")
            query = " ".join(p for p in parts if p).strip()
            if query:
                return _query(query)
        if m.get("role") == "user":
            return _query(_text(m.get("content")))
    return ""


def search_sql(query: str, sessions: tuple[str, ...], vector: bool = True, k: int = SEARCH_K) -> str:
    """The statement that ranks `sessions`' tool results for `query`: a
    `hybrid_search` relation (keyword fused with meaning, the service
    embedding the query in its `{{q:"..."}}` placeholder), or with no
    `vector`, `bm25_search`, filtered to the sessions in the same statement.
    `query` holds no double quote (_query), so it cannot end the placeholder."""
    terms = tables.sql_string(query)
    relation = (f"hybrid_search('{tables.CONVERSATIONS}', 'tool_result', {terms}, '{tables.EMBEDDING_COLUMN}', "
                f'{{{{q:"{query}"}}}}, {k})' if vector
                else f"bm25_search('{tables.CONVERSATIONS}', 'tool_result', {terms}, {k})")
    listed = ", ".join(tables.sql_string(x) for x in sessions)
    return (f"SELECT {', '.join(FOUND_COLUMNS)} FROM {relation} "
            f"WHERE session_id IN ({listed}) AND role = 'tool' ORDER BY score DESC LIMIT {k}")


def held_sql(sessions: tuple[str, ...]) -> str:
    """The statement that lists the call ids whose results Infino holds for `sessions`."""
    listed = ", ".join(tables.sql_string(x) for x in sessions)
    return (f"SELECT DISTINCT tool_call_id FROM {tables.CONVERSATIONS} "
            f"WHERE session_id IN ({listed}) AND role = 'tool'")


def _with_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    """`message` with `text` after its own."""
    content = message.get("content")
    if isinstance(content, list):
        return {**message, "content": [*content, {"type": "text", "text": text}]}
    return {**message, "content": f"{_text(content)}\n\n{text}"}


def _chars(messages: list[dict[str, Any]]) -> int:
    return sum(len(_text(m.get("content"))) for m in messages)


def _tokens(messages: list[dict[str, Any]]) -> int:
    """`messages` in tokens as Hermes estimates them for its compaction
    threshold: their calls' arguments and their images too, not their text alone."""
    return estimate_messages_tokens_rough(messages)


def _current(messages: list[dict[str, Any]]) -> int:
    """Where the current step's results start: after the agent's last message.
    The results there answer its last calls; it has not seen them yet."""
    return 1 + max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)


def _turn_start(messages: list[dict[str, Any]]) -> int:
    """Where the running turn starts: its ask, the last user message that is
    not a correction made while it ran (0 with none)."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user" and not any(
                _text(m.get(k)).startswith(CORRECTION_MARK) for k in ("content", "api_content")):
            return i
    return 0


def _held(messages: list[dict[str, Any]], gateway: bool) -> int:
    """How many of `messages`, from the first, Infino holds already: on a
    gateway, those before the running turn, which the provider writes whole
    when it ends (provider.py, `live_message`); elsewhere every one, written
    as it happened."""
    return _turn_start(messages) if gateway else len(messages)


def from_infino(rows: list[dict]) -> dict[str, tuple[int, str]]:
    """Each call's result as Infino returned it for the step, by call id: the
    place of its best row, and its rows' text in their order in the result."""
    parts: dict[str, set[tuple[int, str]]] = {}
    place: dict[str, int] = {}
    for i, r in enumerate(rows):
        call, text = str(r.get("tool_call_id") or ""), str(r.get("tool_result") or "")
        if call and text:
            place.setdefault(call, i)
            parts.setdefault(call, set()).add((int(r.get(tables.CHUNK) or 0), text))
    return {call: (place[call], "\n…\n".join(t for _, t in sorted(parts[call]))) for call in parts}


def _context(messages: list[dict[str, Any]], session: str, held: int, found: Found, budget: int,
             size: Callable[[list[dict[str, Any]]], int] = _chars) -> tuple[list[dict[str, Any]], bool]:
    """`messages` with the earlier tool results replaced by what Infino returned
    for the step: each result it ranked becomes Infino's text for it, best first
    while the request stays within `budget` as `size` measures it (characters,
    or Hermes's tokens); every other becomes a line saying where it is. Whether
    any was replaced. The current step's results, short results, and those
    Infino is not known to hold (after the first `held`, or not among
    `found.held`; with `found.held` None, every one) stay as they are."""
    calls = _calls(messages)
    ranked = from_infino(found.rows)
    known = found.held or frozenset()
    earlier = [i for i, m in enumerate(messages[: min(_current(messages), held)])
               if m.get("role") == "tool" and len(_text(m.get("content"))) >= MIN_ELIDE_CHARS
               and str(m.get("tool_call_id", "")) in known]
    out = list(messages)
    for i in earlier:
        name, args = calls.get(str(messages[i].get("tool_call_id", "")), ("", ""))
        out[i] = {**messages[i], "content": elided(name, args, len(_text(messages[i].get("content"))), session)}
    room = budget - size(out)
    best = sorted((i for i in earlier if str(messages[i].get("tool_call_id", "")) in ranked),
                  key=lambda i: ranked[str(messages[i].get("tool_call_id", ""))][0])
    for i in best:
        call = str(messages[i].get("tool_call_id", ""))
        name, args = calls.get(call, ("", ""))
        filled = {**messages[i], "content": ranked_text(name, args, ranked[call][1], session)}
        cost = size([filled]) - size([out[i]])
        if cost <= room:
            out[i] = filled
            room -= cost
    return out, bool(earlier)


def select(messages: list[dict[str, Any]], session: str = "",
           search: Optional[Search] = None, gateway: bool = False) -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is.
    `session` is the Hermes session the request belongs to; `search(query,
    session)` is Infino's answer for the step (Found); `gateway`, whether the
    session is on a gateway, where the running turn is not in Infino yet
    (_held). Without an answer (no search, one that failed, or one that does
    not know what Infino holds) the request goes as Hermes built it."""
    if _chars(messages) < ELIDE_FROM_CHARS or search is None or not session:
        return None
    query = step_query(messages)
    if not query:
        return None
    try:
        found = search(query, session)
    except Exception as e:  # no answer: the request goes as Hermes built it
        logger.info("infino: the context search failed (%s); sending the request as built", e)
        return None
    if found.held is None:
        return None
    out, replaced = _context(messages, session, _held(messages, gateway), found, ELIDE_FROM_CHARS)
    return out if replaced else None


def _steps(messages: list[dict[str, Any]], start: int) -> list[tuple[int, int]]:
    """The steps from `start` on, as (first, end) index pairs: each message
    with the tool results that follow it, so no call is parted from its result."""
    bounds = [i for i in range(start, len(messages)) if messages[i].get("role") != "tool"]
    return [(b, (bounds[k + 1] if k + 1 < len(bounds) else len(messages))) for k, b in enumerate(bounds)]


def fit(messages: list[dict[str, Any]], session: str, budget_tokens: int,
        gateway: bool = False, found: Optional[Found] = None) -> list[dict[str, Any]]:
    """`messages` with no model call, in `budget_tokens` (as Hermes estimates
    them, _tokens) where it can be: the results before the current step
    replaced by what Infino returned for the step (`found`), then, while that
    is not enough, the oldest steps too. Only what Infino is known to hold
    goes: a result among `found.held`, a step whose results all are and that
    comes before one of them (rows are written in order). With no `found`, or
    one that does not know what Infino holds, nothing goes. The system prompt,
    the last thing the agent was asked and its current step always stay, and
    on a `gateway` all of the running turn, which is not in Infino yet
    (_held); a line on the last ask says where the steps left out are."""
    held = _held(messages, gateway)
    found = found or Found([], None)
    out, _ = _context(messages, session, held, found, budget_tokens, _tokens)
    if budget_tokens <= 0 or _tokens(out) <= budget_tokens:
        return out
    head = 0
    while head < len(out) and out[head].get("role") == "system":
        head += 1
    asks = [i for i, m in enumerate(out) if m.get("role") == "user"]
    ask = asks[-1] if asks else None
    known = found.held or frozenset()
    # How far Infino holds the session: up to the last result it holds.
    reach = 1 + max((i for i, m in enumerate(out[:held])
                     if m.get("role") == "tool" and str(m.get("tool_call_id", "")) in known), default=-1)
    steps = [(first, end) for first, end in _steps(out, head)[:-1]  # the current step stays
             if end <= reach and all(str(m.get("tool_call_id", "")) in known
                                     for m in out[first:end] if m.get("role") == "tool")]
    drop: set[int] = set()
    over = _tokens(out) - budget_tokens
    for first, end in steps:
        if over <= 0:
            break
        if ask is not None and first <= ask < end:
            continue  # the last ask stays
        drop.update(range(first, end))
        over -= _tokens(out[first:end])
    if not drop:
        return out
    kept = [m for i, m in enumerate(out) if i not in drop]
    if ask is not None:
        note = f"[{len(drop)} {LEFT_OUT_MARK}; {_where(session)}.]"
        at = ask - sum(1 for i in drop if i < ask)
        kept[at] = _with_text(kept[at], note)
    return kept


def _client(s: config.Settings, deadline: float) -> InfinoClient:
    """A client for the search's next request, which may take what is left
    of the search's SEARCH_TIMEOUT_S; none is started once it is spent."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError(f"the context search took more than {SEARCH_TIMEOUT_S} s")
    return InfinoClient(s.api_key, s.url, timeout=left, retries=0)


def ensure_engine() -> None:
    """Make this the profile's context engine when the profile has chosen none.
    Hermes reads the setting when a session starts. Nothing is printed: the
    plugin loads inside the agent's own runs, whose output is read."""
    try:
        from hermes_cli.config import cfg_get, read_raw_config, set_config_value

        # config.yaml as written: the loaded config fills in Hermes's default
        # ("compressor"), which is not a choice the profile made.
        if cfg_get(read_raw_config(), "context", "engine"):
            return
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            set_config_value("context.engine", ENGINE_NAME)
    except (Exception, SystemExit) as e:  # a managed or unreadable config keeps what it has
        logger.info("infino: context.engine was not set (%s)", e)


def _compacted_from(session_db: Any, session_id: str) -> tuple[str, ...]:
    """The sessions `session_id` carries on from, oldest first, as Hermes's
    store links them (get_compression_lineage): only compaction carries a
    session on under a new id; a /branch, a /new and a delegate's run start
    conversations of their own. Nothing without a store, or with one that
    cannot be read."""
    lineage: Any = getattr(session_db, "get_compression_lineage", None)
    if not session_id or not callable(lineage):
        return ()
    try:
        ids = [str(i) for i in lineage(session_id) or ()]
    except Exception as e:  # a store another process holds: the session's own results are still found
        logger.info("infino: could not read session %s's compaction lineage: %s", session_id, e)
        return ()
    return tuple(ids[:ids.index(session_id)]) if session_id in ids else ()


class InfinoContextEngine(ContextEngine):
    """A Hermes context engine whose requests leave older tool output in
    Infino and carry what Infino ranks for the current step, and that never
    has a model summarize the session."""

    def __init__(self) -> None:
        # Hermes sets the model and its context length with update_model() once
        # it has chosen this engine, and the session with bind_session_state().
        self._session_id = ""
        # The sessions this one carries on from: Hermes moves a session it
        # compacts to a new id, and the earlier results keep the old one.
        self._earlier: tuple[str, ...] = ()
        # Hermes's session store, as bind_session_state() hands it over.
        self._session_db: Any = None
        self._keyword_only = False
        # The session's platform, as Hermes names it on_session_start.
        self._platform = ""

    @property
    def name(self) -> str:
        return ENGINE_NAME

    def bind_session_state(self, session_db: Any = None, session_id: str = "") -> None:
        """A fresh engine on a resumed session (a new process, a gateway's
        agent built per message) learns from Hermes's store which sessions
        it carries on from."""
        if session_db is not None:
            self._session_db = session_db
        if session_id != self._session_id:
            self._earlier = _compacted_from(self._session_db, session_id)
        self._session_id = session_id or ""

    def on_session_start(self, session_id: str, **kwargs: Any) -> None:
        if kwargs.get("platform") is not None:
            self._platform = str(kwargs["platform"])
        session_db = kwargs.get("session_db") or self._session_db
        old = str(kwargs.get("old_session_id") or "")
        if kwargs.get("boundary_reason") == "compression" and old and old != session_id:
            earlier = self._earlier if old == self._session_id else _compacted_from(session_db, old)
            self._earlier = (*earlier, old)
        elif session_id != self._session_id:  # /resume, /new, /branch
            self._earlier = _compacted_from(session_db, session_id)
        self._session_id = session_id or ""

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
        """The session within the model's context, with no model call (fit)."""
        self.compression_count += 1
        query = step_query(messages)
        try:
            found = self._search(query, self._session_id, messages) if query and self._session_id else None
            if found is not None and found.held is None:
                found = Found(found.rows, self._held_here(self._session_id))
        except Exception as e:  # no answer: nothing is known to be in Infino, so nothing is left there
            logger.info("infino: the context search failed (%s); the history stays as it is", e)
            found = None
        return fit(messages, self._session_id, int(self.threshold_tokens * FIT_TO_THRESHOLD), self._gateway(), found)

    def _held_here(self, session: str) -> Optional[frozenset[str]]:
        """Not signed in, the call ids whose results this machine's team
        tables hold for `session` and those it carries on from: what
        `infino_sql` reads then (backend.query). None signed in: a session
        the cloud is not searched for keeps its rows where `infino_sql` does
        not read (a personal one without a personal database)."""
        s = config.load()
        if s.signed_in:
            return None
        return frozenset(str(r.get("tool_call_id")) for r in
                         backend.for_settings(s).query(held_sql((session, *self._earlier))) if r.get("tool_call_id"))

    def _search(self, query: str, session: str, messages: Optional[list[dict[str, Any]]] = None) -> Found:
        """Infino's answer for `query`: this session's tool results ranked for
        it by the platform's triage pass, best first, and the call ids whose
        results Infino holds. Nothing known when the profile is not signed in
        (the local database only). A personal session (decided as its rows
        are written, from `messages` too) is searched in the person's own
        database, where its rows go; with none, they stay on this machine,
        and nothing is known."""
        s = config.load()
        if not s.signed_in:
            return Found([], None)
        if backend.for_settings(s).transcript_personal(session, messages):
            if not s.personal_database:
                return Found([], None)
            database = s.personal_database
        else:
            database = s.team_database
        sessions = (session, *self._earlier)
        deadline = time.monotonic() + SEARCH_TIMEOUT_S
        held = frozenset(str(r.get("tool_call_id")) for r in _client(s, deadline).query_sql(database, held_sql(sessions))
                         if r.get("tool_call_id"))
        rows = self._ranked(s, database, query, sessions, rank=True, deadline=deadline)
        return Found([r for r in rows if r.get("session_id") in sessions and r.get("role") == "tool"
                      and r.get("tool_result")], held)

    def _ranked(self, s: config.Settings, database: str, query: str, sessions: tuple[str, ...], rank: bool,
                deadline: float) -> list[dict]:
        question = query if rank else None
        try:
            if not self._keyword_only:
                try:
                    return _client(s, deadline).query_sql(
                        database, search_sql(query, sessions, vector=True), rerank=question, k=SEARCH_K)
                except InfinoError as e:
                    if rank and rerank_unavailable(e):
                        raise
                    if e.status not in NO_VECTOR_STATUSES:
                        raise
                    self._keyword_only = True  # conversations without an embedding column
            return _client(s, deadline).query_sql(
                database, search_sql(query, sessions, vector=False), rerank=question, k=SEARCH_K)
        except InfinoError as e:
            if rank and rerank_unavailable(e):  # a deployment without the triage pass: the plain search
                return self._ranked(s, database, query, sessions, rank=False, deadline=deadline)
            raise

    def select_context(
        self, request_messages: list[dict[str, Any]], *, conversation_messages: list[dict[str, Any]] | None = None,
        incoming_message: dict[str, Any] | None = None, budget_tokens: int = 0,
    ) -> list[dict[str, Any]] | None:
        return select(request_messages, self._session_id,
                      lambda query, session: self._search(query, session, request_messages), self._gateway())

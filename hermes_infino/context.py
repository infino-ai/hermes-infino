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

`select_context()`, which Hermes calls before every model request, asks
Infino for the current step (the agent's last message and its calls, or the
ask it has not answered yet) with one SQL statement: a `hybrid_search`
relation over `conversations`, filtered to this session in the same
statement, its rows graded for the step by the platform's triage pass (the
statement's `rerank`). The request is then:

- the system prompt;
- the ask the agent is working on, with what Infino returned under it, best
  first, up to CONTEXT_CHARS;
- the current step: the agent's last message and the results of its calls.

Everything in between is in Infino, and the agent reads any of it with
`infino_sql`. A search that fails, does not answer in time, or finds nothing
of this session leaves the request as Hermes built it. Hermes's saved history
is untouched.

On a gateway the provider writes a turn whole when it ends (provider.py,
`live_message`), so until then the running turn is in Infino nowhere: it goes
whole, and only the earlier turns are replaced.

`compress()`, which Hermes calls only when a request would still not fit the
model's context, makes no model call: it leaves the same earlier messages out
of the saved history, with a line on the ask saying where they are, once
Infino holds the session.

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
from typing import Any, Callable, Optional

from agent.context_engine import ContextEngine
from agent.tool_dispatch_helpers import make_tool_result_message

from . import backend, chats, config, privacy, tables
from .client import InfinoClient, InfinoError, rerank_unavailable
from .traces import scrub

logger = logging.getLogger(__name__)

ENGINE_NAME = "infino"

# How much of what Infino returns a request carries, in characters (about
# 60,000 tokens).
CONTEXT_CHARS = 240_000
# How much of a call's arguments a row of the context repeats.
ARGS_CHARS = 300

# The search for the current step: how much of the step it is asked with, and
# how many of this session's rows the ranked statement returns.
QUERY_CHARS = 2_000
# How far past QUERY_CHARS the step is scrubbed, so the part asked with is
# scrubbed whole: a secret that straddles the cut goes with what follows.
SCRUB_MARGIN_CHARS = 4_096
SEARCH_K = 50
# A search that has not answered by then is skipped: the request goes as
# Hermes built it. The agent's model call waits on it. The seconds are the
# whole search's, its fallbacks (keyword-only, no triage pass) included.
SEARCH_TIMEOUT_S = 5.0
# Every one a column of `conversations` as this version makes it (tables.py).
FOUND_COLUMNS = ["session_id", "seq", tables.CHUNK, "role", "content", "tool_name", "tool_args", "tool_result",
                 "score"]
# Statuses a hybrid search answers when the table cannot be searched by vector
# (keyword-only conversations): from then on the engine searches by keyword.
NO_VECTOR_STATUSES = (400, 403)

# How a user message Hermes adds when a correction interrupts the agent's
# reply begins, in the request (its `content`) and in the history (its
# `api_content`; agent/conversation_loop.py). It carries on the running turn.
CORRECTION_MARK = "[Context from the interrupted assistant response]"

# How what Infino returned begins, under the ask.
CONTEXT_MARK = "[From Infino: this session's earlier messages and tool results, ranked for the current step, best first. "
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


def row_text(row: dict) -> str:
    """One row Infino returned, as the context carries it: which message it
    is, and its text. A tool's result goes inside the untrusted-data block
    Hermes puts around a high-risk tool's result (web, browser, MCP) when it
    builds the message; Infino keeps the result as the tool returned it."""
    role, seq, chunk = str(row.get("role") or ""), row.get("seq"), int(row.get(tables.CHUNK) or 0)
    part = f", part {chunk + 1}" if chunk else ""
    if role == "tool":
        name = str(row.get("tool_name") or "tool")
        text = make_tool_result_message(name, str(row.get("tool_result") or ""), "")["content"]
        return f"[message {seq}{part}: what {name} returned]\n{text}"
    text = str(row.get("content") or "")
    if role == "assistant" and row.get("tool_name"):
        text = f"{text}\n(called {row['tool_name']}: {_short(str(row.get('tool_args') or ''), ARGS_CHARS)})".strip()
    return f"[message {seq}{part}: {role}]\n{text}"


def context_block(rows: list[dict], session: str, budget: int = CONTEXT_CHARS) -> str:
    """What Infino returned, as the ask carries it: its rows best first, each
    once, while they fit in `budget` characters."""
    parts = [f"{CONTEXT_MARK}Everything else said and done earlier in this session is in Infino too; "
             f"{_where(session)}.]"]
    room, seen = budget - len(parts[0]), set()
    for r in rows:
        key = (r.get("session_id"), r.get("seq"), int(r.get(tables.CHUNK) or 0))
        if key in seen:
            continue
        seen.add(key)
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


def _said(content: Any) -> str:
    """A user message's own text, without the context Hermes adds to it for
    the turn (its recalled memory, personal memory included, and any plugin's
    context), as Infino keeps it (provider._conversation_row): the history
    keeps a multimodal message's added context as a part of its own
    (privacy.message_text) and a string message's beside it, and a request
    has it after the message's text, from the recall's fence on."""
    text = privacy.message_text(content)
    fence = text.find(privacy.RECALL_FENCE)
    return (text[:fence] if fence >= 0 else text).rstrip()


def step_query(messages: list[dict[str, Any]]) -> str:
    """What the agent is doing now: its last message and the calls in it, or
    the last thing it was asked when it has not answered yet. A personal
    call's text is withheld, and an ask's recalled memory left out, as they
    are in Infino (provider._conversation_row)."""
    for m in reversed(messages):
        if m.get("role") == "assistant":
            parts = [_text(m.get("content"))]
            for call in m.get("tool_calls") or ():
                fn = (call or {}).get("function") or {}
                name = str(fn.get("name", ""))
                args = privacy.withhold(name, fn.get("arguments", ""))
                parts.append(f"{name} {args if isinstance(args, str) else json.dumps(args, default=str)}")
            query = " ".join(p for p in parts if p).strip()
            if query:
                return _query(query)
        if m.get("role") == "user":
            return _query(_said(m.get("content")))
    return ""


def search_sql(query: str, sessions: tuple[str, ...], vector: bool = True, k: int = SEARCH_K) -> str:
    """The statement that ranks `sessions`' messages and tool results for
    `query`: a `hybrid_search` relation (keyword fused with meaning, the
    service embedding the query in its `{{q:"..."}}` placeholder), or with no
    `vector`, `bm25_search`, filtered to the sessions in the same statement.
    `query` holds no double quote (_query), so it cannot end the placeholder."""
    terms = tables.sql_string(query)
    relation = (f"hybrid_search('{tables.CONVERSATIONS}', 'tool_result', {terms}, '{tables.EMBEDDING_COLUMN}', "
                f'{{{{q:"{query}"}}}}, {k})' if vector
                else f"bm25_search('{tables.CONVERSATIONS}', 'tool_result', {terms}, {k})")
    listed = ", ".join(tables.sql_string(x) for x in sessions)
    return (f"SELECT {', '.join(FOUND_COLUMNS)} FROM {relation} "
            f"WHERE session_id IN ({listed}) ORDER BY score DESC LIMIT {k}")


def _with_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    """`message` with `text` after its own."""
    content = message.get("content")
    if isinstance(content, list):
        return {**message, "content": [*content, {"type": "text", "text": text}]}
    return {**message, "content": f"{_text(content)}\n\n{text}"}


def _turn_start(messages: list[dict[str, Any]]) -> int:
    """Where the running turn starts: its ask, the last user message that is
    not a correction made while it ran (0 with none)."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user" and not any(
                _text(m.get(k)).startswith(CORRECTION_MARK) for k in ("content", "api_content")):
            return i
    return 0


def _layout(messages: list[dict[str, Any]], gateway: bool) -> Optional[tuple[int, int, int]]:
    """Where a request's parts are: (end of the system prompt, the ask, the
    current step's start). The current step is the agent's last message and
    the results of its calls; with no message after the ask, nothing. On a
    `gateway` the whole running turn, which is not in Infino yet. None when
    there is no ask."""
    head = 0
    while head < len(messages) and messages[head].get("role") == "system":
        head += 1
    ask = _turn_start(messages)
    if ask < head or ask >= len(messages) or messages[ask].get("role") != "user":
        return None
    last = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    return head, ask, (ask + 1 if gateway or last < ask else last)


def _left_out(layout: tuple[int, int, int]) -> int:
    """How many messages a request laid out so leaves in Infino."""
    head, ask, step = layout
    return (ask - head) + (step - ask - 1)


def select(messages: list[dict[str, Any]], session: str = "",
           search: Optional[Search] = None, gateway: bool = False,
           said: Optional[list[dict[str, Any]]] = None) -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is:
    the system prompt, the ask with what Infino returned for the current step
    under it, and the current step. `session` is the Hermes session the
    request belongs to; `search(query, session)` is Infino's answer (Search);
    `gateway`, whether the session is on a gateway (_layout); `said`, the
    history the request was built from, without the context Hermes adds for
    the turn, which the step is asked from (by default `messages`). With
    nothing to leave out, or no answer (no search, one that failed, or one
    that found nothing of this session), the request goes as Hermes built it."""
    if not session or search is None:
        return None
    layout = _layout(messages, gateway)
    if layout is None or not _left_out(layout):
        return None
    query = step_query(said or messages)
    if not query:
        return None
    try:
        rows = search(query, session)
    except Exception as e:  # no answer: the request goes as Hermes built it
        logger.info("infino: the context search failed (%s); sending the request as built", e)
        return None
    if not rows:
        return None
    head, ask, step = layout
    return [*messages[:head], _with_text(messages[ask], context_block(rows, session)), *messages[step:]]


def fit(messages: list[dict[str, Any]], session: str, gateway: bool = False) -> list[dict[str, Any]]:
    """The saved history with the messages select() leaves out left in Infino
    too, and a line on the ask saying where they are."""
    layout = _layout(messages, gateway)
    if layout is None or not _left_out(layout):
        return messages
    head, ask, step = layout
    note = f"[{_left_out(layout)} {LEFT_OUT_MARK}; {_where(session)}.]"
    return [*messages[:head], _with_text(messages[ask], note), *messages[step:]]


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
    """A Hermes context engine whose requests carry what Infino's hybrid
    search returns for the current step in place of the session's earlier
    messages, and that never has a model summarize the session."""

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
        """The session within the model's context, with no model call: the
        messages select() leaves out are left out of the saved history too
        (fit), once Infino holds the session. Otherwise it stays as it is."""
        self.compression_count += 1
        query = step_query(messages)
        try:
            rows = self._search(query, self._session_id, messages) if query and self._session_id else None
        except Exception as e:  # no answer: nothing is known to be in Infino
            logger.info("infino: the context search failed (%s); the session stays as it is", e)
            rows = None
        return fit(messages, self._session_id, self._gateway()) if rows else messages

    def _search(self, query: str, session: str, messages: Optional[list[dict[str, Any]]] = None
                ) -> Optional[list[dict]]:
        """This session's messages and tool results ranked for `query` by the
        platform's triage pass, best first. None when the profile is not
        signed in (the local database only). A personal session (decided as
        its rows are written, from `messages` too) is searched in the
        person's own database, where its rows go; with none, they stay on
        this machine, and the answer is None."""
        s = config.load()
        if not s.signed_in:
            return None
        if backend.for_settings(s).transcript_personal(session, messages):
            if not s.personal_database:
                return None
            database = s.personal_database
        else:
            database = s.team_database
        sessions = (session, *self._earlier)
        deadline = time.monotonic() + SEARCH_TIMEOUT_S
        rows = self._ranked(s, database, query, sessions, rank=True, deadline=deadline)
        return [r for r in rows if r.get("session_id") in sessions]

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
        # The step is asked from the history, not the request: the request's
        # ask carries the memory Hermes recalled for the turn, personal memory
        # included, and the query leaves for the platform.
        return select(request_messages, self._session_id,
                      lambda query, session: self._search(query, session, request_messages), self._gateway(),
                      said=conversation_messages)

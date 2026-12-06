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

- the system prompt and the running turn (its ask and every step since) go as
  Hermes built them, so the agent keeps its own last steps and its plan;
- the session's earlier turns are left in Infino;
- once the running turn passes TURN_CHARS, its oldest results are left in
  Infino too, each replaced by a line naming its call, in ELIDE_STEP_CHARS
  steps, so most requests start as the one before did and the provider's
  prompt cache holds;
- whenever anything is left out, the request ends with what Infino's hybrid
  search returns for the current step: one SQL statement, a `hybrid_search`
  relation over `conversations` filtered to this session, its rows graded by
  the platform's triage pass (the statement's `rerank`), best first, up to
  CONTEXT_CHARS, leaving out what the request already carries.

The agent reads anything left in Infino with `infino_sql`. A search that
fails, does not answer in time, or finds nothing of this session leaves the
request as Hermes built it. Hermes's saved history is untouched.

On a gateway the provider writes a turn whole when it ends (provider.py,
`live_message`), so until then the running turn is in Infino nowhere: none of
its results is left out, and only the earlier turns are.

`compress()`, which Hermes calls only when a request would still not fit the
model's context, makes no model call: it leaves out of the saved history what
select() leaves out of a request, the earlier turns with a line on the ask
saying where they are, once Infino holds the session. While the request (the
history, and the system prompt and tools Hermes sends with it) is still over
FIT_TO_THRESHOLD of Hermes's threshold (in tokens, as Hermes estimates them),
more of the running turn's oldest results, then its oldest steps, are left in
Infino too; never its ask or current step, nor on a gateway any of it.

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
from agent.model_metadata import estimate_messages_tokens_rough
from agent.tool_dispatch_helpers import make_tool_result_message

from . import backend, chats, config, privacy, tables
from .client import InfinoClient, InfinoError, rerank_unavailable
from .traces import scrub

logger = logging.getLogger(__name__)

ENGINE_NAME = "infino"

# The running turn goes whole up to this many characters (about 60,000
# tokens); past it, its oldest results are left in Infino, in steps of
# ELIDE_STEP_CHARS: a request then starts as the one before did until the
# turn has grown by another step.
TURN_CHARS = 240_000
ELIDE_STEP_CHARS = 120_000
# A result shorter than this costs less than the line that would replace it.
MIN_ELIDE_CHARS = 2_000
# How much of what Infino returns a request carries, in characters (about
# 10,000 tokens). It goes at the end of the request, after everything the
# provider's prompt cache holds.
CONTEXT_CHARS = 40_000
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


def context_block(rows: list[dict], session: str, budget: int = CONTEXT_CHARS, carried: str = "") -> str:
    """What Infino returned, as the request carries it: its rows best first,
    each once, while they fit in `budget` characters, leaving out a row
    whose text is in `carried` (the request's own text) already."""
    parts = [f"{CONTEXT_MARK}Everything else said and done earlier in this session is in Infino too; "
             f"{_where(session)}.]"]
    room, seen = budget - len(parts[0]), set()
    for r in rows:
        key = (r.get("session_id"), r.get("seq"), int(r.get(tables.CHUNK) or 0))
        if key in seen:
            continue
        seen.add(key)
        own = str(r.get("tool_result") or r.get("content") or "")
        if own and own in carried:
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
    call's text is withheld, as it is in Infino (provider._conversation_row)."""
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
            return _query(_text(m.get("content")))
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


def _current(messages: list[dict[str, Any]]) -> int:
    """Where the current step's results start: after the agent's last message.
    The results there answer its last calls; it has not seen them yet."""
    return 1 + max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)


def _plan(messages: list[dict[str, Any]], gateway: bool) -> Optional[tuple[int, int, list[int]]]:
    """What a request leaves in Infino: (end of the system prompt, the
    running turn's ask, the results of the turn left out). The messages
    between the two are the earlier turns. The turn's oldest results are
    left out once it passes TURN_CHARS, by whole ELIDE_STEP_CHARS steps
    over it, never the current step's, a short one, or on a `gateway` any
    (the running turn is not in Infino yet). None when there is no ask."""
    head = 0
    while head < len(messages) and messages[head].get("role") == "system":
        head += 1
    ask = _turn_start(messages)
    if ask < head or ask >= len(messages) or messages[ask].get("role") != "user":
        return None
    out: list[int] = []
    over = sum(len(_text(m.get("content"))) for m in messages[ask:]) - TURN_CHARS
    if over > 0 and not gateway:
        target = -(-over // ELIDE_STEP_CHARS) * ELIDE_STEP_CHARS
        for i in range(ask + 1, _current(messages)):
            if target <= 0:
                break
            size = len(_text(messages[i].get("content")))
            if messages[i].get("role") == "tool" and size >= MIN_ELIDE_CHARS:
                out.append(i)
                target -= size
    return head, ask, out


def _kept(messages: list[dict[str, Any]], session: str, plan: tuple[int, int, list[int]],
          note: str = "") -> list[dict[str, Any]]:
    """`messages` without what `plan` leaves in Infino: the earlier turns
    gone (`note` on the ask says so), each result left out a line."""
    head, ask, out = plan
    calls = _calls(messages)
    turn = list(messages[ask:])
    for i in out:
        name, args = calls.get(str(messages[i].get("tool_call_id", "")), ("", ""))
        turn[i - ask] = {**messages[i], "content": elided(name, args, len(_text(messages[i].get("content"))), session)}
    if note:
        turn[0] = _with_text(turn[0], note)
    return [*messages[:head], *turn]


def select(messages: list[dict[str, Any]], session: str = "",
           search: Optional[Search] = None, gateway: bool = False) -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is:
    the system prompt, the running turn (its oldest results left in Infino
    once it is large), and at its end what Infino returned for the current
    step. `session` is the Hermes session the request belongs to;
    `search(query, session)` is Infino's answer (Search); `gateway`, whether
    the session is on a gateway (_plan). With nothing to leave out, or no
    answer (no search, one that failed, or one that found nothing of this
    session), the request goes as Hermes built it."""
    if not session or search is None:
        return None
    plan = _plan(messages, gateway)
    if plan is None or (plan[1] == plan[0] and not plan[2]):
        return None
    query = step_query(messages)
    if not query:
        return None
    try:
        rows = search(query, session)
    except Exception as e:  # no answer: the request goes as Hermes built it
        logger.info("infino: the context search failed (%s); sending the request as built", e)
        return None
    if not rows:
        return None
    kept = _kept(messages, session, plan)
    block = context_block(rows, session, carried="\n".join(_text(m.get("content")) for m in kept))
    if kept[-1].get("role") == "user":
        return [*kept[:-1], _with_text(kept[-1], block)]
    return [*kept, {"role": "user", "content": block}]


def _tokens(messages: list[dict[str, Any]]) -> int:
    """`messages` in tokens as Hermes estimates them for its compaction
    threshold: their calls' arguments and their images too, not their text alone."""
    return estimate_messages_tokens_rough(messages)


def _within(messages: list[dict[str, Any]], session: str, plan: tuple[int, int, list[int]],
            budget_tokens: int) -> tuple[list[int], list[int]]:
    """What else of the running turn is left in Infino to bring `messages`
    within `budget_tokens`, once `plan` is: (every result left out, oldest
    first, then the oldest whole steps), never the ask or the current step."""
    head, ask, out = plan
    calls = _calls(messages)
    over = _tokens(_kept(messages, session, plan)) - budget_tokens
    results = list(out)
    current = _current(messages)
    for i in range(ask + 1, current):
        if over <= 0:
            break
        m = messages[i]
        if m.get("role") != "tool" or i in out:
            continue
        name, args = calls.get(str(m.get("tool_call_id", "")), ("", ""))
        line = {**m, "content": elided(name, args, len(_text(m.get("content"))), session)}
        saved = _tokens([m]) - _tokens([line])
        if saved > 0:
            results.append(i)
            over -= saved
    dropped: list[int] = []
    after = _kept(messages, session, (head, ask, results))
    i, last = ask + 1, current - 1  # the current step's call stays with its results
    while over > 0 and i < last:
        if messages[i].get("role") != "assistant":
            i += 1
            continue
        end = i + 1
        while end < last and messages[end].get("role") == "tool":
            end += 1
        dropped.extend(range(i, end))
        over -= _tokens(after[head + i - ask:head + end - ask])
        i = end
    return sorted(results), dropped


def fit(messages: list[dict[str, Any]], session: str, budget_tokens: Optional[int] = None,
        gateway: bool = False) -> list[dict[str, Any]]:
    """The saved history without what select() leaves in Infino, and a line
    on the ask saying where the messages left out are. While that is over
    `budget_tokens` (as Hermes estimates them, _tokens; at or under zero, as
    little as can go), more of the running turn is left in Infino (_within),
    except on a `gateway`, where the running turn is in Infino nowhere yet."""
    plan = _plan(messages, gateway)
    if plan is None:
        return messages
    head, ask, out = plan
    dropped: list[int] = []
    if budget_tokens is not None and not gateway:
        out, dropped = _within(messages, session, plan, budget_tokens)
    left = ask - head + len(dropped)
    if not left and not out:
        return messages
    note = f"[{left} {LEFT_OUT_MARK}; {_where(session)}.]" if left else ""
    kept = _kept(messages, session, (head, ask, out), note)
    gone = {head + i - ask for i in dropped}
    return [m for j, m in enumerate(kept) if j not in gone]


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
    """A Hermes context engine whose requests keep the running turn, leave
    the rest in Infino and carry what Infino's hybrid search returns for the
    current step, and that never has a model summarize the session."""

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
        """The session within the model's context, with no model call: what
        select() leaves in Infino is left out of the saved history too (fit),
        once Infino holds the session. Otherwise it stays as it is.
        `current_tokens` is Hermes's estimate of the whole request: the
        system prompt and tool schemas Hermes adds to `messages` take their
        share of the budget first."""
        self.compression_count += 1
        query = step_query(messages)
        try:
            rows = self._search(query, self._session_id, messages) if query and self._session_id else None
        except Exception as e:  # no answer: nothing is known to be in Infino
            logger.info("infino: the context search failed (%s); the session stays as it is", e)
            rows = None
        if not rows:
            return messages
        budget = None
        if self.threshold_tokens:
            overhead = max(0, (current_tokens or 0) - _tokens(messages))
            budget = int(self.threshold_tokens * FIT_TO_THRESHOLD) - overhead
        return fit(messages, self._session_id, budget, self._gateway())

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
        return select(request_messages, self._session_id,
                      lambda query, session: self._search(query, session, request_messages), self._gateway())

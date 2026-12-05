"""The Infino context engine: a long session's requests carry the agent's
current step whole and, in place of everything older, what Infino ranks as
relevant to that step.

Hermes builds every model request from the session's whole history, so an
agent that reads files and runs commands for many steps sends every earlier
result again on each step, and near the model's context limit Hermes's
built-in compressor has a model summarize the history, losing what the summary
leaves out. Neither is needed here. This plugin writes every message and tool
result to Infino's `conversations` table as it happens, whole and embedded
(live.py), so nothing has to ride on every request or be summarized: Infino
finds the part the agent needs now.

`select_context()`, which Hermes calls before every model request, does it.
Once a request is large (ELIDE_FROM_CHARS):

- Every tool result except the current step's (the results of the agent's
  last calls, which it is about to act on) is replaced, in that request only,
  by a line naming the call and the query that reads it back from Infino.
- The current step (the agent's last message and the calls in it) is searched
  in the session's `conversations` rows in Infino, the search's pool ranked
  for that step by the platform's triage pass (the search's `rerank`, as
  recall's ranked search sends it), and the best of the session's earlier
  results go at the end of the request.

Hermes's saved history is untouched, so a later request can still carry any
result whole. Once `compress()` has left part of the saved history in Infino,
a request of any size is searched: it no longer carries what was left out.

On a gateway the provider writes a turn whole when it ends (provider.py,
`live_message`), so until then the running turn is in Infino nowhere: from its
ask on, nothing of it is replaced or left out, by either hook.

The provider caches the start of each request. A step's results are replaced
on the next step, right where the new request differs from the last one
anyway, so the cached start holds; what Infino found goes on the last message,
which is new on every request.

`compress()`, which Hermes calls only when a request would still not fit the
model's context, makes no model call: it does what `select_context()` does to
the saved history, and if that is not enough, leaves the oldest steps in Infino
too (FIT_TO_THRESHOLD), with a line saying where they are.

It is the profile's engine by default: loading the plugin sets `context.engine:
infino` in the profile's config.yaml when the profile has chosen no engine
(ensure_engine). A profile that names another engine keeps it.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from agent.context_engine import ContextEngine

from . import backend, chats, config, privacy, tables
from .client import InfinoClient, InfinoError, rerank_unavailable
from .traces import scrub

logger = logging.getLogger(__name__)

ENGINE_NAME = "infino"

# A request below this many characters of message text and call arguments
# (about 60,000 tokens; _chars) goes out as Hermes built it.
ELIDE_FROM_CHARS = 240_000
# A result shorter than this costs less than the line that would replace it.
MIN_ELIDE_CHARS = 2_000
# How much of a call's arguments a line repeats.
ARGS_CHARS = 300
# Hermes's own estimate of a token, in characters (estimate_messages_tokens_rough).
CHARS_PER_TOKEN = 4
# What compress() brings the history down to, as a share of Hermes's
# compaction threshold: far enough under it that the next steps do not ask
# for another compaction at once.
FIT_TO_THRESHOLD = 0.5

# The search for the current step: how much of the step it is asked with, how
# many rows the ranked search returns (rows of other sessions are dropped after),
# how many of this session's rows go into the request, and how much of each.
QUERY_CHARS = 2_000
# How far past QUERY_CHARS the step is scrubbed, so the part asked with is
# scrubbed whole: a secret that straddles the cut goes with what follows.
SCRUB_MARGIN_CHARS = 4_096
SEARCH_K = 30
FOUND_ROWS = 5
FOUND_ROW_CHARS = 4_000
# A search that has not answered by then is skipped: the request goes with the
# replaced lines alone. The agent's model call waits on it. The seconds are the
# whole search's, its fallbacks (keyword-only, no triage pass) included.
SEARCH_TIMEOUT_S = 5.0
FOUND_COLUMNS = ["session_id", "seq", tables.CHUNK, "role", "tool_name", "tool_args", "tool_result"]
# Statuses a hybrid search answers when the table cannot be searched by vector
# (keyword-only conversations): from then on the engine searches by keyword.
NO_VECTOR_STATUSES = (400, 403)

# How a user message Hermes adds when a correction interrupts the agent's
# reply begins, in the request (its `content`) and in the history (its
# `api_content`; agent/conversation_loop.py). It carries on the running turn.
CORRECTION_MARK = "[Context from the interrupted assistant response]"

# How a result left in Infino begins, and what the line on the last ask says
# when compress() leaves steps there too: in a saved history, that it was
# compacted (_compacted).
ELIDED_MARK = "[Output of an earlier call, left out of this request to keep it small: "
LEFT_OUT_MARK = "earlier messages of this session were left in Infino to keep the session within the model's context"

Search = Callable[[str, str], list[dict]]


def _text(content: Any) -> str:
    """A message's text: a string, or the text parts of a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _each_call(messages: list[dict[str, Any]]) -> Iterator[tuple[str, str, str]]:
    """Each tool call: its id, its tool's name and its arguments, as the assistant wrote them."""
    for m in messages:
        for call in m.get("tool_calls") or ():
            if not isinstance(call, dict):
                continue
            fn = call.get("function") or {}
            args = fn.get("arguments", "")
            yield (str(call.get("id", "")), str(fn.get("name", "")),
                   args if isinstance(args, str) else json.dumps(args, default=str))


def _calls(messages: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Each tool call's id: its tool's name and its arguments."""
    return {call: (name, args) for call, name, args in _each_call(messages)}


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _where(session: str) -> str:
    return (f"read it with `infino_sql`: {tables.session_sql(tables.sql_string(session))}" if session
            else "this session's messages and tool results are in Infino's `conversations` table")


def elided(name: str, args: str, chars: int, session: str) -> str:
    """What a replaced result says instead: the call, its size, and how to read it from Infino."""
    where = f"Its full result is in Infino; {_where(session)}."
    return (
        f"{ELIDED_MARK}{name or 'tool'}({_short(args, ARGS_CHARS)}), {chars:,} characters. {where} Or make the call again.]"
    )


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
    the last thing it was asked when it has not answered yet. Only what the
    team's rows keep of them (provider._conversation_row): a call's personal
    text is withheld, and an ask is what was said, without the memory Hermes
    recalled for the turn - its fenced block, in a request's copy of the ask."""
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
            return _query(privacy.message_text(m.get("content")).split(privacy.RECALL_FENCE)[0])
    return ""


def found_block(rows: list[dict]) -> str:
    """The earlier results Infino found for this step, as the request carries them."""
    out = ["[Found in Infino for this step: earlier results from this session, ranked for what you are doing now.]"]
    for r in rows:
        chunk = r.get(tables.CHUNK) or 0
        head = f"{r.get('tool_name') or 'tool'} (message {r.get('seq')}{f', part {chunk + 1}' if chunk else ''})"
        out.append(f"--- {head}\n{_short(str(r.get('tool_result') or ''), FOUND_ROW_CHARS)}")
    return "\n".join(out)


def _with_text(message: dict[str, Any], text: str) -> dict[str, Any]:
    """`message` with `text` after its own."""
    content = message.get("content")
    if isinstance(content, list):
        return {**message, "content": [*content, {"type": "text", "text": text}]}
    return {**message, "content": f"{_text(content)}\n\n{text}"}


def _chars(messages: list[dict[str, Any]]) -> int:
    """What `messages` send the model, in characters: each one's text, and
    the name and arguments of each call in it, which Hermes's own estimate
    counts too (an `execute_code` or a file write can be all of a step), and
    the reasoning it replays."""
    text = sum(len(_text(m.get("content"))) + len(_text(m.get("reasoning_content"))) for m in messages)
    return text + sum(len(name) + len(args) for _, name, args in _each_call(messages))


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


def _compacted(messages: list[dict[str, Any]]) -> bool:
    """Whether compress() has left part of this history in Infino: a result
    replaced by its line, or steps left out with a line on the ask."""
    return any((m.get("role") == "tool" and _text(m.get("content")).startswith(ELIDED_MARK))
               or (m.get("role") == "user" and LEFT_OUT_MARK in _text(m.get("content")))
               for m in messages)


def _replace_results(messages: list[dict[str, Any]], session: str,
                     held: int) -> tuple[list[dict[str, Any]], bool]:
    """`messages` with every tool result before the current step and among
    the first `held` (those Infino holds) left in Infino; whether any was."""
    calls = _calls(messages)
    out = list(messages)
    replaced = False
    for i, m in enumerate(messages[: min(_current(messages), held)]):
        if m.get("role") != "tool":
            continue
        chars = len(_text(m.get("content")))
        if chars < MIN_ELIDE_CHARS:
            continue
        name, args = calls.get(str(m.get("tool_call_id", "")), ("", ""))
        out[i] = {**m, "content": elided(name, args, chars, session)}
        replaced = True
    return out, replaced


def select(messages: list[dict[str, Any]], session: str = "",
           search: Optional[Search] = None, gateway: bool = False,
           history: Optional[list[dict[str, Any]]] = None) -> Optional[list[dict[str, Any]]]:
    """The request to send instead of `messages`, or None to send it as it is.
    `session` is the Hermes session the request belongs to; `search(query,
    session)` returns this session's earlier tool results for the query, best
    first (None: nothing is searched); `gateway`, whether the session is on a
    gateway, where the running turn is not in Infino yet (_held); `history`,
    the session's messages the request was built from, whose ask is what was
    said, where the request's copy carries the context Hermes added for the
    turn too: the search is asked with its step (step_query). A history
    compress() compacted is searched however small it is now: what it left in
    Infino is in the request nowhere else."""
    if _chars(messages) >= ELIDE_FROM_CHARS:
        out, replaced = _replace_results(messages, session, _held(messages, gateway))
    else:
        out, replaced = list(messages), False
    if not replaced and not _compacted(messages):
        return None
    if search is not None and session and out[-1].get("role") in ("tool", "user"):
        query = step_query(history or messages)
        whole = [_text(m.get("content")) for m in out if m.get("role") == "tool"]
        try:
            rows = search(query, session) if query else []
        except Exception as e:  # a failed search costs the request its found rows, nothing more
            logger.info("infino: the context search failed (%s); sending the request without it", e)
            rows = []
        # A result the request still carries whole is not repeated: the row's
        # whole text (the result, or one chunk of it) is in it. Not its start
        # alone: two file reads that open with the same header are two results.
        rows = [r for r in rows if not any(str(r.get("tool_result") or "") in w for w in whole)][:FOUND_ROWS]
        if rows:
            out[-1] = _with_text(out[-1], found_block(rows))
            return out
    return out if replaced else None


def _steps(messages: list[dict[str, Any]], start: int) -> list[tuple[int, int]]:
    """The steps from `start` on, as (first, end) index pairs: each message
    with the tool results that follow it, so no call is parted from its result."""
    bounds = [i for i in range(start, len(messages)) if messages[i].get("role") != "tool"]
    return [(b, (bounds[k + 1] if k + 1 < len(bounds) else len(messages))) for k, b in enumerate(bounds)]


def fit(messages: list[dict[str, Any]], session: str, budget_chars: int,
        gateway: bool = False) -> list[dict[str, Any]]:
    """`messages` with no model call, in `budget_chars` where it can be: every
    result before the current step left in Infino, then, while that is not
    enough, the oldest steps too. The system prompt, the last thing the agent
    was asked and its current step always stay, and on a `gateway` all of the
    running turn, which is not in Infino yet (_held); a line on the last ask
    says where the steps left out are."""
    held = _held(messages, gateway)
    out, _ = _replace_results(messages, session, held)
    if budget_chars <= 0 or _chars(out) <= budget_chars:
        return out
    head = 0
    while head < len(out) and out[head].get("role") == "system":
        head += 1
    asks = [i for i, m in enumerate(out) if m.get("role") == "user"]
    ask = asks[-1] if asks else None
    steps = [s for s in _steps(out, head)[:-1] if s[0] < held]  # the current step stays
    drop: set[int] = set()
    over = _chars(out) - budget_chars
    for first, end in steps:
        if over <= 0:
            break
        if ask is not None and first <= ask < end:
            continue  # the last ask stays
        drop.update(range(first, end))
        over -= _chars(out[first:end])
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


def _provider_copy() -> tuple[Any, Any]:
    """The `config` and `backend` modules of the copy of this plugin that
    Hermes's memory-provider loader imports (plugins.memory,
    import_provider_module). Hermes imports this directory again for the
    engine, under a module name of its own, and each copy has its own module
    state: what the provider notes about a session (privacy.py: a personal
    search, a personal chat it carries on) and the profile's backend would be
    the provider's alone, and the engine would search a session the provider
    keeps personal in the team's database. This copy's own where Hermes's
    provider of this name is not this directory (the package imported as
    itself) or cannot be imported.
    """
    here = Path(__file__).resolve().parent
    try:
        from plugins.memory import find_provider_dir, import_provider_module

        found = find_provider_dir(here.name)
        if found is not None and found.resolve() == here:
            package = import_provider_module(here.name).__name__
            if package != __package__:
                return (importlib.import_module(f"{package}.config"), importlib.import_module(f"{package}.backend"))
    except Exception as e:  # the engine still searches, with what this copy knows
        logger.info("infino: the context engine could not reach the memory provider's copy of the plugin: %s", e)
    return config, backend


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
        return fit(messages, self._session_id, int(self.threshold_tokens * FIT_TO_THRESHOLD) * CHARS_PER_TOKEN,
                   self._gateway())

    def _search(self, query: str, session: str, messages: Optional[list[dict[str, Any]]] = None) -> list[dict]:
        """This session's tool results in Infino for `query`: the search's pool
        ranked for it by the platform's triage pass, best first. Nothing when
        the profile is not signed in (the local database only). A personal
        session (decided as its rows are written, from `messages` too) is
        searched in the person's own database, where its rows go; with none,
        they stay on this machine, and nothing is searched. Decided by the
        memory provider's copy of the plugin, which notes what makes a session
        personal (_provider_copy)."""
        settings, backends = _provider_copy()
        s = settings.load()
        if not s.signed_in:
            return []
        if backends.for_settings(s).transcript_personal(session, messages):
            if not s.personal_database:
                return []
            database = s.personal_database
        else:
            database = s.team_database
        rows = self._ranked(s, database, query, rank=True, deadline=time.monotonic() + SEARCH_TIMEOUT_S)
        sessions = {session, *self._earlier}
        return [r for r in rows if r.get("session_id") in sessions and r.get("role") == "tool" and r.get("tool_result")]

    def _ranked(self, s: config.Settings, database: str, query: str, rank: bool, deadline: float) -> list[dict]:
        question = query if rank else None
        try:
            if not self._keyword_only:
                try:
                    return _client(s, deadline).hybrid_search(
                        database, tables.CONVERSATIONS, query, text_field="tool_result",
                        vector_field=tables.EMBEDDING_COLUMN, k=SEARCH_K, projection=FOUND_COLUMNS,
                        rerank=question)
                except InfinoError as e:
                    if rank and rerank_unavailable(e):
                        raise
                    if e.status not in NO_VECTOR_STATUSES:
                        raise
                    self._keyword_only = True  # conversations without an embedding column
            return _client(s, deadline).bm25_search(
                database, tables.CONVERSATIONS, query, field="tool_result", k=SEARCH_K, projection=FOUND_COLUMNS,
                rerank=question)
        except InfinoError as e:
            if rank and rerank_unavailable(e):  # a deployment without the triage pass: the plain search
                return self._ranked(s, database, query, rank=False, deadline=deadline)
            raise

    def select_context(
        self, request_messages: list[dict[str, Any]], *, conversation_messages: list[dict[str, Any]] | None = None,
        incoming_message: dict[str, Any] | None = None, budget_tokens: int = 0,
    ) -> list[dict[str, Any]] | None:
        return select(request_messages, self._session_id,
                      lambda query, session: self._search(query, session, request_messages), self._gateway(),
                      conversation_messages)

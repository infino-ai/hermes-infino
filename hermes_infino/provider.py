"""The Infino memory provider for Hermes.

Captures what the team's agents remember, say and do: into the local
database on this machine always, and into the team's cloud database (and the
person's, in a personal profile) once signed in (`backend.py`):

- recall: before each turn, the best `memory` rows for the message;
- memory: Hermes's built-in MEMORY.md / USER.md writes and the
  `infino_remember` tool append to `memory` - the files' entries whoever
  wrote them, Hermes's background review included (builtin.py), an entry
  found by comparing the files credited to the owner, kept for the group chat
  whose turn wrote it, and taken as the owner's personal memory only where
  no one else's turn has run or wrote it (_mirror_builtin); `infino_forget`
  deletes, every machine's copy;
- conversations: the messages of each completed turn, tool calls and
  results included, to `conversations` - the person's own, not the team's,
  for a personal session (privacy.py);
- skills: `infino_publish_skill` shares one of the profile's skills with the
  team (`skills`), where the turn may write the owner's personal memory;
- personal search: `infino_personal_search` searches the person's own
  memory, conversations and traces, offered only where the turn is the
  owner's: one of the owner's own sessions (chats.OWNER_PLATFORMS), or a
  profile that is one person's, and never in a group chat or a session
  several parties share. A session that uses it is personal from then on
  (privacy.py), and so is a session that carries its history on (`/branch`,
  the Desktop's and the TUI's into a new agent too, compaction into a new
  session): what it read never reaches the team's tables through it.

A turn's messages are the ones from its user message on: Hermes hands
`sync_turn` the whole list, which compaction and `/undo` shorten in place
and a resumed or branched session starts with its history, so a count of
messages already seen would lose or repeat turns. `conversations` is the log
of what was said: a turn `/undo` takes back stays in it. Each session's
`seq` keeps counting up across all of that.

In a group chat (chats.py) memory is the chat's: what its members ask the
agent to remember is kept for that chat and the team, never in one person's
memory, and recalled in that chat only - unless Hermes says the sender is the
profile's owner writing their own memory.

Personal memory is one person's: the profile owner's, in a database of its
own (nothing tells one person's rows from another's inside a database). So
it is read and written in the owner's own sessions - at the terminal, in
Hermes's Desktop chat or an editor, and the owner's scheduled jobs - and on a
gateway only when the profile is one person's (INFINO_PERSONAL_PROFILE). A
shared profile's gateway, which answers whoever writes in, keeps no personal
memory: the agent is told so, and recall there shows none; nor does the run
of a scheduled job made in its chats, which answers that chat. Neither does a
turn several parties may share with no gateway chat (a hosted Group Chat
room, a turn another profile forwards, a turn another agent wrote into the
owner's Bot Chat, the run of a job made in a group chat), whoever's profile
it is. Rows are credited to the owner by one name on every surface: the
configured name, else the profile, never this machine's user id.

The agent's own retrieval over all of it - and, signed in, the facts, cards
and joins the platform builds from it - is the Infino MCP server, which Hermes
runs for its tools. Hermes's MCP client does not pass that server's
instructions to the model, so this provider puts them in the system prompt.

The provider never blocks Hermes: writes wait only for the local tables, run
on background threads one at a time, and reach the cloud from a background
sync; a recall the cloud is slow to answer is answered from this machine.
"""

from __future__ import annotations

import functools
import json
import logging
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from agent.memory_provider import MemoryProvider, RecallStatus, spawn_context_thread

from . import backend, builtin, chats, config, instructions, privacy, recall, skills, table_context, tables
from .chats import CHATS_JOIN
from .traces import note_identity, scrub, turn_id_for, write_buffered

try:  # Hermes's session store, shared within a process.
    from hermes_state_registry import acquire as _acquire_sessions, release_or_close as _release_sessions
except ImportError:  # pragma: no cover - outside Hermes, or a Hermes without it
    _acquire_sessions = _release_sessions = None

try:  # How Hermes names this machine's own user.
    from gateway.owner_identity import host_owner_subject as _machine_user
except ImportError:  # pragma: no cover - outside Hermes, or a Hermes without it
    _machine_user = None

logger = logging.getLogger(__name__)

PROVIDER_NAME = "infino"
TEAM = recall.TEAM
PERSONAL = recall.PERSONAL
# Seconds a write waits for the local tables to exist after startup.
READY_WAIT_S = 30.0
# Longest memory kept, so one huge memory cannot make an append too large.
MAX_CELL_CHARS = 20_000
# Longest conversation cell kept: a bound against a pathological value only.
# A long message or tool result is kept whole on this machine and goes to the
# cloud as chunks (chunks.py), each embedded whole.
MAX_TEXT_CHARS = 1_000_000
# How far past a conversation cell's bound its text is scrubbed, so the part
# kept is scrubbed whole: a secret that straddles the cut goes with what follows.
SCRUB_MARGIN_CHARS = 4_096
# Seconds between looks at the profile's sign-in, so a running process picks
# up `hermes infino login` (or a key set in config) without a restart.
SETTINGS_RECHECK_S = 30.0
# How much of the user's message finds the turn's start in the message list.
TURN_KEY_CHARS = 200
# How Hermes adds a correction sent while a turn runs to the turn's user text
# it hands `sync_turn` (agent/turn_iteration_prep.py): the text the turn
# started with comes before the first of these.
REDIRECT_MARK = "\n\nUser correction during the turn: "
# Why Hermes switches a session (`on_session_switch`) to one that is another
# conversation's own, carrying none of the session left: `/resume`. A switch
# that resets (`/new`) carries none either; the others (`/branch`, compaction
# into a new session) carry the session's history on.
RESUME_REASON = "resume"
# The run Hermes starts a provider in: a person's own session. The others are
# "subagent", "cron" and "flush".
PRIMARY_CONTEXT = "primary"
SUBAGENT_CONTEXT = "subagent"
# The runs the memory tools write from. The agent calls a tool on purpose, so a
# subagent or a scheduled job saving what it found writes like a session does.
# A flush run is Hermes saving its own memory before compaction: not here.
TOOL_WRITE_CONTEXTS = (PRIMARY_CONTEXT, SUBAGENT_CONTEXT, "cron")
# The tool that searches the person's own database.
PERSONAL_SEARCH_TOOL = privacy.PERSONAL_READ_TOOLS[0]
# Rows a personal search returns when the call names no number, and the most it may ask for.
PERSONAL_SEARCH_K = 10
MAX_PERSONAL_SEARCH_K = 50
# Longest cell of a personal search's rows, so one long message or tool result
# cannot crowd out the rest of the answer.
PERSONAL_RESULT_CELL_CHARS = 1_000
# What a personal search answers where the turn is not the owner's own.
NO_PERSONAL_SEARCH_HERE = ("your personal data is not searched here: only in your own sessions, or on a "
                           "profile that is one person's, and never in a group chat")
# Beside the plugin's databases once the profile has answered a gateway: its
# USER.md may then hold entries about anyone who wrote in. It names each such
# platform, one a line; an earlier version left it empty, which counts the same.
# A profile so marked holds no key to a personal database (config.answers_others).
GATEWAY_MARK = config.GATEWAY_MARK
# Beside the plugin's databases once a turn that was not the owner's ran on the
# profile (a group chat's, or one several parties share: _multi_party), or
# wrote its USER.md: Hermes's background review, which follows a turn and
# writes the memory files without telling any provider, may then have written
# USER.md entries about anyone in it. It names why, one reason a line, as
# GATEWAY_MARK does. A chat of no known type, which may be the owner's own,
# marks nothing: the entries written in it are noted as not the owner's
# instead (builtin.py).
OTHERS_MARK = config.OTHERS_MARK
# The reasons OTHERS_MARK gives, besides a platform several parties share.
GROUP_CHAT = "group-chat"
BY_AGENT = "another-agent"
USER_FILE = "user-file"
# How Hermes names this machine's own user when a Desktop, TUI or editor
# session reaches it (gateway/owner_identity.py): "uid:<n>", or "sid:<sid>" on
# Windows. It names no one a teammate would know.
MACHINE_USER_PREFIXES = ("uid:", "sid:")
# Hermes's session store in a profile's home (hermes_state.py), and the mark
# Hermes leaves in a branched session's row (its `model_config`), naming the
# session it was branched from.
SESSIONS_DB = "state.db"
BRANCHED_FROM = "_branched_from"
# The platform Hermes starts a scheduled job's run on, and Hermes's job store,
# read where Hermes has loaded it (a process that runs scheduled jobs has).
CRON_PLATFORM = "cron"
CRON_JOBS_MODULE = "cron.jobs"
# Where the scheduled job a run belongs to was made, when not at the owner's own
# surfaces (_job_origin): a gateway's one-to-one chat, or anywhere else.
ORIGIN_DM = "dm"
ORIGIN_GROUP = "group"
# How Hermes tells that a job was made in a one-to-one chat
# (cron/scheduler_delivery.py): its origin's chat type says so, or, with none
# kept, its chat id starts with this (a Slack direct message's).
DM_ORIGIN_TYPE = "dm"
DM_CHAT_ID_PREFIX = "D"
# What a shared profile's gateway chat is told when asked to keep something personal.
NO_PERSONAL_HERE = ("nothing was saved: this profile is shared, so it keeps no personal memory for the people "
                    "it talks to here (only its owner's, in the owner's own sessions). Save it as team memory "
                    "only if it is not private.")
# What a session several parties share (_multi_party) is told instead.
NO_PERSONAL_IN_GROUP = ("nothing was saved: several parties share this conversation, so no personal memory is "
                        "kept here (only in its owner's own sessions). Save it with infino_remember only if it "
                        "is not private: a save here is kept for this chat, and teammates' agents can read it "
                        "with the Infino tools.")
# What a turn that may not write the owner's personal memory is told when it asks to publish a skill.
NO_PUBLISH_HERE = ("not published: only this profile's owner publishes its skills to the team, from the owner's "
                   "own sessions")

SYSTEM_PROMPT = (
    "Team memory is kept in Infino. Relevant memories are added to your context before each turn. "
    "Use infino_remember to save what is worth keeping. Memory is the team's unless it is about one person "
    "(in a group chat, what you save is kept for that chat): "
    "work knowledge (decisions, conventions, fixes, owners, how things are set up) is team memory, saved "
    "without asking; a person's preferences, credentials, schedule or private matters are personal "
    "(scope 'personal'). Your built-in memory (the memory tool) is kept in Infino by itself: an entry you "
    "replace stays there as history, marked superseded, and an entry you remove is forgotten. Never use "
    "infino_remember or infino_forget to copy a memory-tool change into Infino. infino_forget deletes a memory "
    "and its history for good, by its exact text: use it when someone asks for something to be forgotten. "
    "infino_publish_skill shares one of "
    "your skills with the team. Everything the team's agents remembered, said and did is in the team's "
    "Infino database, read with the Infino tools below."
)
# Teammates read every memory, so it names people: "the user" would mean whoever reads it.
SYSTEM_PROMPT_PERSON = (
    "You are working with {author}. Write each memory so a teammate understands it on its own: "
    "name people ({author}, or whoever it is about), never \"the user\", \"I\" or \"me\"."
)
# On a gateway the prompt is built once and serves everyone who writes in, so it names no one.
SYSTEM_PROMPT_GATEWAY = (
    "Several people may talk to you here. Write each memory so a teammate understands it on its own: "
    "name the person it is about or who said it, never \"the user\", \"I\" or \"me\"."
)
# A shared profile's gateway keeps no personal memory (_keeps_personal).
SYSTEM_PROMPT_NO_PERSONAL = (
    "This profile is shared, so no personal memory is kept here: do not save a person's private matters."
)
# What the agent is told of a memory saved in a group chat: it is the chat's,
# recalled there alone (_kept_for, recall.py). Said in the tool's result, the
# one place that knows the chat: a gateway builds the system prompt once, with
# no chat. Without it the agent reported a group's note as "team memory", and
# refused notes it took to reach every chat.
GROUP_SAVE_NOTE = ("Kept for this chat: recalled here only, not in other chats. "
                   "Teammates' agents can still read it with the Infino tools.")
# Nor does a session several parties share, whoever's profile it is.
SYSTEM_PROMPT_NO_PERSONAL_GROUP = (
    "Several parties share this conversation, so no personal memory is kept here: do not save a person's "
    "private matters."
)
# Hermes's built-in USER.md entries are about the person a profile works with
# ("User prefers ..."); in the team's table they are kept under that person's name.
ABOUT_PERSON = "About {author}: "
# The start every such entry shares, whoever it is about.
ABOUT_ANYONE = "About "


def _now_ms() -> int:
    return int(time.time() * 1000)


def _user_entry_forms(text: str, names: tuple[str, ...]) -> list[str]:
    """`text` as USER.md may hold it: as given, and, recalled with the
    "About <name>: " prefix its row carries for one of `names` (the people
    this profile writes USER.md rows under), without that prefix. Only that
    prefix: "About the release: ship Friday" is a MEMORY.md entry of its own,
    never a "ship Friday" entry in USER.md."""
    forms = [text]
    for name in names:
        prefix = ABOUT_PERSON.format(author=name)
        if name and text.startswith(prefix) and len(text) > len(prefix):
            forms.append(text[len(prefix):])
    return forms


def _clip(text: Any, limit: int = MAX_CELL_CHARS) -> str:
    s = text if isinstance(text, str) else json.dumps(text, default=str)
    return s if len(s) <= limit else s[:limit]


def _scrubbed(text: Any, limit: int = MAX_TEXT_CHARS) -> str:
    """A conversation cell's text, scrubbed of secrets as Hermes scrubs
    everything leaving the agent (traces.scrub), then cut to `limit`. The
    cell goes to the team's database, where every teammate reads it; a secret
    a person typed in a chat is not the team's to read."""
    s = text if isinstance(text, str) else json.dumps(text, default=str)
    return _clip(scrub(s[:limit + SCRUB_MARGIN_CHARS]), limit) if s else ""


def conversation_cells(m: dict, called: dict[str, dict], api_bound: bool = False) -> dict[str, str]:
    """What a message's row in `conversations` holds of it: its role, its
    text (scrubbed, without what recall added), and for a model reply the
    tools it called with their arguments, a personal call's withheld; for a
    tool's result, the result, withheld for a personal call. `called` is
    each tool call's function by its id, which names a result's tool. The
    context engine reads it to tell a message Infino holds (context.py).
    `api_bound` marks a request's copy, whose string carries the recall
    Hermes appended after the user's own text."""
    role = str(m.get("role") or "")
    tool_name = tool_args = tool_result = ""
    content = privacy.message_text(m.get("content"), role=role, api_bound=api_bound)
    if role == "assistant" and m.get("tool_calls"):
        calls = [c.get("function") or {} for c in m["tool_calls"]]
        tool_name = ",".join(str(c.get("name", "")) for c in calls)
        tool_args = json.dumps([{"name": c.get("name"),
                                 "arguments": privacy.withhold(str(c.get("name", "")), c.get("arguments"))}
                                for c in calls], default=str)
    elif role == "tool":
        call = called.get(str(m.get("tool_call_id")), {})
        tool_name = str(m.get("name") or m.get("tool_name") or call.get("name", ""))
        personal = privacy.is_personal_call(tool_name, call.get("arguments"))
        tool_result, content = (privacy.WITHHELD if personal else content), ""
    return {"role": role, "content": _scrubbed(content), "tool_name": tool_name,
            "tool_args": _scrubbed(tool_args), "tool_result": _scrubbed(tool_result)}


def _scope(value: Any) -> Optional[str]:
    """A tool's `scope`: "" when none was given, the scope in its canonical
    spelling, or None when it names neither (a private memory must never land
    in the team's database because the model spelled its scope its own way)."""
    if value is None or value == "":
        return ""
    s = str(value).strip().lower()
    return s if s in (TEAM, PERSONAL) else None


def _started_with(user_content: str) -> str:
    """The user text a turn started with, from the text `sync_turn` is handed:
    without the corrections Hermes added to it while the turn ran."""
    return (user_content or "").split(REDIRECT_MARK, 1)[0]


def _turn_messages(messages: list[dict[str, Any]], user_content: str) -> list[dict[str, Any]]:
    """The messages of the turn that just ended: from its user message (the
    latest that carries the start of the text the turn started with) on. When
    no message carries it, from the latest user message; with no user
    message, all."""
    key = _started_with(user_content).strip()[:TURN_KEY_CHARS]
    latest_user = None
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") != "user":
            continue
        if latest_user is None:
            latest_user = i
        if key and key in privacy.message_text(messages[i].get("content"), role="user"):
            return messages[i:]
    return messages[latest_user:] if latest_user is not None else messages


def _call_key(message: dict[str, Any]) -> Optional[tuple]:
    """The call a message belongs to: a tool result's call id, or the ids of
    the calls a model reply makes. None for a message that names no call."""
    role = message.get("role")
    if role == "tool" and message.get("tool_call_id"):
        return ("tool", str(message["tool_call_id"]))
    if role == "assistant":
        ids = tuple(str(c.get("id")) for c in message.get("tool_calls") or () if isinstance(c, dict) and c.get("id"))
        if ids:
            return ("assistant", ids)
    return None


def _unwritten_from(turn: list[dict[str, Any]], written: list[dict[str, Any]]) -> int:
    """Where the messages of `turn` not yet written start, after the
    `written` ones (live_message). A compaction (context.py, `fit`) may have
    left some of those out of the history, never the latest call or anything
    after it: the turn is lined up on the furthest of its messages that a
    written one names a call of. Parallel calls' results are written as they
    finish but kept in the history in call order, so the last written result
    need not be its batch's last. With none found, the written ones are the
    turn's first."""
    keys = [_call_key(m) for m in written]
    named = {k for k in keys if k is not None}
    # Written after the last message that names a call: a plain reply.
    back = next((b for b, k in enumerate(reversed(keys)) if k is not None), None)
    if back is not None:
        for i in range(len(turn) - 1, -1, -1):
            if _call_key(turn[i]) in named:
                return i + 1 + back
    return len(written)


def _someone(name: Any) -> str:
    """`name` as a person a row can be credited to: "" for this machine's own
    user as Hermes names it ("uid:1000"), which names no one."""
    s = str(name or "")
    return "" if s.startswith(MACHINE_USER_PREFIXES) else s


def dependencies_missing() -> list[str]:
    """The local database's libraries this Python cannot import."""
    missing = []
    for module in ("infino", "pyarrow", "numpy", "onnxruntime", "tokenizers", "huggingface_hub"):
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    return missing


@dataclass
class _LiveTurn:
    """A session's running turn, its messages written as they happen
    (`live_message`): the first `seq` it took, the messages written, and each
    tool call's function by its id, which names a tool message's tool."""
    start: int
    messages: list[dict[str, Any]] = field(default_factory=list)
    called: dict[str, dict] = field(default_factory=dict)


# The provider live writes go to (live.py): the one this process initialized
# last, the agent's own (a one-shot run, a chat session). Hermes runs no
# provider for a subagent; its messages go through its parent's, under the
# subagent's own session.
_live_provider: Optional["InfinoMemoryProvider"] = None
# The profiles (home, what was said) whose key was said to reach too much
# (_warn_personal_reach): once per process, not on every turn.
_reach_warned: set[tuple[str, str]] = set()


def live_provider() -> Optional["InfinoMemoryProvider"]:
    return _live_provider


class InfinoMemoryProvider(MemoryProvider):
    def __init__(self) -> None:
        self._home: Optional[Path] = None
        self._settings: Optional[config.Settings] = None
        self._backend: Optional[backend.Backend] = None
        self._recaller: Optional[recall.Recaller] = None
        self._table_context: Optional[table_context.TableContext] = None
        self._checked_at = 0.0
        self._ready = threading.Event()        # the local tables exist: writes may go
        self._caught_up = threading.Event()    # the start's cloud (or model) work is done
        self._writes_enabled = False
        self._agent_context = PRIMARY_CONTEXT
        self._profile = ""
        self._platform = ""
        self._author = ""
        self._owner_names: tuple[str, ...] = ()
        self._session_id = ""
        # Whether another agent wrote the running turn (on_turn_start).
        self._turn_by_agent = False
        # Whether Hermes ended the session since its last turn started
        # (on_session_end): a shutdown that follows is the session's end; any
        # other shutdown is a soft release (shutdown). A turn's start, or a
        # switch to another session id, clears it; a turn's sync does not, since
        # Hermes may run the last one after the end (its queued sync drained by
        # shutdown_all).
        self._session_ended = False
        # session_id -> where the scheduled job its run belongs to was made (_job_origin).
        self._job_origins: dict[str, Optional[str]] = {}
        # session_id -> the next `seq` of its messages; a session this process
        # has not stored yet continues from what the local database holds.
        self._next_seq: dict[str, int] = {}
        # session_id -> its running turn, written as it happens (live_message).
        self._live_turns: dict[str, _LiveTurn] = {}
        self._live_lock = threading.Lock()
        self._writer: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_recall: Optional[RecallStatus] = None

    # -- identity and setup --------------------------------------------------

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def is_available(self) -> bool:
        return not dependencies_missing()

    def unavailable_reason(self) -> str:
        return "missing Python packages: " + ", ".join(dependencies_missing())

    def get_config_schema(self) -> list[dict[str, Any]]:
        return config.config_schema()

    def initialize(self, session_id: str, **kwargs) -> None:
        global _live_provider
        _live_provider = self
        home = kwargs.get("hermes_home")
        self._home = Path(home) if home else None
        self._bind(config.load(self._home))
        self._session_id = session_id
        self._profile = str(kwargs.get("agent_identity") or "")
        self._platform = str(kwargs.get("platform") or "")
        # Who this profile's turns and memories are from when a turn names nobody:
        # in the owner's own sessions, the configured name, then Hermes's user,
        # then the profile. A Desktop, TUI or editor session's user is this
        # machine's own ("uid:1000"), which names no one and is passed over, so
        # the owner's rows carry one name on every surface. On a gateway channel,
        # never the configured name: that is the profile's owner, and a channel
        # message is from whoever sent it.
        local = not self._gateway()
        assert self._settings is not None
        if not local:
            self._mark_gateway()
        else:
            self._warn_personal_reach()
        user = _someone(kwargs.get("user_id")) if local else kwargs.get("user_id")
        self._author = str((self._settings.author if local else "") or kwargs.get("user_name")
                           or user or (self._profile if local else ""))
        # Every name this machine's person writes rows under, now, after a
        # change of settings, or in an earlier version: the configured name,
        # Hermes's user, the profile (and the one in use, even when it is empty),
        # and this machine's own user, which the Desktop's rows were credited to
        # before. The personal memory of these is the owner's; a gateway
        # sender's is not.
        self._owner_names = tuple(dict.fromkeys([self._author, *(
            str(n) for n in (self._settings.author, kwargs.get("user_name"), kwargs.get("user_id"), self._profile,
                             self._this_machines_user() if local else "")
            if n)]))
        note_identity(session_id, self._author, self._profile)
        # Turns and built-in memory are captured in a person's own session only,
        # as Hermes asks of providers; the memory tools follow TOOL_WRITE_CONTEXTS.
        self._agent_context = str(kwargs.get("agent_context") or PRIMARY_CONTEXT)
        self._writes_enabled = self._agent_context == PRIMARY_CONTEXT
        self._note_writer(self._chat())
        spawn_context_thread(self._ensure_tables, name="infino-ensure-tables").start()
        # The Desktop and the TUI branch a session into a new agent, whose
        # provider starts here: what it carries on is as personal as its parent.
        # A row that cannot be read may say so: the session is personal.
        parent = self._branched_from(session_id) if self._writes_enabled and local else ""
        if parent is None:
            privacy.note_personal(session_id)
        elif parent:
            self._carry_on(parent, session_id)
        # What Hermes's background review wrote since this profile last ran.
        self._run_write(self._mirror_builtin, self._chat())

    @staticmethod
    def _this_machines_user() -> str:
        """This machine's own user as Hermes names it ("uid:1000"); "" when
        Hermes cannot say."""
        if _machine_user is None:
            return ""
        try:
            return str(_machine_user() or "")
        except Exception as e:  # a name never fails a start
            logger.info("infino: could not read this machine's user as Hermes names it: %s", e)
            return ""

    def _branched_from(self, session_id: str) -> Optional[str]:
        """The session Hermes's row for this one says it was branched from; ""
        for none, or when there is no store to read; None when the store is
        there but this session's row cannot be read, which may say it was."""
        path = (self._home or config.home()) / SESSIONS_DB
        if _acquire_sessions is None or _release_sessions is None or not path.exists():
            return ""
        try:
            db = _acquire_sessions(path)
        except Exception as e:
            logger.info("infino: could not open Hermes's session store (session %s kept personal): %s", session_id, e)
            return None
        try:
            row = db.get_session(session_id) or {}
        except Exception as e:
            logger.info("infino: could not read session %s's row (kept personal): %s", session_id, e)
            return None
        finally:
            with suppress(Exception):  # a store that will not let go never fails a start
                _release_sessions(db)
        settings = row.get("model_config")
        if isinstance(settings, str):
            try:
                settings = json.loads(settings)
            except ValueError as e:
                logger.info("infino: could not read session %s's settings (kept personal): %s", session_id, e)
                return None
        return str(settings.get(BRANCHED_FROM) or "") if isinstance(settings, dict) else ""

    def _mark_gateway(self) -> None:
        """Note that this profile answers a gateway, naming its platform: from
        now on its USER.md may be about anyone who wrote in
        (_shared_gateway_profile)."""
        self._mark(GATEWAY_MARK, self._platform)

    def _warn_personal_reach(self) -> None:
        """Say, loudly and once per process, that this profile answers others
        and its key reaches the owner's personal database (config.personal_reach):
        the key is within its agent's reach, so only a key that reaches less
        puts it right."""
        assert self._settings is not None
        reach = config.personal_reach(self._settings)
        if reach and (str(self._settings.home), reach) not in _reach_warned:
            _reach_warned.add((str(self._settings.home), reach))
            logger.error("infino: %s", reach)

    def _mark(self, mark_name: str, reason: str) -> None:
        """Add a reason to one of the marks beside the plugin's databases, once."""
        assert self._settings is not None
        mark = config.state_dir(self._settings.home) / mark_name
        try:
            config.make_private_dir(mark.parent)
            named = mark.read_text().split() if mark.exists() else []
            if reason not in named:
                with open(mark, "a") as f:
                    f.write(reason + "\n")
        except (OSError, ValueError) as e:  # unwritable, or a file that is not text: it still counts
            logger.info("infino: could not note %s (%s): %s", mark_name, reason, e)
        self._warn_personal_reach()

    def _bind(self, settings: config.Settings) -> None:
        self._settings = settings
        self._backend = backend.for_settings(settings)
        self._recaller = self._backend.recaller()
        self._table_context = self._backend.table_context()
        self._checked_at = time.monotonic()

    def _ensure_tables(self) -> None:
        """The local tables first - all a write waits for - then the rest
        (the cloud, or the local model), which can take a while."""
        b = self._backend
        assert b is not None
        try:
            b.ensure_local()
        except Exception as e:  # never raise into Hermes
            logger.warning("infino: could not prepare the local tables: %s", e)
        finally:
            self._ready.set()
        try:
            b.catch_up()
        except Exception as e:
            logger.warning("infino: could not catch up with the cloud: %s", e)
        finally:
            self._caught_up.set()

    def _refresh_settings(self) -> None:
        """Pick up a sign-in made since this process started (at most every
        SETTINGS_RECHECK_S): recall, writes and syncs move to the new backend."""
        if self._settings is None or time.monotonic() - self._checked_at < SETTINGS_RECHECK_S:
            return
        self._checked_at = time.monotonic()
        try:
            new = config.load(self._home)
        except Exception as e:
            logger.info("infino: could not re-read the settings: %s", e)
            return
        old = self._settings
        if (new.api_key, new.team_database, new.personal_database, new.url, new.personal_profile,
                new.personal_jobs) == (old.api_key, old.team_database, old.personal_database, old.url,
                                       old.personal_profile, old.personal_jobs):
            return
        logger.info("infino: the sign-in changed; using %s", new.team_database or "this machine alone")
        self._caught_up.clear()
        self._bind(new)
        spawn_context_thread(self._ensure_tables, name="infino-ensure-tables").start()

    def _gateway(self) -> bool:
        """Whether the session is anywhere but the owner's own surfaces
        (chats.OWNER_PLATFORMS): there, the turn itself says who wrote it."""
        return self._platform not in chats.OWNER_PLATFORMS

    def _chat(self) -> chats.Chat:
        """The running turn's chat (chats.current; call it on the turn's own
        thread), with the webhook routes the owner calls their own
        (INFINO_OWNER_ROUTES). Honored on a profile that is one person's only:
        on a shared one a route's events are anyone's business."""
        settings = self._settings
        owned = frozenset(settings.owner_routes) if settings and settings.personal_profile else frozenset()
        return chats.current(owned)

    def _multi_party(self) -> bool:
        """Whether several parties may share the running turn with no gateway
        chat to say so: a group for every personal decision, on a profile that
        is one person's too. They are a hosted Group Chat room or a turn another
        profile forwards (chats.MULTI_PARTY_PLATFORMS); a turn another agent
        wrote (on_turn_start), which Bot Mode and `hermes peer dm` run in the
        owner's own Bot Chat; and the run of a scheduled job made in a chat that
        is not one-to-one (_job_origin)."""
        return (self._platform in chats.MULTI_PARTY_PLATFORMS or self._turn_by_agent
                or self._job_origin() == ORIGIN_GROUP)

    def _owners_own(self) -> bool:
        """Whether the running turn is on one of the owner's own surfaces
        (chats.OWNER_PLATFORMS) as the owner's: not the run of a scheduled job
        made in a gateway chat, which answers that chat as the gateway would."""
        return not self._gateway() and self._job_origin() is None

    def _job_origin(self) -> Optional[str]:
        """Where the scheduled job a cron run belongs to was made, for the run
        answers it there (Hermes delivers its output back): None outside a cron
        run and for a job made at the owner's own surfaces (it has no gateway
        origin); ORIGIN_DM for a gateway's one-to-one chat; ORIGIN_GROUP for any
        other chat, for a job made in a turn that was not the owner's own
        though Hermes kept no origin for it, and for a job that cannot be read.
        Hermes keeps no chat type with a job made in a chat
        (tools/cronjob_job_args.py), so only a chat Hermes itself reads as
        one-to-one counts as one."""
        if self._platform != CRON_PLATFORM:
            return None
        if self._session_id not in self._job_origins:
            self._job_origins[self._session_id] = self._read_job_origin()
        return self._job_origins[self._session_id]

    def _read_job_origin(self) -> Optional[str]:
        """_job_origin, read from Hermes's job store. A run whose session id
        names a job only by a name several jobs share may be any of them
        (privacy.cron_job): the most guarded of their origins is the run's."""
        found = privacy.cron_job(self._session_id)
        origins = [self._origin_of(job_id) for job_id, _ in found] or [ORIGIN_GROUP]
        if ORIGIN_GROUP in origins:
            return ORIGIN_GROUP
        return ORIGIN_DM if ORIGIN_DM in origins else None

    def _origin_of(self, job_id: str) -> Optional[str]:
        """Where one scheduled job was made (_job_origin), from Hermes's job
        store; ORIGIN_GROUP for a job that cannot be read."""
        jobs = sys.modules.get(CRON_JOBS_MODULE)
        try:
            record = jobs.get_job(job_id) if jobs is not None else None
        except Exception as e:  # unreadable: the run is taken as a group's
            logger.info("infino: could not read scheduled job %s of session %s: %s", job_id, self._session_id, e)
            record = None
        if not isinstance(record, dict):
            return ORIGIN_GROUP
        origin = record.get("origin")
        if not origin:
            # Hermes keeps none for a job made at the owner's own surfaces, nor
            # for one made where nothing can be delivered back (an API server
            # session, a gateway's /background run, a Kanban worker): the cron
            # tool's hook noted those made in a turn not the owner's own
            # (traces.py). A job no hook noted - made before this version
            # noted any, or with `hermes cron` at the terminal - is the
            # owner's, as the jobs the owner makes at their own surfaces are.
            state = config.state_dir(self._settings.home if self._settings else None)
            return ORIGIN_GROUP if privacy.others_job(state, job_id) else None
        if not isinstance(origin, dict):
            return ORIGIN_GROUP
        if str(origin.get("platform") or "").lower() in chats.OWNER_PLATFORMS:
            return None
        chat_type = str(origin.get("chat_type") or "").lower()
        if chat_type == DM_ORIGIN_TYPE or (not chat_type and str(origin.get("chat_id") or "").startswith(
                DM_CHAT_ID_PREFIX)):
            return ORIGIN_DM
        return ORIGIN_GROUP

    @staticmethod
    def _sender() -> str:
        """Who wrote the turn running now, as the gateway names them."""
        return chats.session("HERMES_SESSION_USER_NAME") or chats.session("HERMES_SESSION_USER_ID")

    def _person(self) -> str:
        """Who the running turn is for: the gateway's sender, or this machine's person."""
        return self._sender() if self._gateway() else self._author

    def _owner(self) -> str:
        """The profile's owner, as a row names them when it is not the running
        turn's: the configured name, else the profile (Hermes names one for
        every session), else - in the owner's own sessions - this machine's
        person, so the owner's recall still finds it."""
        named = (self._settings.author if self._settings else "") or self._profile
        return named or ("" if self._gateway() else self._author)

    def _people(self) -> Optional[tuple[str, ...]]:
        """Whose personal memory the running turn may read or change.

        A personal database is one person's, this profile's owner's: nothing
        tells one person's rows from another's inside it. So the owner's own
        sessions read the owner's (the names the owner's rows are written
        under, which keeps out what an earlier version saved for a gateway's
        senders); a gateway, or the run of a job made in a gateway's one-to-one
        chat, reads all of it when the profile is one person's
        (INFINO_PERSONAL_PROFILE), and none of it when the profile is shared,
        where whoever writes in may be anyone; and none of it is read where
        several parties may share the turn (_multi_party)."""
        if self._multi_party():
            return ()
        if self._owners_own():
            return self._owner_names
        return None if self._settings and self._settings.personal_profile else ()

    def _keeps_personal(self, chat: chats.Chat) -> bool:
        """Whether the running turn may write the owner's personal memory (and
        publish the profile's skills): in the owner's own sessions; on a
        gateway, or in the run of a job made in a gateway's one-to-one chat,
        only when the profile is one person's, or Hermes says the sender may
        write the owner's memory (a group chat's channel-memory binding); never
        where several parties may share the turn (_multi_party)."""
        if self._multi_party():
            return False
        if self._owners_own():
            return True
        return bool((self._settings and self._settings.personal_profile) or (chat.group and chat.owner_writes))

    def _offers_personal_search(self) -> bool:
        """Whether this session may search the person's own database: a
        person's own session (never a scheduled job's or a subagent's run, whose
        rows may be the team's), on the owner's own surfaces or on a profile
        that is one person's, never where several parties may share the turn.
        A group chat is refused per call (handle_tool_call)."""
        if not self._settings or self._agent_context != PRIMARY_CONTEXT or self._multi_party():
            return False
        return self._owners_own() or self._settings.personal_profile

    def _shared_gateway_profile(self) -> bool:
        """Whether this profile answers a gateway's people without being one
        person's: Hermes's USER.md then holds entries about any of them."""
        if self._settings and self._settings.personal_profile:
            return False
        return self._gateway() or (config.state_dir(self._settings.home if self._settings else None)
                                   / GATEWAY_MARK).exists()

    def _user_file_is_owners(self) -> bool:
        """Whether Hermes's USER.md holds the owner's entries alone, as far as
        this machine knows: the profile is no shared gateway's, and no turn that
        was not the owner's has run on it or written the file (OTHERS_MARK)."""
        return not self._shared_gateway_profile() and not (
            config.state_dir(self._settings.home if self._settings else None) / OTHERS_MARK).exists()

    def _note_turn(self, chat: chats.Chat, by_agent: bool) -> None:
        """Note a turn before Hermes's background review can follow it (Hermes
        spawns the review once the turn's sync is under way): whose its writes
        are (_note_writer), and, for a turn that is not the owner's, that
        USER.md may now hold entries about others (OTHERS_MARK). A chat of no
        known type marks nothing: it may be the owner's own, and the entries
        written in it are noted as not the owner's instead. The review follows a
        person's own session only, so other runs mark nothing."""
        self._note_writer(chat)
        if not self._settings or not self._writes_enabled:
            return
        if chat.group and not chat.untyped:
            self._mark(OTHERS_MARK, GROUP_CHAT)
        if by_agent:
            self._mark(OTHERS_MARK, BY_AGENT)
        if self._platform in chats.MULTI_PARTY_PLATFORMS:
            self._mark(OTHERS_MARK, self._platform)

    def _note_writer(self, chat: chats.Chat) -> None:
        """Note whose the running turn's writes are (privacy.Writer), for the
        writes that follow from it with no provider told: the memory files
        Hermes's background review saves to under this session's id, and the
        jobs Hermes's cron tool makes (traces.py). A MEMORY.md entry is the
        group chat's the turn is in; a USER.md entry may be the owner's where
        the turn may write the owner's personal memory outside any group chat;
        a job is the owner's only from the owner's own turn. A subagent's are
        the session's that started it (privacy.writer_of)."""
        if not self._settings or self._agent_context == SUBAGENT_CONTEXT:
            return
        privacy.note_writer(self._session_id, privacy.Writer(
            chat=chat.key if chat.group else "",
            owners_entries=not chat.group and self._keeps_personal(chat),
            owners_jobs=self._owners_own() and not self._multi_party()))

    @staticmethod
    def _kept_for(written_in: Optional[frozenset[str]]) -> chats.Chat:
        """The chat a MEMORY.md entry found by the file comparison is kept for,
        from the group chats of the turns that wrote it (builtin.writers): that
        chat, recalled there alone; several together, which no chat's recall
        shows, as none shows chats.UNATTRIBUTED (a writer no one can tell); no
        chat when no group chat's turn wrote it, as the owner's own work
        knowledge is."""
        keys = sorted(k for k in written_in or () if k)
        if not keys:
            return chats.NO_CHAT
        return chats.Chat(key=CHATS_JOIN.join(keys), group=True, owner_writes=False)

    def _written_in(self, home: Path) -> Optional[dict[str, dict[str, dict]]]:
        """The note of writers of the memory files' entries, as kept
        (builtin.writer_notes); None when it cannot be read, which says
        nothing of who wrote any entry."""
        assert self._settings is not None
        try:
            return builtin.writer_notes(config.state_dir(self._settings.home), home)
        except OSError as e:
            logger.warning("infino: could not read who wrote the memory files' entries (the entries found now are "
                           "added next time): %s", e)
            return None

    def system_prompt_block(self) -> str:
        if not self._settings:
            return ""
        tools = instructions.prompt_block(self._settings.mcp_server, local=not self._settings.signed_in,
                                          embed_transcripts=self._settings.embed_transcripts)
        if self._gateway():
            person = " " + SYSTEM_PROMPT_GATEWAY
            if self._multi_party():
                person += " " + SYSTEM_PROMPT_NO_PERSONAL_GROUP
            elif not self._settings.personal_profile:
                person += " " + SYSTEM_PROMPT_NO_PERSONAL
        else:
            person = " " + SYSTEM_PROMPT_PERSON.format(author=self._author) if self._author else ""
        return SYSTEM_PROMPT + person + ("\n\n" + tools if tools else "")

    # -- recall --------------------------------------------------------------

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        """A turn starts, before its recall. Hermes names who wrote it, and a
        session may be written into by several (agent/memory_provider.py), so it
        is read per turn: a turn another agent wrote (`author_is_bot`: Bot
        Mode's message_agent, `hermes peer dm`, a Kanban dispatcher) is not the
        owner's, even in the owner's own Bot Chat, and reads, searches and
        writes no personal memory (_multi_party); the next turn the owner
        writes is the owner's again."""
        self._session_ended = False  # a turn starts: the session goes on
        self._turn_by_agent = bool(kwargs.get("author_is_bot"))
        self._note_turn(self._chat(), self._turn_by_agent)

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self._last_recall = None
        self._refresh_settings()
        if not self._recaller or not query.strip():
            return ""
        searched = self._table_context.start(query) if self._table_context else None
        block, count = self._recaller.recall(query, self._chat(), self._people())
        if count:
            self._last_recall = RecallStatus(provider_label="Infino", count=count)
        found = self._table_context.finish(searched) if self._table_context else ""
        return "\n\n".join(part for part in (found, block) if part)

    def recall_status(self) -> Optional[RecallStatus]:
        return self._last_recall

    # -- writes --------------------------------------------------------------

    def _run_write(self, fn, *args) -> None:
        """Run a write on a background thread, one at a time, in order."""
        if not self._writes_enabled or not self._settings:
            return

        def job():
            self._ready.wait(READY_WAIT_S)
            try:
                fn(*args)
            except Exception as e:
                logger.warning("infino: write failed: %s", e)

        with self._lock:
            prev = self._writer

            def chained():
                if prev is not None:
                    prev.join()
                job()

            self._writer = spawn_context_thread(chained, name="infino-write")
            self._writer.start()

    @staticmethod
    def _default_scope() -> str:
        """Memory is the team's unless it is about one person: team memory that
        waits for someone to say "team" stays empty."""
        return TEAM

    def _memory_row(self, content: str, scope: str, origin: str, chat: chats.Chat = chats.NO_CHAT,
                    author: str = "") -> dict:
        return {
            "content": _clip(content),
            "scope": scope,
            "author": author,
            "profile": self._profile,
            "session_id": self._session_id,
            "origin": origin,
            tables.CHAT: chat.key,
            "created_ms": _now_ms(),
        }

    def _append(self, table: str, rows: list[dict], personal: bool = False) -> None:
        assert self._backend is not None
        self._backend.append(table, rows, personal)

    def _forget(self, content: str, scope: Optional[str], chat: chats.Chat = chats.NO_CHAT,
                people: Optional[tuple[str, ...]] = None, about_prefix: str = "", everywhere: bool = False) -> int:
        assert self._backend is not None
        return self._backend.forget_memory(content, scope, chat.visible, people, about_prefix, everywhere)

    def _supersede(self, content: str, scope: Optional[str], chat: chats.Chat = chats.NO_CHAT,
                   people: Optional[tuple[str, ...]] = None, about_prefix: str = "", *,
                   superseded_by: str, replacement_chat: str) -> int:
        assert self._backend is not None
        return self._backend.supersede_memory(content, superseded_by, scope, chat.visible, people, about_prefix,
                                              replacement_chat)

    def _builtin_row(self, target: str, content: str, chat: chats.Chat) -> Optional[dict]:
        """The `memory` row of a built-in memory entry written in the running
        turn (Hermes's own memory tool); None when it is not kept.

        A group member's note is the chat's and the team's, credited to
        whoever said it: Hermes's channel memory keeps these out of the
        owner's files, and this keeps them out of the owner's personal memory
        too. A USER.md entry in a chat of no known type, which may be the
        owner's own one-to-one chat, is kept nowhere: never the team's as a
        member's. Otherwise USER.md is about this person: personal (kept on
        this machine when there is no personal database), and not kept at all
        where the turn may not write the owner's personal memory
        (`_keeps_personal`); MEMORY.md is what the agent learns about the
        work: the team's."""
        content = content.strip()
        if chat.group and not chat.owner_writes:
            if target == "user" and chat.untyped:
                return None
            sender = self._sender()
            about = ABOUT_PERSON.format(author=sender) if target == "user" and sender else ""
            return self._memory_row(about + content, TEAM, f"builtin:{target}", chat, sender)
        if target == "user" and not self._keeps_personal(chat):
            return None
        person = self._person()
        scope = PERSONAL if target == "user" else self._default_scope()
        about = ABOUT_PERSON.format(author=person) if target == "user" and person else ""
        return self._memory_row(about + content, scope, f"builtin:{target}", author=person)

    def _add_builtin(self, row: dict) -> None:
        """Keep a built-in memory row unless this machine keeps one like it
        (the file comparison may have added it first)."""
        assert self._backend is not None and self._settings is not None
        with builtin.lock(config.state_dir(self._settings.home)):
            if not self._backend.has_memory(row):
                self._append(tables.MEMORY, [row])

    def on_memory_write(self, action: str, target: str, content: str, metadata: Optional[dict] = None) -> None:
        assert self._settings is not None
        chat = self._chat()
        previous = (metadata or {}).get("previous_content")
        # The entry that replaces the previous one, as its row will hold it: the
        # superseded copy names it, so a recall of the old shows what took its place.
        row = self._builtin_row(target, content, chat) if action in ("add", "replace") and content else None
        call_id = str((metadata or {}).get("tool_call_id") or "")
        batch_added = builtin.consolidation_of(call_id) if action == "remove" else []
        if action in ("replace", "remove") and previous:
            # A replacement (a patch, as Hermes reports one) moves the old entry
            # to the history, naming what replaced it (backend.supersede_rows);
            # so does a removal of a batch that adds an entry carrying it (a
            # consolidation), naming the entries that carry it. Any other
            # removal is how the agent forgets, and deletes the entry, as
            # infino_forget does: a batch may forget one entry and add an
            # unrelated one in the same call.
            write = self._forget
            consolidated = builtin.carried_into(previous, batch_added)
            if action == "replace" and row is not None:
                write = functools.partial(self._supersede, superseded_by=str(row["content"]),
                                          replacement_chat=str(row.get(tables.CHAT) or ""))
            elif consolidated:
                added = [r for r in (self._builtin_row(target, _clip(scrub(e)), chat) for e in consolidated) if r]
                write = functools.partial(self._supersede,
                                          superseded_by=backend.REPLACED_JOIN.join(r["content"] for r in added),
                                          replacement_chat=str(added[0].get(tables.CHAT) or "") if added else "")
            if chat.group and not chat.owner_writes:
                # The entry may be about another member, who wrote it: any "About <name>: ".
                self._run_write(write, previous, TEAM, chat, None, ABOUT_ANYONE if target == "user" else "")
            elif target != "user" or self._keeps_personal(chat):
                person = self._person()
                about = ABOUT_PERSON.format(author=person) if target == "user" and person else ""
                scope = PERSONAL if target == "user" else self._default_scope()
                self._run_write(write, about + previous, scope, chats.NO_CHAT, self._people())
        if action in ("add", "replace") and content:
            if row is not None:
                self._run_write(self._add_builtin, row)
            if target == "user" and (row is None or row["scope"] != PERSONAL) and not chat.untyped:
                # USER.md now holds an entry that is not the owner's: the file
                # comparison must never take one of its entries for theirs. In a
                # chat of no known type, which may be the owner's own, the entry
                # alone is noted as not theirs (traces.py), not the whole file.
                self._mark(OTHERS_MARK, USER_FILE)
        if action == "replace" or batch_added:
            # This operation's earlier entry is kept (or deleted) now: the file
            # comparison of any process may delete the target's stale rows once
            # every one of the call's is (builtin.note_replacing).
            self._run_write(builtin.done_replacing, config.state_dir(self._settings.home), call_id)

    def _mirrored_row(self, target: str, entry: str, chat: chats.Chat) -> dict:
        """The `memory` row of an entry found by comparing a built-in memory
        file with the table. Nothing names who said it: Hermes's background
        review may have written it after a conversation, and a person may edit
        the file by hand. So it is credited to the profile's owner, never the
        running turn's sender. A USER.md entry is the owner's personal memory
        (taken only where the file is the owner's alone and no other turn wrote
        it: _mirror_builtin); a MEMORY.md entry is the team's, kept for `chat`,
        the group chat whose turn wrote it (_kept_for)."""
        owner = self._owner()
        if target == "user":
            about = ABOUT_PERSON.format(author=owner) if owner else ""
            return self._memory_row(about + entry, PERSONAL, f"builtin:{target}", author=owner)
        return self._memory_row(entry, self._default_scope(), f"builtin:{target}", chat, author=owner)

    def _mirror_builtin(self, chat: chats.Chat = chats.NO_CHAT, by_agent: bool = False) -> None:
        """Keep the `memory` table in step with Hermes's built-in memory
        files, whoever wrote them (builtin.py): an entry no row holds is added
        (_mirrored_row); a row whose entry left its file is deleted, here and
        in the cloud: a replacement reaches the history through
        `on_memory_write`, and what leaves the file otherwise is a person's
        removal (an approved one, a hand edit). `chat` and `by_agent` are the running turn's.

        Hermes's background review follows a turn and writes the files with no
        provider to tell; the tool hooks note who wrote each entry of a turn
        that was not the owner's own, before it is written (builtin.py). A
        MEMORY.md entry is kept for the group chat whose turn wrote it, if any
        (_kept_for), so no other chat recalls a group's notes. A USER.md entry
        is the owner's personal memory only where no such turn wrote it, the
        file is the owner's alone (_user_file_is_owners), and no turn that is
        not the owner's runs: once a shared gateway, a group chat, several
        parties or another agent have had a turn on the profile, its USER.md
        may be about any of them, and none of it is taken. An entry no note
        names is the owner's (a hand edit, the owner's own session). While the
        note cannot be read (another process holding it too long, a disk
        error), no entry is added - the next comparison adds them - and rows
        whose entry left its file are still deleted; a note that is damaged is
        begun again (builtin.writers). While a call of Hermes's memory tool
        that replaces entries is in flight in any process of the profile
        (builtin.note_replacing), the stale rows of the entries it replaces
        are left for the next comparison, so that call's provider still finds
        what it keeps."""
        assert self._backend is not None and self._settings is not None
        home = self._home or config.home()
        owners_turn = not chat.group and not by_agent and self._platform not in chats.MULTI_PARTY_PLATFORMS
        with builtin.lock(config.state_dir(self._settings.home)):
            notes = self._written_in(home)
            written = None if notes is None else builtin.chats_of(notes)
            try:
                in_flight: Optional[dict[str, list[str]]] = builtin.replacing(config.state_dir(self._settings.home))
            except Exception as e:  # unreadable now: no stale row is deleted this time
                logger.info("infino: could not read which memory replacements are in flight: %s", e)
                in_flight = None
            for target in builtin.FILES:
                if target == "user" and not (owners_turn and self._user_file_is_owners()):
                    continue
                raw = builtin.read_entries(home, target)
                if raw is None:  # missing or unreadable: says nothing
                    continue
                # Each entry as the table keeps it, with the group chats of the
                # turns not the owner's own that wrote it (None: no such turn).
                entries: dict[str, Optional[frozenset[str]]] = {}
                for e in raw:
                    noted = (written or {}).get(target, {}).get(e)
                    key = _clip(scrub(e))
                    if noted is None:
                        entries.setdefault(key, None)
                    else:
                        entries[key] = frozenset(noted) | (entries.get(key) or frozenset())
                missing, stale = builtin.compare(list(entries), self._backend.builtin_rows(target))
                if stale:
                    # A replacement of one of this file's entries runs in some
                    # process, whose provider has not kept the earlier entry yet:
                    # deleting its row now would leave it nothing to keep. Such a
                    # row (one holding a span the call names) is left for the next
                    # comparison; the other stale rows go now.
                    spans = None if in_flight is None else in_flight.get(target, [])
                    stale = [] if spans is None else [
                        (personal, r) for personal, r in stale
                        if not any(s in str(r.get("content") or "") for s in spans)]
                if written is None:  # who wrote them cannot be told now: added next time
                    missing = []
                for entry in missing:
                    if target == "user" and entries[entry] is not None:
                        continue  # written in a turn that was not the owner's own
                    row = self._mirrored_row(target, entry, self._kept_for(entries[entry]))
                    if not self._backend.has_memory(row):
                        self._append(tables.MEMORY, [row])
                if stale:
                    # An entry that left the file with nothing reporting what
                    # replaced it: an approved removal, a hand edit, a forget.
                    # Deleted, as a person removing it means.
                    self._backend.forget_rows(stale)
            if notes is not None:
                self._take_out_of_files(home, notes)

    def _take_out_of_files(self, home: Path, notes: dict[str, dict[str, dict]]) -> None:
        """Take out of Hermes's built-in memory files the entries a group
        chat's turn wrote, once a row keeps each for that chat: a MEMORY.md
        entry (_kept_for), and a USER.md entry about whoever said it there
        (`on_memory_write`). Hermes puts both files in the prompt of every
        session of the profile, in every chat, so an entry left there reaches
        the chats and the person it is not for; the row is what that chat
        recalls it from, and the entry's note of writers is dropped once it has
        left the file (builtin.mark_taken_out, builtin.drop_writers), so a later
        entry of the same text (the owner's own) is not taken for that chat's.
        An entry whose note changed since `notes` was read (a write in flight
        in another session) stays in the file for the next comparison.
        Nothing else leaves a file: an entry no turn noted (a hand edit, the
        owner's own session), one whose writer cannot be told
        (chats.UNATTRIBUTED: a note of writers damaged or begun again), one a
        turn outside any group chat wrote (the team's), one several group
        chats wrote (kept for them together, which no chat recalls), and one no row
        keeps for its chat (a member's fact Hermes's background review saved,
        or the owner's own in a group that lets them write it), whose only
        copy the file is. `notes` is builtin.writer_notes; call it holding
        builtin.lock."""
        assert self._backend is not None and self._settings is not None
        state_dir = config.state_dir(self._settings.home)
        written = builtin.chats_of(notes)
        wanted: dict[str, list[str]] = {}
        for target in builtin.FILES:
            noted = written.get(target) or {}
            for entry in builtin.read_entries(home, target) or ():
                chat_keys = frozenset(noted.get(entry) or ()) - {""}
                if len(chat_keys) != 1 or chats.UNATTRIBUTED in chat_keys:
                    continue  # no group chat's, no one's, or several chats' (recalled in none of them)
                kept = (self._backend.has_memory(self._mirrored_row(target, _clip(scrub(entry)), self._kept_for(chat_keys)))
                        if target == "memory" else self._backend.keeps_user_entry(_clip(scrub(entry)), chat_keys))
                if kept:
                    wanted.setdefault(target, []).append(entry)
        if not wanted:
            return
        try:
            wanted = builtin.mark_taken_out(state_dir, home, wanted, notes)
        except Exception as e:  # the next comparison tries again
            logger.warning("infino: could not mark the entries to take out of the built-in memory files: %s", e)
            return
        if not wanted:
            return
        try:
            removed = builtin.remove_from_files(wanted)
        except Exception as e:  # the next comparison tries again
            logger.warning("infino: could not take other chats' entries out of the built-in memory files: %s", e)
            return
        if removed:
            logger.info("infino: took %d entries that are not the owner's out of the built-in memory files", removed)
        # An owner's write of the same text that lands between the take-out and
        # this drop is noted by nothing (the owner's turns are not), so the
        # drop finds the entry held and keeps the group's marked note: the
        # next comparison takes the owner's entry out as the group's. The
        # window is two local file operations wide.
        try:
            builtin.drop_writers(state_dir, home)
        except Exception as e:  # marked: the next read of the notes drops it (builtin.writer_notes)
            logger.warning("infino: could not drop the notes of the entries taken out of the memory files: %s", e)

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
        messages: Optional[list[dict[str, Any]]] = None,
        turn_author: Optional[dict[str, Any]] = None,
    ) -> None:
        if not self._writes_enabled or not self._settings:
            return
        self._refresh_settings()
        chat = self._chat()
        by_agent = bool((turn_author or {}).get("is_bot"))
        self._note_turn(chat, by_agent)
        session = session_id or self._session_id
        named = (turn_author or {}).get("name")
        if not self._gateway():
            # A turn here names at most this machine's own user ("uid:1000"),
            # which names no one: the configured name, then this machine's person.
            author = named or self._settings.author or _someone((turn_author or {}).get("id")) or self._author
            note_identity(session, author, self._profile)
        else:
            # A channel message is from whoever the gateway says sent it; with
            # nobody named the turn is kept unattributed, never put on the owner.
            author = named or (turn_author or {}).get("id") or ""
        if messages:
            new = _turn_messages(messages, user_content)
        else:
            new = [{"role": "user", "content": user_content}, {"role": "assistant", "content": assistant_content}]
        with self._live_lock:
            live = self._live_turns.pop(session, None)
        if live is not None and live.messages:
            # The turn's first messages went as they happened (live_message),
            # in its order: write the ones after them, numbered on from them.
            new = new[_unwritten_from(new, live.messages):]
            start = live.start + len(live.messages)
        else:
            start = self._next_seq[session] if session in self._next_seq else self._stored_next_seq(session)
        self._next_seq[session] = start + len(new)
        # The turn's id, as Hermes announced it when the turn started (traces.py).
        turn = turn_id_for(session, _started_with(user_content))
        # A tool message names its call, not always its tool: the call's tool is
        # on the assistant message that made it.
        called = {str(c.get("id")): c.get("function") or {}
                  for m in (messages or new) for c in (m.get("tool_calls") or [])}
        rows = [self._conversation_row(session, turn, start + i, m, author, called)
                for i, m in enumerate(new) if m.get("role") in ("user", "assistant", "tool")]
        rows = [r for r in rows if r["content"] or r["tool_name"]]
        if rows:
            # Decided from the whole session: a personal job's output delivered
            # into the chat comes before the turn that answers it.
            self._ready.wait(READY_WAIT_S)
            personal = self._backend.transcript_personal(session, messages or new)
            self._run_write(self._append, tables.CONVERSATIONS, rows, personal)
        # What Hermes's background review wrote after the last turn.
        self._run_write(self._mirror_builtin, chat, by_agent)

    def live_message(self, session: str, turn: str, message: dict[str, Any]) -> None:
        """One message of a running turn (its prompt, a model reply, a tool's
        result), written to `conversations` as it happens rather than when the
        turn ends: the agent's work in progress is then in Infino, where another
        agent reads it, and a subagent it starts (live.py). `sync_turn` writes
        only the messages after these. Not in a gateway, which serves several
        people's sessions from one process and writes each turn whole."""
        if not self._writes_enabled or not self._settings or not session or self._gateway():
            return
        with self._live_lock:
            live = self._live_turns.get(session)
            if live is None or (message.get("role") == "user" and live.messages):
                start = self._next_seq[session] if session in self._next_seq else self._stored_next_seq(session)
                live = self._live_turns[session] = _LiveTurn(start=start)
            seq = live.start + len(live.messages)
            live.messages.append(message)
            for c in message.get("tool_calls") or []:
                live.called[str(c.get("id"))] = c.get("function") or {}
            self._next_seq[session] = seq + 1
            called, so_far = dict(live.called), list(live.messages)
        author = (self._settings.author or self._author) if message.get("role") == "user" else ""
        row = self._conversation_row(session, turn, seq, message, author, called)
        if not (row["content"] or row["tool_name"]):
            return
        assert self._backend is not None
        personal = self._backend.transcript_personal(session, so_far)
        self._run_write(self._append, tables.CONVERSATIONS, [row], personal)

    def push_now(self) -> None:
        """Send what this process has written to the cloud now, after the
        writes still running: a subagent about to start reads its parent's
        session there."""
        if self._backend is not None:
            self._run_write(self._backend.schedule_sync, 0.0)

    def _stored_next_seq(self, session: str) -> int:
        """The next `seq` of a session this process has not stored yet: one
        past the highest this machine kept for it, in the team's tables or
        the person's own (0 for a new session)."""
        assert self._backend is not None
        self._ready.wait(READY_WAIT_S)
        top = None
        for store in (self._backend.local, self._backend.personal):
            try:
                found = store.query_sql(f"SELECT max(seq) AS top FROM {tables.CONVERSATIONS} "
                                        f"WHERE session_id = {tables.sql_string(session)}")
            except Exception as e:  # unreadable: count from what the other holds, or the start
                logger.warning("infino: could not read session %s's stored messages: %s", session, e)
                continue
            if found and found[0]["top"] is not None:
                highest = int(found[0]["top"])
                top = highest if top is None else max(top, highest)
        return 0 if top is None else top + 1

    def _conversation_row(self, session: str, turn: str, seq: int, m: dict, author: str,
                          called: dict[str, dict]) -> dict:
        cells = conversation_cells(m, called)
        role = cells["role"]
        return {
            "session_id": session,
            "turn_id": turn,
            "seq": seq,
            **cells,
            "author": author if role == "user" else "",
            "profile": self._profile,
            "platform": self._platform,
            "created_ms": _now_ms(),
        }

    # -- tools ---------------------------------------------------------------

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        scope = {"type": "string", "enum": [TEAM, PERSONAL],
                 "description": "team (the default: work knowledge) or personal (about one person)"}
        # Hermes routes a provider's tools by the schemas it gives when the
        # provider is added, before `initialize`, and shows the model the ones it
        # gives after. So the personal search is always routed, and shown only
        # where it is offered; a call from anywhere else is refused (_personal_search).
        shown = self._settings is None or self._offers_personal_search()
        personal_search = [{
            "name": PERSONAL_SEARCH_TOOL,
            "description": "Search your own personal data, which the Infino tools do not: your personal memory, "
                           "and the conversations and traces of your personal work (personal scheduled jobs, the "
                           "chats their output went to, a personal profile). Keyword search, best rows first, "
                           "with when each was written. Once you use it, this session's conversation and traces "
                           "are kept personal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "the words to search for"},
                    "table": {"type": "string", "enum": list(tables.PERSONAL),
                              "description": f"which of your tables to search (default {tables.CONVERSATIONS})"},
                    "k": {"type": "integer", "description": f"rows to return (default {PERSONAL_SEARCH_K}, "
                                                            f"at most {MAX_PERSONAL_SEARCH_K})"},
                },
                "required": ["query"],
            },
        }] if shown else []
        return [
            {
                "name": "infino_remember",
                "description": "Save a memory to Infino. It is the team's unless it is about one person: "
                               "decisions, conventions, fixes, owners and how things work are team memory; "
                               "a person's preferences, credentials, schedule or private matters take scope "
                               "'personal'. Teammates read it as written: name people, never 'the user', 'I' or 'me'. "
                               "Not for what you saved with the memory tool: that is kept in Infino by itself.",
                "parameters": {
                    "type": "object",
                    "properties": {"content": {"type": "string"}, "scope": scope},
                    "required": ["content"],
                },
            },
            {
                "name": "infino_forget",
                "description": "Delete a memory from Infino for good by its exact text (as recalled), "
                               "whichever teammate's agent saved it, its superseded copies included. Only when "
                               "someone asks for it to be forgotten: a change you make with the memory tool "
                               "reaches Infino by itself and needs no forget.",
                "parameters": {
                    "type": "object",
                    "properties": {"content": {"type": "string"}, "scope": scope},
                    "required": ["content"],
                },
            },
            {
                "name": "infino_publish_skill",
                "description": "Share one of your skills with the team: every profile on the team loads it as "
                               "infino:<name> from its next session.",
                "parameters": {
                    "type": "object",
                    "properties": {"name": {"type": "string", "description": "the skill's name, as skills_list shows it"}},
                    "required": ["name"],
                },
            },
        ] + personal_search

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        if not self._settings:
            return json.dumps({"ok": False, "error": "not configured"})
        if self._agent_context not in TOOL_WRITE_CONTEXTS:
            return json.dumps({"ok": False, "error": f"Infino's memory tools do not write from a Hermes "
                                                     f"'{self._agent_context}' run; they write from a session, "
                                                     "a subagent or a cron job"})
        try:
            chat = self._chat()  # read here, on the turn's thread
            if tool_name in ("infino_remember", "infino_forget"):
                asked = _scope(args.get("scope"))
                if asked is None:
                    return json.dumps({"ok": False, "error": f"scope must be '{TEAM}' or '{PERSONAL}', "
                                                             f"not {args.get('scope')!r}"})
            self._ready.wait(READY_WAIT_S)
            if tool_name == "infino_remember":
                content = str(args["content"])
                if chat.group and asked == PERSONAL and chat.refuses_personal:
                    # No members share the chat to keep it for: it may be the
                    # owner's own, or a stranger's content. Never the team's.
                    return json.dumps({"ok": False, "error": NO_PERSONAL_IN_GROUP})
                if chat.group:
                    # In a group chat a memory is the chat's, whatever scope was asked for.
                    sender = self._sender()
                    self._append(tables.MEMORY, [self._memory_row(content, TEAM, "remember", chat,
                                                                  self._author if chat.owner_writes else sender)])
                    return json.dumps({"ok": True, "scope": "this chat", "note": GROUP_SAVE_NOTE})
                scope = asked or self._default_scope()
                if scope == PERSONAL and not self._keeps_personal(chat):
                    return json.dumps({"ok": False,
                                       "error": NO_PERSONAL_IN_GROUP if self._multi_party() else NO_PERSONAL_HERE})
                self._append(tables.MEMORY, [self._memory_row(content, scope, "remember", author=self._person())])
                return json.dumps({"ok": True, "scope": scope})
            if tool_name == "infino_forget":
                # Every machine's copy: a memory recalled from a teammate's is forgotten too.
                scope = None if chat.group else (asked or None)
                text = str(args["content"])
                matched = self._forget(text, scope, chat, self._people(), "", everywhere=True)
                # Out of Hermes's own files too, or the next comparison finds the
                # entry again: each file only where its rows are in the scope
                # asked for (MEMORY.md's are the default scope's, USER.md's
                # personal), and the owner's own file only where this turn may
                # write the owner's personal memory (never a shared profile's
                # gateway sender). Text is matched whole; USER.md's also without
                # the "About <name>: " its rows carry for this profile's people.
                wanted: dict[str, list[str]] = {}
                if scope is None or scope == self._default_scope():
                    wanted["memory"] = [text]
                if not chat.group and scope in (None, PERSONAL) and self._keeps_personal(chat):
                    # Every name this profile's USER.md rows were written under,
                    # earlier ones included, and the running turn's person.
                    names = tuple(dict.fromkeys(n for n in (self._person(), self._owner(), *self._owner_names)
                                                if n))
                    wanted["user"] = _user_entry_forms(text, names)
                in_files = builtin.remove_from_files(wanted)
                return json.dumps({"ok": True, "scope": scope or "any", "matched": matched + in_files})
            if tool_name == "infino_publish_skill":
                if (chat.group and not chat.owner_writes) or not self._keeps_personal(chat):
                    # Every profile on the team loads a published skill: publishing is
                    # the profile owner's, by the rule that says where the owner's own
                    # memory is written, and never a group chat member's.
                    return json.dumps({"ok": False, "error": NO_PUBLISH_HERE})
                name = str(args["name"])
                path = skills.find_local_skill(name, self._settings.home)
                if path is None:
                    return json.dumps({"ok": False, "error": f"no skill named {name} in this profile"})
                # Scrubbed of secrets as everything else leaving this machine is.
                text = scrub(path.read_text())
                if len(text) > skills.MAX_SKILL_CHARS:
                    return json.dumps({"ok": False, "error": f"{name}'s SKILL.md is {len(text)} characters; "
                                                             f"the most a team skill may be is {skills.MAX_SKILL_CHARS}"})
                self._append(tables.SKILLS, [skills.skill_row(name, text, self._person(), self._profile)])
                return json.dumps({"ok": True, "published": name})
            if tool_name == PERSONAL_SEARCH_TOOL:
                return self._personal_search(args, chat)
        except Exception as e:  # a tool reports its failure; it never raises into Hermes
            return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"})
        return json.dumps({"ok": False, "error": f"unknown tool {tool_name}"})

    def _personal_search(self, args: dict[str, Any], chat: chats.Chat) -> str:
        """`infino_personal_search`: the best rows of one of the person's own
        tables. Refused where the turn is not the owner's own; a session that
        searches is personal from then on, so nothing it read is written to
        the team's tables."""
        assert self._backend is not None
        if not self._offers_personal_search() or chat.group:
            return json.dumps({"ok": False, "error": NO_PERSONAL_SEARCH_HERE})
        query = str(args.get("query") or "").strip()
        if not query:
            return json.dumps({"ok": False, "error": "query is empty: give the words to search for"})
        table = str(args.get("table") or tables.CONVERSATIONS)
        if table not in tables.PERSONAL:
            return json.dumps({"ok": False, "error": f"table must be one of {', '.join(tables.PERSONAL)}, "
                                                     f"not {table!r}"})
        asked_k = args.get("k")
        k = PERSONAL_SEARCH_K if asked_k is None or asked_k == "" else int(asked_k)
        k = max(1, min(k, MAX_PERSONAL_SEARCH_K))
        # Before the search, so a search that fails partway still keeps the session personal.
        privacy.note_personal(self._session_id)
        rows = self._backend.search_personal(table, query, k)
        people = self._people()
        if table == tables.MEMORY and people is not None:
            # As recall shows it: the owner's own, not what an earlier version
            # kept for a gateway's senders.
            rows = [r for r in rows if r.get("author") in people]
        return json.dumps({"ok": True, "table": table, "rows": [
            {c: (v[:PERSONAL_RESULT_CELL_CHARS] if isinstance(v, str) else v)
             for c, v in r.items() if v not in (None, "")} for r in rows]}, default=str)

    # -- lifecycle -----------------------------------------------------------

    def _drain(self) -> None:
        with self._lock:
            writer = self._writer
        if writer is not None:
            writer.join(timeout=READY_WAIT_S)

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        """Hermes calls this inline (at compaction, /new, a gateway's cache
        eviction) as well as at a session's end: it only starts a sync.
        `shutdown`, when it follows where the process may end right after,
        waits for the rows to go."""
        self._session_ended = True
        if self._backend is not None:
            self._backend.schedule_sync()

    def on_session_switch(self, new_session_id: str, *, parent_session_id: str = "", reset: bool = False,
                          **kwargs) -> None:
        """Hermes moved the agent to another session id. Writes carry the
        session they were made in; nothing to wait for. A new session's trace
        rows are this profile's person's, as its first session's were. A
        session that carries its parent's history on (`/branch`, compaction
        into a new session) holds whatever the parent read, so it is as
        personal as the parent; `/resume` and `/new` (a reset) carry nothing
        of the session left, which Hermes names as their parent too."""
        previous, self._session_id = self._session_id, new_session_id
        self._session_ended = False  # the session goes on, under this id
        if new_session_id == previous:  # compacted in place, or /undo: the same session
            return
        note_identity(new_session_id, self._author, self._profile)
        carried_on = not reset and kwargs.get("reason") != RESUME_REASON
        if parent_session_id and parent_session_id != new_session_id and carried_on:
            self._carry_on(parent_session_id, new_session_id)

    def _carry_on(self, parent: str, child: str) -> None:
        """A session that carries another's history on is as personal as that
        one; a standing that cannot be read counts as personal
        (Backend.transcript_personal)."""
        if self._backend is None:
            return
        self._ready.wait(READY_WAIT_S)
        if self._backend.transcript_personal(parent):
            privacy.note_personal(child)

    def shutdown(self) -> None:
        """Hermes shuts the provider down after a session's end (on_session_end:
        a CLI's exit, a one-shot run's end, a gateway's stop or a session's
        expiry there, a gateway's cache eviction, a scheduled job's cleanup)
        and at a soft release (a CLI agent rebuilt for /reasoning or a route
        change, an api_server session closed or let go), with nothing to tell
        them apart but that order and the thread it runs on. Each writes what
        this process still holds to the local database, and waits for the rows
        to reach the cloud (bounded: Backend.flush) only on a thread the
        process waits for, where it may end right after:

        - the main thread, after a session's end: a CLI's exit, and a one-shot
          run's, which exits through os._exit, so no background sync is left
          to run;
        - Hermes's own worker threads: a gateway's stop ends its cached agents
          and api_server sessions on them, then exits through os._exit too; a
          session's expiry and a gateway /new run there as well, bounded by
          Hermes.

        Hermes runs the teardowns it does not wait for on daemon threads (a
        cache eviction, under memory pressure too; an idle api_server session;
        a scheduled job's cleanup), and those, like a soft release on the main
        thread (the person's next message waits on it), never wait: their rows
        go with the background sync, or as the process exits
        (backend.flush_at_exit)."""
        # Trace rows a fork of a session (Hermes's background review, /btw)
        # added after the session's last turn ended have no turn end to wait for.
        if self._settings is not None:
            write_buffered(self._settings.home)
        self._drain()
        if self._backend is None:
            return
        here = threading.current_thread()
        if not here.daemon and (self._session_ended or here is not threading.main_thread()):
            self._backend.flush()
        else:
            self._backend.schedule_sync()

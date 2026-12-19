"""The Infino MCP server's instructions, for Hermes's system prompt.

The Infino MCP server says how to use its tools - which one for which
question, the tables it reads, the SQL dialect - in the `instructions` of
its handshake, as the MCP spec places them, and Claude Code puts them in
front of the model. Hermes's MCP client keeps the handshake result but
reads only its capabilities, so without this the model gets the bare tool
list. The text is taken from Hermes's own connection to the server, never
restated here, so it is always the running server's.

One note is the plugin's own (`note`), in each mode: the server writes its
text from the tables' columns and cards, and what it cannot know from them
is how this plugin lays out the others.
"""

from __future__ import annotations

import logging

from . import tables


class _Hermes1Client:
    """Hermes 1.0's MCP client, the `tools.mcp` package, as the module this
    file reads: its live connections are `models._store.servers`, read when
    asked, since connections come and go."""

    def __init__(self, models):
        self._models = models

    @property
    def _servers(self):
        return self._models._store.servers


try:  # Hermes 1.0 and later: one package, whose models keep the live connections and resolve their keys.
    # Its tools.mcp_tool still imports, but that module's `_servers` is an empty
    # dict the client no longer fills, so the package is tried first.
    from tools.mcp import models as _mcp_models
except ImportError:
    _mcp_models = None
if _mcp_models is not None and hasattr(_mcp_models, "_store"):
    _mcp_tool = _Hermes1Client(_mcp_models)
    _mcp_scope = _mcp_models
else:
    try:  # an earlier Hermes: its live connections (`_servers`), and how it keys them
        from tools import mcp_tool as _mcp_tool
    except ImportError:  # pragma: no cover - only outside a Hermes install
        _mcp_tool = None
    try:
        from tools import mcp_tool_scope as _mcp_scope
    except ImportError:  # an older Hermes keys connections by name alone
        _mcp_scope = None

logger = logging.getLogger(__name__)

# The heading the instructions go under in the system prompt.
HEADING = "## Infino tools"
# The plugin's note, added after the server's text: what the server, which
# writes its text from the tables' columns and cards, cannot say of how this
# plugin lays out its own.
#
# - Which tables have vectors. On this machine only `memory`, through the
#   vectors beside it (local.VECTORS); in the cloud, the plugin's tables made
#   with an embedding column (tables.ensure_all), and any other table of the
#   team database that has one, as its description shows: the note names no
#   other table as without vectors. On any other table a hybrid search
#   ranks by keyword alone and says so in its result, so the model is told
#   where a search by meaning is one.
# - What the two text columns of conversations hold, and that a search or
#   count names the one it means: the server picks a column by its name.
# - What a search hit carries: the searched column and _id, unless the call
#   names `columns`, so the model is told which to name for a message's context.
# - How conversations and traces join (session_id, turn_id), which the
#   service's join keys may not list yet.
# - Not to cite a row by its id: the server's own rule names the table's key
#   and _id, and the model still cited row_id.
# - The statement that reads a whole session back, with its tool calls and
#   their arguments. The server's read of a session, where it is listed, joins
#   only the full-text columns, so a call's arguments (tool_args) come back
#   blank there; the note sends a session's read to infino_sql, without
#   naming the other tool.
LOCAL_VECTORS_NOTE = (
    "On this machine, not signed in: only memory has vectors, so only table \"memory\" is searched by meaning "
    "(infino_hybrid_search or infino_semantic_search)."
)
CLOUD_VECTORS_NOTE = (
    "Signed in: of this plugin's tables, memory, memory_history and skills have vectors where the account has "
    "embeddings; {transcripts}. Any other table of the database, such as a team's own mail, tickets or documents, "
    "has them where infino_describe_table shows a vector column. A table with vectors is searched by meaning "
    "(infino_hybrid_search or infino_semantic_search, naming the table)."
)
TRANSCRIPTS_EMBEDDED = ("conversations and traces have them too if they were made with INFINO_EMBED_TRANSCRIPTS on, "
                        "as it is now")
TRANSCRIPTS_KEYWORD_ONLY = "conversations and traces have none (INFINO_EMBED_TRANSCRIPTS is off)"
TABLES_NOTE = (
    "On a table without vectors infino_hybrid_search ranks by keyword alone, and its result says so (`ranking`).\n"
    "In conversations, `content` is what a person or the agent said and `tool_result` what a tool returned. "
    "infino_find looks in both. A keyword search or count of conversations names its column: `content` for what was "
    "said, \"tool_result\" for tool output. The other tables' text columns: `content` in memory and memory_history, "
    "`name` (the model or the tool) and `result` in traces, `description` and `content` in skills; name the one "
    "you mean.\n"
    "A search returns the column it searched and _id alone unless it names `columns`: in conversations add "
    "session_id, turn_id, role, author and created_ms to see whose message a hit is and when.\n"
    "conversations and traces join on session_id and turn_id; infino_join_keys may list no join between them.\n"
    "In an answer, name no row by row_id or _id: say what the row holds, who said it and when.\n"
    "Read a whole session with this one infino_sql statement, which gives it in order with every tool call and "
    "its arguments: "
    + tables.session_sql("'<session id>'")
)


def note(local: bool, embed_transcripts: bool = False) -> str:
    """The plugin's note for this install: not signed in (`local`), or signed
    in with the cloud's conversations and traces embedded or not."""
    if local:
        return f"{LOCAL_VECTORS_NOTE} {TABLES_NOTE}"
    vectors = CLOUD_VECTORS_NOTE.format(transcripts=TRANSCRIPTS_EMBEDDED if embed_transcripts
                                        else TRANSCRIPTS_KEYWORD_ONLY)
    return f"{vectors} {TABLES_NOTE}"


def _live_connections() -> dict:
    """Hermes's live MCP connections, by key.

    Up to 0.23 its MCP client module keeps them as `_servers`. From 1.0 the
    name the plugin imports (`tools.mcp_tool`, kept by Hermes's compat map)
    is the connection module, which keeps them in the client's runtime store,
    `_store.servers`. A client with neither is one this plugin does not know:
    said loudly, since without the connection the model gets no instructions."""
    servers = getattr(_mcp_tool, "_servers", None)
    if servers is None:
        servers = getattr(getattr(_mcp_tool, "_store", None), "servers", None)
    if servers is None:
        logger.warning("infino: Hermes's MCP client (%s) keeps its connections in neither `_servers` nor "
                       "`_store.servers`; the Infino tools' instructions cannot be read for the system prompt",
                       getattr(_mcp_tool, "__name__", _mcp_tool))
        return {}
    return servers


def _connection(server_name: str):
    """Hermes's live connection to the named server, or None.

    Under a profile scope (a gateway turn) Hermes keys a connection by
    (scope, name), not by name, so the key comes from Hermes's own resolver.
    When that misses (a prompt built outside the scope), the one connection
    of that name is used; with several, one per profile, none is guessed."""
    servers = _live_connections()
    key = server_name
    if _mcp_scope is not None:
        try:
            key = _mcp_scope._resolve_server_key(server_name)
        except Exception:  # a Hermes whose resolver differs: fall back to the name
            key = server_name
    if key in servers:
        return servers[key]
    named = [s for k, s in list(servers.items()) if (k[1] if isinstance(k, tuple) else k) == server_name]
    return named[0] if len(named) == 1 else None


def server_instructions(server_name: str) -> str:
    """The instructions the named MCP server sent on connecting; empty when
    Hermes has no live connection to it (not configured, not started yet,
    or failed)."""
    if _mcp_tool is None:
        logger.warning("infino: Hermes's MCP client was not found (neither tools.mcp_tool nor tools.mcp.models), "
                       "so the Infino tools' instructions are not in the system prompt")
        return ""
    server = _connection(server_name)
    result = getattr(server, "initialize_result", None)
    text = getattr(result, "instructions", None)
    return text.strip() if isinstance(text, str) else ""


def prompt_block(server_name: str, local: bool = False, embed_transcripts: bool = False) -> str:
    """The server's instructions under their heading, then the plugin's `note`."""
    text = server_instructions(server_name)
    if not text:
        logger.info("infino: no instructions from MCP server %r (is it under mcp_servers and connected?)", server_name)
        return ""
    return f"{HEADING}\n{text}\n{note(local, embed_transcripts)}"

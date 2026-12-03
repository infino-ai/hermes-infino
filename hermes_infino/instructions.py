"""The Infino MCP server's instructions, for Hermes's system prompt.

The Infino MCP server says how to use its tools - which one for which
question, the tables it reads, the SQL dialect - in the `instructions` of
its handshake, as the MCP spec places them, and Claude Code puts them in
front of the model. Hermes's MCP client keeps the handshake result but
reads only its capabilities, so without this the model gets the bare tool
list. The text is taken from Hermes's own connection to the server, never
restated here, so it is always the running server's.

One note is the plugin's own (`note`), in each mode: the server writes its
text from the one table it is set to, and what it cannot know from that table
is how this plugin lays out the others.
"""

from __future__ import annotations

import logging

from . import tables

try:  # Hermes's MCP client: its live connections (`_servers`), and how it keys them.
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
# The plugin's note, added after the server's text. Three things the server
# does not say, or says differently from one install to the next:
#
# - Which column a keyword search, token match or count reads when a call
#   names none. The server picks it: `content` on this machine and on an
#   account without Infino Cloud's agent tools, the column the table's card
#   names as its prose on an account with them (`tool_result`, measured, for
#   conversations). So the model is told to name the column, always.
# - Which tables have vectors. On this machine only `memory`, through the
#   vectors beside it (local.VECTORS); the server describes its tools from the
#   table it is set to, conversations, and nothing it says names `memory`. In
#   the cloud, the tables made with an embedding column (tables.ensure_all).
#   A search by meaning on a table without vectors is refused, never run as a
#   keyword search.
# - How a whole session is read back. Signed in, infino_read is offered and
#   reads none of these tables (none holds documents).
COLUMNS_NOTE = (
    "Text columns, by table: conversations has `content` (what a person or the agent said) and `tool_result` (what "
    "a tool returned); memory and memory_history have `content`; traces has `name` (the model or the tool) and "
    "`result`; skills has `description` and `content`. infino_keyword_search, infino_token_match and infino_count "
    "read one column of one table, and which one they read when a call names none differs between installs: "
    "always pass `table` and `column`. A count over a conversation reads column \"content\" (what was said) "
    "unless tool output is asked for (column \"tool_result\"), and the answer says which column it counted."
)
LOCAL_VECTORS_NOTE = (
    "On this machine, not signed in: only memory has vectors. Search memories by meaning with "
    "infino_hybrid_search or infino_semantic_search and table \"memory\". No other table has vectors, and with no "
    "table infino_hybrid_search runs on conversations and is refused: search the others with "
    "infino_keyword_search. infino_find looks in both text columns of conversations."
)
CLOUD_VECTORS_NOTE = (
    "Signed in: memory, memory_history and skills have vectors where the account has embeddings; {transcripts}. "
    "Search a table that has vectors by meaning with infino_hybrid_search or infino_semantic_search, naming the "
    "table. On a table without vectors (the search answers \"no vector column\") use infino_keyword_search, not "
    "semantic or hybrid search."
)
TRANSCRIPTS_EMBEDDED = ("conversations and traces have them too if they were made with INFINO_EMBED_TRANSCRIPTS on, "
                        "as it is now")
TRANSCRIPTS_KEYWORD_ONLY = "conversations and traces have none (INFINO_EMBED_TRANSCRIPTS is off)"
SESSION_NOTE = "A whole session, in order, is one infino_sql statement: " + tables.session_sql("'<session id>'")
NO_READ_NOTE = " (not infino_read, which reads none of these tables)."


def note(local: bool, embed_transcripts: bool = False) -> str:
    """The plugin's note for this install: not signed in (`local`), or signed
    in with the cloud's conversations and traces embedded or not."""
    if local:
        return f"{LOCAL_VECTORS_NOTE}\n{COLUMNS_NOTE}\n{SESSION_NOTE}."
    vectors = CLOUD_VECTORS_NOTE.format(transcripts=TRANSCRIPTS_EMBEDDED if embed_transcripts
                                        else TRANSCRIPTS_KEYWORD_ONLY)
    return f"{vectors}\n{COLUMNS_NOTE}\n{SESSION_NOTE}{NO_READ_NOTE}"


def _connection(server_name: str):
    """Hermes's live connection to the named server, or None.

    Under a profile scope (a gateway turn) Hermes keys a connection by
    (scope, name), not by name, so the key comes from Hermes's own resolver.
    When that misses (a prompt built outside the scope), the one connection
    of that name is used; with several, one per profile, none is guessed."""
    servers = getattr(_mcp_tool, "_servers", {})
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

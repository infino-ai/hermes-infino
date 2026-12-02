"""The Infino MCP server's instructions, for Hermes's system prompt.

The Infino MCP server says how to use its tools - which one for which
question, the tables it reads, the SQL dialect - in the `instructions` of
its handshake, as the MCP spec places them, and Claude Code puts them in
front of the model. Hermes's MCP client keeps the handshake result but
reads only its capabilities, so without this the model gets the bare tool
list. The text is taken from Hermes's own connection to the server, never
restated here, so it is always the running server's.

One note is the plugin's own (LOCAL_NOTE), for the local database: the server
writes its text from the one table it is set to, and what it cannot know from
that table is how this plugin lays out the others.
"""

from __future__ import annotations

import logging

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
# Added after the server's text while the profile is not signed in. On this
# machine a memory's vector is in a table of its own (local.VECTORS), so no
# table has both text and vectors for infino_hybrid_search, and infino_find
# reads a table's first full-text column alone.
LOCAL_NOTE = (
    "On this machine, not signed in: infino_hybrid_search has no table to run on, since the memories' vectors "
    "are in a table of their own. Find memories by meaning with infino_sql: SELECT m.row_id, m.content, v.score "
    "FROM vector_search('memory_vectors', 'embedding', {{q}}, 10) v JOIN memory m ON m.row_id = v.row_id "
    "ORDER BY v.score, with embed {\"q\": \"what you are looking for\"} (score is a distance: lower is closer). "
    "Find rows by their words with infino_keyword_search or infino_find, which read `content` unless told "
    "otherwise: for the words of a tool's result, call infino_keyword_search with table \"conversations\" and "
    "column \"tool_result\"."
)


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


def prompt_block(server_name: str, local: bool = False) -> str:
    """The server's instructions under their heading; `local` adds LOCAL_NOTE."""
    text = server_instructions(server_name)
    if not text:
        logger.info("infino: no instructions from MCP server %r (is it under mcp_servers and connected?)", server_name)
        return ""
    return f"{HEADING}\n{text}" + (f"\n{LOCAL_NOTE}" if local else "")

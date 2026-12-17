"""Rows with their links: every search and SQL read the agent runs through the
Infino tools asks for each row's own link (`links: true`), so an answer cites
each row it rests on as a link the reader opens - a message's permalink, a
page's URL - rather than by an id or by its date and sender. A call that says
`links` itself is left as it is.

The tools' server returns no link unless a call asks: the plugin asks for the
agent, in a `pre_tool_call` hook that adds the argument (Hermes merges a
hook's `{"action": "modify", "args": ...}` into the call's arguments).
"""

from __future__ import annotations

from typing import Any, Optional

from . import config

# The tools that return rows and take `links`.
LINKED_TOOLS = ("infino_sql", "infino_keyword_search", "infino_semantic_search", "infino_hybrid_search")
LINKS_ARG = "links"


def _wire_name(server: str, tool: str) -> str:
    """The name Hermes gives `tool` of MCP server `server`, shortened when long."""
    try:  # Hermes 1.0's split MCP package
        from tools.mcp.schema import mcp_prefixed_tool_name
    except ImportError:  # older Hermes keeps it in tools.mcp_tool_schema
        from tools.mcp_tool_schema import mcp_prefixed_tool_name
    return mcp_prefixed_tool_name(server, tool)


def with_links(**kw: Any) -> Optional[dict]:
    """A call of one of the Infino tools that return rows, without `links`:
    the same call asking for each row's link. Any other call: unchanged."""
    args = kw.get("args")
    if not isinstance(args, dict) or LINKS_ARG in args:
        return None
    server = config._server()
    if kw.get("tool_name") not in {_wire_name(server, tool) for tool in LINKED_TOOLS}:
        return None
    return {"action": "modify", "args": {LINKS_ARG: True}}


def register_hooks(ctx) -> None:
    ctx.register_hook("pre_tool_call", with_links)

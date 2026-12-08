"""The Infino tools in a shared chat read what recall there would show: the
team's rows and that chat's, never another chat's or a teammate's own
conversations.

One Infino MCP server serves every chat of a Hermes process, and a tool call
carries only its arguments, so the server cannot tell which chat asks. The
plugin tells it: Hermes lets a plugin's `pre_tool_call` hook change a call's
arguments before it runs, and in a shared chat this hook sets the call's
`scope` to the `chat` values the turn may read, `""` (the team's) and the
chat's key, overwriting any scope the model wrote. The server, started with
INFINO_MCP_ROW_SCOPE_COLUMN=chat (mcp_launch.py), reads every table through
that filter, SQL included; a table without the column gives nothing under a
scope.

What each row's `chat` is:
- `memory` and `memory_history`: the group chat a memory is kept for, "" for
  the team's (chats.py), as recall reads it;
- `conversations` and `traces`: the chat the turn was in
  (privacy.transcript_chat): a shared chat's key, chats.PRIVATE outside one,
  never "", so a shared chat's tools read no teammate's own conversations;
- rows written before the column existed have none, and a shared chat's tools
  read none of them.

A shared chat is what the provider notes for the session's latest turn
(privacy.Writer.shared): a group chat, a chat of no known type, a webhook
route, or a turn several parties may share (a hosted Group Chat room, a turn
another profile forwards or another agent wrote, the run of a job made in a
group). A subagent's is the session's that started it. The owner's own
sessions get no scope and read everything, as before.

Refused rather than run unscoped, in a shared chat:
- a call of a tool whose schema has no `scope` (a server that cannot be
  limited, or a tool it does not limit);
- a call from a session nothing here noted, on a surface that is not the
  owner's own;
- a call this hook cannot read. Hermes runs a call unchanged when a hook
  raises, so this hook never raises: whatever goes wrong refuses the call.

Hermes's tool search runs a deferred tool through its `tool_call` bridge: the
hook then fires once, for the bridge, and the tool it unwraps runs with no
hook of its own. So a bridge call is read as Hermes reads it, and each Infino
call in it is scoped the same way.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from . import chats, config, privacy

logger = logging.getLogger(__name__)

# The argument the server takes the readable `chat` values in.
SCOPE_ARG = "scope"
# How Hermes names an MCP server's tools: `mcp__<server>__<tool>`, each part
# with every character outside [A-Za-z0-9_] made "_" (tools/mcp/schema.py).
MCP_TOOL_PREFIX = "mcp__"
# Hermes's tool search bridge, which runs a deferred tool by name.
BRIDGE_TOOL = "tool_call"

NO_SCOPE = ("refused: in a shared chat the Infino tools may read only the team's rows and this chat's, and {tool} "
            "cannot be limited to them (the Infino MCP server in use takes no `scope` for it). Nothing was read. "
            "The Infino tools work as usual in the owner's own sessions.")
UNKNOWN_CHAT = ("refused: Infino could not tell which chat this call comes from, so it could not limit the Infino "
                "tools to what this chat may read. Nothing was read.")
UNREADABLE = ("refused: Infino could not read this call to limit it to what this chat may read ({error}). "
              "Nothing was read.")


def tool_prefix(server: Optional[str] = None) -> str:
    """The prefix of Hermes's names for the Infino server's tools."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", server if server is not None else config.mcp_server())
    return f"{MCP_TOOL_PREFIX}{name}__"


def scope_of(session_id: str) -> Optional[tuple[str, ...]]:
    """The `chat` values a session's Infino tools may read: None for every row
    (outside a shared chat), else the team's ("") and the shared chat's.
    Raises LookupError when nothing noted the session and the turn is not on
    the owner's own surfaces."""
    writer = privacy.writer_of(session_id)
    if writer is not None:
        return None if writer.shared is None else ("", writer.shared)
    # Nothing noted it (a session Hermes moved the agent to, or a provider
    # that is not this plugin's): the owner's own surfaces are the owner's,
    # anything else may be a shared chat's.
    platform = chats.session("HERMES_SESSION_PLATFORM").lower()
    if platform in chats.OWNER_PLATFORMS and platform != "cron":
        return None
    raise LookupError(session_id)


def takes_scope(tool: str) -> bool:
    """Whether the tool Hermes registered under `tool` takes a `scope`: its
    input schema, as the server gave it, lists one."""
    from tools.registry import registry

    schema = registry.get_schema(tool) or {}
    properties = (schema.get("parameters") or {}).get("properties") or {}
    return SCOPE_ARG in properties


def _block(message: str) -> dict:
    return {"action": "block", "message": message}


def _bridge_entries(args: dict) -> tuple[Optional[list[dict]], str]:
    """A `tool_call` bridge call's entries ({name, arguments}), read by
    Hermes's own reader; None and why when it cannot be read."""
    try:
        from tools.deferral import normalize_tool_call_entries
    except ImportError:  # Hermes before 0.23 keeps it here
        from tools.tool_search_validation import normalize_tool_call_entries
    entries, error = normalize_tool_call_entries(args)
    return (None, error) if error else (entries, "")


def _directive(tool: str, args: dict, session: str) -> Optional[dict]:
    prefix = tool_prefix()
    unreadable = ""
    if tool == BRIDGE_TOOL:
        entries, unreadable = _bridge_entries(args)
        if entries is None:
            # Hermes refuses a call it cannot read too; in a shared chat one
            # that may name an Infino tool is refused here, whatever Hermes
            # would make of it.
            if prefix not in json.dumps(args, default=str):
                return None
            names: list[str] = []
        else:
            names = [str(e.get("name") or "") for e in entries]
            if not any(n.startswith(prefix) for n in names):
                return None
    elif tool.startswith(prefix):
        entries, names = None, [tool]
    else:
        return None
    try:
        scope = scope_of(session)
    except LookupError:
        return _block(UNKNOWN_CHAT)
    if scope is None:
        return None
    if unreadable:
        return _block(UNREADABLE.format(error=unreadable))
    for name in names:
        if name.startswith(prefix) and not takes_scope(name):
            return _block(NO_SCOPE.format(tool=name))
    if entries is None:
        return {"action": "modify", "args": {SCOPE_ARG: list(scope)}}
    # The bridge's whole batch, each Infino call scoped: `calls` is what Hermes reads first.
    return {"action": "modify", "args": {"calls": [
        {"name": n, "arguments": {**e["arguments"], SCOPE_ARG: list(scope)} if n.startswith(prefix)
         else e["arguments"]} for n, e in zip(names, entries)]}}


def on_tool_start(**kw: Any) -> Optional[dict]:
    """Hermes's `pre_tool_call`: scope an Infino tool call made in a shared
    chat, or refuse it. Never raises."""
    tool = str(kw.get("tool_name") or "")
    if not (tool.startswith(MCP_TOOL_PREFIX) or tool == BRIDGE_TOOL):
        return None
    args = kw.get("args")
    try:
        return _directive(tool, args if isinstance(args, dict) else {}, str(kw.get("session_id") or ""))
    except Exception as e:
        logger.warning("infino: a %s call was refused, since it could not be limited to its chat: %s", tool, e)
        return _block(UNREADABLE.format(error=e))


def register_hooks(ctx) -> None:
    ctx.register_hook("pre_tool_call", on_tool_start)

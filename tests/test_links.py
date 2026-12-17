import json

import pytest
from tools.registry import registry
try:
    from tools.mcp.schema import mcp_prefixed_tool_name
except ImportError:
    from tools.mcp_tool_schema import mcp_prefixed_tool_name

from hermes_infino import links

from .helpers import agent_tool_call, hermes_dispatch


def call(tool, args):
    return links.with_links(tool_name=tool, args=args, session_id="s", tool_call_id="c")


def test_a_search_or_sql_read_of_the_infino_tools_asks_for_each_rows_link():
    for tool in links.LINKED_TOOLS:
        assert call(f"mcp__infino__{tool}", {"table": "messages", "query": "acme"}) == {
            "action": "modify", "args": {"links": True}}


@pytest.mark.parametrize("server", [
    "infino-links-test",
    "infino-links-test-with-a-very-long-name-that-hermes-shortens",
])
def test_a_call_dispatched_by_hermes_reaches_the_tool_with_links(home, server):
    home.setenv("INFINO_MCP_SERVER", server)
    hermes_dispatch(home)
    name = mcp_prefixed_tool_name(server, "infino_sql")
    received = {}

    def fake_tool(args, **kwargs):
        received.update(args)
        return json.dumps({"ok": True})

    registry.register(name=name, toolset="test-links",
                      schema={"name": name, "parameters": {"type": "object", "properties": {}}},
                      handler=fake_tool)
    try:
        assert agent_tool_call("s", name, {"query": "SELECT 1"}) == {"ok": True}
    finally:
        registry.deregister(name)
    assert received == {"query": "SELECT 1", "links": True}


def test_a_call_that_says_links_itself_is_left_as_it_is():
    assert call("mcp__infino__infino_sql", {"query": "SELECT 1", "links": False}) is None


def test_other_tools_and_other_servers_are_left_as_they_are():
    assert call("mcp__infino__infino_find", {"query": "acme"}) is None
    assert call("mcp__other__infino_sql", {"query": "SELECT 1"}) is None
    assert call("memory", {"action": "add"}) is None


def test_the_tools_named_under_another_server_name(monkeypatch):
    monkeypatch.setenv("INFINO_MCP_SERVER", "infino-team")
    assert call("mcp__infino_team__infino_sql", {"query": "SELECT 1"}) == {
        "action": "modify", "args": {"links": True}}

"""The Infino tools in a shared chat read only the team's rows and that chat's
(scoping.py): each call carries a `scope` the plugin sets, and a call that
cannot be limited is refused. The rows they read are tagged with their chat
(privacy.transcript_chat)."""

from __future__ import annotations

import json

import pytest
from tools.registry import registry

from hermes_infino import chats, config, privacy, scoping, tables
from hermes_infino.client import InfinoClient
from hermes_infino.local import PERSONAL_DB_DIR, LocalStore
from hermes_infino.mirror import Mirror

from .helpers import (DM, GROUP, OTHER_GROUP, TEAM_DB, agent_tool_call, hermes_dispatch, hook_ctx, in_session,
                      local, local_rows, make_manager, sign_in, wait_for)

GROUP_CHAT = chats.chat_key(GROUP["HERMES_SESSION_PLATFORM"], GROUP["HERMES_SESSION_CHAT_ID"])
OTHER_CHAT = chats.chat_key(OTHER_GROUP["HERMES_SESSION_PLATFORM"], OTHER_GROUP["HERMES_SESSION_CHAT_ID"])
FIND = scoping.tool_prefix("infino") + "infino_find"
SQL = scoping.tool_prefix("infino") + "infino_sql"


@pytest.fixture
def tools(home, tmp_path):
    """Two Infino tools as Hermes registers an MCP server's (`mcp__infino__<tool>`):
    `infino_find`, whose schema takes a `scope`, and `infino_sql`, whose schema
    (`takes_scope`) is set per test. Each records the arguments it ran with."""
    local(tmp_path).ensure_tables(with_vectors=True)
    ran: list[tuple[str, dict]] = []

    def register(name: str, with_scope: bool) -> None:
        properties = {"query": {"type": "string"}}
        if with_scope:
            properties[scoping.SCOPE_ARG] = {"type": "array", "items": {"type": "string"}}
        registry.register(name=name, toolset="mcp-infino",
                          schema={"name": name, "description": "an Infino tool",
                                  "parameters": {"type": "object", "properties": properties}},
                          handler=lambda args, **_: (ran.append((name, dict(args))), json.dumps({"rows": []}))[1])

    def setup(sql_takes_scope: bool = True) -> list[tuple[str, dict]]:
        register(FIND, True)
        register(SQL, sql_takes_scope)
        return ran

    yield setup
    for name in (FIND, SQL):
        registry.deregister(name)


def a_turn(tmp_path, monkeypatch, values: dict, session_id: str, platform: str = "telegram"):
    """A chat's agent, as Hermes builds one, and the start of its turn."""
    in_session(monkeypatch, values)
    mgr, provider = make_manager(tmp_path, platform=platform, session_id=session_id)
    mgr.on_turn_start(1, "When is the standup?")
    return mgr, provider


def test_a_group_chats_call_reads_the_teams_rows_and_that_chats(tools, tmp_path, monkeypatch):
    ran = tools()
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, GROUP, "g1")
    agent_tool_call("g1", FIND, {"query": "standup"}, platform="telegram")
    assert ran == [(FIND, {"query": "standup", "scope": ["", GROUP_CHAT]})]


def test_a_scope_the_model_writes_is_overwritten_in_a_group_chat(tools, tmp_path, monkeypatch):
    ran = tools()
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, GROUP, "g1")
    agent_tool_call("g1", FIND, {"query": "standup", "scope": ["", OTHER_CHAT, chats.PRIVATE]}, platform="telegram")
    assert ran == [(FIND, {"query": "standup", "scope": ["", GROUP_CHAT]})]


@pytest.mark.parametrize("values, platform", [({}, "cli"), (DM, "telegram")])
def test_the_owners_own_sessions_read_everything(tools, tmp_path, monkeypatch, values, platform):
    ran = tools()
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, values, "s1", platform=platform)
    agent_tool_call("s1", FIND, {"query": "standup"}, platform=platform)
    assert ran == [(FIND, {"query": "standup"})]


def test_a_tool_that_takes_no_scope_is_refused_in_a_group_chat(tools, tmp_path, monkeypatch):
    # The Infino MCP server in use cannot limit this tool: nothing runs.
    ran = tools(sql_takes_scope=False)
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, GROUP, "g1")
    answer = agent_tool_call("g1", SQL, {"query": "SELECT * FROM conversations"}, platform="telegram")
    assert ran == []
    assert answer["error"] == scoping.NO_SCOPE.format(tool=SQL)


def test_a_tool_that_takes_no_scope_runs_as_before_in_the_owners_session(tools, tmp_path, monkeypatch):
    ran = tools(sql_takes_scope=False)
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, {}, "s1", platform="cli")
    agent_tool_call("s1", SQL, {"query": "SELECT 1"})
    assert ran == [(SQL, {"query": "SELECT 1"})]


def test_another_mcp_servers_tools_are_left_alone(home):
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    assert scoping.on_tool_start(tool_name="mcp__github__search_issues", args={"q": "x"}, session_id="g1") is None


def test_a_subagent_of_a_group_turn_reads_what_the_group_does(tools, tmp_path, monkeypatch):
    ran = tools()
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, GROUP, "g1")
    hook_ctx()["subagent_start"](child_session_id="child-1", parent_session_id="g1")
    agent_tool_call("child-1", FIND, {"query": "standup"}, platform="telegram")
    assert ran == [(FIND, {"query": "standup", "scope": ["", GROUP_CHAT]})]


def test_a_hosted_room_with_no_gateway_chat_reads_the_teams_rows_and_its_sessions(tools, tmp_path, monkeypatch):
    ran = tools()
    hermes_dispatch(monkeypatch)
    a_turn(tmp_path, monkeypatch, {"HERMES_SESSION_PLATFORM": "bot_room"}, "room-1", platform="bot_room")
    agent_tool_call("room-1", FIND, {"query": "standup"}, platform="bot_room")
    assert ran == [(FIND, {"query": "standup", "scope": ["", chats.session_chat("room-1")]})]


def test_a_turn_another_agent_wrote_is_a_shared_ones(tools, tmp_path, monkeypatch):
    # Bot Mode's message in the owner's own Bot Chat: not the owner's turn.
    ran = tools()
    hermes_dispatch(monkeypatch)
    in_session(monkeypatch, {})
    mgr, _ = make_manager(tmp_path, platform="desktop", session_id="bot-chat")
    mgr.on_turn_start(1, "What did Dana's agent find?", author_is_bot=True)
    agent_tool_call("bot-chat", FIND, {"query": "Dana"}, platform="desktop")
    assert ran == [(FIND, {"query": "Dana", "scope": ["", chats.session_chat("bot-chat")]})]


def test_a_session_nothing_noted_is_refused_on_a_gateway_and_the_owners_at_the_terminal(tools, monkeypatch):
    ran = tools()
    hermes_dispatch(monkeypatch)
    in_session(monkeypatch, GROUP)
    answer = agent_tool_call("unknown", FIND, {"query": "standup"}, platform="telegram")
    assert ran == [] and answer["error"] == scoping.UNKNOWN_CHAT
    in_session(monkeypatch, {})
    agent_tool_call("unknown", FIND, {"query": "standup"})
    assert ran == [(FIND, {"query": "standup"})]


def test_a_session_switch_mid_turn_keeps_its_chat(tools, tmp_path, monkeypatch):
    # Hermes compacts the group's session into a new id while the turn runs.
    ran = tools()
    hermes_dispatch(monkeypatch)
    _, provider = a_turn(tmp_path, monkeypatch, GROUP, "g1")
    provider.on_session_switch("g1-compacted", parent_session_id="g1", reason="compression")
    agent_tool_call("g1-compacted", FIND, {"query": "standup"}, platform="telegram")
    assert ran == [(FIND, {"query": "standup", "scope": ["", GROUP_CHAT]})]


@pytest.mark.parametrize("bridge_args", [
    {"calls": [{"name": FIND, "arguments": {"query": "standup", "scope": [OTHER_CHAT]}},
               {"name": "web_search", "arguments": {"query": "standup"}}]},
    {"calls": json.dumps([{"name": FIND, "arguments": json.dumps({"query": "standup", "scope": [OTHER_CHAT]})},
                          {"name": "web_search", "arguments": {"query": "standup"}}])},
])
def test_a_tool_search_bridge_call_is_scoped_too(tools, home, bridge_args):
    # Hermes's tool search runs a deferred tool through `tool_call`: the hook
    # fires for the bridge alone, so the Infino call inside it is scoped there.
    tools()
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    directive = scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, args=bridge_args, session_id="g1")
    assert directive == {"action": "modify", "args": {"calls": [
        {"name": FIND, "arguments": {"query": "standup", "scope": ["", GROUP_CHAT]}},
        {"name": "web_search", "arguments": {"query": "standup"}}]}}


def test_a_legacy_bridge_call_is_scoped(tools, home):
    tools()
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    directive = scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, session_id="g1",
                                      args={"name": FIND, "arguments": {"query": "standup"}})
    assert directive == {"action": "modify", "args": {"calls": [
        {"name": FIND, "arguments": {"query": "standup", "scope": ["", GROUP_CHAT]}}]}}


def test_a_bridge_call_naming_no_infino_tool_or_in_the_owners_session_is_left_alone(tools, home):
    tools()
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    privacy.note_writer("s1", privacy.Writer())
    other = {"calls": [{"name": "web_search", "arguments": {"query": "standup"}}]}
    assert scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, args=other, session_id="g1") is None
    mine = {"calls": [{"name": FIND, "arguments": {"query": "standup"}}]}
    assert scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, args=mine, session_id="s1") is None


def test_an_unreadable_bridge_call_that_may_name_an_infino_tool_is_refused_in_a_group(tools, home):
    tools()
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    broken = {"calls": '[{"name": "' + FIND + '", "arguments": '}
    directive = scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, args=broken, session_id="g1")
    assert directive["action"] == "block" and directive["message"].startswith("refused: Infino could not read")


def test_a_bridge_call_whose_infino_tool_takes_no_scope_is_refused(tools, home):
    tools(sql_takes_scope=False)
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    directive = scoping.on_tool_start(tool_name=scoping.BRIDGE_TOOL, session_id="g1",
                                      args={"calls": [{"name": SQL, "arguments": {"query": "SELECT 1"}}]})
    assert directive == {"action": "block", "message": scoping.NO_SCOPE.format(tool=SQL)}


def test_the_hook_never_raises_it_refuses(home, monkeypatch):
    # Hermes runs a call unchanged when a hook raises: a failure must refuse it.
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))

    def broken(name):
        raise RuntimeError("registry unreadable")

    monkeypatch.setattr(scoping, "takes_scope", broken)
    directive = scoping.on_tool_start(tool_name=FIND, args={"query": "x"}, session_id="g1")
    assert directive["action"] == "block" and "registry unreadable" in directive["message"]


def test_a_renamed_server_s_tools_are_the_ones_scoped(home, monkeypatch):
    home.setenv("INFINO_MCP_SERVER", "team-search")
    privacy.note_writer("g1", privacy.Writer(chat=GROUP_CHAT, shared=GROUP_CHAT))
    monkeypatch.setattr(scoping, "takes_scope", lambda name: True)
    assert scoping.on_tool_start(tool_name="mcp__team_search__infino_find", args={}, session_id="g1") == {
        "action": "modify", "args": {"scope": ["", GROUP_CHAT]}}
    assert scoping.on_tool_start(tool_name=FIND, args={}, session_id="g1") is None


# -- the rows' tags -------------------------------------------------------------

def a_synced_turn(tmp_path, monkeypatch, values: dict, session_id: str, said: str, platform: str = "telegram"):
    mgr, provider = a_turn(tmp_path, monkeypatch, values, session_id, platform)
    provider.sync_turn(said, "Noted.", session_id=session_id)
    provider._drain()
    return provider


def chat_of(tmp_path, table: str, column: str, text: str) -> set[str]:
    return {r[tables.CHAT] for r in local_rows(tmp_path, table) if text in str(r.get(column) or "")}


def test_conversation_rows_are_tagged_with_their_chat(home, tmp_path, monkeypatch):
    a_synced_turn(tmp_path, monkeypatch, GROUP, "g1", "the group A standup is at 9:15")
    a_synced_turn(tmp_path, monkeypatch, {}, "s1", "my own notes on the standup", platform="cli")
    a_synced_turn(tmp_path, monkeypatch, DM, "d1", "a direct message about the standup")
    assert chat_of(tmp_path, tables.CONVERSATIONS, "content", "group A standup") == {GROUP_CHAT}
    # Never "": a shared chat's tools read that as the team's.
    assert chat_of(tmp_path, tables.CONVERSATIONS, "content", "my own notes") == {chats.PRIVATE}
    assert chat_of(tmp_path, tables.CONVERSATIONS, "content", "direct message") == {chats.PRIVATE}


def test_trace_rows_are_tagged_with_their_chat(home, tmp_path, monkeypatch):
    hooks = hook_ctx()
    a_turn(tmp_path, monkeypatch, GROUP, "g1")
    hooks["post_tool_call"](session_id="g1", turn_id="t1", tool_name="web_search", args={"q": "x"},
                            result="group-result")
    hooks["on_session_end"](session_id="g1")
    a_turn(tmp_path, monkeypatch, {}, "s1", platform="cli")
    hooks["post_tool_call"](session_id="s1", turn_id="t1", tool_name="web_search", args={"q": "x"},
                            result="own-result")
    hooks["on_session_end"](session_id="s1")
    hooks["post_tool_call"](session_id="never-noted", turn_id="t1", tool_name="web_search", args={},
                            result="whose-result")
    hooks["on_session_end"](session_id="never-noted")
    assert wait_for(lambda: len(local_rows(tmp_path, tables.TRACES)) == 3)
    assert chat_of(tmp_path, tables.TRACES, "result", "group-result") == {GROUP_CHAT}
    assert chat_of(tmp_path, tables.TRACES, "result", "own-result") == {chats.PRIVATE}
    assert chat_of(tmp_path, tables.TRACES, "result", "whose-result") == {chats.UNATTRIBUTED}


def scoped(tmp_path, table: str, scope: list[str]) -> list[dict]:
    """The rows of `table` a call with `scope` reads, as the issue asks the
    server to filter them: rows whose `chat` is one of `scope`, exactly (a row
    with none is in no scope). A stand-in for the server's filter, which this
    plugin does not run."""
    values = ", ".join(tables.sql_string(c) for c in scope)
    return local(tmp_path).query_sql(f"SELECT * FROM {table} WHERE {tables.CHAT} IN ({values})")


def test_the_issues_test_group_b_reads_nothing_of_group_a(home, tmp_path, monkeypatch):
    """The end-to-end test of hermes-infino#61, one bot in two groups and one
    team database: group A keeps a note and says it; group B's scope reaches
    neither, nor the owner's own conversation, and both reach the team's memory."""
    group_a = a_synced_turn(tmp_path, monkeypatch, GROUP, "g1", "Remember for this group: the group A standup is "
                                                              "at 9:15.")
    group_a._append(tables.MEMORY, [group_a._memory_row("the group A standup is at 9:15", "team",
                                                        "remember", chats.current())])
    owner = a_synced_turn(tmp_path, monkeypatch, {}, "s1", "the team standup moved to Thursdays", platform="cli")
    owner._append(tables.MEMORY, [owner._memory_row("deploys freeze on Fridays", "team", "remember")])
    owner._drain()
    a_turn(tmp_path, monkeypatch, OTHER_GROUP, "g2")  # group B asks
    a_scope, b_scope = list(scoping.scope_of("g1")), list(scoping.scope_of("g2"))
    assert (a_scope, b_scope) == (["", GROUP_CHAT], ["", OTHER_CHAT])
    for table in (tables.MEMORY, tables.CONVERSATIONS):
        assert not any("9:15" in str(r.get("content")) for r in scoped(tmp_path, table, b_scope))
        assert not any("Thursdays" in str(r.get("content")) for r in scoped(tmp_path, table, b_scope))
        assert not any("Thursdays" in str(r.get("content")) for r in scoped(tmp_path, table, a_scope))
    assert any("9:15" in r["content"] for r in scoped(tmp_path, tables.MEMORY, a_scope))
    assert any("9:15" in r["content"] for r in scoped(tmp_path, tables.CONVERSATIONS, a_scope))
    for scope in (a_scope, b_scope):
        assert any("Fridays" in r["content"] for r in scoped(tmp_path, tables.MEMORY, scope))


def test_cloud_tables_from_before_the_chat_column_take_it_from_a_key_that_may_not_manage_them(
        home, platform, tmp_path):
    # A team's `conversations` and `traces` made by an earlier version, and a
    # key that may write but not change a schema: nothing is held up, and the
    # first append adds `chat`.
    platform.schema_patch_refused = True
    settings = sign_in(tmp_path, platform)
    old = InfinoClient(settings.api_key, settings.url)
    old.ensure_database(TEAM_DB)
    for table, schema, indexes in ((tables.CONVERSATIONS, tables.CONVERSATIONS_SCHEMA, tables.CONVERSATIONS_INDEXES),
                                   (tables.TRACES, tables.TRACES_SCHEMA, tables.TRACES_INDEXES)):
        old.ensure_table(TEAM_DB, table, tables.keyword_only([f for f in schema if f["name"] != tables.CHAT]),
                         indexes)
    state = config.state_dir(tmp_path)
    team, personal = LocalStore.under(state), LocalStore.under(state, PERSONAL_DB_DIR)
    team.ensure_tables(with_vectors=False)
    personal.ensure_tables(with_vectors=False, only=tables.PERSONAL)
    m = Mirror(settings, team, personal)
    m.ensure_cloud_tables()  # the missing `chat` holds up nothing
    m.local.append(tables.CONVERSATIONS, [{tables.ROW_ID: "c1", "session_id": "g1", "seq": 0, "role": "user",
                                           "content": "the group A standup is at 9:15", tables.CHAT: GROUP_CHAT}])
    m.local.append(tables.TRACES, [{tables.ROW_ID: "t1", "session_id": "g1", "kind": "tool", "name": "web_search",
                                    tables.CHAT: GROUP_CHAT}])
    m.sync(wait=True)
    assert [r[tables.CHAT] for r in platform.rows(TEAM_DB, tables.CONVERSATIONS)] == [GROUP_CHAT]
    assert [r[tables.CHAT] for r in platform.rows(TEAM_DB, tables.TRACES)] == [GROUP_CHAT]

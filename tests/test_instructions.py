"""The Infino tools' instructions, taken from Hermes's live connection."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from hermes_infino import instructions, live, tables


def connection(text):
    return SimpleNamespace(initialize_result=SimpleNamespace(instructions=text))


@pytest.fixture
def servers(monkeypatch):
    """Hermes's live connections, keyed as given, with no profile-scope resolver."""
    def use(table: dict):
        monkeypatch.setattr(instructions, "_mcp_tool", SimpleNamespace(_servers=table))
        monkeypatch.setattr(instructions, "_mcp_scope", None)
    return use


def test_without_hermes_mcp_client_there_are_none(monkeypatch):
    monkeypatch.setattr(instructions, "_mcp_tool", None)
    assert instructions.server_instructions("infino") == ""
    assert instructions.prompt_block("infino") == ""


def test_the_text_is_trimmed_and_put_under_its_heading(servers):
    servers({"infino": connection("\n  Begin with ask.  \n")})
    assert instructions.prompt_block("infino") == f"{instructions.HEADING}\nBegin with ask.\n{instructions.note(False)}"


def test_not_signed_in_the_plugins_note_on_the_local_tables_follows(servers):
    servers({"infino": connection("Begin with ask.")})
    block = instructions.prompt_block("infino", local=True)
    note = instructions.note(local=True)
    assert block == f"{instructions.HEADING}\nBegin with ask.\n{note}"
    # The note names the one table searched by meaning, and gives no SQL for it: the server pairs the vectors.
    assert "only memory has vectors" in note and 'only table "memory" is searched by meaning' in note
    assert "vector_search" not in note
    servers({})
    assert instructions.prompt_block("infino", local=True) == ""


@pytest.mark.parametrize("local", [True, False])
def test_in_both_modes_the_note_says_what_the_columns_hold_and_how_a_session_is_read(local):
    note = instructions.note(local)
    # A hybrid search of a table without vectors is a keyword search, and the model is told how to tell.
    assert "On a table without vectors infino_hybrid_search ranks by keyword alone" in note and "`ranking`" in note
    # What each text column of conversations holds, and which one a search or count reads (the launcher sets it).
    assert "`content` is what a person or the agent said and `tool_result` what a tool returned" in note
    assert "infino_find looks in both" in note
    assert "A keyword search or count of conversations names its column" in note
    # The other tables' text columns, where the server picks the one a call reads.
    assert "`name` (the model or the tool) and `result` in traces" in note
    assert "`description` and `content` in skills" in note
    # A session is read back with the statement a subagent is given for its parent's (live.py).
    assert "infino_sql" in note and note.endswith(tables.session_sql("'<session id>'"))
    assert "unless it names `columns`: in conversations add session_id, turn_id, role, author and created_ms" in note
    assert "conversations and traces join on session_id and turn_id" in note
    assert "name no row by row_id or _id" in note
    assert "Read a whole session with this one infino_sql statement, which gives it in order with every tool call and its arguments" in note
    assert tables.session_sql("'s1'") in live.parent_note("s1")
    # Nothing the server now does itself: no column to name on every call, no search to avoid, no word on infino_read.
    for gone in ("always pass", "differs between installs", "refused", "infino_read", "no vector column"):
        assert gone not in note


def test_signed_in_the_note_says_which_tables_have_vectors_for_this_install():
    off, on = instructions.note(False), instructions.note(False, embed_transcripts=True)
    for note in (off, on):
        assert "of this plugin's tables, memory, memory_history and skills have vectors where the account has" in note
        # A team's own table beside the plugin's is never said to be without vectors.
        assert "Any other table of the database" in note and "infino_describe_table shows a vector column" in note
        assert "Only a table with vectors" not in note
        assert "A table with vectors is searched by meaning" in note
        assert "On this machine" not in note
    assert "conversations and traces have none (INFINO_EMBED_TRANSCRIPTS is off)" in off
    assert "conversations and traces have them too if they were made with INFINO_EMBED_TRANSCRIPTS on" in on


def test_the_prompt_block_is_written_for_the_install(servers):
    servers({"infino": connection("Begin with ask.")})
    assert instructions.prompt_block("infino", embed_transcripts=True).endswith(
        instructions.note(False, embed_transcripts=True))


@pytest.mark.parametrize("server", [
    connection(None),
    connection(42),
    SimpleNamespace(initialize_result=None),
    SimpleNamespace(),
])
def test_a_connection_without_text_instructions_gives_none(servers, server):
    servers({"infino": server})
    assert instructions.server_instructions("infino") == ""


def test_another_servers_instructions_are_never_used(servers):
    servers({"github": connection("Use gh."), ("profile-a", "github"): connection("Use gh.")})
    assert instructions.server_instructions("infino") == ""


def test_the_configured_server_name_is_the_one_read(servers):
    servers({"team-memory": connection("Begin with ask."), "infino": connection("Not this one.")})
    assert instructions.server_instructions("team-memory") == "Begin with ask."


def test_a_resolver_that_fails_falls_back_to_the_name(monkeypatch):
    def broken(name):
        raise RuntimeError("no scope here")

    monkeypatch.setattr(instructions, "_mcp_tool", SimpleNamespace(_servers={"infino": connection("Begin with ask.")}))
    monkeypatch.setattr(instructions, "_mcp_scope", SimpleNamespace(_resolve_server_key=broken))
    assert instructions.server_instructions("infino") == "Begin with ask."


def test_the_resolvers_key_wins(monkeypatch):
    table = {("profile-a", "infino"): connection("Profile A's."), ("profile-b", "infino"): connection("Profile B's.")}
    monkeypatch.setattr(instructions, "_mcp_tool", SimpleNamespace(_servers=table))
    monkeypatch.setattr(instructions, "_mcp_scope", SimpleNamespace(_resolve_server_key=lambda n: ("profile-b", n)))
    assert instructions.server_instructions("infino") == "Profile B's."


def test_hermes_1_keeps_its_connections_in_the_mcp_packages_store(monkeypatch):
    """Hermes 1.0 moved its MCP client into the tools.mcp package: the
    connections are models._store.servers, read live, and models resolves keys."""
    store = SimpleNamespace(servers={})
    models = SimpleNamespace(_store=store, _resolve_server_key=lambda n: ("profile-a", n))
    monkeypatch.setattr(instructions, "_mcp_tool", instructions._Hermes1Client(models))
    monkeypatch.setattr(instructions, "_mcp_scope", models)
    assert instructions.server_instructions("infino") == ""
    store.servers[("profile-a", "infino")] = connection("Begin with ask.")
    assert instructions.server_instructions("infino") == "Begin with ask."


def test_hermes_1_keeps_connections_in_the_clients_runtime_store(monkeypatch):
    """From Hermes 1.0, tools.mcp_tool is the connection module: no `_servers`,
    the live connections in `_store.servers`, read when asked."""
    store = SimpleNamespace(servers={})
    monkeypatch.setattr(instructions, "_mcp_tool", SimpleNamespace(_store=store))
    monkeypatch.setattr(instructions, "_mcp_scope", None)
    assert instructions.server_instructions("infino") == ""
    store.servers["infino"] = connection("Begin with ask.")
    assert instructions.server_instructions("infino") == "Begin with ask."


def test_a_client_that_keeps_its_connections_nowhere_warns(monkeypatch, caplog):
    """A Hermes whose MCP client has neither `_servers` nor `_store.servers`
    is one this plugin cannot read: it warns, and the prompt gets no
    instructions."""
    monkeypatch.setattr(instructions, "_mcp_tool", SimpleNamespace())
    monkeypatch.setattr(instructions, "_mcp_scope", None)
    with caplog.at_level(logging.WARNING, logger=instructions.__name__):
        assert instructions.server_instructions("infino") == ""
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].name == instructions.__name__
    assert "keeps its connections in neither `_servers` nor `_store.servers`" in warnings[0].getMessage()


def test_the_installed_hermes_exposes_its_live_connections():
    """Against the Hermes this suite runs on: the module the plugin reads its
    connections from has them where _live_connections looks, so a Hermes that
    moves them again fails here, not silently in a user's system prompt."""
    if instructions._mcp_tool is None:
        pytest.skip("no Hermes on the path")
    module = instructions._mcp_tool
    servers = getattr(module, "_servers", None)
    if servers is None:
        servers = getattr(getattr(module, "_store", None), "servers", None)
    assert isinstance(servers, dict), f"{module.__name__} has neither _servers nor _store.servers"
    assert instructions._live_connections() is servers

"""The Infino tools' instructions, taken from Hermes's live connection."""

from __future__ import annotations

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
    # The note names the table a search by meaning has to pass, and gives no SQL for it: the server pairs the vectors.
    assert "only memory has vectors" in note and 'table "memory"' in note and "vector_search" not in note
    # A hybrid search that names no table is refused, not run by words: the others are searched by keyword.
    assert "runs on conversations and is refused" in note and "infino_keyword_search" in note
    # infino_read reads a session on this machine, so nothing here says it does not.
    assert "infino_read" not in note
    servers({})
    assert instructions.prompt_block("infino", local=True) == ""


@pytest.mark.parametrize("local", [True, False])
def test_in_both_modes_the_note_has_the_model_name_the_column_and_read_a_session_with_sql(local):
    note = instructions.note(local)
    # What each text column of conversations holds, and the other tables' text columns.
    assert "`content` (what a person or the agent said)" in note and "`tool_result` (what a tool returned)" in note
    assert "traces has `name` (the model or the tool) and `result`" in note
    assert "skills has `description` and `content`" in note
    # The column read when none is named differs between installs, so a call names it, and a count says which.
    assert "infino_keyword_search, infino_token_match and infino_count" in note
    assert "always pass `table` and `column`" in note
    assert 'column "content"' in note and 'column "tool_result"' in note
    assert "the answer says which column it counted" in note
    # A session is read back with the statement a subagent is given for its parent's (live.py).
    assert "infino_sql" in note and tables.session_sql("'<session id>'") in note
    assert tables.session_sql("'s1'") in live.parent_note("s1")


def test_signed_in_the_note_says_which_tables_have_vectors_for_this_install():
    off, on = instructions.note(False), instructions.note(False, embed_transcripts=True)
    for note in (off, on):
        assert "memory, memory_history and skills have vectors where the account has embeddings" in note
        assert "use infino_keyword_search, not semantic or hybrid search" in note
        # infino_read is offered there and reads none of the plugin's tables.
        assert "not infino_read, which reads none of these tables" in note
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

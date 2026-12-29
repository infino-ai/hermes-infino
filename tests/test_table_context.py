"""The team's tables a turn starts with: what the block says, and what it says when the search does not answer."""

from __future__ import annotations

import json
import time

import pytest

from hermes_infino import table_context, tables
from hermes_infino.client import InfinoClient
from hermes_infino.table_context import TableContext, render

from .helpers import TEAM_DB, end_session, make_manager

CENTS = "Amounts are in cents."


def card(table: str, *rules: str) -> dict:
    return {"table": table, "data_source": {"context": f"Each row is one of {table}.", "rules": list(rules)}}


@pytest.fixture
def team(platform) -> TableContext:
    c = InfinoClient("k", platform.url, retries=0)
    tables.ensure_all(c, TEAM_DB)
    c.ensure_table(TEAM_DB, "orders", [{"name": "id", "type": "i64"}], {})
    return TableContext(c, TEAM_DB)


def asked(team: TableContext, message: str) -> str:
    return team.finish(team.start(message))


def test_a_message_brings_its_tables_and_their_rules(platform, team):
    platform.cards = (200, {"cards": json.dumps(card("orders", CENTS))})
    block = asked(team, "what did we sell?")
    assert "`orders`: Each row is one of orders." in block and f"- {CENTS}" in block
    # Only the team's own tables are searched, for the message.
    assert platform.card_questions[0]["tables"] == "orders"
    assert platform.card_questions[0]["question"] == "what did we sell?"


def test_a_turn_starts_with_its_tables_beside_what_it_recalls(env, platform, tmp_path):
    mgr, provider = make_manager(tmp_path)
    InfinoClient("k", platform.url, retries=0).ensure_table(TEAM_DB, "orders", [{"name": "id", "type": "i64"}], {})
    platform.cards = (200, {"cards": json.dumps(card("orders", CENTS))})
    mgr.handle_tool_call("infino_remember", {"content": "the orders export runs at noon"})
    provider._drain()
    found = provider.prefetch("when do orders export?")
    assert table_context.HEADING in found and f"- {CENTS}" in found
    assert "the orders export runs at noon" in found
    assert found.index(table_context.HEADING) < found.index("the orders export runs at noon")
    end_session(provider)


def test_a_database_of_the_plugins_tables_alone_is_not_searched(platform):
    c = InfinoClient("k", platform.url, retries=0)
    tables.ensure_all(c, TEAM_DB)
    platform.cards = (200, {"cards": json.dumps(card("memory"))})
    assert asked(TableContext(c, TEAM_DB), "anything") == "" and not platform.card_questions


def test_a_shared_rule_is_given_once_and_a_tables_own_names_it():
    block = render([card("orders", CENTS, "One row is one line."), card("refunds", CENTS)])
    assert block.count(CENTS) == 1
    assert f"- {CENTS}" in block and "- [orders] One row is one line." in block


def test_only_the_best_tables_are_shown():
    block = render([card(f"t{i}") for i in range(table_context.TABLES_SHOWN + 2)])
    assert "`t0`" in block and f"`t{table_context.TABLES_SHOWN}`" not in block


def test_rules_that_do_not_fit_are_named():
    block = render([card("orders", *(f"{i} " + "x" * 900 for i in range(20)))])
    assert len(block) <= table_context.MAX_CHARS
    assert "More rules did not fit" in block and "(orders)" in block


@pytest.mark.parametrize("size", [100, 450, 900, 2_000])
def test_the_whole_block_fits_its_budget(size):
    # The heading, the preamble and the line naming what was cut count too.
    names = ("orders", "refunds", "customers")
    block = render([card(t, *(f"{t} {i} " + "x" * size for i in range(40))) for t in names])
    assert len(block) <= table_context.MAX_CHARS
    assert "More rules did not fit" in block and "customers)" in block


def test_a_late_search_says_the_rules_are_missing(platform, team, monkeypatch):
    monkeypatch.setattr(table_context, "BUDGET_S", 0.1)
    monkeypatch.setattr(team, "_search", lambda message: time.sleep(0.5))
    assert table_context.MISSING in asked(team, "what did we sell?")


def test_a_failed_search_says_the_rules_are_missing(platform, team):
    platform.cards = (500, {"error": "down"})
    assert table_context.MISSING in asked(team, "what did we sell?")


def test_an_account_without_cards_gets_no_block_and_is_not_asked_again(platform, team):
    platform.cards = (403, {"error": "not switched on"})
    assert asked(team, "what did we sell?") == ""
    assert team.start("and refunds?") is None


def test_tables_without_a_card_yet_are_searched_again_the_next_turn(platform, team):
    # The service answers 404 while none of the tables has been described.
    platform.cards = (404, {"error": "no card for any of orders"})
    assert asked(team, "what did we sell?") == ""
    platform.cards = (200, {"cards": json.dumps(card("orders", CENTS))})
    assert f"- {CENTS}" in asked(team, "and refunds?")


def test_a_long_message_is_searched_by_its_start_and_its_end(platform, team):
    platform.cards = (200, {"cards": json.dumps(card("orders"))})
    asked(team, "first " + "x" * 9_000 + " last")
    question = platform.card_questions[0]["question"]
    assert question.startswith("first") and question.endswith("last") and len(question) <= table_context.QUESTION_CHARS + 1


def with_columns(c: dict, *columns: dict) -> dict:
    return {**c, "schema": list(columns)}


def all_judged(cards: list[dict]) -> dict[str, set[str]]:
    """Every column of `cards`, as if the note named them all."""
    return {c["table"]: {col["name"] for col in c.get("schema", [])} for c in cards}


def note(tables: str, columns: str = "") -> str:
    """A note as the service writes it (agent-apis ask/src/ask/card_rank.rs)."""
    text = f"Notes for this question - the tables ranked for it, most relevant first: {tables}."
    return text + (f"{table_context.NOTE_COLUMNS}{columns}." if columns else "")


def test_each_tables_columns_follow_its_rules():
    """The columns the card carries reach the model with the rules, so it
    need not ask for them: name, kind and what each holds; a vector by what
    it embeds."""
    cards = [with_columns(card("policies", "Group rows by id and order by chunk."),
                          {"name": "id", "type": "LargeUtf8", "description": "The document's id"},
                          {"name": "chunk", "type": "Int32", "description": "Order of the part in its document"},
                          {"name": "emb", "type": "FixedSizeList(768 x Float32)", "embedded_from": ["title", "content"]})]
    block = render(cards, all_judged(cards))
    assert "Columns of `policies`: `id` (text): The document's id; `chunk` (int): Order of the part in its document; " \
           "`emb` (vector of title, content)" in block
    assert block.index("Group rows by id") < block.index("Columns of `policies`")
    # Every column fits, so none is counted with the call that lists it.
    assert "more: infino_describe_columns" not in block


def test_columns_that_do_not_fit_are_counted_with_the_call_that_lists_them():
    wide = [{"name": f"c{i}", "type": "Utf8", "description": "x" * 100} for i in range(400)]
    cards = [with_columns(card("logs"), *wide)]
    block = render(cards, all_judged(cards))
    assert len(block) <= table_context.MAX_CHARS
    assert "more: infino_describe_columns with table `logs` and your question." in block
    assert "`c0` (text)" in block


@pytest.mark.parametrize("size", [10, 300, 900])
def test_the_block_with_columns_fits_its_budget(size):
    names = [f"t{i}" for i in range(table_context.TABLES_SHOWN)]
    cols = [{"name": f"col{i}", "type": "Int64", "description": "y" * size} for i in range(60)]
    cards = [with_columns(card(t, *(f"{t} {i} " + "x" * size for i in range(10))), *cols) for t in names]
    block = render(cards, all_judged(cards))
    assert len(block) <= table_context.MAX_CHARS


@pytest.mark.parametrize("size", [100, 300, 900, 2_000])
def test_a_table_whose_columns_do_not_fit_still_names_the_call(size):
    # The rules fill the budget, so some tables have room for no column at
    # all: each still names the call that lists its columns.
    names = [f"t{i}" for i in range(table_context.TABLES_SHOWN)]
    cols = [{"name": f"col{i}", "type": "Int64", "description": "y" * size} for i in range(60)]
    cards = [with_columns(card(t, *(f"{t} {i} " + "x" * size for i in range(10))), *cols) for t in names]
    block = render(cards, all_judged(cards))
    assert len(block) <= table_context.MAX_CHARS
    for t in names:
        assert f"Columns of `{t}`" in block
        assert f"infino_describe_columns with table `{t}` and your question." in block



def test_only_the_columns_the_note_names_follow():
    """The block lists the columns the service judged the message needs, in
    the card's order, and points at the call for the others; a table the
    note names none for gets no column line."""
    cards = [with_columns(card("policies"),
                          {"name": "id", "type": "LargeUtf8", "description": "The document's id"},
                          {"name": "chunk", "type": "Int32"},
                          {"name": "content", "type": "LargeUtf8", "description": "The policy text"}),
             with_columns(card("owners"), {"name": "name", "type": "Utf8"})]
    block = render(cards, {"policies": {"content", "id"}})
    assert "Columns of `policies`: `id` (text): The document's id; `content` (text): The policy text" in block
    assert "`chunk`" not in block and "Columns of `owners`" not in block
    assert table_context.PREAMBLE in block


def test_no_column_follows_when_the_note_names_none():
    cards = [with_columns(card("orders", CENTS), {"name": "id", "type": "Int64"})]
    block = render(cards)
    assert "Columns of" not in block and f"- {CENTS}" in block
    assert table_context.RULES_PREAMBLE in block


def test_the_note_names_the_columns_per_table():
    assert table_context.judged_columns(note("policies, owners", "policies: content, id; owners: name")) == {
        "policies": {"content", "id"}, "owners": {"name"}}
    assert table_context.judged_columns(note("policies")) == {}
    assert table_context.judged_columns(None) == {}


def test_the_columns_come_from_the_services_note(platform, team):
    c = with_columns(card("orders", CENTS), {"name": "id", "type": "Int64"}, {"name": "total", "type": "Int64"})
    platform.cards = (200, {"cards": json.dumps(c), "note": note("orders", "orders: total")})
    block = asked(team, "what did we sell?")
    assert "Columns of `orders`: `total` (int)" in block and "`id`" not in block
    platform.cards = (200, {"cards": json.dumps(c), "note": note("orders")})
    assert "Columns of" not in asked(team, "and refunds?")

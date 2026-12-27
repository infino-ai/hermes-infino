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


def test_the_block_sends_the_model_to_ask_before_the_columns():
    """The server's instructions say ask first; the block, read after them, says the same."""
    block = render([card("orders")])
    assert -1 < block.index("infino_ask") < block.index("infino_describe_columns")

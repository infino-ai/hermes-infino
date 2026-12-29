"""The team's tables a question needs, put in front of the model before its first call.

A table's card says what its rows are and carries the rules for reading it:
what the data cannot say about itself, such as how rows are counted or how a
value is written in an answer. The model gets a card only by asking for one,
and a question that names its table, or looks easy, is answered without
asking. So a turn's recall also searches the team database's own tables for
the turn's message, with the search behind `infino_describe_columns`, and the
block says, for the best few, what a row is, the rules and the columns.

Each card the search returns carries its columns, and the service's note
names the ones its ranking judged the question needs. The block lists those
after the rules, as far as the budget reaches, so the model has them without
having to ask; the table's other columns are one `infino_describe_columns`
call away. A table the note names no column for gets no column line. What
does not fit is named with the call that returns it. The plugin's own tables
(tables.py) are not searched, since instructions.py says how they are laid
out.

A search that fails or is late says so in the block, with the call that
returns what is missing: a model that is not told answers as if there were no
rules. There is no block when there is nothing to show: an account without
cards (the service answers 403) is not asked again, and while none of the
tables has a card yet (404) the next turn asks again.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from . import tables
from .client import InfinoClient, InfinoError

logger = logging.getLogger(__name__)

# The most tables the block describes, best first.
TABLES_SHOWN = 3
# The character budget the block is packed into.
MAX_CHARS = 8_000
# Characters of a table's own description.
ABOUT_CHARS = 300
# Characters of a column's description in the block.
COLUMN_CHARS = 120
# Characters of the message searched with: its start and its end, since a long
# message may name its table in either.
QUESTION_CHARS = 3_000
# Seconds the search gets, from the turn's start: under Hermes's 8 s prefetch
# timeout, past which it would drop the memories too.
BUDGET_S = 7.0
# Seconds a listing of the database's tables stands.
TABLES_TTL_S = 300.0
# What the service answers an account that has no cards.
NOT_ENABLED = 403
# What it answers while none of the tables asked about has a card yet.
NO_CARD_YET = 404

HEADING = "## Tables for this question (Infino)"
RULES_PREAMBLE = ("The tables of the team's Infino database a search ranked best for this message, and the rules for "
                  "reading them. The rules are the team's own: follow them when you query these tables and when you "
                  "write the answer, unless the message says otherwise. infino_describe_columns with a table and "
                  "your question returns its columns.")
PREAMBLE = ("The tables of the team's Infino database a search ranked best for this message, and the rules for "
            "reading them. The rules are the team's own: follow them when you query these tables and when you "
            "write the answer, unless the message says otherwise. The columns this message needs follow; "
            "infino_describe_columns with a table and your question returns the others.")
# What the service's note puts before the columns its ranking judged the
# question needs: "<tables>. The columns judged to hold what it asks:
# t: a, b; u: c." (agent-apis ask/src/ask/card_rank.rs, NOTE_COLUMNS).
NOTE_COLUMNS = " The columns judged to hold what it asks: "
MISSING = ("The search for the tables this message needs did not answer, so their rules are not shown here. Call "
           "infino_describe_columns with your question before your first query.")

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="infino-tables")


def _searched(message: str) -> str:
    if len(message) <= QUESTION_CHARS:
        return message
    half = QUESTION_CHARS // 2
    return f"{message[:half]}\n{message[-half:]}"


def _clip(text: str, chars: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= chars else text[:chars].rstrip() + "…"


def judged_columns(note: Optional[str]) -> dict[str, set[str]]:
    """Per table, the columns the service's ranking judged the message needs,
    read from its `note`; empty when the note names none."""
    if not note or NOTE_COLUMNS not in note:
        return {}
    judged: dict[str, set[str]] = {}
    for part in note.split(NOTE_COLUMNS, 1)[1].strip().removesuffix(".").split("; "):
        table, sep, names = part.partition(": ")
        if sep:
            judged[table.strip()] = {n.strip() for n in names.split(", ") if n.strip()}
    return judged


def render(cards: list[dict[str, Any]], judged: Optional[dict[str, set[str]]] = None) -> str:
    """The block for `cards`, best first; empty when there are none. A rule
    several tables share is given once, naming them. Each table's columns in
    `judged` (see [`judged_columns`]) follow the rules; a table with none gets
    no column line. What does not fit is named, never left out in silence."""
    judged = judged or {}
    cards = [c for c in cards if c.get("table")][:TABLES_SHOWN]
    if not cards:
        return ""
    lines, of_rule = [], {}
    for card in cards:
        source = card.get("data_source") or {}
        about = _clip(str(source.get("context") or source.get("description") or ""), ABOUT_CHARS)
        lines.append(f"- `{card['table']}`" + (f": {about}" if about else ""))
        for rule in source.get("rules") or []:
            of_rule.setdefault(" ".join(str(rule).split()), []).append(card["table"])
    if of_rule:
        lines.append("Rules:")
    # The heading, the preamble, each line's newline and room for the lines
    # naming what was cut all count against the budget. A table whose columns
    # do not fit keeps the line naming the call that lists them.
    more = "More rules did not fit: call infino_describe_columns with the table for all of them ({})."
    entries = [_column_entries(card, judged.get(card["table"], set())) for card in cards]
    kept = [_columns_fallback(card, entries[i]) for i, card in enumerate(cards)]
    reserve = (len(more.format(", ".join(c["table"] for c in cards))) + 1
               + sum(len(line) + 1 for line in kept if line))
    preamble = PREAMBLE if any(entries) else RULES_PREAMBLE
    used, cut = len(HEADING) + len(preamble) + 2 + sum(len(line) + 1 for line in lines), []
    for rule, named in of_rule.items():
        scope = "" if len(named) == len(cards) else f"[{', '.join(named)}] "
        line = f"- {scope}{rule}"
        if used + len(line) + 1 + reserve > MAX_CHARS:
            cut += [t for t in dict.fromkeys(named) if t not in cut]
            continue
        lines.append(line)
        used += len(line) + 1
    if cut:
        lines.append(more.format(", ".join(cut)))
        used += len(lines[-1]) + 1
    for i, card in enumerate(cards):
        after = sum(len(line) + 1 for line in kept[i + 1:] if line)
        line, used = _columns_line(card, entries[i], MAX_CHARS - used, after)
        if line:
            lines.append(line)
    return f"{HEADING}\n{preamble}\n" + "\n".join(lines)


def _short_type(kind: str) -> str:
    kind = str(kind)
    for prefix, short in (("LargeUtf8", "text"), ("Utf8", "text"), ("Int", "int"), ("UInt", "int"),
                          ("Float", "float"), ("Decimal", "decimal"), ("Boolean", "bool"),
                          ("Timestamp", "timestamp"), ("Date", "date"), ("List", "list"), ("LargeList", "list")):
        if kind.startswith(prefix):
            return short
    return kind


def _column_entries(card: dict[str, Any], keep: set[str]) -> list[str]:
    """The card's columns named in `keep`, as the block names them, in the
    card's order."""
    entries = []
    for column in card.get("schema") or []:
        name = column.get("name")
        if not name or name not in keep:
            continue
        kind = str(column.get("type") or "")
        if kind.startswith("FixedSizeList"):
            source = column.get("embedded_from") or []
            entries.append(f"`{name}` (vector" + (f" of {', '.join(source)})" if source else ")"))
            continue
        about = _clip(str(column.get("description") or ""), COLUMN_CHARS)
        entries.append(f"`{name}` ({_short_type(kind)})" + (f": {about}" if about else ""))
    return entries


def _columns_tail(table: str) -> str:
    return "... {} more: infino_describe_columns with table `" + table + "` and your question."


def _columns_fallback(card: dict[str, Any], entries: list[str]) -> str:
    """The line a table keeps when none of its columns fits: the call that
    lists them, so they are named as missing, never dropped in silence."""
    if not entries:
        return ""
    return f"Columns of `{card['table']}`: " + _columns_tail(card["table"]).format(len(entries))


def _columns_line(card: dict[str, Any], entries: list[str], room: int, reserve: int = 0) -> tuple[str, int]:
    """The line listing `entries` in the order the card gives them (the
    question's first), within `room` characters, and the budget used after it.
    A vector column is named by what it embeds. Columns that do not fit are
    counted, with the call that lists them; `reserve` characters stay free
    after the line for the tables that follow."""
    table = card["table"]
    if not entries:
        return "", MAX_CHARS - room
    head = f"Columns of `{table}`: "
    tail = _columns_tail(table)
    shown: list[str] = []
    for i, entry in enumerate(entries):
        rest = len(entries) - i - 1
        needed = (len(head) + len("; ".join(shown + [entry]))
                  + (len(tail.format(rest)) + 1 if rest else 0) + 1)
        if needed + reserve > room:
            break
        shown.append(entry)
    if not shown:
        line = _columns_fallback(card, entries)
    else:
        line = head + "; ".join(shown)
        if len(shown) < len(entries):
            line += " " + tail.format(len(entries) - len(shown))
    return line, MAX_CHARS - room + len(line) + 1


class TableContext:
    """Searches one team database's tables for a turn's message."""

    def __init__(self, cloud: InfinoClient, database: str) -> None:
        self._cloud = cloud
        self._database = database
        self._names: Optional[list[str]] = None
        self._listed_at = 0.0
        self._no_cards = False  # the service said it has none for this account

    def _own_tables(self) -> list[str]:
        if self._names is None or time.monotonic() - self._listed_at > TABLES_TTL_S:
            plugins = {*tables.ALL, *tables.CLOUD_ONLY}
            self._names = [t for t in self._cloud.list_tables(self._database) if t and t not in plugins]
            self._listed_at = time.monotonic()
        return self._names

    def _search(self, message: str) -> str:
        names = self._own_tables()
        if not names:
            return ""
        answer = self._cloud.table_cards(self._database, names, _searched(message))
        cards = json.loads(answer["cards"])
        # One card alone comes as itself, several as a list. Columns follow
        # only where the note names them for the message.
        return render(cards["tables"] if "tables" in cards else [cards],
                      judged_columns(answer.get("note")))

    def start(self, message: str):
        """Begin the search; `finish` waits for it, so memory is recalled meanwhile."""
        if self._no_cards:
            return None
        return _pool.submit(self._search, message), time.monotonic() + BUDGET_S

    def finish(self, started) -> str:
        if started is None:
            return ""
        search, deadline = started
        try:
            return search.result(timeout=max(0.0, deadline - time.monotonic()))
        except InfinoError as e:
            if e.status == NOT_ENABLED:
                logger.info("infino: this account has no table cards")
                self._no_cards = True
                return ""
            if e.status == NO_CARD_YET:
                logger.info("infino: none of the tables of %s has a card yet", self._database)
                return ""
            logger.warning("infino: the search for the tables a message needs failed: %s", e)
        except Exception as e:
            logger.warning("infino: the search for the tables a message needs did not answer: %s", e or "timed out")
        return f"{HEADING}\n{MISSING}"

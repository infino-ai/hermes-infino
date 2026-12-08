"""The tables hermes-infino keeps in each team (and personal) database:
everything the team's agents remember, say, do and share.

- `memory`: what the team (or a person) should know. Its embedding column is
  filled by the platform on append from `content`, so recall runs hybrid
  (keyword + vector) search with the query embedded server-side (or by this
  machine, where the platform embeds nothing: below).
- `conversations`: every message of every session, with the tool calls an
  assistant message made and each tool's result in their own columns, so
  the facts read from `content` come from what people and agents said, not
  from tool plumbing, while the results stay searchable. In the cloud a
  long one goes as chunks (`chunks.py`): rows sharing the message's
  `row_id`, numbered by `chunk`; with INFINO_EMBED_TRANSCRIPTS on, the
  platform embeds `content` and `tool_result`.
- `traces`: every model call and tool call; with INFINO_EMBED_TRANSCRIPTS on,
  the platform embeds each call's `args` and `result` in the cloud.
- `skills`: the team's shared skills, one row per published version.
- `forgotten`: the ids of the rows a forget deleted from the cloud, so a
  machine whose rows a teammate forgot, every one, can tell that from a
  dropped table (`mirror.py`). Cloud only: nothing on this machine.

`conversations` and `traces` share `session_id` and `turn_id`, the grain a
question joins them on: one turn is one user message, what answered it, and
the model and tool calls that produced it.

Times are milliseconds since the epoch in an `i64`, which the JSON append
path takes as a plain number. Keyword-indexed columns are `large_utf8`, as
the platform requires.

Every row carries a `row_id` (a UUID), and `stored_ms`, stamped just before
the row commits to the local database. (`stored_ms`, `row_id`) is the order
the cloud is caught up in (`mirror.py`): commit order, whichever process
wrote the row, where `created_ms` (when the thing happened) is not.

The same tables exist in two places: the local database (the engine's Python
binding, under the profile's home), always; and the team's cloud database,
once signed in. They differ in one column: locally, `memory.embedding` is a
384-dimension vector this machine computes (`embed.py`); in the cloud it is
the platform's embedding column, which the platform fills from `content`.

An account the platform embeds nothing for (a trial account, or a deployment
with no embedding server) gets each cloud table with `local_embedding`
instead: a plain 384-dimension vector column, cosine-indexed, which this
machine fills from the same columns with its own model before a row goes up,
and which recall searches with a query vector embedded here. It has a name of
its own because a schema read shows the two alike (a vector), and every
client must know which kind a table has: whether to send the platform the
question's text or a vector. One table holds one model's vectors, so every
machine writing to it embeds with the same model (`embed.MODEL`).

A person's own database, on this machine and in the cloud, has `PERSONAL`
of them: their memory, and the conversations and traces kept personal.
"""

import logging

from . import embed
from .client import InfinoClient, InfinoError

logger = logging.getLogger(__name__)

MEMORY = "memory"
CONVERSATIONS = "conversations"
TRACES = "traces"
SKILLS = "skills"
# Earlier versions of memories (see SUPERSEDED below).
HISTORY = "memory_history"
ALL = (MEMORY, CONVERSATIONS, TRACES, SKILLS, HISTORY)

# The column the platform embeds, and the column it embeds from.
EMBEDDING_COLUMN = "embedding"
# The column this machine embeds instead, where the platform embeds nothing.
LOCAL_EMBEDDING_COLUMN = "local_embedding"
MEMORY_TEXT_COLUMN = "content"
ROW_ID = "row_id"
STORED = "stored_ms"
# A memory's group chat (chats.py): kept for that chat and recalled only there.
# On a conversation or trace row, the chat it was said or made in
# (privacy.transcript_chat): what a shared chat's Infino tools may read of
# those tables (scoping.py).
CHAT = "chat"
# The earlier versions of memories, kept in a table of their own beside
# `memory` (backend.supersede_rows): a memory Hermes replaced, or consolidated
# away in one batch with what replaced it, is copied here with when it was
# superseded, what superseded it (empty when nothing names it, or when the
# replacement was written for another chat) and the row it was. `memory`
# itself holds current memories only, exactly as before, so nothing that
# reads it changes, and a version that does not know this table never sees
# or deletes it.
SUPERSEDED = "superseded_ms"
SUPERSEDED_BY = "superseded_by"
PRIOR_ROW_ID = "prior_row_id"
# Which chunk of a long message a `conversations` row holds (chunks.py).
CHUNK = "chunk"

MEMORY_SCHEMA = [
    {"name": ROW_ID, "type": "utf8"},
    {"name": STORED, "type": "i64"},
    {"name": "content", "type": "large_utf8"},
    {"name": "scope", "type": "utf8"},          # team | personal
    {"name": "author", "type": "utf8"},         # who the memory came from
    {"name": "profile", "type": "utf8"},        # the Hermes profile that wrote it
    {"name": "session_id", "type": "utf8"},
    {"name": "origin", "type": "utf8"},         # remember | builtin:memory | builtin:user
    {"name": CHAT, "type": "utf8"},             # the group chat it is kept for ("" or null: the team's or the person's)
    {"name": "created_ms", "type": "i64"},
    {"name": EMBEDDING_COLUMN, "type": "embedding", "source": [MEMORY_TEXT_COLUMN], "nullable": False},
]
# No vector index is declared: the platform indexes an embedding column
# (cosine) by itself and refuses a declaration for one.
MEMORY_INDEXES = {"fts": [MEMORY_TEXT_COLUMN]}

# `memory`'s columns, with when it was superseded, what superseded it, and the
# row it was; in the cloud an earlier version is embedded as a memory is, so
# recall finds it by meaning as well as by its words.
HISTORY_SCHEMA = [f for f in MEMORY_SCHEMA if f["type"] != "embedding"] + [
    {"name": SUPERSEDED, "type": "i64"},
    {"name": SUPERSEDED_BY, "type": "large_utf8"},
    {"name": PRIOR_ROW_ID, "type": "utf8"},
    {"name": EMBEDDING_COLUMN, "type": "embedding", "source": [MEMORY_TEXT_COLUMN], "nullable": False},
]
HISTORY_INDEXES = {"fts": [MEMORY_TEXT_COLUMN]}

# The rows forgets deleted from the cloud, one row each, written before the
# delete: the table it was in, its `row_id`, and when. A table dropped and
# made again loses this machine's rows and has none of them here; a forget
# of them has. It is in the same database as the rows, so a database dropped
# and made again loses both. Ids only: never what was forgotten.
FORGOTTEN = "forgotten"
FORGOTTEN_FROM = "forgotten_from"
FORGOTTEN_MS = "forgotten_ms"
FORGOTTEN_SCHEMA = [
    {"name": FORGOTTEN_FROM, "type": "utf8"},
    {"name": ROW_ID, "type": "utf8"},
    {"name": FORGOTTEN_MS, "type": "i64"},
]
FORGOTTEN_INDEXES: dict = {}

CONVERSATIONS_SCHEMA = [
    {"name": ROW_ID, "type": "utf8"},
    {"name": STORED, "type": "i64"},
    {"name": "session_id", "type": "utf8"},
    {"name": "turn_id", "type": "utf8"},       # the turn the message belongs to, as in `traces`
    {"name": "seq", "type": "i64"},             # position in the session's message list
    {"name": "role", "type": "utf8"},           # user | assistant | tool
    {"name": "content", "type": "large_utf8"},  # what the person or the agent said
    {"name": "tool_name", "type": "utf8"},      # assistant: the tools it called; tool: the tool that answered
    {"name": "tool_args", "type": "large_utf8"},    # assistant: the calls' arguments, as JSON
    {"name": "tool_result", "type": "large_utf8"},  # tool: what the tool returned
    {"name": "author", "type": "utf8"},
    {"name": "profile", "type": "utf8"},
    {"name": "platform", "type": "utf8"},
    {"name": CHAT, "type": "utf8"},             # the chat it was said in (privacy.transcript_chat)
    {"name": "created_ms", "type": "i64"},
    {"name": CHUNK, "type": "i64"},             # which chunk of a long message (chunks.py); 0 or null for the first
    {"name": EMBEDDING_COLUMN, "type": "embedding", "source": ["content", "tool_result"], "nullable": False},
]
CONVERSATIONS_INDEXES = {"fts": ["content", "tool_result"]}

TRACES_SCHEMA = [
    {"name": ROW_ID, "type": "utf8"},
    {"name": STORED, "type": "i64"},
    {"name": "session_id", "type": "utf8"},
    {"name": "turn_id", "type": "utf8"},
    {"name": "request_id", "type": "utf8"},
    {"name": "kind", "type": "utf8"},           # model | tool
    {"name": "name", "type": "large_utf8"},     # model id, or tool name (keyword-indexed: large_utf8)
    {"name": "model", "type": "utf8"},          # the model id, on model calls only
    {"name": "tool", "type": "utf8"},           # the tool name, on tool calls only
    {"name": "provider", "type": "utf8"},
    {"name": "status", "type": "utf8"},
    {"name": "error", "type": "large_utf8"},
    {"name": "duration_ms", "type": "f64"},
    {"name": "input_tokens", "type": "i64"},    # the whole prompt, cached tokens included
    {"name": "output_tokens", "type": "i64"},
    {"name": "cached_tokens", "type": "i64"},   # of input_tokens, read from or written to the prompt cache
    {"name": "args", "type": "large_utf8"},
    {"name": "result", "type": "large_utf8"},
    {"name": "author", "type": "utf8"},         # who the turn was for, as in `conversations`
    {"name": "profile", "type": "utf8"},
    {"name": CHAT, "type": "utf8"},             # the chat the call was made in, as in `conversations`
    {"name": "created_ms", "type": "i64"},
    {"name": EMBEDDING_COLUMN, "type": "embedding", "source": ["args", "result"], "nullable": False},
]
TRACES_INDEXES = {"fts": ["name", "result"]}

SKILLS_SCHEMA = [
    {"name": ROW_ID, "type": "utf8"},
    {"name": STORED, "type": "i64"},
    {"name": "name", "type": "utf8"},           # the skill's name, as Hermes names it
    {"name": "description", "type": "large_utf8"},
    {"name": "content", "type": "large_utf8"},  # the whole SKILL.md
    {"name": "author", "type": "utf8"},
    {"name": "profile", "type": "utf8"},
    {"name": "created_ms", "type": "i64"},      # the newest row of a name is its current version
    {"name": EMBEDDING_COLUMN, "type": "embedding", "source": ["description", "content"], "nullable": False},
]
SKILLS_INDEXES = {"fts": ["description", "content"]}

# The tables embedded only with INFINO_EMBED_TRANSCRIPTS on (config): by far
# the largest, every message and tool result, whose embedding load grows with
# every turn, and whose sync an embedding outage would hold up. Off, they are
# made keyword-only. A table keeps the kind it was made with.
TRANSCRIPTS = (CONVERSATIONS, TRACES)


def keyword_only(schema: list[dict]) -> list[dict]:
    """`schema` without its embedding column."""
    return [f for f in schema if f["type"] != "embedding"]


def embedding_source(schema: list[dict]) -> list[str]:
    """The columns `schema`'s embedding column is embedded from ([] for none)."""
    return next((list(f["source"]) for f in schema if f["type"] == "embedding"), [])


def embedding_text(table: str, row: dict) -> str:
    """The text a row of `table` is embedded from: its embedding source
    columns' values, those it has, a line apart."""
    return "\n".join(str(row[c]) for c in embedding_source(TEAM_TABLES[table][0]) if row.get(c))


def locally_embedded(schema: list[dict], indexes: dict) -> tuple[list[dict], dict]:
    """`schema` and `indexes` with the platform's embedding column replaced by
    LOCAL_EMBEDDING_COLUMN, which this machine fills: a vector the width of
    the local model's, never null (the engine allows no null vector), indexed
    by cosine as the platform indexes its own."""
    out = [f for f in schema if f["type"] != "embedding"]
    out.append({"name": LOCAL_EMBEDDING_COLUMN, "type": "vector", "dim": embed.DIM, "nullable": False})
    vector = [*indexes.get("vector", []), {"column": LOCAL_EMBEDDING_COLUMN, "dim": embed.DIM, "metric": "cosine"}]
    return out, {**indexes, "vector": vector}


# The statuses create_table refuses an embedding column with, its message
# saying "embedding": no embedding server on the deployment, or a worker
# built without embedding columns (400); none for this account (403). The
# table is then made with LOCAL_EMBEDDING_COLUMN.
NO_EMBEDDING_STATUSES = (400, 403)

TEAM_TABLES = {
    MEMORY: (MEMORY_SCHEMA, MEMORY_INDEXES),
    CONVERSATIONS: (CONVERSATIONS_SCHEMA, CONVERSATIONS_INDEXES),
    TRACES: (TRACES_SCHEMA, TRACES_INDEXES),
    SKILLS: (SKILLS_SCHEMA, SKILLS_INDEXES),
    HISTORY: (HISTORY_SCHEMA, HISTORY_INDEXES),
}
# Tables a cloud database may lack without holding up the others: one that
# cannot be made there (a key that may not create tables) keeps its own rows
# on this machine, and every other table syncs as before (ensure_optional).
OPTIONAL = (HISTORY,)
# Tables the cloud databases have and this machine does not (no rows of
# them are kept or pushed here): optional too, made as OPTIONAL are.
CLOUD_ONLY = {FORGOTTEN: (FORGOTTEN_SCHEMA, FORGOTTEN_INDEXES)}
# A person's own database holds their personal memory and its history, and
# the conversations and traces kept personal (privacy.py): a personal
# profile's, a personal scheduled job's, a chat a personal job's output went to.
PERSONAL = (MEMORY, CONVERSATIONS, TRACES, HISTORY)
PERSONAL_TABLES = {t: TEAM_TABLES[t] for t in PERSONAL}
# Columns a table made by an earlier version may lack, and that are never
# added to it by a schema change: the platform adds a column the first time
# an append carries it, typed from its values, with no more than the key's
# write access, where a schema change takes a key that may manage the
# database. Rows without one read it as null. `chunk` is carried only by a
# long message's chunks, so a table without it takes every other row as before.
# `chat` is carried by every row this version writes to `conversations` and
# `traces`; until a table has it, a shared chat's tools read none of its rows
# (scoping.py), and the first append adds it.
ADDED_BY_APPEND = {CONVERSATIONS: (CHUNK, CHAT), TRACES: (CHAT,)}


def _missing(table: str, schema: list[dict], have: set[str]) -> list[dict]:
    """The columns of `schema` a cloud table with columns `have` lacks and
    needs added before rows go to it: never its embedding column (made with
    the table, or never), nor one an append adds (ADDED_BY_APPEND)."""
    by_append = ADDED_BY_APPEND.get(table, ())
    return [f for f in schema if f["type"] != "embedding" and f["name"] not in have and f["name"] not in by_append]


def _make(client: InfinoClient, database: str, table: str, schema: list[dict], indexes: dict) -> None:
    """Create `table` unless it exists; with LOCAL_EMBEDDING_COLUMN in place
    of its embedding column where the platform embeds nothing."""
    try:
        client.ensure_table(database, table, schema, indexes)
    except InfinoError as e:
        embedded = any(f["type"] == "embedding" for f in schema)
        if not embedded or e.status not in NO_EMBEDDING_STATUSES or "embedding" not in e.message:
            raise
        logger.info("infino: the platform embeds nothing for %s (%s), so %s is made with %s, which this machine "
                    "fills", database, e, table, LOCAL_EMBEDDING_COLUMN)
        client.ensure_table(database, table, *locally_embedded(schema, indexes))


def sql_string(value: str) -> str:
    """A SQL string literal."""
    return "'" + value.replace("'", "''") + "'"


def session_sql(session: str) -> str:
    """The statement that reads a whole session back, in order; `session` is
    its id as a SQL literal."""
    return ("SELECT seq, chunk, role, content, tool_name, tool_args, tool_result FROM conversations "
            f"WHERE session_id = {session} ORDER BY seq, {CHUNK}")


def chat_predicate(visible: tuple[str, ...]) -> str:
    """Rows of the chats in `visible`, "" standing for no chat (null or empty)."""
    terms = [f"{CHAT} IS NULL OR {CHAT} = ''" if c == "" else f"{CHAT} = {sql_string(c)}" for c in visible]
    return "(" + " OR ".join(terms) + ")"


class OutdatedTable(Exception):
    """A cloud table lacks a column this version writes, and it could not be added."""


def ensure_all(client: InfinoClient, database: str, personal: bool = False,
               embed_transcripts: bool = False) -> set[str]:
    """Create the database and its tables unless they exist; the tables this
    machine embeds for (LOCAL_EMBEDDING_COLUMN). Where the platform cannot
    fill an embedding column (no embedding server on the deployment, or none
    for the account), each table is made with that column instead.

    A table that exists must have every column this version writes: a row
    pushed into a `memory` without its `chat` would read as the whole team's
    memory. A missing column is added (nullable: the rows already there read
    it as null). When the platform refuses that - a key that may not manage
    the database - the table is refused by name, and the mirror pushes
    nothing to the database until it is fixed: every row stays on this
    machine meanwhile. A column an append adds (ADDED_BY_APPEND) is never
    asked for: it holds up nothing, whatever the key may do.

    TRANSCRIPTS are made keyword-only unless `embed_transcripts`
    (INFINO_EMBED_TRANSCRIPTS); one already made keeps its kind."""
    client.ensure_database(database)
    local: set[str] = set()
    for table, (schema, indexes) in (PERSONAL_TABLES if personal else TEAM_TABLES).items():
        if table in OPTIONAL:
            continue  # made on its own (ensure_optional): it never holds up these
        if table in TRANSCRIPTS and not embed_transcripts:
            schema = keyword_only(schema)
        _make(client, database, table, schema, indexes)
        have = set(client.column_names(database, table))
        if LOCAL_EMBEDDING_COLUMN in have:
            local.add(table)
        missing = _missing(table, schema, have)
        if not missing:
            continue
        try:
            client.add_columns(database, table, [{"name": f["name"], "type": f["type"], "nullable": True}
                                                 for f in missing])
        except InfinoError as e:
            names = ", ".join(f["name"] for f in missing)
            raise OutdatedTable(f"{database}.{table} has no {names}, and adding it was refused ({e}). Add it as a "
                                f"nullable column with a key that may manage {database}; until then nothing is "
                                f"pushed to {database}, and every row stays on this machine") from None
    return local


def ensure_optional(client: InfinoClient, database: str, table: str) -> bool:
    """Create one of OPTIONAL in `database` unless it exists, with every
    column this version writes; whether this machine embeds for it
    (LOCAL_EMBEDDING_COLUMN). Raises when it cannot be made: the caller
    keeps that table's rows on this machine, and the database's other tables
    are not held up. One of CLOUD_ONLY likewise."""
    schema, indexes = TEAM_TABLES[table] if table in TEAM_TABLES else CLOUD_ONLY[table]
    _make(client, database, table, schema, indexes)
    have = set(client.column_names(database, table))
    missing = _missing(table, schema, have)
    if missing:
        try:
            client.add_columns(database, table, [{"name": f["name"], "type": f["type"], "nullable": True}
                                                 for f in missing])
        except InfinoError as e:
            if e.status != 403:
                raise
            raise OutdatedTable(f"{database}.{table} has no {', '.join(f['name'] for f in missing)}, and this key "
                                f"may not add it: {e}") from e
    return LOCAL_EMBEDDING_COLUMN in have

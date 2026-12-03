"""Where the platform embeds nothing for the account (a trial account, or a
deployment with no embedding server), this machine embeds: each cloud table
is made with `local_embedding`, filled by the local model before a row goes
up, and recall sends the question as a vector embedded here. Until the model
is loaded, those rows wait here and recall searches the cloud by keyword."""

from __future__ import annotations

import threading

import pytest

from hermes_infino import backend, chunks, client, config, embed, mirror, recall, tables
from hermes_infino.local import PERSONAL_DB_DIR, LocalStore
from hermes_infino.mirror import Mirror

from .helpers import TEAM_DB, fake_embed, sign_in
from .test_chunks import fake_chunker, long_text


def make(tmp_path, platform) -> Mirror:
    state = config.state_dir(tmp_path)
    team, personal = LocalStore.under(state), LocalStore.under(state, PERSONAL_DB_DIR)
    team.ensure_tables(with_vectors=False)
    personal.ensure_tables(with_vectors=False, only=tables.PERSONAL)
    out = Mirror(sign_in(tmp_path, platform), team, personal)
    out.chunker = fake_chunker
    out.ensure_cloud_tables()
    return out


@pytest.fixture
def m(home, platform, tmp_path) -> Mirror:
    platform.no_embedder = True  # an account the platform embeds nothing for
    home.setenv("INFINO_EMBED_TRANSCRIPTS", "on")  # every table embedded, conversations and traces too
    return make(tmp_path, platform)


@pytest.fixture
def no_model(monkeypatch) -> list:
    """The local model not loaded yet; each load asked for is recorded, not run."""
    asked = []
    embed.use(None)
    monkeypatch.setattr(embed, "load_in_background", lambda then=None: asked.append(then))
    return asked


def vector(text: str) -> list[float]:
    return fake_embed([text])[0]


def test_every_table_is_made_with_a_vector_column_this_machine_fills(m, platform):
    for table in tables.ALL:
        schema = platform.schemas[(TEAM_DB, table)]
        assert all(f["type"] != "embedding" for f in schema)
        [column] = [f for f in schema if f["name"] == tables.LOCAL_EMBEDDING_COLUMN]
        assert column["type"] == "vector" and column["dim"] == embed.DIM and column["nullable"] is False
    assert m.embedded_here == {(TEAM_DB, t) for t in tables.ALL}


def test_conversations_and_traces_stay_keyword_only_unless_the_setting_embeds_them(home, platform, tmp_path):
    platform.no_embedder = True
    m = make(tmp_path, platform)
    assert m.embedded_here == {(TEAM_DB, t) for t in (tables.MEMORY, tables.HISTORY, tables.SKILLS)}
    m.local.append(tables.TRACES, [{tables.ROW_ID: "t1", "session_id": "s", "kind": "tool", "result": "ok"}])
    m.sync(wait=True)
    [trace] = platform.rows(TEAM_DB, tables.TRACES)
    assert tables.LOCAL_EMBEDDING_COLUMN not in trace


def test_a_platform_that_embeds_makes_its_own_column(home, platform, tmp_path):
    m = make(tmp_path, platform)
    assert m.embedded_here == set()
    assert tables.LOCAL_EMBEDDING_COLUMN not in m.client.column_names(TEAM_DB, tables.MEMORY)


def test_rows_go_up_with_the_local_models_vectors_of_the_columns_the_platform_would_embed(m, platform):
    m.local.append(tables.MEMORY, [{tables.ROW_ID: "m1", "content": "deploys freeze on Fridays", "scope": "team"}])
    m.local.append(tables.TRACES, [{tables.ROW_ID: "t1", "session_id": "s", "kind": "tool", "name": "grep",
                                    "args": "shard map", "result": "rebuilt under a lock"}])
    m.sync(wait=True)
    [memory] = platform.rows(TEAM_DB, tables.MEMORY)
    assert memory[tables.LOCAL_EMBEDDING_COLUMN] == vector("deploys freeze on Fridays")
    [trace] = platform.rows(TEAM_DB, tables.TRACES)
    assert trace[tables.LOCAL_EMBEDDING_COLUMN] == vector("shard map\nrebuilt under a lock")


def test_each_chunk_of_a_long_message_is_embedded_from_its_own_text(m, platform):
    m.local.append(tables.CONVERSATIONS, [{tables.ROW_ID: "long", "session_id": "s", "seq": 0, "role": "tool",
                                           "tool_name": "read_file", "tool_result": long_text()}])
    m.sync(wait=True)
    cloud = platform.rows(TEAM_DB, tables.CONVERSATIONS)
    assert [r[chunks.CHUNK_COLUMN] for r in cloud] == [0, 1, 2]
    assert [r[tables.LOCAL_EMBEDDING_COLUMN] for r in cloud] == [vector(r["tool_result"]) for r in cloud]


def test_a_load_carries_the_vectors(m, platform, monkeypatch):
    monkeypatch.setattr(mirror, "LOAD_JOB_MIN_ROWS", 2)
    monkeypatch.setattr(client, "LOAD_POLL_S", 0.0)
    m.local.append(tables.MEMORY, [{tables.ROW_ID: f"m{i}", "content": f"fact {i}", "scope": "team"}
                                   for i in range(3)])
    m.sync(wait=True)
    assert platform.loads == [(TEAM_DB, tables.MEMORY, 3)]
    assert all(r[tables.LOCAL_EMBEDDING_COLUMN] == vector(r["content"]) for r in platform.rows(TEAM_DB, tables.MEMORY))


def test_rows_wait_for_the_model_and_go_once_it_is_loaded(m, platform, no_model):
    ready = []
    m.when_model_ready = lambda: ready.append(True)
    m.local.append(tables.MEMORY, [{tables.ROW_ID: "m1", "content": "deploys freeze on Fridays", "scope": "team"}])
    m.sync(wait=True)  # not a failure: the rows wait, and the model is asked for
    assert platform.rows(TEAM_DB, tables.MEMORY) == [] and m.unpushed()
    assert m.last_error() == ""
    assert no_model and all(then is m.when_model_ready for then in no_model)
    embed.use(fake_embed)
    m.sync(wait=True)
    [row] = platform.rows(TEAM_DB, tables.MEMORY)
    assert row[tables.LOCAL_EMBEDDING_COLUMN] == vector("deploys freeze on Fridays")


def test_recall_sends_the_question_embedded_here(m, platform):
    m.local.append(tables.MEMORY, [{tables.ROW_ID: "m1", "content": "deploys freeze on Fridays", "scope": "team"}])
    m.sync(wait=True)
    rows = recall.Recaller([], m.client).search_cloud(TEAM_DB, "when do deploys freeze")
    assert [r["content"] for r in rows] == ["deploys freeze on Fridays"]
    [search] = platform.hybrid_bodies
    assert search["vector_field"] == tables.LOCAL_EMBEDDING_COLUMN and "vector_text" not in search
    assert search["vector_query"] == vector("when do deploys freeze")


def test_recall_searches_by_keyword_until_the_model_is_loaded(m, platform, no_model):
    recaller = recall.Recaller([], m.client)
    recaller.search_cloud(TEAM_DB, "when do deploys freeze")
    assert platform.hybrid_bodies == [] and no_model
    embed.use(fake_embed)
    recaller.search_cloud(TEAM_DB, "when do deploys freeze")  # not kept to keyword search
    assert [b["vector_field"] for b in platform.hybrid_bodies] == [tables.LOCAL_EMBEDDING_COLUMN]


def test_recall_on_a_table_the_platform_embeds_sends_the_questions_text(home, platform, tmp_path):
    m = make(tmp_path, platform)
    recall.Recaller([], m.client).search_cloud(TEAM_DB, "when do deploys freeze")
    [search] = platform.hybrid_bodies
    assert search["vector_field"] == tables.EMBEDDING_COLUMN
    assert search["vector_text"] == "when do deploys freeze" and "vector_query" not in search


def test_a_wait_for_the_model_ends_when_the_load_under_way_does(monkeypatch):
    embed.use(None)
    loaded = threading.Event()
    monkeypatch.setattr(embed, "_load", lambda: (loaded.wait(5), fake_embed)[1])
    assert embed.wait_ready(0.05) is None  # starts the load, which has not ended
    loaded.set()
    assert embed.wait_ready(5) is fake_embed


def test_a_sessions_end_waits_for_the_model_and_sends_the_rows_waiting_for_it(home, platform, tmp_path,
                                                                              monkeypatch):
    # A session shorter than the model's load (`hermes chat -q`) would leave
    # these rows every time: its end waits for the load, within its bound.
    platform.no_embedder = True
    b = backend.Backend(sign_in(tmp_path, platform))
    b.ensure_local()
    b.mirror.ensure_cloud_tables()
    embed.use(None)
    monkeypatch.setattr(embed, "_load", lambda: fake_embed)
    b.local.append(tables.MEMORY, [{tables.ROW_ID: "m1", "content": "deploys freeze on Fridays", "scope": "team"}])
    b._sync_at_end()
    [row] = platform.rows(TEAM_DB, tables.MEMORY)
    assert row[tables.LOCAL_EMBEDDING_COLUMN] == vector("deploys freeze on Fridays")

"""Graph upserts must roll back and merge provenance under concurrency."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from criba.intelligence.graph import SQLiteKnowledgeGraphStore


def test_failed_alias_never_leaves_partial_node(tmp_path):
    store = SQLiteKnowledgeGraphStore(tmp_path / "graph.sqlite")
    try:
        with pytest.raises((TypeError, ValueError)):
            store.upsert_node({"entity_id": "a", "label": "A", "aliases": [{"alias": "ok"}, None]})
        assert store.get_node("a") is None
        store.upsert_node({"entity_id": "b", "label": "B"})
    finally:
        store.close()
    reopened = SQLiteKnowledgeGraphStore(tmp_path / "graph.sqlite")
    try:
        assert reopened.node_ids() == ["b"]
    finally:
        reopened.close()


@pytest.mark.parametrize("edge", [False, True])
def test_concurrent_upsert_preserves_every_source(tmp_path, edge):
    path = tmp_path / "graph.sqlite"
    setup = SQLiteKnowledgeGraphStore(path)
    setup.upsert_node({"entity_id": "a", "label": "A"})
    setup.upsert_node({"entity_id": "b", "label": "B"})
    setup.close()
    count = 8
    barrier = threading.Barrier(count)

    def write(i):
        store = SQLiteKnowledgeGraphStore(path)
        try:
            barrier.wait(timeout=10)
            if edge:
                store.upsert_edge(
                    {"src": "a", "dst": "b", "relation": "USES", "source_doc_ids": [f"doc-{i}"]}
                )
            else:
                store.upsert_node({"entity_id": "a", "label": "A", "source_doc_ids": [f"doc-{i}"]})
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=count) as pool:
        list(pool.map(write, range(count)))
    check = SQLiteKnowledgeGraphStore(path)
    try:
        rows = check.neighbors("a") if edge else [check.get_node("a")]
        assert len(rows) == 1
        assert rows[0]["source_doc_ids"] == [f"doc-{i}" for i in range(count)]
    finally:
        check.close()


@pytest.mark.parametrize("bad_id", [None, "", "  ", 3, False])
def test_graph_rejects_invalid_entity_id(tmp_path, bad_id):
    store = SQLiteKnowledgeGraphStore(tmp_path / "graph.sqlite")
    try:
        with pytest.raises(ValueError):
            store.upsert_node({"entity_id": bad_id})
        assert store.stats()["nodes"] == 0
    finally:
        store.close()


@pytest.mark.parametrize("sources", ["doc-1", [""], [None], [1], None])
def test_graph_rejects_malformed_source_ids(tmp_path, sources):
    store = SQLiteKnowledgeGraphStore(tmp_path / "graph.sqlite")
    try:
        store.upsert_node({"entity_id": "a", "source_doc_ids": ["original"]})
        with pytest.raises(ValueError):
            store.upsert_node({"entity_id": "a", "source_doc_ids": sources})
        assert store.get_node("a")["source_doc_ids"] == ["original"]
    finally:
        store.close()


def test_archive_entity_update_preserves_edges_and_provenance(tmp_path):
    from criba.intelligence.storage import IntelligenceStore

    path = tmp_path / "graph.sqlite"
    store = IntelligenceStore(path)
    try:
        store.save_entity({"entity_id": "a", "label": "A", "source_doc_ids": ["first"]})
        store.save_entity({"entity_id": "b", "label": "B"})
        edge = {"src": "a", "dst": "b", "relation": "USES"}
        store.save_relation(edge | {"source_doc_ids": ["first"]})
        store.save_entity({"entity_id": "a", "label": "A", "source_doc_ids": ["second"]})
        assert len(store.neighbors("a")) == 1
        store.save_relation(edge | {"source_doc_ids": ["second"]})
        assert len(store.neighbors("a")) == 1
    finally:
        store.close()
    graph = SQLiteKnowledgeGraphStore(path)
    try:
        assert graph.get_node("a")["source_doc_ids"] == ["first", "second"]
        assert graph.neighbors("a")[0]["source_doc_ids"] == ["first", "second"]
    finally:
        graph.close()

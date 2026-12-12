from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from criba.storage import Storage


def _insert_session(store: Storage, session_id: str = "session-1") -> None:
    with store.connect() as con:
        con.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                "2026-09-21T00:00:00+00:00",
                "query-hash",
                "query",
                "current-1",
                "ACTIVATED",
                "{}",
                "{}",
                "[]",
            ),
        )


def test_record_decision_preserves_and_appends_evidence_across_reopen(tmp_path) -> None:
    db = tmp_path / "decisions.sqlite3"
    store = Storage(db)
    _insert_session(store)

    first = store.record_decision("session-1", "ADOPTAR", {"same": "first"})
    second = store.record_decision("session-1", "ADOPTAR", {"same": "second"})

    reopened = Storage(db).get("session-1")
    assert reopened["status"] == "ADOPTAR"
    assert [item["id"] for item in reopened["evidence"]] == [first["id"], second["id"]]
    assert [item["evidence"] for item in reopened["evidence"]] == [
        {"same": "first"},
        {"same": "second"},
    ]


def test_record_decision_accepts_empty_object_and_rejects_none(tmp_path) -> None:
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store)

    entry = store.record_decision("session-1", "ADOPTAR", {})
    assert entry["evidence"] == {}

    with pytest.raises(ValueError, match="evidence"):
        store.record_decision("session-1", "ADOPTAR", None)  # type: ignore[arg-type]


def test_record_decision_rolls_back_insert_when_session_update_fails(tmp_path) -> None:
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store)
    first = store.record_decision("session-1", "ADOPTAR", [{"kind": "baseline"}])

    with store.connect() as con:
        con.execute(
            """
            CREATE TRIGGER abort_session_update
            BEFORE UPDATE OF evidence_json ON sessions
            BEGIN
                SELECT RAISE(ABORT, 'forced update failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced update failure"):
        store.record_decision("session-1", "ABANDONAR", [{"kind": "new"}])

    with store.connect() as con:
        decisions = con.execute(
            "SELECT id, evidence_json FROM decisions WHERE session_id=? ORDER BY created_at",
            ("session-1",),
        ).fetchall()
        stored_evidence = json.loads(
            con.execute(
                "SELECT evidence_json FROM sessions WHERE id=?", ("session-1",)
            ).fetchone()[0]
        )

    assert [(row["id"], json.loads(row["evidence_json"])) for row in decisions] == [
        (first["id"], [{"kind": "baseline"}])
    ]
    assert [item["id"] for item in stored_evidence] == [first["id"]]

def test_record_event_preserves_session_status_and_rolls_back_atomically(tmp_path) -> None:
    store = Storage(tmp_path / "events.sqlite3")
    packet = {
        "activation_id": "activation-1",
        "timestamp": "2026-10-01T00:00:00+00:00",
        "status": "OK",
        "schema": "blackforge_headless_packet",
        "session_id": "bf-session",
        "query": "query",
        "selection": {"selected_ids": ["BF-1"]},
    }
    store.save_blackforge_session(
        "bf-session",
        "query",
        packet,
        {"seed": 1},
    )

    first = store.record_event(
        "bf-session",
        "mitigation_proposed",
        {"proposal_id": "prop-1"},
    )
    reopened = store.get("bf-session")
    assert reopened["status"] == "OK"
    assert reopened["evidence"] == [first]

    with store.connect() as con:
        con.execute(
            """
            CREATE TRIGGER abort_event_evidence_update
            BEFORE UPDATE OF evidence_json ON sessions
            BEGIN
                SELECT RAISE(ABORT, 'forced event update failure');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="forced event update failure"):
        store.record_event(
            "bf-session",
            "mitigation_applied",
            {"proposal_id": "prop-1"},
        )

    with store.connect() as con:
        decisions = con.execute(
            "SELECT status FROM decisions WHERE session_id=?",
            ("bf-session",),
        ).fetchall()
    assert decisions == []
    assert store.get("bf-session")["evidence"] == [first]

def test_blackforge_session_rejects_identity_mismatch(tmp_path) -> None:
    store = Storage(tmp_path / "identity.sqlite3")
    packet = {
        "activation_id": "activation-1",
        "timestamp": "2026-10-01T00:00:00+00:00",
        "status": "OK",
        "schema": "blackforge_headless_packet",
        "session_id": "packet-session",
        "query": "packet-query",
        "selection": {"selected_ids": ["BF-1"]},
    }

    with pytest.raises(ValueError, match="session_id"):
        store.save_blackforge_session(
            "different-session",
            "packet-query",
            packet,
            {},
        )
    with pytest.raises(ValueError, match="query"):
        store.save_blackforge_session(
            "packet-session",
            "different-query",
            packet,
            {},
        )
    assert store.list_sessions() == []

def test_blackforge_events_are_not_lost_under_concurrent_appends(tmp_path) -> None:
    db_path = tmp_path / "concurrent-events.sqlite3"
    store = Storage(db_path)
    packet = {
        "activation_id": "activation-concurrent",
        "timestamp": "2026-10-01T00:00:00+00:00",
        "status": "OK",
        "schema": "blackforge_headless_packet",
        "session_id": "bf-concurrent",
        "query": "query",
        "selection": {"selected_ids": ["BF-1"]},
    }
    store.save_blackforge_session("bf-concurrent", "query", packet, {})

    def append(index: int) -> None:
        store.record_event(
            "bf-concurrent",
            "mitigation_proposed",
            {"proposal_id": f"prop-{index}"},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(append, range(8)))

    evidence = Storage(db_path).get("bf-concurrent")["evidence"]
    assert len(evidence) == 8
    assert {item["evidence"]["proposal_id"] for item in evidence} == {
        f"prop-{index}" for index in range(8)
    }



def test_keyed_decision_retry_returns_original_after_reopen(tmp_path):
    db = tmp_path / "decisions.sqlite3"
    store = Storage(db)
    _insert_session(store)

    first = store.record_decision(
        "session-1", "ADOPTAR", {"b": 2, "a": 1}, "same", idempotency_key="attempt-1"
    )
    retry = Storage(db).record_decision(
        "session-1", "ADOPTAR", {"a": 1, "b": 2}, "same", idempotency_key="attempt-1"
    )

    assert retry == first
    assert Storage(db).get("session-1")["evidence"] == [first]


def test_keyed_decision_rejects_mismatched_retry_without_touching_state(tmp_path):
    db = tmp_path / "decisions.sqlite3"
    store = Storage(db)
    _insert_session(store)
    first = store.record_decision(
        "session-1", "ADOPTAR", {"value": True}, idempotency_key="attempt-1"
    )

    with pytest.raises(ValueError, match="idempotencia"):
        Storage(db).record_decision(
            "session-1", "ADOPTAR", {"value": 1}, idempotency_key="attempt-1"
        )

    assert Storage(db).get("session-1")["evidence"] == [first]


def test_keyed_decisions_with_same_payload_remain_distinct_by_intent(tmp_path):
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store)
    first = store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1")
    second = store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-2")
    third = store.record_decision("session-1", "ADOPTAR", {})

    assert len({first["id"], second["id"], third["id"]}) == 3


def test_keyed_decision_concurrent_retry_creates_one_row(tmp_path):
    db = tmp_path / "decisions.sqlite3"
    store = Storage(db)
    _insert_session(store)

    def send(_):
        return Storage(db).record_decision(
            "session-1", "ADOPTAR", {"a": 1}, idempotency_key="attempt-1"
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(send, range(16)))

    assert len({item["id"] for item in results}) == 1
    assert Storage(db).get("session-1")["evidence"] == [results[0]]


def test_keyed_decision_rollback_does_not_consume_key(tmp_path):
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store)
    with store.connect() as con:
        con.execute(
            "CREATE TRIGGER reject_update BEFORE UPDATE OF evidence_json ON sessions "
            "BEGIN SELECT RAISE(ABORT, 'forced failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="forced failure"):
        store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1")
    with store.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
        con.execute("DROP TRIGGER reject_update")
    first = store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1")
    store.record_decision("session-1", "ABANDONAR", {}, idempotency_key="attempt-2")
    assert store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1") == first
    assert store.get("session-1")["status"] == "ABANDONAR"


def test_keyed_decision_api_and_mcp_share_retry_identity(tmp_path):
    from criba.api import create_app
    from criba.mcp_server import call
    from criba.storage import DecisionIdempotencyConflict
    from fastapi.testclient import TestClient

    db = tmp_path / "decisions.sqlite3"
    store = Storage(db)
    _insert_session(store)
    payload = {
        "session_id": "session-1", "status": "ADOPTAR", "evidence": {},
        "idempotency_key": "attempt-1",
    }
    with TestClient(create_app(db)) as client:
        first = client.post("/v1/decisions", json=payload)
        assert first.status_code == 200
        assert call("record_decision", payload, Storage(db)) == first.json()
        conflict = client.post(
            "/v1/decisions", json={**payload, "evidence": {"different": 1}}
        )
        assert conflict.status_code == 409
        with pytest.raises(DecisionIdempotencyConflict):
            call("record_decision", {**payload, "status": "ABANDONAR"}, Storage(db))
    assert Storage(db).get("session-1")["evidence"] == [first.json()]


def test_keyed_decision_scope_is_session_and_corrupt_evidence_is_not_a_pass(tmp_path):
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store, "session-1")
    _insert_session(store, "session-2")
    first = store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1")
    second = store.record_decision("session-2", "ADOPTAR", {}, idempotency_key="attempt-1")
    assert first["id"] != second["id"]

    with store.connect() as con:
        con.execute("UPDATE sessions SET evidence_json='[]' WHERE id='session-1'")
    with pytest.raises(ValueError, match="evidencia de sesión"):
        store.record_decision("session-1", "ADOPTAR", {}, idempotency_key="attempt-1")
    with store.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 2


@pytest.mark.parametrize("key", ["", " ", "a" * 129, "x\ny", True, 0])
def test_keyed_decision_rejects_bad_keys_without_writing(tmp_path, key):
    store = Storage(tmp_path / "decisions.sqlite3")
    _insert_session(store)

    with pytest.raises(ValueError, match="idempotencia"):
        store.record_decision("session-1", "ADOPTAR", {}, idempotency_key=key)

    assert store.get("session-1")["evidence"] == []


def test_keyed_decision_stdlib_http_replays_and_reports_conflict(tmp_path):
    from types import SimpleNamespace

    from criba.api import Handler

    db = tmp_path / "decisions.sqlite3"
    _insert_session(Storage(db))
    handler = object.__new__(Handler)
    handler.path = "/v1/decisions"
    handler.server = SimpleNamespace(database=db)
    responses = []
    handler._json = lambda code, body: responses.append((code, body))
    payload = {"session_id": "session-1", "status": "ADOPTAR", "idempotency_key": "attempt-1"}

    handler._body = lambda: payload
    handler.do_POST()
    handler.do_POST()
    handler._body = lambda: {**payload, "note": "different"}
    handler.do_POST()

    assert responses[0][0] == 200 and responses[1] == responses[0]
    assert responses[2][0] == 409
    assert Storage(db).get("session-1")["evidence"] == [responses[0][1]]

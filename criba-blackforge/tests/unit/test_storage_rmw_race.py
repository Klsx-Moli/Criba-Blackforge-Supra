"""Protect concurrent SQLite updates and verify the writer reservation directly."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest
from criba.storage import Storage


def _seed(store: Storage, ident: str = "s") -> None:
    con = store.connect()
    try:
        with con:
            con.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)",
                (ident, "2026-09-21T00:00:00+00:00", "h", "query", "c",
                 "ACTIVATED", "{}", "{}", "[]"),
            )
    finally:
        con.close()


def test_save_chain_memory_no_pierde_campos(tmp_path) -> None:
    """Dos hilos guardan el MISMO campo con valores distintos.

    Read-modify-write sin lock: ambos pueden leer "no existe" y ambos
    insertar; o uno puede leer y el otro insertar entremedias. El
    invariante minimo es que el segundo valor no se pierda en silencio.
    """
    db = tmp_path / "chain-memory.sqlite3"
    store = Storage(db)
    store.save_chain_session("cadena", "objetivo", 0, "ACTIVE")
    barrera = Barrier(2, timeout=10)
    resultados: list[str] = []

    def guardar(valor: str) -> None:
        barrera.wait()
        store.save_chain_memory("cadena", 1, {"campo": valor})
        resultados.append(valor)

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(guardar, "A"), ex.submit(guardar, "B")]
        for f in futs:
            f.result(timeout=30)

    con = store.connect()
    try:
        filas = con.execute(
            "SELECT field_value FROM chain_memory WHERE chain_id=? AND stage=? "
            "AND field_name=?",
            ("cadena", 1, "campo"),
        ).fetchall()
    finally:
        con.close()
    valores = sorted(str(f[0]) for f in filas)
    # Con el lock, ambos valores sobreviven; sin el, uno se pierde.
    assert valores == ["A", "B"], f"valores persistidos: {valores}"


def test_save_chain_memory_no_duplica_campos(tmp_path) -> None:
    """Dos hilos guardan el MISMO campo con el MISMO valor: sin duplicados."""
    db = tmp_path / "chain-memory-dup.sqlite3"
    store = Storage(db)
    store.save_chain_session("cadena", "objetivo", 0, "ACTIVE")
    barrera = Barrier(2, timeout=10)

    def guardar() -> None:
        barrera.wait()
        store.save_chain_memory("cadena", 2, {"campo": "valor"})

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(guardar) for _ in range(2)]
        for f in futs:
            f.result(timeout=30)

    con = store.connect()
    try:
        n = con.execute(
            "SELECT COUNT(*) FROM chain_memory WHERE chain_id=? AND stage=? "
            "AND field_name=?",
            ("cadena", 2, "campo"),
        ).fetchone()[0]
    finally:
        con.close()
    assert n == 1, f"duplicados: {n}"


def test_guardar_decision_y_evento_no_se_pisan(tmp_path) -> None:
    """Decision y evento concurrentes: ambos deben sobrevivir."""
    db = tmp_path / "mix.sqlite3"
    store = Storage(db)
    _seed(store)
    barrera = Barrier(2, timeout=10)
    ids: dict[str, str] = {}

    def decision() -> None:
        barrera.wait()
        ids["decision"] = store.record_decision(
            "s", "ADOPTAR", {"via": "decision"})["id"]

    def evento() -> None:
        barrera.wait()
        ids["evento"] = store.record_event(
            "s", "mitigation_proposed", {"via": "evento"})["id"]

    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(decision), ex.submit(evento)]
        for f in futs:
            f.result(timeout=30)

    evidencia = store.get("s")["evidence"]
    assert len(evidencia) == 2, f"evidencia perdida: {len(evidencia)}"
    assert {e["id"] for e in evidencia} == set(ids.values())

@pytest.mark.parametrize(
    ("operation", "read_prefix"),
    [
        ("decision", "SELECT EVIDENCE_JSON FROM SESSIONS"),
        ("event", "SELECT EVIDENCE_JSON FROM SESSIONS"),
        ("chain", "SELECT 1 FROM CHAIN_MEMORY"),
    ],
)
def test_rmw_reserves_writer_before_read(
    operation: str,
    read_prefix: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = tmp_path / "reservation.sqlite3"
    store = Storage(db)
    _seed(store)
    store.save_chain_session("cadena", "objetivo", 0, "ACTIVE")
    original_connect = store.connect
    writer_checks: list[str] = []

    def inspect_statement(statement: str) -> None:
        if not statement.lstrip().upper().startswith(read_prefix):
            return
        # Probe the real SQLite lock from another connection at the first
        # read, without contending indefinitely or doing any actual write.
        with closing(sqlite3.connect(db, timeout=0)) as contender:
            try:
                contender.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                writer_checks.append(
                    "BUSY" if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY else str(exc)
                )
            else:
                contender.rollback()
                writer_checks.append("WRITER_AVAILABLE")

    def instrumented_connect() -> sqlite3.Connection:
        con = original_connect()
        con.set_trace_callback(inspect_statement)
        return con

    monkeypatch.setattr(store, "connect", instrumented_connect)
    if operation == "decision":
        store.record_decision("s", "ADOPTAR", {"via": "decision"})
    elif operation == "event":
        store.record_event("s", "mitigation_proposed", {"via": "evento"})
    else:
        store.save_chain_memory("cadena", 1, {"campo": "valor"})
    assert writer_checks == ["BUSY"]

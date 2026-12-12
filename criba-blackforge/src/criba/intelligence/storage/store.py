"""IntelligenceStore (P02-T01/T02/T03): SQLite storage for the IIE.

18 tables (blueprint §29) + FTS5 full-text index over documents (§30).
Design rules:
- separate DB file (intelligence.sqlite3); NEVER criba.sqlite3
- additive, versioned migrations (PRAGMA user_version)
- JSON-safe dict in/out (contracts.to_dict shapes)
- WAL journal for concurrent reads; check_same_thread=False for API use
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

DB_VERSION = 1

_CLAIM_COLUMNS = (
    "claim_id",
    "run_id",
    "text",
    "epistemic_state",
    "evidence_doc_ids",
    "fragment_ids",
    "technique_ids",
    "created_by",
)
_CLAIM_JSON_COLUMNS = ("evidence_doc_ids", "fragment_ids", "technique_ids")

_SIMPLE_COLUMNS = {
    "intel_claims": _CLAIM_COLUMNS,
    "intel_signals": ("signal_id", "kind", "topic", "strength", "direction",
                      "evidence_doc_ids", "technique_ids", "extra"),
    "intel_gaps": ("gap_id", "kind", "statement", "evidence_doc_ids",
                   "technique_ids", "epistemic_state", "extra"),
    "intel_hypotheses": ("hypothesis_id", "statement", "rationale", "epistemic_state",
                         "gap_ids", "evidence_doc_ids", "technique_ids", "falsifiable"),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_runs (
    run_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    intent TEXT NOT NULL DEFAULT 'discovery',
    preset TEXT NOT NULL DEFAULT 'BALANCED',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'RUNNING',
    techniques_used TEXT NOT NULL DEFAULT '[]',
    request_count INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS intel_queries (
    query_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES intel_runs(run_id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    origin TEXT NOT NULL DEFAULT 'original',
    technique_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS intel_source_requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES intel_runs(run_id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    query_text TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    elapsed_s REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS intel_documents (
    doc_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'document',
    published TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'en',
    abstract TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT '{}',
    metadata TEXT NOT NULL DEFAULT '{}',
    content_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS intel_fragments (
    fragment_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES intel_documents(doc_id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    locator TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'en',
    epistemic_state TEXT NOT NULL DEFAULT 'INFERENCE'
);
CREATE TABLE IF NOT EXISTS intel_claims (
    claim_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    epistemic_state TEXT NOT NULL DEFAULT 'INFERENCE',
    evidence_doc_ids TEXT NOT NULL DEFAULT '[]',
    fragment_ids TEXT NOT NULL DEFAULT '[]',
    technique_ids TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL DEFAULT 'rule'
);
CREATE TABLE IF NOT EXISTS intel_entities (
    entity_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    node_type TEXT NOT NULL DEFAULT 'Technology',
    properties TEXT NOT NULL DEFAULT '{}',
    source_doc_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS intel_entity_aliases (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL REFERENCES intel_entities(entity_id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    source_doc_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS intel_relations (
    relation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    src TEXT NOT NULL REFERENCES intel_entities(entity_id) ON DELETE CASCADE,
    dst TEXT NOT NULL REFERENCES intel_entities(entity_id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    source_doc_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS intel_topic_observations (
    obs_id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    period TEXT NOT NULL,
    frequency INTEGER NOT NULL DEFAULT 0,
    source_diversity INTEGER NOT NULL DEFAULT 0,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS intel_signals (
    signal_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    strength REAL NOT NULL DEFAULT 0.0,
    direction TEXT NOT NULL DEFAULT 'up',
    evidence_doc_ids TEXT NOT NULL DEFAULT '[]',
    technique_ids TEXT NOT NULL DEFAULT '[]',
    extra TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS intel_gaps (
    gap_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'research',
    statement TEXT NOT NULL DEFAULT '',
    evidence_doc_ids TEXT NOT NULL DEFAULT '[]',
    technique_ids TEXT NOT NULL DEFAULT '[]',
    epistemic_state TEXT NOT NULL DEFAULT 'HYPOTHESIS',
    extra TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS intel_hypotheses (
    hypothesis_id TEXT PRIMARY KEY,
    statement TEXT NOT NULL DEFAULT '',
    rationale TEXT NOT NULL DEFAULT '',
    epistemic_state TEXT NOT NULL DEFAULT 'HYPOTHESIS',
    gap_ids TEXT NOT NULL DEFAULT '[]',
    evidence_doc_ids TEXT NOT NULL DEFAULT '[]',
    technique_ids TEXT NOT NULL DEFAULT '[]',
    falsifiable INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS intel_prior_art_matches (
    match_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL DEFAULT '',
    candidate_id TEXT NOT NULL DEFAULT '',
    doc_id TEXT NOT NULL DEFAULT '',
    similarity REAL NOT NULL DEFAULT 0.0,
    match_kind TEXT NOT NULL DEFAULT 'literal',
    overlapping_terms TEXT NOT NULL DEFAULT '[]',
    scout TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS intel_scorecards (
    candidate_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS intel_watches (
    watch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    definition TEXT NOT NULL DEFAULT '{}',
    last_run TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT 'NEW',
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS intel_cache (
    cache_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL,
    ttl_s REAL NOT NULL DEFAULT 86400.0
);
CREATE TABLE IF NOT EXISTS intel_technique_runs (
    technique_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL DEFAULT '',
    technique_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'RUNNING',
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_documents_run ON intel_documents(run_id);
CREATE INDEX IF NOT EXISTS idx_documents_kind ON intel_documents(kind);
CREATE INDEX IF NOT EXISTS idx_claims_run ON intel_claims(run_id);
CREATE INDEX IF NOT EXISTS idx_signals_kind ON intel_signals(kind);
CREATE INDEX IF NOT EXISTS idx_gaps_kind ON intel_gaps(kind);
CREATE INDEX IF NOT EXISTS idx_relations_entities ON intel_relations(src, dst);
CREATE VIRTUAL TABLE IF NOT EXISTS intel_documents_fts USING fts5(
    doc_id UNINDEXED, title, abstract, content='intel_documents', content_rowid='rowid'
);
"""


def _js(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def _text(value: Any) -> str:
    """Normaliza un campo textual: acepta str y None, rechaza tipos inválidos.

    No normaliza tuplas/listas/dicts: un tipo incorrecto indica un bug de
    origen (ej. coma final accidental) y debe lanzar TypeError con contexto
    claro en vez de un error SQLite opaco o una conversión silenciosa.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    raise TypeError(
        f"expected_str_or_none, got {type(value).__name__}"
    )


def _unjs(s: str, default: Any = None) -> Any:
    try:
        return json.loads(s) if s else default
    except (json.JSONDecodeError, TypeError):
        return default


def _graph_identity(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid graph identity: {field}")
    return value


def _merge_graph_sources(existing: str | None, incoming: Any) -> str:
    previous = json.loads(existing) if existing is not None else []
    for value in (previous, incoming):
        if not isinstance(value, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in value
        ):
            raise ValueError("Invalid graph source document IDs")
    return _js(sorted(set(previous) | set(incoming)))


def _unique_json_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate refresh report fields")
    return values


def read_refresh_report_for_startup(path: Path) -> dict[str, Any] | None:
    """Bounded read of the latest audit, without creating or migrating a store."""
    try:
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=0.1)) as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] != DB_VERSION:
                return None
            deadline = time.monotonic() + 0.1
            conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            row = conn.execute(
                "SELECT cache_key, CASE WHEN length(CAST(payload AS BLOB)) <= 262144 "
                "THEN payload END FROM intel_cache WHERE cache_key LIKE 'refresh:%' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        payload = (
            json.loads(row[1], object_pairs_hook=_unique_json_fields) if row and row[1] else None
        )
        run_id = payload.get("run_id") if isinstance(payload, dict) else None
        if isinstance(run_id, str) and row[0] == "refresh:" + run_id:
            return payload
    except (OSError, sqlite3.Error, RecursionError, ValueError, TypeError):
        # If history is damaged, missing or busy, leave freshness unknown.
        pass
    return None


class IntelligenceStore:
    """SQLite store for IIE artifacts. One file, isolated from legacy."""

    def __init__(self, path: str | Path = "intelligence.sqlite3"):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        try:
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self.migrate()
            self._conn.execute("PRAGMA journal_mode=WAL")
        except BaseException:
            self._conn.close()
            raise

    # -- schema / migrations (P02-T02) --------------------------------------
    def _schema_version(self) -> int:
        current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if current > DB_VERSION:
            raise RuntimeError(f"Unsupported intelligence schema: {current} > {DB_VERSION}")
        return current

    def migrate(self) -> int:
        with self._lock:
            current = self._schema_version()
            if current == DB_VERSION:
                return current
            # executescript() implicitly commits a pending transaction. Execute
            # complete statements instead, under one explicit writer lock.
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                current = self._schema_version()
                if current < 1:
                    statement = ""
                    for line in _SCHEMA.splitlines(keepends=True):
                        statement += line
                        if sqlite3.complete_statement(statement):
                            self._conn.execute(statement)
                            statement = ""
                    if statement.strip():
                        raise ValueError("Incomplete intelligence schema migration")
                    self._conn.execute(f"PRAGMA user_version={DB_VERSION}")
            return self._schema_version()

    def close(self) -> None:
        self._conn.close()

    # -- runs ---------------------------------------------------------------
    def save_run(self, run: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO intel_runs "
            "(run_id, goal, intent, preset, started_at, finished_at, status, "
            "techniques_used, request_count, payload) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                run["run_id"],
                run.get("goal", ""),
                run.get("intent", "discovery"),
                run.get("preset", "BALANCED"),
                run.get("started_at", ""),
                run.get("finished_at", ""),
                run.get("status", "RUNNING"),
                _js(run.get("techniques_used", [])),
                run.get("request_count", 0),
                _js(run.get("payload", {})),
            ),
        )
        self._conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM intel_runs WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["techniques_used"] = _unjs(d["techniques_used"], [])
        d["payload"] = _unjs(d["payload"], {})
        return d

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id, goal, intent, status, started_at FROM intel_runs "
            "ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- documents (P02-T03: FTS5) ------------------------------------------
    def save_document(self, doc: dict[str, Any], run_id: str = "") -> None:
        self.save_documents([doc], run_id=run_id)

    def save_documents(self, documents: list[dict[str, Any]], run_id: str = "") -> None:
        """Atomic batch: preserve row identity, replace fragments and update FTS.

        Cache writers share this lock so they cannot commit a document batch
        midway through. A failed fragment/index write rolls back the batch.
        """
        with self._lock, self._conn:
            for doc in documents:
                doc_id = doc["doc_id"]
                previous = self._conn.execute(
                    "SELECT rowid, title, abstract FROM intel_documents WHERE doc_id=?", (doc_id,)
                ).fetchone()
                if previous is not None:
                    self._conn.execute(
                        "INSERT INTO intel_documents_fts"
                        "(intel_documents_fts, rowid, title, abstract) "
                        "VALUES('delete', ?, ?, ?)",
                        (previous["rowid"], previous["title"], previous["abstract"]),
                    )
                self._conn.execute(
                    "INSERT INTO intel_documents "
                    "(doc_id, run_id, source_id, title, kind, published, url, language, "
                    "abstract, provenance, metadata, content_hash) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET "
                    "run_id=excluded.run_id, source_id=excluded.source_id, title=excluded.title, "
                    "kind=excluded.kind, published=excluded.published, url=excluded.url, "
                    "language=excluded.language, abstract=excluded.abstract, "
                    "provenance=excluded.provenance, "
                    "metadata=excluded.metadata, content_hash=excluded.content_hash",
                    (
                        doc_id,
                        run_id,
                        _text(doc.get("source_id", "")),
                        _text(doc.get("title", "")),
                        _text(doc.get("kind", "document")),
                        _text(doc.get("published", "")),
                        _text(doc.get("url", "")),
                        _text(doc.get("language", "en")),
                        _text(doc.get("abstract", "")),
                        _js(doc.get("provenance") or {}),
                        _js(doc.get("metadata") or {}),
                        _text(doc.get("content_hash", "") or ""),
                    ),
                )
                rowid = self._conn.execute(
                    "SELECT rowid FROM intel_documents WHERE doc_id=?", (doc_id,)
                ).fetchone()[0]
                self._conn.execute(
                    "INSERT INTO intel_documents_fts(rowid, doc_id, title, abstract) "
                    "VALUES (?,?,?,?)",
                    (rowid, doc_id, _text(doc.get("title", "")), _text(doc.get("abstract", ""))),
                )
                self._conn.execute("DELETE FROM intel_fragments WHERE doc_id=?", (doc_id,))
                for frag in doc.get("fragments", []):
                    self._conn.execute(
                        "INSERT INTO intel_fragments "
                        "(fragment_id, doc_id, text, locator, language, epistemic_state) "
                        "VALUES (?,?,?,?,?,?)",
                        (
                            frag["fragment_id"],
                            doc_id,
                            frag.get("text", ""),
                            frag.get("locator", ""),
                            frag.get("language", "en"),
                            frag.get("epistemic_state", "INFERENCE"),
                        ),
                    )

    def save_cached_document(
        self, doc: dict[str, Any], *, fallback_id: str, legacy_url: str = "",
    ) -> str:
        """Restore missing cached evidence, but never replace a durable version."""
        doc_id, source_id = doc["doc_id"], doc["source_id"]
        # Reserve the writer before identity lookup: another connection must
        # not commit a fresh document between the missing check and the write.
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self.find_document_identity(source_id, doc_id=doc_id)
            if existing is None and fallback_id != doc_id:
                existing = self.find_document_identity(source_id, doc_id=fallback_id)
            if existing is None and legacy_url:
                existing = self.find_document_identity(source_id, url=legacy_url)
            if existing is not None:
                return (
                    "duplicados" if existing["content_hash"] == doc["content_hash"]
                    else "cache_conflicts"
                )
            if self.get_document(doc_id) is not None:
                doc_id = fallback_id
                if self.get_document(doc_id) is not None:
                    return "cache_conflicts"
            # save_document completes the one batch before returning. Do not
            # add any transactional work after this nested connection context.
            self.save_document({**doc, "doc_id": doc_id})
            return "nuevos"

    def find_document_identity(
        self, source_id: str, *, doc_id: str = "", url: str = "", title: str = ""
    ) -> dict[str, Any] | None:
        """Resolve upstream identity within a source, never by content alone."""
        field, value = ("doc_id", doc_id) if doc_id else (("url", url) if url else ("title", title))
        with self._lock:
            row = self._conn.execute(
                "SELECT doc_id, source_id, content_hash, provenance, metadata FROM intel_documents "
                f"WHERE source_id=? AND {field}=? ORDER BY rowid DESC LIMIT 1",
                (source_id, value),
            ).fetchone()
        return dict(row) if row else None

    def update_document_provenance(
        self, doc_id: str, provenance: dict[str, Any] | None, metadata: dict[str, Any]
    ) -> None:
        """Reacquisition preserves fragment ids and the existing FTS index."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE intel_documents SET provenance=?, metadata=? WHERE doc_id=?",
                (_js(provenance or {}), _js(metadata), doc_id),
            )

    def find_by_url(self, url: str) -> dict[str, Any] | None:
        """Último documento guardado con esa URL (deduplicación de evidencia)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT doc_id, content_hash, url, title FROM intel_documents "
                "WHERE url=? ORDER BY rowid DESC LIMIT 1",
                (url,),
            ).fetchone()
        return dict(row) if row else None

    def save_refresh_report(self, report: dict[str, Any]) -> None:
        """Registro del informe «Actualizar fuentes» (auditoría de adquisición)."""
        import time as _t

        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO intel_cache (cache_key, payload, created_at, ttl_s) VALUES (?,?,?,?)",
                (
                    f"refresh:{report.get('run_id') or uuid.uuid4().hex}",
                    _js(report),
                    _t.time(),
                    0.0,
                ),
            )

    def get_latest_refresh_report(self) -> dict[str, Any] | None:
        """Latest acquisition audit is history, independent of search-cache TTL."""
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM intel_cache WHERE cache_key LIKE 'refresh:%' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        payload = _unjs(row["payload"]) if row else None
        return payload if isinstance(payload, dict) else None

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM intel_documents WHERE doc_id=?", (doc_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["provenance"] = _unjs(d["provenance"], {})
        d["metadata"] = _unjs(d["metadata"], {})
        d["fragments"] = [
            dict(f)
            for f in self._conn.execute(
                "SELECT fragment_id, text, locator, language, epistemic_state "
                "FROM intel_fragments WHERE doc_id=?",
                (doc_id,),
            ).fetchall()
        ]
        return d

    def search_documents(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """FTS5 MATCH search over title+abstract (T031 lexical base)."""
        if not query.strip():
            return []
        try:
            rows = self._conn.execute(
                "SELECT d.* FROM intel_documents_fts f JOIN intel_documents d ON d.rowid=f.rowid "
                "WHERE intel_documents_fts MATCH ? ORDER BY rank LIMIT ?",
                (query, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for r in rows:
            d = dict(r)
            d["provenance"] = _unjs(d["provenance"], {})
            d["metadata"] = _unjs(d["metadata"], {})
            out.append(d)
        return out

    # -- topic observations (P07-T01) ---------------------------------------
    def save_observation(self, observation: dict[str, Any]) -> None:
        """Append one topic observation to the isolated time-series table."""
        self._conn.execute(
            "INSERT INTO intel_topic_observations "
            "(topic, period, frequency, source_diversity, metadata) VALUES (?,?,?,?,?)",
            (
                observation["topic"],
                observation["period"],
                int(observation.get("frequency", 0)),
                int(observation.get("source_diversity", 0)),
                _js(observation.get("metadata") or {}),
            ),
        )
        self._conn.commit()

    def list_observations(self, topic: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """List observations in deterministic topic/period order."""
        clauses: list[str] = []
        params: list[Any] = []
        if topic is not None:
            clauses.append("topic=?")
            params.append(topic)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(0, int(limit)))
        rows = self._conn.execute(
            "SELECT obs_id, topic, period, frequency, source_diversity, metadata "
            f"FROM intel_topic_observations{where} "
            "ORDER BY topic ASC, period ASC, obs_id ASC LIMIT ?",
            params,
        ).fetchall()
        return [{**dict(row), "metadata": _unjs(row["metadata"], {})} for row in rows]

    # -- claims / signals / gaps / hypotheses -------------------------------
    def _upsert_simple(
        self, table: str, key: str, obj: dict[str, Any], json_cols: tuple[str, ...]
    ) -> None:
        # Only known table/column identifiers may enter generated SQL. All
        # values stay parameterized; missing or blank identities are rejected.
        allowed = _SIMPLE_COLUMNS.get(table)
        if allowed is None or key != allowed[0]:
            raise ValueError("Unsupported intelligence archive table or identity")
        identity = obj.get(key)
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError(f"Missing or invalid archive identity: {key}")
        if not set(obj).issubset(allowed):
            raise ValueError("Unknown intelligence archive fields")
        cols = list(obj.keys())
        vals = [_js(obj[c]) if c in json_cols else obj.get(c, "") for c in cols]
        placeholders = ",".join("?" * len(cols))
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({placeholders})", vals
            )

    def save_claim(self, claim: dict[str, Any]) -> None:
        """Persist one claim without allowing contract extras into SQL."""
        if "claim_id" not in claim:
            raise KeyError("claim_id")
        record = {key: claim[key] for key in _CLAIM_COLUMNS if key in claim}
        record.setdefault("run_id", "")
        record.setdefault("text", "")
        record.setdefault("epistemic_state", "INFERENCE")
        record.setdefault("evidence_doc_ids", [])
        record.setdefault("fragment_ids", [])
        record.setdefault("technique_ids", [])
        record.setdefault("created_by", "rule")
        state = record["epistemic_state"]
        record["epistemic_state"] = getattr(state, "value", state)
        self._upsert_simple("intel_claims", "claim_id", record, _CLAIM_JSON_COLUMNS)

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        """Return one claim with JSON columns decoded to Python lists."""
        row = self._conn.execute(
            "SELECT * FROM intel_claims WHERE claim_id=?", (claim_id,)
        ).fetchone()
        if not row:
            return None
        claim = dict(row)
        for column in _CLAIM_JSON_COLUMNS:
            claim[column] = _unjs(claim[column], [])
        return claim

    def list_claims(
        self,
        run_id: str | None = None,
        epistemic_state: str | Any | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List newest claims, optionally filtered by run and epistemic state."""
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        if epistemic_state is not None:
            clauses.append("epistemic_state=?")
            params.append(getattr(epistemic_state, "value", epistemic_state))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(0, int(limit)))
        rows = self._conn.execute(
            f"SELECT * FROM intel_claims{where} ORDER BY rowid DESC LIMIT ?", params
        ).fetchall()
        return [
            {**dict(row), **{column: _unjs(row[column], []) for column in _CLAIM_JSON_COLUMNS}}
            for row in rows
        ]

    def save_signal(self, signal: dict[str, Any]) -> None:
        self._upsert_simple(
            "intel_signals", "signal_id", signal, ("evidence_doc_ids", "technique_ids")
        )

    def save_gap(self, gap: dict[str, Any]) -> None:
        g = {
            k: v
            for k, v in gap.items()
            if k
            in (
                "gap_id",
                "kind",
                "statement",
                "evidence_doc_ids",
                "technique_ids",
                "epistemic_state",
            )
        }
        g["extra"] = _js({k: v for k, v in gap.items() if k not in g})
        self._upsert_simple("intel_gaps", "gap_id", g, ("evidence_doc_ids", "technique_ids"))

    def save_hypothesis(self, hyp: dict[str, Any]) -> None:
        h = dict(hyp)
        h["falsifiable"] = 1 if h.get("falsifiable", True) else 0
        self._upsert_simple(
            "intel_hypotheses", "hypothesis_id", h, ("gap_ids", "evidence_doc_ids", "technique_ids")
        )

    # -- entities / relations ------------------------------------------------
    def save_entity(self, payload: dict[str, Any]) -> None:
        """Upsert entity and aliases atomically without deleting existing edges."""
        entity_id = _graph_identity(payload.get("entity_id"), "entity_id")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self._conn.execute(
                "SELECT source_doc_ids FROM intel_entities WHERE entity_id=?",
                (entity_id,),
            ).fetchone()
            source_doc_ids = _merge_graph_sources(
                existing["source_doc_ids"] if existing else None,
                payload.get("source_doc_ids", []),
            )
            self._conn.execute(
                """
                INSERT INTO intel_entities
                    (entity_id, label, node_type, properties, source_doc_ids)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    label=excluded.label,
                    node_type=excluded.node_type,
                    properties=excluded.properties,
                    source_doc_ids=excluded.source_doc_ids
                """,
                (
                    entity_id,
                    payload.get("label", ""),
                    payload.get("node_type", "Technology"),
                    _js(payload.get("properties") or {}),
                    source_doc_ids,
                ),
            )
            for alias in payload.get("aliases") or []:
                alias_data = dict(alias)
                self._conn.execute(
                    """
                    INSERT INTO intel_entity_aliases (entity_id, alias, language, source_doc_id)
                    SELECT ?, ?, ?, ?
                    WHERE NOT EXISTS (
                        SELECT 1 FROM intel_entity_aliases
                        WHERE entity_id=? AND alias=? AND language=? AND source_doc_id=?
                    )
                    """,
                    (
                        entity_id,
                        alias_data.get("alias", ""),
                        alias_data.get("language", "en"),
                        alias_data.get("source_doc_id", ""),
                        entity_id,
                        alias_data.get("alias", ""),
                        alias_data.get("language", "en"),
                        alias_data.get("source_doc_id", ""),
                    ),
                )

    def save_relation(self, payload: dict[str, Any]) -> None:
        """Upsert one relation while preserving every recorded source."""
        src = _graph_identity(payload.get("src"), "src")
        dst = _graph_identity(payload.get("dst"), "dst")
        relation = _graph_identity(payload.get("relation"), "relation")
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self._conn.execute(
                "SELECT relation_id, source_doc_ids FROM intel_relations "
                "WHERE src=? AND dst=? AND relation=? ORDER BY relation_id LIMIT 1",
                (src, dst, relation),
            ).fetchone()
            source_doc_ids = _merge_graph_sources(
                existing["source_doc_ids"] if existing else None,
                payload.get("source_doc_ids", []),
            )
            if existing is None:
                self._conn.execute(
                    "INSERT INTO intel_relations (src, dst, relation, weight, source_doc_ids) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (src, dst, relation, payload.get("weight", 1.0), source_doc_ids),
                )
            else:
                self._conn.execute(
                    "UPDATE intel_relations SET weight=?, source_doc_ids=? WHERE relation_id=?",
                    (payload.get("weight", 1.0), source_doc_ids, existing["relation_id"]),
                )

    def neighbors(self, entity_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT src, dst, relation, weight FROM intel_relations WHERE src=? OR dst=?",
            (entity_id, entity_id),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- cache (§34 free-first: cache before network) ------------------------
    def cache_get(self, key: str) -> Any | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, created_at, ttl_s FROM intel_cache WHERE cache_key=?", (key,)
            ).fetchone()
        if not row:
            return None
        if time.time() - row["created_at"] > row["ttl_s"]:
            return None  # expired: caller may re-fetch and re-set
        return _unjs(row["payload"])

    def cache_set(self, key: str, payload: Any, ttl_s: float = 86400.0) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO intel_cache (cache_key, payload, created_at, ttl_s) "
                "VALUES (?,?,?,?)",
                (key, _js(payload), time.time(), ttl_s),
            )

    # -- technique run tracking (§127) ---------------------------------------
    def start_technique(self, run_id: str, technique_id: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO intel_technique_runs (run_id, technique_id, status) "
            "VALUES (?,?, 'RUNNING')",
            (run_id, technique_id),
        )
        self._conn.commit()
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return a technique run id")
        return cur.lastrowid

    def finish_technique(
        self, technique_run_id: int, status: str, detail: dict[str, Any] | None = None
    ) -> None:
        self._conn.execute(
            "UPDATE intel_technique_runs SET status=?, finished_at=datetime('now'), detail=? "
            "WHERE technique_run_id=?",
            (status, _js(detail or {}), technique_run_id),
        )
        self._conn.commit()

    def technique_history(self, technique_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM intel_technique_runs WHERE technique_id=? "
            "ORDER BY technique_run_id DESC LIMIT ?",
            (technique_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

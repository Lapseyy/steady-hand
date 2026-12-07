"""SQLite store for traces, approvals, idempotency records and run results.

The database file lives on a Docker volume, so everything here survives
`docker compose down` / `up`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any

DEFAULT_DB_PATH = os.environ.get("STEADYHAND_DB", "/data/steadyhand.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT,
    condition TEXT,
    model TEXT,
    ts_start REAL,
    ts_end REAL,
    claimed_success INTEGER,
    graded_success INTEGER,
    steps INTEGER,
    plan_revisions INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    step INTEGER,
    ts REAL,
    tool TEXT,
    args TEXT,
    idem_key TEXT,
    outcome TEXT,          -- ok | error | blocked | rejected
    error_class TEXT,
    attempts INTEGER,
    latency_ms REAL,
    faults TEXT,           -- JSON list of faults injected during this call
    detail TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    ts REAL,
    tool TEXT,
    args TEXT,
    reason TEXT,
    status TEXT,           -- pending | approved | rejected | expired
    decided_by TEXT,
    decided_ts REAL
);
CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    ts REAL,
    result TEXT
);
CREATE INDEX IF NOT EXISTS idx_traces_run ON traces(run_id);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
"""


class Store:
    """Thread-safe wrapper around one SQLite connection."""

    def __init__(self, path: str = DEFAULT_DB_PATH):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # -- generic helpers -------------------------------------------------
    def execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # -- traces ------------------------------------------------------------
    def add_trace(self, **row: Any) -> None:
        row.setdefault("ts", time.time())
        for k in ("args", "faults"):
            if k in row and not isinstance(row[k], str):
                row[k] = json.dumps(row[k], default=str)
        cols = ",".join(row)
        marks = ",".join("?" for _ in row)
        self.execute(f"INSERT INTO traces ({cols}) VALUES ({marks})", tuple(row.values()))

    def traces(self, run_id: str) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM traces WHERE run_id=? ORDER BY id", (run_id,))

    # -- idempotency ---------------------------------------------------------
    def idem_get(self, key: str) -> Any | None:
        rows = self.query("SELECT result FROM idempotency WHERE key=?", (key,))
        return json.loads(rows[0]["result"]) if rows else None

    def idem_put(self, key: str, result: Any) -> None:
        self.execute(
            "INSERT OR REPLACE INTO idempotency (key, ts, result) VALUES (?,?,?)",
            (key, time.time(), json.dumps(result, default=str)),
        )

    # -- runs ----------------------------------------------------------------
    def upsert_run(self, **row: Any) -> None:
        cols = ",".join(row)
        marks = ",".join("?" for _ in row)
        updates = ",".join(f"{c}=excluded.{c}" for c in row if c != "run_id")
        self.execute(
            f"INSERT INTO runs ({cols}) VALUES ({marks}) "
            f"ON CONFLICT(run_id) DO UPDATE SET {updates}",
            tuple(row.values()),
        )

    def runs(self, condition: str | None = None) -> list[dict[str, Any]]:
        if condition:
            return self.query("SELECT * FROM runs WHERE condition=? ORDER BY ts_start", (condition,))
        return self.query("SELECT * FROM runs ORDER BY ts_start")

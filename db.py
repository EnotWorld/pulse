"""SQLite-хранилище «Пульта»."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from config import DATA_DIR, DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS domain_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    host TEXT NOT NULL,
    ts INTEGER NOT NULL,
    ok INTEGER NOT NULL,
    status INTEGER,
    latency_ms INTEGER,
    tls_days INTEGER,
    final_url TEXT,
    error TEXT,
    marker_ok INTEGER
);
CREATE INDEX IF NOT EXISTS idx_domain_checks_host_ts ON domain_checks(host, ts);

CREATE TABLE IF NOT EXISTS direct_campaigns (
    id INTEGER PRIMARY KEY,
    name TEXT,
    state TEXT,
    status TEXT,
    status_payment TEXT,
    clarification TEXT,
    type TEXT,
    start_date TEXT,
    updated_at INTEGER
);

CREATE TABLE IF NOT EXISTS direct_ads (
    id INTEGER PRIMARY KEY,
    campaign_id INTEGER,
    ad_group_id INTEGER,
    title TEXT,
    text TEXT,
    href TEXT,
    state TEXT,
    status TEXT,
    clarification TEXT,
    type TEXT,
    updated_at INTEGER
);

CREATE TABLE IF NOT EXISTS direct_campaign_daily (
    campaign_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    impressions REAL DEFAULT 0,
    clicks REAL DEFAULT 0,
    ctr REAL DEFAULT 0,
    cost REAL DEFAULT 0,
    avg_cpc REAL,
    conversions REAL DEFAULT 0,
    cpa REAL,
    PRIMARY KEY (campaign_id, date)
);

CREATE TABLE IF NOT EXISTS direct_ad_daily (
    ad_id INTEGER NOT NULL,
    campaign_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    impressions REAL DEFAULT 0,
    clicks REAL DEFAULT 0,
    ctr REAL DEFAULT 0,
    cost REAL DEFAULT 0,
    avg_cpc REAL,
    conversions REAL DEFAULT 0,
    cpa REAL,
    PRIMARY KEY (ad_id, date)
);

CREATE TABLE IF NOT EXISTS metrika_daily (
    kind TEXT NOT NULL,
    dim TEXT NOT NULL,
    label TEXT NOT NULL,
    date TEXT NOT NULL,
    visits REAL DEFAULT 0,
    users REAL DEFAULT 0,
    bounce_rate REAL DEFAULT 0,
    page_depth REAL DEFAULT 0,
    goals TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (kind, dim, date)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    dedup TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_dedup ON events(dedup, ts);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collector_runs (
    name TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    ok INTEGER NOT NULL,
    duration_ms INTEGER,
    error TEXT
);
"""


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def ro() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def kv_get(key: str, default: Any = None) -> Any:
    with ro() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return default


def kv_set(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO kv(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def add_event(
    conn: sqlite3.Connection,
    ts: int,
    severity: str,
    category: str,
    title: str,
    detail: str = "",
    dedup: str | None = None,
    dedup_ttl: int = 12 * 3600,
) -> bool:
    """severity: crit | warn | ok | info. Возвращает True, если событие добавлено."""
    if dedup:
        exists = conn.execute(
            "SELECT 1 FROM events WHERE dedup = ? AND ts > ? LIMIT 1",
            (dedup, ts - dedup_ttl),
        ).fetchone()
        if exists:
            return False
    conn.execute(
        "INSERT INTO events(ts, severity, category, title, detail, dedup) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (ts, severity, category, title, detail, dedup),
    )
    return True


def record_run(name: str, ts: int, ok: bool, duration_ms: int, error: str | None = None) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO collector_runs(name, ts, ok, duration_ms, error) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET ts=excluded.ts, ok=excluded.ok, "
            "duration_ms=excluded.duration_ms, error=excluded.error",
            (name, ts, 1 if ok else 0, duration_ms, error),
        )

"""SQLite persistence: observation history, baselines, event log, alert dedupe."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS price_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id    TEXT NOT NULL,
    program     TEXT NOT NULL,
    cabin       TEXT NOT NULL,
    date        TEXT NOT NULL,
    miles       INTEGER NOT NULL,
    taxes_usd   REAL NOT NULL DEFAULT 0,
    seats       INTEGER NOT NULL DEFAULT 0,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_price_route ON price_history(route_id, program, cabin);

CREATE TABLE IF NOT EXISTS cash_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id    TEXT NOT NULL,
    carrier     TEXT NOT NULL,
    cabin       TEXT NOT NULL,
    date        TEXT NOT NULL,
    price_usd   REAL NOT NULL,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cash_route ON cash_history(route_id, cabin);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    stage      TEXT NOT NULL,
    route_id   TEXT,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id   TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts_sent (
    dedupe_key TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    data       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def record_observation(
    conn: sqlite3.Connection,
    route_id: str,
    program: str,
    cabin: str,
    date: str,
    miles: int,
    taxes_usd: float,
    seats: int,
) -> None:
    conn.execute(
        "INSERT INTO price_history (route_id, program, cabin, date, miles, taxes_usd, seats, observed_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (route_id, program, cabin, date, miles, taxes_usd, seats, _now()),
    )
    conn.commit()


def get_baseline(
    conn: sqlite3.Connection, route_id: str, program: str, cabin: str
) -> Optional[int]:
    """Baseline = cheapest award miles ever observed for route/program/cabin."""
    row = conn.execute(
        "SELECT MIN(miles) AS m FROM price_history"
        " WHERE route_id=? AND program=? AND cabin=? AND miles > 0",
        (route_id, program, cabin),
    ).fetchone()
    return int(row["m"]) if row and row["m"] is not None else None


def record_cash_observation(
    conn: sqlite3.Connection,
    route_id: str,
    carrier: str,
    cabin: str,
    date: str,
    price_usd: float,
) -> None:
    conn.execute(
        "INSERT INTO cash_history (route_id, carrier, cabin, date, price_usd, observed_at)"
        " VALUES (?,?,?,?,?,?)",
        (route_id, carrier, cabin, date, price_usd, _now()),
    )
    conn.commit()


def get_cash_baseline(conn: sqlite3.Connection, route_id: str, cabin: str) -> Optional[float]:
    """Baseline = cheapest cash fare ever observed for route/cabin (USD)."""
    row = conn.execute(
        "SELECT MIN(price_usd) AS p FROM cash_history"
        " WHERE route_id=? AND cabin=? AND price_usd > 0",
        (route_id, cabin),
    ).fetchone()
    return float(row["p"]) if row and row["p"] is not None else None


def seen_before(conn: sqlite3.Connection, route_id: str, program: str, cabin: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM price_history WHERE route_id=? AND program=? AND cabin=? LIMIT 1",
        (route_id, program, cabin),
    ).fetchone()
    return row is not None


def log_event(conn: sqlite3.Connection, stage: str, route_id: Optional[str], payload: dict) -> int:
    cur = conn.execute(
        "INSERT INTO events (stage, route_id, payload, created_at) VALUES (?,?,?,?)",
        (stage, route_id, json.dumps(payload, default=str), _now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def save_deal(conn: sqlite3.Connection, route_id: str, dedupe_key: str, payload: dict) -> None:
    conn.execute(
        "INSERT INTO deals (route_id, dedupe_key, payload, created_at) VALUES (?,?,?,?)",
        (route_id, dedupe_key, json.dumps(payload, default=str), _now()),
    )
    conn.commit()


def save_profile_data(conn: sqlite3.Connection, data: dict) -> None:
    conn.execute(
        "INSERT INTO profile (id, data, updated_at) VALUES (1, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
        (json.dumps(data, default=str), _now()),
    )
    conn.commit()


def load_profile_data(conn: sqlite3.Connection) -> Optional[dict]:
    row = conn.execute("SELECT data FROM profile WHERE id=1").fetchone()
    return json.loads(row["data"]) if row else None


def already_alerted(conn: sqlite3.Connection, dedupe_key: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM alerts_sent WHERE dedupe_key=?", (dedupe_key,)
    ).fetchone()
    return row is not None


def mark_alerted(conn: sqlite3.Connection, dedupe_key: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO alerts_sent (dedupe_key, created_at) VALUES (?,?)",
        (dedupe_key, _now()),
    )
    conn.commit()

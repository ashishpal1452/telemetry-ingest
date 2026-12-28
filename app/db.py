"""SQLite access layer for telemetry-ingest."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "telemetry.db")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, roll back on error, always close.

    (``with sqlite3.connect(...)`` alone commits but never closes, which leaks
    a file descriptor per request.)
    """
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ping() -> bool:
    """Readiness probe: can we open the database and run a trivial query?"""
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except sqlite3.Error:
        return False


def init_db() -> None:
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                device_name TEXT,
                ts INTEGER NOT NULL,
                battery REAL,
                lat REAL,
                lon REAL,
                altitude REAL,
                checksum TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_telemetry_device_ts ON telemetry (device_id, ts)"
        )


def insert_telemetry(rec: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO telemetry "
            "(device_id, device_name, ts, battery, lat, lon, altitude, checksum) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rec["device_id"],
                rec.get("device_name"),
                rec["ts"],
                rec["battery"],
                rec["lat"],
                rec["lon"],
                rec["altitude"],
                rec["checksum"],
            ),
        )


def latest_for_device(device_id: str, limit: int = 10) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM telemetry WHERE device_id = ? ORDER BY ts DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def _escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input is matched literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_by_name(name: str, limit: int = 50) -> list[dict]:
    """Substring search used by the ops dashboard.

    The term is bound as a parameter (no SQL injection) and its LIKE
    wildcards are escaped (a bare "%" no longer dumps the whole table).
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM telemetry WHERE device_name LIKE ? ESCAPE '\\' "
            "ORDER BY ts DESC LIMIT ?",
            (f"%{_escape_like(name)}%", limit),
        ).fetchall()
    return [dict(r) for r in rows]

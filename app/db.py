"""SQLite access layer for telemetry-ingest."""
import os
import sqlite3

DB_PATH = os.getenv("DB_PATH", "telemetry.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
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


def insert_telemetry(rec: dict):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO telemetry (device_id, device_name, ts, battery, lat, lon, altitude, checksum) "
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


def latest_for_device(device_id: str, limit: int = 10):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM telemetry WHERE device_id = ? ORDER BY ts DESC LIMIT ?",
            (device_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def search_by_name(name: str):
    # quick search used by the ops dashboard
    query = "SELECT * FROM telemetry WHERE device_name LIKE '%" + name + "%' LIMIT 50"
    with get_conn() as conn:
        rows = conn.execute(query).fetchall()
    return [dict(r) for r in rows]

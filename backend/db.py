"""SQLite storage for passenger-count records (Passenger Count Database [D])."""
import sqlite3
from pathlib import Path

DEFAULT_DB = Path(__file__).with_name("passenger.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS counts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stop_id     TEXT    NOT NULL,
    count       INTEGER NOT NULL CHECK (count BETWEEN 0 AND 100),
    observed_at TEXT    NOT NULL,   -- ISO-8601 UTC, e.g. 2026-12-04T01:30:00Z
    received_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_counts_stop_time ON counts (stop_id, observed_at);
"""


def connect(db_path=None):
    conn = sqlite3.connect(str(db_path or DEFAULT_DB))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path=None):
    conn = connect(db_path)
    try:
        with conn:
            conn.executescript(SCHEMA)
    finally:
        conn.close()


def insert_count(db_path, stop_id, count, observed_at_iso):
    conn = connect(db_path)
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO counts (stop_id, count, observed_at) VALUES (?, ?, ?)",
                (stop_id, count, observed_at_iso),
            )
            return cur.lastrowid
    finally:
        conn.close()


def fetch_counts(db_path, stop_id, since_iso=None, until_iso=None, limit=None):
    """Return rows (oldest first) for one stop, optionally limited to a time window."""
    sql = "SELECT id, stop_id, count, observed_at FROM counts WHERE stop_id = ?"
    args = [stop_id]
    if since_iso:
        sql += " AND observed_at >= ?"
        args.append(since_iso)
    if until_iso:
        sql += " AND observed_at <= ?"
        args.append(until_iso)
    sql += " ORDER BY observed_at ASC, id ASC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    conn = connect(db_path)
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def latest_count(db_path, stop_id):
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT count FROM counts WHERE stop_id = ? "
            "ORDER BY observed_at DESC, id DESC LIMIT 1",
            (stop_id,),
        ).fetchone()
        return row["count"] if row else None
    finally:
        conn.close()
        

def list_stops(db_path):
    conn = connect(db_path)
    try:
        return [r["stop_id"] for r in conn.execute("SELECT DISTINCT stop_id FROM counts ORDER BY stop_id")]
    finally:
        conn.close()
"""SQLite storage for passenger-count records (Passenger Count Database [D])."""
import sqlite3
from datetime import datetime
from pathlib import Path

from . import recommend

DEFAULT_DB = Path(__file__).with_name("passenger.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS counts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    stop_id     TEXT    NOT NULL,
    count       INTEGER NOT NULL CHECK (count BETWEEN 0 AND 100),
    entries     INTEGER,
    exits       INTEGER,
    left_exits  INTEGER,
    right_exits INTEGER,
    boarding_period_id INTEGER,
    additional_boarded INTEGER,
    observed_seconds REAL,
    event_id    TEXT,
    observed_at TEXT    NOT NULL,   -- ISO-8601 UTC, e.g. 2026-12-04T01:30:00Z
    received_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_counts_stop_time ON counts (stop_id, observed_at);
CREATE TABLE IF NOT EXISTS driver_waits (
    stop_id        TEXT PRIMARY KEY,
    session_id     TEXT NOT NULL,
    first_after_id INTEGER NOT NULL,
    started        REAL NOT NULL,
    duration       INTEGER NOT NULL,
    potential      INTEGER,
    target         INTEGER NOT NULL,
    quiet_seconds  INTEGER NOT NULL,
    finished       TEXT
);
CREATE TABLE IF NOT EXISTS boarding_periods (
    id             INTEGER PRIMARY KEY,
    stop_id        TEXT NOT NULL,
    effective_from REAL NOT NULL,
    side           TEXT NOT NULL CHECK (side IN ('left','right')),
    session_id     TEXT
);
CREATE INDEX IF NOT EXISTS idx_boarding_stop_time ON boarding_periods (stop_id, effective_from, id);
CREATE INDEX IF NOT EXISTS idx_boarding_session ON boarding_periods (session_id, effective_from);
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
            # Upgrade existing count-only databases in place. NULL means unknown,
            # distinct from a measured interval with zero arrivals.
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(counts)")}
            for name, kind in (("entries", "INTEGER"), ("exits", "INTEGER"),
                               ("left_exits", "INTEGER"), ("right_exits", "INTEGER"),
                               ("boarding_period_id", "INTEGER"),
                               ("additional_boarded", "INTEGER"),
                               ("observed_seconds", "REAL"), ("event_id", "TEXT")):
                if name not in existing:
                    conn.execute(f"ALTER TABLE counts ADD COLUMN {name} {kind}")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_event "
                         "ON counts(stop_id, event_id)")
            # Existing installations can already have a bus at the stop.
            conn.execute("""
                INSERT INTO boarding_periods (stop_id, effective_from, side, session_id)
                SELECT stop_id, started, 'right', session_id FROM driver_waits w
                WHERE NOT EXISTS (SELECT 1 FROM boarding_periods p WHERE p.stop_id=w.stop_id)
            """)
            conn.execute("""
                CREATE VIEW IF NOT EXISTS movement_records AS
                SELECT c.*, p.session_id AS bus_session, p.side AS boarding_side,
                       CASE WHEN p.session_id IS NULL THEN NULL
                            WHEN p.side='left' THEN c.left_exits ELSE c.right_exits END AS boarded
                FROM counts c LEFT JOIN boarding_periods p ON p.id=c.boarding_period_id
            """)
    finally:
        conn.close()


def insert_count(db_path, stop_id, count, observed_at_iso, *, entries=None,
                 exits=None, observed_seconds=None, event_id=None,
                 left_exits=None, right_exits=None, exit_wait_ms=None):
    # API requests already have a parsed timestamp. Seed scripts also use ISO strings.
    observed = (observed_at_iso if isinstance(observed_at_iso, datetime)
                else recommend.parse_iso_utc(observed_at_iso))
    observed_at_iso = recommend.to_iso_z(observed)
    observed_time = observed.timestamp() if left_exits is not None else None
    conn = connect(db_path)
    try:
        with conn:
            period_id = additional = None
            if observed_time is not None:
                # Resolve the bus and side at capture time, even for queued records.
                # A side change starts another period for the same bus.
                conn.execute("BEGIN IMMEDIATE")
                period = conn.execute("""
                    SELECT id, side, session_id FROM boarding_periods
                    WHERE stop_id=? AND effective_from<=?
                    ORDER BY effective_from DESC, id DESC LIMIT 1
                """, (stop_id, observed_time)).fetchone()
                if period:
                    period_id = period["id"]
                    if period["session_id"] and exit_wait_ms is not None:
                        started = conn.execute("""
                            SELECT MIN(effective_from) FROM boarding_periods WHERE session_id=?
                        """, (period["session_id"],)).fetchone()[0]
                        # Use the first sighting of each confirmed passenger, even
                        # if they boarded out of order. Only retain the aggregate.
                        elapsed_us = round((observed_time - started) * 1_000_000)
                        additional = sum(ms * 1000 < elapsed_us for ms in exit_wait_ms[period["side"]])
            cur = conn.execute("""
                INSERT INTO counts (stop_id, count, observed_at, entries, exits, observed_seconds,
                                    event_id, left_exits, right_exits, boarding_period_id, additional_boarded)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(stop_id, event_id) DO NOTHING
            """, (stop_id, count, observed_at_iso, entries, exits, observed_seconds, event_id,
                  left_exits, right_exits, period_id, additional))
            if not cur.rowcount:  # ACK lost after commit, a queued record was retried
                row = conn.execute(
                    "SELECT id, count, observed_at, entries, exits, observed_seconds, left_exits, right_exits, additional_boarded "
                    "FROM counts WHERE stop_id=? AND event_id=?", (stop_id, event_id)
                ).fetchone()
                if tuple(row)[1:] != (count, observed_at_iso, entries, exits, observed_seconds,
                                      left_exits, right_exits, additional):
                    raise ValueError("event_id already used for different data")
                return row["id"]
            return cur.lastrowid
    finally:
        conn.close()


def fetch_counts(db_path, stop_id, since_iso=None, until_iso=None, limit=None):
    """Return rows (oldest first) for one stop, optionally limited to a time window."""
    sql = ("SELECT id, stop_id, count, observed_at, entries, exits, observed_seconds, "
           "left_exits, right_exits, boarding_side, boarded, additional_boarded "
           "FROM movement_records WHERE stop_id = ?")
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

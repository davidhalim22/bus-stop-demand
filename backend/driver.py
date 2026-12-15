"""One fixed wait per stop. Decisions are checked again when a button is pressed."""
from datetime import datetime, timezone
import math
import time
from uuid import uuid4

from . import db, recommend


class Conflict(ValueError):
    """The driver action is no longer available for this bus."""


class DriverWaits:
    def __init__(self, path, clock=None):
        self.path = path
        # Persist absolute start times across restarts, but measure elapsed time
        # with a monotonic clock even if Windows corrects its wall clock.
        origin = time.time() - time.monotonic()
        self.clock = clock or (lambda: origin + time.monotonic())
        self.cameras = {}

    def heartbeat(self, stop, count, directional_exits=False, timed_exits=False):
        # A stopped or uncertain camera must not be treated as an empty stop.
        self.cameras[stop] = (self.clock(), count, directional_exits, timed_exits)

    def _state(self, conn, stop, now):
        seen, count, directional, timed = self.cameras.get(stop, (0, None, False, False))
        online = stop in self.cameras and 0 <= now - seen < 5
        row = conn.execute("SELECT * FROM driver_waits WHERE stop_id=?", (stop,)).fetchone()
        period = conn.execute("""
            SELECT side FROM boarding_periods WHERE stop_id=?
            ORDER BY effective_from DESC, id DESC LIMIT 1
        """, (stop,)).fetchone()
        state = dict(phase="idle", session_id=None, can_end_early=False, early_reason=None,
                     boarding_side=period["side"] if period else "right", boarded=0,
                     additional_boarded=0, timed_exits=online and timed,
                     directional_exits=online and directional,
                     remaining_ms=0, camera_online=online, live_count=count if online else None)
        if row is None:
            return state

        # Ignore pre-arrival history, delayed older uploads and count-only simulator
        # snapshots. Each confirmed entry counts even if somebody exits at once.
        start = datetime.fromtimestamp(row["started"], timezone.utc)
        arrivals, last, boarded, additional = conn.execute("""
            SELECT COALESCE(SUM(entries), 0), MAX(CASE WHEN entries>0 THEN observed_at END),
                   COALESCE(SUM(CASE WHEN bus_session=? THEN boarded END), 0),
                   COALESCE(SUM(CASE WHEN bus_session=? THEN additional_boarded END), 0)
            FROM movement_records WHERE stop_id=? AND id>? AND observed_at>=?
        """, (row["session_id"], row["session_id"], stop, row["first_after_id"],
              recommend.to_iso_z(start))).fetchone()
        # Captures are truncated to whole seconds. Round up before checking silence.
        last_arrival = recommend.parse_iso_utc(last).timestamp() + 1 if last else row["started"]
        quiet = max(0, int(now - max(last_arrival, row["started"])))
        left = max(0, row["duration"] - max(0, now - row["started"]))
        finished = row["finished"]
        if not finished and left == 0:
            finished = "elapsed"
        reason = None
        if not finished:
            if additional >= row["target"]:
                reason = "boardings"
            elif quiet >= row["quiet_seconds"] and online and count == 0:
                reason = "empty"

        state.update(phase="complete" if finished else "waiting",
                     session_id=row["session_id"], duration_seconds=row["duration"],
                     remaining_ms=0 if finished else math.ceil(left * 1000),
                     potential_passengers=row["potential"], entries=arrivals, boarded=boarded,
                     additional_boarded=additional,
                     target=row["target"], quiet_seconds=row["quiet_seconds"],
                     seconds_since_entry=quiet, early_reason=reason,
                     can_end_early=bool(reason), finished=finished)
        return state

    def read(self, stop):
        conn = db.connect(self.path)
        try:
            return self._state(conn, stop, self.clock())
        finally:
            conn.close()

    def action(self, stop, action, session_id, forecast, quiet_seconds, side=None):
        conn = db.connect(self.path)
        try:
            with conn:
                # Serialize double clicks, concurrent tabs and arriving count records.
                conn.execute("BEGIN IMMEDIATE")
                # Match the precision of the Pi's ISO timestamps at a boundary.
                now = round(self.clock(), 6)
                state = self._state(conn, stop, now)
                selected = state["boarding_side"]
                if action == "arrive":
                    if state["phase"] != "idle":
                        raise Conflict("This stop already has a bus.")
                    rec = forecast(stop, datetime.fromtimestamp(now, timezone.utc))
                    duration = min(5, rec["suggested_wait_min"] or 0) * 60
                    last_id = conn.execute("SELECT COALESCE(MAX(id),0) FROM counts").fetchone()[0]
                    session_id = uuid4().hex
                    conn.execute("""
                        INSERT INTO driver_waits
                        (stop_id, session_id, first_after_id, started, duration, potential,
                         target, quiet_seconds, finished) VALUES (?,?,?,?,?,?,?,?,?)
                    """, (stop, session_id, last_id, now, duration, rec["potential_passengers"],
                          4, quiet_seconds, "no_wait" if not duration else None))
                elif session_id != state["session_id"] or (not session_id and action != "set_side"):
                    raise Conflict("This bus session has changed. Refresh the dashboard.")
                elif action == "set_side":
                    if side == selected:
                        return state
                    selected = side
                elif action == "end_early":
                    if not state["can_end_early"]:
                        raise Conflict("Early completion is unavailable. Check the live conditions.")
                    conn.execute("UPDATE driver_waits SET finished=? WHERE stop_id=?",
                                 ("driver_" + state["early_reason"], stop))
                elif action == "depart":
                    if state["phase"] != "complete":
                        raise Conflict("Finish the wait before recording departure.")
                    conn.execute("DELETE FROM driver_waits WHERE stop_id=?", (stop,))
                    session_id = None
                else:
                    raise ValueError("Unknown action")
                # Boarding stays open after the countdown until the bus departs.
                if action in ("arrive", "depart", "set_side"):
                    conn.execute("""
                        INSERT INTO boarding_periods (stop_id, effective_from, side, session_id)
                        VALUES (?,?,?,?)
                    """, (stop, now, selected, session_id))
                return self._state(conn, stop, now)
        finally:
            conn.close()

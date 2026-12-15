"""Flask backend: Data Ingestion API + trend + recommendation endpoints.

INT-01  POST /api/counts          Pi -> Data Ingestion API   (201 / 400)
INT-03  GET  /api/recommendation  Pi -> Demand Analysis      (potential + suggested wait)
FR-03   GET  /api/trend           historical demand per local hour
FR-02   GET  /api/counts          read stored records back (for verification)

Run:  python -m backend.app          (listens on 0.0.0.0:5000)
"""
import math
import os
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request, send_from_directory

from . import db, recommend
from .driver import Conflict, DriverWaits


def create_app(db_path=None, tz_offset_hours=None):
    app = Flask(__name__)
    app.config["DB_PATH"] = str(db_path or os.environ.get("BUS_DB") or db.DEFAULT_DB)
    for key, default, maximum in (("TARGET_PASSENGERS", 4, 100), ("MAX_WAIT_MIN", 5, 99),
                                  ("EARLY_IDLE_SECONDS", 120, 300),
                                  ("MIN_OBSERVATION_MINUTES", 10, 60 * recommend.LOOKBACK_DAYS)):
        value = int(os.environ.get(key, default))
        if not 1 <= value <= maximum:
            raise ValueError(f"{key} must be in 1..{maximum}")
        app.config[key] = value
    app.config["TZ_OFFSET"] = (
        tz_offset_hours
        if tz_offset_hours is not None
        else int(os.environ.get("TZ_OFFSET_HOURS", recommend.DEFAULT_TZ_OFFSET_HOURS))
    )
    db.init_db(app.config["DB_PATH"])
    waits = DriverWaits(app.config["DB_PATH"])
    app.extensions["driver_waits"] = waits

    def bad(msg, code=400):
        return jsonify({"error": msg}), code

    @app.get("/")
    def dashboard():
        return send_from_directory(os.path.join(app.root_path, "static"), "dashboard.html")

    @app.get("/api/stops")
    def stops():
        return jsonify({"stops": db.list_stops(app.config["DB_PATH"])})

    @app.get("/links")
    def home():
        links = [
            ("/api/health", "health check"),
            ("/api/counts?stop_id=STOP-A", "stored records, STOP-A (FR-02)"),
            ("/api/trend?stop_id=STOP-A&days=7", "hourly demand trend, STOP-A (FR-03)"),
            ("/api/recommendation?stop_id=STOP-A", "potential passengers + suggested wait, STOP-A (FR-04)"),
            ("/api/recommendation?stop_id=STOP-B&current=3", "same for STOP-B with 3 people waiting"),
        ]
        items = "".join(f'<li><a href="{u}">{u}</a> - {d}</li>' for u, d in links)
        return (
            "<h2>Smart Bus Stop backend is running</h2>"
            "<p>This is an API. Try:</p><ul>" + items + "</ul>"
            "<p>Data is only there for STOP-A / STOP-B after "
            "<code>python -m backend.seed_demo</code>, or once the Pi sends records.</p>"
        )

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok"})

    # ---------- INT-01 ----------
    @app.post("/api/counts")
    def post_count():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return bad("body must be a JSON object")

        stop_id = data.get("stop_id")
        if not isinstance(stop_id, str) or not stop_id.strip() or len(stop_id) > 64:
            return bad("stop_id must be a non-empty string (max 64 chars)")

        count = data.get("count")
        # bool is a subclass of int in Python, so reject it explicitly
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 100:
            return bad("count must be an integer between 0 and 100")

        try:
            observed = recommend.parse_iso_utc(data.get("observed_at"))
        except (ValueError, TypeError):
            return bad("observed_at must be an ISO-8601 timestamp")

        movement = ("entries", "exits", "observed_seconds")
        directions = ("left_exits", "right_exits")
        if any(k in data for k in directions):
            left, right = (data.get(k) for k in directions)
            if (type(left) is not int or type(right) is not int or min(left, right) < 0
                    or type(data.get("exits")) is not int or left + right > data["exits"]):
                return bad("left_exits and right_exits must be nonnegative integers totaling at most exits")
        if any(k in data for k in movement):
            entries, exits, seconds = (data.get(k) for k in movement)
            if any(type(n) is not int or not 0 <= n <= 100 for n in (entries, exits)):
                return bad("entries and exits must be integers between 0 and 100")
            if entries > count or count + exits - entries > 100:
                return bad("impossible occupancy transition")
            if (type(seconds) not in (int, float) or not 0 <= seconds <= 86400
                    or not math.isfinite(seconds)):
                return bad("observed_seconds must be between 0 and 86400")
        if "exit_wait_ms" in data:
            waits_by_side = data["exit_wait_ms"]
            if not isinstance(waits_by_side, dict) or set(waits_by_side) != {"left", "right"}:
                return bad("exit_wait_ms must include left and right lists")
            for side, durations in waits_by_side.items():
                if (not isinstance(durations, list) or len(durations) > data.get(side + "_exits", -1)
                        or any(type(ms) is not int or ms < 0 for ms in durations)):
                    return bad("Each timed exit requires a matching direction and nonnegative integer milliseconds")
        event_id = data.get("event_id")
        if event_id is not None and (not isinstance(event_id, str) or
                                     not event_id.strip() or len(event_id) > 64):
            return bad("invalid event_id")
        try:
            record_id = db.insert_count(
                app.config["DB_PATH"], stop_id.strip(), count, observed,
                event_id=event_id, exit_wait_ms=data.get("exit_wait_ms"),
                **{k: data.get(k) for k in movement + directions}
            )
        except ValueError as exc:
            return bad(str(exc))
        return jsonify({"id": record_id}), 201

    # ---------- FR-02 (read back) ----------
    @app.get("/api/counts")
    def list_counts():
        stop_id = request.args.get("stop_id", "").strip()
        if not stop_id:
            return bad("stop_id is required")
        try:
            limit = max(1, min(int(request.args.get("limit", 100)), 1000))
        except ValueError:
            return bad("limit must be an integer")
        rows = db.fetch_counts(app.config["DB_PATH"], stop_id)
        return jsonify({"stop_id": stop_id, "records": rows[-limit:]})

    # ---------- FR-03 ----------
    @app.get("/api/trend")
    def trend():
        stop_id = request.args.get("stop_id", "").strip()
        if not stop_id:
            return bad("stop_id is required")
        try:
            days = max(1, min(int(request.args.get("days", 7)), 90))
        except ValueError:
            return bad("days must be an integer")
        now = datetime.now(timezone.utc)
        since = now - timedelta(days=days)
        rows = db.fetch_counts(app.config["DB_PATH"], stop_id, since_iso=recommend.to_iso_z(since),
                               until_iso=recommend.to_iso_z(now))
        return jsonify(
            {
                "stop_id": stop_id,
                "days": days,
                "tz_offset_hours": app.config["TZ_OFFSET"],
                "hours": recommend.hourly_trend(rows, app.config["TZ_OFFSET"], since),
            }
        )

    # ---------- INT-03 / FR-04 ----------
    @app.get("/api/recommendation")
    def recommendation():
        stop_id = request.args.get("stop_id", "").strip()
        if not stop_id:
            return bad("stop_id is required")

        at = request.args.get("at")  # optional, used by tests/demos
        try:
            now = recommend.parse_iso_utc(at) if at else datetime.now(timezone.utc)
        except ValueError:
            return bad("at must be an ISO-8601 timestamp")

        current = request.args.get("current")
        if current is not None:
            try:
                current = int(current)
            except ValueError:
                return bad("current must be an integer")
            if not 0 <= current <= 100:
                return bad("current must be between 0 and 100")

        return jsonify(forecast(stop_id, now, current))

    def forecast(stop_id, now, current=None):
        if current is None:
            current = db.latest_count(app.config["DB_PATH"], stop_id) or 0
        since = recommend.to_iso_z(now - timedelta(days=recommend.LOOKBACK_DAYS))
        rows = db.fetch_counts(
            app.config["DB_PATH"], stop_id, since_iso=since, until_iso=recommend.to_iso_z(now)
        )
        out = recommend.suggest(
            rows, now, current, app.config["TZ_OFFSET"],
            target=app.config["TARGET_PASSENGERS"], max_wait=app.config["MAX_WAIT_MIN"],
            min_minutes=app.config["MIN_OBSERVATION_MINUTES"],
        )
        out["stop_id"] = stop_id
        out["current_count"] = current
        out["presentation"] = os.path.basename(app.config["DB_PATH"]) == "presentation.db"
        return out

    @app.route("/api/wait", methods=["GET", "POST"])
    def driver_wait():
        data = request.get_json(silent=True) if request.method == "POST" else request.args
        stop = data.get("stop_id") if isinstance(data, dict) else None
        if not isinstance(stop, str) or not 1 <= len(stop.strip()) <= 64:
            return bad("stop_id is required")
        stop = stop.strip()
        if request.method != "POST":
            return jsonify(waits.read(stop)), 200, {"Cache-Control": "no-store"}
        action = data.get("action")
        if action == "sync":
            count = data.get("count")
            if count is not None and (type(count) is not int or not 0 <= count <= 100):
                return bad("Invalid camera count")
            waits.heartbeat(stop, count, data.get("directional_exits") is True,
                            data.get("timed_exits") is True)
            return jsonify(**waits.read(stop), server_time=waits.clock())
        if action not in ("arrive", "end_early", "depart", "set_side"):
            return bad("Unknown driver action")
        side = data.get("boarding_side")
        if action == "set_side" and side not in ("left", "right"):
            return bad("Choose left or right for boarding")
        try:
            result = waits.action(stop, action, data.get("session_id"), forecast,
                                  app.config["EARLY_IDLE_SECONDS"], side)
        except Conflict as exc:
            return bad(str(exc), 409)
        return jsonify(result)

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))

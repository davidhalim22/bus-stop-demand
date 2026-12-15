"""INT-01/03, FR-03/04 and the report's normal, capped and unavailable cases."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend import db, recommend
from backend.app import create_app
from pi.uplink import Uplink


AT = "2026-12-15T01:30:00Z"
RECORD = dict(stop_id="A", count=12, observed_at="2026-12-14T01:20:00Z",
              entries=5, exits=5, observed_seconds=600)


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "passenger.db"
        self.app = create_app(self.path, tz_offset_hours=7)
        self.app.config.update(TARGET_PASSENGERS=4, MAX_WAIT_MIN=10, MIN_OBSERVATION_MINUTES=10)
        self.client = self.app.test_client()

    def rec(self, at=AT):
        return self.client.get("/api/recommendation", query_string=dict(
            stop_id="A", at=at, current=12)).get_json()

    def post(self, **updates):
        return self.client.post("/api/counts", json={**RECORD, **updates})

    def test_same_rate_with_different_forecast_windows(self):
        self.assertEqual(self.post().status_code, 201)
        self.post(stop_id="B", entries=10)
        self.post(observed_at="2026-12-14T03:20:00Z", entries=10)
        self.post(observed_at="2026-11-01T01:20:00Z", entries=10)
        normal = self.rec()
        self.assertEqual(normal["arrivals_per_minute"], 0.5)
        self.assertEqual(normal["potential_passengers"], 4)
        self.assertEqual(normal["suggested_wait_min"], 8)
        self.app.config["MAX_WAIT_MIN"] = 5
        capped = self.rec()
        self.assertEqual(capped["suggested_wait_min"], 3)
        self.assertEqual(capped["expected_arrivals"], 2.5)
        self.assertEqual(capped["potential_passengers"], 2)

    def test_what_if_wait_tracks_potential_by_hour(self):
        self.app.config["MAX_WAIT_MIN"] = 5
        # Each hour has ten minutes of observations at the same stop.
        cases = [(1, 0, 0), (3, 1, 2), (5, 2, 3), (7, 3, 4), (8, 4, 5), (12, 4, 4)]
        for hour, (entries, potential, wait) in enumerate(cases, start=1):
            with self.subTest(entries=entries):
                self.post(observed_at=f"2026-12-14T{hour:02}:20:00Z", entries=entries, exits=entries)
                rec = self.rec(at=f"2026-12-15T{hour:02}:30:00Z")
                self.assertEqual(rec["hour_local"], hour + 7)
                self.assertEqual(rec["potential_passengers"], potential)
                self.assertEqual(rec["suggested_wait_min"], wait)

    def test_no_positive_rate_or_too_little_observation(self):
        for _ in range(10):
            db.insert_count(self.path, "A", 80, RECORD["observed_at"])
        self.post(entries=0, exits=0, observed_seconds=300)
        self.assertIsNone(self.rec()["suggested_wait_min"])
        self.post(entries=0, exits=0, observed_at="2026-12-14T01:25:00Z", observed_seconds=300)
        result = self.rec()
        self.assertEqual(result["arrivals_per_minute"], 0)
        self.assertIsNone(result["potential_passengers"])
        self.assertIsNone(result["suggested_wait_min"])

    def test_weighted_occupancy_and_hour_boundary(self):
        rows = [dict(RECORD, count=8, entries=4, exits=0,
                     observed_at="2026-12-14T01:05:00Z"),
                dict(RECORD, count=8, entries=0, exits=0,
                     observed_at="2026-12-14T01:20:00Z", observed_seconds=900)]
        trend = recommend.hourly_trend(rows)
        self.assertEqual(trend[7]["observed_seconds"], 300)
        self.assertEqual(trend[7]["avg_count"], 4)
        self.assertEqual(trend[7]["entries"], 0)
        self.assertEqual(trend[8]["entries"], 4)
        self.assertEqual(trend[8]["avg_count"], 7)

    def test_malformed_or_impossible_transition_is_not_stored(self):
        for change in (dict(entries=-1), dict(exits=True), dict(entries=None),
                       dict(observed_seconds=-1), dict(observed_seconds="60"),
                       dict(observed_seconds=1e99), dict(count=0, entries=1),
                       dict(count=100, entries=0, exits=1), dict(event_id="")):
            with self.subTest(change=change):
                self.assertEqual(self.post(**change).status_code, 400)
        self.assertEqual(db.fetch_counts(self.path, "A"), [])
        self.assertEqual(self.client.get("/api/recommendation?stop_id=A&current=101").status_code, 400)

    def test_response_lost_after_commit_and_pi_restart(self):
        queue = self.path.with_suffix(".json")

        def post(url, json, timeout):
            response = self.client.post("/api/counts", json=json)
            if lost:
                raise TimeoutError()
            return response

        lost = True
        up = Uplink("http://test", "A", queue_path=queue, http_post=post)
        up.submit(12, RECORD["observed_at"], entries=5, exits=5, observed_seconds=600)
        self.assertEqual(up.flush_once(), 0)
        lost = False
        restarted = Uplink("http://test", "A", queue_path=queue, http_post=post)
        self.assertEqual(restarted.flush_once(), 1)
        self.assertEqual(len(db.fetch_counts(self.path, "A")), 1)
        self.assertEqual(self.rec()["observation_minutes"], 10)
        self.assertEqual(len(restarted.queue), 0)

    def test_reused_event_identifier_cannot_change_record(self):
        first = self.post(event_id="one")
        self.assertEqual(self.post(event_id="one").get_json(), first.get_json())
        self.assertEqual(self.post(event_id="one", count=11).status_code, 400)

    def test_upgrade_preserves_count_only_history(self):
        old = self.path.with_name("old.db")
        con = sqlite3.connect(old)
        try:
            con.execute("CREATE TABLE counts(id INTEGER PRIMARY KEY, stop_id TEXT, "
                        "count INTEGER, observed_at TEXT, received_at TEXT)")
            con.execute("INSERT INTO counts VALUES(1, 'A', 4, ?, NULL)", (AT,))
            con.commit()
        finally:
            con.close()
        db.init_db(old)
        db.init_db(old)
        db.insert_count(old, "A", 5, AT, entries=1, exits=0, observed_seconds=60)
        rows = db.fetch_counts(old, "A")
        self.assertEqual([r["count"] for r in rows], [4, 5])
        self.assertEqual([r["entries"] for r in rows], [None, 1])

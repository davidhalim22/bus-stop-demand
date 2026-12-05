import os
import tempfile
import unittest

from backend import db
from backend.app import create_app

# 12 records at 08:xx WIB (= 01:xx UTC) on different days, each with count 8
HISTORY_COUNT = 8
AT = "2026-12-04T01:30:00Z"  # 08:30 WIB


class BackendTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.app = create_app(self.path, tz_offset_hours=7)
        self.client = self.app.test_client()

    def tearDown(self):
        os.remove(self.path)

    def seed(self, n=12, count=HISTORY_COUNT, stop="STOP-A"):
        for day in range(1, n + 1):
            db.insert_count(self.path, stop, count, f"2026-11-{day + 10:02d}T01:15:00Z")

    def post(self, body):
        return self.client.post("/api/counts", json=body)

    # ---- INT-01 / FR-02 ----
    def test_valid_record_is_stored_and_retrievable(self):
        r = self.post({"stop_id": "STOP-A", "count": 5, "observed_at": "2026-12-04T01:00:00Z"})
        self.assertEqual(r.status_code, 201)
        self.assertIn("id", r.get_json())
        rows = self.client.get("/api/counts?stop_id=STOP-A").get_json()["records"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["stop_id"], rows[0]["count"], rows[0]["observed_at"]),
                         ("STOP-A", 5, "2026-12-04T01:00:00Z"))

    def test_invalid_records_rejected_with_400_and_not_stored(self):
        good_ts = "2026-12-04T01:00:00Z"
        bad = [
            {"stop_id": "STOP-A", "count": 101, "observed_at": good_ts},
            {"stop_id": "STOP-A", "count": -1, "observed_at": good_ts},
            {"stop_id": "STOP-A", "count": "5", "observed_at": good_ts},
            {"stop_id": "STOP-A", "count": True, "observed_at": good_ts},
            {"stop_id": "STOP-A", "count": 2.5, "observed_at": good_ts},
            {"stop_id": "", "count": 5, "observed_at": good_ts},
            {"count": 5, "observed_at": good_ts},
            {"stop_id": "STOP-A", "count": 5, "observed_at": "yesterday-ish"},
            {"stop_id": "STOP-A", "count": 5},
        ]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(self.client.get("/api/counts?stop_id=STOP-A").get_json()["records"], [])

    def test_non_json_body_is_400(self):
        r = self.client.post("/api/counts", data="not json", content_type="text/plain")
        self.assertEqual(r.status_code, 400)

    # ---- INT-03 / FR-04 (known dataset -> expected wait) ----
    def test_recommendation_known_dataset(self):
        self.seed()
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=2&at={AT}").get_json()
        self.assertEqual(r["typical_count"], 8.0)
        self.assertEqual(r["potential_passengers"], 6)      # 8 - 2
        self.assertEqual(r["suggested_wait_min"], 3)        # 6 * 30 s = 180 s

    def test_no_extra_wait_when_stop_already_full(self):
        self.seed()
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=8&at={AT}").get_json()
        self.assertEqual((r["potential_passengers"], r["suggested_wait_min"]), (0, 0))

    def test_wait_is_capped(self):
        self.seed(count=40)
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=0&at={AT}").get_json()
        self.assertEqual(r["suggested_wait_min"], 5)

    def test_insufficient_history_gives_na(self):
        self.seed(n=3)
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=2&at={AT}").get_json()
        self.assertIsNone(r["potential_passengers"])
        self.assertIsNone(r["suggested_wait_min"])

    def test_history_from_other_hour_or_stop_is_ignored(self):
        self.seed(stop="STOP-B")
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=0&at={AT}").get_json()
        self.assertIsNone(r["suggested_wait_min"])
        self.seed()
        other_hour = "2026-12-04T05:30:00Z"  # 12:30 WIB, no history at that hour
        r = self.client.get(f"/api/recommendation?stop_id=STOP-A&current=0&at={other_hour}").get_json()
        self.assertIsNone(r["suggested_wait_min"])

    # ---- FR-03 ----
    def test_trend_averages_by_local_hour(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
        for d, c in ((1, 4), (2, 8)):
            t = (now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.insert_count(self.path, "STOP-A", c, t)
        hours = self.client.get("/api/trend?stop_id=STOP-A&days=7").get_json()["hours"]
        h8 = hours[8]  # 01:00 UTC == 08:00 WIB
        self.assertEqual((h8["avg_count"], h8["samples"]), (6.0, 2))
        self.assertIsNone(hours[3]["avg_count"])


if __name__ == "__main__":
    unittest.main()
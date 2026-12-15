"""Bus sessions, driver-only early finish, LCD fallback and link loss."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from backend import db, recommend
from backend.app import create_app
from pi.counter import PassengerTracker
from pi.display import ArduinoDisplay
from pi.uplink import Uplink
from pi.wait import WaitDisplay


class DriverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.now = datetime(2026, 12, 16, 3, 30, tzinfo=timezone.utc).timestamp()
        self.connect()
        # One arrival a minute, hence four minutes. History predates this bus.
        db.insert_count(self.path, "A", 10, "2026-12-15T03:30:00Z",
                        entries=10, exits=0, observed_seconds=600)
        self.session = None

    def connect(self):
        self.app = create_app(self.path)
        self.app.extensions["driver_waits"].clock = lambda: self.now
        self.client = self.app.test_client()

    def command(self, action, status=200, stop="A", **extra):
        res = self.client.post("/api/wait", json=dict(stop_id=stop, action=action,
                                                      session_id=self.session, **extra))
        self.assertEqual(res.status_code, status, res.data)
        if status == 200 and stop == "A":
            self.session = res.json["session_id"]
        return res.json

    def read(self):
        return self.client.get("/api/wait?stop_id=A").json

    def event(self, entries, exits=0, age=0, event="test", count=None):
        observed = datetime.fromtimestamp(self.now-age, tz=timezone.utc)
        res = self.client.post("/api/counts", json=dict(
            stop_id="A", count=entries if count is None else count, entries=entries,
            exits=exits, observed_seconds=1, event_id=event, observed_at=recommend.to_iso_z(observed)))
        self.assertEqual(res.status_code, 201)

    def test_four_entries_do_not_unlock_early_departure(self):
        self.assertEqual(self.command("arrive")["remaining_ms"], 240000)
        self.now += 5
        self.command("end_early", 409)
        self.command("depart", 409)
        self.command("arrive", 409)
        self.event(5, age=90, event="backlog")
        self.event(3, event="three")
        self.event(3, event="three")  # delivery retry
        db.insert_count(self.path, "A", 90, "2026-12-16T03:30:05Z")  # snapshot
        self.assertEqual(self.read()["entries"], 3)
        self.assertFalse(self.read()["can_end_early"])
        self.event(1, exits=1, count=3, event="turnover")  # occupancy can stay the same
        self.now += 10
        self.connect()  # the web server can restart mid-countdown
        s = self.read()
        self.assertEqual((s["entries"], s["phase"], s["early_reason"]), (4, "waiting", None))
        self.assertEqual(s["remaining_ms"], 225000)
        self.assertEqual(s["additional_boarded"], 0)
        self.assertFalse(s["can_end_early"])
        self.command("end_early", 409)

    def test_four_additional_boardings_unlock_without_ending_and_depart_resets(self):
        self.command("arrive")
        original_id = self.session
        self.now += 2
        self.event(4)
        self.now += 40
        self.exit_record("board-three", 0, 3, count=1, exit_wait_ms={"left": [], "right": [40000]*3})
        self.assertEqual(self.read()["additional_boarded"], 3)
        self.command("end_early", 409)
        self.now += 2
        self.exit_record("board-last", 0, 1, exit_wait_ms={"left": [], "right": [42000]})
        self.connect()
        s = self.read()
        self.assertEqual((s["additional_boarded"], s["phase"], s["early_reason"]), (4, "waiting", "boardings"))
        self.assertEqual(s["remaining_ms"], 196000)
        self.assertTrue(s["can_end_early"])
        self.assertEqual(self.command("end_early")["finished"], "driver_boardings")
        self.assertEqual(self.read()["remaining_ms"], 0)
        self.command("arrive", 409)
        self.assertEqual(self.command("depart")["phase"], "idle")
        self.assertEqual(self.command("arrive")["entries"], 0)
        self.assertEqual(self.read()["additional_boarded"], 0)
        self.assertNotEqual(original_id, self.session)
        self.session = original_id
        self.command("end_early", 409)

    def test_quiet_requires_a_fresh_empty_measurement_and_rechecks_click(self):
        self.command("arrive")
        self.now += 119
        self.assertFalse(self.command("sync", count=0)["can_end_early"])
        self.now += 1
        self.assertEqual(self.read()["early_reason"], "empty")
        self.assertEqual(self.read()["remaining_ms"], 120000)
        self.assertFalse(self.command("sync", count=1)["can_end_early"])
        self.command("end_early", 409)
        self.assertFalse(self.command("sync", count=None)["can_end_early"])
        self.command("sync", count=0)
        self.now += 6
        self.assertFalse(self.read()["can_end_early"])  # lost contact
        self.command("sync", count=0)
        self.assertEqual(self.command("end_early")["finished"], "driver_empty")

    def test_new_entry_restarts_quiet_period_but_never_the_timer(self):
        self.command("arrive")
        self.now += 75
        self.event(1)
        self.now += 50
        self.assertFalse(self.command("sync", count=0)["can_end_early"])
        self.now += 73
        self.assertEqual(self.command("sync", count=0)["early_reason"], "empty")
        self.now += 42
        s = self.read()
        self.assertEqual((s["phase"], s["finished"], s["remaining_ms"]), ("complete", "elapsed", 0))
        self.command("end_early", 409)
        self.assertEqual(self.command("depart")["phase"], "idle")

    def test_no_forecast_and_absolute_cap_and_separate_stops(self):
        self.app.config.update(MAX_WAIT_MIN=30, TARGET_PASSENGERS=20)
        self.assertEqual(self.command("arrive")["duration_seconds"], 300)
        other = self.command("arrive", stop="B")
        self.assertEqual((other["phase"], other["finished"]), ("complete", "no_wait"))
        self.assertEqual(self.read()["phase"], "waiting")
        self.now += 300
        self.assertEqual(self.read()["finished"], "elapsed")

    def test_invalid_commands(self):
        self.command("not_an_action", 400)
        self.command("sync", 400, count=False)
        self.command("end_early", 409)
        self.assertEqual(self.client.get("/api/wait").status_code, 400)
        self.assertEqual(self.client.post("/api/wait", json=[]).status_code, 400)

    def exit_record(self, event, left, right, at=None, **extra):
        when = datetime.fromtimestamp(self.now if at is None else at, timezone.utc)
        record = dict(stop_id="A", event_id=event, observed_at=when.isoformat(),
                      count=0, observed_seconds=1, entries=0, exits=left+right,
                      left_exits=left, right_exits=right)
        return self.client.post("/api/counts", json={**record, **extra})

    def test_early_newcomer_and_late_original_passenger_in_same_camera_run(self):
        tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
        start = self.now
        radio = Uplink("", "A", queue_path=self.path.with_suffix(".json"),
                       http_post=lambda url, json, timeout: self.client.post(url, json=json))

        def frame(second, original=None, newcomer=None):
            self.now = start + second
            boxes = [(x-5, y, 10, 25, 0.9) for x, y in ((original, 10), (newcomer, 60))
                     if x is not None]
            m = tracker.observe(boxes, 100, 100, captured_at=second)
            if m:
                radio.submit(m.count, datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                             entries=m.entries, exits=m.exits, observed_seconds=1,
                             left_exits=m.left_exits, right_exits=m.right_exits,
                             exit_wait_ms={"left": list(m.left_wait_ms), "right": list(m.right_wait_ms)})
                self.assertEqual(radio.flush_once(), 1)

        for second in (-4, -3, -2):
            frame(second)
        frame(-1, 60)  # Seen before the click but confirmed after it.
        self.now = start
        self.command("arrive")
        for second in (1, 2, 3):
            frame(second, 60, 60)
        for second, x in enumerate((70, 80, 90, None, None, None), 4):
            frame(second, 60, x)
        state = self.read()
        self.assertEqual((state["boarded"], state["additional_boarded"]), (1, 1))
        for second, x in enumerate((70, 80, 90, None, None, None), 40):
            frame(second, x)
        state = self.read()
        self.assertEqual((state["boarded"], state["additional_boarded"]), (2, 1))
        self.assertFalse(state["can_end_early"])
        records = self.client.get("/api/counts?stop_id=A").json["records"]
        self.assertEqual([r["additional_boarded"] for r in records if r["boarded"]], [1, 0])

    def test_only_selected_side_and_first_seen_strictly_after_arrival_count(self):
        self.command("arrive")
        self.now += 1
        self.event(5)
        self.now += 10
        self.command("set_side", boarding_side="left")
        self.now += 1
        times = {"left": [13000, 12000, 11000], "right": [1000, 1000, 1000, 1000]}
        for _ in range(2):  # lost acknowledgement
            self.assertEqual(self.exit_record("mixed", 3, 4, exit_wait_ms=times).status_code, 201)
        self.exit_record("legacy", 4, 0)
        self.exit_record("missing-entry", 2, 0, exit_wait_ms={"left": [], "right": []})
        s = self.read()
        self.assertEqual((s["entries"], s["boarded"], s["additional_boarded"]), (5, 9, 1))
        self.assertFalse(s["can_end_early"])
        self.command("end_early", 409)

    def test_timing_validation_and_update_status(self):
        for invalid in (None, [], {}, {"right": [1]}, {"left": [], "right": [], "other": []},
                        {"left": [1], "right": []}, {"left": [], "right": [1, 2]},
                        {"left": [], "right": [-1]}, {"left": [], "right": [True]},
                        {"left": [], "right": ["1"]}, {"left": [], "right": 1}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.exit_record("bad", 0, 1, exit_wait_ms=invalid).status_code, 400)
        self.assertFalse(self.command("sync", count=0, directional_exits=True)["timed_exits"])
        self.assertTrue(self.command("sync", count=0, directional_exits=True, timed_exits=True)["timed_exits"])

    def test_side_switch_applies_at_observation_time_and_persists(self):
        self.assertEqual(self.read()["boarding_side"], "right")
        self.command("set_side", boarding_side="left")
        self.assertEqual(self.client.get("/api/wait?stop_id=B").json["boarding_side"], "right")
        self.now += 0.2
        self.command("arrive")
        self.now += 0.2
        self.assertEqual(self.exit_record("opposite", 0, 2).status_code, 201)
        self.assertEqual(self.read()["boarded"], 0)
        saved = self.now
        self.now += 0.2
        self.command("set_side", boarding_side="right")
        self.exit_record("before-bus", 1, 0, at=saved - 0.3)
        self.exit_record("queued", 1, 0, at=saved)
        self.exit_record("queued", 1, 0, at=saved)
        self.assertEqual(self.exit_record("queued", 0, 1, at=saved).status_code, 400)
        self.assertEqual(self.read()["boarded"], 1)
        self.exit_record("both", 2, 3, exits=6)  # one departure with unknown direction
        self.connect()
        state = self.read()
        self.assertEqual((state["boarding_side"], state["boarded"], state["entries"]), ("right", 4, 0))
        self.assertFalse(state["can_end_early"])
        self.assertLess(state["remaining_ms"], 240000)
        self.now += 241
        self.assertEqual(self.read()["phase"], "complete")
        self.exit_record("still-here", 0, 1)
        self.assertEqual(self.read()["boarded"], 5)
        self.command("depart")
        self.now += 0.1
        self.exit_record("no-bus", 0, 1)
        self.now += 0.1
        self.command("arrive")
        self.exit_record("previous-bus", 0, 1, at=self.now-0.3)
        self.assertEqual(self.read()["boarded"], 0)
        rows = self.client.get("/api/counts?stop_id=A").json["records"]
        self.assertEqual([r["boarded"] for r in rows], [None, 0, None, 1, 3, 1, None, 1])

    def test_invalid_direction_and_stale_selection(self):
        for invalid in (None, "up", True, ["left"]):
            self.command("set_side", 400, boarding_side=invalid)
        self.command("arrive")
        self.session = None
        self.command("set_side", 409, boarding_side="left")
        self.assertEqual(self.read()["boarding_side"], "right")
        for left, right in ((True, 0), (0, False), (-1, 1), (0.2, 0), (1, 1)):
            self.assertEqual(self.exit_record("bad", left, right, exits=1).status_code, 400)
        self.event(0, exits=1)  # older Pi
        self.assertEqual(self.read()["boarded"], 0)
        self.assertFalse(self.command("sync", count=0)["directional_exits"])
        self.assertTrue(self.command("sync", count=0, directional_exits=True)["directional_exits"])

    def test_directional_exits_survive_pi_restart_and_queue_replay(self):
        self.command("set_side", boarding_side="left")
        self.command("arrive")
        self.now += 3
        queue = self.path.with_suffix(".json")
        radio = Uplink("http://test", "A", queue_path=queue)
        radio.submit(1, datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                     entries=0, exits=3, left_exits=2, right_exits=1, observed_seconds=3,
                     exit_wait_ms={"left": [2000, 4000], "right": []})
        self.now += 10
        self.command("set_side", boarding_side="right")
        radio = Uplink("", "A", queue_path=queue, http_post=lambda url, json, timeout:
                       self.client.post(url, json=json))
        self.assertEqual(radio.flush_once(), 1)
        self.assertEqual(self.read()["boarded"], 2)
        self.assertEqual(self.read()["additional_boarded"], 1)

    def test_upgrading_an_existing_bus_and_legacy_records(self):
        self.command("arrive")
        self.event(1)
        # Recreate the old database state with a wait and no side setting.
        conn = db.connect(self.path)
        try:
            with conn:
                conn.execute("DELETE FROM boarding_periods")
        finally:
            conn.close()
        self.connect()
        self.now += 2
        db.insert_count(self.path, "A", 0, "2026-12-16T03:30:02Z", entries=0, exits=1,
                        left_exits=0, right_exits=1, observed_seconds=2)
        self.connect()
        s = self.read()
        self.assertEqual((s["session_id"], s["entries"], s["boarded"]), (self.session, 1, 1))

    def test_offline_camera_test_stays_offline(self):
        radio = Uplink("", "A", driver=Mock(), queue_path=self.path.with_suffix(".json"))
        radio.start()
        self.addCleanup(radio.stop)
        self.assertIsNone(radio.thread)
        self.assertIsNone(radio.driver_thread)

    def test_pi_poll_counts_down_during_backend_outage(self):
        self.command("arrive")
        lcd = Mock()
        local = WaitDisplay(lcd, lambda: self.now)
        local.count_changed(2)
        local.observe(2)
        def post(url, json, timeout):
            response = self.client.post(url, json=json)
            return Mock(status_code=response.status_code, json=response.get_json)
        radio = Uplink("", "A", driver=local, http_post=post, queue_path=self.path.with_suffix(".json"))
        with patch.object(radio.stop_flag, "wait", side_effect=lambda _: radio.stop_flag.set()):
            radio._driver_worker()
        self.assertEqual(radio.timestamp(), "2026-12-16T03:30:00Z")
        self.assertEqual(radio.boarding_side, "right")
        self.assertEqual(self.read()["live_count"], 2)
        lcd.show_wait.assert_called_with(2, 4, 240)
        self.now += 61
        local.tick()
        lcd.show_wait.assert_called_with(2, 4, 179)
        self.assertIsNone(local.live_count())
        local.recommend(2, 8, 5)
        local.count_changed(3)
        lcd.show_wait.assert_called_with(3, 4, 179)
        self.now += 179
        local.tick()
        lcd.show_wait.assert_called_with(3, 4, 0)
        local.sync({**self.read(), "remaining_ms": 2000, "phase": "waiting"})
        lcd.show_wait.assert_called_with(3, 4, 0)
        local.sync(self.command("depart"))
        lcd.show.assert_called_with(3, None, None)

    def test_arduino_seconds_and_previous_sketch(self):
        display = ArduinoDisplay()
        serial = display.ser = Mock()
        serial.readline.side_effect = [b"ACK\n", b"ERR\n", b"ACK\n", b"ACK\n"]
        self.assertTrue(display.show_wait(1, 4, 239))
        serial.write.assert_called_with(b"WAIT,1,4,239\n")
        self.assertTrue(display.show_wait(1, 4, 91))
        serial.write.assert_called_with(b"DISP,1,4,2\n")
        self.assertTrue(display.show_wait(1, 4, 90))
        self.assertEqual(serial.write.call_count, 3)
        self.assertTrue(display.show_wait(1, 4, 0))
        serial.write.assert_called_with(b"DISP,1,4,0\n")


import os
import tempfile
import unittest

from pi.counter import OccupancyCounter, point_in_polygon
from pi.detector import nms
from pi.display import format_disp
from pi.uplink import Uplink

SQUARE = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]


class CounterTests(unittest.TestCase):
    def test_point_in_polygon(self):
        poly = [(0, 0), (10, 0), (10, 10), (0, 10)]
        self.assertTrue(point_in_polygon(5, 5, poly))
        self.assertFalse(point_in_polygon(15, 5, poly))

    def test_only_people_with_feet_inside_area_are_counted(self):
        c = OccupancyCounter(SQUARE)
        # frame 100x100: area is x,y in [20,80]
        inside = (40, 30, 20, 40, 0.9)    # feet at (50, 70)  -> in
        outside = (0, 0, 10, 10, 0.9)     # feet at (5, 10)   -> out
        below = (40, 60, 20, 40, 0.9)     # feet at (50, 100) -> out
        self.assertEqual(c.count_in_roi([inside, outside, below], 100, 100), 1)

    def test_one_frame_flicker_does_not_change_count(self):
        c = OccupancyCounter(SQUARE, window=3)
        events = [c.update(v) for v in (3, 3, 3, 0, 3, 3)]  # single missed detection
        self.assertEqual([e for e in events if e is not None], [3])

    def test_real_change_is_published_once(self):
        c = OccupancyCounter(SQUARE, window=3)
        events = [c.update(v) for v in (2, 2, 2, 3, 3, 3, 3, 1, 1, 1)]
        self.assertEqual([e for e in events if e is not None], [2, 3, 1])

    def test_count_never_negative_or_above_100(self):
        c = OccupancyCounter(SQUARE, window=1)
        many = [(40, 30, 20, 40, 0.9)] * 150
        self.assertEqual(c.update(c.count_in_roi(many[:4], 100, 100)), 4)
        self.assertIsNone(c.update(c.count_in_roi(many, 100, 100)))
        self.assertEqual(c.stable, 4)
        self.assertEqual(c.update(c.count_in_roi(many[:100], 100, 100)), 100)
        self.assertEqual(c.update(c.count_in_roi([], 100, 100)), 0)


class DetectorTests(unittest.TestCase):
    def test_torso_fragment_does_not_count_twice_or_hide_a_neighbour(self):
        person = (10, 10, 120, 130, 0.85)
        partial = (5, 15, 35, 115, 0.5)
        neighbour = (105, 15, 60, 120, 0.75)
        self.assertEqual(nms([partial, neighbour, person], suppress_parts=True), [person, neighbour])

    def test_nms_removes_duplicate_box_of_same_person(self):
        a = (10, 10, 50, 100, 0.9)
        dup = (12, 11, 50, 100, 0.6)
        other = (200, 10, 50, 100, 0.8)
        self.assertEqual(len(nms([a, dup, other])), 2)


class ProtocolTests(unittest.TestCase):
    def test_disp_format(self):
        self.assertEqual(format_disp(12, 5, 3), "DISP,12,5,3\n")
        self.assertEqual(format_disp(12, None, None), "DISP,12,NA,NA\n")


class FakeResp:
    def __init__(self, code):
        self.status_code = code


class UplinkTests(unittest.TestCase):
    def make(self, post):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(path)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        return Uplink("http://x", "STOP-A", queue_path=path, http_post=post), path

    def test_offline_events_are_queued_then_all_delivered(self):
        online = {"v": False}
        delivered = []

        def post(url, json=None, timeout=None):
            if not online["v"]:
                raise ConnectionError("down")
            delivered.append(json)
            return FakeResp(201)

        up, _ = self.make(post)
        for i in range(10):
            up.submit(i)
        self.assertEqual(up.flush_once(), 0)
        self.assertEqual(len(up.queue), 10)          # nothing lost while offline
        online["v"] = True
        self.assertEqual(up.flush_once(), 10)
        self.assertEqual([d["count"] for d in delivered], list(range(10)))  # in order
        self.assertEqual(len(up.queue), 0)

    def test_queue_is_capped_at_100(self):
        up, _ = self.make(lambda *a, **k: (_ for _ in ()).throw(ConnectionError()))
        for i in range(130):
            up.submit(i % 50)
        self.assertEqual(len(up.queue), 100)

    def test_rejected_record_is_dropped_not_retried_forever(self):
        up, _ = self.make(lambda *a, **k: FakeResp(400))
        up.submit(5)
        up.flush_once()
        self.assertEqual(len(up.queue), 0)

    def test_queue_survives_restart(self):
        def down(*a, **k):
            raise ConnectionError()

        up, path = self.make(down)
        up.submit(7)
        again = Uplink("http://x", "STOP-A", queue_path=path, http_post=down)
        self.assertEqual(len(again.queue), 1)


if __name__ == "__main__":
    unittest.main()

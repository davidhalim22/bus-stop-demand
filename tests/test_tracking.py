"""FR-01, AC-01/02/03 and INT-02. Coordinates represent detected feet."""
import unittest
from unittest.mock import Mock, patch

from pi.counter import Movement, OccupancyCounter, PassengerTracker
from pi.display import ArduinoDisplay
from pi.uplink import Uplink


ROI = [(0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)]


def box(x, confidence=0.9):
    return x - 2, 30, 4, 20, confidence


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tracker = PassengerTracker(ROI)

    def steady(self, boxes):
        events = [self.tracker.observe(boxes, 100, 100) for _ in range(3)]
        self.assertEqual(events[:2], [None, None])
        return events[-1]

    def test_four_to_five_and_back(self):
        group = [box(x) for x in (35, 45, 55, 65)]
        self.assertEqual(self.steady(group + [box(18)]), Movement(4, 0, 0))
        self.assertEqual(self.steady(group + [box(22)]), Movement(5, 1, 0))
        self.assertEqual(self.steady(group + [box(18)]), Movement(4, 0, 1, left_exits=1))

    def test_full_camera_includes_people_cut_off_at_frame_edges(self):
        full = [[0, 0], [1, 0], [1, 1], [0, 1]]
        self.tracker = PassengerTracker(full, anchor="center")
        still = OccupancyCounter(full, anchor="center")
        # Heads/shoulders touching the top left and a torso extending to the last row.
        people = [(0, 0, 8, 24, 0.8), (68, 45, 32, 55, 0.9)]
        self.assertEqual(still.count_in_roi(people, 100, 100), 2)
        self.assertEqual(self.steady(people), Movement(2, 0, 0))
        self.assertIsNone(self.steady(people))
        self.assertEqual(self.steady(people[:1]), Movement(1, 0, 1))
        self.assertEqual(self.steady([]), Movement(0, 0, 1))

    def test_anchor_is_shared_by_still_and_live_counts(self):
        cropped = [(30, 30, 40, 70, 0.9)]
        for anchor, expected in (("center", 1), ("feet", 0)):
            self.tracker = PassengerTracker(ROI, anchor=anchor)
            self.assertEqual(self.steady(cropped), Movement(expected, 0, 0))
            still = OccupancyCounter(ROI, anchor=anchor)
            self.assertEqual(still.count_in_roi(cropped, 100, 100), expected)

    def test_opposite_crossings_are_not_cancelled(self):
        self.steady([box(18), box(78)])
        self.assertEqual(self.steady([box(82), box(22)]), Movement(1, 1, 1, right_exits=1))

    def test_whole_frame_opposite_exits_wait_for_confirmation(self):
        self.tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
        self.assertEqual(self.steady([box(40), box(60)]), Movement(2, 0, 0))
        for x in (30, 20, 10):
            self.assertIsNone(self.tracker.observe([box(x), box(100-x)], 100, 100))
        self.assertIsNone(self.tracker.observe([], 100, 100))
        self.assertIsNone(self.tracker.observe([box(8), box(92)], 100, 100))
        self.assertEqual(self.steady([]), Movement(0, 0, 2, left_exits=1, right_exits=1))
        self.assertIsNone(self.steady([]))

    def test_direction_requires_recent_outward_motion_at_the_edge(self):
        for path in ([50, 40, 30], [10, 10, 10], [22, 12, 6, 15], [93, 88, 81],
                     [30, 20, 10] + [10] * 10):
            with self.subTest(path=path):
                self.tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
                self.steady([box(path[0])])
                for x in path[1:]:
                    self.tracker.observe([box(x)], 100, 100)
                self.assertEqual(self.steady([]), Movement(0, 0, 1))

    def test_vertical_movement_near_edge_is_an_ordinary_exit(self):
        self.tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
        self.steady([box(15)])
        self.tracker.observe([(7, 42, 4, 20, 0.9)], 100, 100)
        self.assertEqual(self.steady([]), Movement(0, 0, 1))

    def test_camera_outage_does_not_turn_stale_motion_into_boarding(self):
        self.tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
        self.steady([box(25)])
        self.tracker.observe([box(13)], 100, 100)
        self.tracker.reject("camera unavailable")
        self.assertEqual(self.steady([]), Movement(0, 0, 1))

    def test_directional_wait_starts_at_first_sighting_and_skips_startup_occupants(self):
        tracker = PassengerTracker([(0, 0), (1, 0), (1, 1), (0, 1)], anchor="center")
        positions = [30, 30, 30, 20, 10, None, None, None,
                     30, None, 30, 30, 30, 20, 10, None, None, None]
        exits = []
        for second, x in enumerate(positions):
            event = tracker.observe([] if x is None else [box(x)], 100, 100, captured_at=second)
            if event and event.exits:
                exits.append((event.left_exits, event.left_wait_ms))
        self.assertEqual(exits, [(1, ()), (1, (9000,))])

    def test_weak_and_ambiguous_detections_do_not_count_as_exits(self):
        self.steady([box(40), box(60)])
        self.assertIsNone(self.steady([box(40, 0.3)]))
        self.assertIn("confidence", self.tracker.last_issue)
        self.assertIsNone(self.steady([box(50)]))
        self.assertIn("ambiguous", self.tracker.last_issue)
        self.assertEqual(self.tracker.stable, 2)
        self.assertIsNone(self.steady([box(40), box(60)]))
        self.assertIsNone(self.tracker.last_issue)

    def test_flicker_and_confirmed_disappearance(self):
        self.steady([box(50)])
        self.assertIsNone(self.tracker.observe([], 100, 100))
        self.assertIsNone(self.steady([box(50)]))
        self.assertEqual(self.steady([]), Movement(0, 0, 1))
        self.assertIsNone(self.steady([]))

    def test_invalid_count_preserves_previous_value(self):
        self.steady([box(x) for x in (35, 45, 55, 65)])
        self.assertIsNone(self.steady([box(50)] * 101))
        self.assertEqual(self.tracker.stable, 4)
        self.assertIn("100", self.tracker.last_issue)
        counter = OccupancyCounter(ROI, window=1)
        counter.update(4)
        for invalid in (-1, 101, True, None):
            self.assertIsNone(counter.update(invalid))
            self.assertEqual(counter.stable, 4)
            self.assertTrue(counter.last_issue)

    def test_can_reach_but_never_exceed_capacity(self):
        boxes = [(21 + 5 * i, 21 + 5 * j, 2, 3, 0.9) for i in range(10) for j in range(10)]
        self.assertEqual(self.steady(boxes), Movement(100, 0, 0))
        self.assertIsNone(self.steady(boxes + [box(75)]))
        self.assertEqual(self.tracker.stable, 100)


class SerialTests(unittest.TestCase):
    def setUp(self):
        self.display = ArduinoDisplay()
        self.serial = self.display.ser = Mock()

    def test_three_retries_then_fault(self):
        self.serial.readline.return_value = b""
        with patch("builtins.print") as log:
            self.assertFalse(self.display.show(12, 4, 8))
        self.assertEqual(self.serial.write.call_count, 4)
        log.assert_called_with("[display] display fault")

    def test_err_no_retry_then_ack_after_timeout(self):
        self.serial.readline.side_effect = [b"ERR\n", b"", b"ACK\r\n"]
        self.assertFalse(self.display.show(12))
        self.assertEqual(self.serial.write.call_count, 1)
        self.assertTrue(self.display.show(12))
        self.assertEqual(self.serial.write.call_count, 3)
        self.serial.write.assert_called_with(b"DISP,12,NA,NA\n")

    def test_missing_or_invalid_recommendation_yields_na(self):
        get = Mock(side_effect=TimeoutError)
        up = Uplink("http://test", "STOP-A", http_get=get)
        self.assertEqual(up.fetch_recommendation(), (None, None))
        self.assertIn("at", get.call_args.kwargs["params"])
        get.side_effect = None
        get.return_value.status_code = 200
        get.return_value.json.return_value = dict(potential_passengers=101, suggested_wait_min=2)
        self.assertEqual(up.fetch_recommendation(), (None, None))

"""Exercise the Pi loop with controlled detections and serial acknowledgements."""
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

try:
    import cv2
except ImportError:
    cv2 = None


@unittest.skipUnless(cv2, "requires requirements-pi.txt")
class PipelineTests(unittest.TestCase):
    def test_boarding_arrow_tracks_the_selected_camera_side(self):
        import numpy as np
        from pi.stream import annotate

        frame = np.zeros((200, 400, 3), np.uint8)
        roi = [(0, 0), (1, 0), (1, 1), (0, 1)]
        for side, gate, other in (("left", 80, 319), ("right", 319, 80)):
            img = annotate(frame, roi, [], 0, 0, boarding_side=side)
            self.assertTrue(img[65, gate].any())
            self.assertFalse(img[65, other].any())
            self.assertTrue(img[99, 40 if side == "left" else 359].any())
        self.assertFalse(frame.any())

    def test_offline_default_detector_and_edge_overlay(self):
        import numpy as np
        from pi.detector import NanoDet, make_detector
        from pi.stream import annotate, GREEN, TEAL, ORANGE

        cfg = json.loads((Path(__file__).resolve().parents[1] / "pi/config.json").read_text())
        detector = make_detector(cfg["detector"], cfg["min_confidence"], cfg["min_person_height"])
        self.assertIsInstance(detector, NanoDet)
        frame = np.zeros((544, 960, 3), np.uint8)
        self.assertEqual(detector.detect(frame, include_uncertain=True), [])
        boxes = [(0, 144, 240, 400, 0.8), (800, 120, 160, 300, 0.37)]
        img = annotate(frame, cfg["roi"], boxes, None, 0, cfg["count_anchor"], detector.min_conf)
        for y, x in ((0, 480), (543, 480), (75, 0), (75, 959)):
            self.assertEqual(tuple(img[y, x]), TEAL)
        self.assertEqual(tuple(img[344, 120]), GREEN)
        self.assertEqual(tuple(img[270, 880]), ORANGE)

    def test_nanodet_unpads_boxes_and_ignores_other_classes(self):
        import numpy as np
        from pi.detector import NanoDet

        # Use deterministic grid outputs while exercising the real preprocessing and decode.
        detector = NanoDet(min_conf=0.4, min_height=0.15)
        detector.net = Mock()
        scores = np.zeros((1, 169, 80), dtype=np.float32)
        regression = np.zeros((1, 169, 32), dtype=np.float32)
        scores[0, 6 * 13 + 6, 0] = 0.85
        scores[0, 6 * 13 + 12, :2] = [0.8, 0.9]
        scores[0, 6 * 13, 0] = 0.37
        detector.net.forward.return_value = [scores, regression]
        wide = np.zeros((208, 416, 3), dtype=np.uint8)
        boxes = detector.detect(wide)
        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0][:4], (96, 0, 224, 208))
        self.assertEqual(len(detector.detect(wide, include_uncertain=True)), 2)
        portrait = np.zeros((416, 208, 3), dtype=np.uint8)
        self.assertEqual(detector.detect(portrait)[0][:4], (0, 96, 208, 224))

    def test_real_hog_and_private_stream(self):
        import numpy as np
        from pi.detector import make_detector
        from pi.stream import FrameHub

        blank = np.zeros((240, 320, 3), dtype=np.uint8)
        self.assertEqual(make_detector("hog", 0.4).detect(blank, include_uncertain=True), [])
        hub = FrameHub()
        hub.publish(None, blank)
        self.assertEqual(set(hub.jpegs), {"boxes"})

    def test_twenty_changes_one_failed_ack_and_a_review_frame(self):
        from pi import main

        cfg = dict(detector="hog", min_confidence=0.5, smoothing_frames=3,
                   roi=[[0, 0], [1, 0], [1, 1], [0, 1]], serial_port="test", baud=9600,
                   backend_url="http://test", stop_id="TEST", heartbeat_seconds=300)
        detector = Mock(min_conf=0.4)
        person = (40, 30, 20, 40, 0.9)
        frames = [[]] * cfg["smoothing_frames"]
        frames += [[(40, 30, 20, 40, 0.25)]]
        for i in range(20):
            if i % 2:
                # Alternate exits from the left and right in the same camera run.
                path = (20, 0) if i % 4 == 1 else (60, 80)
                frames.extend([[(x, 30, 20, 40, 0.9)] for x in path])
            frames.extend(([[person]] if i % 2 == 0 else [[]]) * cfg["smoothing_frames"])
        detector.detect.side_effect = frames
        camera = Mock()
        camera.read.side_effect = [(True, Mock(shape=(100, 100, 3)))] * len(frames) + [(False, None)]
        display = Mock(enabled=True)
        display.show.side_effect = [True] * 20 + [False]
        output = io.StringIO()
        with (patch.object(main.cv2, "VideoCapture", return_value=camera),
              patch("builtins.open", mock_open(read_data=json.dumps(cfg))),
              patch.object(main, "make_detector", return_value=detector),
              patch.object(main, "ArduinoDisplay", return_value=display),
              patch.object(main, "Uplink") as uplink,
              patch("sys.argv", ["pi.main", "--source", "test.mp4"]),
              redirect_stdout(output)):
            main.main()
        calls = uplink.return_value.submit.call_args_list
        self.assertEqual(len(calls), 21)
        self.assertEqual(sum(call.kwargs["entries"] for call in calls), 10)
        self.assertEqual(sum(call.kwargs["exits"] for call in calls), 10)
        self.assertEqual(sum(call.kwargs["left_exits"] for call in calls), 5)
        self.assertEqual(sum(call.kwargs["right_exits"] for call in calls), 5)
        for call in calls:
            for side in ("left", "right"):
                self.assertEqual(len(call.kwargs["exit_wait_ms"][side]), call.kwargs[side + "_exits"])
        self.assertEqual(display.show.call_count, 21)
        self.assertIn("[review]", output.getvalue())
        self.assertIn("19/20 changes acknowledged within 2 seconds: PASS", output.getvalue())
        camera.release.assert_called_once()

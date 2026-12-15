"""Live video for the dashboard: annotated MJPEG over HTTP (opt-in with --stream).

  /video?view=camera     real picture + detections
  /video?view=boxes      privacy view: black background, only boxes and the waiting area
  /snapshot?view=...     one JPEG (handy for testing)
Frames are only encoded while someone is watching, and nothing is saved to disk.
"""
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from .counter import EDGE_FRACTION, counting_point, point_in_polygon

GREEN, ORANGE, TEAL = (80, 200, 80), (0, 140, 255), (143, 157, 42)   # BGR colours


def annotate(base, roi, boxes, raw, stable, anchor="feet", min_confidence=0, boarding_side=None):
    """Draw the waiting area, every detection and the counts on a copy of `base`."""
    img = base.copy()
    h, w = img.shape[:2]
    poly = [(min(int(x * w), w - 1), min(int(y * h), h - 1)) for x, y in roi]
    cv2.polylines(img, [np.array(poly)], True, TEAL, 2)
    if boarding_side in ("left", "right"):
        # Same band as the tracker's exit test, also visible in boxes-only mode.
        xs, ys = zip(*poly)
        edge = min(xs) if boarding_side == "left" else max(xs)
        sign = 1 if boarding_side == "left" else -1
        gate = edge + sign * round((max(xs) - min(xs)) * EDGE_FRACTION)
        blue = (255, 190, 70)
        for y in range(min(ys), max(ys), 20):
            cv2.line(img, (gate, y), (gate, min(y + 10, max(ys))), blue, 2)
        mid = (min(ys) + max(ys)) // 2
        cv2.arrowedLine(img, (gate, mid), (edge + sign * 6, mid), blue, 3, tipLength=0.2)
    for (x, y, bw, bh, conf) in boxes:
        px, py = counting_point(x, y, bw, bh, anchor)
        counted = conf >= min_confidence and point_in_polygon(px / w, py / h, roi)
        color = GREEN if counted else ORANGE
        cv2.rectangle(img, (x, y), (min(x + bw, w - 1), min(y + bh, h - 1)), color, 2)
        cv2.circle(img, (int(px), int(py)), 4, color, -1)
        cv2.putText(img, f"{conf:.2f}", (x, max(12, y - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
    cv2.putText(img, f"in area: {raw}   counted: {stable}", (10, 28),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    return img


class FrameHub:
    """The main loop publishes JPEGs here; HTTP threads read them."""

    def __init__(self):
        self.cond = threading.Condition()
        self.jpegs = {}
        self.viewers = 0
        self.seq = 0

    @contextmanager
    def watching(self):
        with self.cond:
            self.viewers += 1
        try:
            yield
        finally:
            with self.cond:
                self.viewers -= 1

    def publish(self, camera_img, boxes_img, quality=70):
        def enc(im):
            return cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()

        frames = {"boxes": enc(boxes_img)}
        if camera_img is not None:
            frames["camera"] = enc(camera_img)
        with self.cond:
            self.jpegs = frames
            self.seq += 1
            self.cond.notify_all()

    def next(self, view, last_seq, timeout=3.0):
        """Wait for a frame newer than last_seq. Returns (seq, jpeg or None)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq != last_seq, timeout)
            return self.seq, self.jpegs.get(view)


def make_handler(hub, allow_camera=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlparse(self.path)
            view = parse_qs(url.query).get("view", ["boxes"])[0]
            if view != "boxes" and not (view == "camera" and allow_camera):
                return self.send_error(403, "camera images disabled")
            if url.path == "/video":
                return self._video(view)
            if url.path == "/snapshot":
                return self._snapshot(view)
            self.send_error(404)

        def _snapshot(self, view):
            with hub.watching():
                _, jpeg = hub.next(view, hub.seq)
            if jpeg is None:
                return self.send_error(503, "no frame yet")
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpeg)

        def _video(self, view):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            seq = -1
            try:
                with hub.watching():
                    while True:
                        seq, jpeg = hub.next(view, seq)
                        if jpeg is None:
                            continue
                        head = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg)
                        self.wfile.write(head + jpeg + b"\r\n")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # the browser closed the stream

    return Handler


def serve(hub, port=8081, allow_camera=False):
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(hub, allow_camera))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

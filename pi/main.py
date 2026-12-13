"""Smart Bus Stop - Raspberry Pi main loop.

camera frame -> detect people -> count those inside the waiting area -> smooth ->
on change:  (1) update the Arduino LCD straight away  (INT-02, does NOT wait for the backend)
            (2) queue the record for the backend      (INT-01)
background: flush queue, fetch potential passengers + suggested wait (INT-03), refresh LCD.

Examples
  python -m pi.main --source 0 --show --no-serial --offline     # laptop webcam test
  python -m pi.main --source 0 --no-serial --offline --stream   # + live video for the dashboard
  python -m pi.main --stream                                    # real run on the Pi
"""
import argparse
import json
import time

import cv2
import numpy as np

from .counter import OccupancyCounter
from .detector import make_detector
from .display import ArduinoDisplay
from .stream import FrameHub, annotate, serve
from .uplink import Uplink


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="pi/config.json")
    p.add_argument("--source", default="0", help="camera index (0,1..) or video file path")
    p.add_argument("--show", action="store_true", help="show debug window with ROI + boxes")
    p.add_argument("--stream", action="store_true", help="serve live annotated video for the dashboard")
    p.add_argument("--stream-port", type=int, default=8081)
    p.add_argument("--no-serial", action="store_true", help="print LCD text instead of using Arduino")
    p.add_argument("--offline", action="store_true", help="do not talk to the backend")
    return p.parse_args()


def main():
    args = parse_args()
    cfg = json.load(open(args.config))
    source = int(args.source) if args.source.isdigit() else args.source
    is_file = not isinstance(source, int)

    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise SystemExit(f"Cannot open video source {args.source!r}")

    detector = make_detector(cfg["detector"], cfg["min_confidence"])
    counter = OccupancyCounter(cfg["roi"], window=cfg["smoothing_frames"])
    display = ArduinoDisplay(cfg["serial_port"], cfg["baud"], enabled=not args.no_serial)

    hub = FrameHub() if args.stream else None
    if hub:
        serve(hub, args.stream_port)
        print(f"[stream] live video on port {args.stream_port} (opt-in, local network only, nothing saved)")

    state = {"potential": None, "wait": None}

    def on_recommendation(potential, wait):  # runs on the uplink thread
        state["potential"], state["wait"] = potential, wait
        if counter.stable is not None:
            display.show(counter.stable, potential, wait)

    uplink = Uplink(
        "" if args.offline else cfg["backend_url"],
        cfg["stop_id"],
        on_recommendation=on_recommendation,
    )
    uplink.start()

    last_heartbeat = time.time()
    print("Running. Press q in the window (or Ctrl+C) to stop.")
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                if is_file:
                    break
                time.sleep(0.2)
                continue

            h, w = frame.shape[:2]
            boxes = detector.detect(frame)
            raw = counter.count_in_roi(boxes, w, h)
            changed = counter.update(raw)

            if changed is not None:
                t0 = time.time()
                display.show(changed, state["potential"], state["wait"])
                ms = (time.time() - t0) * 1000
                print(f"[count] {changed}   (LCD update took {ms:.0f} ms)")
                uplink.submit(changed)
                last_heartbeat = time.time()
            elif counter.stable is not None and time.time() - last_heartbeat >= cfg["heartbeat_seconds"]:
                uplink.submit(counter.stable)  # periodic record keeps the history time-balanced
                last_heartbeat = time.time()

            streaming = hub is not None and hub.viewers > 0   # only draw/encode when someone watches
            if args.show or streaming:
                shown = annotate(frame, cfg["roi"], boxes, raw, counter.stable)
                if streaming:
                    private = annotate(np.zeros_like(frame), cfg["roi"], boxes, raw, counter.stable)
                    hub.publish(shown, private)
                if args.show:
                    cv2.imshow("bus stop", shown)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break
    except KeyboardInterrupt:
        pass
    finally:
        uplink.stop()
        cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
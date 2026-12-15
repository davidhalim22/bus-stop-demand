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

from .counter import PassengerTracker
from .detector import make_detector
from .display import ArduinoDisplay
from .stream import FrameHub, annotate, serve
from .uplink import Uplink, utc_now_iso
from .wait import WaitDisplay


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="pi/config.json")
    p.add_argument("--source", default="0", help="camera index (0,1..) or video file path")
    p.add_argument("--show", action="store_true", help="show debug window with ROI + boxes")
    p.add_argument("--stream", action="store_true", help="serve anonymous boxes for the dashboard")
    p.add_argument("--allow-camera", action="store_true", help="also allow live camera images with --stream")
    p.add_argument("--stream-port", type=int, default=8081)
    p.add_argument("--no-serial", action="store_true", help="print LCD text instead of using Arduino")
    p.add_argument("--offline", action="store_true", help="do not talk to the backend")
    p.add_argument("--queue-path", default="queue.json", help="persistent offline queue for this run")
    return p.parse_args()


def main():
    args = parse_args()
    with open(args.config) as config_file:
        cfg = json.load(config_file)
    source = int(args.source) if args.source.isdigit() else args.source
    is_file = not isinstance(source, int)

    detector = make_detector(cfg["detector"], cfg["min_confidence"], cfg.get("min_person_height", 0))
    anchor = cfg.get("count_anchor", "feet")
    counter = PassengerTracker(cfg["roi"], cfg["smoothing_frames"], detector.min_conf, anchor)
    print(f"[detector] {type(detector).__name__}, counting point: {anchor}")
    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise SystemExit(f"Cannot open video source {args.source!r}")

    display = ArduinoDisplay(cfg["serial_port"], cfg["baud"], enabled=not args.no_serial)
    display.connect()

    hub = FrameHub() if args.stream else None
    if hub:
        serve(hub, args.stream_port, allow_camera=args.allow_camera)
        mode = "camera and boxes" if args.allow_camera else "boxes only"
        print(f"[stream] {mode} on port {args.stream_port}, use only on a trusted network")

    driver = WaitDisplay(display)
    uplink = Uplink(
        "" if args.offline else cfg["backend_url"],
        cfg["stop_id"],
        queue_path=args.queue_path,
        on_recommendation=driver.recommend,
        driver=driver,
    )
    if not args.offline:
        driver.start()
    uplink.start()

    last_heartbeat = time.monotonic()
    last_valid = None
    observed_seconds = 0.0
    trials = on_time = 0
    issue = None
    print("Running. Press q in the window (or Ctrl+C) to stop.")
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                driver.observe(None)
                if is_file:
                    break
                if issue != "camera unavailable":
                    issue = "camera unavailable"
                    counter.reject(issue)
                    print(f"[review] {utc_now_iso()} {issue}, holding {counter.stable}")
                last_valid = None
                time.sleep(0.2)
                continue

            captured_at = time.monotonic()
            h, w = frame.shape[:2]
            boxes = detector.detect(frame, include_uncertain=True)
            movement = counter.observe(boxes, w, h, captured_at)
            now = time.monotonic()
            raw = counter.raw
            driver.observe(None if counter.last_issue else counter.stable)
            if counter.last_issue and issue != counter.last_issue:
                print(f"[review] {utc_now_iso()} {counter.last_issue}, holding {counter.stable}")
            issue = counter.last_issue
            if issue or counter.stable is None:
                last_valid = None
            else:
                if last_valid is not None:
                    observed_seconds += now - last_valid
                last_valid = now
                if movement or now - last_heartbeat >= cfg["heartbeat_seconds"]:
                    timestamp = uplink.timestamp(captured_at)
                    if movement and movement.count != driver.current:
                        baseline = driver.current is None
                        acknowledged = driver.count_changed(movement.count)
                        elapsed = time.monotonic() - now
                        if not baseline and display.enabled:
                            trials += 1
                            on_time += int(acknowledged and elapsed <= 2)
                        status = ("ACK" if acknowledged else "FAILED") if display.enabled else "simulated"
                        print(f"[count] {movement.count} {status} {elapsed * 1000:.0f} ms")
                    uplink.submit(counter.stable, timestamp,
                                  entries=movement.entries if movement else 0,
                                  exits=movement.exits if movement else 0,
                                  left_exits=movement.left_exits if movement else 0,
                                  right_exits=movement.right_exits if movement else 0,
                                  exit_wait_ms={"left": list(movement.left_wait_ms),
                                                "right": list(movement.right_wait_ms)} if movement else None,
                                  observed_seconds=round(observed_seconds, 6))
                    observed_seconds = 0.0
                    last_heartbeat = now

            streaming = hub is not None and hub.viewers > 0   # only draw/encode when someone watches
            if args.show or streaming:
                overlay = (cfg["roi"], boxes, raw, counter.stable, anchor, detector.min_conf,
                           uplink.boarding_side)
                if args.show or args.allow_camera:
                    shown = annotate(frame, *overlay)
                if streaming:
                    private = annotate(np.zeros_like(frame), *overlay)
                    hub.publish(shown if args.allow_camera else None, private)
            if args.show:
                cv2.imshow("bus stop", shown)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        uplink.stop()
        driver.stop()
        display.close()
        if display.enabled:
            result = "INSUFFICIENT TRIALS" if trials < 20 else ("PASS" if on_time / trials >= 0.95 else "FAIL")
            print(f"[AC-04] {on_time}/{trials} changes acknowledged within 2 seconds: {result}")
        cap.release()
        if args.show:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()

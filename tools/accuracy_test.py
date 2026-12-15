"""NFR-01 helper: compare detector counts with manual counts on photos.

1. Take photos of your test area with a KNOWN number of people.
2. Name each file so it ends with _n<count>, e.g.  lab_light_n3.jpg   crowd_dim_n7.png
3. Run:   python -m tools.accuracy_test photos/ --use-roi

accuracy = 1 - sum(|detected - manual|) / sum(manual)        (target >= 90%)
"""
import argparse
import json
import re
from pathlib import Path

import cv2

from pi.counter import OccupancyCounter
from pi.detector import make_detector


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--detector", choices=["nanodet", "yolo", "hog"])
    ap.add_argument("--conf", type=float)
    ap.add_argument("--config", default="pi/config.json")
    ap.add_argument("--use-roi", action="store_true", help="only count people inside the ROI")
    args = ap.parse_args()

    with open(args.config) as config_file:
        cfg = json.load(config_file)
    conf = cfg["min_confidence"] if args.conf is None else args.conf
    detector = make_detector(args.detector or cfg["detector"], conf, cfg.get("min_person_height", 0))
    counter = OccupancyCounter(cfg["roi"], anchor=cfg.get("count_anchor", "feet"))

    samples = total_manual = total_err = 0
    print(f"Detector: {type(detector).__name__}, confidence threshold: {detector.min_conf}")
    print(f"{'file':32} {'manual':>6} {'detected':>8}")
    for path in sorted(Path(args.folder).iterdir()):
        m = re.search(r"_n(\d+)\.(jpg|jpeg|png)$", path.name.lower())
        if not m:
            continue
        manual = int(m.group(1))
        img = cv2.imread(str(path))
        if img is None:
            continue
        boxes = detector.detect(img)
        h, w = img.shape[:2]
        detected = counter.count_in_roi(boxes, w, h) if args.use_roi else len(boxes)
        print(f"{path.name:32} {manual:6d} {detected:8d}")
        samples += 1
        total_manual += manual
        total_err += abs(detected - manual)

    if not samples:
        raise SystemExit("No files named like *_n<count>.jpg found.")
    print(f"Photos: {samples}, MAE: {total_err / samples:.3f} passengers")
    if not total_manual:
        raise SystemExit("Percentage accuracy requires at least one nonempty scene.")
    acc = max(0.0, 1 - total_err / total_manual) * 100
    print(f"\nAccuracy: {acc:.1f}%   (NFR-01 target: >= 90%)  -> {'MEETS' if acc >= 90 else 'BELOW'} target")


if __name__ == "__main__":
    main()

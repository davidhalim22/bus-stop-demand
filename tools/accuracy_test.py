"""NFR-01 helper: compare detector counts with manual counts on photos.

1. Take photos of your test area with a KNOWN number of people.
2. Name each file so it ends with _n<count>, e.g.  lab_light_n3.jpg   crowd_dim_n7.png
3. Run:   python -m tools.accuracy_test photos/ --detector yolo --use-roi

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
    ap.add_argument("--detector", default="yolo")
    ap.add_argument("--conf", type=float, default=0.4)
    ap.add_argument("--config", default="pi/config.json")
    ap.add_argument("--use-roi", action="store_true", help="only count people inside the ROI")
    args = ap.parse_args()

    cfg = json.load(open(args.config))
    detector = make_detector(args.detector, args.conf)
    counter = OccupancyCounter(cfg["roi"])

    total_manual = total_err = 0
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
        total_manual += manual
        total_err += abs(detected - manual)

    if total_manual == 0:
        raise SystemExit("No files named like *_n<count>.jpg found.")
    acc = max(0.0, 1 - total_err / total_manual) * 100
    print(f"\nAccuracy: {acc:.1f}%   (NFR-01 target: >= 90%)  -> {'MEETS' if acc >= 90 else 'BELOW'} target")


if __name__ == "__main__":
    main()
"""Passenger Detection Processor [S] - finds people in a frame.

Every detector returns a list of (x, y, w, h, confidence) in pixels.
  hog  : OpenCV's built-in HOG person detector. Zero downloads - good for first tests,
         but only OK accuracy.
  yolo : Ultralytics YOLOv8n (pip install ultralytics). Much better; use it for the demo.
No images are ever saved or sent anywhere - only the resulting count leaves this module.
"""
import numpy as np


def _iou(a, b):
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0, min(ax2, bx2) - max(a[0], b[0]))
    ih = max(0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def nms(boxes, iou_thresh=0.4):
    """Drop overlapping duplicate boxes (keeps the most confident). Prevents double counting."""
    kept = []
    for b in sorted(boxes, key=lambda b: b[4], reverse=True):
        if all(_iou(b, k) < iou_thresh for k in kept):
            kept.append(b)
    return kept


class HogDetector:
    def __init__(self, min_conf=0.5):
        import cv2

        self.cv2 = cv2
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self.min_conf = min_conf

    def detect(self, frame):
        h, w = frame.shape[:2]
        scale = 1.0
        small = frame
        if w > 640:  # HOG is slow on big frames
            scale = w / 640.0
            small = self.cv2.resize(frame, (640, int(h / scale)))
        rects, weights = self.hog.detectMultiScale(
            small, winStride=(8, 8), padding=(8, 8), scale=1.05
        )
        boxes = [
            (int(x * scale), int(y * scale), int(bw * scale), int(bh * scale), float(wt))
            for (x, y, bw, bh), wt in zip(rects, np.ravel(weights))
            if wt >= self.min_conf
        ]
        return nms(boxes)


class YoloDetector:
    def __init__(self, model="yolov8n.pt", min_conf=0.4):
        from ultralytics import YOLO  # imported lazily so HOG users don't need it

        self.model = YOLO(model)
        self.min_conf = min_conf

    def detect(self, frame):
        res = self.model(frame, classes=[0], conf=self.min_conf, verbose=False)[0]  # class 0 = person
        boxes = []
        for b in res.boxes:
            x1, y1, x2, y2 = b.xyxy[0].tolist()
            boxes.append((int(x1), int(y1), int(x2 - x1), int(y2 - y1), float(b.conf[0])))
        return nms(boxes)


def make_detector(name, min_conf):
    if name == "yolo":
        try:
            return YoloDetector(min_conf=min_conf)
        except Exception as exc:  # not installed / model missing
            print(f"[detector] YOLO unavailable ({exc}); falling back to HOG")
    return HogDetector(min_conf=max(min_conf, 0.5))
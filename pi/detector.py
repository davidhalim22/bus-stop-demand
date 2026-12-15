"""Passenger Detection Processor [S] - finds people in a frame.

Every detector returns a list of (x, y, w, h, confidence) in pixels.
  nanodet: bundled OpenCV DNN person model for the close, waist-up camera.
  hog  : OpenCV's built-in upright pedestrian detector.
  yolo : optional Ultralytics YOLOv8n (pip install ultralytics).
Inference runs locally. The separate streaming server controls video sharing.
"""
from pathlib import Path

import numpy as np


def _duplicate(a, b, iou_thresh, suppress_parts):
    """Compare a candidate with an already accepted, more confident box."""
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0, min(ax2, bx2) - max(a[0], b[0]))
    ih = max(0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    area, kept_area = a[2] * a[3], b[2] * b[3]
    union = area + kept_area - inter
    # Close views can give a second narrow box for a fragment of the torso.
    # Its IoU can be small even when almost all of it lies in the larger box.
    if suppress_parts and area < 0.5 * kept_area and inter >= 0.7 * area:
        return True
    return union > 0 and inter >= iou_thresh * union


def nms(boxes, iou_thresh=0.4, suppress_parts=False):
    """Drop overlapping duplicate boxes (keeps the most confident). Prevents double counting."""
    kept = []
    for b in sorted(boxes, key=lambda b: b[4], reverse=True):
        if not any(_duplicate(b, k, iou_thresh, suppress_parts) for k in kept):
            kept.append(b)
    return kept


class NanoDet:
    """OpenCV Zoo NanoDet-Plus 416, using just the COCO person class."""

    model = Path(__file__).with_name("models") / "object_detection_nanodet_2022nov.onnx"
    size = 416
    mean = np.float32([103.53, 116.28, 123.675])
    std = np.float32([57.375, 57.12, 58.395])

    def __init__(self, min_conf=0.4, min_height=0.0):
        import cv2

        if not self.model.is_file():
            raise FileNotFoundError(f"Missing {self.model.name}. Copy the pi/models folder to the Pi.")
        if not 0 <= min_height <= 1:
            raise ValueError("min_person_height must be a fraction between 0 and 1")
        self.cv2 = cv2
        self.net = cv2.dnn.readNetFromONNX(str(self.model))
        self.outputs = self.net.getUnconnectedOutLayersNames()
        self.min_conf = min_conf
        self.min_height = min_height

    def detect(self, frame, include_uncertain=False):
        # Fit the entire image into the square input without cropping or stretching.
        height, width = frame.shape[:2]
        scale = self.size / max(width, height)
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        left, top = (self.size - w) // 2, (self.size - h) // 2
        rgb = np.zeros((self.size, self.size, 3), dtype=np.float32)
        rgb[top:top + h, left:left + w] = self.cv2.resize(frame, (w, h))[:, :, ::-1]
        rgb -= self.mean
        rgb /= self.std
        self.net.setInput(self.cv2.dnn.blobFromImage(rgb))
        outputs = self.net.forward(self.outputs)

        # Only send scores within 10% of the cutoff to the tracker for review.
        # Weaker NanoDet background proposals can otherwise stall the whole frame.
        threshold = self.min_conf * (0.9 if include_uncertain else 1.0)
        boxes = []
        for scores, regression in zip(outputs[::2], outputs[1::2]):
            # Three square prediction grids (52, 26 and 13 cells per side).
            scores = scores[0]
            side = int(np.sqrt(len(scores)))
            stride = self.size // side
            indices = np.flatnonzero(scores[:, 0] >= threshold)
            indices = indices[scores[indices].argmax(axis=1) == 0]
            if not indices.size:
                continue
            row, col = np.divmod(indices, side)
            cx = col * stride + (stride - 1) / 2 - left
            cy = row * stride + (stride - 1) / 2 - top

            # Four distributions over eight distances from each cell to the box edges.
            logits = regression[0, indices].reshape(-1, 4, 8)
            weights = np.exp(logits - logits.max(axis=2, keepdims=True))
            offsets = (weights @ np.arange(8, dtype=np.float32)) / weights.sum(axis=2)
            dx1, dy1, dx2, dy2 = (offsets * stride).T
            xs = np.clip(np.rint(np.stack([cx - dx1, cx + dx2]) * width / w), 0, width).astype(int)
            ys = np.clip(np.rint(np.stack([cy - dy1, cy + dy2]) * height / h), 0, height).astype(int)
            for (x1, x2), (y1, y2), score in zip(xs.T, ys.T, scores[indices, 0]):
                if x2 > x1 and y2 > y1 and y2 - y1 >= self.min_height * height:
                    boxes.append((int(x1), int(y1), int(x2 - x1), int(y2 - y1), float(score)))
        return nms(boxes, iou_thresh=0.35, suppress_parts=True)


class HogDetector:
    def __init__(self, min_conf=0.5):
        import cv2

        self.cv2 = cv2
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self.min_conf = min_conf

    def detect(self, frame, include_uncertain=False):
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
            if wt >= self.min_conf * (0.5 if include_uncertain else 1)
        ]
        return nms(boxes)


class YoloDetector:
    def __init__(self, model="yolov8n.pt", min_conf=0.4):
        from ultralytics import YOLO  # imported lazily so HOG users don't need it

        self.model = YOLO(model)
        self.min_conf = min_conf

    def detect(self, frame, include_uncertain=False):
        threshold = self.min_conf * (0.5 if include_uncertain else 1)
        res = self.model(frame, classes=[0], conf=threshold, verbose=False)[0]  # person
        boxes = []
        for b in res.boxes:
            x1, y1, x2, y2 = b.xyxy[0].tolist()
            boxes.append((int(x1), int(y1), int(x2 - x1), int(y2 - y1), float(b.conf[0])))
        return nms(boxes)


def make_detector(name, min_conf, min_height=0.0):
    if name == "nanodet":
        return NanoDet(min_conf, min_height)
    if name == "yolo":
        try:
            return YoloDetector(min_conf=min_conf)
        except Exception as exc:  # not installed / model missing
            print(f"[detector] YOLO unavailable ({exc}); falling back to HOG")
    return HogDetector(min_conf=max(min_conf, 0.5))

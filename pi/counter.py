"""Occupancy counting logic (pure Python - no OpenCV needed, so it is easy to unit test).

- Only people whose FEET (bottom-centre of the box) are inside the waiting-area polygon count.
- The raw per-frame count is smoothed with a median filter, so a one-frame flicker or a
  missed detection does not change the count (low-confidence observations are discarded).
- update() returns a number only when the stable count CHANGES  ->  that is the
  "occupancy change event" in FR-01 / INT-01.
"""
from collections import deque
from statistics import median

MAX_COUNT = 100  # matches INT-01 range 0-100


def point_in_polygon(x, y, polygon):
    """Ray-casting test. polygon = [(x, y), ...]"""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


class OccupancyCounter:
    def __init__(self, roi_norm, window=3):
        """roi_norm: polygon with coordinates 0..1 (fraction of frame width/height)."""
        if len(roi_norm) < 3:
            raise ValueError("ROI needs at least 3 points")
        self.roi_norm = [tuple(p) for p in roi_norm]
        self.history = deque(maxlen=max(1, window))
        self.stable = None  # last published stable count

    def count_in_roi(self, boxes, frame_w, frame_h):
        """boxes: iterable of (x, y, w, h, confidence) in pixels."""
        poly = [(px * frame_w, py * frame_h) for px, py in self.roi_norm]
        n = sum(1 for (x, y, w, h, _c) in boxes if point_in_polygon(x + w / 2.0, y + h, poly))
        return min(n, MAX_COUNT)

    def update(self, raw_count):
        """Feed one frame's raw count. Returns the new stable count if it changed, else None."""
        self.history.append(raw_count)
        if len(self.history) < self.history.maxlen:
            return None
        smoothed = int(round(median(self.history)))
        if smoothed != self.stable:
            self.stable = smoothed
            return smoothed
        return None
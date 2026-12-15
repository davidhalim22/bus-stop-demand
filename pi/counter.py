"""Waiting-area geometry, single-image counts and anonymous live tracking."""
from collections import deque
from dataclasses import dataclass, replace
from math import ceil, hypot, isfinite
from statistics import median

MAX_COUNT = 100  # matches INT-01 range 0-100
EDGE_FRACTION = 0.20
MIN_TRAVEL = 0.05
TRAIL_LENGTH = 8


def counting_point(x, y, w, h, anchor):
    """Track the visible centre for close views, or the feet for ground-plane zones."""
    if anchor == "center":
        return x + w / 2, y + h / 2
    if anchor == "feet":
        return x + w / 2, y + h
    raise ValueError("count_anchor must be 'center' or 'feet'")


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
    def __init__(self, roi_norm, window=3, anchor="feet"):
        """roi_norm: polygon with coordinates 0..1 (fraction of frame width/height)."""
        if len(roi_norm) < 3:
            raise ValueError("ROI needs at least 3 points")
        self.roi_norm = [tuple(p) for p in roi_norm]
        self.anchor = anchor
        self.history = deque(maxlen=max(1, window))
        self.stable = None  # last published stable count
        self.last_issue = None

    def count_in_roi(self, boxes, frame_w, frame_h):
        """Return the raw measurement. Keep overflows visible for update() to reject."""
        points = (counting_point(x, y, w, h, self.anchor) for x, y, w, h, _ in boxes)
        return sum(point_in_polygon(x / frame_w, y / frame_h, self.roi_norm) for x, y in points)

    def update(self, raw_count):
        """Feed one frame's raw count. Returns the new stable count if it changed, else None."""
        if type(raw_count) is not int or not 0 <= raw_count <= MAX_COUNT:
            self.last_issue = "invalid occupancy"
            self.history.clear()
            return None
        self.last_issue = None
        self.history.append(raw_count)
        if len(self.history) < self.history.maxlen:
            return None
        smoothed = int(round(median(self.history)))
        if smoothed != self.stable:
            self.stable = smoothed
            return smoothed
        return None


@dataclass(frozen=True)
class Movement:
    count: int
    entries: int
    exits: int
    left_exits: int = 0
    right_exits: int = 0
    # Anonymous elapsed times for directional exits with an observed entry.
    left_wait_ms: tuple = ()
    right_wait_ms: tuple = ()


@dataclass
class _Track:
    x: float
    y: float
    height: float
    inside: bool = False
    pending: int = 0
    missed: int = 0
    trail: tuple = ()
    entered_at: float | None = None

    def distance(self, other):
        # Scale the matching radius with apparent person size, not camera resolution.
        return hypot(self.x - other.x, self.y - other.y) / max(self.height, other.height)

    def exit_side(self, left, right):
        """Require a recent outward approach to an edge, not just a lost box."""
        span = right - left
        if span <= 0 or left + EDGE_FRACTION * span < self.x < right - EDGE_FRACTION * span:
            return None
        # Look back only to the most recent significant displacement. A turn
        # back toward the middle overrides an earlier approach to the edge.
        for x, y in reversed(self.trail):
            dx, dy = self.x - x, self.y - y
            if max(abs(dx), abs(dy)) < MIN_TRAVEL * span:
                continue
            if abs(dx) <= abs(dy):
                return None
            if dx < 0 and self.x <= left + EDGE_FRACTION * span:
                return "left"
            if dx > 0 and self.x >= right - EDGE_FRACTION * span:
                return "right"
            return None
        return None


class PassengerTracker:
    """Confirm each person's movement independently, including simultaneous crossings.

    Tracks live only in memory. A frame with an uncertain association or count
    is discarded as a whole, before committing any changed track or occupancy.
    """

    def __init__(self, roi_norm, window=3, min_confidence=0.4, anchor="feet"):
        self.roi = OccupancyCounter(roi_norm).roi_norm
        xs = [x for x, _ in self.roi]
        self.x_bounds = min(xs), max(xs)
        self.anchor = anchor
        self.window = max(1, window)
        self.min_confidence = min_confidence
        self.stable = None
        self.last_issue = None
        self.raw = None
        self._frames = 0
        self._tracks = []

    def reject(self, reason):
        self.last_issue = reason
        # Require fresh confirmation after a gap. Keep the last valid positions.
        for track in self._tracks:
            track.pending = track.missed = 0
            if reason == "camera unavailable":
                track.trail = ()
        if self.stable is None:
            self._frames = 0
        return None

    def observe(self, boxes, width, height, captured_at=None):
        """captured_at is a monotonic time in seconds, before running inference."""
        self.raw = None
        self.last_issue = None
        detections = []
        for x, y, w, h, confidence in boxes:
            if w <= 0 or h <= 0 or not all(map(isfinite, (x, y, w, h, confidence))):
                return self.reject("invalid detection")
            px, py = counting_point(x, y, w, h, self.anchor)
            candidate = _Track(px, py, h)
            inside = point_in_polygon(px / width, py / height, self.roi)
            if confidence < self.min_confidence:
                if inside or any(t.inside and t.distance(candidate) <= 0.75 for t in self._tracks):
                    return self.reject("low confidence")
                continue
            detections.append((candidate, inside))
        self.raw = sum(inside for _, inside in detections)
        if self.raw > MAX_COUNT:
            return self.reject("occupancy above 100")

        # Nearest unmatched anchors. Reject close ties in either direction so one
        # box cannot silently replace two tracks, or vice versa.
        pairs = []
        for i, track in enumerate(self._tracks):
            for j, (candidate, _) in enumerate(detections):
                distance = track.distance(candidate)
                if distance <= 0.75:
                    pairs.append((distance, i, j))
        matches, used = {}, {}
        for distance, i, j in sorted(pairs):
            if i in matches and j in used:
                continue
            if i in matches or j in used:
                best = matches[i][0] if i in matches else used[j]
                if distance - best < 0.05:
                    return self.reject("ambiguous track match")
                continue
            matches[i] = (distance, j)
            used[j] = distance

        next_tracks = []
        entries = 0
        left, right = (x * width for x in self.x_bounds)
        exits = 0
        sides = {"left": 0, "right": 0}
        waits = {"left": [], "right": []}

        def record_exit(track):
            nonlocal exits
            exits += 1
            side = track.exit_side(left, right)
            if side is None:
                return
            sides[side] += 1
            if track.entered_at is not None and captured_at is not None:
                waits[side].append(ceil((captured_at - track.entered_at) * 1000))

        for i, old in enumerate(self._tracks):
            if i not in matches:
                if old.missed + 1 < self.window:
                    next_tracks.append(replace(old, missed=old.missed + 1, pending=0))
                elif old.inside:
                    record_exit(old)
                continue
            candidate, inside = detections[matches[i][1]]
            candidate.trail = (old.trail + ((old.x, old.y),))[-TRAIL_LENGTH:]
            candidate.inside = old.inside
            candidate.pending = old.pending + 1 if inside != old.inside else 0
            # Keep the first in-area frame through confirmation and brief gaps.
            # A passenger present at startup has no observed entry time.
            if old.inside or (inside and (old.pending or old.entered_at is not None)):
                candidate.entered_at = old.entered_at
            elif inside and self.stable is not None:
                candidate.entered_at = captured_at
            next_tracks.append(candidate)
        for j, (candidate, inside) in enumerate(detections):
            if j not in used:
                candidate.pending = int(inside)
                if inside and self.stable is not None:
                    candidate.entered_at = captured_at
                next_tracks.append(candidate)
        for track in next_tracks:
            if track.pending >= self.window:
                track.inside = not track.inside
                track.pending = 0
                if track.inside:
                    entries += 1
                else:
                    record_exit(track)
                    track.entered_at = None
                    track.trail = ()

        count = (self.stable or 0) + entries - exits
        if not 0 <= count <= MAX_COUNT:
            return self.reject("invalid occupancy transition")
        self._tracks = next_tracks
        self._frames += 1
        if self._frames < self.window:
            return None
        if self.stable is None:
            # People present at startup were not observed arriving.
            self.stable = count
            return Movement(count, 0, 0)
        if entries or exits:
            self.stable = count
            return Movement(count, entries, exits, sides["left"], sides["right"],
                            tuple(waits["left"]), tuple(waits["right"]))
        return None

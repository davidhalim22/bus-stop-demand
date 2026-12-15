"""Raspberry Pi -> backend (INT-01 and INT-03), with an offline queue.

submit()      store a record in a local queue (never blocks on the network)
flush_once()  POST queued records oldest-first; stop at the first network failure
              HTTP 201 -> remove from queue;  HTTP 400 -> drop (retrying cannot fix it)
              timeout / no network -> keep and retry every `retry_sec` seconds
Queue holds at most 100 records (oldest dropped) and is saved to disk, so it survives a reboot.
"""
import json
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def _default_post(url, **kw):
    import requests

    return requests.post(url, **kw)


def _default_get(url, **kw):
    import requests

    return requests.get(url, **kw)


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Uplink:
    def __init__(
        self,
        backend_url,
        stop_id,
        queue_path="queue.json",
        on_recommendation=None,
        retry_sec=10,
        max_queue=100,
        timeout=3,
        http_post=_default_post,
        http_get=_default_get,
        driver=None,
    ):
        self.base = backend_url.rstrip("/") if backend_url else ""
        self.stop_id = stop_id
        self.queue_path = Path(queue_path)
        self.on_recommendation = on_recommendation
        self.retry_sec, self.timeout = retry_sec, timeout
        self.http_post, self.http_get = http_post, http_get
        self.queue = deque(maxlen=max_queue)
        self.latest_count = 0
        self.thread = None
        self.driver = driver
        self.driver_thread = None
        self.server_origin = None
        self.boarding_side = None
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stop_flag = threading.Event()
        self._load()

    # ---- queue persistence ----
    def _load(self):
        try:
            for rec in json.loads(self.queue_path.read_text()):
                self.queue.append(rec)
        except (OSError, ValueError):
            pass

    def _save(self):
        try:
            temp = self.queue_path.with_name(self.queue_path.name + ".tmp")
            temp.write_text(json.dumps(list(self.queue)))
            temp.replace(self.queue_path)
        except OSError as exc:
            print(f"[uplink] could not save queue: {exc}")

    # ---- public API ----
    def timestamp(self, captured_at=None):
        # A Pi booted without internet can have stale UTC. Use the laptop clock
        # for new observations without changing system time or queued records.
        origin = self.server_origin
        # Retain fractions of a second to order exits against driver clicks.
        if origin is None:
            origin = time.time() - time.monotonic()
        now = datetime.fromtimestamp(origin + (time.monotonic() if captured_at is None else captured_at),
                                     timezone.utc)
        return now.isoformat().replace("+00:00", "Z")

    def submit(self, count, observed_at=None, *, entries=None, exits=None, observed_seconds=None,
               left_exits=None, right_exits=None, exit_wait_ms=None):
        rec = {"stop_id": self.stop_id, "count": int(count), "observed_at": observed_at or self.timestamp(),
               "event_id": uuid4().hex}
        if entries is not None:
            rec.update(entries=entries, exits=exits, observed_seconds=observed_seconds)
            if left_exits is not None or right_exits is not None:
                rec.update(left_exits=left_exits, right_exits=right_exits)
                if exit_wait_ms is not None:
                    rec["exit_wait_ms"] = exit_wait_ms
        with self.lock:
            if len(self.queue) == self.queue.maxlen:
                print("[uplink] queue full, dropping oldest observation")
            self.queue.append(rec)
            self.latest_count = int(count)
            self._save()
        self.wake.set()

    def flush_once(self):
        """Try to send everything queued. Returns number of records delivered."""
        sent = 0
        while True:
            with self.lock:
                if not self.queue:
                    return sent
                rec = self.queue[0]
            try:
                r = self.http_post(self.base + "/api/counts", json=rec, timeout=self.timeout)
            except Exception as exc:  # timeout / no network
                print(f"[uplink] backend unreachable ({exc.__class__.__name__}); {len(self.queue)} queued")
                return sent
            if r.status_code == 201:
                sent += 1
            elif r.status_code == 400:
                print(f"[uplink] backend rejected record {rec}; dropping it")
            else:
                print(f"[uplink] backend returned {r.status_code}; will retry")
                return sent
            with self.lock:
                if self.queue and self.queue[0] == rec:
                    self.queue.popleft()
                self._save()

    def fetch_recommendation(self, current=None):
        """INT-03. Returns (potential, wait_min) - either may be None (shown as NA)."""
        try:
            r = self.http_get(
                self.base + "/api/recommendation",
                params={"stop_id": self.stop_id, "current": self.latest_count if current is None else current,
                        "at": self.timestamp()},
                timeout=self.timeout,
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            potential, wait = data["potential_passengers"], data["suggested_wait_min"]
            if (type(potential) is int and 0 <= potential <= 100
                    and type(wait) is int and 0 <= wait <= 99):
                return potential, wait
            return None, None
        except Exception:
            return None, None

    # ---- background thread ----
    def _worker(self):
        while not self.stop_flag.is_set():
            self.wake.wait(self.retry_sec)
            self.wake.clear()
            if self.stop_flag.is_set():
                break
            self.flush_once()
            current = self.latest_count
            potential, wait = self.fetch_recommendation(current)
            if self.on_recommendation and not self.stop_flag.is_set():
                self.on_recommendation(current, potential, wait)

    def _driver_worker(self):
        # Independent of queue flushing and the slower forecast refresh.
        offline = False
        while not self.stop_flag.is_set():
            try:
                result = self.http_post(
                    self.base + "/api/wait",
                    json={"action": "sync", "stop_id": self.stop_id, "count": self.driver.live_count(),
                          "directional_exits": True, "timed_exits": True},
                    timeout=2,
                )
                if result.status_code != 200:
                    raise ValueError(f"HTTP {result.status_code}")
                if not self.stop_flag.is_set():
                    data = result.json()
                    self.server_origin = data["server_time"] - time.monotonic()
                    self.boarding_side = data.get("boarding_side")
                    self.driver.sync(data)
            except Exception as exc:
                # The display keeps its own deadline until we reconnect.
                if not offline:
                    print(f"[driver] sync unavailable ({type(exc).__name__}), retrying")
                offline = True
            else:
                offline = False
            self.stop_flag.wait(1)

    def start(self):
        if not self.base:
            return
        self.thread = threading.Thread(target=self._worker, daemon=True)
        self.thread.start()
        if self.driver is not None:
            self.driver_thread = threading.Thread(target=self._driver_worker, daemon=True)
            self.driver_thread.start()

    def stop(self):
        self.stop_flag.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=self.timeout + 1)
        if self.driver_thread:
            self.driver_thread.join(timeout=3)

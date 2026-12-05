"""Raspberry Pi -> backend (INT-01 and INT-03), with an offline queue.

submit()      store a record in a local queue (never blocks on the network)
flush_once()  POST queued records oldest-first; stop at the first network failure
              HTTP 201 -> remove from queue;  HTTP 400 -> drop (retrying cannot fix it)
              timeout / no network -> keep and retry every `retry_sec` seconds
Queue holds at most 100 records (oldest dropped) and is saved to disk, so it survives a reboot.
"""
import json
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path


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
    ):
        self.base = backend_url.rstrip("/") if backend_url else ""
        self.stop_id = stop_id
        self.queue_path = Path(queue_path)
        self.on_recommendation = on_recommendation
        self.retry_sec, self.timeout = retry_sec, timeout
        self.http_post, self.http_get = http_post, http_get
        self.queue = deque(maxlen=max_queue)
        self.latest_count = 0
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
            self.queue_path.write_text(json.dumps(list(self.queue)))
        except OSError as exc:
            print(f"[uplink] could not save queue: {exc}")

    # ---- public API ----
    def submit(self, count, observed_at=None):
        rec = {"stop_id": self.stop_id, "count": int(count), "observed_at": observed_at or utc_now_iso()}
        with self.lock:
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

    def fetch_recommendation(self):
        """INT-03. Returns (potential, wait_min) - either may be None (shown as NA)."""
        try:
            r = self.http_get(
                self.base + "/api/recommendation",
                params={"stop_id": self.stop_id, "current": self.latest_count},
                timeout=self.timeout,
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            return data.get("potential_passengers"), data.get("suggested_wait_min")
        except Exception:
            return None, None

    # ---- background thread ----
    def _worker(self):
        while not self.stop_flag.is_set():
            self.wake.wait(self.retry_sec)
            self.wake.clear()
            self.flush_once()
            potential, wait = self.fetch_recommendation()
            if self.on_recommendation:
                self.on_recommendation(potential, wait)

    def start(self):
        if self.base:
            threading.Thread(target=self._worker, daemon=True).start()

    def stop(self):
        self.stop_flag.set()
        self.wake.set()
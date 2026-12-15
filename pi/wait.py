"""Arbitrate count, recommendation and countdown updates on one LCD."""
import math
import threading
import time


class WaitDisplay:
    def __init__(self, display, clock=time.monotonic):
        self.display = display
        self.clock = clock
        self.lock = threading.Lock()
        self.current = self.potential = self.minutes = None
        self.session = self.deadline = self.start_potential = None
        self.last_sent = None
        self.last_valid = None
        self.stop_flag = threading.Event()
        self.thread = None

    def observe(self, count):
        # Only a recent, confident measurement can establish an empty stop.
        self.last_valid = None if count is None else (self.clock(), count)

    def live_count(self):
        sample = self.last_valid
        return sample[1] if sample and self.clock() - sample[0] < 5 else None

    def count_changed(self, count):
        with self.lock:
            self.current, self.potential, self.minutes = count, None, None
            return self._render()

    def recommend(self, current, potential, minutes):
        with self.lock:
            if self.current == current:
                self.potential, self.minutes = potential, minutes
                self._render()

    def sync(self, state):
        """Convert the server's relative time to a local monotonic deadline once."""
        with self.lock:
            if state.get("phase") == "idle":
                self.session = self.deadline = self.start_potential = None
            elif state.get("phase") in ("waiting", "complete"):
                session = state.get("session_id")
                ms = state.get("remaining_ms")
                if not session or type(ms) is not int or not 0 <= ms <= 300000:
                    return
                deadline = self.clock() + ms / 1000
                if session != self.session:
                    self.session, self.deadline = session, deadline
                    self.start_potential = state["potential_passengers"]
                else:
                    self.deadline = min(self.deadline, deadline)
            self._render()

    def _render(self):
        if self.current is None:
            return
        if self.session:
            seconds = max(0, math.ceil(self.deadline - self.clock()))
            values = (self.session, self.current, self.start_potential, seconds)
            send = self.display.show_wait
        else:
            values = (None, self.current, self.potential, self.minutes)
            send = self.display.show
        if self.last_sent == values:
            return True
        if send(*values[1:]):
            self.last_sent = values
            return True
        self.last_sent = None
        return False

    def tick(self):
        with self.lock:
            if self.session:
                self._render()

    def start(self):
        # Neither blocked HTTP calls nor a stalled camera can pause the LCD clock.
        def run():
            while not self.stop_flag.wait(0.1):
                self.tick()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join()

"""Collect now: the portal asks, the run loop wakes and asks the relay to collect sooner, and the portal
shows how the last ask went. The relay keeps the allowance (docs/RELAY_PROTOCOL.md), so this only
carries the ask and the answer between two threads."""
import threading
import time


class Collector:
    def __init__(self, stop: threading.Event, clock=time.time):
        self.stop, self.clock = stop, clock
        self._wake, self._lock = threading.Event(), threading.Lock()
        self._asked, self._last = False, None

    def ask(self) -> None:
        with self._lock:
            self._asked = True
        self._wake.set()

    def pending(self) -> bool:
        with self._lock:
            return self._asked

    def take(self) -> bool:
        with self._lock:
            asked, self._asked = self._asked, False
            return asked

    def wait(self, seconds) -> bool:
        """Wait up to `seconds`, less if someone asks to collect now. True if the app is stopping."""
        end = time.monotonic() + seconds
        while not self.stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                break
            if self._wake.wait(min(left, 0.5)):
                self._wake.clear()
                break
        return self.stop.is_set()

    def record(self, ok: bool, remaining=None, retry_after=None) -> None:
        with self._lock:
            self._last = {"ok": ok, "remaining": remaining, "retry_after": retry_after, "at": self.clock()}

    def last(self):
        with self._lock:
            return dict(self._last) if self._last else None

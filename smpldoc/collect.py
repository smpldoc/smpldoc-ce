"""Collect now: the portal asks, the run loop wakes and asks the relay to collect sooner, and the portal
shows how the last ask went. The relay keeps the allowance and sets the pace (docs/RELAY_PROTOCOL.md), so
this only carries the ask and the answer between two threads.

It also notes the pace the relay keeps, as seen: the time from a collection to when the relay says the
next one is due. Nothing here assumes a pace. The note is kept in `relay-pace.json` in the data folder,
a number and a time only, so that the `load` command can use it."""
import json
import os
import threading
import time

PACE_FILE = "relay-pace.json"
MAX_PACE = 86_400  # a day: anything longer is not a pace worth planning with


class Collector:
    def __init__(self, stop: threading.Event, clock=time.time, data_dir=None):
        self.stop, self.clock, self.data_dir = stop, clock, data_dir
        self._wake, self._lock = threading.Event(), threading.Lock()
        self._asked, self._last = False, None
        self._since, self._pace = None, None

    def ask(self) -> None:
        with self._lock:
            self._asked = True
        self._wake.set()

    def nudge(self) -> None:
        """Work is waiting here (an upload): run a cycle now, without asking the relay to hurry."""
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

    def collected(self) -> None:
        """A paced collection worked: the relay's pace counts from here."""
        with self._lock:
            self._since = self.clock()

    def paced(self, seconds) -> None:
        """The relay said the next paced collection is due in `seconds`. With a collection seen before it,
        that gives the pace."""
        with self._lock:
            if self._since is None:
                return
            pace = round(self.clock() - self._since + seconds)
            if not 0 < pace <= MAX_PACE:
                return
            self._pace = pace
        if self.data_dir:
            _write_pace(self.data_dir, pace, self.clock())

    def pace(self):
        """Seconds between paced collections, as seen, or None before the relay has paced one."""
        with self._lock:
            return self._pace


def _write_pace(data_dir, seconds, at) -> None:
    path = os.path.join(data_dir, PACE_FILE)
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"seconds": seconds, "at": round(at)}, f)
        os.replace(tmp, path)
    except OSError:
        pass  # a note for the load command only: collection goes on without it


def read_pace(data_dir):
    """The relay's pace the running container last saw, in seconds, or None when it has not seen one."""
    try:
        with open(os.path.join(data_dir, PACE_FILE), encoding="utf-8") as f:
            seconds = json.load(f).get("seconds")
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(seconds, int) and not isinstance(seconds, bool) and 0 < seconds <= MAX_PACE:
        return seconds
    return None

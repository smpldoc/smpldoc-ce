"""Trouble that one line of the log does not show. Kept in memory only.

Is reading documents going worse than it should (docs/OPERATIONS.md, "Documents that cannot be read")?

One unreadable file is that file's trouble. Several among the last few point at the reader, or at the scanner that
made them, and a person should look. Fed by the log lines the runner writes for each document.

Does collecting mail fail again and again (docs/OPERATIONS.md, "One answer")? Each failure clears when the next
collection works, so a connection that drops every few minutes would look well most of the time.
"""
import threading
import time
from collections import deque

LAST, BAD, SECONDS = 20, 5, 86400  # 5 of the last 20 documents, within a day
OWN_FAULT = frozenset({"encrypted", "too-large", "too-many-pages"})  # the file is as its sender made it; reading works
CODE = "SD-READ-104"


class ReadingTrend:
    def __init__(self, wall=time.time):
        self._wall, self._lock = wall, threading.Lock()
        self._last = deque(maxlen=LAST)  # (time, could it be read)

    def observe(self, fields):
        """Called for every log line. Counts the ones about a document that went to the reader."""
        if fields.get("event") not in ("document.read", "document.unread") or fields.get("reason") in OWN_FAULT:
            return
        with self._lock:
            self._last.append((self._wall(), fields["event"] == "document.read"))

    def problem(self):
        """(code, when the last one failed) while too many cannot be read, else None. The shape smpldoc/health.py asks for."""
        now = self._wall()
        with self._lock:
            bad = [at for at, read in self._last if not read and now - at < SECONDS]
        return (CODE, bad[-1]) if len(bad) >= BAD else None


class CollectTrend:
    """Counts separate failures: one outage, however long, is one."""
    TIMES, CODE = 3, "SD-MAIL-106"  # 3 separate failures among the last 20 tries, within a day
    WORKED = frozenset({"cycle", "relay_waiting", "collect_now_used_up"})  # the relay or the bucket answered

    def __init__(self, wall=time.time):
        self._wall, self._lock = wall, threading.Lock()
        self._last = deque(maxlen=LAST)  # (time, did it start to fail here)
        self._failing = False

    def observe(self, fields):
        failed = fields.get("event") in ("relay_error", "inbox_error")
        if not failed and fields.get("event") not in self.WORKED:
            return
        with self._lock:
            self._last.append((self._wall(), failed and not self._failing))
            self._failing = failed

    def problem(self):
        now = self._wall()
        with self._lock:
            began = [at for at, start in self._last if start and now - at < SECONDS]
        return (self.CODE, began[-1]) if len(began) >= self.TIMES else None

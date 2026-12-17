"""The journal on a folder (docs/ARCHITECTURE.md): <root>/journal/<seq, 12 digits>.json, one per event.

- Durable before append returns: the event is written to a temporary file, flushed to disk, then
  hard-linked to its final name, and the folder is flushed too.
- Never overwritten: linking to a name that exists fails, so an event file is written exactly once.
  Finished files are made read-only.
- One writer at a time: appends hold an exclusive lock on <root>/journal.lock and re-read the newest
  event first, so the running container and a command run beside it (add-company, rules) share one
  gap-free journal. writing() holds the lock across a decide-then-append.
- A crash mid-write leaves only a .tmp- file, which is ignored and cleaned up under the lock.
"""
import fcntl
import json
import os
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from smpldoc.domain.journal import GENESIS, canonical, make_event, utc_now

NAME = re.compile(r"^(\d{12})\.json$")


def read_events(root, after=0):
    """Read a journal folder without taking the writer's lock, so a check can run beside a live container."""
    d = Path(root) / "journal"
    if not d.is_dir():
        return
    for name in sorted(n for n in os.listdir(d) if NAME.match(n)):
        if int(NAME.match(name).group(1)) > after:
            yield json.loads((d / name).read_bytes())


class FileJournal:
    def __init__(self, root, clock=None):
        self.dir = Path(root) / "journal"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._clock = clock or utc_now
        self._lockfile = open(Path(root) / "journal.lock", "a")
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._refresh()

    def _refresh(self):
        names = self._names()
        self._last = self._load(names[-1]) if names else None
        self._next_seq = (self._last["seq"] + 1) if self._last else 1

    @contextmanager
    def writing(self):
        """Hold the writer's lock, with the newest event loaded, for a decide-then-append."""
        with self._thread_lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_EX)
            self._depth = 1
            try:
                for leftover in self.dir.glob(".tmp-*"):
                    leftover.unlink(missing_ok=True)
                self._refresh()
                yield self
            finally:
                self._depth = 0
                fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_UN)

    def _names(self):
        return sorted(n for n in os.listdir(self.dir) if NAME.match(n))

    def _load(self, name):
        return json.loads((self.dir / name).read_bytes())

    def append(self, type_, company, actor, data):
        with self.writing():
            return self._append(type_, company, actor, data)

    def _append(self, type_, company, actor, data):
        seq = self._next_seq
        prev = self._last["hash"] if self._last else GENESIS
        event = make_event(seq, str(uuid.uuid4()), self._clock(), type_, company, actor, data, prev)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=self.dir)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(canonical(event))
                f.flush()
                os.fsync(f.fileno())
            final = self.dir / f"{seq:012d}.json"
            os.link(tmp, final)  # FileExistsError if this event number was ever written
        finally:
            os.unlink(tmp)
        os.chmod(final, 0o400)
        dirfd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
        self._last, self._next_seq = event, seq + 1
        return event

    def read(self, after=0):
        for name in self._names():
            if int(NAME.match(name).group(1)) > after:
                yield self._load(name)

    def last(self):
        return self._last

    def close(self):
        if not self._lockfile.closed:
            self._lockfile.close()

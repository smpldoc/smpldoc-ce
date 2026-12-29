"""Working ahead (docs/OPERATIONS.md, "Several emails at once"): while the engine works on one email, the next ones
are already being fetched, and their documents read, beside it. The engine still takes every email in order and is the
only one that writes, so the history stays one ordered list and nothing about a job's steps changes.

What was prepared is only ever a head start. A document that could not be read ahead is read again by the engine, on its
own, so memory that ran short beside other work never makes a good document unreadable. Nothing here changes any state."""
import hashlib
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

MAX_BYTES = 32 << 20  # the emails held in memory ahead of the engine, together


@dataclass(frozen=True)
class Size:
    """How much runs at once. One reader and nothing else is how a container without this works."""
    readers: int = 1  # documents read at the same time
    ahead: int = 0  # emails fetched beyond the one the engine is on

    @property
    def works_ahead(self) -> bool:
        return self.ahead > 0


class Ahead:
    """The help for one collection. fetch(message) -> bytes; documents(raw) -> [(kind, bytes)] a reader would be given;
    read(kind, bytes) -> a Reading; may_read(message): whether its documents will be read at all."""

    def __init__(self, size, messages, *, fetch, documents, read, may_read, max_bytes=MAX_BYTES):
        self.size, self._fetch, self._documents, self._read, self._may_read = size, fetch, documents, read, may_read
        self._next, self._max_bytes = deque(messages), max_bytes
        self._raw, self._readings, self._lock = {}, {}, threading.Lock()  # message id -> (future, size); document -> future
        self._told = []
        self._calls = ThreadPoolExecutor(max(1, min(size.ahead, 8)), thread_name_prefix="fetch")
        self._readers = ThreadPoolExecutor(max(1, size.readers), thread_name_prefix="read")
        self._room = threading.Condition()
        self._reading, self._alone = 0, False

    # ---- what the engine calls, in order
    def reached(self, message) -> None:
        """The engine starts on this email: have the ones after it fetched."""
        while self._next and self._next[0].id != message.id:
            self._next.popleft()  # passed over without being fetched
        if self._next:
            self._next.popleft()
        held = sum(size for _, size in self._raw.values())
        wanted = [m for m in list(self._next)[:self.size.ahead] if m.id not in self._raw]
        for m in wanted:
            if self._raw and held + m.size > self._max_bytes:
                break
            held += m.size
            self._raw[m.id] = (self._calls.submit(self._prepare, m), m.size)

    def raw(self, message):
        """The email itself: fetched ahead, or now. An error is the one the source gave."""
        future, _ = self._raw.pop(message.id, (None, 0))
        return self._fetch(message) if future is None else future.result()

    def reading(self, kind, data):
        """What the reader says about a document: from ahead, or now. A failure ahead counts for nothing."""
        with self._lock:
            future = self._readings.pop(_key(kind, data), None)
        if future is None:
            return self._read(kind, data)
        try:
            return future.result()
        except Exception:
            return self._read_alone(kind, data)

    def later(self, call) -> None:
        """Something to tell the mail source that the engine need not wait for. All of it is done when finish() returns."""
        self._told.append(self._calls.submit(call))

    def finish(self) -> None:
        for future, _ in self._raw.values():
            future.cancel()
        for told in self._told:
            told.result()
        self.stop()

    def stop(self) -> None:
        """Let go at once: what was not started never is."""
        self._calls.shutdown(wait=False, cancel_futures=True)
        self._readers.shutdown(wait=False, cancel_futures=True)

    # ---- beside the engine
    def _prepare(self, message) -> bytes:
        raw = self._fetch(message)
        if self._may_read(message):
            try:
                documents = self._documents(raw)
            except Exception:  # the engine meets the same trouble in its turn, and says so
                documents = ()
            for kind, data in documents:
                with self._lock:
                    if _key(kind, data) not in self._readings:
                        try:
                            self._readings[_key(kind, data)] = self._readers.submit(self._read_beside, kind, data)
                        except RuntimeError:  # the collection is over
                            break
        return raw

    def _read_beside(self, kind, data):
        with self._room:
            self._room.wait_for(lambda: not self._alone)
            self._reading += 1
        try:
            return self._read(kind, data)
        finally:
            with self._room:
                self._reading -= 1
                self._room.notify_all()

    def _read_alone(self, kind, data):
        with self._room:
            self._alone = True
            self._room.wait_for(lambda: self._reading == 0)
        try:
            return self._read(kind, data)
        finally:
            with self._room:
                self._alone = False
                self._room.notify_all()


def _key(kind, data):
    return kind, hashlib.sha256(data).digest()

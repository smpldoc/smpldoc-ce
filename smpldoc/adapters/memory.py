"""In-memory adapters: for tests and local trials. Nothing is persisted."""
import hashlib
from collections import deque
from itertools import count

from smpldoc.domain.bundle import check_store_names
from smpldoc.domain.models import Inbound


class MemoryBlob:
    def __init__(self):
        self._data = {}

    def put(self, company_id, data):
        key = hashlib.sha256(data).hexdigest()
        self._data[(company_id, key)] = bytes(data)
        return key

    def get(self, company_id, key):
        try:
            return self._data[(company_id, key)]
        except KeyError:
            raise KeyError(key) from None


class MemoryBundleStore:
    """Same rules as FileBundleStore, in memory, for tests and trials."""

    def __init__(self):
        self._bundles = {}

    def put(self, company, bundle_id, files):
        check_store_names(company, bundle_id, files)
        self._bundles[(company, bundle_id)] = {path: bytes(data) for path, data in files.items()}

    def get(self, company, bundle_id):
        try:
            return dict(self._bundles[(company, bundle_id)])
        except KeyError:
            raise KeyError(bundle_id) from None

    def list_ids(self, company):
        return sorted(i for c, i in self._bundles if c == company)


class MemoryMailIn:
    def __init__(self):
        self._queue, self.inflight, self._raw, self._n = deque(), {}, {}, count(1)

    def deliver(self, raw, sender, recipient, verdict):
        i = f"mem{next(self._n)}"
        self._raw[i] = bytes(raw)
        self._queue.append(Inbound(i, i, sender, recipient, verdict, len(raw)))

    def poll(self, limit, collect_now=False):  # nothing to hurry: the queue is right here
        out = []
        while self._queue and len(out) < limit:
            m = self._queue.popleft()
            self.inflight[m.receipt] = m
            out.append(m)
        return out

    def fetch(self, message):
        return self._raw[message.id]

    def ack(self, message):
        self.inflight.pop(message.receipt, None)
        self._raw.pop(message.id, None)

    def nack(self, message):
        m = self.inflight.pop(message.receipt, None)
        if m is not None:
            self._queue.appendleft(m)


class MemoryMailOut:
    """Records what would be sent. `fail_times` makes the next sends fail, as a transient or a permanent error."""

    def __init__(self):
        self.sent, self.fail_times, self.permanent, self._n = [], 0, False, count(1)

    def send(self, mail):
        from smpldoc.domain.errors import SendError

        if self.fail_times > 0:
            self.fail_times -= 1
            raise SendError("simulated failure", permanent=self.permanent)
        self.sent.append(mail)
        return f"<mem{next(self._n)}@memory.invalid>"


class MemoryWebhook:
    """Records each webhook call and answers from `answers` in turn (the last repeats); a bare bytes answer is
    a 200. `fail_with` holds errors to raise first, one per call. Checks of a status address are recorded
    in `poll_calls` and answered from `polls` the same way (an error in it is raised)."""

    def __init__(self, answers=(b"{}",)):
        self.calls, self.answers, self.fail_with = [], list(answers), []
        self.poll_calls, self.polls = [], [b"{}"]

    @staticmethod
    def _next(queue):
        from smpldoc.domain.models import HookAnswer

        a = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(a, BaseException):
            raise a
        return HookAnswer(200, a) if isinstance(a, bytes) else a

    def call(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": body, "headers": dict(headers), "timeout": timeout})
        if self.fail_with:
            raise self.fail_with.pop(0)
        return self._next(self.answers)

    def poll(self, url, headers, timeout):
        self.poll_calls.append({"url": url, "headers": dict(headers), "timeout": timeout})
        return self._next(self.polls)


class MemoryJournal:
    """The journal in memory (docs/ARCHITECTURE.md). Same rules as the folder journal; nothing persisted."""

    def __init__(self, clock=None):
        import threading
        from smpldoc.domain.journal import utc_now
        self._events, self._clock, self._lock = [], clock or utc_now, threading.RLock()

    def writing(self):
        return self._lock

    def append(self, type_, company, actor, data):
        import uuid
        from smpldoc.domain.journal import GENESIS, make_event
        with self._lock:
            prev = self._events[-1]["hash"] if self._events else GENESIS
            e = make_event(len(self._events) + 1, str(uuid.uuid4()), self._clock(), type_, company, actor, data, prev)
            self._events.append(e)
            return e

    def read(self, after=0):
        return iter([e for e in self._events if e["seq"] > after])

    def last(self):
        return self._events[-1] if self._events else None

    def close(self):
        pass

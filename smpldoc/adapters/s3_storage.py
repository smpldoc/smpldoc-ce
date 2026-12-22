"""Bucket storage (docs/ARCHITECTURE.md): the journal, originals and bundles in an
S3-compatible bucket, so the container is only a worker. A new container on the same bucket runs
`restore` and carries on.

  journal/<seq, 12 digits>.json         one per event, written create-only: never overwritten
  blob/<company id>/<sha256>            originals and documents, by content
  bundles/<company>/<id>/v/<version>/…  a bundle's files; bundles/<company>/<id>/HEAD names the
                                        current version and is written last, so a reader sees one
                                        whole bundle, old or new
"""
import json
import re
import threading
import uuid
from contextlib import contextmanager

from smpldoc.adapters.aws_creds import CredentialError
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import S3Objects
from smpldoc.domain.bundle import BUNDLE_ID, COMPANY, check_store_names
from smpldoc.domain.errors import StorageDown
from smpldoc.domain.journal import GENESIS, canonical, make_event, utc_now

NAME = re.compile(r"^journal/(\d{12})\.json$")
BLOB_COMPANY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
BLOB_KEY = re.compile(r"^[0-9a-f]{64}$")


class BucketDown(S3Error, StorageDown):
    """The storage bucket cannot be used right now: no answer, no access, or too busy."""


class StorageObjects(S3Objects):
    """The storage bucket. Unlike a plugin's bucket, when it cannot be used nothing can be saved, so that is
    told apart from a refusal of one object (docs/OPERATIONS.md, "Storage that stops taking writes")."""

    def _error(self, status, message):
        down = status in (0, 401, 403, 404, 408, 429) or status >= 500
        return BucketDown(message) if down else super()._error(status, message)

    def _send(self, *args, **kwargs):
        try:
            return super()._send(*args, **kwargs)
        except CredentialError as e:
            raise BucketDown(str(e)) from None


class S3Journal:
    """The journal in a bucket. One writer at a time on a machine (a thread lock, plus the folder lock
    when a lock file is given); across machines, create-only writes mean a second writer fails rather
    than overwriting an event."""

    def __init__(self, objects, clock=None, lock_file=None):
        self.o, self._clock = objects, clock or utc_now
        self._thread_lock, self._depth = threading.RLock(), 0
        self._lockfile = open(lock_file, "a") if lock_file else None
        self._last, self._next_seq = None, 1
        self._refresh()

    def _refresh(self):
        last_key = f"journal/{self._last['seq']:012d}.json" if self._last else None
        newest = None
        for key in self.o.list("journal/", start_after=last_key):
            if NAME.match(key):
                newest = key
        if newest:
            self._last = json.loads(self.o.get(newest))
        self._next_seq = (self._last["seq"] + 1) if self._last else 1

    @contextmanager
    def writing(self):
        with self._thread_lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            if self._lockfile:
                import fcntl
                fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_EX)
            self._depth = 1
            try:
                self._refresh()
                yield self
            finally:
                self._depth = 0
                if self._lockfile:
                    import fcntl
                    fcntl.flock(self._lockfile.fileno(), fcntl.LOCK_UN)

    def append(self, type_, company, actor, data):
        with self.writing():
            seq = self._next_seq
            prev = self._last["hash"] if self._last else GENESIS
            event = make_event(seq, str(uuid.uuid4()), self._clock(), type_, company, actor, data, prev)
            if not self.o.put(f"journal/{seq:012d}.json", canonical(event), create_only=True):
                raise FileExistsError(f"event {seq} already exists in the bucket: another writer is using it")
            self._last, self._next_seq = event, seq + 1
            return event

    def read(self, after=0):
        start = f"journal/{after:012d}.json" if after else None
        for key in self.o.list("journal/", start_after=start):
            if NAME.match(key):
                yield json.loads(self.o.get(key))

    def last(self):
        return self._last

    def close(self):
        if self._lockfile and not self._lockfile.closed:
            self._lockfile.close()


class S3Blob:
    def __init__(self, objects):
        self.o = objects

    def put(self, company_id, data):
        import hashlib
        if not BLOB_COMPANY.match(company_id or ""):
            raise ValueError("bad company id")
        key = hashlib.sha256(data).hexdigest()
        self.o.put(f"blob/{company_id}/{key}", data, create_only=True)  # same content, same key: already stored is fine
        return key

    def get(self, company_id, key):
        if not (BLOB_COMPANY.match(company_id or "") and BLOB_KEY.match(key or "")):
            raise KeyError(key)
        data = self.o.get(f"blob/{company_id}/{key}")
        if data is None:
            raise KeyError(key)
        return data


class S3BundleStore:
    def __init__(self, objects):
        self.o = objects

    def put(self, company, bundle_id, files):
        check_store_names(company, bundle_id, files)  # everything is checked before anything is written
        version = uuid.uuid4().hex
        base = f"bundles/{company}/{bundle_id}"
        for path, data in files.items():
            self.o.put(f"{base}/v/{version}/{path}", data)
        self.o.put(f"{base}/HEAD", json.dumps({"version": version, "paths": sorted(files)}).encode())

    def get(self, company, bundle_id):
        if not (COMPANY.match(company or "") and BUNDLE_ID.match(bundle_id or "")):
            raise KeyError(bundle_id)
        head = self.o.get(f"bundles/{company}/{bundle_id}/HEAD")
        if head is None:
            raise KeyError(bundle_id)
        h = json.loads(head)
        out = {}
        for path in h["paths"]:
            data = self.o.get(f"bundles/{company}/{bundle_id}/v/{h['version']}/{path}")
            if data is None:
                raise KeyError(bundle_id)
            out[path] = data
        return out

    def list_ids(self, company):
        if not COMPANY.match(company or ""):
            return []
        ids = set()
        for key in self.o.list(f"bundles/{company}/"):
            parts = key.split("/")
            if len(parts) == 4 and parts[3] == "HEAD" and BUNDLE_ID.match(parts[2]):
                ids.add(parts[2])
        return sorted(ids)

"""Blob adapter on a local directory (a mounted volume). Keys are sha256 hex, company ids are
checked, so a hostile id or key can never leave the root. A file is flushed to the disk before `put`
answers, and checked against its key whenever it is read, so a power cut never leaves half a document
that passes for a whole one."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

_COMPANY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KEY = re.compile(r"^[0-9a-f]{64}$")


def sync_folder(path):
    """Flush a folder, so the names in it are still there after a power cut."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class FileBlob:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, company_id, key):
        return self.root / company_id / key[:2] / key

    def put(self, company_id, data):
        if not _COMPANY.match(company_id):
            raise ValueError("bad company id")
        key = hashlib.sha256(data).hexdigest()
        path = self._path(company_id, key)
        if not self._whole(path, key):  # new, or damaged and put right
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except BaseException:
                os.unlink(tmp)
                raise
            for folder in (path.parent, path.parent.parent, self.root):
                sync_folder(folder)
        return key

    @staticmethod
    def _whole(path, key):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest() == key
        except FileNotFoundError:
            return False

    def get(self, company_id, key):
        if not (_COMPANY.match(company_id or "") and _KEY.match(key or "")):
            raise KeyError(key)
        try:
            data = self._path(company_id, key).read_bytes()
        except FileNotFoundError:
            raise KeyError(key) from None
        if hashlib.sha256(data).hexdigest() != key:
            raise KeyError(key)  # damaged on the disk: as good as gone
        return data

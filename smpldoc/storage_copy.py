"""`storage-copy --to s3|folder` (docs/RECOVERY.md): copy the journal, documents and bundles from where they
live now (SMPLDOC_STORAGE) to the other kind of storage, so an install can move into a bucket or back out of one.

The two sides keep their own layouts (docs/ARCHITECTURE.md): documents are blobs/<company>/<aa>/<hash> on a
folder and blob/<company>/<hash> in a bucket, and a bundle is a folder on one and a versioned HEAD on the other.
So documents and bundles go through the same adapters the container uses, and each event of the journal is
written as the same canonical bytes the journal itself writes.

Safe by construction:
- refused while the container runs on the data folder, or when the target already holds a journal;
- the source journal is checked first; nothing is written if its hash chain is broken;
- documents and bundles are written before the events that name them, the journal last, event by event,
  create-only, so a copy cut short can be run again and never overwrites an event;
- the target journal is checked again at the end.
The source is never changed. Switching SMPLDOC_STORAGE, `restore` and starting the container stay with the person.
"""
import os
import re
import tempfile
from pathlib import Path

from smpldoc.domain.journal import canonical, verify

FOLDER_EVENT = re.compile(r"^\d{12}\.json$")
COMPANY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
KEY = re.compile(r"^[0-9a-f]{64}$")


class CopyRefused(Exception):
    pass


# -- the two sides ---------------------------------------------------------------------------------------
class FolderSide:
    name = "folder"

    def __init__(self, data_dir):
        from smpldoc.adapters.fs_blob import FileBlob
        from smpldoc.adapters.fs_bundle_store import FileBundleStore
        self.root = Path(data_dir)
        self.blob = FileBlob(self.root / "blobs")
        self.bundles = FileBundleStore(self.root / "bundles")

    def events(self):
        from smpldoc.adapters.fs_journal import read_events
        return read_events(str(self.root))

    def has_journal(self):
        d = self.root / "journal"
        return d.is_dir() and any(FOLDER_EVENT.match(n) for n in os.listdir(d))

    def documents(self):
        """(company, key) for every stored document: blobs/<company>/<aa>/<key>. Links are never followed."""
        base = self.root / "blobs"
        if not base.is_dir():
            return
        for company in sorted(os.listdir(base)):
            cdir = base / company
            if not COMPANY.match(company) or cdir.is_symlink() or not cdir.is_dir():
                continue
            for shard in sorted(os.listdir(cdir)):
                sdir = cdir / shard
                if sdir.is_symlink() or not sdir.is_dir():
                    continue
                for key in sorted(os.listdir(sdir)):
                    if KEY.match(key) and key[:2] == shard and (sdir / key).is_file() and not (sdir / key).is_symlink():
                        yield company, key

    def companies_with_bundles(self):
        base = self.root / "bundles"
        if not base.is_dir():
            return []
        return sorted(p.name for p in base.iterdir() if COMPANY.match(p.name) and p.is_dir() and not p.is_symlink())

    def write_event(self, event):
        """The same bytes and care as FileJournal: a temp file, flushed, linked to its name (never replacing
        one), made read-only, and the folder flushed."""
        d = self.root / "journal"
        d.mkdir(mode=0o700, exist_ok=True)
        final = d / f"{event['seq']:012d}.json"
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(canonical(event))
                f.flush()
                os.fsync(f.fileno())
            os.link(tmp, final)
        finally:
            os.unlink(tmp)
        os.chmod(final, 0o400)
        dirfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)


class BucketSide:
    name = "s3"

    def __init__(self, objects):
        from smpldoc.adapters.s3_storage import S3Blob, S3BundleStore
        self.o = objects
        self.blob, self.bundles = S3Blob(objects), S3BundleStore(objects)

    def events(self):
        from smpldoc.adapters.s3_storage import S3Journal
        return S3Journal(self.o).read()

    def has_journal(self):
        from smpldoc.adapters.s3_storage import NAME
        return any(NAME.match(k) for k in self.o.list("journal/"))

    def documents(self):
        for key in self.o.list("blob/"):
            parts = key.split("/")
            if len(parts) == 3 and COMPANY.match(parts[1]) and KEY.match(parts[2]):
                yield parts[1], parts[2]

    def companies_with_bundles(self):
        return sorted({k.split("/")[1] for k in self.o.list("bundles/") if k.count("/") >= 2 and COMPANY.match(k.split("/")[1])})

    def write_event(self, event):
        if not self.o.put(f"journal/{event['seq']:012d}.json", canonical(event), create_only=True):
            raise CopyRefused(f"event {event['seq']} is already in the bucket: another writer is using it")


# -- the copy ----------------------------------------------------------------------------------------------
def copy(source, target):
    """Copy everything from source to target. Returns (events, documents, bundles)."""
    events = list(source.events())
    if not events:
        raise CopyRefused(f"no journal to copy: the {source.name} storage is empty")
    ok, _good, bad, why = verify(iter(events))
    if not ok:
        raise CopyRefused(f"journal broken at event {bad}: {why}. Nothing was copied.")
    if target.has_journal():
        raise CopyRefused(f"the {target.name} storage already has a journal: copy only into empty storage. Nothing was copied.")

    documents = 0
    for company, key in source.documents():
        try:
            data = source.blob.get(company, key)
        except KeyError:
            raise CopyRefused(f"document {company}/{key} is gone or does not match its own hash: the source is damaged") from None
        if target.blob.put(company, data) != key:
            raise CopyRefused(f"document {company}/{key} does not match its own hash: the source is damaged")
        documents += 1
    bundles = 0
    for company in source.companies_with_bundles():
        for bundle_id in source.bundles.list_ids(company):
            target.bundles.put(company, bundle_id, source.bundles.get(company, bundle_id))
            bundles += 1
    for event in events:  # last, so no event ever names a file that is not there yet
        target.write_event(event)

    ok, good, bad, why = verify(target.events())
    if not ok or good != len(events):
        raise CopyRefused(f"the copy does not check out (event {bad}: {why}); keep using the {source.name} storage")
    return len(events), documents, bundles


def run(args, config, env, objects, running, out, err) -> int:
    """`storage-copy --to s3|folder`. objects() opens the bucket; running() says whether the container holds the folder."""
    if len(args) != 2 or args[0] != "--to" or args[1] not in ("s3", "folder"):
        print("usage: storage-copy --to s3|folder", file=err)
        return 2
    to = args[1]
    if to == config.storage:
        print(f"the data is already in {to} storage (SMPLDOC_STORAGE={config.storage}): name the other one", file=err)
        return 2
    if not (config.storage_bucket and config.storage_region):
        print("set SMPLDOC_STORAGE_BUCKET and SMPLDOC_STORAGE_REGION (and SMPLDOC_STORAGE_ENDPOINT outside AWS) for the bucket",
              file=err)
        return 2
    if running():
        print("the container is running on this data folder: stop the container first, then copy", file=err)
        return 1
    folder, bucket = FolderSide(config.data_dir), BucketSide(objects())
    source, target = (folder, bucket) if to == "s3" else (bucket, folder)
    try:
        events, documents, bundles = copy(source, target)
    except CopyRefused as e:
        print(str(e), file=err)
        return 1
    print(f"copied {events} events, {documents} documents and {bundles} bundle{'' if bundles == 1 else 's'} "
          f"from {source.name} to {target.name}. The {source.name} storage is unchanged.", file=out)
    print(f"next: set SMPLDOC_STORAGE={to}, run restore, then start the container", file=out)
    return 0

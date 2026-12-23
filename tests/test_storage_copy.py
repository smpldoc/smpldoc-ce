"""`storage-copy` (docs/RECOVERY.md, "Between folder storage and a bucket"): move the journal, documents and
bundles from the data folder to a bucket, or back, so an install can change where its data lives. The journal
is copied event by event with its hash chain checked on both sides; documents and bundles go through the same
adapters the container uses, so each side keeps its own layout. Against a local fake S3."""
import fcntl
import io
import os
import tempfile
import unittest
from pathlib import Path

from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.fs_bundle_store import FileBundleStore
from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.s3_storage import S3Blob, S3BundleStore, S3Journal
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.main import main
from tests.fake_s3 import ACCESS, REGION, SECRET, FakeS3
from tests.test_journaled_store import busy_day, dump
from tests.test_s3_storage import objects

BUNDLE = "019ac8f0c4000000000000000000b001"
FILES = {"manifest.json": b"{}", "original/a b.bin": bytes(range(256)), "text.json": b"[]"}
DOCS = [b"an invoice", b"a delivery note", bytes(range(256)) * 4]


class StorageCopy(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3(bucket="store")
        self.addCleanup(self.s3.close)
        self.data = tempfile.mkdtemp()
        self.bucket_env = {"SMPLDOC_STORAGE_BUCKET": "store", "SMPLDOC_STORAGE_REGION": REGION,
                           "SMPLDOC_STORAGE_ENDPOINT": self.s3.url, "SMPLDOC_STORAGE_PREFIX": "smpldoc/",
                           "AWS_ACCESS_KEY_ID": ACCESS, "AWS_SECRET_ACCESS_KEY": SECRET}

    def env(self, storage):
        return {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_STORAGE": storage, **self.bucket_env}

    def run_cli(self, args, storage):
        out, err = io.StringIO(), io.StringIO()
        return main(args, self.env(storage), out=out, err=err), out.getvalue(), err.getvalue()

    def fill_folder(self):
        store = JournaledStore(SqliteStore(":memory:"), FileJournal(self.data))
        self.addCleanup(store.close)
        busy_day(store)
        keys = [FileBlob(os.path.join(self.data, "blobs")).put("acme", d) for d in DOCS]
        FileBundleStore(os.path.join(self.data, "bundles")).put("acme", BUNDLE, FILES)
        return store, keys

    def fill_bucket(self):
        o = objects(self.s3)
        store = JournaledStore(SqliteStore(":memory:"), S3Journal(o))
        busy_day(store)
        keys = [S3Blob(o).put("acme", d) for d in DOCS]
        S3BundleStore(o).put("acme", BUNDLE, FILES)
        return store, keys

    def test_folder_to_bucket_carries_everything_and_the_bucket_restores(self):
        source, keys = self.fill_folder()
        code, out, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 0, err)
        self.assertIn("copied 10 events, 3 documents and 1 bundle", out)
        self.assertIn("SMPLDOC_STORAGE=s3", out)  # says what to do next
        o = objects(self.s3)
        self.assertEqual([S3Blob(o).get("acme", k) for k in keys], DOCS)
        self.assertEqual(S3BundleStore(o).get("acme", BUNDLE), FILES)
        rebuilt = JournaledStore(SqliteStore(":memory:"), S3Journal(o))
        self.assertEqual(dump(rebuilt.view), dump(source.view))
        code, out, err = self.run_cli(["journal-verify"], "s3")
        self.assertEqual(code, 0, err)
        self.assertIn("journal ok: 10 events", out)
        # Every event is the same bytes in the bucket as on the folder.
        for name in sorted(os.listdir(Path(self.data) / "journal")):
            if name.endswith(".json"):
                self.assertEqual(self.s3.objects[f"smpldoc/journal/{name}"], (Path(self.data) / "journal" / name).read_bytes())

    def test_bucket_to_folder_carries_everything_and_the_folder_restores(self):
        source, keys = self.fill_bucket()
        code, out, err = self.run_cli(["storage-copy", "--to", "folder"], "s3")
        self.assertEqual(code, 0, err)
        self.assertIn("copied 10 events, 3 documents and 1 bundle", out)
        self.assertIn("SMPLDOC_STORAGE=folder", out)
        blob = FileBlob(os.path.join(self.data, "blobs"))
        self.assertEqual([blob.get("acme", k) for k in keys], DOCS)
        self.assertEqual(FileBundleStore(os.path.join(self.data, "bundles")).get("acme", BUNDLE), FILES)
        rebuilt = JournaledStore(SqliteStore(":memory:"), FileJournal(self.data))
        self.assertEqual(dump(rebuilt.view), dump(source.view))
        for f in (Path(self.data) / "journal").glob("*.json"):
            self.assertEqual(f.stat().st_mode & 0o777, 0o400, "a copied event is not read-only like a written one")
        code, out, err = self.run_cli(["restore"], "folder")
        self.assertEqual(code, 0, err)
        self.assertIn("restored 10 events", out)

    def test_refuses_a_target_that_already_has_a_journal(self):
        self.fill_folder()
        JournaledStore(SqliteStore(":memory:"), S3Journal(objects(self.s3))).add_company("other", "Other")
        before = dict(self.s3.objects)
        code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 1)
        self.assertIn("already has a journal", err)
        self.assertEqual(self.s3.objects, before, "something was written to a target that was refused")

    def test_refuses_a_folder_that_already_has_a_journal(self):
        self.fill_bucket()
        other = JournaledStore(SqliteStore(":memory:"), FileJournal(self.data))
        self.addCleanup(other.close)
        other.add_company("other", "Other")
        before = {p: p.read_bytes() for p in Path(self.data).rglob("*") if p.is_file()}
        code, _, err = self.run_cli(["storage-copy", "--to", "folder"], "s3")
        self.assertEqual(code, 1)
        self.assertIn("already has a journal", err)
        self.assertEqual({p: p.read_bytes() for p in Path(self.data).rglob("*") if p.is_file()}, before)

    def test_refuses_while_the_container_runs(self):
        self.fill_folder()
        with open(os.path.join(self.data, "run.lock"), "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 1)
        self.assertIn("stop the container", err)
        self.assertEqual(self.s3.objects, {})

    def test_refuses_a_broken_source_journal(self):
        self.fill_folder()
        victim = sorted((Path(self.data) / "journal").glob("*.json"))[0]  # company.added, holds "Acme"
        victim.chmod(0o600)
        raw = victim.read_bytes()
        self.assertIn(b"Acme", raw)
        victim.write_bytes(raw.replace(b"Acme", b"Acmf"))
        code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 1)
        self.assertIn("journal broken at event", err)
        self.assertEqual(self.s3.objects, {})

    def test_refuses_a_damaged_document_and_writes_no_journal(self):
        _, keys = self.fill_folder()
        path = Path(self.data) / "blobs" / "acme" / keys[0][:2] / keys[0]
        path.write_bytes(b"not what was stored")
        code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 1)
        self.assertIn("does not match its own hash", err)
        self.assertFalse(any(k.startswith("smpldoc/journal/") for k in self.s3.objects), "events were written after a refusal")

    def test_stray_and_linked_files_in_the_folder_are_not_copied(self):
        self.fill_folder()
        blobs, outside = Path(self.data) / "blobs", Path(tempfile.mkdtemp())
        (outside / "ab").mkdir()
        (outside / "ab" / ("ab" + "0" * 62)).write_bytes(b"secret from elsewhere")
        (blobs / "linked").symlink_to(outside, target_is_directory=True)  # a linked company folder
        (blobs / "acme" / "zz").symlink_to(outside / "ab", target_is_directory=True)  # a linked shard
        (blobs / "acme" / "notes.txt").write_text("not a shard")
        (blobs / "Bad Name").mkdir()
        (blobs / "acme" / "00").mkdir(exist_ok=True)
        (blobs / "acme" / "00" / "readme").write_text("not a document")
        FileBundleStore(outside).put("elsewhere", BUNDLE, {"manifest.json": b"secret from elsewhere"})
        (Path(self.data) / "bundles" / "linked").symlink_to(outside / "elsewhere", target_is_directory=True)
        (Path(self.data) / "bundles" / "Bad Name").mkdir()
        (Path(self.data) / "bundles" / "notes.txt").write_text("not a company")
        code, out, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 0, err)
        self.assertIn("3 documents and 1 bundle", out)
        self.assertNotIn(b"secret from elsewhere", list(self.s3.objects.values()))

    def test_a_second_writer_in_the_bucket_stops_the_copy(self):
        from smpldoc.storage_copy import BucketSide, CopyRefused
        o = objects(self.s3)
        side = BucketSide(o)
        o.put("journal/000000000001.json", b"{}")
        with self.assertRaises(CopyRefused):
            side.write_event({"seq": 1, "hash": "x"})

    def test_refuses_an_empty_source(self):
        code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 1)
        self.assertIn("no journal to copy", err)

    def test_usage(self):
        for args in (["storage-copy"], ["storage-copy", "--to"], ["storage-copy", "--to", "ftp"], ["storage-copy", "s3"]):
            self.assertEqual(self.run_cli(args, "folder")[0], 2, args)
        code, _, err = self.run_cli(["storage-copy", "--to", "folder"], "folder")
        self.assertEqual(code, 2)
        self.assertIn("already", err)

    def test_needs_the_bucket_settings(self):
        self.fill_folder()
        self.bucket_env = {}
        code, _, err = self.run_cli(["storage-copy", "--to", "s3"], "folder")
        self.assertEqual(code, 2)
        self.assertIn("SMPLDOC_STORAGE_BUCKET", err)


class R2Region(unittest.TestCase):
    """docs/RECOVERY.md, "Move to another cloud": R2's region is "auto", and requests must be signed for it."""

    def test_a_copy_into_a_bucket_whose_region_is_auto(self):
        r2 = FakeS3(bucket="store", region="auto")
        self.addCleanup(r2.close)
        data = tempfile.mkdtemp()
        store = JournaledStore(SqliteStore(":memory:"), FileJournal(data))
        self.addCleanup(store.close)
        busy_day(store)
        env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_STORAGE_BUCKET": "store", "SMPLDOC_STORAGE_REGION": "auto",
               "SMPLDOC_STORAGE_ENDPOINT": r2.url, "AWS_ACCESS_KEY_ID": ACCESS, "AWS_SECRET_ACCESS_KEY": SECRET}
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["storage-copy", "--to", "s3"], env, out=out, err=err), 0, err.getvalue())
        self.assertEqual(main(["journal-verify"], {**env, "SMPLDOC_STORAGE": "s3"}, out=out, err=err), 0, err.getvalue())
        self.assertIn("journal ok: 10 events", out.getvalue())
        self.assertTrue(all("/auto/s3/aws4_request" in auth for _, _, auth in r2.requests), "a request was not signed for auto")


if __name__ == "__main__":
    unittest.main()

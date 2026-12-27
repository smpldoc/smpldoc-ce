"""Bucket storage (docs/ARCHITECTURE.md, "Where it is stored"): the journal, originals and bundles in an
S3-compatible bucket, so the container is only a worker. The same contract tests as the folder adapters,
against a local fake S3."""
import io
import os
import tempfile
import unittest

from smpldoc.adapters.aws_creds import Credentials
from smpldoc.adapters.s3_objects import S3Error, S3Objects
from smpldoc.adapters.s3_storage import S3Blob, S3BundleStore, S3Journal
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.journal import verify
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.main import main
from tests.contracts import BlobContract, BundleStoreContract, JournalContract
from tests.fake_s3 import ACCESS, REGION, SECRET, FakeS3
from tests.test_journaled_store import busy_day, dump


class StaticCreds:
    def get(self):
        return Credentials(ACCESS, SECRET, None)


def objects(s3, prefix="smpldoc/", page=1000):
    return S3Objects("store", REGION, StaticCreds(), endpoint=s3.url, prefix=prefix, page=page)


class FakeS3Case(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3(bucket="store")
        self.addCleanup(self.s3.close)


class ObjectClient(FakeS3Case):
    def test_put_get_and_missing(self):
        o = objects(self.s3)
        o.put("a/b.json", b"\x00{}\xff")
        self.assertEqual(o.get("a/b.json"), b"\x00{}\xff")
        self.assertIn("smpldoc/a/b.json", self.s3.objects)
        self.assertIsNone(o.get("a/nope"))

    def test_create_only_never_overwrites(self):
        o = objects(self.s3)
        self.assertTrue(o.put("x", b"first", create_only=True))
        self.assertFalse(o.put("x", b"second", create_only=True))
        self.assertEqual(o.get("x"), b"first")

    def test_listing_follows_pages_and_starts_after_a_key(self):
        o = objects(self.s3, page=2)
        for i in range(5):
            o.put(f"j/{i:03d}", b"")
        self.assertEqual(list(o.list("j/")), [f"j/{i:03d}" for i in range(5)])
        self.assertEqual(list(o.list("j/", start_after="j/001")), ["j/002", "j/003", "j/004"])

    def test_an_object_cut_off_on_the_way_is_never_taken_for_a_whole_one(self):
        o = objects(self.s3)
        o.put("a", b"a whole document")
        self.s3.cut = True
        with self.assertRaises(S3Error):
            o.get("a")

    def test_keys_cannot_escape_the_prefix(self):
        o = objects(self.s3)
        for bad in ("../x", "a/../../x", "/abs", "", "a//b"):
            with self.assertRaises(ValueError, msg=bad):
                o.put(bad, b"")


class S3JournalContract(JournalContract, unittest.TestCase):
    def make_journal(self):
        self.s3 = FakeS3(bucket="store")
        self.addCleanup(self.s3.close)
        return S3Journal(objects(self.s3, page=2))


class S3BlobContract(BlobContract, unittest.TestCase):
    def make_blob(self):
        self.s3 = FakeS3(bucket="store")
        self.addCleanup(self.s3.close)
        return S3Blob(objects(self.s3))


class S3BundleStoreContract(BundleStoreContract, unittest.TestCase):
    def make_bundles(self):
        self.s3 = FakeS3(bucket="store")
        self.addCleanup(self.s3.close)
        return S3BundleStore(objects(self.s3))


class TheContainerIsOnlyAWorker(FakeS3Case):
    def test_two_writers_on_one_bucket_never_overwrite_an_event(self):
        a, b = S3Journal(objects(self.s3)), S3Journal(objects(self.s3))
        a.append("job.event", "c1", "runner", {"n": 1})
        b._refresh = lambda: None  # b has not seen a's event
        with self.assertRaises(FileExistsError):
            b.append("job.event", "c1", "runner", {"n": 2})
        self.assertEqual(verify(a.read())[:2], (True, 1))

    def test_a_new_container_on_the_same_bucket_rebuilds_everything(self):
        first = JournaledStore(SqliteStore(":memory:"), S3Journal(objects(self.s3)))
        busy_day(first)
        fresh = JournaledStore(SqliteStore(":memory:"), S3Journal(objects(self.s3)))  # empty disk, same bucket
        self.assertEqual(dump(fresh.view), dump(first.view))

    def test_restore_and_verify_read_the_bucket(self):
        env = {"SMPLDOC_DATA_DIR": tempfile.mkdtemp(), "SMPLDOC_STORAGE": "s3", "SMPLDOC_STORAGE_BUCKET": "store",
               "SMPLDOC_STORAGE_REGION": REGION, "SMPLDOC_STORAGE_ENDPOINT": self.s3.url, "SMPLDOC_STORAGE_PREFIX": "smpldoc/",
               "AWS_ACCESS_KEY_ID": ACCESS, "AWS_SECRET_ACCESS_KEY": SECRET}
        busy_day(JournaledStore(SqliteStore(":memory:"), S3Journal(objects(self.s3))))
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["journal-verify"], env, out=out, err=err), 0, err.getvalue())
        self.assertIn("journal ok: 10 events", out.getvalue())
        self.assertEqual(main(["restore"], env, out=out, err=err), 0, err.getvalue())
        self.assertIn("restored 10 events", out.getvalue())
        self.assertTrue(os.path.exists(os.path.join(env["SMPLDOC_DATA_DIR"], "smpldoc.db")))
        self.assertFalse(os.path.exists(os.path.join(env["SMPLDOC_DATA_DIR"], "journal")))  # nothing written locally

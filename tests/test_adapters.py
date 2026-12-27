import os
import tempfile
import unittest
from pathlib import Path
from stat import S_ISDIR
from unittest import mock

from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.fs_bundle_store import FileBundleStore
from smpldoc.adapters.memory import MemoryBlob, MemoryBundleStore, MemoryMailIn
from smpldoc.adapters.plain_text import PlainTextExtractor
from tests.contracts import BlobContract, BundleStoreContract, ExtractorContract, MailInContract, RAW, StoreContract, journaled


class synced:
    """The order of what reaches the disk: "file" and each folder (its inode) as they are flushed, "named" when a file or a folder
    gets its final name."""

    def __enter__(self):
        log, fsync, replace, rename = [], os.fsync, os.replace, os.rename

        def flush(fd):
            stat = os.fstat(fd)
            log.append(stat.st_ino if S_ISDIR(stat.st_mode) else "file")
            fsync(fd)

        def name(to):
            return lambda *a: (to(*a), log.append("named"))[0]
        self.patches = [mock.patch("os.fsync", flush), mock.patch("os.replace", name(replace)), mock.patch("os.rename", name(rename))]
        for p in self.patches:
            p.start()
        return log

    def __exit__(self, *_exc):
        for p in self.patches:
            p.stop()


class SqliteStoreTest(StoreContract, unittest.TestCase):
    def make_store(self):
        return journaled()


class SqliteStoreOnDiskTest(StoreContract, unittest.TestCase):
    def make_store(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        return journaled(str(Path(self._d.name) / "smpldoc.db"), data_dir=self._d.name)


class MemoryBlobTest(BlobContract, unittest.TestCase):
    def make_blob(self):
        return MemoryBlob()


class FileBlobTest(BlobContract, unittest.TestCase):
    def make_blob(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        return FileBlob(self._d.name)

    def test_bad_company_id_is_refused(self):
        for bad in ("../x", "a/b", "", "x" * 65):
            with self.assertRaises(ValueError, msg=bad):
                self.blob.put(bad, RAW)

    def on_disk(self, key):
        return Path(self._d.name, "acme", key[:2], key)

    def test_a_file_is_on_the_disk_before_put_answers(self):
        """A power cut right after put must find the whole file: the bytes are flushed before the file gets its name, and
        every folder that got a new name in it is flushed after."""
        with synced() as log:
            key = self.blob.put("acme", RAW)
        root = Path(self._d.name).resolve()
        self.assertEqual(log, ["file", "named", *(p.stat().st_ino for p in (root / "acme" / key[:2], root / "acme", root))])

    def test_a_damaged_file_is_never_handed_out_and_is_put_right_by_the_next_put(self):
        key = self.blob.put("acme", RAW)
        for damage in (b"", RAW[:-1], b"x" * len(RAW)):
            self.on_disk(key).write_bytes(damage)
            with self.assertRaises(KeyError, msg=damage):
                self.blob.get("acme", key)
            self.assertEqual(self.blob.put("acme", RAW), key)
            self.assertEqual(self.blob.get("acme", key), RAW)

    def test_a_failed_write_leaves_no_file_behind(self):
        with mock.patch("os.fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.blob.put("acme", RAW)
        self.assertEqual([p for p in Path(self._d.name).rglob("*") if p.is_file()], [])


class PlainTextExtractorTest(ExtractorContract, unittest.TestCase):
    def make_extractor(self):
        return PlainTextExtractor()

    def test_key_value_lines(self):
        got = self.extractor.extract("a.txt", "text/plain", b"Invoice No: 42\nTotal: 9.50\nno colon here\n: empty key\n")
        self.assertEqual(got, [("invoice_no", "42"), ("total", "9.50")])

    def test_only_text_types_are_read(self):
        self.assertEqual(self.extractor.extract("a.pdf", "application/pdf", b"Total: 1"), [])

    def test_limits(self):
        many = "".join(f"k{i}: v\n" for i in range(500)).encode()
        self.assertEqual(len(self.extractor.extract("a.txt", "text/plain", many)), 100)
        self.assertEqual(self.extractor.extract("a.txt", "text/plain", b"k: " + b"v" * 1000), [])


class MemoryMailInTest(MailInContract, unittest.TestCase):
    def setUp(self):
        self.mail = MemoryMailIn()

    def deliver(self, raw=RAW, sender="s@x.test", recipient="acme@in.test", verdict="pass"):
        self.mail.deliver(raw, sender, recipient, verdict)
        return raw


if __name__ == "__main__":
    unittest.main()


class MemoryBundleStoreTest(BundleStoreContract, unittest.TestCase):
    def make_bundles(self):
        return MemoryBundleStore()


class FileBundleStoreTest(BundleStoreContract, unittest.TestCase):
    def make_bundles(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        return FileBundleStore(self.tmp.name)

    def test_the_layout_on_disk_is_company_then_bundle_then_the_same_paths(self):
        self.bundles.put("acme", self.ID, self.FILES)
        self.assertEqual((Path(self.tmp.name) / "acme" / self.ID / "original" / "a.txt").read_bytes(), b"hello")

    def test_no_temporary_folders_are_left_behind(self):
        self.bundles.put("acme", self.ID, self.FILES)
        self.bundles.put("acme", self.ID, {"manifest.json": b"{}"})
        self.assertEqual([p.name for p in (Path(self.tmp.name) / "acme").iterdir()], [self.ID])

    def test_a_bundle_is_on_the_disk_before_put_answers(self):
        with synced() as log:
            self.bundles.put("acme", self.ID, self.FILES)
        at = log.index("named")
        folder = Path(self.tmp.name, "acme", self.ID)
        self.assertEqual(log[:at].count("file"), len(self.FILES))
        self.assertLessEqual({folder.stat().st_ino, (folder / "original").stat().st_ino}, set(log[:at]))
        self.assertEqual(log[at + 1:], [folder.parent.stat().st_ino, folder.parent.parent.stat().st_ino])

    def test_stray_temporary_folders_are_not_listed_as_bundles(self):
        (Path(self.tmp.name) / "acme" / ".tmp-x").mkdir(parents=True)
        self.bundles.put("acme", self.ID, self.FILES)
        self.assertEqual(self.bundles.list_ids("acme"), [self.ID])

    def test_a_link_inside_a_stored_bundle_is_refused_on_read(self):
        self.bundles.put("acme", self.ID, self.FILES)
        (Path(self.tmp.name) / "acme" / self.ID / "link").symlink_to("/etc/hostname")
        with self.assertRaises(KeyError):
            self.bundles.get("acme", self.ID)

    def test_folders_it_creates_are_private_to_the_service(self):
        root = Path(self.tmp.name) / "bundles"
        FileBundleStore(root).put("acme", self.ID, self.FILES)
        for folder in (root, root / "acme", root / "acme" / self.ID, root / "acme" / self.ID / "original"):
            self.assertEqual(folder.stat().st_mode & 0o077, 0, folder)

"""The journal (docs/ARCHITECTURE.md): the hash chain, and the folder adapter's guarantees."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.memory import MemoryJournal
from smpldoc.domain.journal import GENESIS, canonical, event_hash, make_event, verify
from tests.contracts import JournalContract

AT = "2026-11-30T14:02:11.384Z"


def chain(n):
    events, prev = [], GENESIS
    for i in range(1, n + 1):
        e = make_event(i, f"00000000-0000-4000-8000-{i:012d}", AT, "job.event", "c1", "runner", {"i": i}, prev)
        events.append(e)
        prev = e["hash"]
    return events


class HashChain(unittest.TestCase):
    def test_the_hash_covers_everything_but_itself_and_is_stable(self):
        e = chain(1)[0]
        body = {k: v for k, v in e.items() if k != "hash"}
        self.assertEqual(e["hash"], event_hash(body))
        self.assertEqual(canonical({"b": 1, "a": "\u00e9"}), '{"a":"\u00e9","b":1}'.encode())

    def test_a_good_chain_verifies(self):
        self.assertEqual(verify(chain(4)), (True, 4, None, ""))
        self.assertEqual(verify([]), (True, 0, None, ""))

    def test_an_edited_event_is_caught(self):
        events = chain(4)
        events[2] = {**events[2], "data": {"i": 99}}
        ok, n, bad, why = verify(events)
        self.assertEqual((ok, bad), (False, 3))
        self.assertIn("hash", why)

    def test_a_rehashed_edit_breaks_the_next_link(self):
        events = chain(4)
        body = {k: v for k, v in events[1].items() if k != "hash"} | {"data": {"i": 99}}
        events[1] = body | {"hash": event_hash(body)}
        self.assertEqual(verify(events)[:3], (False, 2, 3))

    def test_a_missing_or_reordered_event_is_caught(self):
        events = chain(4)
        self.assertEqual(verify(events[:1] + events[2:])[2], 3)
        self.assertEqual(verify([events[1], events[0]] + events[2:])[2], 2)

    def test_canonical_json_refuses_nan(self):
        with self.assertRaises(ValueError):
            canonical({"x": float("inf")})


class MemoryJournalContract(JournalContract, unittest.TestCase):
    def make_journal(self):
        return MemoryJournal()


class FileJournalContract(JournalContract, unittest.TestCase):
    def make_journal(self):
        self.dir = tempfile.mkdtemp()
        return FileJournal(self.dir)


class FileJournalGuarantees(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_it_survives_a_restart_and_carries_on_numbering(self):
        j = FileJournal(self.dir)
        j.append("job.event", "c1", "runner", {"i": 1})
        j.close()
        j2 = FileJournal(self.dir)
        self.addCleanup(j2.close)
        e = j2.append("job.event", "c1", "runner", {"i": 2})
        self.assertEqual(e["seq"], 2)
        self.assertEqual(verify(j2.read())[:2], (True, 2))

    def test_one_file_per_event_named_by_sequence(self):
        j = FileJournal(self.dir)
        self.addCleanup(j.close)
        j.append("job.event", "c1", "runner", {})
        names = sorted(p.name for p in (Path(self.dir) / "journal").iterdir())
        self.assertEqual(names, ["000000000001.json"])
        self.assertEqual(json.loads((Path(self.dir) / "journal" / names[0]).read_text())["seq"], 1)

    def test_two_writers_on_one_folder_take_turns_without_gaps(self):
        a, b = FileJournal(self.dir), FileJournal(self.dir)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        for j in (a, b, a, b):
            j.append("job.event", "c1", "runner", {})
        self.assertEqual([e["seq"] for e in a.read()], [1, 2, 3, 4])
        self.assertEqual(verify(b.read())[:2], (True, 4))

    def test_an_existing_event_file_is_never_overwritten(self):
        j = FileJournal(self.dir)
        j.append("job.event", "c1", "runner", {"i": 1})
        j.close()
        first = (Path(self.dir) / "journal" / "000000000001.json").read_bytes()
        j2 = FileJournal(self.dir)
        self.addCleanup(j2.close)
        j2._refresh = lambda: None  # simulate a writer that lost count
        j2._next_seq = 1
        with self.assertRaises(FileExistsError):
            j2.append("job.event", "c1", "runner", {"i": "other"})
        self.assertEqual((Path(self.dir) / "journal" / "000000000001.json").read_bytes(), first)

    def test_a_half_written_temp_file_from_a_crash_is_ignored(self):
        j = FileJournal(self.dir)
        j.append("job.event", "c1", "runner", {})
        j.close()
        (Path(self.dir) / "journal" / ".tmp-crash").write_text("{half")
        j2 = FileJournal(self.dir)
        self.addCleanup(j2.close)
        self.assertEqual([e["seq"] for e in j2.read()], [1])

    def test_editing_a_file_on_disk_is_caught_by_verify(self):
        j = FileJournal(self.dir)
        for i in range(3):
            j.append("job.event", "c1", "runner", {"i": i})
        path = Path(self.dir) / "journal" / "000000000002.json"
        e = json.loads(path.read_text())
        e["data"] = {"i": 42}
        os.chmod(path, 0o600)
        path.write_text(json.dumps(e))
        self.assertEqual(verify(j.read())[:3], (False, 1, 2))
        j.close()


class VerifyCommand(unittest.TestCase):
    """python -m smpldoc journal-verify: 0 and a count when intact, 1 and the first bad event when not."""

    def run_cmd(self, data_dir):
        import io
        from smpldoc.main import main
        out, err = io.StringIO(), io.StringIO()
        code = main(["journal-verify"], {"SMPLDOC_DATA_DIR": data_dir}, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_an_intact_journal_passes(self):
        d = tempfile.mkdtemp()
        j = FileJournal(d)
        for i in range(3):
            j.append("job.event", "c1", "runner", {"i": i})
        j.close()
        code, out, _ = self.run_cmd(d)
        self.assertEqual(code, 0)
        self.assertIn("journal ok: 3 events", out)

    def test_a_tampered_journal_fails_and_names_the_event(self):
        d = tempfile.mkdtemp()
        j = FileJournal(d)
        for i in range(3):
            j.append("job.event", "c1", "runner", {"i": i})
        j.close()
        path = Path(d) / "journal" / "000000000003.json"
        os.chmod(path, 0o600)
        path.write_text(path.read_text().replace('"i":2', '"i":7'))
        code, _, err = self.run_cmd(d)
        self.assertEqual(code, 1)
        self.assertIn("event 3", err)

    def test_no_journal_yet_is_fine(self):
        code, out, _ = self.run_cmd(tempfile.mkdtemp())
        self.assertEqual(code, 0)
        self.assertIn("journal ok: 0 events", out)

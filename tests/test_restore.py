"""Step 5 of docs/DURABILITY.md: rebuild, look back, and put a job back, always by adding events."""
import fcntl
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.memory import MemoryJournal
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.journal import verify
from smpldoc.domain.journaled_store import JournaledStore, replay_into
from smpldoc.main import main
from tests.contracts import journaled
from tests.test_journaled_store import busy_day, dump


def seq_of(journal, type_, nth=1):
    return [e["seq"] for e in journal.read() if e["type"] == type_][nth - 1]


class LookBack(unittest.TestCase):
    def test_replay_to_a_point_shows_the_state_as_it_was_then(self):
        store = journaled()
        acme, job = busy_day(store)
        before_values = seq_of(store.journal, "job.completed") - 1
        then = SqliteStore(":memory:")
        replay_into(then, store.journal.read(), to=before_values)
        self.assertEqual(then.get_job(acme.id, job.id).status, "extracting")
        self.assertEqual(then.list_field_values(acme.id, job.id), [])
        self.assertEqual(then.applied(), before_values)
        self.assertEqual(store.get_job(acme.id, job.id).status, "done")  # now is untouched


class PutAJobBack(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.acme, self.job = busy_day(self.store)

    def test_rewind_appends_an_event_that_restores_the_job_as_it_was(self):
        held_at = seq_of(self.store.journal, "job.completed")
        before = self.store.journal.last()["seq"]
        self.assertTrue(self.store.rewind_job(self.acme.id, self.job.id, held_at))
        last = self.store.journal.last()
        self.assertEqual((last["seq"], last["type"]), (before + 1, "job.restored"))
        self.assertEqual(last["data"]["args"]["to_seq"], held_at)
        job = self.store.get_job(self.acme.id, self.job.id)
        self.assertEqual((job.status, job.rule_conflict, job.forward_target), ("held", ("r1",), ""))
        self.assertEqual([v.value for v in self.store.list_field_values(self.acme.id, self.job.id)], ["4471"])
        self.assertEqual(verify(self.store.journal.read())[:2], (True, last["seq"]))

    def test_nothing_is_deleted_and_a_replay_still_ends_in_the_same_place(self):
        self.store.rewind_job(self.acme.id, self.job.id, seq_of(self.store.journal, "job.completed"))
        again = JournaledStore(SqliteStore(":memory:"), self.store.journal, scratch=lambda: SqliteStore(":memory:"))
        self.assertEqual(dump(again.view), dump(self.store.view))
        self.assertIn("job.delivery_settled", [e["type"] for e in self.store.journal.read()])

    def test_rewinding_to_before_the_job_existed_is_refused_and_writes_nothing(self):
        before = self.store.journal.last()["seq"]
        with self.assertRaises(ValueError):
            self.store.rewind_job(self.acme.id, self.job.id, 1)
        with self.assertRaises(ValueError):
            self.store.rewind_job(self.acme.id, self.job.id, before + 5)
        self.assertEqual(self.store.journal.last()["seq"], before)


class Commands(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        self.db = os.path.join(self.data, "smpldoc.db")
        store = journaled(self.db, data_dir=self.data)
        self.acme, self.job = busy_day(store)
        self.state = dump(store.view)
        store.close()

    def run_cmd(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), self.env, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_restore_rebuilds_a_lost_database_from_the_journal(self):
        os.remove(self.db)
        code, out, _ = self.run_cmd("restore")
        self.assertEqual(code, 0)
        self.assertIn("restored 10 events", out)
        self.assertEqual(dump(SqliteStore(self.db)), self.state)

    def test_restore_keeps_the_old_database_aside(self):
        code, out, _ = self.run_cmd("restore")
        self.assertEqual(code, 0)
        aside = [p for p in os.listdir(self.data) if p.startswith("smpldoc.db.before-restore-")]
        self.assertEqual(len(aside), 1)
        self.assertEqual(dump(SqliteStore(self.db)), self.state)

    def test_restore_refuses_a_broken_journal_and_touches_nothing(self):
        path = Path(self.data) / "journal" / "000000000003.json"
        os.chmod(path, 0o600)
        path.write_text(path.read_text().replace('"ingest"', '"forged"'))
        code, _, err = self.run_cmd("restore")
        self.assertEqual(code, 1)
        self.assertIn("event 3", err)
        self.assertTrue(os.path.exists(self.db))
        self.assertFalse([p for p in os.listdir(self.data) if "before-restore" in p])

    def test_restore_refuses_while_the_container_is_running(self):
        with open(os.path.join(self.data, "run.lock"), "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, _, err = self.run_cmd("restore")
        self.assertEqual(code, 1)
        self.assertIn("stop the container", err)

    def test_replay_writes_the_state_at_a_point_to_a_separate_file(self):
        out_db = os.path.join(tempfile.mkdtemp(), "then.db")
        code, out, _ = self.run_cmd("replay", "--to", "4", out_db)
        self.assertEqual(code, 0)
        self.assertIn("event 4", out)
        then = sqlite3.connect(out_db)
        self.assertEqual(then.execute("SELECT status FROM job").fetchone()[0], "extracting")
        self.assertEqual(self.run_cmd("replay", "--to", "4", out_db)[0], 1)  # never overwrites a file
        self.assertEqual(self.run_cmd("replay", "--to", "x", out_db + "2")[0], 2)

    def test_job_rewind_command(self):
        code, out, _ = self.run_cmd("job-rewind", "acme", self.job.id, "5")
        self.assertEqual(code, 0)
        self.assertIn("as it was at event 5", out)
        self.assertIn("held", out)
        self.assertEqual(self.run_cmd("job-rewind", "acme", self.job.id, "1")[0], 1)

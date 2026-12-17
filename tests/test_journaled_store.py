"""The journaled store (docs/ARCHITECTURE.md, "The journal"): nothing changes except through the
journal, and the database is a view that can be rebuilt from it exactly."""
import os
import tempfile
import unittest

from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.memory import MemoryJournal
from smpldoc.adapters.sqlite_store import SqliteStore, WriteOutsideJournal
from smpldoc.domain.journal import verify
from smpldoc.domain.journaled_store import JournaledStore, NotJournaled
from smpldoc.domain.models import Condition, NewDocument, NewValue

TABLES = ("company", "job", "document", "field_value", "event", "rule", "forward_target", "webhook")


def dump(view):
    return {t: view.db.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in TABLES}


def busy_day(store):
    """A bit of everything the product does, so a replay has something to prove."""
    acme = store.add_company("acme", "Acme")
    doc = NewDocument("invoice.txt", "text/plain", "k" * 64, 12)
    job, _ = store.create_job(acme.id, "mid:1", "a@b.test", "Invoice", "r" * 64, "received", [doc])
    store.add_event(acme.id, job.id, "ingest", "ok")
    store.move_job(acme.id, job.id, ["received"], "extracting")
    d = store.list_documents(acme.id, job.id)[0]
    store.complete_job(acme.id, job.id, [NewValue(d.id, "Invoice", "4471")], "held", conflict=("r1",))
    store.add_target(acme.id, "ap", "ap@acme.test")
    rule = store.add_rule(acme.id, "invoices", "forward", "ap", [Condition("subject", "(?i)invoice")])
    store.set_rule_enabled(acme.id, rule.id, False)
    store.move_job(acme.id, job.id, ["held"], "ready", forward_target="ap")
    store.settle_delivery(acme.id, job.id, True)
    return acme, job


class EveryWriteIsAnEvent(unittest.TestCase):
    def setUp(self):
        self.journal = MemoryJournal()
        self.store = JournaledStore(SqliteStore(":memory:"), self.journal, actor="runner")

    def types(self):
        return [e["type"] for e in self.journal.read()]

    def test_each_change_appends_exactly_one_event_before_it_is_visible(self):
        acme = self.store.add_company("acme", "Acme")
        self.assertEqual(self.types(), ["company.added"])
        e = self.journal.last()
        self.assertEqual((e["company"], e["actor"]), (acme.id, "runner"))
        self.assertEqual(self.store.view.applied(), e["seq"])

    def test_the_whole_product_writes_through_the_journal(self):
        busy_day(self.store)
        self.assertEqual(self.types(), ["company.added", "job.created", "job.step", "job.moved", "job.completed",
                                        "target.added", "rule.added", "rule.enabled_set", "job.moved", "job.delivery_settled"])
        self.assertEqual(verify(self.journal.read())[:2], (True, 10))

    def test_webhooks_and_sends_are_events_too(self):
        acme, job = busy_day(self.store)
        before = len(self.types())
        self.store.add_hook(acme.id, "approvals", "https://hooks.acme.test/in", keep=["status"])
        self.store.move_job(acme.id, job.id, ["done"], "ready", send_hook="approvals")
        self.store.wait_send(acme.id, job.id, "https://hooks.acme.test/s/1", 1700086400)
        self.store.settle_send(acme.id, job.id, True, [NewValue("", "approvals.status", "approved")])
        self.store.delete_hook(acme.id, "approvals")
        self.assertEqual(self.types()[before:], ["hook.added", "job.moved", "job.send_waiting", "job.send_settled", "hook.deleted"])

    def test_a_refused_or_repeated_change_writes_no_event(self):
        acme, job = busy_day(self.store)
        before = len(self.types())
        self.assertFalse(self.store.move_job(acme.id, job.id, ["held"], "closed"))  # job is done, not held
        self.assertFalse(self.store.create_job(acme.id, "mid:1", "a@b.test", "Again", "r" * 64, "received", [])[1])
        self.assertFalse(self.store.delete_target(acme.id, "nope"))
        self.assertEqual(len(self.types()), before)

    def test_a_failed_change_writes_no_event_and_changes_nothing(self):
        self.store.add_company("acme", "Acme")
        with self.assertRaises(ValueError):
            self.store.add_company("acme", "Again")
        with self.assertRaises(ValueError):
            self.store.add_target(self.store.find_company_by_slug("acme").id, "Bad Name", "x@y.test")
        self.assertEqual(self.types(), ["company.added"])

    def test_writing_to_the_database_directly_is_refused(self):
        raw = SqliteStore(":memory:")
        for call in (lambda: raw.add_company("acme", "Acme"), lambda: raw.set_status("c", "j", "closed"),
                     lambda: raw.add_event("c", "j", "ingest", "ok")):
            with self.assertRaises(WriteOutsideJournal):
                call()


class TheDatabaseIsAView(unittest.TestCase):
    def test_replaying_the_journal_rebuilds_exactly_the_same_database(self):
        journal = MemoryJournal()
        first = JournaledStore(SqliteStore(":memory:"), journal)
        acme, job = busy_day(first)
        first.add_hook(acme.id, "approvals", "https://hooks.acme.test/in", keep=["status"], wait="1m")
        first.move_job(acme.id, job.id, ["done"], "ready", send_hook="approvals")
        first.wait_send(acme.id, job.id, "https://hooks.acme.test/s/1", 1700086400)
        first.settle_send(acme.id, job.id, True, [NewValue("", "approvals.status", "approved")])
        rebuilt = JournaledStore(SqliteStore(":memory:"), journal)  # empty view: catches up from the journal
        self.assertEqual(dump(rebuilt.view), dump(first.view))
        self.assertEqual(rebuilt.view.applied(), journal.last()["seq"])

    def test_a_crash_between_journal_and_commit_is_repaired_on_the_next_open(self):
        d = tempfile.mkdtemp()
        db = os.path.join(d, "smpldoc.db")
        journal = FileJournal(d)
        store = JournaledStore(SqliteStore(db), journal)
        self.addCleanup(store.view.close)
        acme = store.add_company("acme", "Acme")
        real_commit = store.view.commit

        def crash(seq):  # the event is durable, then the process dies before the database commits
            raise RuntimeError("power cut")
        store.view.commit = crash
        with self.assertRaises(RuntimeError):
            store.add_target(acme.id, "ap", "ap@acme.test")
        store.view.commit = real_commit
        self.assertIsNone(SqliteStore(db).get_target(acme.id, "ap"))
        journal.close()
        again = JournaledStore(SqliteStore(db), FileJournal(d))
        self.addCleanup(again.close)
        self.assertEqual(again.get_target(acme.id, "ap").address, "ap@acme.test")
        self.assertEqual(again.view.applied(), 2)

    def test_two_processes_on_one_data_folder_share_one_gap_free_journal(self):
        d = tempfile.mkdtemp()
        db = os.path.join(d, "smpldoc.db")
        runner = JournaledStore(SqliteStore(db), FileJournal(d), actor="runner")
        cli = JournaledStore(SqliteStore(db), FileJournal(d), actor="cli")
        self.addCleanup(runner.close)
        self.addCleanup(cli.close)
        acme = cli.add_company("acme", "Acme")
        job, _ = runner.create_job(acme.id, "mid:1", "a@b.test", "Hi", "r" * 64, "received", [])
        cli.add_target(acme.id, "ap", "ap@acme.test")
        runner.add_event(acme.id, job.id, "ingest", "ok")
        events = list(runner.journal.read())
        self.assertEqual([e["seq"] for e in events], [1, 2, 3, 4])
        self.assertEqual([e["actor"] for e in events], ["cli", "runner", "cli", "runner"])
        self.assertEqual(verify(events)[:2], (True, 4))
        self.assertEqual(runner.get_target(acme.id, "ap").address, "ap@acme.test")

    def test_a_database_with_data_but_no_journal_is_refused(self):
        d = tempfile.mkdtemp()
        db = os.path.join(d, "smpldoc.db")
        view = SqliteStore(db)
        view.db.execute("INSERT INTO company VALUES ('c1', 'acme', 'Acme')")  # written before journaling existed
        journal = FileJournal(d)
        self.addCleanup(journal.close)
        with self.assertRaises(NotJournaled):
            JournaledStore(SqliteStore(db), journal)


class NoOtherWayIn(unittest.TestCase):
    """A future change cannot quietly add a write that skips the journal."""

    def test_every_guarded_write_has_an_event_type_and_every_event_type_is_guarded(self):
        import inspect
        from smpldoc.domain.journaled_store import WRITES
        guarded = {n for n, f in inspect.getmembers(SqliteStore, inspect.isfunction) if getattr(f, "__wrapped_journal__", False)}
        self.assertEqual(guarded, set(WRITES))
        for name in WRITES:
            self.assertTrue(callable(getattr(JournaledStore, name)), name)

    def test_nothing_outside_the_store_touches_its_database_handle(self):
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "smpldoc"
        for path in root.rglob("*.py"):
            if path.name == "sqlite_store.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute) and node.attr == "db":
                    self.fail(f"{path.relative_to(root)} reaches into a store's database: go through the journal")

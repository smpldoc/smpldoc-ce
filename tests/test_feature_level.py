"""Event versions and the feature level (docs/UPGRADES.md). A newer image keeps writing what the older
one reads until the operator raises the feature level, so rolling back is safe until then. An image
that meets a journal it cannot read stops at start with SD-STORE-105, instead of guessing."""
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from smpldoc.adapters.memory import MemoryJournal
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain import levels
from smpldoc.domain.codes import CODES
from smpldoc.domain.journaled_store import WRITES, JournaledStore, replay_into
from smpldoc.domain.levels import FeatureLevelTooLow, JournalTooNew
from smpldoc.main import main
from tests.contracts import journaled
from tests.test_journaled_store import busy_day, dump


NEWER = levels.MAX_LEVEL + 1  # what a newer release would read up to


def store_on(journal):
    return JournaledStore(SqliteStore(":memory:"), journal, scratch=lambda: SqliteStore(":memory:"))


class EventVersions(unittest.TestCase):
    def test_every_write_has_a_version_and_every_event_says_its_version(self):
        self.assertEqual(set(levels.VERSIONS), set(WRITES))
        store = journaled()
        self.addCleanup(store.close)
        busy_day(store)
        events = list(store.journal.read())
        self.assertTrue(events)
        for e in events:
            self.assertEqual(e["data"]["v"], 1, e["type"])

    def test_events_written_before_versions_existed_are_read_as_version_1(self):
        store = journaled()
        self.addCleanup(store.close)
        busy_day(store)
        old = []
        for e in store.journal.read():  # as 0.1.1 wrote them: no "v"
            e = json.loads(json.dumps(e))
            del e["data"]["v"]
            old.append(e)
        view = SqliteStore(":memory:")
        self.addCleanup(view.close)
        replay_into(view, old)
        self.assertEqual(dump(view), dump(store.view))

    def test_an_event_from_a_newer_version_stops_the_replay_with_its_code(self):
        journal = MemoryJournal()
        journal.append("job.created", "c1", "runner", {"method": "create_job", "v": 2, "args": {}, "ids": [], "at": "t"})
        with self.assertRaises(JournalTooNew) as caught:
            store_on(journal)
        self.assertEqual(caught.exception.code, "SD-STORE-105")
        self.assertIn("event 1", str(caught.exception))
        self.assertIn("version 2 of job.created", str(caught.exception))

    def test_an_event_kind_this_version_does_not_know_stops_the_replay(self):
        journal = MemoryJournal()
        journal.append("job.archived", "c1", "runner", {"method": "archive_job", "args": {}, "ids": [], "at": "t"})
        with self.assertRaises(JournalTooNew) as caught:
            store_on(journal)
        self.assertIn("job.archived", str(caught.exception))

    def test_nothing_after_the_unreadable_event_is_applied(self):
        store = journaled()
        self.addCleanup(store.close)
        store.add_company("acme", "Acme")
        store.journal.append("job.archived", "c1", "runner", {"method": "archive_job", "args": {}, "ids": [], "at": "t"})
        view = SqliteStore(":memory:")
        self.addCleanup(view.close)
        with self.assertRaises(JournalTooNew):
            replay_into(view, store.journal.read())
        self.assertEqual(view.applied(), 1)


class WritingByLevel(unittest.TestCase):
    """How a future release adds a new event shape: a new version that needs a higher level, and a
    way to write the old shape until the level is raised."""

    def setUp(self):
        to_v1 = lambda args: {k: v for k, v in args.items() if k != "note"}  # noqa: E731
        to_v2 = lambda args: {**args, "note": ""}  # noqa: E731
        patches = [mock.patch.object(levels, "MAX_LEVEL", 2),
                   mock.patch.dict(levels.VERSIONS, {"add_target": {1: 1, 2: 2}, "new_thing": {1: 2}}),
                   mock.patch.dict(levels.DOWNCAST, {("add_target", 2): to_v1}),
                   mock.patch.dict(levels.UPCAST, {("add_target", 1): to_v2})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_below_the_new_level_the_old_shape_is_written(self):
        self.assertEqual(levels.for_write("add_target", 1, {"name": "ap", "note": "x"}), (1, {"name": "ap"}))

    def test_at_the_new_level_the_new_shape_is_written(self):
        self.assertEqual(levels.for_write("add_target", 2, {"name": "ap", "note": "x"}), (2, {"name": "ap", "note": "x"}))

    def test_an_old_event_is_read_in_the_newest_shape(self):
        self.assertEqual(levels.for_read(7, "add_target", 1, {"name": "ap"}), {"name": "ap", "note": ""})

    def test_a_new_kind_of_event_cannot_be_written_before_its_level(self):
        with self.assertRaises(FeatureLevelTooLow):
            levels.for_write("new_thing", 1, {})
        self.assertEqual(levels.for_write("new_thing", 2, {}), (1, {}))


class RaisingTheLevel(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        busy_day(self.store)

    def test_a_data_folder_starts_at_level_1_and_writes_nothing_about_it(self):
        self.assertEqual(self.store.feature_level(), 1)
        self.assertNotIn("system.feature_level_set", [e["type"] for e in self.store.journal.read()])

    def test_raising_to_the_level_it_is_at_changes_nothing(self):
        before = self.store.journal.last()["seq"]
        self.assertFalse(self.store.raise_feature_level(1))
        self.assertEqual(self.store.journal.last()["seq"], before)

    def test_this_version_cannot_raise_past_what_it_reads(self):
        with self.assertRaises(ValueError):
            self.store.raise_feature_level(levels.MAX_LEVEL + 1)

    def test_the_level_is_never_lowered(self):
        with mock.patch.object(levels, "MAX_LEVEL", 2):
            self.assertTrue(self.store.raise_feature_level(2))
            with self.assertRaises(ValueError):
                self.store.raise_feature_level(1)

    def test_a_raise_is_one_event_and_a_rebuild_keeps_it(self):
        with mock.patch.object(levels, "MAX_LEVEL", 2):
            self.assertTrue(self.store.raise_feature_level(2))
            last = self.store.journal.last()
            self.assertEqual((last["type"], last["company"], last["data"]["args"]), ("system.feature_level_set", "", {"level": 2}))
            view = SqliteStore(":memory:")
            self.addCleanup(view.close)
            replay_into(view, self.store.journal.read())
            self.assertEqual(view.feature_level(), 2)
            self.assertEqual(dump(view), dump(self.store.view))

    def test_an_older_image_refuses_a_data_folder_raised_past_it(self):
        with mock.patch.object(levels, "MAX_LEVEL", NEWER):
            self.store.raise_feature_level(NEWER)
        with self.assertRaises(JournalTooNew) as caught:
            store_on(self.store.journal)  # this image
        message = str(caught.exception)
        self.assertIn(f"feature level {NEWER}", message)
        self.assertIn(f"reads up to {levels.MAX_LEVEL}", message)
        self.assertIn("UPGRADES.md", message)


class OlderVersionsCanStillOpenTheDatabase(unittest.TestCase):
    def test_journal_state_keeps_the_two_columns_older_versions_insert(self):
        # 0.1.1 runs "INSERT OR IGNORE INTO journal_state VALUES (1, 0)" on every open: one more column
        # there and it could not start on a database this version wrote, even at level 1.
        view = SqliteStore(":memory:")
        self.addCleanup(view.close)
        self.assertEqual([r[1] for r in view.db.execute("PRAGMA table_info(journal_state)")], ["id", "applied"])


class Commands(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.data = os.path.join(d.name, "data")
        os.makedirs(self.data)
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        store = journaled(os.path.join(self.data, "smpldoc.db"), data_dir=self.data)
        store.add_company("acme", "Acme")
        store.close()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def test_feature_level_shows_the_data_folder_and_the_image(self):
        code, out, _ = self.cli("feature-level")
        self.assertEqual(code, 0)
        self.assertIn("feature level 1", out)
        self.assertIn(f"reads up to {levels.MAX_LEVEL}", out)

    def test_raise_at_the_highest_level_changes_nothing(self):
        self.assertEqual(self.cli("feature-level", "raise")[0], 0)
        code, out, _ = self.cli("feature-level", "raise")
        self.assertEqual(code, 0)
        self.assertIn("already", out)

    def test_raise_warns_that_older_versions_stop_working(self):
        code, out, _ = self.cli("feature-level", "raise")
        self.assertEqual(code, 0)
        self.assertIn(f"raised to {levels.MAX_LEVEL}", out)
        self.assertIn("older", out)

    def test_bad_arguments_print_usage(self):
        self.assertEqual(self.cli("feature-level", "lower")[0], 2)

    def test_status_reports_both_levels(self):
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["feature_level"], {"data": 1, "image": levels.MAX_LEVEL})

    def test_commands_on_a_folder_from_a_newer_version_stop_with_the_code(self):
        with mock.patch.object(levels, "MAX_LEVEL", NEWER):
            self.assertEqual(self.cli("feature-level", "raise")[0], 0)
        code, _, err = self.cli("jobs", "acme")
        self.assertEqual(code, 3)
        self.assertIn("SD-STORE-105", err)

    def test_run_refuses_to_start_and_logs_the_code(self):
        with mock.patch.object(levels, "MAX_LEVEL", NEWER):
            self.cli("feature-level", "raise")
        env = {**self.env, "SMPLDOC_RELAY_URL": "https://relay.example.test", "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_PORTAL": "off", "SMPLDOC_PORT": "18089"}  # refused before it listens
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["run"], env, out=out, err=err), 3)
        lines = [json.loads(line) for line in err.getvalue().splitlines() if line.startswith("{")]
        refused = [line for line in lines if line.get("event") == "refused"]
        self.assertEqual(len(refused), 1)
        self.assertEqual((refused[0]["code"], refused[0]["lane"], refused[0]["image_reads_up_to"]), ("SD-STORE-105", "lifecycle", levels.MAX_LEVEL))
        self.assertIn("Refusing to start", err.getvalue())

    def test_the_code_is_in_the_catalog_as_an_error(self):
        self.assertEqual(CODES["SD-STORE-105"][0], "error")


if __name__ == "__main__":
    unittest.main()

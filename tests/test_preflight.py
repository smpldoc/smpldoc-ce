"""`preflight` (docs/UPGRADES.md): one read-only check of the operator's data with the new image,
before switching to it. It must change nothing, work beside the running container, and say in JSON
which check failed and what to do."""
import fcntl
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from smpldoc import preflight
from smpldoc.adapters.fs_bundle_store import FileBundleStore
from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.errors import RuleError
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.domain.levels import MAX_LEVEL
from smpldoc.domain.models import Condition
from smpldoc.main import main
from tests.contracts import journaled
from tests.test_bundle_writer import BID, build
from tests.test_journaled_store import busy_day

CHECKS = ["settings", "journal", "feature_level", "rebuild", "bundles", "reader", "rules"]


def files_in(folder):
    """Every file under the folder: name, size, time and content."""
    out = {}
    for root, _, names in os.walk(folder):
        for n in names:
            p = os.path.join(root, n)
            st = os.stat(p)
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder)] = (st.st_size, st.st_mtime_ns, hashlib.sha256(f.read()).hexdigest())
    return out


class PreflightTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.data = os.path.join(d.name, "data")
        os.makedirs(self.data)
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_RELAY_URL": "https://relay.example.test",
                    "SMPLDOC_RELAY_TOKEN": "tok", "SMPLDOC_READER": "off"}

    def fill(self):
        store = journaled(os.path.join(self.data, "smpldoc.db"), data_dir=self.data)
        acme, job = busy_day(store)
        store.close()
        FileBundleStore(os.path.join(self.data, "bundles")).put("acme", BID, build())
        return acme, job

    def run_preflight(self, env=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(["preflight"], env or self.env, out=out, err=err)
        return code, json.loads(out.getvalue()), err.getvalue()

    def check(self, report, name):
        return next(c for c in report["checks"] if c["check"] == name)

    # ---- the whole report ------------------------------------------------------------------------
    def test_a_healthy_folder_passes_every_check(self):
        self.fill()
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 0)
        self.assertEqual([c["check"] for c in report["checks"]], CHECKS)
        self.assertEqual(report["result"], "pass", report)
        self.assertIn("version", report)
        self.assertIn("docker compose up -d", report["next"])
        self.assertEqual(self.check(report, "journal")["result"], "pass")
        self.assertIn("10 events", self.check(report, "journal")["detail"])
        self.assertIn("1 of 1", self.check(report, "bundles")["detail"])

    def test_a_new_data_folder_passes_with_nothing_to_compare(self):
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 0)
        self.assertEqual(self.check(report, "rebuild")["result"], "skip")

    def test_it_changes_nothing_and_takes_no_lock(self):
        self.fill()
        before = files_in(self.data)
        self.run_preflight()
        self.assertEqual(files_in(self.data), before)
        self.assertFalse(os.path.exists(os.path.join(self.data, "run.lock")))

    def test_it_runs_beside_the_running_container(self):
        self.fill()
        with open(os.path.join(self.data, "run.lock"), "a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # what the running container holds
            code, report, _ = self.run_preflight()
        self.assertEqual(code, 0, report)

    def test_nothing_in_the_report_comes_from_mail(self):
        self.fill()
        _, report, _ = self.run_preflight()
        text = json.dumps(report)
        for secret in ("a@b.test", "Invoice", "4471", "tok", "ap@acme.test"):
            self.assertNotIn(secret, text)

    # ---- each check ------------------------------------------------------------------------------
    def test_settings_this_version_refuses_fail_but_the_data_is_still_checked(self):
        self.fill()
        env = {k: v for k, v in self.env.items() if not k.startswith("SMPLDOC_RELAY")}
        code, report, _ = self.run_preflight(env)
        self.assertEqual(code, 1)
        self.assertEqual(self.check(report, "settings")["result"], "fail")
        self.assertEqual(self.check(report, "journal")["result"], "pass")

    def test_settings_so_wrong_the_data_cannot_be_found_skip_the_rest(self):
        code, report, _ = self.run_preflight({**self.env, "SMPLDOC_PORT": "0"})
        self.assertEqual(code, 1)
        self.assertEqual({c["result"] for c in report["checks"][1:]}, {"skip"})

    def test_a_broken_journal_fails_and_nothing_is_rebuilt_from_it(self):
        self.fill()
        folder = os.path.join(self.data, "journal")
        path = os.path.join(folder, sorted(os.listdir(folder))[0])
        os.chmod(path, 0o600)  # events are written read only
        with open(path, "r+b") as f:
            body = f.read().replace(b"acme", b"evil", 1)
            f.seek(0)
            f.write(body)
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertEqual(self.check(report, "journal")["result"], "fail")
        self.assertEqual(self.check(report, "rebuild")["result"], "skip")
        self.assertIn("journal-verify", report["next"])

    def test_an_event_this_version_cannot_read_fails_the_feature_level(self):
        self.fill()
        journal = FileJournal(self.data)
        with journal.writing():
            journal.append("job.archived", "c1", "runner", {"method": "archive_job", "args": {}, "ids": [], "at": "t"})
        journal.close()
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn("SD-STORE-105", self.check(report, "feature_level")["detail"])
        self.assertEqual(self.check(report, "rebuild")["result"], "skip")

    def test_a_database_at_a_level_above_this_version_fails_the_feature_level(self):
        self.fill()
        db = sqlite3.connect(os.path.join(self.data, "smpldoc.db"))
        db.execute("INSERT OR REPLACE INTO feature_state (id, level) VALUES (1, 99)")
        db.commit()
        db.close()
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertEqual(self.check(report, "feature_level")["result"], "fail")
        self.assertIn("feature level 99", self.check(report, "feature_level")["detail"])
        self.assertEqual(self.check(report, "rebuild")["result"], "skip")

    def test_the_report_names_the_level_the_data_folder_is_at(self):
        store = journaled(os.path.join(self.data, "smpldoc.db"), data_dir=self.data)
        store.add_company("acme", "Acme")
        for level in range(1, MAX_LEVEL + 1):
            if level > 1:
                store.raise_feature_level(level)
            code, report, _ = self.run_preflight()
            self.assertEqual(code, 0, report)
            self.assertIn(f"data folder at level {level};", self.check(report, "feature_level")["detail"])
        store.close()

    def test_a_database_that_differs_from_a_rebuild_fails_and_says_restore(self):
        _, job = self.fill()
        db = sqlite3.connect(os.path.join(self.data, "smpldoc.db"))
        db.execute("UPDATE job SET status = 'failed' WHERE id = ?", (job.id,))  # changed outside the journal
        db.commit()
        db.close()
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        rebuild = self.check(report, "rebuild")
        self.assertEqual(rebuild["result"], "fail")
        self.assertIn("job", rebuild["detail"])
        self.assertIn("restore", report["next"])

    def test_a_database_behind_the_journal_is_compared_up_to_where_it_is(self):
        self.fill()
        other = JournaledStore(SqliteStore(":memory:"), FileJournal(self.data))  # writes events the live file has not applied
        other.add_company("beta", "Beta")
        other.close()
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 0, report)
        self.assertIn("1 event behind", self.check(report, "rebuild")["detail"])

    def test_a_database_ahead_of_its_journal_fails(self):
        self.fill()
        folder = os.path.join(self.data, "journal")
        os.remove(os.path.join(folder, sorted(os.listdir(folder))[-1]))  # the last event is lost
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn("journal ends at 9", self.check(report, "rebuild")["detail"])

    def test_storage_that_cannot_be_read_fails_without_a_crash(self):
        self.fill()
        with mock.patch.object(FileBundleStore, "list_ids", side_effect=OSError("gone")):
            code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertEqual(self.check(report, "bundles")["detail"], "the storage could not be read: OSError")

    def test_a_bundle_this_version_cannot_read_fails_by_its_id(self):
        self.fill()
        bad = "019ac8f0c4000000000000000000b002"
        FileBundleStore(os.path.join(self.data, "bundles")).put("acme", bad, {"manifest.json": b"{}"})
        code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn(bad, self.check(report, "bundles")["detail"])

    def test_bundles_are_sampled_newest_first(self):
        self.fill()
        FileBundleStore(os.path.join(self.data, "bundles")).put("acme", "019ac8f0c4000000000000000000b002", {"manifest.json": b"{}"})
        with mock.patch.object(preflight, "BUNDLE_SAMPLE", 1):
            code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)  # the newest one is the bad one
        self.assertIn("1 of 2", self.check(report, "bundles")["detail"])

    def test_missing_reader_programs_are_a_warning_not_a_failure(self):
        self.fill()
        with mock.patch.object(preflight.shutil, "which", return_value=None):
            code, report, _ = self.run_preflight({**self.env, "SMPLDOC_READER": "local"})
        self.assertEqual(code, 0)
        self.assertEqual(self.check(report, "reader")["result"], "warn")
        self.assertEqual(report["result"], "warn")

    def test_a_rule_this_version_refuses_fails_by_its_id(self):
        store = journaled(os.path.join(self.data, "smpldoc.db"), data_dir=self.data)
        acme = store.add_company("acme", "Acme")
        rule = store.add_rule(acme.id, "old", "hold", "", [Condition("subject", "x")])
        store.close()
        with mock.patch.object(preflight, "validate_rule", side_effect=RuleError("no longer allowed")):
            code, report, _ = self.run_preflight()
        self.assertEqual(code, 1)
        self.assertIn(rule.id, self.check(report, "rules")["detail"])
        self.assertIn("no longer allowed", self.check(report, "rules")["detail"])


class OlderDatabases(unittest.TestCase):
    def test_columns_and_tables_an_older_file_lacks_are_left_out_of_the_comparison(self):
        from smpldoc.adapters.sqlite_store import snapshot_differences
        live = {"job": (["id", "status"], [("j1", "ready")])}  # no newer columns, no feature_state
        rebuilt = {"job": (["id", "status", "recipient"], [("j1", "ready", "")]), "feature_state": (["id", "level"], [(1, 1)])}
        self.assertEqual(snapshot_differences(live, rebuilt), [])
        rebuilt["job"] = (["id", "status", "recipient"], [("j1", "failed", "")])
        self.assertEqual(snapshot_differences(live, rebuilt), ["job"])


if __name__ == "__main__":
    unittest.main()

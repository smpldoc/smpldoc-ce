"""Tests for the upgrade test (scripts/upgrade_test.py). The end-to-end case uses this checkout as the
"old" release too, so it runs without tags; CI runs the real thing against the last three releases."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import upgrade_test as ut  # noqa: E402


class PickReleasesTest(unittest.TestCase):
    def test_the_newest_releases_by_version_not_by_name(self):
        tags = ["v0.1.0", "v0.1.10", "v0.1.2", "v0.2.0", "not-a-release", "v1.0.0-rc1", "v0.1.1"]
        self.assertEqual(ut.pick_releases(tags, 3), ["v0.1.2", "v0.1.10", "v0.2.0"])

    def test_fewer_releases_than_asked_is_all_of_them(self):
        self.assertEqual(ut.pick_releases(["v0.1.1", "v0.1.0"], 3), ["v0.1.0", "v0.1.1"])

    def test_no_releases_is_an_error(self):
        with self.assertRaises(ut.UpgradeTestError):
            ut.pick_releases(["main", "x"], 3)


class ReadOutputTest(unittest.TestCase):
    JOBS = ("a1b2  done        2026-12-01T10:00:00  Invoice 1001\n"
            "c3d4  held        2026-12-01T10:00:01  urgent order  [needs review]\n")

    def test_jobs_lines_give_id_and_status(self):
        self.assertEqual(ut.statuses(self.JOBS), {"a1b2": "done", "c3d4": "held"})

    def test_differences_name_the_job_and_both_values(self):
        before = {"acme a1b2": "x\ny", "acme c3d4": "z"}
        self.assertEqual(ut.differences(before, dict(before)), [])
        changed = ut.differences(before, {"acme a1b2": "x\nY", "acme c3d4": "z"})
        self.assertEqual(len(changed), 1)
        self.assertIn("acme a1b2", changed[0])
        self.assertIn("y", changed[0])
        self.assertIn("Y", changed[0])
        self.assertIn("missing", ut.differences(before, {"acme a1b2": "x\ny"})[0])

    def test_new_entries_after_are_not_differences(self):
        self.assertEqual(ut.differences({"k": "v"}, {"k": "v", "new": "w"}), [])


class EndToEndTest(unittest.TestCase):
    """The harness against this checkout as both the old and the new version: every check passes."""

    def test_this_checkout_upgrades_and_rolls_back_onto_itself(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path(d, "old")
            shutil.copytree(ROOT / "smpldoc", old / "smpldoc", ignore=shutil.ignore_patterns("__pycache__"))
            report = ut.check_release("self", old, ROOT, Path(d, "work"))
            self.assertEqual(report.failures, [], "\n".join(report.failures))
            self.assertGreaterEqual(len(report.passed), 8, report.passed)
            names = " ".join(report.passed)
            for step in ("made data", "preflight", "kept old jobs", "rolled back", "upgraded again"):
                self.assertIn(step, names)

    def test_a_new_version_that_changes_an_old_job_fails(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path(d, "old")
            shutil.copytree(ROOT / "smpldoc", old / "smpldoc", ignore=shutil.ignore_patterns("__pycache__"))

            def tamper(release, data):  # stands in for a new version that rewrites history
                if release.name == "new":
                    jobs = release.cli(data, "jobs", "acme").out
                    ready = [i for i, s in ut.statuses(jobs).items() if s == "ready"]
                    self.assertTrue(ready)
                    self.assertEqual(release.cli(data, "job-action", "acme", ready[0], "close").code, 0)

            report = ut.check_release("self", old, ROOT, Path(d, "work"), after_upgrade=tamper)
            self.assertTrue(any("changed" in f for f in report.failures), report.failures)


class WorkflowTest(unittest.TestCase):
    """Every pull request runs the upgrade test, in the job that must pass, with the release tags fetched."""

    def test_the_check_job_runs_it_with_every_tag(self):
        text = (ROOT / ".github/workflows/deploy.yml").read_text()
        check = text.split("\n  check:", 1)[1].split("\n  container:", 1)[0]
        self.assertIn("python -B scripts/upgrade_test.py", check)
        self.assertIn("fetch-depth: 0", check)
        self.assertIn("fetch-tags: true", check)


class SummaryTest(unittest.TestCase):
    def test_markdown_lists_every_release_and_result(self):
        a = ut.Report("v0.1.0", passed=["made data"], failures=[])
        b = ut.Report("v0.1.1", passed=["made data"], failures=["preflight: exit 1"])
        text = ut.summary([a, b])
        self.assertIn("v0.1.0", text)
        self.assertIn("v0.1.1", text)
        self.assertIn("preflight: exit 1", text)
        self.assertIn("fail", text.lower())


if __name__ == "__main__":
    unittest.main()

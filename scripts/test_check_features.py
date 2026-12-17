"""Tests for check_features.py: every file of the app belongs to one feature, and a pull request that
changes a feature's files gives that feature a new version."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import check_features as cf


def registry(**features):
    return {"features": {k: {"version": v[0], "status": "built", "description": f"The {k}", "paths": list(v[1:])}
                         for k, v in features.items()}}


class RegistryTest(unittest.TestCase):
    def test_a_good_registry_has_no_problems(self):
        self.assertEqual(cf.check_registry(registry(runner=("1.0.0", "smpldoc/domain/runner.py"))), [])

    def test_bad_ids_versions_statuses_and_paths_are_named(self):
        d = "A feature"
        bad = {"features": {
            "Bad Id": {"version": "1.0.0", "status": "built", "description": d, "paths": ["x"]},
            "v": {"version": "1.0", "status": "built", "description": d, "paths": ["x"]},
            "s": {"version": "1.0.0", "status": "done", "description": d, "paths": ["x"]},
            "p": {"version": "1.0.0", "status": "built", "description": d, "paths": []},
            "extra": {"version": "1.0.0", "status": "built", "description": d, "paths": ["x"], "owner": "me"},
            "d": {"version": "1.0.0", "status": "built", "paths": ["x"]},
            "d2": {"version": "1.0.0", "status": "built", "description": "two\nlines", "paths": ["x"]},
        }}
        problems = "\n".join(cf.check_registry(bad))
        for word in ("Bad Id", "v: version", "s: status", "p: paths", "extra: unknown keys", "d: description",
                     "d2: description"):
            self.assertIn(word, problems)
        self.assertTrue(cf.check_registry({"nope": 1}))


class OwnersTest(unittest.TestCase):
    def test_every_file_has_exactly_one_owner(self):
        reg = registry(runner=("1.0.0", "smpldoc/domain/runner.py"), portal=("1.0.0", "smpldoc/portal/*"))
        owners, problems = cf.owners(reg, ["smpldoc/domain/runner.py", "smpldoc/portal/web.py"])
        self.assertEqual(owners, {"smpldoc/domain/runner.py": "runner", "smpldoc/portal/web.py": "portal"})
        self.assertEqual(problems, [])

    def test_a_file_without_an_owner_or_with_two_is_a_problem(self):
        reg = registry(a=("1.0.0", "smpldoc/x.py"), b=("1.0.0", "smpldoc/*"))
        _, problems = cf.owners(reg, ["smpldoc/x.py", "smpldoc/y.py", "Dockerfile"])
        text = "\n".join(problems)
        self.assertIn("smpldoc/x.py belongs to more than one feature: a, b", text)
        self.assertIn("Dockerfile belongs to no feature", text)
        self.assertNotIn("smpldoc/y.py", text)

    def test_a_pattern_that_matches_nothing_is_a_problem(self):
        _, problems = cf.owners(registry(a=("1.0.0", "smpldoc/x.py", "smpldoc/gone.py")), ["smpldoc/x.py"])
        self.assertIn("a: smpldoc/gone.py matches no file", "\n".join(problems))


class BumpTest(unittest.TestCase):
    base = registry(runner=("1.0.0", "smpldoc/domain/runner.py"), webhook=("0.2.0", "smpldoc/domain/hooks.py"))

    def test_a_changed_feature_must_have_a_higher_version(self):
        head = registry(runner=("1.0.0", "smpldoc/domain/runner.py"), webhook=("0.2.1", "smpldoc/domain/hooks.py"))
        rows, problems = cf.bumps(self.base, head, ["smpldoc/domain/runner.py", "smpldoc/domain/hooks.py", "docs/x.md"])
        self.assertEqual(problems, ["runner: smpldoc/domain/runner.py changed, so its version must go up from 1.0.0"
                                    " (a fix: 1.0.1, new behaviour: 1.1.0, a change an older version cannot handle: 2.0.0)"])
        self.assertIn(("webhook", "0.2.0", "0.2.1", 1), rows)

    def test_raising_versions_in_the_registry_is_not_itself_a_change_to_a_feature(self):
        base = registry(runner=("1.0.0", "smpldoc/domain/runner.py"), versions=("1.0.0", "smpldoc/features.json"))
        head = registry(runner=("1.1.0", "smpldoc/domain/runner.py"), versions=("1.0.0", "smpldoc/features.json"))
        rows, problems = cf.bumps(base, head, ["smpldoc/domain/runner.py", "smpldoc/features.json"])
        self.assertEqual(problems, [])
        self.assertEqual(rows, [("runner", "1.0.0", "1.1.0", 1)])

    def test_versions_compare_as_numbers(self):
        head = registry(runner=("1.0.10", "smpldoc/domain/runner.py"), webhook=("0.2.0", "smpldoc/domain/hooks.py"))
        base = registry(runner=("1.0.9", "smpldoc/domain/runner.py"), webhook=("0.2.0", "smpldoc/domain/hooks.py"))
        self.assertEqual(cf.bumps(base, head, ["smpldoc/domain/runner.py"])[1], [])

    def test_a_version_may_never_go_down(self):
        head = registry(runner=("0.9.0", "smpldoc/domain/runner.py"), webhook=("0.2.0", "smpldoc/domain/hooks.py"))
        self.assertIn("runner: version went down from 1.0.0 to 0.9.0", cf.bumps(self.base, head, [])[1])

    def test_a_new_feature_needs_no_bump_and_a_removed_file_counts_for_its_old_owner(self):
        head = registry(runner=("1.0.0", "smpldoc/domain/runner.py"), load=("1.0.0", "smpldoc/domain/load.py"))
        rows, problems = cf.bumps(self.base, head, ["smpldoc/domain/load.py", "smpldoc/domain/hooks.py"])
        self.assertEqual(problems, [])  # webhook was removed whole, load is new
        self.assertIn(("load", "", "1.0.0", 1), rows)

    def test_no_registry_on_the_base_means_everything_is_new(self):
        rows, problems = cf.bumps(None, self.base, ["smpldoc/domain/runner.py"])
        self.assertEqual(problems, [])
        self.assertEqual(rows, [("runner", "", "1.0.0", 1)])


class MainTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.root = Path(self._d.name)
        (self.root / "smpldoc" / "domain").mkdir(parents=True)
        (self.root / "smpldoc" / "domain" / "runner.py").write_text("x = 1\n")
        (self.root / "smpldoc" / "__pycache__").mkdir()
        (self.root / "smpldoc" / "__pycache__" / "a.pyc").write_bytes(b"")
        (self.root / "Dockerfile").write_text("FROM x\n")
        self.write(registry(runner=("1.0.0", "smpldoc/domain/runner.py"), container=("0.1.0", "Dockerfile")))

    def write(self, reg):
        (self.root / "smpldoc" / "features.json").write_text(json.dumps(reg))

    def run_main(self, argv, git=None, summary=None):
        lines = []
        env = {"GITHUB_STEP_SUMMARY": summary} if summary else {}
        code = cf.main(argv, self.root, git=git or (lambda *a: ""), say=lines.append, env=env)
        return code, "\n".join(lines)

    def test_without_a_base_it_checks_the_registry_and_owners(self):
        self.write(registry(runner=("1.0.0", "smpldoc/domain/runner.py"), container=("0.1.0", "Dockerfile"),
                            features=("1.0.0", "smpldoc/features.json")))
        self.assertEqual(self.run_main([])[0], 0)

    def test_a_file_nobody_owns_fails(self):
        code, out = self.run_main([])
        self.assertEqual(code, 1)
        self.assertIn("smpldoc/features.json belongs to no feature", out)

    def test_with_a_base_it_reads_the_old_registry_from_git_and_writes_a_summary(self):
        self.write(registry(runner=("1.1.0", "smpldoc/domain/runner.py", "smpldoc/features.json"),
                            container=("0.1.0", "Dockerfile")))
        old = json.dumps(registry(runner=("1.0.0", "smpldoc/domain/runner.py", "smpldoc/features.json"),
                                  container=("0.1.0", "Dockerfile")))
        calls = []

        def git(*args):
            calls.append(args)
            if args[0] == "show":
                return old
            return "smpldoc/domain/runner.py\nDockerfile\n"
        summary = os.path.join(self._d.name, "summary.md")
        code, out = self.run_main(["--base", "abc123"], git=git, summary=summary)
        self.assertEqual(code, 1)  # the container changed without a new version
        self.assertIn("container: Dockerfile changed", out)
        self.assertIn(("diff", "--name-only", "abc123", "HEAD"), calls)
        text = Path(summary).read_text()
        self.assertIn("| runner | 1.0.0 | 1.1.0 | 1 |", text)
        self.assertIn("| container | 0.1.0 | 0.1.0 | 1 |", text)

    def test_advisory_reports_but_does_not_fail(self):
        self.write(registry(runner=("1.0.0", "smpldoc/domain/runner.py", "smpldoc/features.json"),
                            container=("0.1.0", "Dockerfile")))
        old = (self.root / "smpldoc" / "features.json").read_text()
        git = lambda *a: old if a[0] == "show" else "Dockerfile\n"  # noqa: E731
        code, out = self.run_main(["--base", "abc123", "--advisory"], git=git)
        self.assertEqual(code, 0)
        self.assertIn("container: Dockerfile changed", out)

    def test_a_base_without_a_registry_is_fine(self):
        self.write(registry(runner=("1.0.0", "smpldoc/domain/runner.py", "smpldoc/features.json"),
                            container=("0.1.0", "Dockerfile")))

        def git(*args):
            if args[0] == "show":
                raise cf.GitError("no such file")
            return "smpldoc/domain/runner.py\n"
        self.assertEqual(self.run_main(["--base", "abc123"], git=git)[0], 0)

    def test_bad_usage(self):
        self.assertEqual(self.run_main(["--base"])[0], 2)
        self.assertEqual(self.run_main(["--nope"])[0], 2)


class RepositoryTest(unittest.TestCase):
    """The real registry: every file of the app has one owner."""

    def test_this_repository_passes(self):
        lines = []
        root = Path(__file__).resolve().parent.parent
        self.assertEqual(cf.main([], root, say=lines.append, env={}), 0, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()

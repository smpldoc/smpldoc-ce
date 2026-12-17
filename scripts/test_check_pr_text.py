"""Tests for check_pr_text.py. Run: python -B -m unittest discover -s scripts"""
import contextlib
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_pr_text as cpt
import check_repo as cr

# Built at run time so this file never contains a string that looks like a real secret or note.
SESSION_LINK = "https://claude.ai/code/" + "session_" + "0123abc"
PERSONAL_EMAIL = "someone" + "@" + "gmail.com"
GITHUB_TOKEN = "gh" + "p_" + "a" * 36
CO_AUTHOR = "Co-" + "Authored-By: A Person <a@example.com>"
SESSION_TRAILER = "Claude-" + "Session: x"


def pr(title="Add a thing", body="Adds a thing.\n\nWhy: it helps.", login="maintainer"):
    return {"title": title, "body": body, "user": {"login": login},
            "base": {"sha": "b" * 40}, "head": {"sha": "c" * 40}}


class SharedPatternTests(unittest.TestCase):
    def test_uses_the_repository_patterns(self):
        self.assertIs(cpt.LEAK_SHAPES, cr.LEAK_SHAPES)
        self.assertIs(cpt.NOTES, cr.NOTES)


class TextTests(unittest.TestCase):
    def test_a_clean_pull_request_passes(self):
        commits = [("1" * 40, "Add a thing\n\nIt helps a reader.\n")]
        self.assertEqual(cpt.check_pull_request(pr(), commits), [])

    def test_an_ordinary_tool_mention_passes(self):
        body = "Adds a thing.\n\nGenerated with [Claude Code](https://claude.com/claude-code)\n"
        self.assertEqual(cpt.check_pull_request(pr(body=body), []), [])

    def test_an_empty_body_passes(self):
        self.assertEqual(cpt.check_pull_request(pr(body=None), []), [])

    def test_a_session_link_in_the_description_fails(self):
        errors = cpt.check_pull_request(pr(body=f"Adds a thing.\n\n{SESSION_LINK}\n"), [])
        self.assertEqual(len(errors), 1)
        self.assertIn("description", errors[0])
        self.assertIn("session link", errors[0])

    def test_a_note_in_the_title_fails(self):
        errors = cpt.check_pull_request(pr(title=f"Add a thing ({SESSION_LINK})"), [])
        self.assertEqual(len(errors), 1)
        self.assertIn("title", errors[0])

    def test_a_personal_email_fails_and_reserved_ones_pass(self):
        errors = cpt.check_pull_request(pr(body=f"Ask {PERSONAL_EMAIL}.\n"), [])
        self.assertEqual(len(errors), 1)
        self.assertIn("gmail.com", errors[0])
        ok = "Ask ap@example.com or 1+u@users.noreply.github.com.\n"
        self.assertEqual(cpt.check_pull_request(pr(body=ok), []), [])

    def test_a_secret_shape_fails(self):
        self.assertEqual(len(cpt.check_pull_request(pr(body=f"token {GITHUB_TOKEN}\n"), [])), 1)


class CommitTests(unittest.TestCase):
    def test_trailers_fail_in_any_case(self):
        for trailer in (CO_AUTHOR, CO_AUTHOR.lower(), SESSION_TRAILER):
            with self.subTest(trailer=trailer[:10]):
                errors = cpt.check_pull_request(pr(), [("a1b2c3d4" * 5, f"Add a thing\n\nWhy.\n\n{trailer}\n")])
                self.assertEqual(len(errors), 1)
                self.assertIn("commit a1b2c3d", errors[0])

    def test_the_trailer_error_says_what_to_remove(self):
        errors = cpt.check_pull_request(pr(), [("a" * 40, f"Add a thing\n\n{CO_AUTHOR}\n")])
        self.assertIn("Co-Authored-By", errors[0])

    def test_a_mention_inside_a_line_is_not_a_trailer(self):
        msg = "Document trailers\n\nWe do not add a Co-" + "Authored-By: line to commits.\n"
        self.assertEqual(cpt.check_pull_request(pr(), [("a" * 40, msg)]), [])

    def test_commit_messages_come_from_git_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git", "-C", tmp, "-c", "user.name=T", "-c", "user.email=t@example.com",
                   "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
            base = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one\n\nbody one"], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", f"two\n\n{SESSION_TRAILER}"], check=True)
            head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            commits = cpt.commit_messages(base, head, cwd=tmp)
        self.assertEqual([m.splitlines()[0] for _, m in commits], ["two", "one"])
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha, _ in commits))


class MainTests(unittest.TestCase):
    def run_main(self, event, commits=()):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "event.json"
            path.write_text(json.dumps(event), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cpt.main({"GITHUB_EVENT_PATH": str(path)}, lambda base, head: list(commits))
        return code, out.getvalue()

    def test_a_clean_pull_request_exits_zero(self):
        self.assertEqual(self.run_main({"pull_request": pr()})[0], 0)

    def test_a_problem_exits_one_with_an_error_annotation(self):
        code, out = self.run_main({"pull_request": pr(body=SESSION_LINK)})
        self.assertEqual(code, 1)
        self.assertIn("::error::", out)
        self.assertIn("remove", out.lower())

    def test_a_problem_in_a_commit_fails(self):
        code, _ = self.run_main({"pull_request": pr()}, [("a" * 40, f"x\n\n{CO_AUTHOR}\n")])
        self.assertEqual(code, 1)

    def test_dependabot_only_gets_warnings(self):
        code, out = self.run_main({"pull_request": pr(body=f"Release notes by {PERSONAL_EMAIL}", login="dependabot[bot]")})
        self.assertEqual(code, 0)
        self.assertIn("::warning::", out)
        self.assertNotIn("::error::", out)

    def test_an_event_that_is_not_a_pull_request_has_nothing_to_check(self):
        self.assertEqual(self.run_main({"push": {}})[0], 0)

    def test_no_event_file_is_bad_usage(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cpt.main({}, lambda base, head: []), 2)


class WorkflowTests(unittest.TestCase):
    def test_ci_runs_it_on_pull_requests(self):
        root = Path(__file__).resolve().parent.parent
        deploy = (root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        steps = re.split(r"\n(?=      - )", deploy)
        step = next((s for s in steps if "scripts/check_pr_text.py" in s), "")
        self.assertIn("run: python -B scripts/check_pr_text.py", step)
        self.assertIn("if: github.event_name == 'pull_request'", step)
        self.assertNotIn("secrets.", step)


if __name__ == "__main__":
    unittest.main()

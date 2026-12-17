"""Tests for check_repo.py. Run: python -B -m unittest discover -s scripts"""
import tempfile
import unittest
from pathlib import Path

import check_repo as cr

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
# Built at run time so this file never contains a string that looks like a real secret.
AWS_KEY = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
PRIVATE_KEY = "-----" + "BEGIN RSA PRIVATE KEY" + "-----"
GITHUB_TOKEN = "gh" + "p_" + "a" * 36
PERSONAL_EMAIL = "someone" + "@" + "gmail.com"
SESSION_LINK = "https://claude.ai/code/" + "session_" + "0123abc"
# Common provider key shapes, each built from pieces for the same reason.
PROVIDER_KEYS = {
    "AWS temporary key id": "AS" + "IA" + "ABCDEFGHIJKLMNOP",
    "GitHub fine-grained token": "github" + "_pat_" + "A1b2" * 6,
    "Stripe or Clerk live key": "sk" + "_live_" + "a1B2" * 6,
    "Stripe or Clerk test key": "sk" + "_test_" + "a1B2" * 6,
    "Stripe restricted key": "rk" + "_live_" + "a1B2" * 6,
    "webhook signing secret": "wh" + "sec_" + "a1B2" * 8,
    "Google API key": "AI" + "za" + "Sy" + "a1B2_c3D4-" * 3 + "abc",
    "npm token": "np" + "m_" + "a1B2" * 9,
    "GitLab token": "gl" + "pat-" + "a1B2" * 5,
    "Docker Hub token": "dckr" + "_pat_" + "a1B2" * 7,
    "Anthropic key": "sk" + "-ant-" + "api03-" + "a1B2" * 10,
    "OpenAI project key": "sk" + "-proj-" + "a1B2" * 10,
    "SendGrid key": "S" + "G." + "a1B2" * 5 + "ab" + "." + "a1B2" * 10 + "abc",
    "Slack webhook": "https://hooks." + "slack.com/services/" + "T0123ABCD/B0123ABCD/" + "a1B2" * 6,
    "PyPI token": "py" + "pi-" + "AgEIcHlwaS5vcmc" + "a1B2" * 15,
}


def workflow(body: str) -> str:
    return "name: x\non: push\npermissions:\n  contents: read\njobs:\n  j:\n    runs-on: ubuntu-24.04\n    steps:\n" + body


class PinTests(unittest.TestCase):
    def test_full_sha_passes(self):
        self.assertEqual(cr.check_pins(workflow(f"      - uses: actions/checkout@{SHA} # v7.0.1\n"), "w.yml"), [])

    def test_floating_tag_fails(self):
        errors = cr.check_pins(workflow("      - uses: actions/checkout@v4\n"), "w.yml")
        self.assertEqual(len(errors), 1)
        self.assertIn("actions/checkout@v4", errors[0])

    def test_branch_ref_fails(self):
        self.assertEqual(len(cr.check_pins(workflow("      - uses: some/action@main\n"), "w.yml")), 1)

    def test_short_sha_fails(self):
        self.assertEqual(len(cr.check_pins(workflow("      - uses: some/action@3d3c42e\n"), "w.yml")), 1)

    def test_local_action_passes(self):
        self.assertEqual(cr.check_pins(workflow("      - uses: ./.github/actions/x\n"), "w.yml"), [])

    def test_container_needs_digest(self):
        self.assertEqual(len(cr.check_pins(workflow("      - uses: docker://alpine:3\n"), "w.yml")), 1)
        digest = "sha256:" + "a" * 64
        self.assertEqual(cr.check_pins(workflow(f"      - uses: docker://alpine@{digest}\n"), "w.yml"), [])


class WorkflowRuleTests(unittest.TestCase):
    def test_missing_top_level_permissions_fails(self):
        text = "name: x\non: push\njobs:\n  j:\n    runs-on: ubuntu-24.04\n    steps: []\n"
        self.assertEqual(len(cr.check_permissions(text, "w.yml")), 1)

    def test_top_level_permissions_passes(self):
        self.assertEqual(cr.check_permissions(workflow(""), "w.yml"), [])

    def test_pull_request_target_fails(self):
        text = "name: x\non:\n  pull_request_target:\npermissions: read-all\njobs: {}\n"
        self.assertEqual(len(cr.check_triggers(text, "w.yml")), 1)

    def test_normal_triggers_pass(self):
        self.assertEqual(cr.check_triggers(workflow(""), "w.yml"), [])

    def test_pipe_to_shell_fails(self):
        for line in ("curl -fsSL https://x.example/i.sh | sh", "wget -qO- https://x.example/i.sh | sudo bash"):
            with self.subTest(line=line):
                self.assertEqual(len(cr.check_pipe_to_shell(workflow(f"      - run: {line}\n"), "w.yml")), 1)

    def test_download_without_pipe_passes(self):
        self.assertEqual(cr.check_pipe_to_shell(workflow("      - run: curl -fsSLO https://x.example/f\n"), "w.yml"), [])


class SecretTests(unittest.TestCase):
    def test_known_secret_shapes_are_found(self):
        for secret in (AWS_KEY, PRIVATE_KEY, GITHUB_TOKEN):
            with self.subTest(secret=secret[:8]):
                self.assertEqual(len(cr.check_leaks(f"value = {secret}\n", "f.txt")), 1)

    def test_provider_key_shapes_are_found(self):
        for label, secret in PROVIDER_KEYS.items():
            with self.subTest(label=label):
                self.assertEqual(len(cr.check_leaks(f"KEY={secret}\n", "f.env")), 1, label)

    def test_ordinary_text_passes(self):
        self.assertEqual(cr.check_leaks("The access key id is read from the platform role.\n", "f.md"), [])

    def test_names_that_only_start_like_a_key_pass(self):
        text = ("Set CLERK_SECRET_KEY to your sk_live_ key; npm_config_cache and task_test_ are names. "
                "Paste the whsec_ value; AIza keys are Google's.\n")
        self.assertEqual(cr.check_leaks(text, "f.md"), [])


class PersonalDataTests(unittest.TestCase):
    def test_a_real_mailbox_is_found(self):
        errors = cr.check_emails(f"Contact {PERSONAL_EMAIL} for help.\n", "f.md")
        self.assertEqual(len(errors), 1)
        self.assertIn("f.md", errors[0])

    def test_reserved_and_noreply_addresses_pass(self):
        text = ("ap@example.com a@b.test x@mail.example.org p@detour.example.com n@x.invalid "
                "1+u@users.noreply.github.com git@github.com h@localhost.localhost\n")
        self.assertEqual(cr.check_emails(text, "f.md"), [])

    def test_a_chat_or_session_link_is_found(self):
        self.assertEqual(len(cr.check_notes(f"See {SESSION_LINK}\n", "f.md")), 1)
        self.assertEqual(len(cr.check_notes("Claude-" + "Session: x\n", "f.md")), 1)

    def test_ordinary_mentions_pass(self):
        self.assertEqual(cr.check_notes("Works with Claude Code, Codex and Cursor.\n", "f.md"), [])


class DockerfileTests(unittest.TestCase):
    def test_base_image_needs_digest(self):
        self.assertEqual(len(cr.check_dockerfile("FROM public.ecr.aws/docker/library/python:3.15-slim\n", "Dockerfile")), 1)

    def test_pinned_base_image_passes(self):
        text = "FROM public.ecr.aws/docker/library/python:3.15-slim@sha256:" + "b" * 64 + " AS run\n"
        self.assertEqual(cr.check_dockerfile(text, "Dockerfile"), [])

    def test_earlier_stage_name_is_allowed(self):
        text = "FROM public.ecr.aws/docker/library/python:3.15-slim@sha256:" + "b" * 64 + " AS build\nFROM build\n"
        self.assertEqual(cr.check_dockerfile(text, "Dockerfile"), [])

    def test_scratch_is_allowed(self):
        self.assertEqual(cr.check_dockerfile("FROM scratch\n", "Dockerfile"), [])


class RequirementsTests(unittest.TestCase):
    HASH = "--hash=sha256:" + "a" * 64

    def test_exact_version_with_hash_passes(self):
        text = f"# CI tools\ncoverage==7.10.7 \\\n    {self.HASH} \\\n    {self.HASH}\n"
        self.assertEqual(cr.check_requirements(text, "requirements-ci.txt"), [])

    def test_missing_hash_fails(self):
        errors = cr.check_requirements("coverage==7.10.7\n", "requirements-ci.txt")
        self.assertEqual(len(errors), 1)
        self.assertIn("coverage", errors[0])

    def test_loose_version_fails(self):
        self.assertEqual(len(cr.check_requirements(f"coverage>=7 {self.HASH}\n", "r.txt")), 1)
        self.assertEqual(len(cr.check_requirements(f"coverage {self.HASH}\n", "r.txt")), 1)

    def test_pip_install_in_a_workflow_needs_require_hashes(self):
        bad = workflow("      - run: pip install coverage\n")
        good = workflow("      - run: python -m pip install --require-hashes --no-deps -r requirements-ci.txt\n")
        self.assertEqual(len(cr.check_pip_installs(bad, "w.yml")), 1)
        self.assertEqual(cr.check_pip_installs(good, "w.yml"), [])


class RequiredFileTests(unittest.TestCase):
    def test_missing_files_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors = cr.check_required_files(Path(tmp))
            self.assertTrue(any("LICENSE" in e for e in errors))
            self.assertTrue(any("SECURITY.md" in e for e in errors))
            self.assertTrue(any("CODEOWNERS" in e for e in errors))


class QualityGateTests(unittest.TestCase):
    """CI keeps its lint and coverage gates (2026-12-13)."""
    ROOT = Path(__file__).resolve().parent.parent

    def test_ci_lints_and_enforces_coverage(self):
        deploy = (self.ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("--require-hashes --no-deps -r requirements-ci.txt", deploy)
        self.assertIn("ruff check", deploy)
        self.assertIn("coverage run -m unittest discover -s tests", deploy)
        self.assertRegex(deploy, r"\n\s+python -m coverage report\n")

    def test_coverage_floor_is_set(self):
        import re
        rc = (self.ROOT / ".coveragerc").read_text(encoding="utf-8")
        floor = re.search(r"^fail_under = (\d+)", rc, re.MULTILINE)
        self.assertIsNotNone(floor)
        self.assertGreaterEqual(int(floor.group(1)), 90)

    def test_ci_tools_stay_out_of_the_image(self):
        dockerfile = (self.ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("requirements-ci", dockerfile)


class RepositoryTests(unittest.TestCase):
    def test_this_repository_passes(self):
        self.assertEqual(cr.run(Path(__file__).resolve().parent.parent), [])


if __name__ == "__main__":
    unittest.main()

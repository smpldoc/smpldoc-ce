"""CI pins and the interpreter. CI and the image use the same Python, every image CI pulls is pinned by digest
from a registry that needs no login, and no workflow reads a registry secret."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
DEPLOY = (WORKFLOWS / "deploy.yml").read_text()
RELEASE = (WORKFLOWS / "release.yml").read_text()
DOCKERFILE = (ROOT / "Dockerfile").read_text()
DEPENDABOT = (ROOT / ".github" / "dependabot.yml").read_text()
BASE = re.search(r"(?m)^FROM (\S+)", DOCKERFILE).group(1)


def job(workflow, name):
    start = workflow.index(f"\n  {name}:")
    nxt = re.search(r"\n  [a-z_-]+:\n", workflow[start + 1:])
    return workflow[start:start + 1 + nxt.start()] if nxt else workflow[start:]


def image_python():
    return re.search(r"/python:(\d+\.\d+)-", BASE).group(1)


class BaseImageTest(unittest.TestCase):
    def test_the_base_image_comes_from_a_registry_that_needs_no_login(self):
        self.assertRegex(BASE, r"^public\.ecr\.aws/docker/library/python:3\.15-slim-trixie@sha256:[0-9a-f]{64}$")

    def test_its_comment_says_why_the_readers_are_there_without_a_roadmap_step(self):
        self.assertNotIn("ROADMAP", DOCKERFILE)
        self.assertIn("Poppler", DOCKERFILE)
        self.assertIn("Tesseract", DOCKERFILE)


class SameInterpreterTest(unittest.TestCase):
    def test_every_workflow_tests_on_the_python_the_image_ships(self):
        versions = re.findall(r"python-version: \"([0-9.]+)\"", DEPLOY + RELEASE)
        self.assertEqual(len(versions), 2, versions)
        self.assertEqual(set(versions), {image_python()})

    def test_the_whole_unit_suite_runs_inside_the_built_image(self):
        for name, part, image in (("deploy container", job(DEPLOY, "container"), "smpldoc-ce:ci"),
                                  ("release test", job(RELEASE, "test"), "smpldoc-ce:release-test")):
            with self.subTest(name):
                step = re.search(r"docker run [^\n]*(?:\\\n[^\n]*)*-m unittest discover -s tests -t \.", part)
                self.assertIsNotNone(step, "no step runs the whole suite in the image")
                step = step.group(0)
                for needle in ("--read-only", "--cap-drop ALL", "no-new-privileges", ":ro", image,
                               "SMPLDOC_TEST_READER=required"):
                    self.assertIn(needle, step)

    def test_dependabot_never_moves_the_interpreter_to_a_new_minor_or_major(self):
        docker = DEPENDABOT[DEPENDABOT.index("package-ecosystem: docker"):]
        self.assertRegex(docker, r"ignore:\n\s+- dependency-name: \"?python\"?\n\s+update-types:")
        self.assertIn("version-update:semver-minor", docker)
        self.assertIn("version-update:semver-major", docker)
        self.assertNotIn("semver-patch", docker)


class NoRegistrySecretTest(unittest.TestCase):
    def test_no_workflow_logs_in_to_docker_hub_or_reads_its_secrets(self):
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            with self.subTest(path.name):
                self.assertNotIn("DOCKERHUB", text)
                self.assertNotIn("docker login", text)

    def test_the_test_workflow_reads_no_secret_at_all(self):
        self.assertEqual(re.findall(r"secrets\.\w+", DEPLOY), [])


class KindNodeImageTest(unittest.TestCase):
    def test_the_cluster_node_image_is_pinned_by_digest_without_a_login(self):
        kube = job(DEPLOY, "kubernetes")
        node = re.search(r"kind create cluster (?:[^\n]*\\\n)*?[^\n]*--image (\S+)", kube)
        self.assertIsNotNone(node, "kind must be told which node image to use")
        self.assertRegex(node.group(1), r"^mirror\.gcr\.io/kindest/node:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")
        self.assertNotIn("nothing is downloaded", kube)


class ReleaseGateMatchesPullRequestsTest(unittest.TestCase):
    def test_the_release_test_job_lints_and_keeps_the_coverage_floor(self):
        test = job(RELEASE, "test")
        self.assertIn("python -m pip install --require-hashes --no-deps -r requirements-ci.txt", test)
        self.assertIn("ruff check", test)
        self.assertIn("python -B -m coverage run -m unittest discover -s tests -t .", test)
        self.assertIn("python -m coverage report", test)


if __name__ == "__main__":
    unittest.main()

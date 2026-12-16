"""Decision 0007: the test workflow may log in to Docker Hub with an optional read-only token, only to
pull the base image. The release workflow never does, and the token never reaches a command line."""
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


class DockerHubLoginTest(unittest.TestCase):
    def setUp(self):
        self.deploy = (WORKFLOWS / "deploy.yml").read_text()

    def test_only_the_two_docker_hub_secrets_and_only_in_the_test_workflow(self):
        self.assertEqual(sorted(set(re.findall(r"secrets\.([A-Z_]+)", self.deploy))), ["DOCKERHUB_TOKEN", "DOCKERHUB_USERNAME"])
        for other in WORKFLOWS.glob("*.yml"):
            if other.name != "deploy.yml":
                self.assertNotIn("DOCKERHUB", other.read_text(), other.name)

    def test_every_build_logs_in_first_and_falls_back_to_anonymous(self):
        builds = self.deploy.count("docker build ")
        self.assertEqual(self.deploy.count("--password-stdin"), builds)
        self.assertEqual(self.deploy.count("pulling the base image anonymously"), builds)
        for login in re.finditer(r"Log in to Docker Hub.*?\n      - name: Build the image", self.deploy, re.S):
            step = login.group(0)
            self.assertIn('if [ -n "$DOCKERHUB_TOKEN" ] && [ -n "$DOCKERHUB_USERNAME" ]', step)
            self.assertNotRegex(step.split("run:", 1)[1], r"\$\{\{\s*secrets")  # only through env, never in the script

    def test_it_still_never_publishes(self):
        self.assertNotRegex(self.deploy, r"docker push|packages: write|id-token: write")


if __name__ == "__main__":
    unittest.main()

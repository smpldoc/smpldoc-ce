"""The self-hosting guide stays true to the code: it is linked, it links the container before it
starts it, and every command it shows exists."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "SELF_HOST.md").read_text()
USAGE = (ROOT / "smpldoc" / "main.py").read_text()


class SelfHostGuideTest(unittest.TestCase):
    def test_it_is_linked_from_the_readme_and_the_docs_index(self):
        self.assertIn("docs/SELF_HOST.md", (ROOT / "README.md").read_text())
        self.assertIn("(SELF_HOST.md)", (ROOT / "docs" / "README.md").read_text())

    def test_it_links_the_container_before_starting_it(self):
        self.assertLess(GUIDE.index("smpldoc link"), GUIDE.index("docker compose up -d"))

    def test_every_command_it_shows_exists(self):
        commands = set(re.findall(r"docker compose run --rm smpldoc ([a-z-]+)", GUIDE))
        self.assertTrue({"link", "jobs", "check-config"} <= commands, commands)
        for command in commands:
            self.assertRegex(USAGE, rf"[\[|] {re.escape(command)}\b", command)

    def test_the_example_runs_the_released_image_by_digest(self):
        compose = (ROOT / "compose.yaml").read_text()
        image = re.search(r"^\s+image: (\S+)$", compose, re.M).group(1)
        m = re.fullmatch(r"ghcr\.io/smpldoc/smpldoc-ce:(\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}", image)
        self.assertIsNotNone(m, image)
        # A released version: the image exists only after the release, so this lags __version__ by one PR.
        self.assertRegex((ROOT / "CHANGELOG.md").read_text(), rf"## \[{re.escape(m.group(1))}\] - \d{{4}}-\d{{2}}-\d{{2}}")
        self.assertNotRegex(compose, r"^\s+build:", "the example runs the signed image, not a local build")
        self.assertIn(image.split("@")[1], GUIDE, "the guide names the same digest")

    def test_it_downloads_the_compose_file_that_names_the_digest(self):
        # The tag's own copy predates the digest (it is written after the image exists), so fetch main's.
        url = re.search(r"curl -fsSLO (\S+compose\.yaml)", GUIDE).group(1)
        self.assertEqual(url, "https://raw.githubusercontent.com/smpldoc/smpldoc-ce/main/compose.yaml")

    def test_it_shows_how_to_check_the_signature_before_running(self):
        self.assertIn("cosign verify ghcr.io/smpldoc/smpldoc-ce@sha256:", GUIDE)
        self.assertLess(GUIDE.index("cosign verify"), GUIDE.index("docker compose up -d"))

    def test_it_never_asks_anyone_to_paste_a_token(self):
        self.assertNotRegex(GUIDE, r"smpl_[A-Za-z0-9_-]{8,}")
        self.assertNotIn("SMPLDOC_RELAY_TOKEN=", GUIDE)


if __name__ == "__main__":
    unittest.main()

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

    def test_it_never_asks_anyone_to_paste_a_token(self):
        self.assertNotRegex(GUIDE, r"smpl_[A-Za-z0-9_-]{8,}")
        self.assertNotIn("SMPLDOC_RELAY_TOKEN=", GUIDE)


if __name__ == "__main__":
    unittest.main()

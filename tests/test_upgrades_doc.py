"""The upgrade guide stays true to the code and to the safety rules: it is linked, it checks the
signature before switching, it keeps the previous digest for rollback, every command it shows
exists, and it describes only what is built."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = (ROOT / "docs" / "UPGRADES.md").read_text()
USAGE = (ROOT / "smpldoc" / "main.py").read_text()


class UpgradeGuideTest(unittest.TestCase):
    def test_it_is_linked_from_the_docs_index_the_self_host_guide_and_the_ai_guide(self):
        self.assertIn("(UPGRADES.md)", (ROOT / "docs" / "README.md").read_text())
        self.assertIn("(UPGRADES.md)", (ROOT / "docs" / "SELF_HOST.md").read_text())
        self.assertIn("(UPGRADES.md)", (ROOT / "docs" / "AI_SETUP.md").read_text())

    def test_it_records_the_decision(self):
        self.assertIn("decisions/0006-upgrades-by-safe-restart.md", GUIDE)
        self.assertTrue((ROOT / "docs" / "decisions" / "0006-upgrades-by-safe-restart.md").exists())

    def test_it_checks_the_signature_and_saves_the_previous_digest_before_switching(self):
        switch = GUIDE.index("docker compose up -d")
        self.assertLess(GUIDE.index("cosign verify"), switch)
        self.assertLess(GUIDE.index("SMPLDOC_IMAGE_PREVIOUS"), switch)
        self.assertIn("## Roll back", GUIDE)

    def test_every_command_it_shows_exists(self):
        commands = set(re.findall(r"docker compose (?:-f \S+ )?run --rm smpldoc ([a-z-]+)", GUIDE))
        self.assertTrue(commands)
        for command in commands:
            self.assertIn(command, USAGE, f"{command} is not a command of this version")

    def test_it_describes_only_what_is_built(self):
        for words in ("being built", "Planned", "planned", "Not built"):
            self.assertNotIn(words, GUIDE)

    def test_the_canary_and_report_sections_say_what_they_do(self):
        self.assertIn("## After the switch", GUIDE)
        self.assertIn("## Report a problem", GUIDE)
        self.assertIn("SD-UPG-101", GUIDE)
        self.assertIn("run --rm smpldoc report", GUIDE)
        self.assertIn("never rolls back on its own", GUIDE)

    def test_the_upgrade_test_says_what_it_checks(self):
        section = GUIDE[GUIDE.index("## How upgrades are tested"):]
        for words in ("scripts/upgrade_test.py", "last three releases", "Roll back", "preflight"):
            self.assertIn(words, section)
        self.assertTrue((ROOT / "scripts" / "upgrade_test.py").exists())

    def test_preflight_runs_before_the_switch_in_both_paths(self):
        for switch in ("**Switch.**", "compose.yaml up -d"):
            at = GUIDE.index(switch)
            self.assertLess(GUIDE.rindex("run --rm smpldoc preflight", 0, at), at)

    def test_the_feature_level_section_shows_the_command_and_its_limit(self):
        self.assertIn("## Feature level", GUIDE)
        self.assertIn("run --rm smpldoc feature-level raise", GUIDE)
        self.assertIn("never lowered", GUIDE)
        self.assertIn("SD-STORE-105", GUIDE)

    def test_every_page_it_links_to_exists(self):
        targets = re.findall(r"\]\(([^)#]+\.md)", GUIDE)
        self.assertGreaterEqual(len(targets), 5)
        for target in targets:
            self.assertTrue((ROOT / "docs" / target).resolve().exists(), target)

    def test_it_never_suggests_a_tool_that_updates_on_its_own(self):
        self.assertNotRegex(GUIDE, r"(?i)watchtower")
        self.assertIn("never updates itself", GUIDE)


if __name__ == "__main__":
    unittest.main()

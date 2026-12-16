"""The upgrade guide stays true to the code and to the safety rules: it is linked, it checks the
signature before switching, it keeps the previous digest for rollback, every command it shows
exists, and it never marks a planned part as built."""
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

    def test_planned_parts_are_marked_planned(self):
        planned = [line for line in GUIDE.splitlines() if line.startswith("|") and "| Planned" in line]
        for line in planned:
            self.assertNotIn("Built", line)

    def test_the_canary_and_report_sections_say_what_they_do(self):
        self.assertIn("## After the switch", GUIDE)
        self.assertIn("## Report a problem", GUIDE)
        self.assertIn("SD-UPG-101", GUIDE)
        self.assertIn("run --rm smpldoc report", GUIDE)
        self.assertIn("never rolls back on its own", GUIDE)

    def test_the_upgrade_test_is_built_and_says_what_it_checks(self):
        line = next(line for line in GUIDE.splitlines() if line.startswith("| Upgrade test on every pull request"))
        self.assertIn("| Built", line)
        self.assertIn("## How upgrades are tested", GUIDE)
        self.assertIn("scripts/upgrade_test.py", GUIDE)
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

    def test_parts_marked_built_link_a_guide_that_exists(self):
        built = [line for line in GUIDE.splitlines() if line.startswith("|") and "| Built" in line]
        self.assertGreaterEqual(len(built), 3)
        for line in built:
            guides = re.findall(r"\]\(([A-Z_]+\.md)\)", line)
            self.assertTrue(guides, f"a built part names no guide: {line}")
            for guide in guides:
                self.assertTrue((ROOT / "docs" / guide).exists(), guide)

    def test_it_never_suggests_a_tool_that_updates_on_its_own(self):
        self.assertNotRegex(GUIDE, r"(?i)watchtower")
        self.assertIn("never updates itself", GUIDE)


if __name__ == "__main__":
    unittest.main()

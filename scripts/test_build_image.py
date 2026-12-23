import re
import unittest
from pathlib import Path

import build_image as b

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


class BuildImage(unittest.TestCase):
    def build(self, refused, build_code=0):
        """refused: how many pulls are refused before one works."""
        self.calls, self.slept, self.file = [], [], None

        def run(command, text=None):
            self.calls.append(command)
            if command[1] == "pull":
                return int(sum(c[1] == "pull" for c in self.calls) <= refused)
            self.file = text
            return build_code
        return b.build("x:ci", DOCKERFILE, run, self.slept.append)

    def test_the_first_registry_answers(self):
        self.assertEqual(self.build(0), 0)
        self.assertEqual((len(self.calls), self.file), (2, DOCKERFILE))

    def test_docker_hub_is_asked_next_for_the_same_digest(self):
        self.assertEqual(self.build(1), 0)
        digests = {re.search("sha256:[0-9a-f]{64}", c[-1])[0] for c in self.calls[:2]}
        self.assertEqual(len(digests), 1)
        self.assertIn(f"FROM {b.HUB}python:", self.file)
        self.assertIn(digests.pop(), self.file)
        self.assertEqual(self.slept, [0])

    def test_when_both_refuse_it_waits_and_then_gives_up(self):
        self.assertEqual(self.build(2), 0)
        self.assertEqual(self.slept, [0, 15])
        self.assertEqual(self.build(99), 1)
        self.assertEqual((self.slept, self.file), (list(b.WAITS), None))

    def test_a_failed_build_is_not_tried_again(self):
        self.assertEqual(self.build(0, build_code=1), 1)
        self.assertEqual(len(self.calls), 2)

    def test_a_base_without_a_digest_is_refused(self):
        self.assertEqual(b.build("x", "FROM python:3.15\n", None), 2)

    def test_ci_builds_only_this_way(self):
        ci = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        self.assertEqual(ci.count("python3 -B scripts/build_image.py smpldoc-ce:ci"), 2)
        self.assertNotIn("docker build", ci)

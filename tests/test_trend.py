"""Reading going badly is said on /health and counted in /metrics (docs/OPERATIONS.md, "Documents that cannot be read"),
and docs/EVENTS.md and the example alert rules match the code."""
import re
import unittest
from pathlib import Path

from smpldoc.domain.trend import ReadingTrend
from smpldoc.health import Health
from smpldoc.metrics import Metrics
from tests.test_error_codes import literal_keys, log_calls

ROOT = Path(__file__).resolve().parent.parent
GOOD = {"event": "document.read", "component": "engine.extract", "level": "debug"}


def bad(reason="unreadable"):
    return {"event": "document.unread", "component": "engine.extract", "level": "warn", "code": "SD-READ-103", "reason": reason}


class ReadingTrendTest(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.trend = ReadingTrend(wall=lambda: self.now[0])
        self.health = Health(wall=lambda: self.now[0])
        self.health.watch("engine.extract", self.trend.problem, only=False)

    def see(self, *lines):
        for line in lines:
            self.trend.observe(line)
            self.health.observe(line)

    def part(self):
        p = self.health.snapshot()["engine.extract"]
        return p["status"], p["code"]

    def test_a_few_unreadable_files_are_not_the_readers_trouble(self):
        self.see(*[bad()] * 4)
        self.assertIsNone(self.trend.problem())
        self.assertNotEqual(self.part()[0], "degraded")

    def test_five_of_the_last_twenty_are_said_until_newer_ones_can_be_read(self):
        self.see(*[bad("timeout")] * 5, *[GOOD] * 15)
        self.assertEqual(self.part(), ("degraded", "SD-READ-104"))
        self.see(GOOD)  # the oldest bad one leaves the last twenty
        self.assertEqual(self.part(), ("ok", None))

    def test_a_day_later_it_is_over(self):
        self.see(*[bad()] * 5)
        self.now[0] += 86401
        self.assertIsNone(self.trend.problem())

    def test_a_locked_or_too_large_file_is_not_counted(self):
        for reason in ("encrypted", "too-large", "too-many-pages"):
            self.see(*[bad(reason)] * 5)
        self.assertIsNone(self.trend.problem())

    def test_a_job_that_failed_reading_is_still_said_when_the_trend_is_good(self):
        self.see({"component": "engine.extract", "event": "step.failed", "level": "error", "code": "SD-READ-102"})
        self.assertEqual(self.part(), ("degraded", "SD-READ-102"))


class CountsTest(unittest.TestCase):
    def test_every_code_and_result_starts_at_zero_and_is_counted(self):
        m = Metrics()
        text = m.render()
        self.assertIn('smpldoc_problems_total{code="SD-PLUG-102",level="error"} 0', text)
        self.assertIn('smpldoc_documents_total{result="timeout"} 0', text)
        for line in (GOOD, bad("timeout"), {"event": "step.failed", "code": "SD-SEND-102"}, {"event": "x", "code": "made-up"},
                     bad("made-up")):
            m.observe(line)
        text = m.render()
        for want in ('smpldoc_documents_total{result="read"} 1', 'smpldoc_documents_total{result="timeout"} 1',
                     'smpldoc_problems_total{code="SD-READ-103",level="warn"} 2', 'smpldoc_problems_total{code="SD-SEND-102",level="error"} 1'):
            self.assertIn(want, text)
        self.assertNotIn("made-up", text)


class DocsTest(unittest.TestCase):
    def test_events_md_lists_exactly_the_events_in_the_code(self):
        listed = {name for line in (ROOT / "docs" / "EVENTS.md").read_text().splitlines() if line.startswith("| `")
                  for name in re.findall(r"`([^`]+)`", line.split("|")[1])}
        self.assertEqual(listed, {literal_keys(d)["event"] for _p, _l, d in log_calls()})

    def test_the_example_rules_use_only_numbers_the_container_gives(self):
        text = Metrics(waiting=lambda: 1, health=Health(), features={"a": "1"}).render()
        given = set(re.findall(r"(?m)^# TYPE (\S+)", text))
        rules = (ROOT / "deploy" / "monitoring" / "smpldoc-rules.yaml").read_text()
        used = set(re.findall(r"\bsmpldoc_[a-z_]+", rules))
        self.assertGreaterEqual(len(used), 5)
        self.assertLessEqual(used, given)
        self.assertEqual(len(re.findall(r"- alert:", rules)), len(re.findall(r"expr:", rules)))

    def test_the_dashboard_uses_only_numbers_the_container_gives(self):
        import json
        text = Metrics(waiting=lambda: 1, health=Health(), features={"a": "1"}).render()
        given = set(re.findall(r"(?m)^# TYPE (\S+)", text))
        board = json.loads((ROOT / "deploy" / "monitoring" / "smpldoc-dashboard.json").read_text())
        used = {m for p in board["panels"] for t in p["targets"] for m in re.findall(r"\bsmpldoc_[a-z_]+", t["expr"])}
        self.assertGreaterEqual(len(used), 6)
        self.assertLessEqual(used, given)

    def test_healthy_is_the_answer_as_a_number(self):
        health = Health()
        self.assertIn("\nsmpldoc_healthy 1\n", Metrics(health=health).render())
        health.expect(lambda: False)
        self.assertIn("\nsmpldoc_healthy 0\n", Metrics(health=health).render())


if __name__ == "__main__":
    unittest.main()

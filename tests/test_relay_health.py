"""The opt-in health report to the relay (docs/RELAY_PROTOCOL.md, "Health report"): with
SMPLDOC_RELAY_HEALTH=on the container tells the relay it already uses which parts work, so the
person's account page there can name a broken part. Part names, states and codes only."""
import io
import json
import os
import tempfile
import threading
import time
import unittest

from smpldoc.adapters.relay_pull import RelayError, RelayPull
from smpldoc.config import ConfigError, load
from smpldoc.health import PARTS, Health
from smpldoc.relay_health import EVERY, HealthReporter
from tests.fake_relay import FakeRelay

BASE = {"SMPLDOC_RELAY_URL": "https://relay.example.com", "SMPLDOC_RELAY_TOKEN": "s3cret-token"}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ConfigTest(unittest.TestCase):
    def test_it_is_off_unless_turned_on(self):
        self.assertFalse(load(BASE).relay_health)
        self.assertTrue(load({**BASE, "SMPLDOC_RELAY_HEALTH": "on"}).relay_health)
        self.assertFalse(load({**BASE, "SMPLDOC_RELAY_HEALTH": "off"}).relay_health)

    def test_only_on_or_off(self):
        with self.assertRaises(ConfigError):
            load({**BASE, "SMPLDOC_RELAY_HEALTH": "yes"})

    def test_it_needs_the_relay_as_the_mail_source(self):
        s3 = {"SMPLDOC_S3_BUCKET": "my-inbox", "SMPLDOC_S3_REGION": "us-east-1", "SMPLDOC_RELAY_HEALTH": "on"}
        with self.assertRaisesRegex(ConfigError, "relay"):
            load(s3)


class ReportTest(unittest.TestCase):
    def test_it_holds_part_names_states_and_codes_only(self):
        clock = Clock()
        health = Health(clock=clock, wall=lambda: 1_800_000_000, version="9.9.9", off=["ui.portal"])
        health.observe({"component": "engine.deliver", "level": "error", "code": "SD-SEND-101",
                        "error": "SMTPAuthenticationError", "company": "acme", "to": "a@b.test"})
        health.observe({"component": "engine.runner", "event": "cycle", "level": "info"})
        report = health.report()
        self.assertEqual(set(report), {"version", "parts"})
        self.assertEqual(report["version"], "9.9.9")
        self.assertEqual(set(report["parts"]), set(PARTS))
        self.assertEqual(report["parts"]["engine.deliver"], {"status": "degraded", "code": "SD-SEND-101"})
        self.assertEqual(report["parts"]["engine.runner"], {"status": "ok", "code": None})
        self.assertEqual(report["parts"]["ui.portal"], {"status": "off", "code": None})
        text = json.dumps(report)
        for private in ("acme", "a@b.test", "SMTPAuthenticationError", "Forwarding", "since"):
            self.assertNotIn(private, text)


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.relay = FakeRelay()
        self.addCleanup(self.relay.close)

    def test_it_posts_json_to_the_configured_relay_with_the_pull_token(self):
        RelayPull(self.relay.url, "tok").report_health({"version": "1", "parts": {}})
        self.assertEqual(self.relay.health_reports, [("application/json", {"version": "1", "parts": {}})])
        self.assertIn(("POST", "/v1/health", "Bearer tok"), self.relay.seen)

    def test_a_refusal_is_a_relay_error(self):
        with self.assertRaises(RelayError):
            RelayPull(self.relay.url, "wrong").report_health({"version": "1", "parts": {}})


class ReporterTest(unittest.TestCase):
    def setUp(self):
        self.clock, self.sent, self.logs = Clock(), [], []
        self.health = Health(clock=self.clock, version="9.9.9")
        self.reporter = HealthReporter(self.health, self.sent.append, self.logs.append, clock=self.clock)

    def test_it_sends_at_once_then_no_more_than_every_ten_minutes(self):
        self.assertEqual(EVERY, 600)
        self.reporter.tick()
        self.reporter.tick()
        self.clock.now += EVERY - 1
        self.reporter.tick()
        self.assertEqual(len(self.sent), 1)
        self.clock.now += 1
        self.reporter.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], self.health.report())

    def test_a_failed_send_is_logged_by_class_only_waits_its_turn_and_marks_no_part(self):
        def refuse(_):
            raise RelayError("relay answered 500 secret detail")
        reporter = HealthReporter(self.health, refuse, self.logs.append, clock=self.clock)
        reporter.tick()
        reporter.tick()
        self.assertEqual(len(self.logs), 1)
        (line,) = self.logs
        self.assertEqual((line["component"], line["event"], line["level"], line["code"], line["error"]),
                         ("engine.health_report", "health_report_failed", "warn", "SD-MAIL-104", "RelayError"))
        self.assertNotIn("secret detail", json.dumps(line))
        self.health.observe(line)
        self.assertEqual({p["status"] for p in self.health.snapshot().values()}, {"unknown"})

    def test_any_other_failure_never_stops_the_container(self):
        def broken(_):
            raise ValueError("boom")
        HealthReporter(self.health, broken, self.logs.append, clock=self.clock).tick()
        self.assertEqual(self.logs[0]["error"], "ValueError")


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EndToEndTest(unittest.TestCase):
    def run_container(self, extra):
        from smpldoc.main import main
        relay = FakeRelay()
        self.addCleanup(relay.close)
        with tempfile.TemporaryDirectory() as d:
            env = {"SMPLDOC_DATA_DIR": os.path.join(d, "data"), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
                   "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(free_port()), "SMPLDOC_PORTAL": "off", **extra}
            stop, result = threading.Event(), []
            t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop)))
            t.start()
            try:
                deadline = time.time() + 10
                while time.time() < deadline and not relay.health_reports and len(relay.seen) < 3:
                    time.sleep(0.1)
                time.sleep(0.5)
            finally:
                stop.set()
                t.join(15)
            self.assertEqual(result, [0])
            return relay

    def test_on_the_running_container_reports_once_at_start(self):
        relay = self.run_container({"SMPLDOC_RELAY_HEALTH": "on"})
        self.assertEqual(len(relay.health_reports), 1)
        self.assertEqual(set(relay.health_reports[0][1]["parts"]), set(PARTS))

    def test_off_it_never_calls(self):
        relay = self.run_container({})
        self.assertEqual(relay.health_reports, [])
        self.assertNotIn("/v1/health", [path for _, path, _ in relay.seen])


if __name__ == "__main__":
    unittest.main()

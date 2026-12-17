"""The log line standard (docs/OPERATIONS.md): one JSON object per line, in a lane, from a named part,
with a listed code on every warning and error, and never anything that came from mail."""
import io
import json
import unittest

from smpldoc.logs import Log, LogProblem


def lines(buf):
    return [json.loads(line) for line in buf.getvalue().splitlines()]


class LogLineTest(unittest.TestCase):
    def log(self, **kw):
        buf = io.StringIO()
        return buf, Log(buf.write, version="9.9.9", clock=lambda: "2026-12-14T10:00:00Z", **kw)

    def test_a_line_has_time_level_lane_part_event_and_version(self):
        buf, log = self.log()
        log({"lane": "engine", "component": "engine.mail_in", "event": "relay_waiting", "seconds": 60})
        self.assertEqual(lines(buf), [{"ts": "2026-12-14T10:00:00Z", "level": "info", "lane": "engine",
                                       "component": "engine.mail_in", "event": "relay_waiting", "version": "9.9.9",
                                       "seconds": 60}])

    def test_a_warning_carries_its_code(self):
        buf, log = self.log()
        log({"lane": "engine", "component": "engine.mail_in", "event": "relay_error", "level": "warn",
             "code": "SD-MAIL-101", "error": "RelayError"})
        self.assertEqual(lines(buf)[0]["code"], "SD-MAIL-101")
        self.assertEqual(lines(buf)[0]["level"], "warn")

    def test_debug_lines_are_written_only_at_debug(self):
        buf, log = self.log()
        log({"lane": "engine", "component": "engine.extract", "event": "step.ok", "level": "debug", "ms": 12})
        self.assertEqual(buf.getvalue(), "")
        buf, log = self.log(level="debug")
        log({"lane": "engine", "component": "engine.extract", "event": "step.ok", "level": "debug", "ms": 12})
        self.assertEqual(lines(buf)[0]["ms"], 12)

    def test_strict_mode_refuses_every_broken_line(self):
        _, log = self.log(strict=True)
        bad = [
            {"lane": "worker", "component": "worker.x", "event": "e"},                      # unknown lane
            {"lane": "engine", "component": "ui.portal", "event": "e"},                     # part outside its lane
            {"lane": "engine", "component": "engine.x"},                                    # no event
            {"lane": "engine", "component": "engine.x", "event": "e", "level": "loud"},     # unknown level
            {"lane": "engine", "component": "engine.x", "event": "e", "level": "error"},    # error without a code
            {"lane": "engine", "component": "engine.x", "event": "e", "level": "warn", "code": "SD-NOPE-999"},
            {"lane": "engine", "component": "engine.x", "event": "e", "subject": "Invoice 42"},  # mail content
            {"lane": "engine", "component": "engine.x", "event": "e", "password": "x"},
        ]
        for fields in bad:
            with self.assertRaises(LogProblem, msg=fields):
                log(fields)

    def test_outside_tests_a_broken_line_is_still_written_without_the_risky_parts(self):
        buf, log = self.log()
        log({"lane": "engine", "component": "engine.x", "event": "e", "level": "error", "sender": "a@b.test",
             "subject": "Invoice 42", "n": 1})
        line = lines(buf)[0]
        self.assertNotIn("sender", line)
        self.assertNotIn("Invoice", json.dumps(line))
        self.assertEqual(line["dropped"], ["sender", "subject"])
        self.assertEqual(line["log_problem"], "error without a listed code")
        self.assertEqual(line["n"], 1)

    def test_a_field_cannot_overwrite_the_standard_ones(self):
        buf, log = self.log()
        log({"lane": "ui", "component": "ui.portal", "event": "e", "version": "0.0.0", "ts": "then"})
        self.assertEqual(lines(buf)[0]["version"], "9.9.9")
        self.assertEqual(lines(buf)[0]["ts"], "2026-12-14T10:00:00Z")


if __name__ == "__main__":
    unittest.main()

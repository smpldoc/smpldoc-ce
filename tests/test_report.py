"""`report` (docs/UPGRADES.md, "Report a problem"): one support file for a bug report. It is built from an
allowlist, so nothing from mail, no name, no company, no setting value that could identify someone and
no secret ever reaches it, whatever the data folder or the log holds."""
import io
import json
import os
import tempfile
import unittest

from smpldoc import __version__
from smpldoc.config import load
from smpldoc.main import _open, main

PRIVATE = ("acme-private-co", "Acme Private Co", "Invoice for Jane Roe", "jane.roe@private.test", "sd_live_TOPSECRET99",
           "smtp-pass-123", "ap@private.test", "roe-pattern", "relay.private.test")


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        secret = os.path.join(tempfile.mkdtemp(), "smtp_password")
        with open(secret, "w") as f:
            f.write("smtp-pass-123")
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_RELAY_URL": "https://relay.private.test",
                    "SMPLDOC_RELAY_TOKEN": "sd_live_TOPSECRET99", "SMPLDOC_SMTP_HOST": "smtp.example.com",
                    "SMPLDOC_MAIL_FROM": "smpldoc@example.com", "SMPLDOC_SMTP_USER": "ap@private.test",
                    "SMPLDOC_SMTP_PASSWORD_FILE": secret, "SMPLDOC_READER": "off", "SMPLDOC_BATCH": "25"}

    def fill(self):
        store = _open(load(self.env, need_relay=False))
        c = store.add_company("acme-private-co", "Acme Private Co")
        store.create_job(c.id, "s1", "jane.roe@private.test", "Invoice for Jane Roe", "raw/1", "held", [])
        job, _ = store.create_job(c.id, "s2", "jane.roe@private.test", "Invoice for Jane Roe", "raw/2", "received", [])
        store.set_status(c.id, job.id, "failed", error="roe-pattern broke")
        store.add_event(c.id, job.id, "extract", "failed", 3, "could not read Invoice for Jane Roe")
        store.close()

    def report(self, *args, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(["report", *args], self.env, out=out, err=err, stdin=stdin)
        return code, out.getvalue(), err.getvalue()

    def test_it_holds_versions_counts_and_checks_and_nothing_private(self):
        self.fill()
        code, raw, err = self.report()
        self.assertEqual(code, 0, err)
        for text in PRIVATE:
            self.assertNotIn(text, raw)
        r = json.loads(raw)
        self.assertEqual(r["version"], __version__)
        self.assertIn("runner", r["features"])
        self.assertEqual(r["setup"]["companies"], 1)
        self.assertEqual(r["setup"]["jobs"], {"held": 1, "failed": 1})
        self.assertEqual(r["setup"]["mail_source"], "relay")
        self.assertTrue(r["setup"]["relay_linked"])
        self.assertIn("SMPLDOC_RELAY_TOKEN", r["settings"]["set"])
        self.assertIn("SMPLDOC_SMTP_PASSWORD_FILE", r["settings"]["set"])
        self.assertEqual(r["settings"]["values"], {"SMPLDOC_READER": "off", "SMPLDOC_BATCH": "25"})
        self.assertEqual(r["steps_last_7_days"], {"extract": {"failed": 1}})
        self.assertIn(r["preflight"]["result"], ("pass", "warn", "fail"))
        self.assertTrue({c["check"] for c in r["preflight"]["checks"]} >= {"journal", "rebuild", "rules"})
        self.assertEqual(r["upgrade"]["canary"], "none")
        self.assertIn("left_out", r)
        self.assertEqual(r["logs"], "not given")

    def test_log_lines_keep_only_safe_fields_and_count_the_codes(self):
        lines = [
            json.dumps({"ts": "2026-12-15T10:00:00.000Z", "level": "warn", "lane": "engine", "component": "engine.mail_in",
                        "event": "relay_error", "code": "SD-MAIL-101", "error": "URLError", "version": "0.1.2",
                        "subject": "Invoice for Jane Roe", "trace": "job_1", "company": "acme-private-co"}),
            "Traceback (most recent call last): jane.roe@private.test",
            json.dumps({"ts": "2026-12-15T10:01:00.000Z", "level": "warn", "lane": "engine", "component": "engine.mail_in",
                        "event": "relay_error", "code": "SD-MAIL-101", "error": "jane.roe@private.test"}),
            json.dumps({"ts": "2026-12-15T10:02:00.000Z", "level": "info", "lane": "engine", "component": "engine.runner",
                        "event": "cycle", "completed": 2, "failed": 0}),
        ]
        code, raw, err = self.report("--logs", "-", stdin=io.StringIO("\n".join(lines) + "\n"))
        self.assertEqual(code, 0, err)
        for text in PRIVATE:
            self.assertNotIn(text, raw)
        logs = json.loads(raw)["logs"]
        self.assertEqual((logs["read"], logs["kept"], logs["not_json"]), (4, 3, 1))
        self.assertEqual(logs["codes"], {"SD-MAIL-101": 2})
        first, second, third = logs["lines"]
        self.assertEqual(set(first), {"ts", "level", "lane", "component", "event", "code", "error", "version"})
        self.assertEqual(second["error"], "?")  # not a class name: replaced
        self.assertEqual(third["completed"], 2)

    def test_only_the_last_500_log_lines_are_kept(self):
        many = "".join(json.dumps({"level": "info", "lane": "engine", "component": "engine.runner", "event": "cycle",
                                   "completed": i}) + "\n" for i in range(700))
        code, raw, _ = self.report("--logs", "-", stdin=io.StringIO(many))
        logs = json.loads(raw)["logs"]
        self.assertEqual((logs["read"], len(logs["lines"])), (700, 500))
        self.assertEqual(logs["lines"][-1]["completed"], 699)

    def test_it_reads_a_log_file(self):
        path = os.path.join(tempfile.mkdtemp(), "smpldoc.log")
        with open(path, "w") as f:
            f.write(json.dumps({"level": "error", "lane": "ui", "component": "ui.portal", "event": "page_error",
                                "code": "SD-UI-201", "error": "KeyError"}) + "\n")
        code, raw, err = self.report("--logs", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(raw)["logs"]["codes"], {"SD-UI-201": 1})

    def test_it_writes_nothing_to_a_data_folder(self):
        code, raw, err = self.report()
        self.assertEqual(code, 0, err)
        self.assertEqual(os.listdir(self.data), [])
        self.assertEqual(json.loads(raw)["setup"]["jobs"], {})

    def test_with_no_data_folder_nothing_is_running(self):
        self.env["SMPLDOC_DATA_DIR"] = os.path.join(self.data, "not-made-yet")
        code, raw, err = self.report()
        self.assertEqual(code, 0, err)
        self.assertIs(json.loads(raw)["setup"]["running"], False)

    def test_bad_usage(self):
        self.assertEqual(self.report("--logs")[0], 2)
        self.assertEqual(self.report("extra")[0], 2)
        self.assertEqual(self.report("--logs", "/nonexistent/x.log")[0], 1)


if __name__ == "__main__":
    unittest.main()

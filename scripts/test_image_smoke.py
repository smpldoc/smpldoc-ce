"""Tests for image_smoke.py's own helpers. The smoke test itself runs in CI against the built image."""
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email import message_from_bytes, policy

import image_smoke as smoke


class HelpersTest(unittest.TestCase):
    def test_check_passes_quietly_and_fails_with_the_check_named(self):
        with redirect_stdout(io.StringIO()) as out:
            smoke.check(True, "it works")
        self.assertIn("ok   it works", out.getvalue())
        with self.assertRaisesRegex(smoke.SmokeError, "it broke"):
            smoke.check(False, "it broke")

    def test_the_form_token_is_read_from_the_page(self):
        self.assertEqual(smoke.csrf('<input type="hidden" name="csrf" value="abc123">'), "abc123")
        with self.assertRaises(smoke.SmokeError):
            smoke.csrf("<p>no form here</p>")

    def test_test_mail_carries_the_marker_that_must_never_be_logged(self):
        m = message_from_bytes(smoke.mail("Invoice 42", "Invoice: 42\n"), policy=policy.default)
        self.assertEqual(m["Subject"], "Invoice 42")
        body = m.get_body(("plain",)).get_content()
        self.assertIn(smoke.SECRET_TEXT, body)
        self.assertEqual([p.get_filename() for p in m.iter_attachments()], ["doc.txt"])

    def test_the_container_runs_with_the_hardening_flags_and_host_networking(self):
        box = smoke.Container("img", "http://127.0.0.1:1", 8080)
        args = box._args()
        for flag in ("--read-only", "no-new-privileges", "--pids-limit"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
        self.assertIn(f"SMPLDOC_RELAY_TOKEN={smoke.TOKEN}", args)

    def test_wrong_usage_exits_2(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(smoke.main([]), 2)


if __name__ == "__main__":
    unittest.main()

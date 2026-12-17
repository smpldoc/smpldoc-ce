"""Webhooks, the pure part (domain/hooks.py): what an operator may set, what is sent, how it is signed and
what is kept from the answer. A third-party service gets only what the operator chose, and its answer is
untrusted input."""
import hashlib
import hmac
import json
import unittest

from smpldoc.domain.errors import HookBadAnswer, HookError
from smpldoc.domain.hooks import (CALL_LIMIT, MAX_ANSWER_VALUE, WAITS, build_body, call_timeout, next_poll_delay,
                                  poll_headers, read_answer, request_headers, sign, status_address, validate_hook)
from smpldoc.domain.models import Document, FieldValue, Hook, Job

JOB = Job("J1", "c1", "mid:1", "ready", "Billing <billing@vendor.test>", "March invoice", "rk", "",
          "2026-12-14T10:00:00.000+00:00", recipient="acme@in.test")
VALUES = [FieldValue("c1", "J1", "D1", "invoice", "42"), FieldValue("c1", "J1", "D1", "total", "9.50"),
          FieldValue("c1", "J1", "D2", "invoice", "43")]
DOCS = [Document("D0", "c1", "J1", "body.txt", "text/plain", "k0", 20, "body"),
        Document("D1", "c1", "J1", "inv.pdf", "application/pdf", "k1", 1234)]


def hook(**kw):
    args = dict(company_id="c1", name="approvals", url="https://hooks.example.test/in")
    args.update(kw)
    return Hook(**args)


class ValidateTest(unittest.TestCase):
    def test_a_good_hook_with_the_defaults(self):
        self.assertEqual(validate_hook("approvals", "https://hooks.example.test/in"),
                         ("approvals", "https://hooks.example.test/in", (), (), "10s", "hold"))

    def test_every_setting_is_a_choice_from_a_short_list(self):
        self.assertEqual(WAITS, {"none": 10, "10s": 10, "1m": 60, "5m": 300, "24h": 86_400})
        got = validate_hook("n8n", "https://n8n.example.test/webhook/abc?x=1", fields=["invoice", "total"],
                            keep=["status", "result.ref"], wait="1m", on_fail="carry-on")
        self.assertEqual(got, ("n8n", "https://n8n.example.test/webhook/abc?x=1", ("invoice", "total"),
                               ("status", "result.ref"), "1m", "carry-on"))

    def test_plain_http_only_to_this_machine(self):
        for url in ("http://127.0.0.1:5678/hook", "http://localhost/hook", "http://[::1]:8080/x"):
            self.assertEqual(validate_hook("local", url)[1], url)

    def test_bad_settings_are_refused_with_a_reason(self):
        bad = [dict(name="Bad Name"), dict(name=""), dict(url="http://hooks.example.test/in"),
               dict(url="ftp://hooks.example.test/"), dict(url="https://user:pw@hooks.example.test/"),
               dict(url="https:///no-host"), dict(url="https://hooks.example.test/a#frag"),
               dict(url="https://hooks.example.test/a b"), dict(url="https://hooks.example.test/\r\nX: y"),
               dict(url="https://x.test/" + "a" * 2001), dict(wait="2h"), dict(on_fail="retry"),
               dict(keep=["bad key"]), dict(keep=["a.b.c.d.e.f"]), dict(keep=[f"k{i}" for i in range(21)]),
               dict(fields=["a,b"]), dict(fields=["x\ny"]), dict(fields=[""])]
        for change in bad:
            args = dict(name="ok", url="https://hooks.example.test/in")
            args.update(change)
            with self.assertRaises(HookError, msg=str(change)) as caught:
                validate_hook(**args)
            self.assertTrue(str(caught.exception), "the reason is empty")


class WaitTest(unittest.TestCase):
    """The wait is the whole time smpldoc waits for an answer. One call never takes longer than CALL_LIMIT:
    a slow service answers 202 with a status address and smpldoc checks back (docs/INTEGRATIONS.md)."""

    def test_one_call_is_short_whatever_the_wait(self):
        self.assertEqual(CALL_LIMIT, 60)
        self.assertEqual({w: call_timeout(hook(wait=w)) for w in WAITS}, {"none": 10, "10s": 10, "1m": 60, "5m": 60, "24h": 60})

    def test_checks_back_slowly_and_honours_retry_after_within_limits(self):
        self.assertEqual([next_poll_delay(n, None) for n in range(8)], [10, 30, 60, 120, 300, 600, 900, 900])
        self.assertEqual(next_poll_delay(0, "45"), 45)
        self.assertEqual(next_poll_delay(0, "1"), 10, "never faster than every 10 seconds")
        self.assertEqual(next_poll_delay(0, "999999"), 3600, "never slower than every hour")
        self.assertEqual(next_poll_delay(2, "soon"), 60, "an unreadable Retry-After is ignored")


class StatusAddressTest(unittest.TestCase):
    H = hook(url="https://hooks.example.test/in", wait="24h")

    def test_from_the_location_header_or_the_body_resolved_against_the_webhook(self):
        self.assertEqual(status_address(self.H, "/jobs/7", b""), "https://hooks.example.test/jobs/7")
        self.assertEqual(status_address(self.H, "https://hooks.example.test/s/1", b""), "https://hooks.example.test/s/1")
        self.assertEqual(status_address(self.H, None, b'{"status_url": "/s/2"}'), "https://hooks.example.test/s/2")

    def test_none_given_is_none(self):
        self.assertIsNone(status_address(self.H, None, b""))
        self.assertIsNone(status_address(self.H, None, b"not json"))
        self.assertIsNone(status_address(self.H, None, b'{"status_url": 7}'))

    def test_only_on_the_webhook_s_own_host_so_an_answer_cannot_send_us_elsewhere(self):
        for where in ("https://evil.example.test/s/1", "http://hooks.example.test/s/1", "https://hooks.example.test:8443/s",
                      "//evil.example.test/x", "https://user@hooks.example.test/s"):
            with self.assertRaises(HookBadAnswer, msg=where):
                status_address(self.H, where, b"")

    def test_a_check_is_signed_over_the_status_address(self):
        h = poll_headers(JOB, "https://hooks.example.test/s/1", b"s" * 32, 1700000000)
        self.assertEqual(h["Smpldoc-Signature"], sign(b"s" * 32, 1700000000, b"https://hooks.example.test/s/1"))
        self.assertEqual(h["Smpldoc-Job"], "J1")
        self.assertNotIn("Smpldoc-Signature", poll_headers(JOB, "https://hooks.example.test/s/1", None, 1700000000))


class BodyTest(unittest.TestCase):
    def test_the_body_carries_the_job_and_its_values_never_the_file_bytes(self):
        body = json.loads(build_body(JOB, VALUES, DOCS, hook()))
        self.assertEqual(body["smpldoc"], 1)
        self.assertEqual(body["hook"], "approvals")
        self.assertEqual(body["job"], {"id": "J1", "from": "Billing <billing@vendor.test>", "to": "acme@in.test",
                                       "subject": "March invoice", "received_at": "2026-12-14T10:00:00.000+00:00"})
        self.assertEqual(body["values"], {"invoice": "42", "total": "9.50"}, "the first value of a name wins")
        self.assertEqual(body["files"], [{"name": "inv.pdf", "type": "application/pdf", "size": 1234}])

    def test_only_the_chosen_fields_are_sent(self):
        body = json.loads(build_body(JOB, VALUES, DOCS, hook(fields=("total", "missing"))))
        self.assertEqual(body["values"], {"total": "9.50"})

    def test_the_same_job_gives_the_same_bytes(self):
        self.assertEqual(build_body(JOB, VALUES, DOCS, hook()), build_body(JOB, list(VALUES), list(DOCS), hook()))


class SignTest(unittest.TestCase):
    def test_signature_is_hmac_sha256_over_time_dot_body(self):
        body = b'{"a":1}'
        want = hmac.new(b"s" * 32, b"1700000000." + body, hashlib.sha256).hexdigest()
        self.assertEqual(sign(b"s" * 32, 1700000000, body), f"t=1700000000,v1={want}")

    def test_headers_name_the_job_and_carry_a_stable_idempotency_key(self):
        body = build_body(JOB, VALUES, DOCS, hook())
        h = request_headers(JOB, hook(), body, b"s" * 32, 1700000000)
        self.assertEqual(h["Content-Type"], "application/json")
        self.assertTrue(h["User-Agent"].startswith("smpldoc-ce/"))
        self.assertEqual(h["Smpldoc-Job"], "J1")
        self.assertEqual(h["Smpldoc-Signature"], sign(b"s" * 32, 1700000000, body))
        again = request_headers(JOB, hook(), body, b"s" * 32, 1700009999)
        self.assertEqual(h["Idempotency-Key"], again["Idempotency-Key"], "a retry must look like the same call")
        other = request_headers(JOB, hook(), build_body(JOB, VALUES[:1], DOCS, hook()), b"s" * 32, 1700000000)
        self.assertNotEqual(h["Idempotency-Key"], other["Idempotency-Key"], "new values are a new call")

    def test_without_a_secret_nothing_is_signed(self):
        self.assertNotIn("Smpldoc-Signature", request_headers(JOB, hook(), b"{}", None, 1700000000))


class AnswerTest(unittest.TestCase):
    def test_kept_keys_become_values_named_after_the_hook(self):
        answer = json.dumps({"status": "approved", "result": {"ref": 7, "ok": True}, "other": "x"}).encode()
        got = read_answer(hook(keep=("status", "result.ref", "result.ok", "missing")), answer)
        self.assertEqual(got, [("approvals.status", "approved"), ("approvals.result.ref", "7"), ("approvals.result.ok", "true")])

    def test_nothing_is_read_when_nothing_is_kept_or_nobody_waits(self):
        self.assertEqual(read_answer(hook(), b"not json"), [])
        self.assertEqual(read_answer(hook(keep=("status",), wait="none"), b"not json"), [])

    def test_lists_objects_and_nulls_are_not_values(self):
        answer = json.dumps({"a": [1], "b": {"c": 1}, "n": None}).encode()
        self.assertEqual(read_answer(hook(keep=("a", "b", "n")), answer), [])

    def test_long_values_are_cut_and_control_characters_removed(self):
        answer = json.dumps({"s": "a\x1b[31mb" + "x" * 5000}).encode()
        (name, value), = read_answer(hook(keep=("s",)), answer)
        self.assertEqual(len(value), MAX_ANSWER_VALUE)
        self.assertTrue(value.startswith("a [31mb"))

    def test_an_answer_that_is_not_a_json_object_is_a_bad_answer(self):
        for answer in (b"not json", b"[1, 2]", b'"text"', b"\xff\xfe", b""):
            with self.assertRaises(HookBadAnswer, msg=answer):
                read_answer(hook(keep=("status",)), answer)


if __name__ == "__main__":
    unittest.main()

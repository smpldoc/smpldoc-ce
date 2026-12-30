import io
import os
import tempfile
import unittest

from tests.contracts import journaled
from smpldoc.main import main


class AdminCliTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.data = os.path.join(self._d.name, "data")
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        self.assertEqual(self.run_cli("add-company", "acme", "Acme")[0], 0)
        self.store = journaled(os.path.join(self.data, "smpldoc.db"), data_dir=self.data)
        self.addCleanup(self.store.close)
        self.company = self.store.find_company_by_slug("acme")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def ready_job(self, source="s1", subject="March Invoice", **kw):
        job, _ = self.store.create_job(self.company.id, source, "s@x.test", subject, "rk", "received", [])
        self.store.complete_job(self.company.id, job.id, [], **kw)
        return job

    # ---- load
    def finished_job(self, source):
        job, _ = self.store.create_job(self.company.id, source, "s@x.test", "Invoice", "rk", "received", [])
        for step in ("ingest", "extract", "bundle", "rules", "finish"):
            self.store.add_event(self.company.id, job.id, step, "ok")
        return job

    def test_load_reports_jobs_times_capacity_and_an_answer(self):
        for i in range(3):
            self.finished_job(f"s{i}")
        code, out, err = self.run_cli("load", "acme")
        self.assertEqual(code, 0, err)
        self.assertIn("Load over the last 7 days (acme)", out)
        self.assertIn("jobs           3 (0.4 a day)", out)
        self.assertIn("busiest hour 3", out)
        self.assertIn("takes in up to 12000 an hour (SMPLDOC_BATCH=100 every 30s)", out)
        self.assertIn("> a) One container, as it is", out)
        self.assertIn("  b) ", out)
        self.assertIn("  c) ", out)
        self.assertNotIn("Invoice", out)  # counts and times only
        self.assertNotIn("s@x.test", out)

    def test_load_reads_every_company_and_the_settings(self):
        self.finished_job("s1")
        self.run_cli("add-company", "globex", "Globex")
        env = dict(self.env, SMPLDOC_BATCH="5", SMPLDOC_POLL_SECONDS="60")
        out = io.StringIO()
        self.assertEqual(main(["load", "--days", "30"], env, out=out, err=io.StringIO()), 0)
        self.assertIn("Load over the last 30 days (all companies)", out.getvalue())
        self.assertIn("jobs           1", out.getvalue())
        self.assertIn("takes in up to 300 an hour (SMPLDOC_BATCH=5 every 60s)", out.getvalue())

    def test_load_with_the_relay_uses_the_pace_the_container_saw_when_that_is_slower(self):
        import threading
        from smpldoc.collect import Collector
        self.finished_job("s1")
        clock = [1_800_000_000]
        seen = Collector(threading.Event(), clock=lambda: clock[0], data_dir=self.data)
        seen.collected()
        clock[0] += 30
        seen.paced(570)
        env = dict(self.env, SMPLDOC_RELAY_URL="https://relay.example.test", SMPLDOC_BATCH="10")
        out = io.StringIO()
        self.assertEqual(main(["load"], env, out=out, err=io.StringIO()), 0)
        self.assertIn("takes in up to 60 an hour (SMPLDOC_BATCH=10 every 600s: the relay's pace)", out.getvalue())

    def test_load_with_the_relay_before_its_pace_is_seen_says_so_and_assumes_none(self):
        self.finished_job("s1")
        env = dict(self.env, SMPLDOC_RELAY_URL="https://relay.example.test", SMPLDOC_BATCH="10")
        out = io.StringIO()
        self.assertEqual(main(["load"], env, out=out, err=io.StringIO()), 0)
        self.assertIn("(SMPLDOC_BATCH=10 every 30s)", out.getvalue())
        self.assertIn("relay pace     not seen yet. Your relay sets how often mail is collected", out.getvalue())

    def test_load_with_no_jobs_says_so(self):
        code, out, _ = self.run_cli("load")
        self.assertEqual(code, 0)
        self.assertIn("No jobs in this window", out)

    def test_load_refuses_a_bad_company_or_window(self):
        self.assertEqual(self.run_cli("load", "nope")[0], 1)
        self.assertEqual(self.run_cli("load", "--days", "0")[0], 1)
        self.assertEqual(self.run_cli("load", "--days", "91")[0], 1)
        self.assertEqual(self.run_cli("load", "--days")[0], 1)
        self.assertEqual(self.run_cli("load", "acme", "extra")[0], 1)

    # ---- targets
    def test_targets_can_be_added_listed_and_deleted(self):
        self.assertEqual(self.run_cli("target-add", "acme", "accounts", "ap@example.com")[0], 0)
        code, out, _ = self.run_cli("targets", "acme")
        self.assertEqual(code, 0)
        self.assertIn("accounts", out)
        self.assertIn("ap@example.com", out)
        self.assertEqual(self.run_cli("target-add", "acme", "accounts", "x@example.com")[0], 1)
        self.assertEqual(self.run_cli("target-add", "acme", "Bad Name", "x@example.com")[0], 1)
        self.assertEqual(self.run_cli("target-delete", "acme", "accounts")[0], 0)
        self.assertEqual(self.run_cli("target-delete", "acme", "accounts")[0], 1)

    # ---- rules
    def test_rules_can_be_added_listed_switched_and_deleted(self):
        self.run_cli("target-add", "acme", "accounts", "ap@example.com")
        code, out, _ = self.run_cli("rule-add", "acme", "Invoices", "forward:accounts", "subject=invoice", "format=pdf")
        self.assertEqual(code, 0)
        rule = self.store.list_rules(self.company.id)[0]
        self.assertEqual((rule.name, rule.action, rule.target, [(c.field, c.pattern) for c in rule.conditions]),
                         ("Invoices", "forward", "accounts", [("subject", "invoice"), ("format", "pdf")]))
        self.assertIn(rule.id, out)
        code, out, _ = self.run_cli("rules", "acme")
        self.assertIn("Invoices", out)
        self.assertIn("forward:accounts", out)
        self.assertEqual(self.run_cli("rule-disable", "acme", rule.id)[0], 0)
        self.assertFalse(self.store.get_rule(self.company.id, rule.id).enabled)
        self.assertEqual(self.run_cli("rule-enable", "acme", rule.id)[0], 0)
        self.assertEqual(self.run_cli("rule-delete", "acme", rule.id)[0], 0)
        self.assertEqual(self.run_cli("rule-delete", "acme", rule.id)[0], 1)

    def test_bad_rules_are_refused_with_a_reason(self):
        for argv in (("rule-add", "acme", "R", "hold"), ("rule-add", "acme", "R", "explode", "subject=x"),
                     ("rule-add", "acme", "R", "hold", "subject"), ("rule-add", "acme", "R", "hold", "nofield=x"),
                     ("rule-add", "acme", "R", "hold", "subject=(a+)+$"), ("rule-add", "acme", "R", "forward:ghost", "subject=x"),
                     ("rule-add", "acme", "R", "hold:accounts", "subject=x")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 1, argv)
            self.assertTrue(err.strip(), argv)
        self.assertEqual(self.store.list_rules(self.company.id), [])

    def test_a_pattern_may_contain_an_equals_sign(self):
        self.assertEqual(self.run_cli("rule-add", "acme", "R", "hold", "subject=a=b")[0], 0)
        self.assertEqual(self.store.list_rules(self.company.id)[0].conditions[0].pattern, "a=b")

    # ---- job actions
    def test_a_person_can_hold_close_and_reopen_a_job(self):
        job = self.ready_job()
        for action, status in (("hold", "held"), ("close", "closed"), ("reopen", "ready")):
            code, out, _ = self.run_cli("job-action", "acme", job.id, action)
            self.assertEqual(code, 0, action)
            self.assertEqual(self.store.get_job(self.company.id, job.id).status, status)

    def test_an_invalid_move_changes_nothing_and_says_what_is_allowed(self):
        job = self.ready_job()
        code, _, err = self.run_cli("job-action", "acme", job.id, "reopen")
        self.assertEqual(code, 1)
        self.assertIn("close", err)
        self.assertEqual(self.store.get_job(self.company.id, job.id).status, "ready")
        self.assertEqual(self.run_cli("job-action", "acme", job.id, "explode")[0], 1)
        self.assertEqual(self.run_cli("job-action", "acme", "nope", "close")[0], 1)

    def test_forward_queues_the_job_for_the_service_to_send(self):
        self.run_cli("target-add", "acme", "accounts", "ap@example.com")
        job = self.ready_job()
        code, out, _ = self.run_cli("job-action", "acme", job.id, "forward", "accounts")
        self.assertEqual(code, 0)
        self.assertIn("queued", out)
        self.assertEqual(self.store.get_job(self.company.id, job.id).forward_target, "accounts")
        self.assertEqual(self.run_cli("job-action", "acme", job.id, "forward", "ghost")[0], 1)
        self.assertEqual(self.run_cli("job-action", "acme", job.id, "forward")[0], 1)

    # ---- webhooks
    def test_webhooks_can_be_added_listed_and_deleted(self):
        code, out, _ = self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in",
                                    "keep=status,result.ref", "fields=total", "wait=1m", "on-fail=carry-on")
        self.assertEqual(code, 0, out)
        code, out, _ = self.run_cli("hooks", "acme")
        self.assertEqual(code, 0)
        for word in ("approvals", "https://hooks.example.test/in", "wait 1m", "on fail carry-on", "send total",
                     "keep status,result.ref"):
            self.assertIn(word, out)
        h = self.store.get_hook(self.company.id, "approvals")
        self.assertEqual((h.keep, h.fields), (("status", "result.ref"), ("total",)))
        self.assertEqual(self.run_cli("hook-add", "acme", "approvals", "https://other.example.test/")[0], 1)
        self.assertEqual(self.run_cli("hook-add", "acme", "plain", "http://hooks.example.test/")[0], 1)
        self.assertEqual(self.run_cli("hook-add", "acme", "odd", "https://x.test/", "colour=blue")[0], 1)
        self.assertEqual(self.run_cli("hook-add", "acme", "lonely")[0], 1, "a URL is needed")
        self.assertEqual(self.run_cli("hook-delete", "acme")[0], 1)
        self.assertEqual(self.run_cli("hook-delete", "acme", "approvals")[0], 0)
        self.assertEqual(self.run_cli("hook-delete", "acme", "approvals")[0], 1)

    def test_a_send_rule_needs_a_webhook_that_exists(self):
        self.assertEqual(self.run_cli("rule-add", "acme", "Approve", "send:approvals", "subject=invoice")[0], 1)
        self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in")
        self.assertEqual(self.run_cli("rule-add", "acme", "Approve", "send:approvals", "subject=invoice")[0], 0)
        (rule,) = self.store.list_rules(self.company.id)
        self.assertEqual((rule.action, rule.target), ("send", "approvals"))

    def test_send_queues_the_job_for_the_service(self):
        self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in")
        job = self.ready_job()
        code, out, _ = self.run_cli("job-action", "acme", job.id, "send", "approvals")
        self.assertEqual(code, 0)
        self.assertIn("queued", out)
        self.assertEqual(self.store.get_job(self.company.id, job.id).send_hook, "approvals")
        _, out, _ = self.run_cli("jobs", "acme")
        self.assertIn("send queued: approvals", out)
        self.assertEqual(self.run_cli("job-action", "acme", job.id, "send", "approvals")[0], 1, "already queued")
        job2 = self.ready_job("s2")
        self.assertEqual(self.run_cli("job-action", "acme", job2.id, "send", "ghost")[0], 1)
        self.assertEqual(self.run_cli("job-action", "acme", job2.id, "send")[0], 1)
        job3 = self.ready_job("s3", forward_target="accounts")
        self.assertEqual(self.run_cli("job-action", "acme", job3.id, "send", "approvals")[0], 1, "a forward is queued")
        self.assertEqual(self.store.get_job(self.company.id, job3.id).send_hook, "")

    def test_rules_can_read_values_and_answers(self):
        self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in", "keep=status", "wait=24h")
        self.run_cli("target-add", "acme", "accounts", "ap@example.com")
        code, out, err = self.run_cli("rule-add", "acme", "Approved", "forward:accounts", "value.approvals.status=^approved$")
        self.assertEqual(code, 0, err)
        _, out, _ = self.run_cli("rules", "acme")
        self.assertIn("value.approvals.status~^approved$", out)
        self.assertIn("wait 24h", self.run_cli("hooks", "acme")[1])

    def test_a_job_waiting_on_a_slow_webhook_says_so(self):
        self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in", "wait=24h")
        job = self.ready_job(send_hook="approvals")
        self.store.wait_send(self.company.id, job.id, "https://hooks.example.test/s/1", 1_700_086_400)
        _, out, _ = self.run_cli("jobs", "acme")
        self.assertIn("waiting on: approvals", out)

    def test_a_conflict_can_be_resolved_to_a_send(self):
        self.run_cli("hook-add", "acme", "approvals", "https://hooks.example.test/in")
        a = self.store.add_rule(self.company.id, "A", "send", "approvals", [])
        b = self.store.add_rule(self.company.id, "B", "close", "", [])
        job = self.ready_job(conflict=(a.id, b.id))
        self.assertEqual(self.run_cli("resolve", "acme", job.id, a.id)[0], 0)
        got = self.store.get_job(self.company.id, job.id)
        self.assertEqual((got.status, got.send_hook, got.rule_conflict), ("ready", "approvals", ()))

    def test_reprocess_sends_the_job_back_to_extract(self):
        job = self.ready_job()
        self.assertEqual(self.run_cli("job-action", "acme", job.id, "reprocess")[0], 0)
        self.assertEqual(self.store.get_job(self.company.id, job.id).status, "extracting")

    # ---- conflicts
    def test_a_conflicted_job_is_marked_and_can_be_resolved_either_way(self):
        a = self.store.add_rule(self.company.id, "A", "hold", "", [])
        b = self.store.add_rule(self.company.id, "B", "close", "", [])
        job = self.ready_job(conflict=(a.id, b.id))
        _, out, _ = self.run_cli("jobs", "acme")
        self.assertIn("needs review", out)
        self.assertEqual(self.run_cli("resolve", "acme", job.id, a.id)[0], 0)
        got = self.store.get_job(self.company.id, job.id)
        self.assertEqual((got.status, got.rule_conflict), ("held", ()))
        job2 = self.ready_job("s2", conflict=(a.id, b.id))
        self.assertEqual(self.run_cli("resolve", "acme", job2.id, "none")[0], 0)
        got = self.store.get_job(self.company.id, job2.id)
        self.assertEqual((got.status, got.rule_conflict), ("ready", ()))
        job3 = self.ready_job("s3", conflict=(a.id, b.id))
        self.assertEqual(self.run_cli("resolve", "acme", job3.id, "not-one-of-them")[0], 1)
        self.assertEqual(self.store.get_job(self.company.id, job3.id).rule_conflict, (a.id, b.id))

    def test_names_from_mail_cannot_inject_terminal_codes(self):
        self.ready_job(subject="x\x1b[31m\x07")
        _, out, _ = self.run_cli("jobs", "acme")
        self.assertNotIn("\x1b", out)


if __name__ == "__main__":
    unittest.main()

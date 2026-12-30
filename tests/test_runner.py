import hashlib
import json
import unittest
from email.message import EmailMessage

from smpldoc.adapters.memory import MemoryBlob, MemoryBundleStore, MemoryMailIn, MemoryMailOut, MemoryWebhook
from smpldoc.adapters.plain_text import PlainTextExtractor
from tests.contracts import journaled, read_values
from smpldoc.domain import bundle
from smpldoc.domain.errors import ExtractError, HookRefused, HookUnreachable
from smpldoc.domain.models import HookAnswer
from smpldoc.domain.models import Condition
from smpldoc.domain.intake import safe_filename, slug_from_recipient
from smpldoc.domain.runner import Runner


class Crash(BaseException):
    """Stands in for a process dying: not an Exception, so the runner must not swallow it."""


def mail(body="Invoice: 42\nTotal: 9.50\n", attachments=(), message_id="<m1@x.test>", subject="Docs"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "s@x.test", "acme@in.test", subject
    if message_id:
        m["Message-ID"] = message_id
    m.set_content(body)
    for name, text in attachments:
        m.add_attachment(text.encode(), maintype="text", subtype="plain", filename=name)
    return m.as_bytes()


class Flaky:
    def __init__(self, fail_times, exc=ExtractError):
        self.left, self.exc, self.inner = fail_times, exc, PlainTextExtractor()

    def extract(self, filename, content_type, data):
        if self.left:
            self.left -= 1
            raise self.exc("secret document text")
        return self.inner.extract(filename, content_type, data)


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.store, self.blob, self.mail = journaled(), MemoryBlob(), MemoryMailIn()
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")
        self.sleeps = []

    def runner(self, extractor=None, **kw):
        return Runner(self.mail, self.store, self.blob, extractor or PlainTextExtractor(),
                      sleep=self.sleeps.append, **kw)

    def rule(self, name, action, *conds, target="", company=None):
        return self.store.add_rule((company or self.acme).id, name, action, target, [Condition(f, p) for f, p in conds])

    def deliver(self, raw=None, recipient="acme@in.test", verdict="pass"):
        self.mail.deliver(raw or mail(), "s@x.test", recipient, verdict)

    def only_job(self, company=None):
        jobs = self.store.list_jobs((company or self.acme).id)
        self.assertEqual(len(jobs), 1)
        return jobs[0]

    def steps(self, job):
        return [(e.step, e.outcome) for e in self.store.list_events(job.company_id, job.id)]


class LongCollection(RunnerCase):
    """A collection of slow documents never keeps an email past its lease."""

    def setUp(self):
        super().setUp()
        self.now, self.lines, case = 1_800_000_000, [], self
        self.mail.lease = 300

        class Slow(PlainTextExtractor):
            def extract(self, *args):
                case.now += case.seconds
                return super().extract(*args)
        self.r = self.runner(Slow(), batch=100, clock=lambda: self.now, log=self.lines.append)
        for n in range(10):
            self.deliver(mail(f"Total: {n}\n", message_id=f"<{n}@x.test>"))

    def back(self):
        return [line["count"] for line in self.lines if line["event"] == "collect.handed_back"]

    def test_what_cannot_begin_in_time_is_handed_back_and_done_next(self):
        self.seconds = 60  # one more begins at 240 seconds, none after
        summary = self.r.run_once()
        self.assertEqual((summary.completed, summary.deferred, self.back()), (5, 5, [5]))
        self.r.run_once()
        jobs = self.store.list_jobs(self.acme.id)
        self.assertEqual((len(jobs), {j.status for j in jobs}), (10, {"ready"}))

    def test_a_document_longer_than_the_lease_never_stops_the_rest(self):
        self.seconds = 1000
        for _ in range(10):
            self.assertEqual(self.r.run_once().completed, 1)
        self.assertEqual(len(self.store.list_jobs(self.acme.id)), 10)

    def test_a_quick_collection_and_a_source_without_a_lease_take_all(self):
        self.seconds = 1
        self.assertEqual(self.r.run_once().completed, 10)
        self.mail.lease, self.seconds = None, 1000
        for n in range(3):
            self.deliver(mail("Total: 1\n", message_id=f"<more{n}@x.test>"))
        self.assertEqual((self.r.run_once().completed, self.back()), (3, []))


class HappyPath(RunnerCase):
    def test_email_becomes_a_done_job_with_values_and_exact_step_events(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        summary = self.runner().run_once()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual((summary.completed, summary.failed), (1, 0))
        self.assertEqual(self.steps(job), [("ingest", "ok"), ("extract", "ok"), ("rules", "ok"), ("finish", "ok")])
        values = {(v.name, v.value) for v in read_values(self.store, self.acme.id, job.id)}
        self.assertEqual(values, {("invoice", "42"), ("total", "9.50"), ("ref", "A1")})
        self.assertEqual(self.mail.poll(10), [])

    def test_body_and_attachments_become_documents_and_the_raw_mail_is_kept(self):
        raw = mail(attachments=[("notes.txt", "Ref: A1\n")])
        self.deliver(raw)
        self.runner().run_once()
        job = self.only_job()
        self.assertEqual(sorted(d.filename for d in self.store.list_documents(self.acme.id, job.id)),
                         ["body.txt", "notes.txt"])
        self.assertEqual(self.blob.get(self.acme.id, job.raw_key), raw)

    def test_malformed_mail_does_not_crash(self):
        self.deliver(b"\xff\xfe not an email at all")
        self.runner().run_once()
        self.assertIn(self.only_job().status, {"ready", "failed"})


class Gates(RunnerCase):
    def test_unknown_company_is_rejected_and_acked(self):
        self.deliver(recipient="nobody@in.test")
        summary = self.runner().run_once()
        self.assertEqual(summary.rejected, 1)
        self.assertEqual(self.mail.poll(10), [])
        self.assertEqual(self.store.list_jobs(self.acme.id), [])

    def test_anything_but_a_pass_verdict_is_held_and_never_extracted(self):
        for verdict, mid in (("fail", "<a>"), ("unknown", "<b>")):
            self.deliver(mail(message_id=mid), verdict=verdict)
        summary = self.runner().run_once()
        self.assertEqual(summary.held, 2)
        for job in self.store.list_jobs(self.acme.id):
            self.assertEqual(job.status, "held")
            self.assertEqual(self.steps(job), [("ingest", "held")])
            self.assertEqual(self.store.list_field_values(self.acme.id, job.id), [])

    def test_duplicate_message_id_is_skipped(self):
        self.deliver()
        self.deliver()
        summary = self.runner().run_once()
        job = self.only_job()
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(self.steps(job)[-1], ("ingest", "skipped"))
        self.assertEqual(self.mail.poll(10), [])

    def test_each_company_only_gets_its_own_jobs(self):
        globex = self.store.add_company("globex", "Globex")
        self.deliver()
        self.deliver(mail(message_id="<g>"), recipient="Globex+tag@in.test")
        self.runner().run_once()
        a, g = self.only_job(), self.only_job(globex)
        self.assertNotEqual(a.id, g.id)
        with self.assertRaises(KeyError):
            self.blob.get(globex.id, a.raw_key)

    def test_helpers(self):
        self.assertEqual(slug_from_recipient("Acme+x@in.test"), "acme")
        self.assertIsNone(slug_from_recipient("nope"))
        self.assertEqual(safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(safe_filename("a\x00b\r\n.txt"), "ab.txt")
        self.assertEqual(safe_filename(""), "unnamed")
        self.assertLessEqual(len(safe_filename("x" * 999)), 255)

    def test_hostile_attachment_name_is_stored_safely(self):
        self.deliver(mail(attachments=[("../../evil.txt", "Ref: 1\n")]))
        self.runner().run_once()
        names = [d.filename for d in self.store.list_documents(self.acme.id, self.only_job().id)]
        self.assertIn("evil.txt", names)


class Retries(RunnerCase):
    def test_transient_failures_are_retried_with_backoff(self):
        self.deliver()
        self.runner(Flaky(2)).run_once()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.steps(job), [("ingest", "ok"), ("extract", "retry"), ("extract", "retry"),
                                           ("extract", "ok"), ("rules", "ok"), ("finish", "ok")])
        self.assertEqual(self.sleeps, [1.0, 2.0])

    def test_permanent_failure_marks_the_job_failed_and_leaks_no_content(self):
        self.deliver()
        summary = self.runner(Flaky(99)).run_once()
        job = self.only_job()
        self.assertEqual((job.status, job.error), ("failed", "ExtractError"))
        self.assertEqual(summary.failed, 1)
        self.assertEqual(self.steps(job), [("ingest", "ok"), ("extract", "retry"), ("extract", "retry"), ("extract", "failed")])
        self.assertEqual(self.sleeps, [1.0, 2.0], "no sleep after the last attempt")
        self.assertEqual(self.store.list_field_values(self.acme.id, job.id), [])
        self.assertEqual(self.mail.poll(10), [])
        for e in self.store.list_events(self.acme.id, job.id):
            self.assertNotIn("secret", e.detail)

    def test_retries_and_failures_are_logged_with_a_code_and_the_job_as_trace(self):
        self.deliver()
        logs = []
        self.runner(Flaky(99), log=logs.append).run_once()
        job = self.only_job()
        problems = [l for l in logs if l.get("level") in ("warn", "error")]
        self.assertEqual([(l["event"], l["level"], l["code"]) for l in problems],
                         [("step.retry", "warn", "SD-READ-101"), ("step.retry", "warn", "SD-READ-101"),
                          ("step.failed", "error", "SD-READ-102")])
        for l in problems:
            self.assertEqual((l["lane"], l["component"], l["trace"], l["company"], l["step"]),
                             ("engine", "engine.extract", job.id, self.acme.id, "extract"))
            self.assertEqual(l["error"], "ExtractError")
        self.assertEqual([l["span"] for l in problems], ["extract#1", "extract#2", "extract#3"])
        self.assertNotIn("secret", repr(logs))

    def test_a_step_that_works_is_logged_at_debug_with_its_duration(self):
        self.deliver()
        logs = []
        self.runner(log=logs.append).run_once()
        ok = [l for l in logs if l["event"] == "step.ok"]
        self.assertEqual([l["step"] for l in ok], ["extract", "finish"])  # no rules: nothing to evaluate
        self.assertTrue(all(l["level"] == "debug" and isinstance(l["ms"], int) and l["trace"] for l in ok))

    def test_without_a_log_the_runner_still_runs(self):
        self.deliver()
        self.runner(Flaky(2)).run_once()
        self.assertEqual(self.only_job().status, "ready")

    def test_a_failing_fetch_is_nacked_for_redelivery(self):
        self.deliver()
        real, calls = self.mail.fetch, []

        def flaky_fetch(m):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("network")
            return real(m)

        self.mail.fetch = flaky_fetch
        first = self.runner().run_once()
        self.assertEqual((first.deferred, self.store.list_jobs(self.acme.id)), (1, []))
        self.runner().run_once()
        self.assertEqual(self.only_job().status, "ready")


class CrashRecovery(RunnerCase):
    def test_a_job_resumes_after_a_crash_mid_extract(self):
        self.deliver()
        with self.assertRaises(Crash):
            self.runner(Flaky(1, exc=Crash)).run_once()
        self.assertEqual(self.only_job().status, "extracting")
        self.runner().run_once()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.steps(job), [("ingest", "ok"), ("extract", "ok"), ("rules", "ok"), ("finish", "ok")])
        self.assertEqual(len(read_values(self.store, self.acme.id, job.id)), 2)

    def test_a_crash_between_saving_the_job_and_acking_does_not_duplicate(self):
        self.deliver()
        real_ack = self.mail.ack

        def dying_ack(m):
            raise Crash()

        self.mail.ack = dying_ack
        with self.assertRaises(Crash):
            self.runner().run_once()
        self.mail.ack = real_ack
        for m in list(self.mail.inflight.values()):
            self.mail.nack(m)  # the relay hands the mail out again after its lease
        self.runner().run_once()
        self.runner().run_once()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual(len(read_values(self.store, self.acme.id, job.id)), 2)
        self.assertEqual(self.mail.poll(10), [])


class Rules(RunnerCase):
    def run_one(self, **kw):
        self.deliver(mail(subject=kw.pop("subject", "March Invoice"), attachments=kw.pop("attachments", ())))
        self.runner(**kw).run_once()
        return self.only_job()

    def test_with_no_matching_rule_the_job_waits_for_a_person(self):
        self.rule("Refunds", "close", ("subject", "refund"))
        job = self.run_one()
        self.assertEqual(job.status, "ready")
        self.assertIn(("rules", "ok"), self.steps(job))
        self.assertEqual([e.detail for e in self.store.list_events(job.company_id, job.id) if e.step == "rules"], ["none"])

    def test_a_matching_rule_moves_the_job(self):
        for action, status in (("hold", "held"), ("close", "closed"), ("review", "ready")):
            self.store.close()
            self.setUp()
            self.rule("R", action, ("subject", "invoice"))
            job = self.run_one()
            self.assertEqual(job.status, status, action)
            self.assertEqual([e.detail for e in self.store.list_events(job.company_id, job.id) if e.step == "rules"], [action])

    def test_rules_can_read_the_body_attachment_names_and_formats(self):
        self.rule("Pdf from vendor", "hold", ("filename", r"^inv-\d+\.pdf$"), ("format", "pdf"), ("body", "total: 9"), ("to", "^acme@"))
        job = self.run_one(attachments=[("inv-42.pdf", "x")])
        self.assertEqual(job.status, "held")

    def test_rules_that_disagree_flag_the_job_and_move_nothing(self):
        a = self.rule("A", "hold", ("subject", "invoice"))
        b = self.rule("B", "close", ("body", "total"))
        job = self.run_one()
        self.assertEqual((job.status, set(job.rule_conflict)), ("ready", {a.id, b.id}))
        self.assertEqual([e.detail for e in self.store.list_events(job.company_id, job.id) if e.step == "rules"], ["conflict"])

    def test_a_rule_that_cannot_be_evaluated_does_not_lose_the_job(self):
        self.rule("A", "hold", ("subject", "invoice"))

        def boom(rules, facts):
            raise TimeoutError("slow pattern")

        job = self.run_one(evaluate=boom)
        self.assertEqual(job.status, "ready")
        steps = self.steps(job)
        self.assertEqual([s for s in steps if s[0] == "rules"], [("rules", "retry"), ("rules", "retry"), ("rules", "failed")])
        self.assertEqual(steps[-1], ("finish", "ok"))

    def test_a_reprocess_runs_extract_and_rules_again(self):
        job = self.run_one()
        self.rule("Late rule", "hold", ("subject", "invoice"))
        self.assertTrue(self.store.move_job(self.acme.id, job.id, ["ready"], "extracting"))
        self.runner().run_once()
        got = self.store.get_job(self.acme.id, job.id)
        self.assertEqual(got.status, "held")
        self.assertEqual(len(read_values(self.store, self.acme.id, job.id)), 2)


class Forwarding(RunnerCase):
    def setUp(self):
        super().setUp()
        self.out = MemoryMailOut()
        self.store.add_target(self.acme.id, "accounts", "ap@example.com")

    def run_one(self, subject="March Invoice", attachments=(), **kw):
        self.deliver(mail(subject=subject, attachments=attachments))
        self.runner(mail_out=self.out, **kw).run_once()
        return self.only_job()

    def deliveries(self, job):
        return [(e.outcome, e.detail) for e in self.store.list_events(job.company_id, job.id) if e.step == "deliver"]

    def test_a_forward_rule_sends_the_mail_and_finishes_the_job(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        job = self.run_one(attachments=[("inv.txt", "Ref: A1\n")])
        self.assertEqual((job.status, job.forward_target, job.error), ("done", "", ""))
        self.assertEqual(self.steps(job)[-2:], [("finish", "ok"), ("deliver", "ok")])
        mail_out = self.out.sent[0]
        self.assertEqual((mail_out.to, mail_out.subject), ("ap@example.com", "March Invoice"))
        self.assertEqual([a.filename for a in mail_out.attachments], ["inv.txt"])
        self.assertIn("total: 9.50", mail_out.text)
        self.assertIn("Job ID: " + job.id, mail_out.text)

    def test_the_body_is_not_attached_only_real_attachments(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.run_one()
        self.assertEqual(self.out.sent[0].attachments, ())

    def test_transient_send_failures_are_retried_with_backoff(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.out.fail_times = 2
        job = self.run_one()
        self.assertEqual(job.status, "done")
        self.assertEqual([s for s in self.steps(job) if s[0] == "deliver"], [("deliver", "retry"), ("deliver", "retry"), ("deliver", "ok")])
        self.assertEqual(self.sleeps, [1.0, 2.0])

    def test_a_permanent_failure_is_not_retried_and_leaves_the_job_for_a_person(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.out.fail_times, self.out.permanent = 5, True
        job = self.run_one()
        self.assertEqual((job.status, job.forward_target, job.error), ("ready", "", "SendError"))
        self.assertEqual([s for s in self.steps(job) if s[0] == "deliver"], [("deliver", "failed")])
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.out.sent, [])

    def test_a_failed_delivery_does_not_loop_forever(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.out.fail_times = 99
        self.run_one()
        before = len(self.store.list_events(self.acme.id, self.only_job().id))
        self.runner(mail_out=self.out).run_once()
        self.assertEqual(len(self.store.list_events(self.acme.id, self.only_job().id)), before)

    def test_a_deleted_target_or_no_mail_out_is_a_clear_failure(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.store.delete_target(self.acme.id, "accounts")
        job = self.run_one()
        self.assertEqual((job.status, job.error), ("ready", "ForwardError"))
        self.assertEqual(self.deliveries(job), [("failed", "ForwardError")])
        self.store.close()
        self.setUp()
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        self.deliver(mail(subject="March Invoice"))
        self.runner().run_once()  # no mail_out configured
        job = self.only_job()
        self.assertEqual((job.status, job.error), ("ready", "NotConfigured"))
        self.assertEqual(self.deliveries(job), [("failed", "NotConfigured")])

    def test_too_much_to_email_is_a_permanent_failure(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        job = self.run_one(attachments=[("big.txt", "x" * 5000)], max_forward_bytes=1000)
        self.assertEqual((job.status, job.error), ("ready", "ForwardError"))

    def test_a_crash_while_sending_is_picked_up_and_sent_once(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")

        class Dies(MemoryMailOut):
            def send(self, mail):
                raise Crash()

        self.deliver(mail(subject="March Invoice"))
        with self.assertRaises(Crash):
            Runner(self.mail, self.store, self.blob, PlainTextExtractor(), mail_out=Dies(), sleep=self.sleeps.append).run_once()
        self.assertEqual(self.only_job().forward_target, "accounts")
        self.runner(mail_out=self.out).run_once()
        self.runner(mail_out=self.out).run_once()
        self.assertEqual((len(self.out.sent), self.only_job().status), (1, "done"))

    def test_repeated_send_failures_pause_forwarding_and_keep_the_forwards_queued(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        tries, logs, clock = [], [], [0.0]

        class Counting(MemoryMailOut):
            def send(self, mail):
                tries.append(mail.subject)
                return super().send(mail)

        out = Counting()
        out.fail_times = 99
        runner = self.runner(mail_out=out, log=logs.append, clock=lambda: clock[0])
        for n in range(3):
            self.deliver(mail(subject=f"Invoice {n}", message_id=f"<i{n}@x.test>"))
        runner.run_once()
        self.assertEqual(len(tries), 9, "three forwards, three attempts each")
        opened = [l for l in logs if l["event"] == "breaker.open"]
        self.assertEqual([(l["level"], l["code"], l["component"]) for l in opened], [("warn", "SD-SEND-104", "engine.deliver")])

        self.deliver(mail(subject="Invoice 3", message_id="<i3@x.test>"))
        runner.run_once()
        self.assertEqual(len(tries), 9, "while paused, nothing is sent")
        queued = [j for j in self.store.list_jobs(self.acme.id) if "3" in j.subject][0]
        self.assertEqual(queued.forward_target, "accounts", "the forward waits in the queue, it is not failed")
        self.assertEqual(queued.error, "")

        out.fail_times = 0
        clock[0] += 301
        runner.run_once()
        self.assertEqual(tries[9:], ["Invoice 3"])
        self.assertEqual(len(out.sent), 1)
        self.assertEqual([l["event"] for l in logs if l["event"].startswith("breaker.")], ["breaker.open", "breaker.closed"])

    def test_a_send_after_the_pause_that_fails_pauses_again(self):
        self.rule("To accounts", "forward", ("subject", "invoice"), target="accounts")
        logs, clock = [], [0.0]
        self.out.fail_times = 999
        runner = self.runner(mail_out=self.out, log=logs.append, clock=lambda: clock[0])
        for n in range(4):
            self.deliver(mail(subject=f"Invoice {n}", message_id=f"<i{n}@x.test>"))
        runner.run_once()
        clock[0] += 301
        runner.run_once()
        self.assertEqual([l["event"] for l in logs if l["event"].startswith("breaker.")], ["breaker.open", "breaker.open"])

    def test_a_forward_a_person_queued_is_sent_on_the_next_cycle(self):
        job = self.run_one()
        self.assertEqual(job.status, "ready")
        self.assertTrue(self.store.move_job(self.acme.id, job.id, ["ready"], "ready", forward_target="accounts"))
        self.runner(mail_out=self.out).run_once()
        self.assertEqual((self.only_job().status, len(self.out.sent)), ("done", 1))



class Sending(RunnerCase):
    """3rd-party integrations, webhook (docs/INTEGRATIONS.md): send a job out, wait, keep the answer."""

    def setUp(self):
        super().setUp()
        self.hook = MemoryWebhook([b'{"status": "approved", "ref": 7}'])
        self.store.add_hook(self.acme.id, "approvals", "https://hooks.example.test/in", keep=["status", "ref"])

    def run_one(self, subject="March Invoice", **kw):
        self.deliver(mail(subject=subject))
        kw.setdefault("integration", self.hook)
        self.runner(hook_secret=b"s" * 32, clock=lambda: 1700000000, **kw).run_once()
        return self.only_job()

    def values(self, job):
        return {v.name: v.value for v in read_values(self.store, self.acme.id, job.id)}

    def test_a_send_rule_calls_the_webhook_and_keeps_the_answer(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        job = self.run_one()
        self.assertEqual((job.status, job.send_hook, job.error), ("ready", "", ""))
        self.assertEqual(self.steps(job)[-2:], [("finish", "ok"), ("send", "ok")])
        self.assertEqual(self.values(job), {"invoice": "42", "total": "9.50", "approvals.status": "approved", "approvals.ref": "7"})
        (call,) = self.hook.calls
        self.assertEqual((call["url"], call["timeout"]), ("https://hooks.example.test/in", 10))
        body = json.loads(call["body"])
        self.assertEqual((body["job"]["id"], body["values"]), (job.id, {"invoice": "42", "total": "9.50", "smpldoc.type": "bill"}))
        self.assertTrue(call["headers"]["Smpldoc-Signature"].startswith("t=1700000000,v1="))

    def test_the_step_event_counts_what_was_kept_and_holds_no_answer_text(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        job = self.run_one()
        detail = [e.detail for e in self.store.list_events(self.acme.id, job.id) if e.step == "send"]
        self.assertEqual(detail, ["2 values kept"])

    def test_busy_services_are_retried_with_backoff(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        self.hook.fail_with = [HookUnreachable("busy"), HookUnreachable("busy")]
        job = self.run_one()
        self.assertEqual([s for s in self.steps(job) if s[0] == "send"], [("send", "retry"), ("send", "retry"), ("send", "ok")])
        self.assertEqual(self.sleeps, [1.0, 2.0])
        self.assertEqual(self.values(job)["approvals.status"], "approved")

    def test_a_refusal_holds_the_job_for_a_person_by_default(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        self.hook.fail_with = [HookRefused("no")]
        job = self.run_one()
        self.assertEqual((job.status, job.send_hook, job.error), ("held", "", "HookRefused"))
        self.assertEqual([s for s in self.steps(job) if s[0] == "send"], [("send", "failed")])
        self.assertNotIn("approvals.status", self.values(job))

    def test_an_operator_can_choose_to_carry_on_without_an_answer(self):
        self.store.add_hook(self.acme.id, "audit", "https://audit.example.test/", keep=["x"], on_fail="carry-on")
        self.rule("Audit", "send", ("subject", "invoice"), target="audit")
        self.hook.fail_with = [HookRefused("no")]
        job = self.run_one()
        self.assertEqual((job.status, job.error), ("ready", "HookRefused"))

    def test_a_bad_answer_is_a_failure_and_keeps_nothing(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        job = self.run_one(integration=MemoryWebhook([b"<html>not json</html>"]))
        self.assertEqual((job.status, job.error), ("held", "HookBadAnswer"))

    def test_without_waiting_the_answer_is_not_read(self):
        self.store.add_hook(self.acme.id, "notify", "https://n.example.test/", keep=["status"], wait="none")
        self.rule("Notify", "send", ("subject", "invoice"), target="notify")
        job = self.run_one(integration=MemoryWebhook([b"ignored"]))
        self.assertEqual((job.status, job.error), ("ready", ""))
        self.assertNotIn("notify.status", self.values(job))

    def test_a_deleted_webhook_or_no_adapter_is_a_clear_failure(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")
        job = self.run_one(integration=None)
        self.assertEqual((job.status, job.send_hook, job.error), ("held", "", "NotConfigured"))
        self.store.delete_hook(self.acme.id, "approvals")
        self.store.move_job(self.acme.id, job.id, ["held"], "ready", send_hook="approvals")
        self.runner(integration=self.hook).run_once()
        job = self.store.get_job(self.acme.id, job.id)
        self.assertEqual((job.status, job.error), ("ready", "NoSuchHook"))
        self.assertEqual(self.hook.calls, [])

    def test_a_send_a_person_queued_goes_out_on_the_next_cycle(self):
        job = self.run_one()
        self.assertEqual(self.hook.calls, [])
        self.store.move_job(self.acme.id, job.id, ["ready"], "ready", send_hook="approvals")
        summary = self.runner(integration=self.hook).run_once()
        self.assertEqual((summary.sent, summary.send_failed), (1, 0))
        self.assertEqual(self.values(self.store.get_job(self.acme.id, job.id))["approvals.status"], "approved")

    def test_a_crash_while_sending_is_picked_up_and_sent_again(self):
        self.rule("Approve invoices", "send", ("subject", "invoice"), target="approvals")

        class Dies(MemoryWebhook):
            def call(self, url, body, headers, timeout):
                super().call(url, body, headers, timeout)
                raise Crash()

        dies = Dies([b"{}"])
        with self.assertRaises(Crash):
            self.run_one(integration=dies)
        self.assertEqual(self.only_job().send_hook, "approvals", "the send is still queued")
        self.runner(integration=self.hook).run_once()
        job = self.only_job()
        self.assertEqual((job.status, job.send_hook), ("ready", ""))
        self.assertEqual(dies.calls[0]["headers"]["Idempotency-Key"], self.hook.calls[0]["headers"]["Idempotency-Key"],
                         "the repeat carries the same key, so the service can tell")


class PausedWebhook(RunnerCase):
    """A webhook whose service is away (docs/INTEGRATIONS.md, "When it fails"): it pauses, and its jobs wait."""

    def setUp(self):
        super().setUp()
        self.clock, self.lines = Clock(), []
        self.hook = MemoryWebhook([HookUnreachable("away")])
        self.store.add_hook(self.acme.id, "books", "https://books.example.test/in")
        self.rule("All", "send", ("subject", "docs"), target="books")
        self.running = self.runner(integration=self.hook, clock=self.clock, log=self.lines.append)

    def mails(self, *numbers):
        for n in numbers:
            self.deliver(mail(message_id=f"<m{n}@x.test>"))
        self.running.run_once()

    def statuses(self):
        return sorted((j.status, bool(j.send_hook)) for j in self.store.list_jobs(self.acme.id))

    def test_after_three_jobs_the_rest_wait_and_go_out_when_it_is_back(self):
        self.mails(1, 2, 3, 4, 5)
        self.assertEqual(self.statuses(), [("held", False)] * 3 + [("ready", True)] * 2)
        self.assertEqual(len(self.hook.calls), 9, "the two that wait made no call")
        self.assertEqual(self.running.paused_hooks()[0], "SD-HOOK-103")
        self.running.run_once()
        self.assertEqual(len(self.hook.calls), 9, "no call during the pause")
        self.clock.now += 300
        self.running.run_once()
        self.assertEqual(len(self.hook.calls), 10, "one job tries, once")
        self.assertEqual(self.statuses(), [("held", False)] * 3 + [("ready", True)] * 2, "and keeps its place")
        self.clock.now += 300
        self.hook.answers = [b"{}"]
        self.running.run_once()
        self.assertEqual(self.statuses(), [("held", False)] * 3 + [("ready", False)] * 2)
        self.assertIsNone(self.running.paused_hooks())
        self.assertEqual([line["event"] for line in self.lines if line["event"].startswith("hook.")], ["hook.paused", "hook.paused", "hook.back"])

    def test_another_webhook_carries_on(self):
        self.mails(1, 2, 3)
        self.store.add_hook(self.acme.id, "other", "https://other.example.test/in")
        [job] = [j for j in self.store.list_jobs(self.acme.id)][:1]
        self.store.move_job(self.acme.id, job.id, ["held"], "ready", send_hook="other")
        self.hook.answers = [b"{}"]
        self.running.run_once()
        self.assertEqual(self.hook.calls[-1]["url"], "https://other.example.test/in")
        self.assertIsNotNone(self.running.paused_hooks(), "the one that is away is still said")

    def test_a_service_that_says_no_is_there_so_nothing_pauses(self):
        self.hook.answers = [HookRefused("no")]
        self.mails(1, 2, 3, 4)
        self.assertEqual(len(self.hook.calls), 4)
        self.assertIsNone(self.running.paused_hooks())

    def test_a_webhook_set_up_anew_is_tried_at_once_and_the_old_one_is_forgotten(self):
        self.mails(1, 2, 3, 4)
        self.store.delete_hook(self.acme.id, "books")
        self.store.add_hook(self.acme.id, "books", "https://new.example.test/in")
        self.hook.answers = [b"{}"]
        self.running.run_once()
        self.assertEqual(self.hook.calls[-1]["url"], "https://new.example.test/in")
        self.clock.now += 300 + 3600
        self.assertIsNone(self.running.paused_hooks())


class Clock:
    def __init__(self, now=1_700_000_000):
        self.now = now

    def __call__(self):
        return self.now


class Polling(RunnerCase):
    """A slow service answers 202 with a status address; smpldoc checks back without blocking, until the
    webhook's wait runs out (docs/INTEGRATIONS.md)."""

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.store.add_hook(self.acme.id, "slow", "https://hooks.example.test/in", keep=["status"], wait="24h")
        self.rule("Slow", "send", ("subject", "invoice"), target="slow")
        self.hook = MemoryWebhook([HookAnswer(202, b"", "/s/1", None)])

    def start(self):
        self.deliver(mail(subject="March Invoice"))
        self.r = self.runner(integration=self.hook, hook_secret=b"s" * 32, clock=self.clock)
        summary = self.r.run_once()
        return summary, self.only_job()

    def again(self, advance):
        self.clock.now += advance
        return self.r.run_once()

    def test_a_202_with_a_status_address_waits_without_blocking(self):
        summary, job = self.start()
        self.assertEqual((summary.waiting, summary.sent), (1, 0))
        self.assertEqual((job.status, job.send_hook, job.send_poll), ("ready", "slow", "https://hooks.example.test/s/1"))
        self.assertEqual(job.send_deadline, 1_700_000_000 + 86_400)
        self.assertEqual(self.steps(job)[-1], ("send", "waiting"))
        self.assertEqual(self.sleeps, [], "the runner never sleeps while a service works")

    def test_checks_back_on_a_slowing_schedule_and_keeps_the_final_answer(self):
        self.start()
        self.hook.polls = [HookAnswer(202, b""), HookAnswer(200, b'{"status": "approved"}')]
        self.again(5)
        self.assertEqual(self.hook.poll_calls, [], "not due yet: the first check is after 10 seconds")
        self.again(5)
        self.assertEqual(len(self.hook.poll_calls), 1)
        self.again(29)
        self.assertEqual(len(self.hook.poll_calls), 1, "then after 30 more")
        summary = self.again(1)
        self.assertEqual(summary.sent, 1)
        job = self.only_job()
        self.assertEqual((job.status, job.send_hook, job.send_poll, job.error), ("ready", "", "", ""))
        self.assertEqual({v.name: v.value for v in self.store.list_field_values(self.acme.id, job.id)}["slow.status"], "approved")
        self.assertEqual(self.hook.poll_calls[0]["url"], "https://hooks.example.test/s/1")
        self.assertIn("Smpldoc-Signature", self.hook.poll_calls[0]["headers"])
        self.assertEqual([s for s in self.steps(job) if s[0] == "send"], [("send", "waiting"), ("send", "ok")],
                         "a still-working check writes nothing")

    def test_retry_after_sets_the_next_check(self):
        self.start()
        self.hook.polls = [HookAnswer(202, b"", None, "120"), HookAnswer(200, b'{"status": "ok"}')]
        self.again(10)
        self.again(119)
        self.assertEqual(len(self.hook.poll_calls), 1)
        self.again(1)
        self.assertEqual(len(self.hook.poll_calls), 2)

    def test_a_busy_status_address_is_tried_again_later_not_failed(self):
        self.start()
        self.hook.polls = [HookUnreachable("busy"), HookAnswer(200, b'{"status": "ok"}')]
        self.again(10)
        self.assertEqual(self.only_job().send_hook, "slow")
        self.again(30)
        self.assertEqual((self.only_job().send_hook, self.only_job().error), ("", ""))

    def test_no_answer_by_the_end_of_the_wait_holds_the_job(self):
        self.start()
        self.hook.polls = [HookAnswer(202, b"")]
        self.again(86_400)
        job = self.only_job()
        self.assertEqual((job.status, job.send_hook, job.send_poll, job.error), ("held", "", "", "HookTimedOut"))

    def test_a_refused_check_or_a_bad_final_answer_is_a_failure(self):
        self.start()
        self.hook.polls = [HookRefused("gone")]
        self.again(10)
        self.assertEqual((self.only_job().status, self.only_job().error), ("held", "HookRefused"))

    def test_a_status_address_on_another_host_is_a_bad_answer(self):
        self.hook = MemoryWebhook([HookAnswer(202, b"", "https://evil.example.test/s", None)])
        _, job = self.start()
        self.assertEqual((job.status, job.send_poll, job.error), ("held", "", "HookBadAnswer"))

    def test_a_202_without_a_status_address_is_read_like_any_answer(self):
        self.hook = MemoryWebhook([HookAnswer(202, b'{"status": "queued"}')])
        _, job = self.start()
        self.assertEqual((job.send_hook, job.error), ("", ""))
        self.assertIn(("slow.status", "queued"), {(v.name, v.value) for v in self.store.list_field_values(self.acme.id, job.id)})

    def test_without_waiting_a_202_is_simply_accepted(self):
        self.store.add_hook(self.acme.id, "fire", "https://hooks.example.test/f", wait="none")
        self.store.delete_rule(self.acme.id, self.store.list_rules(self.acme.id)[0].id)
        self.rule("Fire", "send", ("subject", "invoice"), target="fire")
        _, job = self.start()
        self.assertEqual((job.send_hook, job.send_poll, job.error), ("", "", ""))

    def test_after_a_restart_the_wait_carries_on(self):
        self.start()
        self.hook.polls = [HookAnswer(200, b'{"status": "approved"}')]
        self.clock.now += 1
        self.runner(integration=self.hook, clock=self.clock).run_once()  # a new runner: no schedule in memory
        self.assertEqual(len(self.hook.poll_calls), 1, "a restart checks at once")
        self.assertEqual(self.only_job().send_hook, "")


class AnswerRules(RunnerCase):
    """Rules on values: value.NAME matches a value read from a document or kept from an answer. After an
    answer, only rules that read that webhook's answer run, so a job moves on by itself without looping."""

    def setUp(self):
        super().setUp()
        self.store.add_hook(self.acme.id, "approvals", "https://hooks.example.test/in", keep=["status"])
        self.store.add_target(self.acme.id, "accounts", "ap@example.com")
        self.rule("Ask", "send", ("subject", "invoice"), target="approvals")

    def run_with(self, answer, **kw):
        self.deliver(mail(subject="March Invoice"))
        self.out = MemoryMailOut()
        self.hook = MemoryWebhook([answer])
        self.runner(integration=self.hook, mail_out=self.out, **kw).run_once()
        return self.only_job()

    def test_an_approved_answer_forwards_the_job(self):
        self.rule("Approved", "forward", ("value.approvals.status", "^approved$"), target="accounts")
        job = self.run_with(b'{"status": "approved"}')
        self.assertEqual(job.status, "done")
        self.assertEqual(len(self.out.sent), 1)
        self.assertEqual([s[0] for s in self.steps(job)][-4:], ["finish", "send", "rules", "deliver"])

    def test_a_rejected_answer_closes_the_job(self):
        self.rule("Approved", "forward", ("value.approvals.status", "^approved$"), target="accounts")
        self.rule("Rejected", "close", ("value.approvals.status", "^rejected$"))
        job = self.run_with(b'{"status": "rejected"}')
        self.assertEqual(job.status, "closed")
        self.assertEqual(self.out.sent, [])

    def test_with_no_rule_on_the_answer_the_job_waits_for_a_person(self):
        job = self.run_with(b'{"status": "approved"}')
        self.assertEqual((job.status, job.send_hook), ("ready", ""))
        self.assertEqual(len(self.hook.calls), 1, "the send rule did not run again")

    def test_a_rule_never_sends_a_job_back_to_the_webhook_that_answered(self):
        self.rule("Again", "send", ("value.approvals.status", "retry"), target="approvals")
        job = self.run_with(b'{"status": "retry"}')
        self.assertEqual((job.status, job.send_hook), ("ready", ""))
        self.assertEqual(len(self.hook.calls), 1)
        self.assertEqual(self.steps(job)[-1], ("rules", "ok"))
        self.assertEqual([e.detail for e in self.store.list_events(self.acme.id, job.id) if e.step == "rules"][-1], "loop")

    def test_answer_rules_that_disagree_flag_the_job(self):
        self.rule("A", "hold", ("value.approvals.status", "."))
        self.rule("B", "close", ("value.approvals.status", "."))
        job = self.run_with(b'{"status": "maybe"}')
        self.assertEqual((job.status, len(job.rule_conflict)), ("ready", 2))

    def test_two_webhooks_cannot_send_a_job_back_and_forth_forever(self):
        from smpldoc.domain.runner import MAX_SENDS
        self.store.add_hook(self.acme.id, "other", "https://other.example.test/in", keep=["status"])
        self.rule("To other", "send", ("value.approvals.status", "."), target="other")
        self.rule("Back", "send", ("value.other.status", "."), target="approvals")
        self.deliver(mail(subject="March Invoice"))
        hook = MemoryWebhook([b'{"status": "again"}'])
        for _ in range(MAX_SENDS * 2):
            self.runner(integration=hook).run_once()
        job = self.only_job()
        self.assertEqual(len(hook.calls), MAX_SENDS)
        self.assertEqual((job.status, job.send_hook), ("ready", ""))
        self.assertEqual([e.detail for e in self.store.list_events(self.acme.id, job.id) if e.step == "rules"][-1], "limit")

    def test_values_read_from_documents_can_route_a_job_too(self):
        self.store.delete_rule(self.acme.id, self.store.list_rules(self.acme.id)[0].id)
        self.rule("Big", "hold", ("value.total", r"^9\."))
        self.deliver(mail(subject="March Invoice"))
        self.runner().run_once()
        self.assertEqual(self.only_job().status, "held")


class FlakyBundles(MemoryBundleStore):
    def __init__(self, fail_times):
        super().__init__()
        self.left = fail_times

    def put(self, company, bundle_id, files):
        if self.left:
            self.left -= 1
            raise OSError("disk full while writing secret document text")
        super().put(company, bundle_id, files)


def pdf_mail(body="See attached.\n"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "s@x.test", "acme@in.test", "Scan", "<pdf@x.test>"
    m.set_content(body)
    m.add_attachment(b"%PDF-1.4 fake", maintype="application", subtype="pdf", filename="scan.pdf")
    return m.as_bytes()


class Bundles(RunnerCase):
    def setUp(self):
        super().setUp()
        self.bundles = MemoryBundleStore()

    def run_bundled(self, **kw):
        return self.runner(bundles=self.bundles, **kw).run_once()

    def test_each_attachment_gets_a_valid_bundle_and_the_message_text_does_not(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n"), ("more.txt", "Ref: B2\n")]))
        self.run_bundled()
        job = self.only_job()
        docs = {d.filename: d for d in self.store.list_documents(self.acme.id, job.id)}
        self.assertEqual(self.bundles.list_ids("acme"), sorted([docs["notes.txt"].id, docs["more.txt"].id]))
        for name in ("notes.txt", "more.txt"):
            files = self.bundles.get("acme", docs[name].id)
            self.assertEqual(bundle.validate(files), [], name)
            manifest = json.loads(files["manifest.json"])
            self.assertEqual((manifest["company"], manifest["job_id"], manifest["bundle_id"]), ("acme", job.id, docs[name].id))
            self.assertEqual(manifest["source"]["sender"], "s@x.test")
            self.assertEqual(manifest["original"]["sha256"], hashlib.sha256(self.blob.get(self.acme.id, docs[name].blob_key)).hexdigest())

    def test_the_fields_in_the_bundle_are_the_values_the_job_has(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\nTotal: 9.50\n")]))
        self.run_bundled()
        job = self.only_job()
        notes = next(d for d in self.store.list_documents(self.acme.id, job.id) if d.filename == "notes.txt")
        fields = json.loads(self.bundles.get("acme", notes.id)["fields.json"])["fields"]
        self.assertEqual([(f["name"], f["value"]) for f in fields], [("ref", "A1"), ("total", "9.50")])
        stored = {(v.name, v.value) for v in read_values(self.store, self.acme.id, job.id) if v.document_id == notes.id}
        self.assertEqual({(f["name"], f["value"]) for f in fields}, stored)

    def test_when_nothing_is_attached_the_message_text_is_the_document(self):
        self.deliver(mail())
        self.run_bundled()
        job = self.only_job()
        (body,) = self.store.list_documents(self.acme.id, job.id)
        self.assertEqual(self.bundles.list_ids("acme"), [body.id])
        self.assertEqual(bundle.validate(self.bundles.get("acme", body.id)), [])

    def test_the_bundle_step_is_recorded_between_extract_and_rules(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.run_bundled()
        self.assertEqual(self.steps(self.only_job()), [("ingest", "ok"), ("extract", "ok"), ("bundle", "ok"), ("rules", "ok"), ("finish", "ok")])
        (event,) = [e for e in self.store.list_events(self.acme.id, self.only_job().id) if e.step == "bundle"]
        self.assertEqual(event.detail, "1 written")

    def test_what_cannot_be_read_yet_is_skipped_and_the_job_still_finishes(self):
        self.deliver(pdf_mail())
        self.run_bundled()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.bundles.list_ids("acme"), [])
        (event,) = [e for e in self.store.list_events(self.acme.id, job.id) if e.step == "bundle"]
        self.assertEqual((event.outcome, event.detail), ("ok", "0 written, 1 skipped (not-readable-yet)"))

    def test_without_a_bundle_store_nothing_changes(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.runner().run_once()
        self.assertNotIn("bundle", [step for step, _ in self.steps(self.only_job())])

    def test_a_write_that_fails_is_retried_and_leaves_one_bundle(self):
        self.bundles = FlakyBundles(fail_times=1)
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.run_bundled()
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertIn(("bundle", "retry"), self.steps(job))
        self.assertEqual(len(self.bundles.list_ids("acme")), 1)
        self.assertEqual(self.sleeps, [1.0])

    def test_a_write_that_keeps_failing_fails_the_job_without_storing_document_text(self):
        self.bundles = FlakyBundles(fail_times=99)
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        summary = self.run_bundled()
        job = self.only_job()
        self.assertEqual((job.status, job.error, summary.failed), ("failed", "OSError", 1))
        self.assertEqual(self.store.list_field_values(self.acme.id, job.id), [])
        events = self.store.list_events(self.acme.id, job.id)
        self.assertNotIn("secret", " ".join(e.detail for e in events))
        self.assertNotIn("secret", job.error)

    def test_running_again_after_a_crash_rewrites_the_same_bundle(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.run_bundled()
        job = self.only_job()
        notes = next(d for d in self.store.list_documents(self.acme.id, job.id) if d.filename == "notes.txt")
        first = self.bundles.get("acme", notes.id)
        self.store.set_status(self.acme.id, job.id, "extracting")  # as if it died before finishing
        self.run_bundled()
        self.assertEqual(self.bundles.get("acme", notes.id), first)
        self.assertEqual(len(self.bundles.list_ids("acme")), 1)

    def test_a_duplicate_message_writes_no_second_bundle(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.run_bundled()
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.run_bundled()
        self.assertEqual(len(self.bundles.list_ids("acme")), 1)

    def test_companies_keep_their_bundles_apart(self):
        globex = self.store.add_company("globex", "Globex")
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]))
        self.deliver(mail(message_id="<g@x.test>", attachments=[("notes.txt", "Ref: G1\n")]), recipient="globex@in.test")
        self.run_bundled()
        self.assertEqual(len(self.bundles.list_ids("acme")), 1)
        self.assertEqual(len(self.bundles.list_ids("globex")), 1)
        self.assertEqual(self.store.list_jobs(globex.id)[0].status, "ready")

    def test_held_mail_gets_no_bundle(self):
        self.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]), verdict="fail")
        self.run_bundled()
        self.assertEqual(self.bundles.list_ids("acme"), [])


if __name__ == "__main__":
    unittest.main()

# ---- PDFs and images ---------------------------------------------------------------------------------------
from smpldoc.domain import reading as rd  # noqa: E402


class FakeReader:
    """Reads any PDF or image as one page holding `Ref: R-7`, or fails as told."""

    def __init__(self, fail=None, fail_times=0):
        self.fail, self.fail_times, self.calls = fail, fail_times, []

    def read(self, kind, data):
        self.calls.append(kind)
        if self.fail_times:
            self.fail_times -= 1
            raise OSError("engine crashed on secret document text")
        if self.fail:
            raise rd.ReadError(self.fail)
        words = (rd.Word("Ref:", (0.1, 0.1, 0.2, 0.12), 0.99, 1, 1), rd.Word("R-7", (0.21, 0.1, 0.3, 0.12), 0.9, 1, 1))
        return rd.Reading((rd.Page(612, 792, "ocr", words),), (("ocr", "tesseract", "5.5.0"),))


def scan_mail(files=(("scan.pdf", b"%PDF-1.4 fake"),), body="See attached.\n"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "s@x.test", "acme@in.test", "Scan", "<scan@x.test>"
    m.set_content(body)
    for name, data in files:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


class ReadDocuments(RunnerCase):
    def setUp(self):
        super().setUp()
        self.bundles = MemoryBundleStore()

    def run_bundled(self, **kw):
        return self.runner(bundles=self.bundles, **kw).run_once()

    def test_a_pdf_is_read_its_fields_kept_and_its_bundle_written(self):
        reader = FakeReader()
        self.deliver(scan_mail())
        self.run_bundled(reader=reader)
        job = self.only_job()
        self.assertEqual((job.status, reader.calls), ("ready", ["pdf"]))
        (pdf,) = [d for d in self.store.list_documents(self.acme.id, job.id) if d.filename == "scan.pdf"]
        self.assertEqual([(v.document_id, v.name, v.value) for v in read_values(self.store, self.acme.id, job.id)],
                         [(pdf.id, "ref", "R-7")])
        files = self.bundles.get("acme", pdf.id)
        self.assertEqual(bundle.validate(files), [])
        self.assertEqual(json.loads(files["fields.json"])["fields"][0]["evidence"], ["p1w2"])
        (event,) = [e for e in self.store.list_events(self.acme.id, job.id) if e.step == "bundle"]
        self.assertEqual(event.detail, "1 written")

    def test_the_log_says_which_documents_were_read_and_why_one_was_not(self):
        for reader, want in ((FakeReader(), {"event": "document.read", "level": "debug", "source": "ocr", "pages": 1, "kind": "pdf"}),
                             (FakeReader(fail="timeout"), {"event": "document.unread", "level": "warn", "code": "SD-READ-103",
                                                           "reason": "timeout", "kind": "pdf"})):
            lines = []
            self.deliver(scan_mail(files=((f"{want['event']}.pdf", b"%PDF-1.4 " + want["event"].encode()),)).replace(
                b"<scan@x.test>", f"<{want['event']}@x.test>".encode()))
            self.run_bundled(reader=reader, log=lines.append)
            (line,) = [x for x in lines if x["event"].startswith("document.")]
            self.assertEqual({k: line[k] for k in want}, want)
            self.assertIn("trace", line)

    def test_the_kind_comes_from_the_bytes_and_each_file_is_read_once(self):
        reader = FakeReader()
        png, tif, jpg = b"\x89PNG\r\n\x1a\n..", b"II*\x00..", b"\xff\xd8\xff.."
        self.deliver(scan_mail([("a.pdf", png), ("b.txt", tif), ("c", jpg), ("d.pdf", b"PK\x03\x04 not a pdf")]))
        self.run_bundled(reader=reader)
        self.assertEqual(reader.calls, ["png", "tiff", "jpeg"])
        (event,) = [e for e in self.store.list_events(self.acme.id, self.only_job().id) if e.step == "bundle"]
        self.assertEqual(event.detail, "3 written, 1 skipped (not-readable-yet)")

    def test_a_file_that_cannot_be_read_is_skipped_and_the_job_still_finishes(self):
        self.deliver(scan_mail())
        self.run_bundled(reader=FakeReader(fail="too-many-pages"))
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.bundles.list_ids("acme"), [])
        self.assertEqual(self.steps(job), [("ingest", "ok"), ("extract", "ok"), ("bundle", "ok"), ("rules", "ok"), ("finish", "ok")])
        (event,) = [e for e in self.store.list_events(self.acme.id, job.id) if e.step == "bundle"]
        self.assertEqual(event.detail, "0 written, 1 skipped (too-many-pages)")

    def test_an_engine_crash_is_retried_and_never_stores_document_text(self):
        self.deliver(scan_mail())
        self.run_bundled(reader=FakeReader(fail_times=1))
        job = self.only_job()
        self.assertEqual(job.status, "ready")
        self.assertIn(("extract", "retry"), self.steps(job))
        self.assertNotIn("secret", " ".join(e.detail for e in self.store.list_events(self.acme.id, job.id)))
        self.assertEqual(len(self.bundles.list_ids("acme")), 1)

    def test_the_message_text_is_never_sent_to_the_reader(self):
        reader = FakeReader()
        self.deliver(mail(body="%PDF-1.4 looks like a pdf but is the message text\n"))
        self.run_bundled(reader=reader)
        self.assertEqual(reader.calls, [])

    def test_a_reprocess_reads_the_unchanged_original_again(self):
        reader = FakeReader()
        self.deliver(scan_mail())
        self.run_bundled(reader=reader)
        job = self.only_job()
        self.store.move_job(self.acme.id, job.id, ("ready",), "extracting")
        self.run_bundled(reader=reader)
        self.assertEqual(reader.calls, ["pdf", "pdf"])
        self.assertEqual(len(read_values(self.store, self.acme.id, job.id)), 1)

    def test_without_a_reader_a_pdf_is_skipped_as_before(self):
        self.deliver(scan_mail())
        self.run_bundled()
        (event,) = [e for e in self.store.list_events(self.acme.id, self.only_job().id) if e.step == "bundle"]
        self.assertEqual(event.detail, "0 written, 1 skipped (not-readable-yet)")

"""The job pipeline: ingest -> extract -> bundle -> rules -> finish, then deliver when a forward is queued, or
send when a webhook call is queued (docs/INTEGRATIONS.md).
Each step is retried with backoff and writes a step event. Unfinished jobs and queued forwards resume
after a crash. Nothing here imports a cloud library."""
import time
from collections import Counter
from dataclasses import dataclass

from . import bundle_writer
from . import hooks
from . import reading as rd
from .deliver import build_outgoing
from .errors import ForwardError, IntegrationError, SmpldocError
from .intake import parse_mail, slug_from_recipient
from .models import Attachment, Inbound, NewDocument, NewValue
from . import rules as rules_mod

STATUS_FOR = {"review": "ready", "hold": "held", "close": "closed", "forward": "ready", "send": "ready"}
MAX_SENDS = 10  # webhook answers per job whose rules may send it on: two webhooks can never ping-pong forever


class StepFailed(SmpldocError):
    pass


@dataclass
class RunSummary:
    completed: int = 0
    failed: int = 0
    held: int = 0
    skipped: int = 0
    rejected: int = 0
    deferred: int = 0
    delivered: int = 0
    delivery_failed: int = 0
    sent: int = 0
    send_failed: int = 0
    waiting: int = 0  # webhook calls a slow service accepted (202) and smpldoc checks back on


# Each step's codes (domain/codes.py): (retried, failed on every attempt). docs/ERRORS.md explains them.
STEP_CODES = {"extract": ("SD-READ-101", "SD-READ-102"), "bundle": ("SD-STORE-101", "SD-STORE-102"),
              "finish": ("SD-STORE-103", "SD-STORE-104"), "rules": ("SD-RULE-101", "SD-RULE-102"),
              "deliver": ("SD-SEND-101", "SD-SEND-102"), "send": ("SD-HOOK-101", "SD-HOOK-102")}


class Runner:
    def __init__(self, mail_in, store, blob, extractor, *, bundles=None, reader=None, mail_out=None, evaluate=None,
                 sleep=time.sleep, max_attempts=3, base_delay=1.0, batch=10, max_forward_bytes=10_000_000,
                 max_forward_files=32, integration=None, hook_secret=None, log=None, clock=time.time, pause_after=3,
                 pause_seconds=300):
        self.mail, self.store, self.blob, self.extractor = mail_in, store, blob, extractor
        self.bundles = bundles  # optional: with a BundleStore every readable document also becomes a bundle
        self.reader = reader  # optional: reads attached PDFs and images (domain/reading.py)
        self.mail_out, self.evaluate = mail_out, evaluate or rules_mod.evaluate
        self.sleep, self.max_attempts, self.base_delay, self.batch = sleep, max_attempts, base_delay, batch
        self.max_forward_bytes, self.max_forward_files = max_forward_bytes, max_forward_files
        # log: takes one dict per line (smpldoc/logs.py, docs/LOGGING.md). The job id is the trace.
        self.log, self.clock = log or (lambda fields: None), clock
        # The sending breaker: after `pause_after` forwards fail in a row, forwarding pauses for `pause_seconds`.
        # Forwards made meanwhile stay queued instead of failing; then one try decides whether to resume.
        self.pause_after, self.pause_seconds = pause_after, pause_seconds
        self._send_failures, self._paused_until = 0, None
        self.integration, self.hook_secret = integration, hook_secret  # webhooks
        self._checks = {}  # job id -> (checks done, next check time) for slow webhooks; a restart checks at once

    def run_once(self, collect_now: bool = False) -> RunSummary:
        summary = RunSummary()
        for job in self.store.list_pending():  # finish work a crash left behind
            self._finish(job, summary)
        for job in self.store.list_to_deliver():  # forwards a person or a crash left queued
            self._deliver(job, summary)
        for job in self.store.list_to_send():  # webhook calls a person or a crash left queued
            self._send(job, summary)
        for message in (self.mail.poll(self.batch, collect_now=True) if collect_now else self.mail.poll(self.batch)):
            self._ingest(message, summary)
        return summary

    # ---- ingest -------------------------------------------------------------------------
    def _ingest(self, message: Inbound, summary: RunSummary) -> None:
        slug = slug_from_recipient(message.recipient)
        company = self.store.find_company_by_slug(slug) if slug else None
        if company is None:
            self.mail.ack(message)  # nothing to attach a job to; do not loop on it
            summary.rejected += 1
            return
        try:
            raw = self.mail.fetch(message)
        except Exception:
            self.mail.nack(message)  # transient: let the adapter hand it out again
            summary.deferred += 1
            return
        parsed = parse_mail(raw)
        raw_key = self.blob.put(company.id, raw)
        docs = [NewDocument(p.filename, p.content_type, self.blob.put(company.id, p.data), len(p.data), p.kind) for p in parsed.parts]
        held = message.verdict != "pass"
        source = f"mid:{parsed.message_id}" if parsed.message_id else f"in:{message.id}"
        job, created = self.store.create_job(company.id, source, message.sender, parsed.subject, raw_key,
                                             "held" if held else "received", docs, recipient=message.recipient)
        outcome = "skipped" if not created else "held" if held else "ok"
        self.store.add_event(company.id, job.id, "ingest", outcome)
        self.mail.ack(message)
        if not created:
            summary.skipped += 1
        elif held:
            summary.held += 1
        else:
            self._finish(job, summary)

    # ---- extract, rules, finish ------------------------------------------------------------
    def _finish(self, job, summary: RunSummary) -> None:
        try:
            if job.status == "received":
                self.store.set_status(job.company_id, job.id, "extracting")
            readings = {}  # document id -> Reading, or the code of why it could not be read
            values = self._retry(job, "extract", lambda: self._extract(job, readings))
            if self.bundles is not None:
                self._retry(job, "bundle", lambda: self._bundle(job, values, readings), detail=lambda note: note)
            decision = self._decide(job, [(v.name, v.value) for v in values])
            status = "ready" if decision.kind == "conflict" else STATUS_FOR.get(decision.action, "ready")
            forward = decision.target if decision.kind == "move" and decision.action == "forward" else ""
            send = decision.target if decision.kind == "move" and decision.action == "send" else ""
            conflict = decision.matched if decision.kind == "conflict" else ()
            self._retry(job, "finish", lambda: self.store.complete_job(job.company_id, job.id, values, status=status,
                                                                       conflict=conflict, forward_target=forward,
                                                                       send_hook=send))
            summary.completed += 1
        except StepFailed as failure:
            self.store.set_status(job.company_id, job.id, "failed", str(failure))
            summary.failed += 1
            return
        if forward:
            self._deliver(self.store.get_job(job.company_id, job.id), summary)
        if send:
            self._send(self.store.get_job(job.company_id, job.id), summary)

    def _extract(self, job, readings) -> list:
        """Field values from every document. An attached PDF or image goes to the reader, once; what it
        found is kept in `readings` for the bundle step. A file the reader refuses is noted, not fatal."""
        values = []
        for doc in self.store.list_documents(job.company_id, job.id):
            data = self.blob.get(job.company_id, doc.blob_key)
            values += [NewValue(doc.id, name, value) for name, value in self.extractor.extract(doc.filename, doc.content_type, data)]
            kind = rd.sniff(data) if self.reader is not None and doc.kind != "body" else ""
            if not kind:
                continue
            try:
                readings[doc.id] = reading = self.reader.read(kind, data)
            except rd.ReadError as e:
                readings[doc.id] = e.code
                continue
            values += [NewValue(doc.id, f.name, f.value) for f in rd.label_fields(reading)]
        return values

    def _bundle(self, job, values, readings) -> str:
        """One bundle per document (docs/BUNDLE_FORMAT.md). Attachments are the documents; the message text
        is one only when nothing is attached. The id is the document's id, so writing again after a crash
        or a reprocess replaces the same bundle. Returns a note for the step event: counts and codes only."""
        company = self.store.get_company(job.company_id)
        if company is None:
            raise StepFailed("UnknownCompany")
        docs = self.store.list_documents(job.company_id, job.id)
        chosen = [d for d in docs if d.kind != "body"] or docs
        pairs = {}
        for v in values:
            pairs.setdefault(v.document_id, []).append((v.name, v.value))
        written, skipped = 0, Counter()
        for doc in chosen:
            read = readings.get(doc.id)
            if isinstance(read, str):
                skipped[read] += 1
                continue
            data = self.blob.get(job.company_id, doc.blob_key)
            files = bundle_writer.build(company=company.slug, bundle_id=doc.id, job_id=job.id, created_at=job.created_at,
                                        sender=job.sender, subject=job.subject, filename=doc.filename,
                                        content_type=doc.content_type, data=data, pairs=pairs.get(doc.id, []), reading=read)
            if files is None:
                skipped[bundle_writer.skip_reason(doc.content_type, data)] += 1
                continue
            self.bundles.put(company.slug, doc.id, files)
            written += 1
        note = f"{written} written"
        if skipped:
            note += f", {sum(skipped.values())} skipped ({', '.join(sorted(skipped))})"
        return note

    def _decide(self, job, values=(), rules=None, veto=lambda decision: ""):
        """Evaluate the company's rules (or the ones given) on the job and its values. A rule problem never
        loses the job: it waits for a person. `veto` names why a move must not be made; it then counts as none."""
        rules = self.store.list_rules(job.company_id, enabled_only=True) if rules is None else rules
        if not rules:
            self.store.add_event(job.company_id, job.id, "rules", "ok", 1, "none")
            return rules_mod.Decision("none")
        docs = self.store.list_documents(job.company_id, job.id)
        body = next((self.blob.get(job.company_id, d.blob_key).decode("utf-8", "replace") for d in docs if d.kind == "body"), "")
        facts = rules_mod.Facts(job.sender, job.recipient, job.subject, body[:rules_mod.MAX_BODY],
                                tuple((d.filename, d.content_type) for d in docs if d.kind != "body"), tuple(values))
        try:
            decision = self._retry(job, "rules", lambda: self.evaluate(rules, facts),
                                   detail=lambda d: veto(d) or (d.action if d.kind == "move" else d.kind))
        except StepFailed:
            return rules_mod.Decision("none")
        return rules_mod.Decision("none") if veto(decision) else decision

    # ---- deliver --------------------------------------------------------------------------
    def _deliver(self, job, summary: RunSummary) -> None:
        def fail(name):
            self.log({"lane": "engine", "component": "engine.deliver", "event": "step.failed", "level": "error",
                      "code": "SD-SEND-103", "trace": job.id, "company": job.company_id, "step": "deliver",
                      "span": "deliver#1", "error": name})
            self.store.add_event(job.company_id, job.id, "deliver", "failed", 1, name)
            self.store.settle_delivery(job.company_id, job.id, False, name)
            summary.delivery_failed += 1

        if self.mail_out is None:
            return fail("NotConfigured")
        if self._paused_until is not None and self.clock() < self._paused_until:
            return  # forwarding is paused (SD-SEND-104): the forward waits in the queue
        target = self.store.get_target(job.company_id, job.forward_target)
        try:
            if target is None:
                raise ForwardError("the forward target no longer exists")
            outgoing = self._compose(job, target)
        except ForwardError:
            return fail("ForwardError")
        try:
            self._retry(job, "deliver", lambda: self.mail_out.send(outgoing))
        except StepFailed as failure:
            self.store.settle_delivery(job.company_id, job.id, False, str(failure))
            summary.delivery_failed += 1
            self._send_failures += 1
            if self._paused_until is not None or self._send_failures >= self.pause_after:
                self._paused_until = self.clock() + self.pause_seconds
                self.log({"lane": "engine", "component": "engine.deliver", "event": "breaker.open", "level": "warn",
                          "code": "SD-SEND-104", "failures": self._send_failures, "seconds": self.pause_seconds})
            return
        self.store.settle_delivery(job.company_id, job.id, True)
        summary.delivered += 1
        if self._paused_until is not None:
            self.log({"lane": "engine", "component": "engine.deliver", "event": "breaker.closed", "failures": self._send_failures})
        self._send_failures, self._paused_until = 0, None

    def _compose(self, job, target):
        docs = self.store.list_documents(job.company_id, job.id)
        files = [d for d in docs if d.kind != "body"]
        if len(files) > self.max_forward_files or sum(d.size for d in files) > self.max_forward_bytes:
            raise ForwardError("too much to email")  # checked before any file is read into memory
        attachments = [Attachment(d.filename, d.content_type, self.blob.get(job.company_id, d.blob_key)) for d in files]
        body = next((self.blob.get(job.company_id, d.blob_key).decode("utf-8", "replace") for d in docs if d.kind == "body"), "")
        values = [(v.name, v.value) for v in self.store.list_field_values(job.company_id, job.id)]
        return build_outgoing(job_id=job.id, sender=job.sender, subject=job.subject, recipient=job.recipient, received=job.created_at,
                              label=f"Forwarded to {target.name}", to=target.address, attachments=attachments, values=values,
                              body=body, max_bytes=self.max_forward_bytes, max_files=self.max_forward_files)

    # ---- send to a webhook (docs/INTEGRATIONS.md) -------------------------------------------
    def _send(self, job, summary: RunSummary) -> None:
        """Call the job's queued webhook, or check back on a slow one. A failure holds the job for a person
        unless the operator chose to carry on. Events record counts and error class names only, never what
        was sent or answered."""
        hook = self.store.get_hook(job.company_id, job.send_hook)

        def fail(name, status):
            self._checks.pop(job.id, None)
            self.store.settle_send(job.company_id, job.id, False, status=status, error=name)
            summary.send_failed += 1

        if hook is None:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "NoSuchHook")
            return fail("NoSuchHook", "ready")
        on_fail = "held" if hook.on_fail == "hold" else "ready"
        if self.integration is None:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "NotConfigured")
            return fail("NotConfigured", on_fail)
        if job.send_poll:
            return self._check_back(job, hook, on_fail, fail, summary)
        docs = self.store.list_documents(job.company_id, job.id)
        body = hooks.build_body(job, self.store.list_field_values(job.company_id, job.id), docs, hook)

        def call():
            headers = hooks.request_headers(job, hook, body, self.hook_secret, int(self.clock()))
            answer = self.integration.call(hook.url, body, headers, hooks.call_timeout(hook))
            if answer.status == 202 and hook.wait != "none":
                where = hooks.status_address(hook, answer.location, answer.body)
                if where:
                    return "wait", where, answer.retry_after
            return "answer", hooks.read_answer(hook, answer.body), None

        try:
            kind, got, retry_after = self._retry(
                job, "send", call, outcome=lambda r: "waiting" if r[0] == "wait" else "ok",
                detail=lambda r: "" if r[0] == "wait" or not r[1] else f"{len(r[1])} values kept")
        except StepFailed as failure:
            return fail(str(failure), on_fail)
        if kind == "wait":
            now = int(self.clock())
            self.store.wait_send(job.company_id, job.id, got, now + hooks.WAITS[hook.wait])
            self._checks[job.id] = (0, now + hooks.next_poll_delay(0, retry_after))
            summary.waiting += 1
            return
        self._answered(job, hook, got, summary)

    def _check_back(self, job, hook, on_fail, fail, summary: RunSummary) -> None:
        """One check of a slow webhook's status address, when it is due. Still working (202) or busy: check
        again later, writing nothing. A final answer is read like any answer. The wait running out holds
        the job (HookTimedOut) unless the operator chose to carry on."""
        now = int(self.clock())
        if now >= job.send_deadline:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "HookTimedOut")
            return fail("HookTimedOut", on_fail)
        done, due = self._checks.get(job.id, (0, 0))
        if now < due:
            summary.waiting += 1
            return
        try:
            answer = self.integration.poll(job.send_poll, hooks.poll_headers(job, job.send_poll, self.hook_secret, now),
                                           hooks.CALL_LIMIT)
            if answer.status == 202:
                self._checks[job.id] = (done + 1, now + hooks.next_poll_delay(done + 1, answer.retry_after))
                summary.waiting += 1
                return
            kept = hooks.read_answer(hook, answer.body)
        except IntegrationError as e:
            if not e.permanent:
                self._checks[job.id] = (done + 1, now + hooks.next_poll_delay(done + 1, None))
                summary.waiting += 1
                return
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, type(e).__name__)
            return fail(type(e).__name__, on_fail)
        self._checks.pop(job.id, None)
        self.store.add_event(job.company_id, job.id, "send", "ok", 1, f"{len(kept)} values kept" if kept else "")
        self._answered(job, hook, kept, summary)

    def _answered(self, job, hook, kept, summary: RunSummary) -> None:
        """Keep the answer and let the rules that read it move the job on, in one event. Only rules with a
        condition on value.<webhook>.KEY run, never a send back to the same webhook, and at most MAX_SENDS
        answers per job may send it on, so nothing can loop."""
        cid = job.company_id
        prefix = hook.name + "."
        values = [(v.name, v.value) for v in self.store.list_field_values(cid, job.id) if not v.name.startswith(prefix)] + list(kept)
        rules = rules_mod.answer_rules(self.store.list_rules(cid, enabled_only=True), hook.name)
        sends = sum(1 for e in self.store.list_events(cid, job.id) if e.step == "send" and e.outcome == "ok")

        def veto(d):
            if d.kind == "move" and d.action == "send":
                if d.target == hook.name:
                    return "loop"
                if sends >= MAX_SENDS:
                    return "limit"
            return ""

        decision = self._decide(job, values, rules, veto) if rules else rules_mod.Decision("none")
        move = decision.action if decision.kind == "move" else ""
        self.store.settle_send(cid, job.id, True, [NewValue("", name, value) for name, value in kept],
                               status=STATUS_FOR.get(move, "ready"),
                               conflict=decision.matched if decision.kind == "conflict" else (),
                               forward_target=decision.target if move == "forward" else "",
                               send_hook=decision.target if move == "send" else "")
        summary.sent += 1
        if move == "forward":
            self._deliver(self.store.get_job(cid, job.id), summary)
        # a send to the next webhook goes out on the next cycle

    # ---- retries --------------------------------------------------------------------------
    def _retry(self, job, step, action, detail=lambda result: "", outcome=lambda result: "ok"):
        retry_code, failed_code = STEP_CODES[step]
        where = {"trace": job.id, "company": job.company_id, "step": step}
        for attempt in range(1, self.max_attempts + 1):
            started = self.clock()
            try:
                result = action()
            except Exception as exc:  # a crash (BaseException) is deliberately not caught
                name = type(exc).__name__  # the message may hold document text: never store it
                ms = int((self.clock() - started) * 1000)
                if attempt == self.max_attempts or getattr(exc, "permanent", False):
                    self.log({"lane": "engine", "component": f"engine.{step}", **where, "event": "step.failed", "level": "error", "code": failed_code,
                              "span": f"{step}#{attempt}", "attempt": attempt, "ms": ms, "error": name})
                    self.store.add_event(job.company_id, job.id, step, "failed", attempt, name)
                    raise StepFailed(name) from None
                self.log({"lane": "engine", "component": f"engine.{step}", **where, "event": "step.retry", "level": "warn", "code": retry_code,
                          "span": f"{step}#{attempt}", "attempt": attempt, "ms": ms, "error": name})
                self.store.add_event(job.company_id, job.id, step, "retry", attempt, name)
                self.sleep(self.base_delay * 2 ** (attempt - 1))
            else:
                self.log({"lane": "engine", "component": f"engine.{step}", **where, "event": "step.ok", "level": "debug",
                          "outcome": outcome(result), "span": f"{step}#{attempt}", "attempt": attempt, "ms": int((self.clock() - started) * 1000)})
                self.store.add_event(job.company_id, job.id, step, outcome(result), attempt, detail(result))
                return result

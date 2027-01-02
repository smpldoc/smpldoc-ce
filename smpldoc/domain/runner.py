"""The job pipeline: ingest -> extract -> bundle -> rules -> finish, then deliver when a forward is queued, or
send when a webhook call or an upload is queued (docs/INTEGRATIONS.md, docs/PLUGINS.md).
Each step is retried with backoff and writes a step event. Unfinished jobs and queued forwards resume
after a crash. Self-healing (docs/OPERATIONS.md): each piece of work runs under a strike, so one broken job
never stops the others and is set aside after three tries; mail over the size limit is refused without
being fetched; work queued but not moving for SMPLDOC_STALL_MINUTES is reported. Nothing here imports a
cloud library."""
import errno
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from . import ahead as ahead_mod
from . import bundle_writer
from . import doctype
from . import entries
from . import flows
from . import hooks
from . import known_fields as kf
from . import plugins as plugins_mod
from . import reading as rd
from . import word_file
from .deliver import build_outgoing
from .errors import ForwardError, HookUnreachable, IntegrationError, MessageTooLarge, RuleTimeout, SmpldocError, StillRunning, StorageDown
from .intake import parse_mail, slug_from_recipient
from .models import Attachment, Document, Inbound, NewDocument, NewValue, OutgoingMail
from . import rules as rules_mod
from .strikes import LIMIT, Strikes

STATUS_FOR = {"review": "ready", "hold": "held", "close": "closed", "forward": "ready", "send": "ready"}
BATCH = "batch"  # the strike that stands while emails are worked on ahead
CAREFUL_SECONDS = 900  # after a crash while working ahead: longer than any mail source keeps an email it handed out
MAX_SENDS = 10  # webhook answers per job whose rules may send it on: two webhooks can never ping-pong forever


# What a disk says when nothing can be saved on it: full, over quota, read-only, broken, no permission.
DISK_DOWN = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO, errno.EACCES})


class StepFailed(SmpldocError):
    pass


def _storage_is_down(exc) -> bool:
    return isinstance(exc, StorageDown) or (isinstance(exc, OSError) and exc.errno in DISK_DOWN)


# How much of the mail source's lease one collection may use. What is not begun by then is handed back.
LEASE_PART = 0.8


class _MailWaits(Exception):
    """The mail source did not hand over an email. It was given back, or its lease ends, and it comes again."""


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
                 pause_seconds=300, max_message_bytes=25_000_000, strikes=None, pulse=None, stall_minutes=60,
                 outputs=None, pick=None, second=None, index=None, to_pdf=None, size=None):
        self.mail, self.store, self.blob, self.extractor = mail_in, store, blob, extractor
        self.bundles = bundles  # optional: with a BundleStore every readable document also becomes a bundle
        self.reader = reader  # optional: reads attached PDFs and images (domain/reading.py)
        self.mail_out, self.evaluate = mail_out, evaluate or rules_mod.evaluate
        self.sleep, self.max_attempts, self.base_delay, self.batch = sleep, max_attempts, base_delay, batch
        self.max_forward_bytes, self.max_forward_files = max_forward_bytes, max_forward_files
        # log: takes one dict per line (smpldoc/logs.py, docs/OPERATIONS.md). The job id is the trace.
        self.log, self.clock = log or (lambda fields: None), clock
        # The sending breaker: after `pause_after` forwards fail in a row, forwarding pauses for `pause_seconds`.
        # Forwards made meanwhile stay queued instead of failing; then one try decides whether to resume.
        self.pause_after, self.pause_seconds = pause_after, pause_seconds
        self._send_failures, self._paused_until = 0, None
        self.integration, self.hook_secret = integration, hook_secret  # webhooks
        # upload plugins (docs/PLUGINS.md): find(company_id, name) -> plugin or None; put(plugin, [(key, bytes)]) -> count
        self.outputs = outputs
        # the second reader (docs/modules/openrouter.md): read(job, docs, found), compare_later(job, docs), compared()
        self.second = second
        self.index = index  # search over the full text (adapters/text_index.py): put(company, job, document, file name, text)
        self.to_pdf = to_pdf  # to_pdf(kind, bytes): a scan as a searchable PDF, or b""
        self.pick = pick or plugins_mod.pick  # which file names a plugin's pattern takes
        self._uploads = {}  # job id -> the attempt that is running beside the engine
        # The same pause for each webhook: (company, name, address) -> [failures in a row, paused until, since (wall time)]
        self._hooks = {}
        self._checks = {}  # job id -> (checks done, next check time) for slow webhooks; a restart checks at once
        self.max_message_bytes = max_message_bytes
        self.strikes = strikes if strikes is not None else Strikes()  # docs/OPERATIONS.md
        self.pulse = pulse or (lambda: None)  # the watchdog's pulse (smpldoc/watchdog.py): ticked as work moves
        self.stall_seconds, self._stalled, self._stall_said = stall_minutes * 60, None, 0.0
        self._storage_down = False
        # size() -> ahead.Size, asked before every collection (smpldoc/sizing.py). None: one email after the other.
        # After a crash while working ahead nobody can tell which email did it, so for a while there is nothing beside
        # the one being worked on, and only that one gets a strike.
        self.size, self._ahead, self._said_size = size or ahead_mod.Size, None, None
        self._careful_until = self.clock() + CAREFUL_SECONDS if self.strikes.left(BATCH) else 0.0

    def run_once(self, collect_now: bool = False) -> RunSummary:
        summary = RunSummary()
        for job in self.store.list_pending():  # finish work a crash left behind
            self._guarded(f"job:{job.id}", job, lambda j=job: self._finish(j, summary), self._set_aside_job, summary)
        for job in self.store.list_to_deliver():  # forwards a person or a crash left queued
            self._guarded(f"deliver:{job.id}", job, lambda j=job: self._deliver(j, summary), self._set_aside_forward, summary)
        for job in self.store.list_to_send():  # webhook calls a person or a crash left queued
            self._guarded(f"send:{job.id}", job, lambda j=job: self._send(j, summary), self._set_aside_send, summary)
        down, begun, handled, back = False, self.clock(), 0, 0
        messages = self.mail.poll(self.batch, collect_now=True) if collect_now else self.mail.poll(self.batch)
        self._start_ahead(messages)
        try:
            for message in messages:
                if handled and not down and self.clock() - begun > LEASE_PART * (getattr(self.mail, "lease", None) or float("inf")):
                    self._tell_source("nack", message)  # before its lease ends, so it is first in the next collection
                    summary.deferred, back = summary.deferred + 1, back + 1
                    continue
                handled += 1
                if self._ahead is not None:
                    self._ahead.reached(message)
                down = down or not self._guarded(f"mail:{message.id}", None, lambda m=message: self._ingest(m, summary),
                                                 lambda _job, m=message: self._set_aside_mail(m), summary)
                if down:  # nothing can be saved: this one and the rest wait at their source
                    self._tell_source("nack", message)
                    summary.deferred += 1
            self._end_ahead()
        finally:  # a crash leaves the batch's strike, as it leaves the email's
            if self._ahead is not None:
                self._ahead.stop()
                self._ahead = None
        if back:
            self.log({"lane": "engine", "component": "engine.mail_in", "event": "collect.handed_back", "count": back})
        self._write_compared()
        self._check_flow()
        trouble = getattr(self.mail, "trouble", None)
        if trouble is not None:  # the mail source is down; the plugins' files were handled all the same
            trouble.summary = summary
            raise trouble
        return summary

    # ---- several emails at once (docs/OPERATIONS.md) --------------------------------------------
    def _start_ahead(self, messages) -> None:
        """Have the emails after the current one fetched and read beside the engine (domain/ahead.py)."""
        beside = getattr(self.mail, "beside", None)  # which emails the source can hand over while it is asked for others
        if beside is None or len(messages) < 2 or self.clock() < self._careful_until:
            return
        size = self.size()
        if not size.works_ahead:
            return
        try:
            self.strikes.begin(BATCH)
        except OSError:
            return  # the disk is full: the first email says so
        if size != self._said_size:
            self._said_size = size
            self.log({"lane": "engine", "component": "engine.runner", "event": "size", "readers": size.readers, "ahead": size.ahead})
        known = {}

        def company(message):
            slug = slug_from_recipient(message.recipient)
            if slug not in known:
                known[slug] = slug is not None and self.store.find_company_by_slug(slug) is not None
            return known[slug]
        # Only what the engine itself will fetch: not mail for nobody, nor mail over the limit.
        wanted = [m for m in messages if beside(m) and m.size <= self.max_message_bytes and company(m)]
        self._ahead = ahead_mod.Ahead(size, wanted, fetch=self.mail.fetch, documents=self._documents,
                                      read=self.reader.read if self.reader is not None else None,
                                      may_read=lambda m: self.reader is not None and m.verdict == "pass")

    def _end_ahead(self) -> None:
        if self._ahead is not None:
            self._ahead.finish()
            try:
                self.strikes.end(BATCH)
            except OSError:
                pass  # the same full disk

    @staticmethod
    def _documents(raw) -> list:
        """[(kind, bytes)] of the attachments that _read_doc gives the reader."""
        return [(kind, p.data) for p in parse_mail(raw).parts if p.kind != "body" and (kind := rd.sniff(p.data))]

    # ---- self-healing (docs/OPERATIONS.md) ------------------------------------------------------
    def _guarded(self, key, job, work, set_aside, summary: RunSummary) -> bool:
        """Run one piece of work under a strike. An unexpected error is logged and leaves the strike, and
        the cycle goes on to the next piece. Work that broke LIMIT times (errors, crashes or hangs, counted
        across restarts) is set aside for a person instead of being run again. A storage that is down is not
        the work's fault: a message or a job gets its strike back and waits. Returns False then. Nor is a mail
        source that goes away in the middle of an email: the email gets its strike back and comes again."""
        where = {"trace": job.id, "company": job.company_id} if job is not None else {}
        try:
            self._run_guarded(key, job, work, set_aside, summary, where)
        except _MailWaits:
            self.strikes.give_back(key)
            summary.deferred += 1
        except Exception as exc:
            if not _storage_is_down(exc):
                raise
            self._storage_down = True
            self.log({"lane": "engine", "component": "engine.storage", **where, "event": "storage.down", "level": "error",
                      "code": "SD-STORE-106", "work": key.split(":", 1)[0], "error": type(exc).__name__})
            # A forward or a webhook call may have gone out before the write failed: it keeps its strike, so
            # it is never sent over and over.
            if key.startswith(("mail:", "job:")):
                try:
                    self.strikes.give_back(key)
                except OSError:
                    pass  # the same full disk: the count in memory is right
            return False
        return True

    def _run_guarded(self, key, job, work, set_aside, summary, where) -> None:
        tries = self.strikes.begin(key)
        if tries > LIMIT:
            set_aside(job)
            self.strikes.end(key)
            self.log({"lane": "engine", "component": "engine.flow", **where, "event": "work.set_aside", "level": "error",
                      "code": "SD-RUN-103", "work": key.split(":", 1)[0], "tries": tries - 1})
            summary.failed += 1
            return
        self.pulse()
        try:
            work()
        except Exception as exc:  # the message may hold document text: log the class only. A crash is not caught.
            if isinstance(exc, _MailWaits) or _storage_is_down(exc):
                raise
            self.log({"lane": "engine", "component": "engine.runner", **where, "event": "work.error", "level": "warn",
                      "code": "SD-RUN-102", "work": key.split(":", 1)[0], "try": tries, "error": type(exc).__name__})
            return
        self.strikes.end(key)

    def _saved(self) -> None:
        """Something was saved: after an outage, say the storage works again."""
        if self._storage_down:
            self._storage_down = False
            self.log({"lane": "engine", "component": "engine.storage", "event": "storage.back"})

    def _set_aside_job(self, job):
        self.store.add_event(job.company_id, job.id, "guard", "failed", LIMIT, "Quarantined")
        self.store.set_status(job.company_id, job.id, "failed", "Quarantined")

    def _set_aside_forward(self, job):
        self.store.add_event(job.company_id, job.id, "deliver", "failed", LIMIT, "Quarantined")
        self.store.settle_delivery(job.company_id, job.id, False, "Quarantined")

    def _set_aside_send(self, job):
        self._checks.pop(job.id, None)
        self._uploads.pop(job.id, None)
        self.store.add_event(job.company_id, job.id, "send", "failed", LIMIT, "Quarantined")
        self.store.settle_send(job.company_id, job.id, False, status="held", error="Quarantined")

    def _set_aside_mail(self, message: Inbound):
        """A message that broke the engine three times is kept as a failed job holding its raw mail, unread,
        so a person can see it and nothing is lost. Its parts are not parsed: that is what kept breaking.
        Reprocessing it reads the raw mail (_read_again)."""
        slug = slug_from_recipient(message.recipient)
        company = self.store.find_company_by_slug(slug) if slug else None
        if company is None:
            self._tell_source("ack", message)
            return
        raw_key = self.blob.put(company.id, self._fetch(message))
        job, created = self.store.create_job(company.id, f"in:{message.id}", message.sender, "", raw_key, "failed", [],
                                             recipient=message.recipient)
        if created:
            self.store.add_event(company.id, job.id, "ingest", "ok" if message.verdict == "pass" else "held")
            self.store.add_event(company.id, job.id, "guard", "failed", LIMIT, "Quarantined")
            self.store.set_status(company.id, job.id, "failed", "Quarantined")
        self._tell_source("ack", message)

    def _too_large(self, company, message: Inbound, summary: RunSummary) -> None:
        """Refuse a message over the size limit once, and show it: a failed job with no files. It is
        acknowledged, so the source never hands it out again."""
        job, created = self.store.create_job(company.id, f"in:{message.id}", message.sender, "", "", "failed", [],
                                             recipient=message.recipient)
        if created:
            self.store.add_event(company.id, job.id, "ingest", "failed", 1, "TooLarge")
            self.store.set_status(company.id, job.id, "failed", "TooLarge")
        self._tell_source("ack", message)
        summary.rejected += 1
        self.log({"lane": "engine", "component": "engine.mail_in", "trace": job.id, "company": company.id,
                  "event": "message.too_large", "level": "warn", "code": "SD-MAIL-103", "bytes": message.size,
                  "limit": self.max_message_bytes})

    def _check_flow(self) -> None:
        """Work that should be moving but is not (docs/OPERATIONS.md, "Says it is working, but nothing comes
        out"): a forward or a webhook call queued with nothing done for SMPLDOC_STALL_MINUTES, or a job left
        unfinished after this cycle. Said when it starts, again each hour while it lasts, and once when it clears."""
        if not self.stall_seconds:
            return
        now, stuck = self.clock(), Counter()
        if pending := len(self.store.list_pending()):
            stuck["unfinished"] = pending
        for kind, jobs in (("forward", self.store.list_to_deliver()), ("webhook", self.store.list_to_send())):
            for job in jobs:
                if kind == "webhook" and job.send_poll:
                    continue  # a slow webhook has its own deadline (docs/INTEGRATIONS.md)
                events = self.store.list_events(job.company_id, job.id)
                last = events[-1].at if events else job.created_at
                if now - datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp() > self.stall_seconds:
                    stuck[kind] += 1
        if stuck:
            if dict(stuck) != self._stalled or now - self._stall_said >= 3600:
                self.log({"lane": "engine", "component": "engine.flow", "event": "jobs.stalled", "level": "warn",
                          "code": "SD-RUN-105", "minutes": self.stall_seconds // 60, **dict(stuck)})
                self._stall_said = now
            self._stalled = dict(stuck)
        elif self._stalled:
            self.log({"lane": "engine", "component": "engine.flow", "event": "jobs.moving"})
            self._stalled = None

    # ---- ingest -------------------------------------------------------------------------
    def _tell_source(self, call, message: Inbound) -> None:
        """Acknowledge an email or give it back. A source that does not answer hands it out again by itself, and an
        email that is already a job is known then, so this never stops the work."""
        try:
            getattr(self.mail, call)(message)
        except Exception as exc:
            self._message_waits(call, exc)

    def _message_waits(self, call, exc):
        self.log({"lane": "engine", "component": "engine.mail_in", "event": "message.waits", "call": call,
                  "error": type(exc).__name__})

    def _fetch(self, message: Inbound) -> bytes:
        try:
            return self._ahead.raw(message) if self._ahead is not None else self.mail.fetch(message)
        except MessageTooLarge:
            raise
        except Exception as exc:  # transient: let the adapter hand it out again
            self._message_waits("fetch", exc)
            self._tell_source("nack", message)
            raise _MailWaits() from None

    def _ingest(self, message: Inbound, summary: RunSummary) -> None:
        slug = slug_from_recipient(message.recipient)
        company = self.store.find_company_by_slug(slug) if slug else None
        if company is None:
            self._tell_source("ack", message)  # nothing to attach a job to; do not loop on it
            summary.rejected += 1
            return
        if message.size > self.max_message_bytes:
            return self._too_large(company, message, summary)
        try:
            raw = self._fetch(message)
        except MessageTooLarge:
            return self._too_large(company, message, summary)
        parsed = parse_mail(raw)
        raw_key = self.blob.put(company.id, raw)
        docs = self._save_parts(company.id, parsed)
        held = message.verdict != "pass"
        source = f"mid:{parsed.message_id}" if parsed.message_id else f"in:{message.id}"
        job, created = self.store.create_job(company.id, source, message.sender, parsed.subject, raw_key,
                                             "held" if held else "received", docs, recipient=message.recipient)
        outcome = "skipped" if not created else "held" if held else "ok"
        self.store.add_event(company.id, job.id, "ingest", outcome)
        self._saved()
        if self._ahead is not None:
            self._ahead.later(lambda: self._tell_source("ack", message))
        else:
            self._tell_source("ack", message)
        self.strikes.end(f"mail:{message.id}")  # from here the job carries the work, under its own strike
        if not created:
            summary.skipped += 1
        elif held:
            summary.held += 1
            self._tell_held(job)
        else:
            self._guarded(f"job:{job.id}", job, lambda: self._finish(job, summary), self._set_aside_job, summary)

    def _save_parts(self, company_id, parsed) -> list:
        return [NewDocument(p.filename, p.content_type, self.blob.put(company_id, p.data), len(p.data), p.kind) for p in parsed.parts]

    def _read_again(self, job, summary: RunSummary) -> bool:
        """A person reprocesses a message that was set aside before its parts were read: read the raw mail
        now, as a new job, and close this one with a note of where it went. The new job starts as the mail
        would have: held unless its sender was trusted. Safe to repeat: one message makes one new job."""
        if not job.raw_key or self.store.list_documents(job.company_id, job.id):
            return False
        parsed = self._retry(job, "extract", lambda: parse_mail(self.blob.get(job.company_id, job.raw_key)))
        if not parsed.parts:
            return False
        trusted = any(e.step == "ingest" and e.outcome == "ok" for e in self.store.list_events(job.company_id, job.id))
        source = f"mid:{parsed.message_id}" if parsed.message_id else f"again:{job.id}"
        new, created = self.store.create_job(job.company_id, source, job.sender, parsed.subject, job.raw_key,
                                             "received" if trusted else "held", self._save_parts(job.company_id, parsed),
                                             recipient=job.recipient)
        if created:
            self.store.add_event(job.company_id, new.id, "ingest", "ok" if trusted else "held")
        self.store.add_event(job.company_id, job.id, "guard", "ok", 1, f"read again as job {new.id}")
        self.store.set_status(job.company_id, job.id, "closed")
        if created and trusted:
            self._guarded(f"job:{new.id}", new, lambda: self._finish(new, summary), self._set_aside_job, summary)
        return True

    # ---- extract, rules, finish ------------------------------------------------------------
    def _finish(self, job, summary: RunSummary) -> None:
        try:
            if job.status == "received":
                self.store.set_status(job.company_id, job.id, "extracting")
            if self._read_again(job, summary):
                return
            readings = {}  # document id -> Reading, or the code of why it could not be read
            texts = {}  # document id -> its text, for the search index
            values = self._retry(job, "extract", lambda: self._extract(job, readings, texts))
            asked = self._ask_second(job, values, readings)
            values += self._place(job, values, readings)
            if self.bundles is not None:
                self._retry(job, "bundle", lambda: self._bundle(job, values, readings), detail=lambda note: note)
            wait = asked is not None and asked.hold  # a person looks before any rule acts
            pairs = [(v.name, v.value) for v in values]
            flow, decision = (None, rules_mod.Decision("move", "hold")) if wait else self._start_flow(job, pairs)
            decision = decision or self._decide(job, pairs)
            status = "ready" if decision.kind == "conflict" else STATUS_FOR.get(decision.action, "ready")
            forward = decision.target if decision.kind == "move" and decision.action == "forward" else ""
            send = decision.target if decision.kind == "move" and decision.action == "send" else ""
            conflict = decision.matched if decision.kind == "conflict" else ()
            self._retry(job, "finish", lambda: self.store.complete_job(job.company_id, job.id, values, status=status,
                                                                       conflict=conflict, forward_target=forward,
                                                                       send_hook=send))
            self._flow_over(job, flow, decision)
            self._saved()
            summary.completed += 1
            self._index(job, texts)
            if status == "held":
                self._tell_held(job)
            if self.second is not None and asked is None:
                self.second.compare_later(job, self._read_docs(job, readings))
        except StepFailed as failure:
            self.store.set_status(job.company_id, job.id, "failed", str(failure))
            summary.failed += 1
            return
        if forward:
            self._deliver(self.store.get_job(job.company_id, job.id), summary)
        if send:
            self._send(self.store.get_job(job.company_id, job.id), summary)

    def _write_compared(self) -> None:
        """Write what the second reader's comparisons found into the jobs' histories. They change nothing else."""
        for job, outcome, details in self.second.compared() if self.second is not None else ():
            for detail in details:
                self.store.add_event(job.company_id, job.id, "compare", outcome, 1, detail)

    def _extract(self, job, readings, texts) -> list:
        """Field values from every document, and its type. An attached PDF or image goes to the reader, once; what it
        found is kept in `readings` for the bundle step. A file the reader refuses is noted, not fatal. The type
        (domain/doctype.py) is part of reading: every document gets one here, before anything is decided about it."""
        values = []
        docs = self.store.list_documents(job.company_id, job.id)
        files = [d for d in docs if d.kind != "body"] or docs  # the message text is a document only when nothing is attached
        tags = [doctype.Tag(t.name, t.settings["type"], tuple(t.settings["markers"])) for t in self.store.list_entries(job.company_id, "tag")]
        for doc in docs:
            found, text = self._read_doc(job, doc, readings, typed=doc in files)
            if doc in files:
                names = [n for n, _ in found]
                type_, tagged = doctype.decide(text, field_names=names, subject=job.subject, filename=doc.filename, tags=tags)
                got = readings.get(doc.id)
                page = got if isinstance(got, rd.Reading) else kf.from_text(text)
                found += [(f.name, f.value) for f in kf.find(page, have=names, doc_type=type_, reasoned=isinstance(got, rd.Reading))]
                found += [(entries.TYPE, type_)] + [(entries.TAG, t) for t in tagged]
                texts[doc.id] = text
            values += [NewValue(doc.id, name, value) for name, value in found]
        return values

    def _place(self, job, values, readings) -> list:
        """What smpldoc adds once a job is read: the folder it lands in, and what a person should look at. A job a person
        moved to a folder stays there when it is read again."""
        folders = {f.name: f.settings for f in self.store.list_entries(job.company_id, "folder")}
        kinds = [v.value for v in values if v.name in (entries.TYPE, entries.TAG)]
        before = next((v.value for v in self.store.list_field_values(job.company_id, job.id) if v.name == entries.FOLDER), "")
        folder = before if before in folders else entries.folder_for(folders, recipient=job.recipient, sender=job.sender, kinds=kinds)
        out = [NewValue("", entries.FOLDER, folder)] if folder else []
        for v in values:
            if v.name != entries.TYPE:
                continue
            mine = [x.name for x in values if x.document_id == v.document_id and not x.name.startswith(entries.PREFIX)]
            if isinstance(readings.get(v.document_id), str) and not mine:
                out.append(NewValue(v.document_id, entries.CHECK, "could not be read"))
            elif v.value in ("bill", "receipt") and not any("total" in n or "amount" in n for n in mine):
                out.append(NewValue(v.document_id, entries.CHECK, "no total found"))
        return out

    def _index(self, job, texts) -> None:
        """Search is a convenience: a document that cannot be added never stops its job."""
        if self.index is None:
            return
        names = {d.id: d.filename for d in self.store.list_documents(job.company_id, job.id)}
        for doc_id, text in texts.items():
            try:
                self.index.put(job.company_id, job.id, doc_id, names.get(doc_id, ""), text)
            except Exception as exc:
                self.log({"lane": "engine", "component": "engine.index", "trace": job.id, "company": job.company_id,
                          "event": "index.failed", "level": "warn", "code": "SD-STORE-107", "error": type(exc).__name__})
                return

    def _tell_held(self, job) -> None:
        """Say by email that a job waits for a person, when the operator named who hears it. One try: the job is in the
        portal either way. Only the mailbox and the job are named, nothing from the mail."""
        notice = next(iter(self.store.list_entries(job.company_id, "notice")), None)
        target = self.store.get_target(job.company_id, notice.settings["target"]) if notice and self.mail_out is not None else None
        if target is None:
            return
        company = self.store.get_company(job.company_id)
        text = (f"A document in mailbox {company.slug} is held and waits for a person.\n\nJob {job.id}\n"
                "Open it in your smpldoc portal, under Jobs, Held.\n")
        try:
            self.mail_out.send(OutgoingMail(target.address, f"Held in {company.slug}: one document waits for you", text))
            self.store.add_event(job.company_id, job.id, "notice", "ok")
        except Exception as exc:
            self.store.add_event(job.company_id, job.id, "notice", "failed", 1, type(exc).__name__)

    def _read_doc(self, job, doc, readings, typed) -> tuple:
        """([(name, value)] on `Name: value` lines, the text) of one document."""
        data = self.blob.get(job.company_id, doc.blob_key)
        found = list(self.extractor.extract(doc.filename, doc.content_type, data))
        if doc.content_type.split(";")[0].strip().lower() == "text/plain":
            text = data[:bundle_writer.MAX_TEXT_BYTES].decode("utf-8", "replace")
        else:
            text = word_file.text(data) if typed else ""
            if text:
                found += self.extractor.extract(doc.filename, "text/plain", text.encode())
        kind = rd.sniff(data) if self.reader is not None and doc.kind != "body" else ""
        if not kind:
            return found, text
        where, started = {"trace": job.id, "company": job.company_id, "kind": kind}, self.clock()
        try:
            readings[doc.id] = reading = (self._ahead.reading if self._ahead is not None else self.reader.read)(kind, data)
        except rd.ReadError as e:
            readings[doc.id] = e.code
            self.log({"lane": "engine", "component": "engine.extract", **where, "event": "document.unread", "level": "warn",
                      "code": "SD-READ-103", "reason": e.code, "ms": int((self.clock() - started) * 1000)})
            return found, text
        self.log({"lane": "engine", "component": "engine.extract", **where, "event": "document.read", "level": "debug",
                  "source": "ocr" if any(p.source == "ocr" for p in reading.pages) else "pdf-text",
                  "pages": len(reading.pages), "ms": int((self.clock() - started) * 1000)})
        return found + [(f.name, f.value) for f in rd.label_fields(reading)], rd.plain_text(reading)

    def _read_docs(self, job, readings) -> list:
        """What went to the reader, for the second one: (document id, a function that gives its bytes, what came of it)."""
        return [(d.id, lambda key=d.blob_key: self.blob.get(job.company_id, key), readings[d.id])
                for d in self.store.list_documents(job.company_id, job.id) if d.id in readings]

    def _ask_second(self, job, values, readings):
        """Let the second reader add what the built-in one could not read to `values`. None when it was not asked."""
        if self.second is None or not readings:
            return None
        asked = self.second.read(job, self._read_docs(job, readings), [(v.name, v.value) for v in values])
        if asked is not None:
            values += [NewValue(*v) for v in asked.values]
            self.store.add_event(job.company_id, job.id, "ai-read", "held" if asked.hold else "ok", 1, asked.note)
        return asked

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
                                        content_type=doc.content_type, data=data, pairs=[(n, v) for n, v in pairs.get(doc.id, []) if not n.startswith(entries.PREFIX)],
                                        reading=read, doc_type=next((v for n, v in pairs.get(doc.id, []) if n == entries.TYPE), ""),
                                        tags=[v for n, v in pairs.get(doc.id, []) if n == entries.TAG])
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
        facts = self._facts(job, docs, values)
        try:
            decision = self._retry(job, "rules", lambda: self.evaluate(rules, facts),
                                   detail=lambda d: veto(d) or (d.action if d.kind == "move" else d.kind))
        except StepFailed:
            return rules_mod.Decision("none")
        return rules_mod.Decision("none") if veto(decision) else decision

    def _facts(self, job, docs, values):
        body = next((self.blob.get(job.company_id, d.blob_key).decode("utf-8", "replace") for d in docs if d.kind == "body"), "")
        return rules_mod.Facts(job.sender, job.recipient, job.subject, body[:rules_mod.MAX_BODY],
                               tuple((d.filename, d.content_type) for d in docs if d.kind != "body"), tuple(values))

    # ---- workflows (docs/WORKFLOWS.md) ------------------------------------------------------
    # A workflow uses the moves every job has: a step that sends queues the job, and its answer takes the next step. Where a
    # job is comes from its history and from the step that answers, so a restart in between carries on.
    def _matching(self, job, rules, values):
        """The ids of the rules that match. Raises StepFailed when they cannot be evaluated."""
        docs = self.store.list_documents(job.company_id, job.id)
        facts = self._facts(job, docs, values)
        return self._retry(job, "rules", lambda: self.evaluate(rules, facts), detail=lambda d: "workflow").matched

    def _flow_event(self, job):
        return next((e for e in reversed(self.store.list_events(job.company_id, job.id)) if e.step == "workflow" and e.outcome in ("started", "ok")), None)

    def _start_flow(self, job, values):
        """(the workflow's name, its first move), or (None, None) when none starts. Two that match move nothing: a person decides."""
        docs = [w.settings["doc"] for w in self.store.list_entries(job.company_id, "workflow") if w.settings["on"]]
        try:
            started = self._matching(job, flows.start_rules(docs), values) if docs else ()
            if len(started) > 1:
                self.store.add_event(job.company_id, job.id, "workflow", "held", 1, "more than one starts: " + ", ".join(sorted(started)))
                return None, rules_mod.Decision("move", "hold")
            if started:
                self.store.add_event(job.company_id, job.id, "workflow", "started", 1, started[0])
                return started[0], self._flow_step(job, next(d for d in docs if d["name"] == started[0]), -1, values)
        except StepFailed:
            self.store.add_event(job.company_id, job.id, "workflow", "held", 1, "its conditions could not be checked")
            return None, rules_mod.Decision("move", "hold")
        last = self._flow_event(job)
        if last is not None and last.outcome == "started":  # read again, and now none starts
            self.store.add_event(job.company_id, job.id, "workflow", "ok", 1, "ended")
        return None, None

    def _flow_step(self, job, doc, after, values):
        """The move of the next step whose `if` matches. At the end the job is ready."""
        rules = flows.step_rules(doc, after)
        n, skipped = flows.next_step(doc, after, self._matching(job, rules, values) if rules else ())
        for s in skipped:
            self.store.add_event(job.company_id, job.id, "workflow", "skipped", 1, f"{doc['name']}: step {s + 1}")
        if n is None:
            return rules_mod.Decision("move", "review")
        step = doc["steps"][n]
        return rules_mod.Decision("move", flows.ACTIONS[step["uses"]].move, flows.names_of(step))

    def _flow_over(self, job, name, decision):
        """Say in the history that the workflow is done, once its last move is saved."""
        if name is not None and decision.action != "send":
            self.store.add_event(job.company_id, job.id, "workflow", "ok", 1, name)

    def _flow_answered(self, job, target, values):
        """(the workflow's name, its next move) after this webhook or plugin answered, or (None, None) when no workflow sent the job there."""
        last = self._flow_event(job)
        if last is None or last.outcome != "started":
            return None, None
        doc = next((w.settings["doc"] for w in self.store.list_entries(job.company_id, "workflow") if w.name == last.detail), None)
        n = flows.place_of(doc, target) if doc is not None else None
        try:
            if n is not None:
                return last.detail, self._flow_step(job, doc, n, values)
            why = "the workflow was changed while this job was on its way"
        except StepFailed:
            why = "its conditions could not be checked"
        self.store.add_event(job.company_id, job.id, "workflow", "held", 1, why)
        return last.detail, rules_mod.Decision("move", "hold")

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
        attachments = [self._attachment(d.filename, d.content_type, self.blob.get(job.company_id, d.blob_key)) for d in files]
        body = next((self.blob.get(job.company_id, d.blob_key).decode("utf-8", "replace") for d in docs if d.kind == "body"), "")
        values = [(v.name.removeprefix(entries.PREFIX), v.value) for v in self.store.list_field_values(job.company_id, job.id)]
        return build_outgoing(job_id=job.id, sender=job.sender, subject=job.subject, recipient=job.recipient, received=job.created_at,
                              label=f"Forwarded to {target.name}", to=target.address, attachments=attachments, values=values,
                              body=body, max_bytes=self.max_forward_bytes, max_files=self.max_forward_files)

    def _attachment(self, name, content_type, data) -> Attachment:
        """A TIFF goes out as a searchable PDF, which every mail program and most business apps open. The original stays here
        as it came, and goes out itself when the PDF cannot be made."""
        if self.to_pdf is not None and rd.sniff(data) == "tiff":
            pdf = self.to_pdf("tiff", data)
            if pdf:
                return Attachment(re.sub(r"\.tiff?$", "", name, flags=re.IGNORECASE) + ".pdf", "application/pdf", pdf)
        return Attachment(name, content_type, data)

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

        if hook is None and self.outputs is not None:
            plugin = self.outputs.find(job.company_id, job.send_hook)
            if plugin is not None:
                return self._upload(job, plugin, fail, summary)
        if hook is None:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "NoSuchHook")
            return fail("NoSuchHook", "ready")
        on_fail = "held" if hook.on_fail == "hold" else "ready"
        if self.integration is None:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "NotConfigured")
            return fail("NotConfigured", on_fail)
        if job.send_poll:
            return self._check_back(job, hook, on_fail, fail, summary)
        key = (job.company_id, hook.name, hook.url)
        failures, until, _since = self._hooks.get(key, (0, None, 0))
        if until is not None and self.clock() < until:
            summary.waiting += 1
            return  # this webhook is paused (SD-HOOK-103): the job waits in the queue
        docs = self.store.list_documents(job.company_id, job.id)
        if hooks.sends_files(hook) and sum(d.size for d in docs if d.kind != "body") > self.max_forward_bytes:
            self.store.add_event(job.company_id, job.id, "send", "failed", 1, "TooLarge")
            return fail("TooLarge", on_fail)  # checked before any file is read into memory
        body = hooks.build_body(job, self.store.list_field_values(job.company_id, job.id), docs, hook,
                                load=lambda d: self.blob.get(job.company_id, d.blob_key))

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
                detail=lambda r: "" if r[0] == "wait" or not r[1] else f"{len(r[1])} values kept", probe=until is not None)
        except StepFailed as failure:
            if str(failure) != HookUnreachable.__name__:  # it answered, only not well: that is about this job
                self._hook_answers(key, hook)
                return fail(str(failure), on_fail)
            if failures + 1 >= self.pause_after:
                self._hooks[key] = [failures + 1, self.clock() + self.pause_seconds, self._hooks.get(key, (0, None, 0))[2] or time.time()]
                self.log({"lane": "engine", "component": "engine.send", "company": job.company_id, "hook": hook.name, "event": "hook.paused",
                          "level": "warn", "code": "SD-HOOK-103", "failures": failures + 1, "seconds": self.pause_seconds})
            else:
                self._hooks[key] = [failures + 1, None, 0]
            if until is not None:  # the one try after a pause: the job keeps its place in the queue
                summary.waiting += 1
                return
            return fail(str(failure), on_fail)
        self._hook_answers(key, hook)
        if kind == "wait":
            now = int(self.clock())
            self.store.wait_send(job.company_id, job.id, got, now + hooks.WAITS[hook.wait])
            self._checks[job.id] = (0, now + hooks.next_poll_delay(0, retry_after))
            summary.waiting += 1
            return
        self._answered(job, hook, got, summary)

    def _hook_answers(self, key, hook) -> None:
        """The webhook answered: forget its failures, and say so after a pause."""
        failures, until, _since = self._hooks.pop(key, (0, None, 0))
        if until is not None:
            self.log({"lane": "engine", "component": "engine.send", "company": key[0], "hook": hook.name, "event": "hook.back", "failures": failures})

    def paused_hooks(self):
        """For /health: (code, since) while a webhook is paused, else None. One removed or set up anew does not count."""
        since = [at for _n, until, at in list(self._hooks.values()) if until is not None and self.clock() - until < 3600]
        return ("SD-HOOK-103", min(since)) if since else None

    def _upload(self, job, plugin, fail, summary: RunSummary) -> None:
        """Send to a plugin's upload action (docs/modules/s3.md, Put): write the job's files (and values) at the paths its template gives, then
        let the rules that read `<plugin>.files` move the job on, as after a webhook's answer. Any failure
        holds the job for a person. Events record counts and error class names only."""
        cid = job.company_id
        if job.id not in self._uploads and getattr(self.outputs, "busy", lambda p: False)(plugin):
            summary.waiting += 1
            return  # another job's upload is still running: this one waits its turn in the queue
        docs = [d for d in self.store.list_documents(cid, job.id) if d.kind != "body"]
        values = [(v.name, v.value) for v in self.store.list_field_values(cid, job.id)]
        fields = {"company": self.store.get_company(cid).slug, "job": job.id, "created": job.created_at, "plugin": plugin.name}
        try:
            settings = plugins_mod.action_settings(plugin.settings, plugins_mod.out_action(plugin) or "put")
            plan = plugins_mod.plan_upload(settings, fields, [(d.filename, d) for d in docs], values, pick=self.pick)
        except RuleTimeout:
            self.store.add_event(cid, job.id, "send", "failed", 1, "PatternTimedOut")
            return fail("PatternTimedOut", "held")
        except (plugins_mod.PluginError, KeyError, re.error):
            self.store.add_event(cid, job.id, "send", "failed", 1, "PathError")
            return fail("PathError", "held")
        if sum(ref.size if isinstance(ref, Document) else len(ref) for _key, ref in plan) > self.max_message_bytes:
            self.store.add_event(cid, job.id, "send", "failed", 1, "TooLarge")
            return fail("TooLarge", "held")  # checked before any file is read into memory
        items = [(key, self.blob.get(cid, ref.blob_key) if isinstance(ref, Document) else ref) for key, ref in plan]
        try:
            written = self._retry(job, "send", lambda: self.outputs.put(plugin, items) if items else 0,
                                  detail=lambda n: f"{n} file{'' if n == 1 else 's'} written", first=self._uploads.pop(job.id, 1))
        except StillRunning as running:  # it goes on beside the engine; a later cycle takes its answer
            self._uploads[job.id] = running.attempt
            summary.waiting += 1
            return
        except StepFailed as failure:
            return fail(str(failure), "held")
        self._answered(job, plugin, [(f"{plugin.name}.files", str(written))], summary)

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

        flow, decision = self._flow_answered(job, hook.name, values)
        if decision is None:
            decision = self._decide(job, values, rules, veto) if rules else rules_mod.Decision("none")
        move = decision.action if decision.kind == "move" else ""
        self.store.settle_send(cid, job.id, True, [NewValue("", name, value) for name, value in kept],
                               status=STATUS_FOR.get(move, "ready"),
                               conflict=decision.matched if decision.kind == "conflict" else (),
                               forward_target=decision.target if move == "forward" else "",
                               send_hook=decision.target if move == "send" else "")
        summary.sent += 1
        self._flow_over(job, flow, decision)
        if move == "forward":
            self._deliver(self.store.get_job(cid, job.id), summary)
        if move == "send" and flow is not None:  # each step sends somewhere else, so this ends
            self._send(self.store.get_job(cid, job.id), summary)
        # a send to the next webhook goes out on the next cycle

    # ---- retries --------------------------------------------------------------------------
    def _retry(self, job, step, action, detail=lambda result: "", outcome=lambda result: "ok", first=1, probe=False):
        """`first`: the attempt to go on from. `probe`: one try, which gives nothing up when it fails."""
        retry_code, failed_code = STEP_CODES[step]
        where = {"trace": job.id, "company": job.company_id, "step": step}
        for attempt in range(first, self.max_attempts + 1):
            self.pulse()
            started = self.clock()
            try:
                result = action()
            except StillRunning as running:
                running.attempt = attempt
                raise
            except Exception as exc:  # a crash (BaseException) is deliberately not caught
                name = type(exc).__name__  # the message may hold document text: never store it
                ms = int((self.clock() - started) * 1000)
                if probe and not getattr(exc, "permanent", False):
                    self.log({"lane": "engine", "component": f"engine.{step}", **where, "event": "step.retry", "level": "warn", "code": retry_code,
                              "span": f"{step}#{attempt}", "attempt": attempt, "ms": ms, "error": name})
                    raise StepFailed(name) from None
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

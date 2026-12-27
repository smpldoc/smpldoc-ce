"""A dry run of a workflow (docs/WORKFLOWS.md, "Try it"): one document goes the whole way through the real engine, in a
scratch folder with a journal of its own, and everything that would leave the container is written down instead of sent. No
job changes and nothing is called.

It ends in one of these answers:
  works          every step the document took can be taken
  fix            a step cannot: the setup or the file needs a change, and the report says which step and why
  not yet        the file asks for an action smpldoc does not have
  does not start the document is not one the workflow is for
A dry run cannot know that a real bucket or web address answers: `plugin-test` does that."""
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from email.message import EmailMessage

from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.plain_text import PlainTextExtractor
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain import entries, flows, levels
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.domain.models import HookAnswer, Inbound
from smpldoc.domain.plugins import PluginError, actions_on, vet_plugin
from smpldoc.domain.runner import Runner
from smpldoc.sample_check import sample_pdf

WORKS, FIX, NOT_YET, NO_START = "works", "fix", "not yet", "does not start"
SAY = {WORKS: "Works", FIX: "Will not work: fix your setup", NOT_YET: "smpldoc cannot do this yet", NO_START: "This document does not start it"}
SAMPLES = {
    "invoice": ("Northwind Paper Ltd", "INVOICE", "Invoice number: 4471", "Invoice date: 2026-03-02", "Total due: 118.50"),
    "resume": ("Jordan Example", "Curriculum Vitae", "Work experience", "Forklift driver 2019 to 2025", "Education", "Skills"),
    "bad-scan": (),
}


@dataclass
class Report:
    result: str
    steps: list = field(default_factory=list)  # [(step or 0, what it did, ok)]
    problems: list = field(default_factory=list)  # flows.Problem
    read: dict = field(default_factory=dict)  # the values, as rules see them
    status: str = ""  # where the job ended

    @property
    def says(self):
        return SAY[self.result]


def place(store, company_id, mail, own_file=None):
    """What the mailbox has, for flows.fits. own_file(path): why a key file cannot be used, or None."""
    plugins, unready = {}, {}
    for p in store.list_plugins(company_id):
        plugins[p.name] = actions_on(p)
        try:
            s = vet_plugin(p.name, p.kind, p.settings)
        except PluginError as e:
            unready[p.name] = str(e)
            continue
        for key in ("key-id-file", "secret-file", "key-file"):
            if s.get(key) and not os.path.isfile(s[key]):
                unready[p.name] = f"its {key} is not there: {s[key]}"
    return flows.Place(hooks={h.name: h.keep for h in store.list_hooks(company_id)}, plugins=plugins, unready=unready,
                       targets=tuple(t.name for t in store.list_targets(company_id)), mail=mail)


def sample_mail(name, *, to, sender="sample@example.com", with_reader=True):
    """An email with one of the sample documents, as raw bytes."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, f"Sample {name}"
    m.set_content("A sample document made by smpldoc.")
    if with_reader:
        m.add_attachment(sample_pdf(SAMPLES[name], drawn=() if SAMPLES[name] else ("KIL",)), maintype="application", subtype="pdf", filename=f"{name}.pdf")
    else:
        m.add_attachment("\n".join(SAMPLES[name]).encode(), maintype="text", subtype="plain", filename=f"{name}.txt")
    return m.as_bytes()


class _Mail:
    def __init__(self, raw, sender, recipient):
        self.raw, self.sender, self.recipient, self.given = raw, sender, recipient, False

    def poll(self, batch, collect_now=False):
        given, self.given = self.given, True
        return [] if given else [Inbound("try", "try", self.sender, self.recipient, "pass", len(self.raw))]

    def fetch(self, message):
        return self.raw

    def ack(self, message):
        pass

    nack = ack


class _Outside:
    """Everything outside the container: it writes down what it is given, and answers what the person said it would."""

    def __init__(self, doc, store, company_id, answers):
        self.doc, self.store, self.cid, self.answers, self.did = doc, store, company_id, answers, []

    def _step(self, target):
        n = flows.place_of(self.doc, target)
        return n + 1 if n is not None else 0

    # a webhook
    def call(self, url, body, headers, timeout):
        hook = next(h for h in self.store.list_hooks(self.cid) if h.url == url)
        n, sent = self._step(hook.name), json.loads(body)
        given = self.answers.get(flows.id_of(self.doc["steps"][n - 1]), {}) if n else {}
        self.did.append((n, f"would send {len(sent.get('values', {}))} values to webhook {hook.name}" + (
            "; the answer you gave: " + ", ".join(f"{k}={v}" for k, v in given.items()) if given else
            f"; no answer given for {', '.join(hook.keep)}" if hook.keep else ""), True))
        answer = {}
        for key, value in given.items():
            at = answer
            *inner, last = key.split(".")
            for part in inner:
                at = at.setdefault(part, {})
            at[last] = value
        return HookAnswer(200, json.dumps(answer).encode())

    # a plugin that writes files
    def find(self, company_id, name):
        return next((p for p in self.store.list_plugins(company_id) if p.name == name and "put" in actions_on(p)), None)

    def put(self, plugin, items):
        keys = [key for key, _data in items]
        self.did.append((self._step(plugin.name), f"would write {', '.join(keys) or 'no files'} with plugin {plugin.name}", True))
        return len(keys)

    # email
    def send(self, outgoing):
        target = next((t.name for t in self.store.list_targets(self.cid) if t.address == outgoing.to), "")
        n = next((i for i, s in enumerate(self.doc["steps"], 1) if s["uses"] == "email/forward" and s["with"].get("to") == target), 0)
        self.did.append((n, f"would forward it to {target} ({outgoing.to})", True))


def _copy(company, store, own):
    """The mailbox's setup in the scratch store: names and settings, no job and no document."""
    cid = own.add_company(company.slug, company.name).id
    for h in store.list_hooks(company.id):
        own.add_hook(cid, h.name, h.url, fields=h.fields, keep=h.keep, wait="10s", on_fail="hold")
    for t in store.list_targets(company.id):
        own.add_target(cid, t.name, t.address)
    for p in store.list_plugins(company.id):
        try:
            own.add_plugin(cid, p.name, p.kind, p.settings)
        except (PluginError, ValueError):
            pass  # `fits` has said it
    for kind in ("tag", "folder"):
        for x in store.list_entries(company.id, kind):
            own.put_entry(cid, kind, x.name, x.settings)
    return cid


def try_workflow(store, company, doc, scratch, *, mail, reader=None, evaluate=None, raw=None, sender="", recipient="", sample="invoice", answers=None):
    """`doc` need not be saved. `raw`, `sender`, `recipient`: one of the mailbox's own emails; without it, a sample."""
    problems = flows.look(doc)
    if problems:
        return Report(NOT_YET if any(p.later for p in problems) else FIX, problems=problems)
    problems = flows.fits(doc, place(store, company.id, mail))
    if raw is None:
        raw, sender, recipient = sample_mail(sample, to=f"{company.slug}@example.com", with_reader=reader is not None), "sample@example.com", f"{company.slug}@example.com"
        watched = next((v for k, v, _ in doc["when"] if k == "watch"), "")
        sender = f"{watched}@{flows.WATCH_DOMAIN}" if watched else sender
    os.makedirs(scratch, mode=0o700, exist_ok=True)
    work = tempfile.mkdtemp(prefix="try-", dir=scratch)
    try:
        own_dir = os.path.join(work, "journal")
        os.makedirs(own_dir, mode=0o700)
        own = JournaledStore(SqliteStore(":memory:"), FileJournal(own_dir), actor="try", scratch=lambda: SqliteStore(":memory:"))
        try:
            own.raise_feature_level(levels.MAX_LEVEL)
            cid = _copy(company, store, own)
            own.put_entry(cid, "workflow", doc["name"], {"on": True, "doc": doc, "file": ""})
            outside = _Outside(doc, own, cid, answers or {})
            Runner(_Mail(raw, sender, f"{company.slug}@example.com" if "@" not in recipient else company.slug + "@" + recipient.partition("@")[2]),
                   own, FileBlob(os.path.join(work, "blobs")), PlainTextExtractor(), reader=reader, evaluate=evaluate,
                   mail_out=outside, integration=outside, outputs=outside, sleep=lambda s: None).run_once()
            return _report(doc, own, cid, outside.did, problems)
        finally:
            own.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _report(doc, own, cid, did, problems):
    jobs = own.list_jobs(cid)
    if not jobs:
        return Report(FIX, problems=problems, steps=[(0, "the document did not become a job", False)])
    job, steps = jobs[0], list(did)
    values = {v.name: v.value for v in reversed(own.list_field_values(cid, job.id))}
    history = own.list_events(cid, job.id)
    flow = [e for e in history if e.step == "workflow"]
    started = any(e.outcome == "started" for e in flow)
    if started:
        for e in flow:
            if e.outcome == "skipped":
                steps.append((int(e.detail.rpartition(" ")[2]), "skipped: its if does not match", True))
        ends = next((n for n, s in enumerate(doc["steps"], 1) if flows.ACTIONS[s["uses"]].move == {"held": "hold", "closed": "close"}.get(job.status)), 0)
        if ends and not job.error:
            steps.append((ends, flows.ACTIONS[doc["steps"][ends - 1]["uses"]].does, True))
        if job.error:
            stuck = max([n for n, _t, _ok in did], default=0) + 1 if job.error in ("PathError", "TooLarge", "PatternTimedOut", "NoSuchHook", "NotConfigured",
                                                                                      "ForwardError") else max([n for n, _t, _ok in did], default=0)
            why = {"PathError": "its path needs a value this document does not have", "TooLarge": "the files are too large to send",
                   "NoSuchHook": "there is nothing with that name", "NotConfigured": "no mail server is set up"}.get(job.error, job.error)
            steps.append((min(max(stuck, 1), len(doc["steps"])), f"stops here: {why}", False))
    bad = problems or any(not ok for _n, _t, ok in steps)
    result = FIX if bad else WORKS if started else NO_START
    shown = {k: v for k, v in values.items() if not k.startswith(entries.PREFIX) or k in (entries.TYPE, entries.TAG, entries.FOLDER)}
    return Report(result, steps=sorted(steps, key=lambda s: s[0]), problems=problems, read=shown, status=job.status)

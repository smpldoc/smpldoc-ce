"""Workflows (docs/WORKFLOWS.md): the file and its mistakes, the engine that takes a job through the steps, the dry run,
the commands and the portal page."""
import io
import json
import os
import re
import shutil
import tempfile
import unittest

from smpldoc.adapters.memory import MemoryMailOut, MemoryWebhook
from smpldoc.adapters.rules_guard import GuardedEvaluator
from smpldoc.adapters.yaml_file import YamlProblem, read
from smpldoc.domain import flows
from smpldoc.domain.errors import HookRefused, RuleTimeout
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.flow_cli import answers_of, parse, run_flows, save, switch
from smpldoc.main import main
from smpldoc.try_flow import SAMPLES, place, sample_mail, try_workflow
from tests import test_portal_web as portal_base
from tests.contracts import journaled
from tests.test_runner import Crash, RunnerCase, mail

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL = """# Bills go to the archive, then to a person's approval.
name: bills
when:
  type: bill
steps:
  - uses: s3/put
    with: {plugin: archive}
  - id: approval
    uses: webhook/send
    with:
      webhook: books
  - uses: email/forward
    if:
      approval.status: ^approved$
    with:
      to: accounts
  - uses: job/hold
"""
SHORT = "name: a\nwhen: {type: bill}\nsteps:\n  - uses: job/close\n"
ARCHIVE = {"actions": "put", "bucket": "archive", "region": "us-east-1", "put.path": "in/{value.invoice_number}/{file}"}


def mailbox(store):
    store.raise_feature_level(5)
    company = store.add_company("acme", "Acme")
    store.add_hook(company.id, "books", "https://books.example.test/in", keep=["status"])
    store.add_target(company.id, "accounts", "ap@example.com")
    store.add_plugin(company.id, "archive", "s3", ARCHIVE)
    return company


class FileTest(unittest.TestCase):
    def test_a_file_is_read_with_its_lines_and_values_stay_text(self):
        doc, problems = parse(FULL)
        self.assertEqual(problems, [])
        self.assertEqual((doc["name"], doc["when"], len(doc["steps"])), ("bills", [["type", "bill", 4]], 4))
        self.assertEqual(doc["steps"][2]["if"], [["approval.status", "^approved$", 14]])
        node = read("a: on\nb: 1.10\nc: no\nd: 2026-01-01")
        self.assertEqual([n.value for n in node.value.values()], ["on", "1.10", "no", "2026-01-01"])

    def test_every_mistake_names_its_step_and_line(self):
        for change, said in (
            (("name: bills", "name: My Bills"), "name: lowercase"),
            (("name: bills\n", ""), "name: lowercase"),
            (("  type: bill", "  typ: bill"), "line 4: when: 'typ' is not something to look at"),
            (("  type: bill", "  from: (a+)+$"), "line 4: when: from: nested repeats"),
            (("  type: bill", "  from: '['"), "line 4: when: from: not a valid regular expression"),
            (("uses: s3/put", "uses: ftp/put"), "step 1, line 6: smpldoc has no action 'ftp/put'"),
            (("uses: s3/put", "with_: x"), "step 1, line 6: 'with_' is not used here"),
            (("{plugin: archive}", "{bucket: x}"), "step 1, line 6: s3/put needs with: plugin"),
            (("{plugin: archive}", "{plugin: archive, path: x}"), "step 1, line 6: s3/put does not take 'path'"),
            (("{plugin: archive}", "[archive]"), "step 1, line 7: write this as name: value lines"),
            (("approval.status", "aproval.status"), "step 3, line 14: if: 'aproval.status' is not known here"),
            (("^approved$", "(a|b)+"), "step 3, line 14: if: approval.status: nested repeats"),
            (("webhook: books", "webhook: archive"), "step 2, line 8: 'archive' is used by an earlier step"),
            (("id: approval", "id: archive"), "step 2, line 8: id: 'archive' is the id of an earlier step"),
            (("id: approval", "id: type"), "step 2, line 8: id: 'type' cannot be used"),
            (("    if:\n      approval.status: ^approved$\n", ""), "step 4, line 15: no job gets here"),
            (("steps:", "stages:"), "'stages' is not used here"),
        ):
            with self.subTest(change=change):
                self.assertIn(change[0], FULL)
                _doc, problems = parse(FULL.replace(*change))
                self.assertIn(said, "\n".join(map(str, problems)))

    def test_too_many_steps_points_to_another_tool(self):
        steps = "".join(f"  - {{uses: webhook/send, with: {{webhook: h{n}}}}}\n" for n in range(6))
        _doc, problems = parse("name: a\nwhen: {type: bill}\nsteps:\n" + steps)
        self.assertIn("1 to 5 steps", str(problems[0]))

    def test_hostile_and_broken_files_are_refused_with_a_reason(self):
        for text, said in (("", "empty"), ("a: [1", "line 1"), ("a: &x 1\nb: *x", "links between parts"), ("a: !!python/object:os.system x", "types"),
                           ("a: !x 1", "types"), ("a: 1\na: 2", "twice"), ("? [a]\n: b", "plain text"), ("- " * 3000, ""), ("[" * 9000, ""),
                           ("a\x00b", "not a text file"), ("x" * (flows.MAX_FILE + 1), "at most"), ("a: 1\n---\nb: 2", "")):
            with self.subTest(text=text[:20]), self.assertRaises(YamlProblem) as caught:
                read(text)
            self.assertIn(said, str(caught.exception))
        for text in ("- a\n- b", "just words", "name: a\nwhen: x\nsteps: y", "name: [a]\nwhen: {type: {a: b}}\nsteps:\n  - a", "steps: []"):
            _doc, problems = parse(text)
            self.assertTrue(problems, text)

    def test_the_image_and_the_tests_use_the_same_pinned_package(self):
        def pin(name):
            with open(os.path.join(ROOT, name)) as f:
                return re.search(r"ruamel\.yaml==\S+ \\\n\s+--hash=sha256:[0-9a-f]{64}", f.read()).group()
        self.assertEqual(pin("requirements.txt"), pin("requirements-ci.txt"))


class PlaceTest(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.acme = mailbox(self.store)

    def needs(self, text=FULL, mail=True):
        return "\n".join(map(str, flows.fits(parse(text)[0], place(self.store, self.acme.id, mail))))

    def test_nothing_is_missing_or_each_missing_thing_is_named(self):
        self.assertEqual(self.needs(), "")
        self.assertIn("step 3, line 12: no mail server", self.needs(mail=False))
        self.assertIn("gives no 'state'; it gives status", self.needs(FULL.replace("approval.status", "approval.state")))
        self.store.delete_hook(self.acme.id, "books")
        self.store.delete_target(self.acme.id, "accounts")
        self.store.delete_plugin(self.acme.id, "archive")
        got = self.needs()
        for said in ("no plugin 'archive'", "no webhook 'books'", "no forward target 'accounts'"):
            self.assertIn(said, got)

    def test_a_plugin_whose_key_file_is_gone_is_not_ready(self):
        self.store.delete_plugin(self.acme.id, "archive")
        self.store.add_plugin(self.acme.id, "archive", "s3", {**ARCHIVE, "credentials": "files", "key-id-file": "/run/secrets/id", "secret-file": "/run/secrets/key"})
        self.assertIn("is not there: /run/secrets/", self.needs())

    def test_a_watch_needs_a_plugin_that_watches(self):
        text = SHORT.replace("type: bill", "watch: archive")
        self.assertIn("no plugin 'archive' that watches a folder", self.needs(text))

    def test_saving_is_switched_off_and_on_needs_everything(self):
        self.assertEqual(save(self.store, self.acme.id, FULL), ("bills", []))
        [entry] = self.store.list_entries(self.acme.id, "workflow")
        self.assertFalse(entry.settings["on"])
        self.assertTrue(switch(self.store, self.acme.id, entry, True, mail=False))
        self.assertFalse(self.store.list_entries(self.acme.id, "workflow")[0].settings["on"])
        self.assertEqual(switch(self.store, self.acme.id, entry, True, mail=True), [])
        self.assertTrue(self.store.list_entries(self.acme.id, "workflow")[0].settings["on"])
        save(self.store, self.acme.id, FULL)
        self.assertFalse(self.store.list_entries(self.acme.id, "workflow")[0].settings["on"], "a changed file is tried again first")

    def test_the_saved_form_is_checked_whoever_writes_it(self):
        good = {"on": True, "doc": parse(SHORT)[0], "file": SHORT}
        for bad in ({}, {**good, "on": "yes"}, {**good, "doc": {}}, {**good, "doc": {**good["doc"], "steps": []}}, {**good, "file": "x" * 20_001}):
            with self.assertRaises(ValueError):
                self.store.put_entry(self.acme.id, "workflow", "a", bad)
        with self.assertRaises(ValueError):
            self.store.put_entry(self.acme.id, "workflow", "b", good)

    def test_a_workflow_needs_level_five_and_tags_do_not(self):
        store = journaled()
        self.addCleanup(store.close)
        store.raise_feature_level(4)
        cid = store.add_company("acme", "Acme").id
        store.put_entry(cid, "folder", "hr", {})
        with self.assertRaises(FeatureLevelTooLow):
            save(store, cid, SHORT)


class EngineTest(RunnerCase):
    """The same runner, with a workflow switched on."""

    def setUp(self):
        super().setUp()
        self.store.raise_feature_level(5)
        self.hook = MemoryWebhook([b'{"status": "approved"}'])
        self.out = MemoryMailOut()
        self.store.add_hook(self.acme.id, "books", "https://books.example.test/in", keep=["status"])
        self.store.add_hook(self.acme.id, "audit", "https://audit.example.test/in")
        self.store.add_target(self.acme.id, "accounts", "ap@example.com")

    def flow(self, steps, name="docs", when="{subject: docs}", on=True):
        doc, problems = parse(f"name: {name}\nwhen: {when}\nsteps:\n{steps}")
        self.assertEqual(problems, [])
        self.store.put_entry(self.acme.id, "workflow", name, {"on": on, "doc": doc, "file": ""})

    APPROVE = ("  - {uses: webhook/send, with: {webhook: audit}}\n  - {id: ok, uses: webhook/send, with: {webhook: books}}\n"
               "  - {uses: email/forward, if: {ok.status: ^approved$}, with: {to: accounts}}\n  - uses: job/hold\n")

    def go(self, **kw):
        self.deliver()
        self.runner(integration=self.hook, mail_out=self.out, **kw).run_once()
        return self.only_job()

    def flow_steps(self, job):
        return [(e.outcome, e.detail) for e in self.store.list_events(self.acme.id, job.id) if e.step == "workflow"]

    def test_a_job_goes_through_every_step_in_one_cycle_and_rules_leave_it_alone(self):
        self.rule("Everything", "close", ("subject", "."))
        self.flow(self.APPROVE)
        job = self.go()
        self.assertEqual((job.status, job.error), ("done", ""))
        self.assertEqual([c["url"] for c in self.hook.calls], ["https://audit.example.test/in", "https://books.example.test/in"])
        self.assertEqual(self.flow_steps(job), [("started", "docs"), ("ok", "docs")])

    def test_an_if_that_does_not_match_skips_the_step(self):
        self.hook.answers = [b'{"status": "refused"}']
        self.flow(self.APPROVE)
        job = self.go()
        self.assertEqual(job.status, "held")
        self.assertEqual(self.flow_steps(job), [("started", "docs"), ("skipped", "docs: step 3"), ("ok", "docs")])

    def test_after_the_last_step_the_job_is_ready(self):
        self.flow("  - {uses: webhook/send, with: {webhook: audit}}\n")
        self.assertEqual(self.go().status, "ready")

    def test_one_that_is_off_or_not_for_this_document_changes_nothing(self):
        self.rule("Everything", "close", ("subject", "."))
        self.flow("  - uses: job/hold\n", on=False)
        self.flow("  - uses: job/hold\n", name="other", when="{type: resume}")
        job = self.go()
        self.assertEqual((job.status, self.flow_steps(job)), ("closed", []))

    def test_two_that_start_move_nothing_and_a_person_decides(self):
        self.flow("  - uses: job/close\n")
        self.flow("  - {uses: webhook/send, with: {webhook: audit}}\n", name="other")
        job = self.go()
        self.assertEqual((job.status, self.hook.calls), ("held", []))
        self.assertEqual(self.flow_steps(job), [("held", "more than one starts: docs, other")])

    def test_a_failing_step_stops_there_and_sending_again_carries_on(self):
        self.hook.fail_with = [HookRefused("no")]
        self.flow(self.APPROVE)
        job = self.go()
        self.assertEqual((job.status, job.error, len(self.hook.calls)), ("held", "HookRefused", 1))
        self.store.move_job(self.acme.id, job.id, ["held"], "ready", send_hook="audit")
        self.runner(integration=self.hook, mail_out=self.out).run_once()
        self.assertEqual(self.only_job().status, "done")

    def test_a_restart_between_the_steps_carries_on(self):
        self.flow(self.APPROVE)

        class Dies(MemoryWebhook):
            def call(self, url, body, headers, timeout):
                if "books" in url:
                    raise Crash()
                return super().call(url, body, headers, timeout)
        self.deliver()
        dies = Dies([b"{}"])
        with self.assertRaises(Crash):
            self.runner(integration=dies, mail_out=self.out).run_once()
        self.runner(integration=self.hook, mail_out=self.out).run_once()
        self.assertEqual(self.only_job().status, "done")
        self.assertEqual((len(dies.calls), len(self.hook.calls)), (1, 1), "the first step was not taken twice")

    def test_a_workflow_changed_meanwhile_leaves_the_job_to_a_person(self):
        self.flow(self.APPROVE)
        store, cid = self.store, self.acme.id

        class Changes(MemoryWebhook):
            def call(self, url, body, headers, timeout):
                store.delete_entry(cid, "workflow", "docs")
                return super().call(url, body, headers, timeout)
        self.hook = Changes([b"{}"])
        job = self.go()
        self.assertEqual(job.status, "held")
        self.assertIn(("held", "the workflow was changed while this job was on its way"), self.flow_steps(job))

    def test_conditions_that_cannot_be_checked_leave_the_job_to_a_person(self):
        self.flow("  - uses: job/close\n")

        def slow(rules, facts):
            raise RuleTimeout("slow")
        self.assertEqual(self.go(evaluate=slow).status, "held")

    def test_a_job_that_is_done_is_not_picked_up_again_by_a_later_send(self):
        self.flow("  - {uses: webhook/send, with: {webhook: audit}}\n  - uses: job/ready\n")
        job = self.go()
        self.store.move_job(self.acme.id, job.id, ["ready"], "ready", send_hook="audit")
        self.runner(integration=self.hook).run_once()
        self.assertEqual(self.flow_steps(job), [("started", "docs"), ("ok", "docs")])

    def test_mail_from_an_untrusted_sender_starts_nothing(self):
        self.flow("  - {uses: webhook/send, with: {webhook: audit}}\n")
        self.deliver(verdict="fail")
        self.runner(integration=self.hook).run_once()
        self.assertEqual((self.only_job().status, self.hook.calls), ("held", []))


class TryTest(unittest.TestCase):
    """A dry run gives each of its answers, and never touches the mailbox."""

    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.acme = mailbox(self.store)
        self.scratch = os.path.join(tempfile.mkdtemp(), "scratch")
        self.addCleanup(shutil.rmtree, os.path.dirname(self.scratch), ignore_errors=True)

    def go(self, text=FULL, **kw):
        doc, problems = parse(text)
        self.assertIsNotNone(doc)
        before = self.store.journal.last()["seq"]
        report = try_workflow(self.store, self.acme, doc, self.scratch, mail=kw.pop("mail", True), evaluate=GuardedEvaluator(), **kw)
        self.assertEqual(self.store.journal.last()["seq"], before, "nothing was written to the mailbox")
        self.assertEqual(self.store.list_jobs(self.acme.id), [])
        if os.path.isdir(self.scratch):
            self.assertEqual(os.listdir(self.scratch), [])
        return report

    def test_it_works_and_says_what_each_step_would_do(self):
        r = self.go(answers={"approval": {"status": "approved"}})
        self.assertEqual((r.result, r.status), ("works", "done"), r)
        text = "\n".join(t for _n, t, _ok in r.steps)
        for said in ("in/4471/invoice.txt", "webhook books; the answer you gave: status=approved", "forward it to accounts (ap@example.com)"):
            self.assertIn(said, text)

    def test_another_answer_takes_another_way(self):
        r = self.go(answers={"approval": {"status": "refused"}})
        self.assertEqual((r.result, r.status), ("works", "held"))
        self.assertIn((3, "skipped: its if does not match", True), r.steps)

    def test_a_gap_in_the_setup_is_one_to_fix(self):
        self.assertEqual(self.go(mail=False).result, "fix")
        self.store.delete_hook(self.acme.id, "books")
        r = self.go()
        self.assertEqual(r.result, "fix")
        self.assertIn("no webhook 'books'", str(r.problems[0]))

    def test_a_path_this_document_cannot_fill_is_found_before_real_mail(self):
        text = FULL.replace("type: bill", "subject: sample")
        r = self.go(text, sample="resume")
        self.assertEqual(r.result, "fix")
        self.assertIn((1, "stops here: its path needs a value this document does not have", False), r.steps)

    def test_an_action_smpldoc_does_not_have_is_said_as_that(self):
        r = self.go(FULL.replace("s3/put", "ftp/put"))
        self.assertEqual((r.result, r.says), ("not yet", "smpldoc cannot do this yet"))

    def test_a_document_it_is_not_for(self):
        self.assertEqual(self.go(sample="resume").result, "does not start")

    def test_one_of_the_mailboxs_own_emails(self):
        raw = mail("See attached", attachments=[("inv.txt", "INVOICE\nInvoice number: 77\nTotal due: 5.00\n")])
        r = self.go(raw=raw, sender="a@vendor.test", recipient="acme@in.test")
        self.assertIn("in/77/inv.txt", r.steps[0][1])

    def test_a_watched_folder_starts_it(self):
        self.store.add_plugin(self.acme.id, "scans", "s3", {"actions": "watch", "bucket": "scans", "region": "us-east-1"})
        self.assertEqual(self.go(SHORT.replace("type: bill", "watch: scans")).result, "works")

    @unittest.skipUnless(all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "tesseract")), "needs Poppler and Tesseract")
    def test_the_samples_are_read_by_the_real_reader(self):
        from smpldoc.adapters.local_reader import LocalReader
        got = {s: self.go(sample=s, reader=LocalReader(self.scratch)).read.get("smpldoc.type") for s in SAMPLES}
        self.assertEqual(got, {"invoice": "bill", "resume": "resume", "bad-scan": "document"})

    def test_a_sample_is_an_ordinary_email(self):
        self.assertIn(b"invoice.txt", sample_mail("invoice", to="a@b.test", with_reader=False))


class CommandsTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_READER": "off"}
        self.run_("add-company", "acme", "Acme")
        self.run_("target-add", "acme", "accounts", "ap@example.com")

    def run_(self, *args, stdin="", env=()):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(args), {**self.env, **dict(env)}, out=out, err=err, stdin=io.StringIO(stdin))
        return code, out.getvalue() + err.getvalue()

    def test_add_try_switch_on_export_and_take_to_another_container(self):
        self.assertEqual(self.run_("workflow-add", "acme", "-", stdin=SHORT)[0], 0)
        code, said = self.run_("workflow-try", "acme", "a")
        self.assertEqual(code, 0, said)
        self.assertIn("Works", said)
        self.assertEqual(self.run_("workflow-on", "acme", "a")[0], 0)
        self.assertIn("a  on  1 steps", self.run_("workflows", "acme")[1])
        code, text = self.run_("workflow-export", "acme", "a")
        self.assertEqual(text, SHORT)
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        self.env["SMPLDOC_DATA_DIR"] = other
        self.run_("add-company", "acme", "Acme")
        self.assertEqual(self.run_("workflow-add", "acme", "-", stdin=text)[0], 0)
        self.assertEqual(self.run_("workflow-on", "acme", "a")[0], 0)
        self.assertEqual(self.run_("workflow-off", "acme", "a")[0], 0)
        self.assertEqual(self.run_("workflow-delete", "acme", "a")[0], 0)
        self.assertEqual(self.run_("workflows", "acme"), (0, ""))

    def test_mistakes_are_explained_and_nothing_is_saved(self):
        code, said = self.run_("workflow-add", "acme", "-", stdin=FULL.replace("s3/put", "ftp/put"))
        self.assertEqual(code, 1)
        self.assertIn("not saved: step 1, line 6: smpldoc has no action 'ftp/put'", said)
        self.assertEqual(self.run_("workflows", "acme"), (0, ""))
        for args in (("workflow-add", "acme"), ("workflow-add", "acme", "/nope.yaml"), ("workflow-try", "acme", "nope"), ("workflows", "nope"), ("workflow-on", "acme", "a", "b")):
            self.assertEqual(self.run_(*args)[0], 1, args)
        self.run_("workflow-add", "acme", "-", stdin=SHORT)
        for extra in ("sample=nope", "job=nope", "nonsense"):
            self.assertEqual(self.run_("workflow-try", "acme", "a", extra)[0], 1, extra)

    def test_switching_on_needs_a_mail_server_for_a_forward(self):
        self.run_("workflow-add", "acme", "-", stdin="name: f\nwhen: {type: bill}\nsteps:\n  - {uses: email/forward, with: {to: accounts}}\n")
        code, said = self.run_("workflow-on", "acme", "f")
        self.assertEqual(code, 1)
        self.assertIn("no mail server is set up", said)
        self.assertIn("[needs: step 1", self.run_("workflows", "acme")[1])

    def test_answers_are_step_key_value(self):
        self.assertEqual(answers_of(["a.b=c", "a.d.e=f=g"]), {"a": {"b": "c", "d.e": "f=g"}})
        with self.assertRaises(ValueError):
            answers_of(["b=c"])

    def test_the_commands_refuse_what_they_do_not_know(self):
        store = journaled()
        self.addCleanup(store.close)
        out = io.StringIO()
        self.assertEqual(run_flows("workflows", [], store, out, out, None, mail=False, engine=None), 1)
        self.assertIn("usage", out.getvalue())


class PageTest(portal_base.PortalTest):
    def setUp(self):
        super().setUp()
        self.portal.flow_engine = lambda: (os.path.join(self.data, "scratch"), None, GuardedEvaluator(), None)
        self.portal.flow_mail = True
        self.b = self.admin()
        with self.store() as s:
            s.raise_feature_level(5)

    def store(self):
        from contextlib import closing
        from smpldoc.main import _open
        return closing(_open(self.config))

    def saved(self):
        with self.store() as s:
            return {w.name: w.settings["on"] for w in s.list_entries(self.acme.id, "workflow")}

    def post(self, act, **fields):
        self.b.form("/admin/workflows")
        return self.b.post(f"/admin/workflows/{act}", {"company": "acme", **fields})

    def test_save_switch_on_edit_and_delete(self):
        r = self.post("save", do="save", file=SHORT.replace("\n", "\r\n"))
        self.assertEqual((r.status, dict(r.headers)["Location"]), (303, "/admin/workflows?company=acme&edit=a"), "its own file stays in the box")
        self.assertEqual(self.saved(), {"a": False})
        self.assertEqual(self.post("toggle", name="a", on="1").status, 303)
        self.assertEqual(self.saved(), {"a": True})
        page = self.b.get("/admin/workflows?company=acme&edit=a").text
        self.assertIn("uses: job/close", page)
        self.assertIn("Switch off", page)
        self.assertEqual(self.post("delete", name="a").status, 303)
        self.assertEqual(self.saved(), {})

    def test_the_example_never_carries_the_name_of_a_workflow_in_use(self):
        self.post("save", do="save", file=SHORT.replace("name: a", "name: example"))
        self.assertIn("name: example-2", self.b.get("/admin/workflows").text)

    def test_a_dry_run_shows_its_answer_and_keeps_what_was_typed(self):
        r = self.post("save", do="try", file=SHORT, sample="invoice")
        self.assertIn("<strong>Works</strong>", r.text)
        self.assertIn("Nothing was sent", r.text)
        self.assertIn("uses: job/close", r.text)
        self.assertEqual(self.saved(), {}, "trying does not save")
        self.assertIn("does not start it", self.post("save", do="try", file=SHORT, sample="resume").text)
        self.assertIn("smpldoc cannot do this yet", self.post("save", do="try", file=SHORT.replace("job/close", "ftp/put")).text)
        self.assertIn("Will not work", self.post("save", do="try", file="a: [").text)

    def test_mistakes_are_shown_escaped_and_nothing_is_saved(self):
        r = self.post("save", do="save", file=SHORT.replace("type: bill", "'<b>x': y"))
        self.assertEqual(r.status, 400)
        self.assertIn("&lt;b&gt;x", r.text)
        self.assertNotIn("<b>x", r.text)
        self.assertEqual(self.saved(), {})
        self.assertEqual(self.post("toggle", name="nope", on="1").status, 400)
        self.assertEqual(self.post("save", do="try", file=SHORT, answers="nonsense").status, 400)

    def test_what_is_missing_is_shown_and_keeps_it_off(self):
        text = "name: f\nwhen: {type: bill}\nsteps:\n  - {uses: webhook/send, with: {webhook: gone}}\n"
        self.post("save", do="save", file=text)
        self.assertIn("Needs setup", self.b.get("/admin/workflows").text)
        self.assertIn("no webhook &#x27;gone&#x27;", self.post("toggle", name="f", on="1").text)
        self.assertEqual(self.saved(), {"f": False})

    def test_only_admins_and_a_file_of_the_full_size_fits(self):
        member = self.member()
        member.form("/")
        self.assertEqual((member.get("/admin/workflows").status, member.post("/admin/workflows/save", {"company": "acme", "file": SHORT}).status), (403, 403))
        headers = {"cookie": "; ".join(f"{k}={v}" for k, v in self.b.cookies.items())}
        self.assertGreater(self.portal.max_body("/admin/workflows/save", headers, 16_384), 3 * flows.MAX_FILE)
        self.assertEqual(self.portal.max_body("/admin/workflows/save", {}, 16_384), 16_384)

    def test_an_older_data_folder_is_told_how_to_turn_it_on(self):
        page = self.portal._turn_on("Workflows", 5)
        self.assertIn("feature level 5", page)


for _name in [n for n in vars(portal_base.PortalTest) if n.startswith("test_")]:  # run in their own file
    setattr(PageTest, _name, None)


class DocsTest(unittest.TestCase):
    def test_the_guide_lists_every_action_and_its_examples_are_good(self):
        with open(os.path.join(ROOT, "docs", "WORKFLOWS.md")) as f:
            guide = f.read()
        self.assertEqual(set(re.findall(r"^\| `([a-z0-9]+/[a-z]+)` \|", guide, re.M)), set(flows.ACTIONS))
        examples = re.findall(r"```yaml\n(.*?)```", guide, re.S)
        self.assertGreaterEqual(len(examples), 2)
        for text in examples:
            self.assertEqual(parse(text)[1], [], text)
        self.assertEqual(json.loads(json.dumps(parse(examples[0])[0])), parse(examples[0])[0], "a document can be saved as it is")


if __name__ == "__main__":
    unittest.main()

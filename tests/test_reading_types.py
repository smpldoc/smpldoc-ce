"""From a file to a typed, filed, searchable job (docs/TYPES.md, docs/FOLDERS.md): the whole pipeline with the real reader's
output shape, no programs needed."""
import base64
import json
import tempfile
import unittest

from smpldoc.adapters.memory import MemoryBundleStore, MemoryMailOut, MemoryWebhook
from smpldoc.adapters.text_index import TextIndex
from smpldoc.domain import bundle
from smpldoc.domain import reading as rd
from smpldoc.domain.models import HookAnswer
from tests.test_entries import docx
from tests.test_known_fields import KnownFieldsTest, page
from tests.test_runner import RunnerCase

TIFF = b"II*\x00" + b"pixels"


class FakeReader:
    def __init__(self, got):
        self.got = got

    def read(self, kind, data):
        if isinstance(self.got, str):
            raise rd.ReadError(self.got)
        return self.got


class Case(RunnerCase):
    def setUp(self):
        super().setUp()
        self.store.raise_feature_level(4)
        self.invoice = rd.Reading((page(*KnownFieldsTest.INVOICE),), (("ocr", "tesseract", "5"),))
        self.out = MemoryMailOut()

    def put(self, kind, name, **settings):
        self.store.put_entry(self.acme.id, kind, name, settings)

    def scan(self, data=TIFF, name="scan.tiff", type_="image/tiff", to="acme@in.test", verdict="pass", body="See attached", subject="Scan"):
        from email.message import EmailMessage
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m["Message-ID"] = "s@x.test", to, subject, f"<{name}-{subject}@x>"
        m.set_content(body)
        m.add_attachment(data, maintype=type_.split("/")[0], subtype=type_.split("/")[1], filename=name)
        self.mail.deliver(m.as_bytes(), "s@x.test", to, verdict)

    def go(self, got=None, **kw):
        self.runner(reader=FakeReader(got or self.invoice), mail_out=self.out, **kw).run_once()
        job = self.store.list_jobs(self.acme.id)[-1]
        values = {}
        for v in self.store.list_field_values(self.acme.id, job.id):
            values.setdefault(v.name, v.value)
        return job, values


class TypesTest(Case):
    def test_a_scanned_invoice_in_columns_is_typed_and_its_values_read(self):
        self.scan()
        bundles = MemoryBundleStore()
        job, v = self.go(bundles=bundles)
        # the one total of the page is reasoned from all of it and given as `total`, whatever its label says (domain/details.py)
        self.assertEqual((v["smpldoc.type"], v["invoice_number"], v["total"]), ("bill", "4471", "$1,250.00"))
        self.assertNotIn("smpldoc.check", v)
        (doc,) = [d for d in self.store.list_documents(self.acme.id, job.id) if d.kind != "body"]
        files = bundles.get("acme", doc.id)
        self.assertEqual(bundle.validate(files), [])
        card = json.loads(files["card.json"])
        self.assertEqual((card["kind"], card["totals"]["total"], card["tags"][-1]), ("invoice", "1250.00", "bill"))

    def test_a_rule_can_use_the_type(self):
        self.store.add_target(self.acme.id, "accounts", "ap@x.test")
        self.rule("Bills", "forward", ("value.smpldoc.type", "^bill$"), target="accounts")
        self.scan()
        job, _ = self.go()
        self.assertEqual((job.status, self.out.sent[0].to), ("done", "ap@x.test"))
        self.assertIn("type: bill", self.out.sent[0].text)

    def test_an_operators_tag_names_the_type_and_a_rule_can_hold_on_it(self):
        self.put("tag", "bank-change", type="document", markers=["new bank details"])
        self.rule("Bank", "hold", ("value.smpldoc.tag", "^bank-change$"))
        self.scan()
        job, v = self.go(rd.Reading((page((72, 60, "Dear customer"), (72, 80, "Our new bank details are below")),), ()))
        self.assertEqual((job.status, v["smpldoc.type"], v["smpldoc.tag"]), ("held", "document", "bank-change"))

    def test_every_document_gets_a_type_even_when_it_cannot_be_read(self):
        self.scan(subject="Hello")
        _, v = self.go("unreadable")
        self.assertEqual((v["smpldoc.type"], v["smpldoc.check"]), ("document", "could not be read"))

    def test_a_bill_with_no_total_says_so(self):
        self.scan()
        _, v = self.go(rd.Reading((page((72, 60, "INVOICE"), (72, 80, "Invoice No. 7"), (72, 100, "Bill to Acme")),), ()))
        self.assertEqual((v["smpldoc.type"], v["smpldoc.check"]), ("bill", "no total found"))

    def test_a_word_resume_and_an_html_only_receipt_are_read(self):
        self.scan(docx("Jordan Sample", "Experience", "Education", "Skills"), "cv.docx",
                  "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(self.go()[1]["smpldoc.type"], "resume")
        html = (b"From: a@x\nTo: acme@in.test\nSubject: Your receipt\nMessage-ID: <h>\nContent-Type: text/html\n\n"
                b"<style>p{}</style><p>Example Shop</p><table><tr><td>Total</td><td>$12.00</td></tr></table><p>Paid by Visa</p>")
        self.mail.deliver(html, "s@x.test", "acme@in.test", "pass")
        _, v = self.go()
        self.assertEqual((v["smpldoc.type"], v["total"]), ("receipt", "$12.00"))


class FoldersTest(Case):
    def test_the_address_tag_files_it_and_a_person_may_move_it_for_good(self):
        self.put("folder", "client-a")
        self.put("folder", "bills", types=["bill"])
        self.scan(to="acme+client-a@in.test")
        job, v = self.go()
        self.assertEqual(v["smpldoc.folder"], "client-a")
        self.store.correct_values(self.acme.id, job.id, {"smpldoc.folder": "bills"})
        self.store.move_job(self.acme.id, job.id, ["ready"], "extracting")
        self.assertEqual(self.go()[1]["smpldoc.folder"], "bills")

    def test_a_type_files_it(self):
        self.put("folder", "bills", types=["bill"])
        self.scan()
        self.assertEqual(self.go()[1]["smpldoc.folder"], "bills")


class HandOnTest(Case):
    def test_a_held_document_is_said_by_email_without_naming_what_is_in_it(self):
        self.store.add_target(self.acme.id, "ops", "ops@x.test")
        self.put("notice", "held", target="ops")
        self.scan(verdict="fail", subject="Secret subject")
        job, _ = self.go()
        self.assertEqual((job.status, len(self.out.sent)), ("held", 1))
        self.assertNotIn("Secret", self.out.sent[0].subject + self.out.sent[0].text)
        self.out.fail_times = 99
        self.scan(verdict="fail", name="b.tiff")
        job, _ = self.go()  # the notice fails, the job does not
        self.assertEqual((job.status, self.store.list_events(self.acme.id, job.id)[-1].outcome), ("held", "failed"))

    def forward(self, **kw):
        self.store.add_target(self.acme.id, "books", "books@x.test")
        self.rule("All", "forward", ("filename", "scan"), target="books")
        self.scan()
        self.go(**kw)
        return [(a.filename, a.content_type) for a in self.out.sent[0].attachments]

    def test_a_tiff_is_forwarded_as_a_pdf(self):
        self.assertEqual(self.forward(to_pdf=lambda kind, data: b"%PDF-1.7"), [("scan.pdf", "application/pdf")])

    def test_the_original_goes_when_no_pdf_can_be_made(self):
        self.assertEqual(self.forward(to_pdf=lambda kind, data: b""), [("scan.tiff", "image/tiff")])

    def test_a_webhook_gets_the_files_only_when_it_asks(self):
        hook = MemoryWebhook()
        for name, fields in (("plain", ()), ("full", ("smpldoc.files",))):
            self.store.add_hook(self.acme.id, name, "https://x.test/" + name, fields=fields, wait="none")
        self.scan()
        job, _ = self.go(integration=hook)
        sent = {}
        for name in ("plain", "full"):
            hook.answers = [HookAnswer(200)]
            self.store.move_job(self.acme.id, job.id, ["ready"], "ready", send_hook=name)
            self.go(integration=hook)
            sent[name] = json.loads(hook.calls[-1]["body"])
        self.assertNotIn("content_base64", sent["plain"]["files"][0])
        self.assertEqual(base64.b64decode(sent["full"]["files"][0]["content_base64"]), TIFF)
        self.assertEqual(sent["full"]["values"]["invoice_number"], "4471")  # no names picked: every value


class IndexTest(Case):
    def test_the_whole_text_is_searchable_and_only_in_its_own_mailbox(self):
        index = TextIndex(tempfile.mkdtemp())
        self.scan()
        job, _ = self.go(index=index)
        (hit,) = index.search(self.acme.id, "carton example")
        self.assertEqual((hit.job_id, hit.filename), (job.id, "scan.tiff"))
        self.assertIn("Carton A4", index.text(self.acme.id, hit.doc_id))
        self.assertEqual((index.search("other", "carton"), index.text("other", hit.doc_id)), ([], None))
        for hostile in ('" OR 1', "NEAR(", "*", "a AND", "text:carton"):
            index.search(self.acme.id, hostile)

    def test_a_broken_index_never_stops_a_job(self):
        class Broken:
            def put(self, *a):
                raise OSError("disk")
        lines = []
        self.scan()
        job, _ = self.go(index=Broken(), log=lines.append)
        self.assertEqual(job.status, "ready")
        self.assertIn("SD-STORE-107", [line.get("code") for line in lines])


if __name__ == "__main__":
    unittest.main()

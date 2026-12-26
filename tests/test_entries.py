"""Tags, folders and notices: what they may be, where a document lands, and that they are journaled like everything else."""
import io
import unittest
import zipfile

from smpldoc.domain import entries as en
from smpldoc.domain import levels, word_file
from smpldoc.domain.models import NewDocument, NewValue
from tests.contracts import journaled


def docx(*paragraphs, extra=""):
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", f"<?xml version='1.0'?>{extra}<w:document {ns}><w:body>{body}</w:body></w:document>")
    return out.getvalue()


class FolderTest(unittest.TestCase):
    F = {n: en.validate("folder", n, s) for n, s in {
        "acme": {"title": "Acme Ltd", "senders": ["billing@acme.test", "Acme.example"]},
        "hr": {"types": ["resume", "right-to-work"], "people": ["Kim@example.com"]}}.items()}

    def test_the_address_tag_wins_then_the_sender_then_the_type(self):
        go = lambda **kw: en.folder_for(self.F, **kw)
        self.assertEqual(go(recipient="Box+HR@in.test", sender="billing@acme.test"), "hr")
        self.assertEqual(go(recipient="box@in.test", sender="Billing@acme.test", kinds=["resume"]), "acme")
        self.assertEqual(go(sender="x@mail.acme.example"), "acme")
        self.assertEqual(go(sender="x@notacme.example"), "")
        self.assertEqual(go(kinds=["bill", "right-to-work"]), "hr")
        self.assertEqual(go(recipient="box+nothing@in.test"), "")

    def test_a_folder_with_people_is_private_to_them_and_admins(self):
        self.assertTrue(en.may_open(self.F["hr"], "kim@example.com", False))
        self.assertFalse(en.may_open(self.F["hr"], "bo@example.com", False))
        self.assertTrue(en.may_open(self.F["hr"], "ada@example.com", True))
        self.assertTrue(en.may_open(self.F["acme"], "bo@example.com", False))
        self.assertTrue(en.may_open(None, "bo@example.com", False))

    def test_mistakes_are_refused_with_a_reason(self):
        for kind, name, s in (("folder", "A b", {}), ("folder", "a", {"senders": ["nope"]}), ("folder", "a", {"people": ["bo"]}),
                              ("folder", "a", {"color": "red"}), ("folder", "a", {"forward": "No Such!"}), ("notice", "x", {"target": "ops"}),
                              ("notice", "held", {}), ("other", "a", {})):
            with self.subTest(kind=kind, s=s), self.assertRaises(ValueError):
                en.validate(kind, name, s)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")

    def test_entries_wait_for_the_feature_level_so_a_rollback_stays_safe(self):
        with self.assertRaises(levels.FeatureLevelTooLow):
            self.store.put_entry(self.acme.id, "folder", "hr", {})
        self.store.raise_feature_level(4)
        self.store.put_entry(self.acme.id, "folder", "hr", {})
        self.store.put_entry(self.acme.id, "folder", "hr", {"title": "People"})  # the same name: replaced
        self.assertEqual([(x.name, x.settings["title"]) for x in self.store.list_entries(self.acme.id, "folder")], [("hr", "People")])
        self.assertTrue(self.store.delete_entry(self.acme.id, "folder", "hr"))
        self.assertFalse(self.store.delete_entry(self.acme.id, "folder", "hr"))

    def job(self):
        job, _ = self.store.create_job(self.acme.id, "s1", "a@x.test", "S", "r", "received", [NewDocument("a.pdf", "application/pdf", "k", 1)])
        self.store.complete_job(self.acme.id, job.id, [NewValue("d", "total", "9.00"), NewValue("d", "total", "8.00"), NewValue("d", "po", "7")])
        return job

    def values(self, job):
        return [(v.name, v.value) for v in self.store.list_field_values(self.acme.id, job.id)]

    def test_a_correction_changes_only_what_was_put_right_and_names_it(self):
        job = self.job()
        self.assertTrue(self.store.correct_values(self.acme.id, job.id, {"total": "10.00", "due": "2027-01-01", "po": ""}))
        self.assertEqual(self.values(job), [("total", "10.00"), ("due", "2027-01-01")])
        self.assertEqual(self.store.get_job(self.acme.id, job.id).status, "ready")
        last = self.store.list_events(self.acme.id, job.id)[-1]
        self.assertEqual((last.step, last.detail), ("correct", "due, po, total"))
        self.assertEqual(self.store.feature_level(), 1)  # every version reads it

    def test_one_documents_correction_leaves_the_others_alone(self):
        job, _ = self.store.create_job(self.acme.id, "s2", "a@x.test", "S", "r", "received", [])
        self.store.complete_job(self.acme.id, job.id, [NewValue("d1", "total", "1.00"), NewValue("d2", "total", "2.00")])
        self.store.correct_values(self.acme.id, job.id, {"total": "3.00"}, "d2")
        self.assertEqual(self.values(job), [("total", "1.00"), ("total", "3.00")])
        self.store.correct_values(self.acme.id, job.id, {"total": "4.00"})
        self.assertEqual(self.values(job), [("total", "4.00"), ("total", "3.00")])

    def test_no_correction_while_something_is_on_its_way(self):
        job = self.job()
        self.store.move_job(self.acme.id, job.id, ["ready"], "ready", forward_target="ap")
        self.assertFalse(self.store.correct_values(self.acme.id, job.id, {"total": "1"}))
        self.assertFalse(self.store.correct_values(self.acme.id, "nope", {"total": "1"}))

    def test_a_webhook_cannot_take_our_name(self):
        with self.assertRaises(ValueError):
            self.store.add_hook(self.acme.id, "smpldoc", "https://x.test/")


class WordFileTest(unittest.TestCase):
    def test_paragraphs_become_lines(self):
        self.assertEqual(word_file.text(docx("Jordan Sample", "Experience &amp; skills")), "Jordan Sample\nExperience & skills")

    def test_a_hostile_or_broken_file_gives_nothing(self):
        bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]>'
        for data in (b"", b"PK\x03\x04word/document.xml", docx("x", extra=bomb), docx("x")[:80]):
            self.assertEqual(word_file.text(data), "")

    def test_a_huge_part_is_not_unpacked(self):
        self.assertEqual(word_file.text(docx("a" * (word_file.MAX_XML + 10))), "")


if __name__ == "__main__":
    unittest.main()

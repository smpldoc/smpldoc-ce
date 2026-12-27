"""The portal's desk (smpldoc/portal/desk.py): folders and who may open them, a document beside its values, corrections,
uploads, and the pages for folders, types, automations and webhooks."""
import os
import tempfile
import unittest
from pathlib import Path

from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.text_index import TextIndex
from smpldoc.domain.models import NewDocument, NewValue
from smpldoc.main import _open
from smpldoc.portal.desk import Files, Pictures, read_form
from smpldoc.portal.web import Portal
from tests import test_portal_web as base
from tests.test_portal_web import header

PNG = b"\x89PNG\r\n\x1a\nfake"


class DeskCase(base.PortalTest):
    def setUp(self):
        super().setUp()
        self.blob, self.index, self.woken = FileBlob(self.data + "/blobs"), TextIndex(self.data), []
        self.portal = Portal(self.accounts, lambda actor="portal": _open(self.config, actor=actor), files=Files(
            get=self.blob.get, put=self.blob.put, pictures=lambda kind, data: [("image/png", PNG), ("image/png", PNG + b"2")],
            to_pdf=lambda kind, data: b"%PDF-made" if kind == "png" else b"", index=self.index, wake=lambda: self.woken.append(1), max_bytes=1000))
        with self.store() as s:
            s.raise_feature_level(4)
            s.put_entry(self.acme.id, "folder", "hr", {"title": "Resumes", "people": ["kim@example.com"]})
            s.put_entry(self.acme.id, "folder", "client-a", {"title": "Client A", "forward": "accounts"})
            self.bill = self.add(s, "bill.png", "bill", "client-a", "Cartons and tape")
            self.cv = self.add(s, "cv.png", "resume", "hr", "Forklift tape")

    def store(self):
        from contextlib import closing
        return closing(_open(self.config))

    def add(self, s, name, type_, folder, text):
        key = self.blob.put(self.acme.id, PNG)
        job, _ = s.create_job(self.acme.id, name, "x@y.test", f"Subject {name}", "", "received", [NewDocument(name, "image/png", key, len(PNG))])
        (doc,) = s.list_documents(self.acme.id, job.id)
        s.complete_job(self.acme.id, job.id, [NewValue(doc.id, "total", "9.00"), NewValue(doc.id, "smpldoc.type", type_),
                                              NewValue(doc.id, "smpldoc.check", "no total found"), NewValue("", "smpldoc.folder", folder)])
        self.index.put(self.acme.id, job.id, doc.id, name, text)
        return job.id, doc.id

    def values(self, job_id):
        with self.store() as s:
            return {v.name: v.value for v in s.list_field_values(self.acme.id, job_id)}

    def at(self, ids):
        return f"/jobs/acme/{ids[0]}"


class ListTest(DeskCase):
    def test_folders_have_counts_and_filter_the_list(self):
        b = self.admin()
        r = b.get("/")
        self.assertRegex(r.text, r'Client A <span class="sd-count">1</span>')
        self.assertIn("Subject cv.png", r.text)
        r = b.get("/?folder=client-a")
        self.assertIn("Subject bill.png", r.text)
        self.assertNotIn("Subject cv.png", r.text)

    def test_the_type_and_the_full_text_narrow_the_list(self):
        b = self.admin()
        self.assertNotIn("Subject cv.png", b.get("/?type=bill").text)
        r = b.get("/?q=cartons")
        self.assertIn("Subject bill.png", r.text)
        self.assertIn("1 job matches", r.text)
        self.assertIn("Nothing here", b.get("/?type=contract").text)

    def test_search_still_finds_jobs_by_their_values_when_the_index_is_damaged(self):
        with open(os.path.join(self.data, "index.db"), "wb") as f:
            f.write(b"not a database " * 500)
        logs = []
        self.portal.log = logs.append
        r = self.admin().get("/?q=bill.png")
        self.assertEqual(r.status, 200)
        self.assertIn("Subject bill.png", r.text)
        self.assertEqual([line["code"] for line in logs if line.get("level") == "warn"], ["SD-STORE-107"])

    def test_one_press_forwards_or_closes_and_stays_on_the_list(self):
        b = self.admin()
        r = b.form("/?folder=client-a")
        self.assertIn('title="To accounts">Forward<', r.text)
        self.assertIn(">9.00<", r.text)  # the amount, at a glance
        r = b.post(self.at(self.bill), {"action": "forward", "target": "accounts", "back": "/?folder=client-a"})
        self.assertEqual((r.status, header(r, "location")), (303, ["/?folder=client-a"]))
        with self.store() as s:
            self.assertEqual(s.get_job(self.acme.id, self.bill[0]).forward_target, "accounts")
        for bad in ("//evil.test", "https://evil.test/", "/\\evil"):
            b.form("/")
            r = b.post(self.at(self.cv), {"action": "hold", "back": bad})
            self.assertNotEqual(header(r, "location"), [bad])


class DamagedFileTest(DeskCase):
    def test_a_file_that_is_damaged_in_the_storage_is_said_so_and_never_handed_out(self):
        b, (_job, doc) = self.admin(), self.bill
        for path in Path(self.data, "blobs").rglob("*"):
            if path.is_file():
                path.write_bytes(b"")
        page = b.get(self.at(self.bill))
        self.assertEqual(page.status, 200)
        self.assertIn("damaged there", page.text)
        self.assertNotIn(f"/files/{doc}", page.text)
        self.assertEqual(b.get(self.at(self.bill) + f"/files/{doc}").status, 404)


class PrivateFolderTest(DeskCase):
    def test_a_private_folder_does_not_exist_for_other_members(self):
        b = self.member()
        for path in ("/", "/?folder=hr", "/?q=forklift", "/?type=resume", "/upload"):
            r = b.get(path)
            self.assertNotIn("Subject cv.png", r.text, path)
            self.assertNotIn("Resumes", r.text, path)
        job, doc = self.cv
        for path in ("", f"/files/{doc}", f"/files/{doc}?as=pdf", f"/pages/{doc}/1"):
            self.assertEqual(b.get(self.at(self.cv) + path).status, 404, path)
        b.form("/")
        self.assertEqual(b.post(self.at(self.cv), {"action": "close"}).status, 404)
        self.assertEqual(b.get(f"/jobs/acme/{self.bill[0]}/files/{doc}").status, 404)  # nor through another job
        self.assertEqual(self.portal.handle(self.request(b, "/upload", {"to": "acme/hr"}, [("a.png", PNG)])).status, 400)

    def test_nor_can_a_member_move_a_document_into_it(self):
        b = self.member()
        b.form(self.at(self.bill))
        self.assertEqual(b.post(self.at(self.bill), {"action": "correct", "v||smpldoc.folder": "hr"}).status, 400)
        self.assertEqual(self.values(self.bill[0])["smpldoc.folder"], "client-a")

    def test_mail_to_it_that_is_still_held_is_private_too(self):
        with self.store() as s:
            s.create_job(self.acme.id, "s9", "z@z.test", "Unread resume", "", "held", [], recipient="acme+hr@in.test")
        self.assertNotIn("Unread resume", self.member().get("/").text)

    def test_the_people_listed_and_admins_open_it(self):
        self.assertIn("Subject cv.png", self.admin().get("/?folder=hr").text)
        code = self.accounts.invite("kim@example.com", "Kim", "member")
        self.accounts.set_password_with_code(code, "correct horse battery")
        from tests.test_portal_web import Browser
        b = Browser(self.portal)
        b.form("/sign-in")
        b.post("/sign-in", {"email": "kim@example.com", "password": "correct horse battery"})
        self.assertEqual(b.get(self.at(self.cv)).status, 200)

    def request(self, b, path, fields, files):
        from smpldoc.portal.web import Request
        b.form("/")
        mark, parts = "XbX", []
        for k, v in {"csrf": b.last_csrf, **fields}.items():
            parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for name, data in files:
            parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\nContent-Type: image/png\r\n\r\n'.encode() + data + b"\r\n")
        return Request("POST", path, "", {"host": b.host, "origin": b.origin, "cookie": "; ".join(f"{k}={v}" for k, v in b.cookies.items()),
                                          "content-type": f"multipart/form-data; boundary={mark}"}, b"".join(parts) + f"--{mark}--\r\n".encode())


class DocumentTest(DeskCase):
    def test_the_page_stands_beside_its_values(self):
        b = self.admin()
        r = b.get(self.at(self.bill))
        for want in ("/pages/" + self.bill[1] + "/2", "As a searchable PDF", 'value="9.00"', "Look at this one: no total found"):
            self.assertIn(want, r.text)
        page = b.get(f"{self.at(self.bill)}/pages/{self.bill[1]}/1")
        self.assertEqual((page.status, page.body, header(page, "content-type")), (200, PNG, ["image/png"]))
        self.assertEqual(b.get(f"{self.at(self.bill)}/pages/{self.bill[1]}/3").status, 404)

    def test_a_file_only_ever_comes_as_a_download(self):
        with self.store() as s:
            key = self.blob.put(self.acme.id, b"<script>alert(1)</script>")
            job, _ = s.create_job(self.acme.id, "h", "x@y.test", "H", "", "held", [NewDocument('a"\r\nX: y.html', "text/html", key, 25)])
            (doc,) = s.list_documents(self.acme.id, job.id)
        b = self.admin()
        r = b.get(f"/jobs/acme/{job.id}/files/{doc.id}")
        self.assertEqual(header(r, "content-type"), ["application/octet-stream"])
        (how,) = header(r, "content-disposition")
        self.assertTrue(how.startswith("attachment; "))
        self.assertNotRegex(how, r"[\r\n]")
        self.assertNotIn("<script>alert(1)", b.get(f"/jobs/acme/{job.id}").text)
        r = b.get(f"{self.at(self.bill)}/files/{self.bill[1]}?as=pdf")
        self.assertEqual((r.body, "bill.pdf" in header(r, "content-disposition")[0]), (b"%PDF-made", True))

    def test_putting_values_right(self):
        b, doc = self.admin(), self.bill[1]
        b.form(self.at(self.bill))
        r = b.post(self.at(self.bill), {"action": "correct", f"v|{doc}|total": "10.50", f"v|{doc}|smpldoc.type": "receipt", "v||smpldoc.folder": "",
                                        f"n|{doc}": "PO number", f"w|{doc}": "77", "v|other|total": "1"})
        self.assertEqual(r.status, 303, r.text)
        self.assertEqual(self.values(self.bill[0]), {"total": "10.50", "smpldoc.type": "receipt", "po_number": "77"})  # the check is gone: a person looked

    def test_a_made_up_type_or_name_is_refused(self):
        b, doc = self.admin(), self.bill[1]
        for key, value in ((f"v|{doc}|smpldoc.type", "nope"), (f"v|{doc}|smpldoc.tag", "x"), ("v||smpldoc.folder", "nope")):
            b.form(self.at(self.bill))
            self.assertEqual(b.post(self.at(self.bill), {"action": "correct", key: value}).status, 400, key)

    def test_nothing_is_written_when_nothing_changed(self):
        b = self.admin()
        b.form(self.at(self.bill))
        with self.store() as s:
            before = s.journal.last()["seq"]
        b.post(self.at(self.bill), {"action": "correct", f"v|{self.bill[1]}|total": "9.00", "v||smpldoc.folder": "client-a"})
        with self.store() as s:
            self.assertEqual(s.journal.last()["seq"], before)

    def test_pages_are_drawn_once_and_only_a_few_are_kept(self):
        drawn = []
        p = Pictures(lambda kind, data: drawn.append(data) or [data], keep=2)
        for key in "aabcca":
            p.of(key, "png", lambda k=key: k)
        self.assertEqual(drawn, ["a", "b", "c", "a"])


class UploadTest(PrivateFolderTest):
    def test_each_file_becomes_a_job_in_the_folder_and_is_read_at_once(self):
        b = self.member()
        r = self.portal.handle(self.request(b, "/upload", {"to": "acme/client-a"}, [("one.png", PNG), ("../two.txt", b"hello")]))
        self.assertEqual((r.status, header(r, "location"), self.woken), (303, ["/?folder=client-a"], [1]))
        with self.store() as s:
            new = [j for j in s.list_jobs(self.acme.id) if j.status == "received"]
            self.assertEqual([(j.subject, j.sender, j.recipient) for j in new],
                             [("one.png", "bo@example.com", "acme+client-a@upload.smpldoc.invalid"), ("two.txt", "bo@example.com", "acme+client-a@upload.smpldoc.invalid")])
            self.assertEqual([d.content_type for j in new for d in s.list_documents(self.acme.id, j.id)], ["image/png", "text/plain"])

    def test_only_someone_signed_in_may_send_much(self):
        b = self.member()
        cookie = {"cookie": "; ".join(f"{k}={v}" for k, v in b.cookies.items())}
        self.assertEqual(self.portal.max_body("/upload", {}, 16), 16)
        self.assertGreater(self.portal.max_body("/upload", cookie, 16), 1000)
        self.assertEqual(self.portal.max_body("/admin", cookie, 16), 16)

    def test_an_upload_without_the_form_token_or_a_file_is_refused(self):
        b = self.member()
        req = self.request(b, "/upload", {"csrf": "wrong", "to": "acme/"}, [("a.png", PNG)])
        self.assertEqual(self.portal.handle(req).status, 403)
        self.assertEqual(self.portal.handle(self.request(b, "/upload", {"to": "acme/"}, [])).status, 400)
        self.assertEqual(b.post("/upload", {"to": "acme/"}).status, 415)

    def test_a_broken_form_gives_nothing(self):
        for body in (b"", b"--x", b"--XbX\r\n\r\n\r\n--XbX--"):
            self.assertEqual(read_form("multipart/form-data; boundary=XbX", body), ({}, []))


class AdminPagesTest(DeskCase):
    def save(self, b, page, act="", **fields):
        b.form(f"/admin/{page}")
        return b.post(f"/admin/{page}" + (f"/{act}" if act else ""), {"company": "acme", **{k.rstrip("_"): v for k, v in fields.items()}})

    def test_members_have_none_of_it(self):
        b = self.member()
        for page in ("folders", "types", "automations", "webhooks"):
            self.assertEqual(b.get(f"/admin/{page}").status, 403)

    def test_folders(self):
        b = self.admin()
        r = self.save(b, "folders", name="acme-ltd", title="Acme <Ltd>", senders="acme.example, ap@acme.example", types="bill", people="", forward="accounts")
        self.assertEqual(r.status, 303, r.text)
        page = b.get("/admin/folders?edit=acme/acme-ltd").text
        self.assertIn("Acme &lt;Ltd&gt;", page)
        self.assertIn('value="acme.example, ap@acme.example"', page)
        r = self.save(b, "folders", name="No Good", title="x")
        self.assertEqual(r.status, 400)
        self.assertIn('value="No Good"', r.text)  # what was typed is still there
        self.assertEqual(self.save(b, "folders", name="x", title="x", forward="nope").status, 400)
        self.assertEqual(self.save(b, "folders", "delete", name="acme-ltd").status, 303)

    def test_types(self):
        b = self.admin()
        self.assertEqual(self.save(b, "types", name="power", type="bill", markers="Pacific Power, Inc\r\nkWh").status, 303)
        with self.store() as s:
            (t,) = s.list_entries(self.acme.id, "tag")
        self.assertEqual(t.settings, {"type": "bill", "markers": ["Pacific Power, Inc", "kWh"]})
        self.assertIn("Resumes and CVs", b.get("/admin/types").text)
        self.assertEqual(self.save(b, "types", "delete", name="power").status, 303)

    def rules(self):
        with self.store() as s:
            return [(r.name, r.action, r.target, r.enabled, [(c.field, c.pattern) for c in r.conditions]) for r in s.list_rules(self.acme.id)]

    def test_automations(self):
        b = self.admin()
        self.assertEqual(self.save(b, "automations", name="Bills", kind="bill", folder="client-a", from_="@x.test", then="forward:accounts").status, 303)
        self.assertEqual(self.rules(), [("Bills", "forward", "accounts", True, [
            ("value.smpldoc.type", "^bill$"), ("value.smpldoc.folder", "^client\\-a$"), ("from", "@x\\.test")])])
        self.assertIn("folder is <strong>client-a</strong>", b.get("/admin/automations").text)
        with self.store() as s:
            rule = s.list_rules(self.acme.id)[0].id
        self.save(b, "automations", "toggle", id=rule, on="0")
        self.assertFalse(self.rules()[0][3])
        self.save(b, "automations", "delete", id=rule)
        self.assertEqual(self.rules(), [])
        for bad in ({"name": "x", "then": "hold"}, {"name": "x", "kind": "bill", "then": "forward:nope"}, {"name": "x", "kind": "bill", "then": "send:nope"},
                    {"name": "x", "kind": "bill", "then": ""}, {"name": "", "kind": "bill", "then": "hold"}):
            self.assertEqual(self.save(b, "automations", **bad).status, 400, bad)

    def test_who_hears_that_something_is_held(self):
        b = self.admin()
        for target in ("accounts", ""):
            self.assertEqual(self.save(b, "automations", "notice", target=target).status, 303)
            with self.store() as s:
                self.assertEqual([n.settings for n in s.list_entries(self.acme.id, "notice")], [{"target": target}] if target else [])

    def test_webhooks(self):
        b = self.admin()
        self.assertEqual(self.save(b, "webhooks", name="books", url="https://x.test/in", wait="none", on_fail="hold", files="on").status, 303)
        with self.store() as s:
            self.assertEqual(s.get_hook(self.acme.id, "books").fields, ("smpldoc.files",))
        self.assertIn("Values and files", b.get("/admin/webhooks").text)
        self.assertIn("Send to webhook books", b.get("/admin/automations").text)
        self.assertEqual(self.save(b, "webhooks", name="bad", url="http://x.test/", wait="none", on_fail="hold").status, 400)
        self.assertEqual(self.save(b, "webhooks", "delete", name="books").status, 303)

    def test_below_the_feature_level_a_page_says_how_to_turn_it_on(self):
        self.data = tempfile.mkdtemp()
        base.PortalTest.setUp(self)
        b = self.admin()
        for page in ("folders", "types"):
            self.assertIn("feature-level raise", b.get(f"/admin/{page}").text)
        self.assertEqual(self.save(b, "folders", name="x", title="x").status, 400)
        self.assertEqual(self.save(b, "automations", name="Bills", kind="bill", then="hold").status, 303)  # works at any level

    def test_unknown_pages_and_methods(self):
        b = self.admin()
        for path in ("/admin/folders/nope", "/admin/folders/delete", "/admin/nope"):
            self.assertEqual(b.get(path).status, 404, path)


# The base classes' own tests run once, in their own module.
for _case in (DeskCase, ListTest, PrivateFolderTest, DocumentTest, UploadTest, AdminPagesTest):
    for _name in [n for n in dir(base.PortalTest) if n.startswith("test_")]:
        setattr(_case, _name, None)
for _name in [n for n in vars(PrivateFolderTest) if n.startswith("test_") and vars(PrivateFolderTest)[n]]:
    setattr(UploadTest, _name, None)

if __name__ == "__main__":
    unittest.main()

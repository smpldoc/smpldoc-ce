"""The portal's desk: the list of jobs by folder, a job with its document beside its values, uploads, and the admin pages for
folders, types, automations and webhooks (docs/FOLDERS.md, docs/TYPES.md). A part of the Portal class in web.py, which checks the host,
the sign-in and the form token before anything here runs.

Two rules, each with tests in tests/test_portal_desk.py: a folder with people listed is closed to every other member on every
page, download and button; and a file from a document is only ever sent as a download, or as a picture of its page."""
import hashlib
import re
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from email import message_from_bytes, policy
from typing import Callable
from urllib.parse import parse_qs, quote, urlencode

from smpldoc.domain import entries, hooks, reading, word_file
from smpldoc.domain.doctype import TYPES
from smpldoc.domain.errors import RuleError
from smpldoc.domain.intake import safe_filename
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.domain.models import NewDocument
from smpldoc.domain.plugins import out_action
from smpldoc.domain.rules import validate_rule
from smpldoc.domain.workflow import allowed_actions
from smpldoc.portal.html import e

SHOWN = 500
UPLOAD_KINDS = ".pdf,.tif,.tiff,.jpg,.jpeg,.png,.docx,.txt,application/pdf,image/jpeg,image/png,image/tiff"
FORM_ROOM = 65_536  # what a form needs around its files
GLANCE = ("merchant", "invoice_number", "amount_due", "total")  # what a row shows of a document's values
OPEN = ("ready", "held")  # what waits for a person
TEXT_SHOWN = 20_000
_PLAIN = re.compile(r"\\(.)")


@dataclass
class Files:
    """What the desk needs from the container, all optional: without it a page shows less and never fails."""
    get: Callable = None  # (company id, blob key) -> bytes
    put: Callable = None  # (company id, bytes) -> blob key
    pictures: Callable = None  # (kind, bytes) -> [(content type, bytes)]
    to_pdf: Callable = None  # (kind, bytes) -> a searchable PDF, or b""
    index: object = None  # adapters/text_index.py
    wake: Callable = lambda: None  # run a cycle now
    max_bytes: int = 25_000_000


class Pictures:
    """The last few documents drawn, so looking at page 2 does not draw page 1 again. One at a time: drawing takes memory."""

    def __init__(self, draw, keep=4):
        self.draw, self.keep, self._made, self._lock = draw, keep, OrderedDict(), threading.Lock()

    def of(self, key, kind, load) -> list:
        with self._lock:
            if key not in self._made:
                self._made[key] = self.draw(kind, load())
                while len(self._made) > self.keep:
                    self._made.popitem(last=False)
            self._made.move_to_end(key)
            return self._made[key]


def read_form(content_type: str, body: bytes) -> tuple[dict, list]:
    """({field: text}, [(file name, bytes)]) from a multipart form."""
    message = message_from_bytes(b"Content-Type: " + content_type.encode("latin-1", "replace") + b"\r\n\r\n" + body, policy=policy.HTTP)
    fields, files = {}, []
    if message.is_multipart():
        for part in message.iter_parts():
            name, data = part.get_param("name", header="content-disposition"), part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if filename is not None:
                if filename and data:
                    files.append((safe_filename(filename), data))
            elif name and len(data) <= 4096:
                fields[name] = data.decode("utf-8", "replace")
    return fields, files


def _said(pattern: str) -> str:
    """A rule's pattern as a person reads it."""
    return _PLAIN.sub(r"\1", pattern.removeprefix("^").removesuffix("$"))


SAYS = {"from": "sender has", "to": "address has", "subject": "subject has", "body": "message has", "filename": "file name has",
        "format": "format is", "value." + entries.TYPE: "type is", "value." + entries.TAG: "tag is", "value." + entries.FOLDER: "folder is"}


class Desk:
    # ---- who may see what
    def _folders(self, store, company):
        return {f.name: f.settings for f in store.list_entries(company.id, "folder")}

    @staticmethod
    def _where(folders, job, named):
        """The folder of a job: the one it was put in, or for one not read yet, the one its address or sender says."""
        stored = (named.get(entries.FOLDER) or [""])[0]
        return stored or entries.folder_for(folders, recipient=job.recipient, sender=job.sender)

    def _full_text(self, company_id, words):
        """Documents whose text holds the words. The index is only a copy: without it, search still finds the rest."""
        try:
            return self.files.index.search(company_id, words) if self.files.index else []
        except Exception as exc:
            self.log({"lane": "ui", "component": "ui.jobs", "event": "search.failed", "level": "warn", "code": "SD-STORE-107",
                      "company": company_id, "error": type(exc).__name__})
            return []

    @staticmethod
    def _open_to(session, folders, where):
        return entries.may_open(folders.get(where), session.user.email, session.user.role == "admin")

    def max_body(self, path, headers, usual):
        """A large request only for an upload, a workflow file, or a job's own form, from someone signed in."""
        if path not in ("/upload", "/admin/workflows/save") and not path.startswith("/jobs/"):
            return usual
        if self.accounts.session(self._cookies_of(headers).get(self.session_cookie)) is None:
            return usual
        return self.files.max_bytes + FORM_ROOM if path == "/upload" else 4 * FORM_ROOM

    # ---- the list
    def _jobs(self, req, session, statuses, search_note=""):
        query = parse_qs(req.query)
        pick = lambda name: " ".join(query.get(name, [""])[0].split())[:200]
        want = pick("status") if pick("status") in statuses else ""
        words, folder, kind = pick("q"), pick("folder"), pick("type")
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            rows, counts, titles, kinds, forwards = [], {}, {}, set(TYPES), {}
            for c in store.list_companies():
                folders = self._folders(store, c)
                named = store.list_named_values(c.id, (entries.TYPE, entries.TAG, entries.FOLDER, entries.CHECK, *GLANCE))
                kinds |= {t.name for t in store.list_entries(c.id, "tag")}
                targets = {t.name for t in store.list_targets(c.id)}
                for name, f in folders.items():
                    if self._open_to(session, folders, name):
                        titles[name] = f["title"]
                        forwards[c.id, name] = f["forward"] if f["forward"] in targets else ""
                found = None
                if words:
                    hits = self._full_text(c.id, words)
                    found = {j.id for j in store.list_jobs(c.id, text=words)} | {h.job_id for h in hits}
                for j in store.list_jobs(c.id):
                    mine = named.get(j.id, {})
                    where = self._where(folders, j, mine)
                    if not self._open_to(session, folders, where):
                        continue
                    if j.status in OPEN:
                        counts[where] = counts.get(where, 0) + 1
                    of = mine.get(entries.TYPE, []) + mine.get(entries.TAG, [])
                    if (want and j.status != want) or (folder and where != folder) or (kind and kind not in of) or (found is not None and j.id not in found):
                        continue
                    rows.append((j.created_at, c, j, mine, where))
        finally:
            store.close()
        rows.sort(key=lambda r: r[0], reverse=True)

        def href(**change):
            params = {k: v for k, v in {"status": want, "folder": folder, "type": kind, "q": words, **change}.items() if v}
            return e("/" + ("?" + urlencode(params, quote_via=quote) if params else ""))

        def tab(link, text, here, count=None):
            n = f' <span class="sd-count">{count}</span>' if count else ""
            return f'<a href="{link}"{" aria-current=\"page\"" if here else ""}>{e(text)}{n}</a>'

        shelves = ""
        if titles:
            shelves = ('<nav class="sd-tabs sd-shelves" aria-label="Folders">' + tab(href(folder=""), "Every folder", not folder, sum(counts.values()))
                       + "".join(tab(href(folder=n), t, n == folder, counts.get(n)) for n, t in sorted(titles.items(), key=lambda x: x[1].lower())) + "</nav>")
        tabs = '<nav class="sd-tabs" aria-label="Filter">' + "".join(
            tab(href(status=s), s.capitalize() if s else "All", s == want) for s in ("", "held", "ready", "failed", "done", "closed")) + "</nav>"
        keep = "".join(f'<input type="hidden" name="{n}" value="{e(v)}">' for n, v in (("status", want), ("folder", folder)) if v)
        options = "".join(f'<option value="{e(k)}"{" selected" if k == kind else ""}>{e(k.capitalize())}</option>' for k in [*TYPES, *sorted(kinds - set(TYPES))])
        search = (f'<form method="get" action="/" class="sd-search" role="search">{keep}<label class="sr-only" for="q">Search jobs</label>'
                  f'<input id="q" class="sd-input" name="q" type="search" value="{e(words)}" maxlength="200" placeholder="Search every word of every document">'
                  f'<label class="sr-only" for="type">Type</label><select id="type" class="sd-input" name="type"><option value="">Every type</option>{options}</select>'
                  f'<button class="sd-button sd-button--quiet" type="submit">Search</button></form>')
        n = len(rows)
        found_note = f'<p class="sd-help" role="status">{n} {"job matches" if n == 1 else "jobs match"} “{e(words)}”.</p>' if words and rows else ""
        if not rows and words:
            table = (f'<div class="sd-empty"><p>No jobs match “{e(words)}”.</p><p class="sd-help">Search looks at the sender, '
                     'subject, file names, values and the text of each document. Try fewer words.</p></div>')
        elif not rows and (want or folder or kind):
            table = '<div class="sd-empty"><p>Nothing here.</p></div>'
        elif not rows:
            table = ('<div class="sd-empty"><p>No jobs yet.</p><p class="sd-help">Email a document to your '
                     'address, or upload one. It shows here once the container has read it.</p></div>')
        else:
            back = "/" + (f"?{req.query}" if req.query else "")
            table = ('<div class="sd-panel sd-flush"><table class="sd-table sd-stack"><thead><tr><th>Received</th><th>Mailbox</th><th>From</th>'
                     '<th>Subject</th><th>Type</th><th>Status</th><th><span class="sd-visually-hidden">Actions</span></th></tr></thead><tbody>'
                     + "".join(self._row(session, c, j, mine, titles.get(where, ""), forwards.get((c.id, where), ""), back) for _, c, j, mine, where in rows[:SHOWN])
                     + "</tbody></table></div>")
        upload = '<a class="sd-button sd-button--secondary" href="/upload' + (f"?folder={quote(folder)}" if folder else "") + '">Upload</a>' if self.files.put else ""
        return self._page(200, "Jobs", f'<div class="sd-bar-row">{self._collect_bar(session)}{upload}</div>{search}{shelves}{tabs}{found_note}{table}', session)

    def _row(self, session, c, j, mine, folder, forward, back):
        types = mine.get(entries.TYPE, [])
        kind = ", ".join(dict.fromkeys(types)) + "".join(f' <span class="sd-tag">{e(t)}</span>' for t in dict.fromkeys(mine.get(entries.TAG, [])))
        notes = (' <span class="sd-help">needs a person</span>' if j.rule_conflict else "") + "".join(
            f' <span class="sd-help">{e(x)}</span>' for x in dict.fromkeys(mine.get(entries.CHECK, [])))
        glance = [mine[n][0] for n in GLANCE if n in mine and not (n == "total" and "amount_due" in mine)]
        notes += f' <span class="sd-help sd-line">{e(" · ".join(glance))}</span>' if glance else ""
        can = allowed_actions(j.status)
        buttons = ([("forward", forward, "Forward")] if forward and "forward" in can and not j.forward_target and not j.send_hook else []) + (
            [("close", "", "Close")] if "close" in can and j.status in OPEN else [])
        forms = "".join(
            f'<form method="post" action="/jobs/{e(c.slug)}/{e(j.id)}">{self._csrf(session.csrf)}<input type="hidden" name="action" value="{a}">'
            f'<input type="hidden" name="target" value="{e(t)}"><input type="hidden" name="back" value="{e(back)}">'
            f'<button class="sd-button sd-button--quiet" type="submit"{f" title=\"To {e(t)}\"" if t else ""}>{e(label)}</button></form>' for a, t, label in buttons)
        return (f'<tr><td class="sd-mono" data-label="Received">{e(j.created_at[:16].replace("T", " "))}</td><td data-label="Mailbox"><span>{e(c.slug)}'
                f'{f" <span class=\"sd-help sd-line\">{e(folder)}</span>" if folder else ""}</span></td>'
                f'<td data-label="From">{e(j.sender)}</td><td data-label="Subject"><span><a href="/jobs/{e(c.slug)}/{e(j.id)}">{e(j.subject or "(no subject)")}</a>{notes}</span></td>'
                f'<td data-label="Type"><span>{kind or "&ndash;"}</span></td><td data-label="Status">{self._badge(j.status)}</td>'
                f'<td><div class="sd-actions">{forms}</div></td></tr>')

    # ---- one job's documents
    def _doc_file(self, session, company, docs, rest, query):
        """/files/DOC (a download, `?as=pdf` for a searchable PDF) and /pages/DOC/N (a picture of a page)."""
        gone = self._page(404, "Not found", "<p>There is no such file.</p>", session)
        what, _, tail = rest.partition("/")
        doc_id, _, number = tail.partition("/")
        doc = next((d for d in docs if d.id == doc_id), None)
        if doc is None or self.files.get is None:
            return gone
        try:
            held = self.files.get(company.id, doc.blob_key)
        except KeyError:
            return gone
        load = lambda: held
        if what == "files" and not number:
            data, name = load(), doc.filename
            if query == "as=pdf":
                data = self.files.to_pdf(reading.sniff(data), data) if self.files.to_pdf else b""
                name = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name) + ".pdf"
                if not data:
                    return gone
            plain = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
            return self._bytes("application/octet-stream", data, ("Content-Disposition", f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"))
        if what == "pages" and re.fullmatch(r"[1-9]\d?", number) and self.pictures is not None:
            made = self.pictures.of(doc.blob_key, reading.sniff(load()), load)
            if int(number) <= len(made):
                return self._bytes(*made[int(number) - 1])
        return gone

    def _document_panel(self, company, job, d, base):
        """A document as a person sees it: its pages, or its text, with the ways to take it away."""
        links = [f'<a href="{base}/files/{e(d.id)}">Download</a>'] if self.files.get else []
        shown, data = "", b""
        if self.files.get:
            try:
                data = self.files.get(company.id, d.blob_key)
            except KeyError:
                links, shown = [], "<p>This file is missing from the storage, or damaged there. Put it back from a backup, or have it sent again.</p>"
        if data:
            kind = reading.sniff(data)
            if kind and self.pictures is not None:
                pages = len(self.pictures.of(d.blob_key, kind, lambda: data))
                shown = "".join(f'<img class="sd-sheet" src="{base}/pages/{e(d.id)}/{n}" alt="Page {n} of {e(d.filename)}" loading="lazy">' for n in range(1, pages + 1))
                if kind != "pdf" and self.files.to_pdf:
                    links.append(f'<a href="{base}/files/{e(d.id)}?as=pdf">As a searchable PDF</a>')
            elif not kind:
                text = data[:4 * TEXT_SHOWN].decode("utf-8", "replace") if d.content_type.startswith("text/") else word_file.text(data)
                shown = f'<pre class="sd-text" tabindex="0">{e(text[:TEXT_SHOWN])}</pre>' if text.strip() else ""
        name = "The message" if d.kind == "body" else d.filename
        return (f'<figure class="sd-doc"><figcaption><strong>{e(name)}</strong> <span class="sd-help">{e(d.content_type)}, {d.size:,} bytes</span> '
                f'{" ".join(links)}</figcaption>{shown or "<p class=\"sd-help\">No preview for this file. Download it to look at it.</p>"}</figure>')

    def _values_form(self, session, job, docs, values, folders, tags, busy):
        """What was read, each value in a box a person can put right."""
        main = [d for d in docs if d.kind != "body"] or docs
        by_doc = {}
        for v in values:
            by_doc.setdefault(v.document_id, []).append(v)
        groups = []
        for d in main or [None]:
            mine = by_doc.get(d.id if d else "", [])
            type_ = next((v.value for v in mine if v.name == entries.TYPE), "")
            tagged = "".join(f' <span class="sd-tag">{e(v.value)}</span>' for v in mine if v.name == entries.TAG)
            checks = "".join(self._notice(f"Look at this one: {v.value}.", "warn") for v in mine if v.name == entries.CHECK)
            key = d.id if d else ""
            pick = "".join(f'<option value="{t}"{" selected" if t == type_ else ""}>{e(t.capitalize())}</option>' for t in TYPES)
            unset = "" if type_ else '<option value="" selected>Not read yet</option>'
            seen, boxes = set(), ""
            for v in mine:
                if v.name.startswith(entries.PREFIX) or v.name in seen:
                    continue
                seen.add(v.name)
                label = v.name.replace("_", " ").capitalize()
                boxes += (f'<label class="sd-value"><span>{e(label)}</span><input class="sd-input" name="v|{e(key)}|{e(v.name)}" value="{e(v.value)}" maxlength="1000"></label>')
            head = f"<h3>{e(d.filename)}</h3>" if d and len(main) > 1 else ""
            groups.append(f'{head}{checks}<label class="sd-value"><span>Type{tagged}</span><select class="sd-input" name="v|{e(key)}|{entries.TYPE}">{unset}{pick}</select></label>'
                          f'{boxes or "<p class=\"sd-help\">No values read.</p>"}'
                          f'<div class="sd-value sd-add"><input class="sd-input" name="n|{e(key)}" placeholder="Add a value" aria-label="Name of a new value" maxlength="60">'
                          f'<input class="sd-input" name="w|{e(key)}" aria-label="The new value" maxlength="1000"></div>')
        shelf = ""
        mine = {n: f for n, f in folders.items() if self._open_to(session, folders, n)}
        if mine:
            here = self._where(folders, job, {entries.FOLDER: [v.value for v in values if v.name == entries.FOLDER]})
            opts = '<option value="">No folder</option>' + "".join(
                f'<option value="{e(n)}"{" selected" if n == here else ""}>{e(f["title"])}</option>' for n, f in sorted(mine.items()))
            shelf = f'<label class="sd-value"><span>Folder</span><select class="sd-input" name="v||{entries.FOLDER}">{opts}</select></label>'
        kept = "".join(f'<div><dt>{e(v.name)}</dt><dd>{e(v.value)}</dd></div>' for v in by_doc.get("", []) if not v.name.startswith(entries.PREFIX)) if main else ""
        kept = f'<dl class="sd-values">{kept}</dl>' if kept else ""
        if busy:
            return f'<fieldset class="sd-plain" disabled>{shelf}{"".join(groups)}</fieldset>{kept}<p class="sd-help">On its way: values can be changed once it is done.</p>'
        return (f'<form method="post" class="sd-correct">{self._csrf(session.csrf)}<input type="hidden" name="action" value="correct">{shelf}{"".join(groups)}'
                f'<button class="sd-button" type="submit">Save changes</button></form>{kept}')

    def _correct(self, session, store, company, job, form, folders):
        """Save only what is different from what is there. Returns the reason when it cannot."""
        now = {}
        for v in store.list_field_values(company.id, job.id):
            now.setdefault((v.document_id, v.name), v.value)
        docs = {d.id for d in store.list_documents(company.id, job.id)} | {""}
        changes = {}
        for key, value in form.items():
            what, _, rest = key.partition("|")
            doc, _, name = rest.partition("|")
            value = " ".join(value.split())
            if what == "n" and value and form.get(f"w|{doc}", "").strip():
                name = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:60]
                value = " ".join(form[f"w|{doc}"].split())[:1000]
            elif what != "v":
                continue
            if doc not in docs or not name or value == now.get((doc, name), ""):
                continue
            ours = name.startswith(entries.PREFIX)
            if ours and not (name == entries.TYPE and value in TYPES or name == entries.FOLDER and doc == "" and (
                    not value or value in folders and self._open_to(session, folders, value))):
                return "Choose a type and a folder from the lists."
            changes.setdefault(doc, {})[name] = value[:1000]
        for doc, mine in changes.items():
            if (doc, entries.CHECK) in now:
                mine[entries.CHECK] = ""  # a person has looked
            if not store.correct_values(company.id, job.id, mine, doc):
                return "This job is being read or sent right now. Reload the page and try again."
        return ""

    # ---- upload
    def _upload(self, req, session, form, sent):
        if self.files.put is None:
            return self._page(404, "Not found", "<p>There is no page here.</p>", session)
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            boxes = []
            for c in store.list_companies():
                folders = self._folders(store, c)
                boxes.append((c, {n: f["title"] for n, f in folders.items() if self._open_to(session, folders, n)}))
            error = ""
            if req.method == "POST":
                slug, _, folder = form.get("to", "").partition("/")
                company, mine = next(((c, f) for c, f in boxes if c.slug == slug), (None, {}))
                if company is None or folder and folder not in mine:
                    error = "Choose where the documents go."
                elif not sent:
                    error = "Choose at least one file."
                else:
                    for name, data in sent:
                        self._take_in(store, session, company, folder, name, data)
                    self.log({"lane": "ui", "component": "ui.jobs", "event": "portal.upload", "user": session.user.id, "company": company.id, "count": len(sent)})
                    self.files.wake()
                    return self._redirect("/" + (f"?folder={quote(folder)}" if folder else ""))
        finally:
            store.close()
        chosen = form.get("to") or next((f"{c.slug}/{f}" for f in parse_qs(req.query).get("folder", []) for c, mine in boxes if f in mine), "")
        one = len(boxes) == 1
        options = "".join(
            f'<option value="{e(c.slug)}/{e(n)}"{" selected" if f"{c.slug}/{n}" == chosen else ""}>{e(t if one else f"{c.slug}: {t}")}</option>'
            for c, mine in boxes for n, t in [("", "No folder" if mine or not one else "Let smpldoc decide"), *sorted(mine.items(), key=lambda x: x[1].lower())])
        if not boxes:
            body = '<div class="sd-empty"><p>No mailbox yet.</p><p class="sd-help">Link the container to a relay first.</p></div>'
        else:
            body = (f'<div class="sd-panel sd-narrow">{self._notice(error)}<form method="post" action="/upload" enctype="multipart/form-data">{self._csrf(session.csrf)}'
                    f'<label class="sd-field"><span class="sd-label">Folder</span><select class="sd-input" name="to">{options}</select></label>'
                    f'<label class="sd-field"><span class="sd-label">Documents</span><input class="sd-input sd-file" type="file" name="files" multiple required accept="{UPLOAD_KINDS}">'
                    f'<span class="sd-help">PDFs, scans, photos, Word files or text, up to {self.files.max_bytes // 1_000_000} MB together. On a phone you can take a photo.</span></label>'
                    f'<button class="sd-button" type="submit">Upload</button></form></div>')
        return self._page(400 if error else 200, "Upload", body, session)

    def _take_in(self, store, session, company, folder, name, data):
        """One file, one job, as if it had come by email from the person signed in. It is read on the next cycle."""
        kind = reading.sniff(data)
        type_ = reading.CONTENT_TYPE.get(kind) or ("application/vnd.openxmlformats-officedocument.wordprocessingml.document" if word_file.is_word(data)
                                                   else "text/plain" if name.lower().endswith(".txt") else "application/octet-stream")
        key = self.files.put(company.id, data)
        source = f"up:{uuid.uuid4().hex}:{hashlib.sha256(data).hexdigest()[:16]}"
        job, _ = store.create_job(company.id, source, session.user.email, name[:300], "", "received", [NewDocument(name, type_, key, len(data))],
                                  recipient=f"{company.slug}{'+' + folder if folder else ''}@upload.smpldoc.invalid")
        store.add_event(company.id, job.id, "ingest", "ok", 1, "uploaded")

    # ---- admin: folders, types, automations, webhooks
    def _desk_admin(self, req, session, path, form):
        page = {"folders": self._folders_page, "types": self._types_page, "automations": self._automations_page, "webhooks": self._webhooks_page}
        name, _, act = path.removeprefix("/admin/").partition("/")
        if act not in ("", "delete", "toggle", "notice") or act and req.method != "POST":
            return self._page(404, "Not found", "<p>There is no page here.</p>", session)
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            error = ""
            if req.method == "POST":
                company = store.find_company_by_slug(form.get("company", ""))
                try:
                    error = "Choose a mailbox." if company is None else getattr(self, f"_{name}_post")(store, company, act, form)
                except FeatureLevelTooLow:
                    error = "This is not turned on yet. See below."
                except (ValueError, RuleError) as err:
                    error = str(err)
                if not error:
                    self.log({"lane": "ui", "component": "ui.portal", "event": "portal.desk", "by": session.user.id, "company": company.id, "page": name, "change": act or "saved"})
                    return self._redirect(f"/admin/{name}")
            title, body = page[name](store, session, form if error else {}, parse_qs(req.query))
            return self._page(400 if error else 200, title, self._admin_tabs(f"/admin/{name}") + self._notice(error) + body, session, section="admin")
        finally:
            store.close()

    @staticmethod
    def _lines(text):
        return [x.strip() for x in re.split(r"[\n,]", text or "") if x.strip()]

    def _box(self, store, form):
        chosen = form.get("company", "")
        companies = store.list_companies()
        if len(companies) == 1:
            return f'<input type="hidden" name="company" value="{e(companies[0].slug)}">'
        return ('<label class="sd-field"><span class="sd-label">Mailbox</span><select class="sd-input" name="company">' + "".join(
            f'<option value="{e(c.slug)}"{" selected" if c.slug == chosen else ""}>{e(c.slug)}</option>' for c in companies) + "</select></label>")

    @staticmethod
    def _select(name, label, options, chosen="", help_text=""):
        opts = "".join(f'<option value="{e(v)}"{" selected" if v == chosen else ""}>{e(t)}</option>' for v, t in options)
        return (f'<label class="sd-field"><span class="sd-label">{e(label)}</span><select class="sd-input" name="{name}">{opts}</select>'
                + (f'<span class="sd-help">{e(help_text)}</span>' if help_text else "") + "</label>")

    @staticmethod
    def _box_text(name, label, value="", help_text="", area=False, required=False, placeholder=""):
        need, hint = " required" if required else "", f' placeholder="{e(placeholder)}"' if placeholder else ""
        control = (f'<textarea class="sd-input sd-textarea sd-small" name="{name}" rows="3"{need}{hint}>{e(value)}</textarea>' if area else
                   f'<input class="sd-input" type="text" name="{name}" value="{e(value)}"{need}{hint}>')
        return f'<label class="sd-field"><span class="sd-label">{e(label)}</span>{control}' + (f'<span class="sd-help">{e(help_text)}</span>' if help_text else "") + "</label>"

    def _button(self, session, action, fields, label):
        hidden = "".join(f'<input type="hidden" name="{n}" value="{e(v)}">' for n, v in fields.items())
        return f'<form method="post" action="{action}">{self._csrf(session.csrf)}{hidden}<button class="sd-button sd-button--quiet" type="submit">{e(label)}</button></form>'

    @staticmethod
    def _listing(heads, rows, empty):
        head = "".join(f"<th>{e(h)}</th>" for h in heads) + '<th><span class="sd-visually-hidden">Actions</span></th>'
        body = "".join("<tr>" + "".join(f'<td data-label="{e(h)}"><span>{cell}</span></td>' for h, cell in zip(heads, cells, strict=True))
                       + f'<td><div class="sd-actions">{actions}</div></td></tr>' for cells, actions in rows)
        return (f'<div class="sd-panel sd-flush"><table class="sd-table sd-stack"><thead><tr>{head}</tr></thead><tbody>'
                f'{body or f"<tr><td colspan=\"{len(heads) + 1}\" class=\"sd-help\">{e(empty)}</td></tr>"}</tbody></table></div>')

    def _add(self, session, action, title, intro, fields, button="Save"):
        return (f'<section class="sd-panel"><h2>{e(title)}</h2><p class="sd-help">{e(intro)}</p><form method="post" action="{action}">{self._csrf(session.csrf)}'
                f'<div class="sd-row sd-top-row">{fields}</div><button class="sd-button" type="submit">{e(button)}</button></form></section>')

    @staticmethod
    def _turn_on(what, level=4):
        return (f'<section class="sd-panel"><h2>Turn this on</h2><p>{e(what)} need the data folder at feature level {level}. This is done once, on the machine, after a '
                'backup, because earlier versions no longer start on it afterwards:</p>'
                '<pre class="sd-code" tabindex="0">docker compose run --rm smpldoc feature-level raise</pre></section>')

    def _folders_post(self, store, company, act, form):
        name = form.get("name", "").strip()
        if act == "delete":
            return "" if store.delete_entry(company.id, "folder", name) else "There is no such folder."
        forward = form.get("forward", "")
        if forward and store.get_target(company.id, forward) is None:
            return "Choose a forward target from this mailbox's list."
        store.put_entry(company.id, "folder", name, {
            "title": form.get("title", ""), "senders": self._lines(form.get("senders")), "types": self._lines(form.get("types")),
            "people": self._lines(form.get("people")), "forward": forward})
        return ""

    def _folders_page(self, store, session, form, query):
        rows, targets = [], {}
        edit = query.get("edit", [""])[0]
        for c in store.list_companies():
            targets.update({t.name: t.address for t in store.list_targets(c.id)})
            for f in store.list_entries(c.id, "folder"):
                s = f.settings
                if f"{c.slug}/{f.name}" == edit and not form:
                    form = {"company": c.slug, "name": f.name, **{k: ", ".join(v) if isinstance(v, list) else v for k, v in s.items()}}
                takes = [f"mail to <code>+{e(f.name)}</code>"] + ([f"from {e(', '.join(s['senders']))}"] if s["senders"] else []) + ([f"type {e(', '.join(s['types']))}"] if s["types"] else [])
                rows.append(((f"<strong>{e(s['title'])}</strong>", "; ".join(takes), e(", ".join(s["people"])) + " and admins" if s["people"] else "Everyone", e(s["forward"]) or "&ndash;"),
                             f'<a class="sd-button sd-button--quiet" href="/admin/folders?edit={quote(f"{c.slug}/{f.name}")}">Edit</a>'
                             + self._button(session, "/admin/folders/delete", {"company": c.slug, "name": f.name}, "Delete")))
        body = self._listing(("Folder", "What lands here", "Who opens it", "Forward button"), rows, "No folders yet.")
        if store.feature_level() < 4:
            return "Folders", self._turn_on("Folders") + body
        g = form.get
        fields = (self._box(store, form) + self._box_text("title", "Title", g("title", ""), "Like Acme Ltd, Warehouse or Resumes.", required=True)
                  + self._box_text("name", "Short name", g("name", ""), "Lowercase, no spaces. Also its address: you+acme@...", required=True)
                  + self._box_text("senders", "Senders (optional)", g("senders", ""), "Addresses or domains, with commas. Their mail lands here.")
                  + self._box_text("types", "Types or tags (optional)", g("types", ""), "Like resume, or a tag of yours. Those documents land here.")
                  + self._box_text("people", "Private to (optional)", g("people", ""), "Sign-in emails, with commas. Empty: everyone who signs in.")
                  + self._select("forward", "Forward button", [("", "None"), *((n, f"{n} ({a})") for n, a in sorted(targets.items()))], g("forward", ""), "One press on the Jobs page sends a document there."))
        return "Folders", ('<p class="sd-help">A folder is a client, a team or a job opening. Deleting one keeps its documents.</p>' + body
                           + self._add(session, "/admin/folders", "Edit folder" if edit and form else "Add a folder", "Only the title and the short name are needed.", fields))

    def _types_post(self, store, company, act, form):
        name = form.get("name", "").strip()
        if act == "delete":
            return "" if store.delete_entry(company.id, "tag", name) else "There is no such tag."
        store.put_entry(company.id, "tag", name, {"type": form.get("type", ""), "markers": [m for m in form.get("markers", "").splitlines() if m.strip()]})
        return ""

    def _types_page(self, store, session, form, query):
        built_in = "".join(f"<div><dt>{e(t.capitalize())}</dt><dd>{e(what)}</dd></div>" for t, what in TYPES.items())
        rows = [((f'<span class="sd-tag">{e(t.name)}</span>', e(t.settings["type"].capitalize()) or "Leaves the type alone", "<br>".join(e(m) for m in t.settings["markers"])),
                 self._button(session, "/admin/types/delete", {"company": c.slug, "name": t.name}, "Delete")) for c in store.list_companies() for t in store.list_entries(c.id, "tag")]
        listing = self._listing(("Tag", "Counts as", "Words that are always on it"), rows, "No tags of your own yet.")
        intro = ('<p class="sd-help">Every document gets one type as it is read. Your own tags are found by the words printed on a document.</p>'
                 f'<section class="sd-panel"><h2>Types</h2><dl class="sd-values">{built_in}</dl></section>')
        if store.feature_level() < 4:
            return "Types", intro + self._turn_on("Your own tags")
        g = form.get
        fields = (self._box(store, form) + self._box_text("name", "Tag", g("name", ""), "Lowercase, no spaces. Like power-bill.", required=True)
                  + self._select("type", "Counts as", [("", "Leave the type alone"), *((t, t.capitalize()) for t in TYPES)], g("type", ""))
                  + self._box_text("markers", "Words always printed on it", g("markers", ""), "One a line. All of them must be there.", area=True, required=True, placeholder="Pacific Power\nkWh"))
        return "Types", intro + listing + self._add(session, "/admin/types", "Add a tag", "Documents read from now on are checked for it. Read again on a job checks an older one.", fields)

    def _automations_post(self, store, company, act, form):
        if act == "notice":
            target = form.get("target", "")
            if not target:
                store.delete_entry(company.id, "notice", entries.HELD)
            elif store.get_target(company.id, target) is None:
                return "Choose a forward target from this mailbox's list."
            else:
                store.put_entry(company.id, "notice", entries.HELD, {"target": target})
            return ""
        if act == "delete":
            return "" if store.delete_rule(company.id, form.get("id", "")) else "There is no such automation."
        if act == "toggle":
            return "" if store.set_rule_enabled(company.id, form.get("id", ""), form.get("on") == "1") else "There is no such automation."
        conditions = []
        kind = form.get("kind", "")
        if kind:
            conditions.append(("value." + (entries.TYPE if kind in TYPES else entries.TAG), f"^{re.escape(kind)}$"))
        if form.get("folder"):
            conditions.append(("value." + entries.FOLDER, f"^{re.escape(form['folder'])}$"))
        conditions += [(field, re.escape(form[field].strip())) for field in ("from", "subject", "filename") if form.get(field, "").strip()]
        if not conditions:
            return "Say which documents: choose a type or a folder, or fill in a sender, subject or file name."
        action, _, target = form.get("then", "").partition(":")
        name, action, target, checked = validate_rule(form.get("name", ""), action, conditions, target)
        if action == "forward" and store.get_target(company.id, target) is None:
            return "Choose a forward target from this mailbox's list."
        if action == "send" and store.get_hook(company.id, target) is None:
            plugin = store.get_plugin(company.id, target)
            if plugin is None or not out_action(plugin):
                return "Choose a webhook from this mailbox's list."
        store.add_rule(company.id, name, action, target, checked)
        return ""

    def _automations_page(self, store, session, form, query):
        rows, tags, folders, moves, targets, told = [], set(), {}, [], {}, ""
        for c in store.list_companies():
            tags |= {t.name for t in store.list_entries(c.id, "tag")}
            folders.update({n: f["title"] for n, f in self._folders(store, c).items()})
            targets.update({t.name: t.address for t in store.list_targets(c.id)})
            moves += [(f"send:{h.name}", f"Send to webhook {h.name}") for h in store.list_hooks(c.id)]
            moves += [(f"send:{p.name}", f"Write to {p.name}") for p in store.list_plugins(c.id) if out_action(p)]
            told = next((n.settings["target"] for n in store.list_entries(c.id, "notice")), told)
            for r in store.list_rules(c.id):
                when = " and ".join(f"{e(SAYS.get(x.field, x.field.removeprefix('value.') + ' is'))} <strong>{e(_said(x.pattern))}</strong>" for x in r.conditions)
                then = {"forward": f"Forward to {r.target}", "send": f"Send to {r.target}", "hold": "Hold for a person", "close": "Close", "review": "Leave ready for a person"}[r.action]
                here = {"company": c.slug, "id": r.id}
                rows.append(((e(r.name), when, e(then), self._badge_word("On", "accent") if r.enabled else self._badge_word("Off", "neutral")),
                             self._button(session, "/admin/automations/toggle", {**here, "on": "0" if r.enabled else "1"}, "Switch off" if r.enabled else "Switch on")
                             + self._button(session, "/admin/automations/delete", here, "Delete")))
        g = form.get
        fields = (self._box(store, form) + self._box_text("name", "Name", g("name", ""), required=True, placeholder="Bills to accounts")
                  + self._select("kind", "When the type is", [("", "Anything"), *((t, t.capitalize()) for t in TYPES), *((t, f"Tag: {t}") for t in sorted(tags))], g("kind", ""))
                  + (self._select("folder", "and the folder is", [("", "Any folder"), *sorted(folders.items(), key=lambda x: x[1].lower())], g("folder", "")) if folders else "")
                  + self._box_text("from", "and the sender has (optional)", g("from", ""), placeholder="@example.com")
                  + self._box_text("subject", "and the subject has (optional)", g("subject", ""))
                  + self._box_text("filename", "and the file name has (optional)", g("filename", ""))
                  + self._select("then", "Then", [*((f"forward:{n}", f"Forward to {n} ({a})") for n, a in sorted(targets.items())), *moves,
                                                  ("hold", "Hold for a person"), ("close", "Close"), ("review", "Leave ready for a person")], g("then", "")))
        notice = ""
        if store.feature_level() >= 4:
            notice = self._add(session, "/admin/automations/notice", "Say when something is held", "One short email for each document that waits for a person. It never says what is in it.",
                               self._box(store, form) + self._select("target", "Email", [("", "Nobody"), *((n, f"{n} ({a})") for n, a in sorted(targets.items()))], told))
        return "Automations", ('<p class="sd-help">When a document matches, one thing happens. If two automations disagree, nothing moves and a person decides.</p>'
                               + self._listing(("Name", "When", "Then", "State"), rows, "No automations yet.")
                               + self._add(session, "/admin/automations", "Add an automation", "Everything you fill in must match.", fields, "Add") + notice)

    def _webhooks_post(self, store, company, act, form):
        name = form.get("name", "").strip()
        if act == "delete":
            return "" if store.delete_hook(company.id, name) else "There is no such webhook."
        store.add_hook(company.id, name, form.get("url", "").strip(), fields=(hooks.FILES,) if form.get("files") else (), keep=self._lines(form.get("keep")),
                       wait=form.get("wait", ""), on_fail=form.get("on_fail", ""))
        return ""

    def _webhooks_page(self, store, session, form, query):
        rows = [((e(h.name), f"<code>{e(h.url)}</code>", "Values and files" if hooks.sends_files(h) else "Values", e(", ".join(h.keep)) or "&ndash;"),
                 self._button(session, "/admin/webhooks/delete", {"company": c.slug, "name": h.name}, "Delete")) for c in store.list_companies() for h in store.list_hooks(c.id)]
        g = form.get
        waits = [("10s", "10 seconds"), ("1m", "A minute"), ("5m", "5 minutes"), ("24h", "A day"), ("none", "Do not wait")]
        fields = (self._box(store, form) + self._box_text("name", "Name", g("name", ""), "Like books or approvals.", required=True)
                  + self._box_text("url", "Address", g("url", ""), "The https address n8n, Zapier, Make, Power Automate or your own app gave you.", required=True)
                  + self._select("wait", "Wait for an answer", waits, g("wait", "10s")) + self._box_text("keep", "Keep from the answer (optional)", g("keep", ""), "Like status. Automations can use it.")
                  + self._select("on_fail", "If it fails", [("hold", "Hold for a person"), ("carry-on", "Carry on")], g("on_fail", "hold"))
                  + f'<label class="sd-switch"><input type="checkbox" name="files" value="on"{" checked" if g("files") else ""}> <span>Send the files too</span></label>')
        return "Webhooks", ('<p class="sd-help">A webhook sends a document\'s details to an app you use. An automation says which documents.</p>'
                            + self._listing(("Name", "Address", "Sends", "Keeps"), rows, "No webhooks yet.") + self._add(session, "/admin/webhooks", "Add a webhook", "Only addresses named here are ever called.", fields, "Add"))

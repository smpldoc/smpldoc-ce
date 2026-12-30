"""The portal's Workflows page (docs/WORKFLOWS.md), for admins: the workflows, a box for the file, and a dry run. A part of the
Portal class in web.py, which checks the host, the sign-in and the form token before anything here runs. The checks and the
dry run are the commands' own (smpldoc/flow_cli.py, smpldoc/try_flow.py)."""
import threading
from urllib.parse import parse_qs, quote

from smpldoc.domain import flows
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.flow_cli import answers_of, find, parse, save, switch
from smpldoc.portal.html import e
from smpldoc.try_flow import FIX, SAMPLES, WORKS, Report, place, try_workflow

EXAMPLE = """name: example
when:
  type: bill
steps:
  - uses: email/forward
    with:
      to: accounts
"""
LEVEL = 5


class FlowsPage:
    flow_engine = None  # () -> (scratch folder, reader or None, evaluate, blob), or None: no dry run here
    flow_mail = False  # is a mail server set up
    _flow_lock = threading.Lock()

    def _workflows(self, req, session, path, form):
        act = path.removeprefix("/admin/workflows").strip("/")
        if act not in ("", "save", "toggle", "delete") or act and req.method != "POST":
            return self._page(404, "Not found", "<p>There is no page here.</p>", session)
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            if req.method != "POST":
                query = {k: v[0] for k, v in parse_qs(req.query).items()}
                company = store.find_company_by_slug(query.get("company", ""))
                entry = find(store, company.id, query.get("edit", "")) if company else None
                shown = {"company": company.slug, "file": entry.settings["file"]} if entry else {}
                return self._flows_page(store, session, shown)
            company = store.find_company_by_slug(form.get("company", ""))
            if company is None:
                return self._flows_page(store, session, form, ["Choose a mailbox."])
            try:
                if act == "save":
                    if form.get("do") == "try":
                        return self._try_page(store, session, company, form)
                    name, problems = save(store, company.id, form.get("file", "").replace("\r\n", "\n"))
                    said = [str(p) for p in problems]
                else:
                    entry = find(store, company.id, form.get("name", ""))
                    if entry is None:
                        said = ["There is no such workflow."]
                    elif act == "delete":
                        store.delete_entry(company.id, "workflow", entry.name)
                        said = []
                    else:
                        said = [str(p) for p in switch(store, company.id, entry, form.get("on") == "1", self.flow_mail)]
            except FeatureLevelTooLow:
                said = ["This is not turned on yet. See below."]
            except ValueError as err:
                said = [str(err)]
            if said:
                return self._flows_page(store, session, form, said)
            self.log({"lane": "ui", "component": "ui.portal", "event": "portal.desk", "by": session.user.id, "company": company.id,
                      "page": "workflows", "change": act})
            return self._redirect(f"/admin/workflows?company={quote(company.slug)}&edit={quote(name)}" if act == "save" else "/admin/workflows")
        finally:
            store.close()

    def _try_page(self, store, session, company, form):
        doc, problems = parse(form.get("file", ""))
        if problems:
            report = Report(FIX if not any(p.later for p in problems) else "not yet", problems=problems)
        elif self.flow_engine is None:
            return self._flows_page(store, session, form, ["The dry run is not available here."])
        elif not self._flow_lock.acquire(blocking=False):
            return self._flows_page(store, session, form, ["Another dry run is going on. Try again in a moment."])
        else:
            try:
                scratch, reader, evaluate, _blob = self.flow_engine()
                sample = form.get("sample", "")
                report = try_workflow(store, company, doc, scratch, mail=self.flow_mail, reader=reader, evaluate=evaluate,
                                      sample=sample if sample in SAMPLES else "invoice", answers=answers_of(form.get("answers", "").split()))
            finally:
                self._flow_lock.release()
        return self._flows_page(store, session, form, report=report)

    def _report(self, report):
        kind = "accent" if report.result == WORKS else "warn"
        lines = [f"<li>{e(p)}</li>" for p in report.problems]
        lines += [f'<li>{f"Step {n}: " if n else ""}{"" if ok else "<strong>Stops.</strong> "}{e(text)}</li>' for n, text, ok in report.steps]
        read = ", ".join(f"{k.removeprefix('smpldoc.')}: {v}" for k, v in report.read.items())
        more = (f'<p class="sd-help">Read from the document: {e(read)}</p>' if read else "") + (
            f'<p class="sd-help">The job would end as {e(report.status)}. Nothing was sent.</p>' if report.status else "")
        return f'<div class="sd-notice sd-notice--{kind}" role="status"><p><strong>{e(report.says)}</strong></p><ul>{"".join(lines)}</ul>{more}</div>'

    def _flows_page(self, store, session, form, said=(), report=None):
        rows, names = [], set()
        for c in store.list_companies():
            here = place(store, c.id, self.flow_mail)
            for w in store.list_entries(c.id, "workflow"):
                names.add(w.name)
                doc, on = w.settings["doc"], w.settings["on"]
                missing = flows.fits(doc, here)
                state = self._badge_word("Needs setup", "warn") if missing else self._badge_word("On", "accent") if on else self._badge_word("Off", "neutral")
                when = " and ".join(f"{e(k)} <strong>{e(v)}</strong>" for k, v, _ in doc["when"])
                steps = ", ".join(e(s["uses"]) for s in doc["steps"]) + (f'<br><span class="sd-help">{e(missing[0])}</span>' if missing else "")
                which = {"company": c.slug, "name": w.name}
                rows.append(((e(w.name), when, steps, state),
                             self._button(session, "/admin/workflows/toggle", {**which, "on": "0" if on else "1"}, "Switch off" if on else "Switch on")
                             + f'<a class="sd-button sd-button--quiet" href="/admin/workflows?company={quote(c.slug)}&amp;edit={quote(w.name)}">Edit</a>'
                             + self._button(session, "/admin/workflows/delete", which, "Delete")))
        error = f'<div class="sd-notice sd-notice--danger" role="alert"><ul>{"".join(f"<li>{e(x)}</li>" for x in said)}</ul></div>' if said else ""
        body = (self._admin_tabs("/admin/workflows") + error + (self._report(report) if report else "")
                + '<p class="sd-help">A workflow takes a document through up to 5 steps. A document in a workflow is not given to automations.</p>'
                + self._listing(("Name", "Starts when", "Steps", "State"), rows, "No workflows yet."))
        if store.feature_level() < LEVEL:
            body += self._turn_on("Workflows", LEVEL)
        else:
            free = next(n for n in ("example", *(f"example-{i}" for i in range(2, len(names) + 3))) if n not in names)
            example = EXAMPLE.replace("example", free, 1)  # saving it as it is never replaces a workflow
            samples = [("invoice", "An invoice"), ("resume", "A resume"), ("bad-scan", "A bad scan")]
            body += (f'<section class="sd-panel"><h2>Add or change one</h2><form method="post" action="/admin/workflows/save">{self._csrf(session.csrf)}{self._box(store, form)}'
                     f'<label class="sd-field"><span class="sd-label">Workflow file</span><textarea class="sd-input sd-textarea sd-file" name="file" rows="12" '
                     f'spellcheck="false" required>{e(form.get("file") or example)}</textarea><span class="sd-help">Saving under a name that exists replaces it, switched off. '
                     f'Actions: {e(", ".join(flows.ACTIONS))}.</span></label><div class="sd-row">'
                     + self._select("sample", "Try it on", samples, form.get("sample", "invoice"))
                     + self._box_text("answers", "Webhook answers (optional)", form.get("answers", ""), placeholder="approval.status=approved")
                     + '<button class="sd-button sd-button--secondary" type="submit" name="do" value="try">Try it</button>'
                     '<button class="sd-button" type="submit" name="do" value="save">Save</button></div>'
                     '<p class="sd-help">A dry run changes no job and sends nothing.</p></form></section>')
        return self._page(400 if said else 200, "Workflows", body, session, section="admin")

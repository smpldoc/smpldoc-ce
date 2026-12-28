"""The portal's pages (docs/decisions/0003-portal-access.md).

Plain server-rendered HTML, one stylesheet, no JavaScript, nothing loaded from anywhere else (the title face is served here too). One
sign-in for everyone; members work with jobs, admins also manage people, forward targets, plugins and the relay.

Safety rules, each with a test in tests/test_portal_web.py:
- `local` mode answers only requests addressed to localhost; `public` mode only its own https host.
- Signed-out pages answer 401 with the sign-in form and show no data.
- Every POST carries a form token (per session, or a cookie for the sign-in forms) and, when the
  browser sends one, an Origin that matches this portal.
- Everything that came from mail is escaped. Every response carries a strict CSP and no-store."""
import hmac
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, quote, urlsplit

from smpldoc import __version__
from smpldoc.domain import entries
from smpldoc.domain.answer_form import LEVELS
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.domain.plugins import MODULES, PluginError, action_settings, actions_on, export, parse_import, vet_plugin
from smpldoc.domain.workflow import TransitionError, allowed_actions, next_status
from smpldoc.portal.accounts import ROLES, SESSION_SECONDS, AccountError
from smpldoc.portal.desk import Desk, Files, Pictures, read_form
from smpldoc.portal.flows import FlowsPage
from smpldoc.portal.html import e

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CSS_PATH = os.path.join(os.path.dirname(__file__), "portal.css")
# The brand: the icon and the wordmark outlined into a path, so the portal loads no font.
ICON_PATH = os.path.join(os.path.dirname(__file__), "icon.svg")
WORDMARK_PATH = os.path.join(os.path.dirname(__file__), "wordmark.svg")
# The display face for the portal's own page titles (SIL Open Font License, fonts/Newsreader-LICENSE.txt).
FONTS = {f"/static/newsreader-{s}.woff2": os.path.join(os.path.dirname(__file__), "fonts", f"newsreader-latin-400-{s}.woff2")
         for s in ("normal", "italic")}
# The portal's own titles, with the word that carries the page in green italic. A title that came from mail is never here.
TITLES = {"Jobs": "<em>Jobs</em>", "Admin": "<em>Admin</em>", "Sign in": "Sign <em>in</em>", "First-time setup": "First-time <em>setup</em>",
          "Set your password": "Set your <em>password</em>", "Forward targets": "Forward <em>targets</em>",
          "Mail and relay": "Mail and <em>relay</em>", "Plugins": "<em>Plugins</em>",
          "Upload": "<em>Upload</em>", "Folders": "<em>Folders</em>", "Types": "<em>Types</em>", "Automations": "<em>Automations</em>",
          "Webhooks": "<em>Webhooks</em>", "Workflows": "<em>Workflows</em>", "System health": "System <em>health</em>"}
STATUSES = ("received", "extracting", "ready", "held", "failed", "done", "closed")
BADGE = {"received": "neutral", "closed": "neutral", "extracting": "info", "ready": "accent", "done": "accent",
         "held": "warn", "failed": "danger"}
ACTION_LABEL = {"review": "Mark ready", "hold": "Hold", "close": "Close", "reopen": "Reopen",
                "reprocess": "Read again", "forward": "Forward"}
CSP = ("default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; form-action 'self'; frame-ancestors 'none'; "
       "base-uri 'none'")

WHATS_NEW = "https://smpldoc.com/whats-new/"


@dataclass
class Request:
    method: str
    path: str
    query: str
    headers: dict  # lower-case names
    body: bytes = b""


@dataclass
class Response:
    status: int
    body: bytes
    headers: list = field(default_factory=list)


def _every(seconds) -> str:
    """A pace in words: whole minutes when it is one, else seconds."""
    if seconds >= 120 and seconds % 60 == 0:
        return f"{seconds // 60} minutes"
    return f"{seconds} seconds"


class Portal(FlowsPage, Desk):
    def __init__(self, accounts, open_store, *, mode="local", public_url=None, relay=None, log=None, collect=None, health=None, sample=None, flow_engine=None, flow_mail=False,
                 plugin_states=None, plugin_test=None, files=None):
        if mode not in ("local", "public"):
            raise ValueError("portal mode is local or public")
        self.accounts, self.open_store, self.mode = accounts, open_store, mode
        self.relay = relay or (lambda: {"source": None, "linked": False, "relay_host": ""})
        self.log = log or (lambda fields: None)
        self.collect = collect  # smpldoc.collect.Collector when mail comes from a relay, else None
        self.health = health  # smpldoc.health.Health: admins see which part is not working
        self.flow_engine, self.flow_mail = flow_engine, flow_mail  # a dry run of a workflow (smpldoc/portal/flows.py)
        self.sample = sample  # smpldoc.sample_check.SampleCheck: an admin may ask for a check now
        # Plugins (docs/PLUGINS.md): the running container's states, and a live test that runs in its own process.
        self.plugin_states = plugin_states or (lambda: {})
        self.plugin_test = plugin_test
        self.files = files or Files()  # documents to look at, uploads and search (smpldoc/portal/desk.py)
        self.pictures = Pictures(self.files.pictures) if self.files.pictures else None
        if mode == "public":
            parts = urlsplit(public_url or "")
            if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query:
                raise ValueError("public mode needs SMPLDOC_PUBLIC_URL like https://docs.example.com")
            self.public_host = parts.netloc.lower()
            self.public_origin = f"https://{self.public_host}"
        prefix = "__Host-" if mode == "public" else ""
        self.session_cookie, self.form_cookie = f"{prefix}smpldoc", f"{prefix}smpldoc_form"
        with open(CSS_PATH, "rb") as f:
            self.css = f.read()
        with open(ICON_PATH, "rb") as f:
            self.icon = f.read()
        with open(WORDMARK_PATH, encoding="utf-8") as f:
            self.wordmark = f.read().strip()
        self.fonts = {}
        for url, path in FONTS.items():
            with open(path, "rb") as f:
                self.fonts[url] = f.read()

    # ---- plumbing
    def handle(self, req: Request) -> Response:
        try:
            resp = self._handle(req)
        except Exception as exc:  # never show a traceback to a browser
            self.log({"lane": "ui", "component": "ui.portal", "event": "portal.error", "level": "error", "code": "SD-UI-201",
                      "error": type(exc).__name__})
            resp = self._page(500, "Something went wrong", '<p>The portal hit an error. The log has its name. Try again.</p>')
        resp.headers += [("Content-Security-Policy", CSP), ("X-Frame-Options", "DENY"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
                         ("Cache-Control", "no-store"), ("Cross-Origin-Opener-Policy", "same-origin"),
                         ("Permissions-Policy", "camera=(), microphone=(), geolocation=()")]
        if self.mode == "public":
            resp.headers.append(("Strict-Transport-Security", "max-age=31536000"))
        return resp

    def _host_ok(self, host: str) -> bool:
        host = (host or "").strip().lower()
        if self.mode == "public":
            return host == self.public_host
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if host.startswith("[") and "]:" in host:
            name = host.split("]:", 1)[0] + "]"
        return name in LOCAL_HOSTS

    def _origin_ok(self, req) -> bool:
        origin = req.headers.get("origin")
        if origin is None:
            return True  # older browsers: the form token still has to match
        expected = self.public_origin if self.mode == "public" else f"http://{req.headers.get('host', '')}"
        return hmac.compare_digest(origin.lower(), expected.lower())

    def _cookies(self, req) -> dict:
        return self._cookies_of(req.headers)

    @staticmethod
    def _cookies_of(headers) -> dict:
        try:
            c = SimpleCookie()
            c.load(headers.get("cookie", ""))
            return {k: m.value for k, m in c.items()}
        except CookieError:
            return {}

    def _cookie(self, name, value, max_age):
        attrs = f"{name}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
        return ("Set-Cookie", attrs + ("; Secure" if self.mode == "public" else ""))

    def _redirect(self, to, *headers):
        return Response(303, b"", [("Location", to), *headers])

    def _handle(self, req: Request) -> Response:
        path = req.path
        if path == "/static/portal.css" and req.method in ("GET", "HEAD"):
            return Response(200, self.css, [("Content-Type", "text/css; charset=utf-8")])
        if path == "/static/icon.svg" and req.method in ("GET", "HEAD"):
            return Response(200, self.icon, [("Content-Type", "image/svg+xml")])
        if path in self.fonts and req.method in ("GET", "HEAD"):
            return Response(200, self.fonts[path], [("Content-Type", "font/woff2")])
        if not self._host_ok(req.headers.get("host", "")):
            return self._page(403, "Not available here", self._wrong_host(), shell=False)
        if req.method not in ("GET", "HEAD", "POST"):
            return Response(405, b"", [("Allow", "GET, HEAD, POST")])
        cookies = self._cookies(req)
        session = self.accounts.session(cookies.get(self.session_cookie))
        form, sent = {}, []
        if req.method == "POST":
            if not self._origin_ok(req):
                return self._page(403, "Refused", "<p>This form came from another site, so it was not sent.</p>", session)
            wanted = "multipart/form-data" if path == "/upload" else "application/x-www-form-urlencoded"
            if req.headers.get("content-type", "").split(";")[0].strip() != wanted:
                return self._page(415, "Refused", "<p>Send the form from the portal page.</p>", session)
            if path == "/upload":
                form, sent = read_form(req.headers["content-type"], req.body) if session else ({}, [])
            else:
                most = 500 if session and path.startswith("/jobs/") else 20  # a job's page has a box for each value
                parsed = parse_qs(req.body.decode("utf-8", "replace"), keep_blank_values=True, max_num_fields=most)
                form = {k: v[0] for k, v in parsed.items()}
            anon = path in ("/sign-in", "/setup", "/set-password")
            expected = cookies.get(self.form_cookie, "") if anon else (session.csrf if session else "")
            if not expected or not hmac.compare_digest(form.get("csrf", ""), expected):
                return self._page(403, "Refused", "<p>The form was out of date. Go back, reload the page and try again.</p>", session)

        # ---- pages anyone may open
        if path == "/setup":
            return self._setup(req, form, cookies)
        if path == "/sign-in":
            return self._sign_in(req, form, cookies)
        if path == "/set-password":
            return self._set_password(req, form, cookies)
        if path == "/sign-out" and req.method == "POST":
            if session:
                self.accounts.sign_out(cookies.get(self.session_cookie))
            return self._redirect("/sign-in", self._cookie(self.session_cookie, "", 0))

        # ---- signed in
        if session is None:
            if path in ("/", "/collect", "/upload", "/admin", "/admin/targets", "/admin/relay") or path.startswith(("/jobs/", "/admin/")):
                return self._sign_in_page(401, cookies)
            return self._page(404, "Not found", "<p>There is no page here.</p>")
        if path == "/":
            return self._jobs(req, session, STATUSES)
        if path == "/upload":
            return self._upload(req, session, form, sent)
        if path == "/collect" and req.method == "POST" and self.collect is not None:
            self.collect.ask()
            self.log({"lane": "ui", "component": "ui.jobs", "event": "portal.collect_now", "user": session.user.id})
            return self._redirect("/")
        m = re.fullmatch(r"/jobs/([^/]+)/([^/]+)", path)
        if m:
            return self._job(req, session, m.group(1), m.group(2), form)
        m = re.fullmatch(r"/jobs/([^/]+)/([^/]+)/((?:files|pages)/[^?]+)", path)
        if m and req.method in ("GET", "HEAD"):
            return self._job(req, session, m.group(1), m.group(2), form, m.group(3))
        if path.startswith("/admin"):
            if session.user.role != "admin":
                return self._page(403, "For admins", "<p>Only an admin can open this page.</p>", session)
            return self._admin(req, session, path, form)
        return self._page(404, "Not found", "<p>There is no page here.</p>", session)

    # ---- layout
    def _page(self, status, title, body, session=None, shell=True, headers=(), section="jobs", from_mail=False, notice=True):
        """`from_mail` marks a title that came from an email: it is always shown as plain text."""
        nav = ""
        if shell and session is not None:
            here = lambda name: ' aria-current="page"' if name == section else ""
            admin = f'<a href="/admin"{here("admin")}>Admin</a>' if session.user.role == "admin" else ""
            nav = (f'<nav class="sd-nav" aria-label="Main"><a href="/"{here("jobs")}>Jobs</a>{admin}</nav>'
                   f'<div class="sd-who"><span>{e(session.user.name)}</span>'
                   f'<form method="post" action="/sign-out">{self._csrf(session.csrf)}'
                   f'<button class="sd-button sd-button--quiet" type="submit">Sign out</button></form></div>')
        own = None if from_mail else TITLES.get(title)
        heading = f'<h1 class="sd-title">{own}</h1>' if own else f"<h1>{e(title)}</h1>"
        # A plain link: nothing is loaded from it. The version is for people who signed in, not for a stranger.
        running = (f'<span>smpldoc-ce {e(__version__)} &middot; <a href="{WHATS_NEW}">What\'s new</a></span>' if session else "<span>smpldoc-ce</span>")
        doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
               f'<meta name="viewport" content="width=device-width, initial-scale=1">'
               f'<title>{e(title)} · smpldoc</title><link rel="stylesheet" href="/static/portal.css">'
               f'<link rel="icon" href="/static/icon.svg" type="image/svg+xml"></head>'
               f'<body><a class="sd-skip" href="#main">Skip to content</a><header class="sd-top"><div class="sd-bar"><a class="sd-brand" href="/" aria-label="smpldoc home">'
               f'<img class="sd-mark" src="/static/icon.svg" alt="" width="24" height="24">{self.wordmark}</a>'
               f'{nav}</div></header>'
               f'<main class="sd-page" id="main" tabindex="-1">{heading}{self._health_notice(session if shell and notice else None)}{body}</main>'
               f'<footer class="sd-foot"><div class="sd-bar">{running}<span>Runs in your own cloud</span>'
               f'<span>No telemetry</span></div></footer></body></html>')
        return Response(status, doc.encode(), [("Content-Type", "text/html; charset=utf-8"), *headers])

    def _health_notice(self, session):
        """For admins: one line per part that is not working now, with its code (docs/ERRORS.md)."""
        if session is None or session.user.role != "admin" or self.health is None:
            return ""
        rows = "".join(f"<li><strong>{e(label)}:</strong> {e(what)} ({e(code or '')})</li>" for label, code, what in self.health.problems())
        return (f'<div class="sd-notice sd-notice--warn sd-health" role="status"><p>Something needs attention. '
                f'<a href="/admin/health">What to do</a></p><ul>{rows}</ul></div>') if rows else ""

    @staticmethod
    def _csrf(token):
        return f'<input type="hidden" name="csrf" value="{e(token)}">'

    def _form_token(self, cookies):
        token = cookies.get(self.form_cookie) or secrets.token_urlsafe(32)
        return token, self._cookie(self.form_cookie, token, 3600)

    @staticmethod
    def _notice(text, kind="danger"):
        return f'<p class="sd-notice sd-notice--{kind}" role="alert">{e(text)}</p>' if text else ""

    @staticmethod
    def _field(name, label, kind="text", value="", help_text="", auto=""):
        auto = f' autocomplete="{auto}"' if auto else ""
        help_html = f'<span class="sd-help" id="{name}-help">{e(help_text)}</span>' if help_text else ""
        described = f' aria-describedby="{name}-help"' if help_text else ""
        return (f'<label class="sd-field"><span class="sd-label">{e(label)}</span>'
                f'<input class="sd-input" type="{kind}" name="{name}" value="{e(value)}" required{auto}{described}>'
                f'{help_html}</label>')

    def _wrong_host(self):
        if self.mode == "public":
            return "<p>This address is not the one the portal was set up for. Use the address you were given.</p>"
        return ("<p>The smpldoc portal only answers on this machine, at <code>http://localhost</code>. It was "
                "reached another way, so no sign-in is shown.</p><p>To use it from elsewhere, the operator sets "
                "<code>SMPLDOC_PORTAL=public</code> with an https address. See the self-hosting guide.</p>")

    # ---- anyone
    def _sign_in_page(self, status, cookies, error="", email=""):
        token, cookie = self._form_token(cookies)
        body = (f'<div class="sd-panel sd-narrow">{self._notice(error)}'
                f'<form method="post" action="/sign-in">{self._csrf(token)}'
                f'{self._field("email", "Email", "email", email, auto="username")}'
                f'{self._field("password", "Password", "password", auto="current-password")}'
                f'<button class="sd-button" type="submit">Sign in</button></form>'
                f'<p class="sd-help">Forgot your password? Ask an admin for a new code, then '
                f'<a href="/set-password">set a new password</a>.</p></div>')
        return self._page(status, "Sign in", body, headers=(cookie,))

    def _sign_in(self, req, form, cookies):
        if req.method != "POST":
            return self._sign_in_page(200, cookies)
        try:
            token, user = self.accounts.sign_in(form.get("email", ""), form.get("password", ""))
        except AccountError as err:
            self.log({"lane": "ui", "component": "ui.auth", "event": "portal.sign_in", "ok": False, "level": "warn", "code": "SD-UI-101"})
            return self._sign_in_page(400, cookies, str(err), form.get("email", ""))
        self.log({"lane": "ui", "component": "ui.auth", "event": "portal.sign_in", "ok": True, "user": user.id})
        return self._redirect("/", self._cookie(self.session_cookie, token, SESSION_SECONDS))

    def _setup(self, req, form, cookies):
        if self.accounts.has_admin() or not self.accounts.setup_pending():
            return self._page(404, "Not found", "<p>There is no page here.</p>")
        error = ""
        if req.method == "POST":
            if form.get("password") != form.get("confirm"):
                error = "The two passwords are different."
            else:
                try:
                    self.accounts.finish_setup(form.get("code", ""), form.get("email", ""), form.get("name", ""),
                                               form.get("password", ""))
                    token, user = self.accounts.sign_in(form.get("email", ""), form.get("password", ""))
                    self.log({"lane": "ui", "component": "ui.auth", "event": "portal.setup", "user": user.id})
                    return self._redirect("/admin", self._cookie(self.session_cookie, token, SESSION_SECONDS))
                except AccountError as err:
                    error = str(err)
        token, cookie = self._form_token(cookies)
        body = (f'<div class="sd-panel sd-narrow"><p>You are setting up the first admin. Use the code the '
                f'<code>setup</code> command printed on the machine.</p>{self._notice(error)}'
                f'<form method="post" action="/setup">{self._csrf(token)}'
                f'{self._field("code", "Setup code", value=form.get("code", ""), help_text="Like ABCD-EFGH-... Works once, for 30 minutes.", auto="one-time-code")}'
                f'{self._field("name", "Your name", value=form.get("name", ""), auto="name")}'
                f'{self._field("email", "Email", "email", form.get("email", ""), auto="username")}'
                f'{self._field("password", "Password", "password", help_text="At least 12 characters.", auto="new-password")}'
                f'{self._field("confirm", "Password again", "password", auto="new-password")}'
                f'<button class="sd-button" type="submit">Create admin</button></form></div>')
        return self._page(400 if error else 200, "First-time setup", body, headers=(cookie,))

    def _set_password(self, req, form, cookies):
        error = ""
        if req.method == "POST":
            if form.get("password") != form.get("confirm"):
                error = "The two passwords are different."
            else:
                try:
                    self.accounts.set_password_with_code(form.get("code", ""), form.get("password", ""))
                    return self._redirect("/sign-in")
                except AccountError as err:
                    error = str(err)
        token, cookie = self._form_token(cookies)
        body = (f'<div class="sd-panel sd-narrow"><p>Use the code an admin gave you.</p>{self._notice(error)}'
                f'<form method="post" action="/set-password">{self._csrf(token)}'
                f'{self._field("code", "Code", value=form.get("code", ""), auto="one-time-code")}'
                f'{self._field("password", "New password", "password", help_text="At least 12 characters.", auto="new-password")}'
                f'{self._field("confirm", "New password again", "password", auto="new-password")}'
                f'<button class="sd-button" type="submit">Set password</button></form></div>')
        return self._page(400 if error else 200, "Set your password", body, headers=(cookie,))

    # ---- jobs
    @staticmethod
    def _badge(status):
        return f'<span class="sd-badge sd-badge--{BADGE.get(status, "neutral")}">{e(status)}</span>'

    def _collect_bar(self, session):
        if self.collect is None:
            return ""
        last = self.collect.last()
        if self.collect.pending():
            said = "Collecting now. Reload in a few seconds to see new jobs."
        elif last is None:
            pace = self.collect.pace()
            said = ("Your relay sets how often mail is collected." if pace is None
                    else f"The relay collects mail about every {_every(pace)}.") + " Collect now asks it for mail sooner."
        elif last["ok"]:
            at = time.strftime("%H:%M:%S", time.localtime(last["at"]))
            left = "" if last["remaining"] is None else f' {last["remaining"]} collect-now left.'
            said = f"Collected at {at}.{left}"
        elif last["retry_after"] is not None:
            said = f'Collect now is used up for the moment. The next one is ready in {last["retry_after"]} seconds.'
        else:
            said = "The relay could not be reached. The container keeps trying on its own."
        return (f'<form method="post" action="/collect" class="sd-collect"><input type="hidden" name="csrf" value="{e(session.csrf)}">'
                f'<button class="sd-button" type="submit">Collect now</button><span class="sd-help" role="status">{e(said)}</span></form>')

    @staticmethod
    def _bytes(content_type, data, *headers):
        return Response(200, data, [("Content-Type", content_type), *headers])

    def _job(self, req, session, slug, job_id, form, rest=""):
        if not SLUG.match(slug) or not JOB_ID.match(job_id):
            return self._page(404, "Not found", "<p>There is no such job.</p>", session)
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            company = store.find_company_by_slug(slug)
            job = store.get_job(company.id, job_id) if company else None
            if job is None:
                return self._page(404, "Not found", "<p>There is no such job.</p>", session)
            folders = self._folders(store, company)
            named = store.list_named_values(company.id, (entries.FOLDER,)).get(job.id, {})
            if not self._open_to(session, folders, self._where(folders, job, named)):  # private: as if it were not there
                return self._page(404, "Not found", "<p>There is no such job.</p>", session)
            if rest:
                return self._doc_file(session, company, store.list_documents(company.id, job.id), rest, req.query)
            error = ""
            if req.method == "POST":
                if form.get("action") == "correct":
                    error = self._correct(session, store, company, job, form, folders)
                else:
                    error = self._move(store, company, job, form.get("action", ""), form.get("target", ""))
                back = form.get("back", "")
                if not error and re.fullmatch(r"/(?:\?[A-Za-z0-9=&%+._~-]*)?", back):
                    self.log({"lane": "ui", "component": "ui.jobs", "event": "portal.job_action", "user": session.user.id,
                              "action": form.get("action"), "trace": job.id, "company": company.id})
                    return self._redirect(back)
                if not error:
                    self.log({"lane": "ui", "component": "ui.jobs", "event": "portal.job_action", "user": session.user.id,
                              "action": form.get("action"), "trace": job.id, "company": company.id})
                    return self._redirect(f"/jobs/{slug}/{job_id}")
            docs = store.list_documents(company.id, job.id)
            values = store.list_field_values(company.id, job.id)
            events = store.list_events(company.id, job.id)
            targets = store.list_targets(company.id)
        finally:
            store.close()
        actions = allowed_actions(job.status)
        buttons = "".join(f'<button class="sd-button sd-button--secondary" type="submit" name="action" value="{a}">'
                          f'{ACTION_LABEL[a]}</button>' for a in actions if a not in ("forward", "send"))  # forward has its own form; send runs from a rule
        forward = ""
        if "forward" in actions and targets:
            options = "".join(f'<option value="{e(t.name)}">{e(t.name)} ({e(t.address)})</option>' for t in targets)
            forward = (f'<form method="post" class="sd-row">{self._csrf(session.csrf)}<input type="hidden" name="action" value="forward">'
                       f'<label class="sd-field"><span class="sd-label">Forward to</span><select class="sd-input" name="target">{options}</select></label>'
                       f'<button class="sd-button" type="submit">Forward</button></form>')
        conflict = ('<p class="sd-notice sd-notice--warn">Rules disagreed about this job, so it waits for a person.</p>'
                    if job.rule_conflict else "")
        error_html = self._notice(job.error, "warn") if job.error else ""
        if job.status == "held" and any(ev.step == "ingest" and ev.outcome == "held" for ev in events):
            error_html += self._notice("The sender could not be verified (no passing SPF or DKIM check), so this job waits for "
                                       "a person. Check that the message is genuine before you move it on.", "warn")
        read_by_ai = [ev for ev in events if ev.step == "ai-read"][-1:]
        if job.status == "held" and read_by_ai and read_by_ai[0].outcome == "held":
            error_html += self._notice("A document in this job went to your AI model because it could not be read well here. Check the "
                                       "values against the document before you move the job on. History says what was unclear.", "warn")
        base = f"/jobs/{e(slug)}/{e(job_id)}"
        busy = job.status in ("received", "extracting") or bool(job.forward_target or job.send_hook)
        vals = self._values_form(session, job, docs, values, folders, (), busy)
        files = [d for d in docs if d.kind != "body"] + [d for d in docs if d.kind == "body"]
        doc_list = "".join(self._document_panel(company, job, d, base) for d in files) or '<p class="sd-help">No documents.</p>'
        timeline = "".join(f'<li><span class="sd-mono">{e(ev.at[:19].replace("T", " "))}</span> {e(ev.step)} '
                           f'<span class="sd-help">{e(ev.outcome)}{" · " + e(ev.detail) if ev.detail else ""}</span></li>'
                           for ev in events) or '<li class="sd-help">No steps yet.</li>'
        body = (f'<p class="sd-meta">{self._badge(job.status)} <span>from {e(job.sender)}</span> '
                f'<span class="sd-mono">{e(job.created_at[:16].replace("T", " "))}</span> <span>mailbox {e(slug)}</span></p>'
                f'{self._notice(error)}{conflict}{error_html}'
                f'<div class="sd-desk"><section class="sd-panel sd-docs"><h2>Documents</h2>{doc_list}</section><div><section class="sd-panel"><h2>Next step</h2>'
                + (f'<form method="post" class="sd-row">{self._csrf(session.csrf)}{buttons}</form>' if buttons else "")
                + forward + ("" if actions else '<p class="sd-help">Nothing to do: this job is finished.</p>')
                + f'</section><section class="sd-panel"><h2>What was read</h2>{vals}</section>'
                f'<section class="sd-panel"><h2>History</h2><ol class="sd-timeline">{timeline}</ol></section></div></div>')
        return self._page(400 if error else 200, job.subject or "(no subject)", body, session, from_mail=True)

    @staticmethod
    def _move(store, company, job, action, target):
        if action not in ACTION_LABEL:
            return "Choose one of the buttons."
        try:
            to = next_status(job.status, action)
        except TransitionError as err:
            return f"{err}. Reload the page to see what is possible now."
        if action == "forward":
            if store.get_target(company.id, target) is None:
                return "Choose a forward target from the list."
            ok = store.move_job(company.id, job.id, [job.status], to, forward_target=target)
        else:
            ok = store.move_job(company.id, job.id, [job.status], to)
        return "" if ok else "Someone else changed this job just now. Reload the page."

    # ---- admin
    def _admin(self, req, session, path, form):
        if path == "/admin":
            return self._people(session)
        if path.startswith("/admin/people") and req.method == "POST":
            return self._people_post(session, path, form)
        if path == "/admin/targets":
            return self._targets(req, session, form)
        if path == "/admin/targets/delete" and req.method == "POST":
            return self._targets(req, session, form, delete=True)
        if path == "/admin/relay":
            return self._relay(session)
        if path == "/admin/health" and self.health is not None:
            if req.method == "POST" and self.sample is not None:
                self.sample.ask()  # a few seconds; the page then shows what came of it
                return self._redirect("/admin/health")
            return self._system_health(session)
        if path.split("/")[2] in ("folders", "types", "automations", "webhooks"):
            return self._desk_admin(req, session, path, form)
        if path.partition("/admin/workflows")[2] in ("", "/save", "/toggle", "/delete") and path.startswith("/admin/workflows"):
            return self._workflows(req, session, path, form)
        if path.startswith("/admin/plugins"):
            return self._plugins(req, session, path, form)
        return self._page(404, "Not found", "<p>There is no page here.</p>", session)

    def _admin_tabs(self, current):
        links = (("/admin", "People"), ("/admin/folders", "Folders"), ("/admin/types", "Types"), ("/admin/automations", "Automations"), ("/admin/workflows", "Workflows"),
                 ("/admin/targets", "Forward targets"), ("/admin/webhooks", "Webhooks"), ("/admin/plugins", "Plugins"),
                 ("/admin/relay", "Mail and relay"), *([("/admin/health", "System health")] if self.health is not None else []))
        return '<nav class="sd-tabs" aria-label="Admin">' + "".join(
            f'<a href="{h}"{" aria-current=\"page\"" if h == current else ""}>{t}</a>' for h, t in links) + "</nav>"

    def _people(self, session, notice="", status=200):
        rows = []
        for u in self.accounts.list_users():
            state = "disabled" if u.disabled else ("active" if u.has_password else "invited")
            toggle = "enable" if u.disabled else "disable"
            other = "member" if u.role == "admin" else "admin"
            rows.append(
                f'<tr><td data-label="Name">{e(u.name)}</td><td data-label="Email">{e(u.email)}</td><td data-label="Role">{e(u.role)}</td><td data-label="State">{e(state)}</td><td><div class="sd-actions">'
                f'<form method="post" action="/admin/people/{toggle}">{self._csrf(session.csrf)}<input type="hidden" name="email" value="{e(u.email)}">'
                f'<button class="sd-button sd-button--quiet" type="submit">{toggle.capitalize()}</button></form>'
                f'<form method="post" action="/admin/people/role">{self._csrf(session.csrf)}<input type="hidden" name="email" value="{e(u.email)}">'
                f'<input type="hidden" name="role" value="{other}"><button class="sd-button sd-button--quiet" type="submit">Make {other}</button></form>'
                f'<form method="post" action="/admin/people/code">{self._csrf(session.csrf)}<input type="hidden" name="email" value="{e(u.email)}">'
                f'<button class="sd-button sd-button--quiet" type="submit">New password code</button></form></div></td></tr>')
        roles = "".join(f'<option value="{r}">{r.capitalize()}</option>' for r in reversed(ROLES))
        body = (self._admin_tabs("/admin") + notice +
                '<div class="sd-panel sd-flush"><table class="sd-table sd-stack"><thead><tr><th>Name</th><th>Email</th><th>Role</th>'
                f'<th>State</th><th><span class="sd-visually-hidden">Actions</span></th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
                f'<section class="sd-panel"><h2>Invite someone</h2><p class="sd-help">Members work with jobs. Admins also '
                f'manage people, forward targets and the relay. You get a one-time code to give them.</p>'
                f'<form method="post" action="/admin/people" class="sd-row">{self._csrf(session.csrf)}'
                f'{self._field("name", "Name")}{self._field("email", "Email", "email")}'
                f'<label class="sd-field"><span class="sd-label">Role</span><select class="sd-input" name="role">{roles}</select></label>'
                f'<button class="sd-button" type="submit">Invite</button></form></section>')
        return self._page(status, "Admin", body, session, section="admin")

    def _code_notice(self, who, code):
        return (f'<div class="sd-notice sd-notice--accent" role="status"><p>Give this code to {e(who)}. It works once, '
                f'for 3 days, at <code>/set-password</code>. It is not shown again.</p>'
                f'<p class="sd-code">{e(code)}</p></div>')

    def _people_post(self, session, path, form):
        email = form.get("email", "")
        try:
            if path == "/admin/people":
                code = self.accounts.invite(email, form.get("name", ""), form.get("role", ""))
                self.log({"lane": "ui", "component": "ui.people", "event": "portal.invite", "by": session.user.id})
                return self._people(session, self._code_notice(email, code))
            if path == "/admin/people/code":
                return self._people(session, self._code_notice(email, self.accounts.reset_code(email)))
            if path == "/admin/people/disable":
                self.accounts.set_disabled(email, True)
            elif path == "/admin/people/enable":
                self.accounts.set_disabled(email, False)
            elif path == "/admin/people/role":
                self.accounts.set_role(email, form.get("role", ""))
            else:
                return self._page(404, "Not found", "<p>There is no page here.</p>", session)
        except AccountError as err:
            return self._people(session, self._notice(str(err)), 400)
        self.log({"lane": "ui", "component": "ui.people", "event": "portal.people", "by": session.user.id,
                  "change": path.rsplit("/", 1)[1]})
        return self._redirect("/admin")

    def _targets(self, req, session, form, delete=False):
        store = self.open_store(actor=f"portal:{session.user.id}")
        error = ""
        try:
            if req.method == "POST":
                company = store.find_company_by_slug(form.get("company", ""))
                if company is None:
                    error = "Choose a mailbox."
                elif delete:
                    store.delete_target(company.id, form.get("name", ""))
                    return self._redirect("/admin/targets")
                else:
                    try:
                        store.add_target(company.id, form.get("name", "").strip(), form.get("address", "").strip())
                        return self._redirect("/admin/targets")
                    except ValueError as err:
                        error = str(err)
            companies = store.list_companies()
            sections = []
            for c in companies:
                rows = "".join(
                    f'<tr><td data-label="Name">{e(t.name)}</td><td data-label="Address">{e(t.address)}</td><td><div class="sd-actions"><form method="post" action="/admin/targets/delete">'
                    f'{self._csrf(session.csrf)}<input type="hidden" name="company" value="{e(c.slug)}"><input type="hidden" name="name" value="{e(t.name)}">'
                    f'<button class="sd-button sd-button--quiet" type="submit">Delete</button></form></div></td></tr>'
                    for t in store.list_targets(c.id)) or '<tr><td colspan="3" class="sd-help">No targets yet.</td></tr>'
                sections.append(f'<section class="sd-panel sd-flush"><h2 class="sd-pad">Mailbox {e(c.slug)}</h2><table class="sd-table sd-stack">'
                                f'<thead><tr><th>Name</th><th>Address</th><th><span class="sd-visually-hidden">Actions</span></th></tr></thead>'
                                f'<tbody>{rows}</tbody></table></section>')
        finally:
            store.close()
        if companies:
            options = "".join(f'<option value="{e(c.slug)}">{e(c.slug)}</option>' for c in companies)
            add = (f'<section class="sd-panel"><h2>Add a target</h2><p class="sd-help">Jobs can be forwarded only to '
                   f'addresses named here.</p><form method="post" action="/admin/targets" class="sd-row">{self._csrf(session.csrf)}'
                   f'<label class="sd-field"><span class="sd-label">Mailbox</span><select class="sd-input" name="company">{options}</select></label>'
                   f'{self._field("name", "Name", help_text="Like accounts or legal.")}{self._field("address", "Email", "email")}'
                   f'<button class="sd-button" type="submit">Add</button></form></section>')
        else:
            add = '<div class="sd-empty"><p>No mailbox yet.</p><p class="sd-help">Link the container to a relay first.</p></div>'
        body = self._admin_tabs("/admin/targets") + self._notice(error) + "".join(sections) + add
        return self._page(400 if error else 200, "Forward targets", body, session, section="admin")

    def _relay(self, session):
        info = self.relay()
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            boxes = [c.slug for c in store.list_companies()]
        finally:
            store.close()
        source = info.get("source")
        if source == "relay":
            state = (self._badge_word("Linked", "accent") if info.get("linked") else self._badge_word("Not linked", "warn"))
            what = f'<p>{state} Mail comes from the relay at <code>{e(info.get("relay_host", ""))}</code>.</p>'
        elif source == "s3":
            what = '<p>Mail comes from your own bucket (Amazon SES). There is no relay to link.</p>'
        else:
            what = '<p>No mail source is set up yet.</p>'
        boxes_html = "".join(f"<li><code>{e(b)}</code></li>" for b in boxes) or '<li class="sd-help">None yet.</li>'
        body = (self._admin_tabs("/admin/relay") +
                f'<section class="sd-panel"><h2>Mail source</h2>{what}'
                f'<h3>Mailboxes</h3><ul class="sd-list">{boxes_html}</ul></section>'
                f'<section class="sd-panel"><h2>Link or re-link</h2><p>Linking is done on the machine, so a browser can '
                f'never take over where your mail goes. Run this, then type the code it shows on the relay\'s page:</p>'
                f'<pre class="sd-code" tabindex="0">docker compose run --rm smpldoc link</pre>'
                f'<p class="sd-help">Linking again cuts off the old link. Restart the container afterwards.</p></section>')
        return self._page(200, "Mail and relay", body, session, section="admin")

    # ---- system health (docs/OPERATIONS.md, "One answer")
    PART_STATE = {"down": ("Down", "danger"), "degraded": ("Needs repair", "warn"), "ok": ("Working", "accent"),
                  "unknown": ("Not used yet", "neutral"), "off": ("Not set up", "neutral")}
    HEALTH = {"working": ("accent", "Everything works. Nothing needs you."),
              "checking": ("accent", "No trouble seen. smpldoc is still trying a sample document of its own."),
              "needs repair": ("warn", "Something needs repair. What to do is below; mail and documents are kept.")}

    def _system_health(self, session):
        """One line on top, then a row for each part, the ones in trouble first."""
        parts = self.health.snapshot()
        answer = self.health.answer(parts)
        do = {r["part"]: r for r in answer["repair"]}
        kind, line = self.HEALTH[answer["state"]]
        rows = []
        for part, p in sorted(parts.items(), key=lambda kv: list(self.PART_STATE).index(kv[1]["status"])):
            last = p["last_problem"]
            when = f'{last["time"][:16].replace("T", " ")} UTC' if last else ""
            if part in do:
                note = f'{e(do[part]["what"])} <strong>{e(do[part]["do"])}</strong> <span class="sd-help">{e(p["code"] or "")}, {e(when)}</span>'
            else:
                note = f'<span class="sd-help">Last trouble: {e(last["code"] or "")}, {e(when)}</span>' if last else ""
            rows.append(f'<tr><td data-label="Part">{e(p["label"])}</td><td data-label="State">{self._badge_word(*self.PART_STATE[p["status"]])}</td>'
                        f'<td data-label="What to do">{f"<div>{note}</div>" if note else ""}</td></tr>')
        tried = self.sample.last if self.sample is not None else None
        said = f'Last tried {tried.strftime("%Y-%m-%d %H:%M")} UTC, and every 30 minutes.' if tried else "Not tried yet."
        button = (f'<form method="post" action="/admin/health" class="sd-row">{self._csrf(session.csrf)}'
                  f'<button class="sd-button sd-button--secondary" type="submit">Check now</button>'
                  f'<span class="sd-help">Sends a sample document through smpldoc. {said}</span></form>') if self.sample is not None else ""
        body = (self._admin_tabs("/admin/health") + f'<p class="sd-notice sd-notice--{kind}" role="status">{e(line)}</p>{button}'
                '<section class="sd-panel sd-flush"><table class="sd-table sd-table--tight sd-stack"><thead><tr><th>Part</th><th>State</th>'
                f'<th>What to do</th></tr></thead><tbody>{"".join(rows)}</tbody></table></section>')
        return self._page(200, "System health", body, session, section="admin", notice=False)

    # ---- plugins (docs/PLUGINS.md)
    PLUGIN_BADGE = {"loaded": ("Loaded", "accent"), "broken": ("Broken", "danger"), "refused": ("Refused", "warn")}

    def _plugins(self, req, session, path, form):
        store = self.open_store(actor=f"portal:{session.user.id}")
        try:
            return self._plugins_in(req, session, path, form, store)
        finally:
            store.close()

    def _plugins_in(self, req, session, path, form, store):
        not_found = self._page(404, "Not found", "<p>There is no such plugin or mailbox.</p>", session, section="admin")
        if path == "/admin/plugins/export" and req.method in ("GET", "HEAD"):
            company = store.find_company_by_slug(parse_qs(req.query).get("company", [""])[0])
            if company is None:
                return not_found
            body = (export(store.list_plugins(company.id)) + "\n").encode()
            return Response(200, body, [("Content-Type", "application/json"),
                                        ("Content-Disposition", f'attachment; filename="smpldoc-plugins-{company.slug}.json"')])
        if req.method != "POST":
            if path != "/admin/plugins":
                return not_found
            return self._plugins_page(session, store)
        company = store.find_company_by_slug(form.get("company", ""))
        if company is None:
            return self._plugins_page(session, store, error="Choose a mailbox.")
        who = {"by": session.user.id, "company": company.id}
        if path in ("/admin/plugins/delete", "/admin/plugins/test"):
            plugin = store.get_plugin(company.id, form.get("name", ""))
            if plugin is None:
                return not_found
            if path.endswith("/delete"):
                store.delete_plugin(company.id, plugin.name)
                self.log({"lane": "ui", "component": "ui.portal", **who, "event": "portal.plugin_deleted", "plugin": plugin.name})
                return self._redirect("/admin/plugins")
            if self.plugin_test is None:
                return self._plugins_page(session, store, notice=self._notice("Tests run only in the running container."))
            ok, why = self.plugin_test(plugin)
            text = f"{plugin.name}: " + (f"Works: {why}" if ok else f"Not working: {why}")
            return self._plugins_page(session, store, notice=self._notice(text, "accent" if ok else "danger"))
        try:
            if path == "/admin/plugins":
                kind, name = form.get("kind", ""), form.get("name", "").strip()
                on = [a for a in (MODULES[kind].actions if kind in MODULES else ()) if form.get(f"action-{a}")]
                settings = {k[2:]: v.strip() for k, v in form.items() if k.startswith("s-") and v.strip()
                            and ("." not in k or k[2:].split(".", 1)[0] in on)}  # a switched-off action's fields are left out
                settings["actions"] = ",".join(on)
                off = next((k[2:] for k, v in form.items() if k.startswith("s-") and "." in k and kind in MODULES
                            and self._typed_for_an_action_off(MODULES[kind], k[2:], v.strip(), on)), None)
                if off:
                    action, field = off.split(".", 1)
                    return self._plugins_page(session, store, values=form, error=(
                        f"{field} is filled in under {action.capitalize()}, which is off. Switch {action.capitalize()} on, or clear {field}."))
                try:
                    store.add_plugin(company.id, name, kind, settings)
                except (PluginError, ValueError) as err:
                    return self._plugins_page(session, store, error=str(err), values=form)
                self.log({"lane": "ui", "component": "ui.portal", **who, "event": "portal.plugin_added", "plugin": name, "kind": kind})
                return self._redirect("/admin/plugins")
            if path == "/admin/plugins/import":
                try:
                    plugins = parse_import(form.get("file", ""))
                except PluginError as err:
                    return self._plugins_page(session, store, error=f"Nothing added: {err}")
                taken = [n for n, _k, _s in plugins if store.get_plugin(company.id, n)]
                if taken:
                    return self._plugins_page(session, store, error=f"Nothing added: a plugin named {taken[0]!r} already exists.")
                for n, k, settings in plugins:
                    store.add_plugin(company.id, n, k, settings)
                self.log({"lane": "ui", "component": "ui.portal", **who, "event": "portal.plugins_imported", "count": len(plugins)})
                return self._redirect("/admin/plugins")
        except FeatureLevelTooLow as err:
            if store.feature_level() >= 2:  # turned on, but this setup needs a higher level
                return self._plugins_page(session, store, error=str(err), values=form)
            return self._plugins_page(session, store, error="Plugins are not turned on yet. See below.")
        return not_found

    @staticmethod
    def _typed_for_an_action_off(module, setting, value, on):
        """Whether the form holds something typed or picked for an action that is not switched on."""
        action, field = setting.split(".", 1)
        a = module.actions.get(action)
        return a is not None and action not in on and field in a.properties and value not in ("", a.defaults.get(field, ""))

    def _plugin_actions(self, plugin, states):
        """Each action switched on, where it looks and its state; or why the whole setup is refused."""
        try:
            settings = vet_plugin(plugin.name, plugin.kind, plugin.settings)
        except PluginError as err:
            return self._badge_word("Refused", "warn") + f' <span class="sd-help">{e(err)}</span>'
        if f"{plugin.company_id}/{plugin.name}" in states:  # refused for something only the running container sees
            return self._badge_word("Refused", "warn") + ' <span class="sd-help">Press Test for the reason.</span>'
        checked = type(plugin)(plugin.company_id, plugin.name, plugin.kind, settings)
        lines = []
        for action in actions_on(checked):
            st = states.get(f"{plugin.company_id}/{plugin.name}/{action}")
            if not st or st.get("state") not in self.PLUGIN_BADGE:
                badge = self._badge_word("Not run yet", "neutral")
            else:
                word, kind = self.PLUGIN_BADGE[st["state"]]
                code = f" ({e(st['code'])})" if st.get("code") else ""
                badge = self._badge_word(word, kind) + f' <span class="sd-help">since {e(st.get("since") or "")}{code}</span>' + (
                    f' <span class="sd-help">{e(st["note"])}</span>' if st.get("note") else "")
            lines.append(f'<span class="sd-plugin-action"><strong>{e(action)}</strong> '
                         f'{self._plugin_where(action, action_settings(settings, action))} {badge}</span>')
        return "".join(lines)

    @staticmethod
    def _plugin_where(action, s):
        if action == "watch":
            return f'<code>s3://{e(s["bucket"])}/{e(s["folder"])}</code>' + (
                f' <span class="sd-help">files matching <code>{e(s["match"])}</code></span>' if s["match"] else "")
        if action == "put":
            return f'<code>s3://{e(s["bucket"])}/{e(s["path"])}</code>' + "".join(
                f' <span class="sd-help">{text}</span>' for text in (
                    f'files matching <code>{e(s["files"])}</code>' if s["files"] else "",
                    "with values.json" if s["values"] == "json" else "") if text)
        if action in ("read", "compare"):
            when = {"failed": "when reading failed", "unsure": "when reading failed or is unsure"}[s["when"]] if action == "read" \
                else f"{s['how-often']}, about 1 job in {LEVELS[s['how-often']]}"
            return f'<code>{e(s["model"])}</code> <span class="sd-help">{when}, {e(s["privacy"])}</span>'
        return ""

    def _plugin_field(self, kind, name, prop, default, required, values):
        value = values.get(f"s-{name}", "") if values.get("kind") == kind else ""
        label = name.split(".", 1)[-1].replace("-", " ").capitalize() + ("" if required else " (optional)")
        hint = prop.get("description", "").rstrip(".") + "." + (f" Default: {default}." if default else "")
        help_id = f"{kind}-{name.replace('.', '-')}-help"
        if "enum" in prop:
            chosen = value or default or prop["enum"][0]
            opts = "".join(f'<option value="{e(v)}"{" selected" if v == chosen else ""}>{e(v)}</option>' for v in prop["enum"])
            return (f'<label class="sd-field"><span class="sd-label">{e(label)}</span><select class="sd-input" '
                    f'name="s-{e(name)}" aria-describedby="{e(help_id)}">{opts}</select>'
                    f'<span class="sd-help" id="{e(help_id)}">{e(hint)}</span></label>')
        req = " required" if required else ""
        return (f'<label class="sd-field"><span class="sd-label">{e(label)}</span><input class="sd-input" type="text" '
                f'name="s-{e(name)}" value="{e(value)}"{req} aria-describedby="{e(help_id)}">'
                f'<span class="sd-help" id="{e(help_id)}">{e(hint)}</span></label>')

    def _plugin_form(self, session, kind, options, values):
        """One form per module: the shared settings once, then a switch per action with that action's own settings."""
        m = MODULES[kind]
        mine = values.get("kind") == kind
        shared = "".join(self._plugin_field(kind, name, prop, m.defaults.get(name), name in m.required, values)
                         for name, prop in m.properties.items())
        groups = []
        for a in m.actions.values():
            checked = " checked" if mine and values.get(f"action-{a.name}") else ""
            fields = "".join(self._plugin_field(kind, f"{a.name}.{name}", prop, a.defaults.get(name), False, values)
                             for name, prop in a.properties.items())
            groups.append(f'<fieldset class="sd-action-group"><legend><label class="sd-switch"><input type="checkbox" '
                          f'name="action-{e(a.name)}" value="on"{checked}> <span>{e(a.name.capitalize())}</span></label></legend>'
                          f'<p class="sd-help">{e(a.label)}.</p><div class="sd-row">{fields}</div></fieldset>')
        name_value = values.get("name", "") if mine else ""
        return (f'<section class="sd-panel"><h2>Add: {e(kind)}</h2><p class="sd-help">{e(m.label)}. Switch on the actions '
                f'you want. Keys are never typed here: name a file that holds them.</p>'
                f'<form method="post" action="/admin/plugins">{self._csrf(session.csrf)}'
                f'<input type="hidden" name="kind" value="{e(kind)}"><div class="sd-row">'
                f'<label class="sd-field"><span class="sd-label">Mailbox</span><select class="sd-input" name="company">{options}</select></label>'
                f'<label class="sd-field"><span class="sd-label">Name</span><input class="sd-input" type="text" name="name" '
                f'value="{e(name_value)}" required aria-describedby="{e(kind)}-name-help"><span class="sd-help" id="{e(kind)}-name-help">'
                f'Like scans or archive. Rules see it as the sender of what it brings in, and a send move names it.</span></label>'
                f'{shared}</div>{"".join(groups)}<button class="sd-button" type="submit">Add</button></form></section>')

    def _plugins_page(self, session, store, error="", notice="", values=None):
        companies, states = store.list_companies(), self.plugin_states() or {}
        on = store.feature_level() >= 2
        sections = []
        for c in companies:
            rows = "".join(
                f'<tr><td data-label="Name">{e(p.name)}</td><td data-label="Module">{e(p.kind)}</td>'
                f'<td data-label="Actions"><span>{self._plugin_actions(p, states)}</span></td>'
                f'<td><div class="sd-actions">'
                + "".join(f'<form method="post" action="/admin/plugins/{act}">{self._csrf(session.csrf)}'
                          f'<input type="hidden" name="company" value="{e(c.slug)}"><input type="hidden" name="name" value="{e(p.name)}">'
                          f'<button class="sd-button sd-button--quiet" type="submit">{label}</button></form>'
                          for act, label in (("test", "Test"), ("delete", "Delete")))
                + '</div></td></tr>' for p in store.list_plugins(c.id)) or '<tr><td colspan="4" class="sd-help">No plugins yet.</td></tr>'
            export_link = f' <a class="sd-help" href="/admin/plugins/export?company={quote(c.slug)}">Export as a file</a>' if on else ""
            sections.append(f'<section class="sd-panel sd-flush"><h2 class="sd-pad">Mailbox {e(c.slug)}{export_link}</h2>'
                            f'<table class="sd-table sd-stack"><thead><tr><th>Name</th><th>Module</th><th>Actions</th>'
                            f'<th><span class="sd-visually-hidden">Actions</span></th></tr></thead><tbody>{rows}</tbody></table></section>')
        intro = ('<p class="sd-help">A plugin is a setup of something the container already knows how to do: a module, such '
                 'as a bucket, with the actions you switch on. Each action runs on its own: if it breaks, it is paused and '
                 'shown here, and everything else carries on.</p>')
        if not companies:
            add = '<div class="sd-empty"><p>No mailbox yet.</p><p class="sd-help">Link the container to a relay first.</p></div>'
        elif not on:
            add = ('<section class="sd-panel"><h2>Turn plugins on</h2><p>Plugins need the data folder at feature level 2. '
                   'This is done on the machine, after a backup, because versions before plugins no longer start on it '
                   'afterwards:</p><pre class="sd-code" tabindex="0">docker compose run --rm smpldoc feature-level raise</pre></section>')
        else:
            options = "".join(f'<option value="{e(c.slug)}"{" selected" if (values or {}).get("company") == c.slug else ""}>'
                              f'{e(c.slug)}</option>' for c in companies)
            add = "".join(self._plugin_form(session, kind, options, values or {}) for kind in MODULES) + (
                f'<section class="sd-panel"><h2>Import from a file</h2><p class="sd-help">Paste a file that Export made '
                f'(up to 16 KB). Every plugin in it is checked first; one mistake adds none.</p>'
                f'<form method="post" action="/admin/plugins/import">{self._csrf(session.csrf)}'
                f'<label class="sd-field"><span class="sd-label">Mailbox</span><select class="sd-input" name="company">{options}</select></label>'
                f'<label class="sd-field"><span class="sd-label">File</span><textarea class="sd-input sd-textarea" name="file" rows="8" '
                f'required></textarea></label><button class="sd-button" type="submit">Import</button></form></section>')
        body = self._admin_tabs("/admin/plugins") + self._notice(error) + notice + intro + "".join(sections) + add
        return self._page(400 if error else 200, "Plugins", body, session, section="admin")

    @staticmethod
    def _badge_word(word, kind):
        return f'<span class="sd-badge sd-badge--{kind}">{e(word)}</span>'

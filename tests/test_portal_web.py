"""The portal's pages, with a fake browser: first run, sign-in, roles, jobs and the safety rules in
docs/decisions/0003-portal-access.md."""
import re
import tempfile
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

from smpldoc.config import load
from smpldoc.main import _open
from smpldoc.portal import web
from smpldoc.portal.accounts import Accounts
from smpldoc.portal.web import Portal, Request

PASSWORD = "correct horse battery"


class Browser:
    def __init__(self, portal, host="localhost:8080", origin=None):
        self.portal, self.host, self.cookies = portal, host, {}
        self.origin = origin if origin is not None else f"http://{host}"

    def _send(self, method, path, body=b"", headers=None):
        path, _, query = path.partition("?")
        h = {"host": self.host}
        if self.cookies:
            h["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        h.update(headers or {})
        resp = self.portal.handle(Request(method, path, query, h, body))
        for name, value in resp.headers:
            if name.lower() == "set-cookie":
                c = SimpleCookie()
                c.load(value)
                for k, m in c.items():
                    if m["max-age"] == "0":
                        self.cookies.pop(k, None)
                    else:
                        self.cookies[k] = m.value
        resp.text = resp.body.decode("utf-8", "replace")
        return resp

    def get(self, path):
        return self._send("GET", path)

    def post(self, path, fields, csrf=True, origin=True):
        fields = dict(fields)
        if csrf and "csrf" not in fields:
            fields["csrf"] = self.last_csrf
        headers = {"content-type": "application/x-www-form-urlencoded"}
        if origin:
            headers["origin"] = self.origin
        return self._send("POST", path, urlencode(fields).encode(), headers)

    def form(self, path):
        resp = self.get(path)
        m = re.search(r'name="csrf" value="([^"]+)"', resp.text)
        self.last_csrf = m.group(1) if m else ""
        return resp


def header(resp, name):
    return [v for k, v in resp.headers if k.lower() == name.lower()]


class PortalTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.config = load({"SMPLDOC_DATA_DIR": self.data}, need_relay=False)
        self.accounts = Accounts(f"{self.data}/accounts.db", cost=2**10)
        self.addCleanup(self.accounts.close)
        self.portal = self.make()
        store = _open(self.config)
        self.acme = store.add_company("acme", "Acme")
        self.job, _ = store.create_job(self.acme.id, "s1", "sender@example.com", "<script>alert(1)</script> Invoice 42",
                                       "raw/1", "held", [])
        store.add_target(self.acme.id, "accounts", "ap@example.com")
        store.close()

    def make(self, mode="local", public_url=None):
        return Portal(self.accounts, lambda actor="portal": _open(self.config, actor=actor), mode=mode, public_url=public_url,
                      relay=lambda: {"source": "relay", "linked": True, "relay_host": "relay.example.com"})

    def admin(self, host="localhost:8080"):
        code = self.accounts.new_setup_code()
        b = Browser(self.portal, host)
        b.form("/setup")
        r = b.post("/setup", {"code": code, "email": "ada@example.com", "name": "Ada", "password": PASSWORD, "confirm": PASSWORD})
        self.assertEqual(r.status, 303, r.text)
        return b

    def member(self):
        code = self.accounts.invite("bo@example.com", "Bo", "member")
        self.accounts.set_password_with_code(code, PASSWORD)
        b = Browser(self.portal)
        b.form("/sign-in")
        self.assertEqual(b.post("/sign-in", {"email": "bo@example.com", "password": PASSWORD}).status, 303)
        return b

    # ---- the default is local only
    def test_local_mode_shows_no_form_to_a_browser_that_came_by_ip_or_domain(self):
        for host in ("203.0.113.7:8080", "smpldoc.example.com", "localhost.evil.test"):
            for path in ("/", "/sign-in", "/setup", "/admin"):
                r = Browser(self.portal, host).get(path)
                self.assertEqual(r.status, 403, (host, path))
                self.assertNotIn("<form", r.text)
                self.assertIn("only answers on this machine", r.text)

    def test_local_mode_answers_localhost_and_loopback_addresses(self):
        for host in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080", "localhost"):
            self.assertEqual(Browser(self.portal, host).get("/sign-in").status, 200, host)

    # ---- first run
    def test_setup_page_is_hidden_until_a_code_waits_and_after_it_is_used(self):
        b = Browser(self.portal)
        self.assertEqual(b.get("/setup").status, 404)
        self.accounts.new_setup_code()
        self.assertEqual(b.get("/setup").status, 200)
        self.accounts.close()
        self.accounts = Accounts(f"{self.data}/accounts.db", cost=2**10)
        self.portal = self.make()
        b = self.admin()
        self.assertEqual(b.get("/setup").status, 404)

    def test_setup_with_a_wrong_code_explains_and_creates_nothing(self):
        self.accounts.new_setup_code()
        b = Browser(self.portal)
        b.form("/setup")
        r = b.post("/setup", {"code": "AAAA-AAAA-AAAA-AAAA-AAAA-AAAA", "email": "e@example.com", "name": "E",
                              "password": PASSWORD, "confirm": PASSWORD})
        self.assertEqual(r.status, 400)
        self.assertIn("setup code is not right", r.text)
        self.assertFalse(self.accounts.has_admin())

    def test_setup_signs_the_admin_in(self):
        b = self.admin()
        r = b.get("/admin")
        self.assertEqual(r.status, 200)
        self.assertIn("ada@example.com", r.text)

    # ---- sign-in
    def test_signed_out_pages_answer_401_with_the_sign_in_form(self):
        self.admin()
        for path in ("/", f"/jobs/acme/{self.job.id}", "/admin", "/admin/targets"):
            r = Browser(self.portal).get(path)
            self.assertEqual(r.status, 401, path)
            self.assertIn('action="/sign-in"', r.text)
            self.assertNotIn("Invoice 42", r.text)

    def test_a_wrong_password_says_the_same_as_an_unknown_email(self):
        self.admin()
        b = Browser(self.portal)
        b.form("/sign-in")
        r1 = b.post("/sign-in", {"email": "ada@example.com", "password": "wrong password here"})
        b.form("/sign-in")
        r2 = b.post("/sign-in", {"email": "who@example.com", "password": "wrong password here"})
        self.assertEqual((r1.status, r2.status), (400, 400))
        strip = lambda t: re.sub(r'value="[^"]*"', "", t)
        self.assertEqual(strip(r1.text), strip(r2.text))

    def test_the_log_says_whether_a_sign_in_worked_and_never_who_tried(self):
        self.admin()
        lines = []
        self.portal.log = lines.append
        for password, ok in (("wrong password here", False), (PASSWORD, True)):
            b = Browser(self.portal)
            b.form("/sign-in")
            b.post("/sign-in", {"email": "ada@example.com", "password": password})
            self.assertEqual([line["ok"] for line in lines if line["event"] == "portal.sign_in"], [ok])
            self.assertNotIn("ada@example.com", str(lines))
            self.assertNotIn(password, str(lines))
            lines.clear()

    def test_sign_out_ends_the_session(self):
        b = self.admin()
        b.form("/")
        self.assertEqual(b.post("/sign-out", {}).status, 303)
        self.assertEqual(b.get("/").status, 401)

    def test_session_cookie_is_http_only_and_same_site_strict(self):
        self.accounts.new_setup_code()
        b = Browser(self.portal)
        b.form("/setup")
        code = self.accounts.new_setup_code()
        r = b.post("/setup", {"code": code, "email": "ada@example.com", "name": "Ada", "password": PASSWORD, "confirm": PASSWORD})
        cookie = [c for c in header(r, "set-cookie") if c.startswith("smpldoc=")][0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)

    # ---- forms are protected
    def test_a_post_without_the_form_token_or_from_another_origin_is_refused(self):
        b = self.admin()
        b.form(f"/jobs/acme/{self.job.id}")
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "review"}, csrf=False).status, 403)
        b.origin = "https://evil.example"
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "review"}).status, 403)
        self.assertEqual(_open(self.config).get_job(self.acme.id, self.job.id).status, "held")

    # ---- roles
    def test_members_work_with_jobs_but_cannot_open_admin_pages(self):
        b = self.member()
        self.assertEqual(b.get("/").status, 200)
        for path in ("/admin", "/admin/targets", "/admin/relay"):
            self.assertEqual(b.get(path).status, 403, path)
        b.form("/")
        self.assertEqual(b.post("/admin/people", {"email": "x@example.com", "name": "X", "role": "admin"}).status, 403)
        self.assertIsNone(self.accounts.get_user("x@example.com"))

    def test_the_menu_shows_admin_only_to_admins(self):
        self.assertNotIn('href="/admin"', self.member().get("/").text)
        self.assertIn('href="/admin"', self.admin().get("/").text)

    def test_admins_see_which_part_is_not_working_and_members_do_not(self):
        from smpldoc.health import Health
        health = Health(off=("ui.portal",))
        self.portal.health = health
        admin, member = self.admin(), self.member()
        self.assertNotIn("sd-health", admin.get("/").text, "nothing to say while every part works")
        health.observe({"lane": "engine", "component": "engine.deliver", "event": "breaker.open", "level": "warn",
                        "code": "SD-SEND-104"})
        page = admin.get("/").text
        self.assertIn('class="sd-notice sd-notice--warn sd-health"', page)
        self.assertIn("Forwarding", page)
        self.assertIn("SD-SEND-104", page)
        self.assertIn("paused", page)
        self.assertNotIn("sd-health", member.get("/").text)

    def test_system_health_says_what_to_do_and_checks_when_asked(self):
        from datetime import datetime, timezone
        from smpldoc.health import Health

        class Sample:
            last, asked = None, 0

            def ask(self):
                self.asked, self.last = self.asked + 1, datetime(2026, 12, 28, 9, 30, tzinfo=timezone.utc)

        health, sample = Health(off=("engine.deliver",)), Sample()
        admin = self.admin()
        self.assertEqual(admin.get("/admin/health").status, 404, "nothing to show without a running engine")
        self.portal.health, self.portal.sample = health, sample
        page = admin.form("/admin/health").text
        self.assertIn("Everything works", page)
        self.assertIn("Not tried yet", page)
        self.assertIn("Not set up", page)
        self.assertEqual(admin.post("/admin/health", {}).status, 303)
        self.assertEqual(sample.asked, 1)
        self.assertIn("2026-12-28 09:30 UTC", admin.get("/admin/health").text)
        health.observe({"component": "ui.portal", "event": "portal.error", "level": "error", "code": "SD-UI-201"})
        health.observe({"component": "engine.storage", "event": "storage.down", "level": "error", "code": "SD-STORE-106"})
        page = admin.get("/admin/health").text
        self.assertIn("Something needs repair", page)
        self.assertIn("Free disk space", page)
        self.assertLess(page.index(">Storage<"), page.index(">The portal<"), "what is down comes first")
        self.assertLess(page.index(">The portal<"), page.index(">Collecting mail<"))
        self.assertNotIn("sd-health", page, "the page says it once")
        self.assertIn('href="/admin/health"', admin.get("/").text)
        member = self.member()
        member.form("/")
        self.assertEqual((member.get("/admin/health").status, member.post("/admin/health", {}).status), (403, 403))
        self.assertEqual(sample.asked, 1)

    def test_the_foot_of_a_page_names_the_version_and_its_notes_to_people_who_signed_in(self):
        from smpldoc import __version__
        page = self.member().get("/").text
        self.assertIn(f"smpldoc-ce {__version__}", page)
        self.assertIn('<a href="https://smpldoc.com/whats-new/">What\'s new</a>', page)
        self.assertNotIn(__version__, Browser(self.portal).get("/sign-in").text)

    def test_an_admin_invites_a_person_who_sets_their_own_password(self):
        b = self.admin()
        b.form("/admin")
        r = b.post("/admin/people", {"email": "cy@example.com", "name": "Cy", "role": "member"})
        self.assertEqual(r.status, 200)
        code = re.search(r"[A-Z2-7]{4}(?:-[A-Z2-7]{4}){5}", r.text).group(0)
        cy = Browser(self.portal)
        cy.form("/set-password")
        self.assertEqual(cy.post("/set-password", {"code": code, "password": PASSWORD, "confirm": PASSWORD}).status, 303)
        cy.form("/sign-in")
        self.assertEqual(cy.post("/sign-in", {"email": "cy@example.com", "password": PASSWORD}).status, 303)

    def test_an_admin_disables_a_person(self):
        member = self.member()
        b = self.admin()
        b.form("/admin")
        b.post("/admin/people/disable", {"email": "bo@example.com"})
        self.assertEqual(member.get("/").status, 401)

    def test_an_admin_adds_and_deletes_forward_targets(self):
        b = self.admin()
        b.form("/admin/targets")
        self.assertEqual(b.post("/admin/targets", {"company": "acme", "name": "legal", "address": "legal@example.com"}).status, 303)
        self.assertIn("legal@example.com", b.get("/admin/targets").text)
        b.form("/admin/targets")
        b.post("/admin/targets/delete", {"company": "acme", "name": "legal"})
        self.assertNotIn("legal@example.com", b.get("/admin/targets").text)

    def test_the_relay_page_shows_the_link_state(self):
        r = self.admin().get("/admin/relay")
        self.assertEqual(r.status, 200)
        self.assertIn("relay.example.com", r.text)
        self.assertIn("Linked", r.text)

    # ---- jobs
    def test_jobs_list_escapes_mail_text(self):
        r = self.member().get("/")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; Invoice 42", r.text)
        self.assertNotIn("<script>", r.text)

    def test_search_finds_jobs_and_keeps_the_words_in_the_box(self):
        b = self.member()
        r = b.get("/?q=invoice+42")
        self.assertIn(f"/jobs/acme/{self.job.id}", r.text)
        self.assertRegex(r.text, r'<input id="q" class="sd-input" name="q" type="search" value="invoice 42"')
        self.assertIn("1 job matches", r.text)
        r = b.get("/?q=nothing-like-this")
        self.assertNotIn(f"/jobs/acme/{self.job.id}", r.text)
        self.assertIn("No jobs match", r.text)

    def test_search_words_are_escaped_and_kept_by_the_status_tabs(self):
        r = self.member().get("/?q=%22%3E%3Cb%3Ex&status=held")
        self.assertIn('value="&quot;&gt;&lt;b&gt;x"', r.text)
        self.assertNotIn("<b>x", r.text)
        self.assertIn('href="/?status=ready&amp;q=%22%3E%3Cb%3Ex"', r.text)
        self.assertIn('href="/?q=%22%3E%3Cb%3Ex"', r.text)  # "All" keeps the words too

    def test_search_and_status_combine(self):
        b = self.member()
        self.assertIn(f"/jobs/acme/{self.job.id}", b.get("/?q=invoice&status=held").text)
        self.assertNotIn(f"/jobs/acme/{self.job.id}", b.get("/?q=invoice&status=ready").text)

    def test_every_command_box_scrolls_by_keyboard(self):
        source = Path(web.__file__).read_text(encoding="utf-8")
        boxes = re.findall(r"<pre[^>]*>", source)
        self.assertTrue(boxes)
        self.assertEqual(set(boxes), {'<pre class="sd-code" tabindex="0">'})

    def test_a_job_with_no_values_says_so_in_a_sentence_not_an_empty_list(self):
        text = self.member().get(f"/jobs/acme/{self.job.id}").text
        self.assertIn('<p class="sd-help">No values read.</p>', text)
        self.assertNotIn("<dl", text)  # a screen reader announces a <dl> as names with values

    def test_a_job_read_by_an_ai_model_says_so_while_it_waits(self):
        b, page = self.member(), f"/jobs/acme/{self.job.id}"
        store = _open(self.config)
        store.add_event(self.acme.id, self.job.id, "ai-read", "held", 1, "read total; unclear: customer (cut-short)")
        store.close()
        text = b.get(page).text
        self.assertIn("went to your AI model", text)
        self.assertIn("unclear: customer (cut-short)", text)

    def test_a_job_held_for_its_sender_says_so(self):
        b = self.member()
        page = f"/jobs/acme/{self.job.id}"
        self.assertNotIn("could not be verified", b.get(page).text)  # held for another reason
        store = _open(self.config)
        store.add_event(self.acme.id, self.job.id, "ingest", "held")
        store.close()
        self.assertIn("The sender could not be verified", b.get(page).text)
        b.form(page)
        b.post(page, {"action": "review"})
        self.assertNotIn("could not be verified", b.get(page).text)

    def test_a_member_moves_a_job_with_the_allowed_actions(self):
        b = self.member()
        r = b.form(f"/jobs/acme/{self.job.id}")
        self.assertIn('value="review"', r.text)
        self.assertNotIn('value="reopen"', r.text)  # not allowed for a held job
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "review"}).status, 303)
        self.assertEqual(_open(self.config).get_job(self.acme.id, self.job.id).status, "ready")
        b.form(f"/jobs/acme/{self.job.id}")
        r = b.post(f"/jobs/acme/{self.job.id}", {"action": "reopen"})
        self.assertEqual(r.status, 400)
        self.assertIn("cannot reopen", r.text)

    def test_forward_needs_a_known_target(self):
        b = self.member()
        b.form(f"/jobs/acme/{self.job.id}")
        b.post(f"/jobs/acme/{self.job.id}", {"action": "review"})
        b.form(f"/jobs/acme/{self.job.id}")
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "forward", "target": "nobody"}).status, 400)
        b.form(f"/jobs/acme/{self.job.id}")
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "forward", "target": "accounts"}).status, 303)
        self.assertEqual(_open(self.config).get_job(self.acme.id, self.job.id).forward_target, "accounts")

    def test_unknown_jobs_and_companies_are_404(self):
        b = self.member()
        self.assertEqual(b.get("/jobs/acme/nope").status, 404)
        self.assertEqual(b.get(f"/jobs/globex/{self.job.id}").status, 404)

    # ---- every response is locked down
    def test_security_headers_on_every_page(self):
        b = self.admin()
        for path in ("/", "/sign-in", "/admin", "/nope", "/static/portal.css"):
            r = b.get(path)
            csp = header(r, "content-security-policy")[0]
            self.assertIn("default-src 'none'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertIn("form-action 'self'", csp)
            self.assertEqual(header(r, "x-frame-options"), ["DENY"])
            self.assertEqual(header(r, "x-content-type-options"), ["nosniff"])
            self.assertEqual(header(r, "cache-control"), ["no-store"])
            # no-referrer makes Chrome send "Origin: null" on form posts, which the origin check refuses.
            self.assertEqual(header(r, "referrer-policy"), ["same-origin"])

    def test_an_origin_of_null_is_refused(self):
        b = self.admin()
        b.form(f"/jobs/acme/{self.job.id}")
        b.origin = "null"
        self.assertEqual(b.post(f"/jobs/acme/{self.job.id}", {"action": "review"}).status, 403)

    def test_pages_load_nothing_from_anywhere_else(self):
        b = self.admin()
        css = b.get("/static/portal.css")
        self.assertEqual(header(css, "content-type"), ["text/css; charset=utf-8"])
        for r in (css, b.get("/"), b.get("/admin")):
            page = r.text.replace('<a href="https://smpldoc.com/whats-new/">', "")  # a link to follow, which loads nothing
            self.assertNotRegex(page, r"(?i)(src|href)=\"https?://|@import|url\(\s*['\"]?https?:")
            self.assertNotIn("<script", r.text)

    # ---- brand
    def test_the_icon_is_served_from_the_portal_itself(self):
        b = Browser(self.portal)
        icon = b.get("/static/icon.svg")
        self.assertEqual(icon.status, 200)
        self.assertEqual(header(icon, "content-type"), ["image/svg+xml"])
        self.assertIn("#1d6b58", icon.text)
        # Drawn, not typed: no font, no script, nothing fetched.
        self.assertNotRegex(icon.text, r"<text|<script|font-family|href=")
        self.assertIn("default-src 'none'", header(icon, "content-security-policy")[0])

    def test_every_page_shows_the_icon_and_the_wordmark(self):
        for r in (Browser(self.portal).get("/sign-in"), self.admin().get("/")):
            self.assertIn('<link rel="icon" href="/static/icon.svg" type="image/svg+xml">', r.text)
            brand = re.search(r'<a class="sd-brand" href="/" aria-label="smpldoc home">(.*?)</a>', r.text, re.S)
            self.assertIsNotNone(brand, "the header has no brand link")
            self.assertIn('<img class="sd-mark" src="/static/icon.svg" alt="" width="24" height="24">', brand.group(1))
            self.assertRegex(brand.group(1), r'<svg class="sd-wordmark" viewBox="[^"]+" aria-hidden="true"[^>]*>'
                                             r'<path [^>]*fill="currentColor"')

    def test_a_long_path_in_a_notice_wraps_instead_of_widening_the_page(self):
        # A dry run names where each file would go: one long word, as a phone sees it.
        css = Browser(self.portal).get("/static/portal.css").text
        notice = re.search(r"\.sd-notice \{([^}]*)\}", css).group(1)
        self.assertIn("overflow-wrap: anywhere", notice)

    def test_the_title_face_comes_from_the_portal_and_nowhere_else(self):
        b = Browser(self.portal)
        css = b.get("/static/portal.css").text
        for style in ("normal", "italic"):
            path = f"/static/newsreader-{style}.woff2"
            self.assertIn(f'url("{path}")', css)
            r = b.get(path)
            self.assertEqual((r.status, header(r, "content-type")), (200, ["font/woff2"]))
            self.assertEqual(r.body[:4], b"wOF2")
            self.assertLess(len(r.body), 40_000)
        self.assertEqual(sorted(re.findall(r"url\(([^)]*)\)", css)), ['"/static/newsreader-italic.woff2"', '"/static/newsreader-normal.woff2"'])
        self.assertIn("font-src 'self'", header(b.get("/sign-in"), "content-security-policy")[0])
        self.assertEqual(b.get("/static/other.woff2").status, 404)

    def test_the_portals_own_pages_have_the_title_face_and_a_job_keeps_its_plain_subject(self):
        b = self.admin()
        for path, title in (("/", "<em>Jobs</em>"), ("/admin", "<em>Admin</em>"), ("/admin/targets", "Forward <em>targets</em>"),
                            ("/admin/plugins", "<em>Plugins</em>"), ("/admin/relay", "Mail and <em>relay</em>")):
            self.assertIn(f'<h1 class="sd-title">{title}</h1>', b.get(path).text)
        self.assertIn('<h1 class="sd-title">Sign <em>in</em></h1>', Browser(self.portal).get("/sign-in").text)
        # What came from mail is shown as text, never styled as the portal's own words.
        self.assertRegex(b.get(f"/jobs/acme/{self.job.id}").text, r"<h1>[^<]+</h1>")

    def test_keyboard_users_can_skip_the_header(self):
        text = self.admin().get("/").text
        self.assertLess(text.index('<a class="sd-skip" href="#main">'), text.index("<header"))
        self.assertIn('<main class="sd-page" id="main" tabindex="-1">', text)

    def test_every_colour_pair_is_easy_to_read(self):
        css = Browser(self.portal).get("/static/portal.css").text
        token = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", css))

        def light(name):
            parts = [int(token[name][i:i + 2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        def contrast(a, b):
            hi, lo = sorted((light(a), light(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)
        pairs = [(ink, bg) for ink in ("ink", "ink-muted", "accent") for bg in ("surface", "surface-raised", "surface-sunken")]
        pairs += [(f"{k}-ink", f"{k}-bg") for k in ("neutral", "info", "accent", "warn", "danger")] + [("on-accent", "accent")]
        for a, b in pairs:
            self.assertGreaterEqual(contrast(a, b), 4.5, f"{a} on {b}")
        for bg in ("surface", "surface-raised"):
            self.assertGreaterEqual(contrast("line-control", bg), 3, f"control border on {bg}")

    def test_the_portal_is_always_light(self):
        # Owner, 2026-12-15: the white (light) theme is the default, also on devices set to dark.
        css = Browser(self.portal).get("/static/portal.css").text
        self.assertIn("color-scheme: light;", css)
        self.assertNotIn("prefers-color-scheme: dark", css)

    def test_badges_and_times_in_tables_stay_on_one_line(self):
        # Table cells may break long senders and subjects anywhere; a status word ("close" / "d") or a
        # time split over two lines is hard to read, so those two never wrap.
        css = Browser(self.portal).get("/static/portal.css").text
        rule = lambda sel: re.search(r"(?m)^" + re.escape(sel) + r" \{([^}]*)\}", css)
        for sel in (".sd-table .sd-badge", ".sd-table td.sd-mono"):
            found = rule(sel)
            self.assertIsNotNone(found, f"no rule for {sel}")
            self.assertIn("white-space: nowrap", found.group(1), f"{sel} can wrap")

    # ---- public mode
    def test_public_mode_needs_an_https_address(self):
        with self.assertRaises(ValueError):
            self.make(mode="public", public_url="http://docs.example.com")
        with self.assertRaises(ValueError):
            self.make(mode="public", public_url=None)

    def test_public_mode_answers_only_its_own_host_with_secure_cookies(self):
        self.portal = self.make(mode="public", public_url="https://docs.example.com")
        self.assertEqual(Browser(self.portal, "203.0.113.7").get("/sign-in").status, 403)
        code = self.accounts.new_setup_code()
        b = Browser(self.portal, "docs.example.com", origin="https://docs.example.com")
        r = b.form("/setup")
        self.assertIn("max-age=", header(r, "strict-transport-security")[0])
        r = b.post("/setup", {"code": code, "email": "ada@example.com", "name": "Ada", "password": PASSWORD, "confirm": PASSWORD})
        cookie = [c for c in header(r, "set-cookie") if c.startswith("__Host-smpldoc=")][0]
        self.assertIn("Secure", cookie)
        self.assertEqual(b.get("/admin").status, 200)


if __name__ == "__main__":
    unittest.main()

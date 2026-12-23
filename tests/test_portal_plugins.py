"""The portal's Plugins page (docs/PLUGINS.md): admins see each plugin's state, add one from a form built from its
module's typed settings and actions, test it, delete it, and import or export a company's plugins as a file. The same checks
as the commands; nothing a browser sends can name code or a secret."""
import json
import os
import tempfile
import unittest

from smpldoc.config import load
from smpldoc.domain.plugins import Plugin
from smpldoc.main import _open
from smpldoc.plugin_host import _write_json
from smpldoc.portal.accounts import Accounts
from smpldoc.portal.web import Portal
from tests.test_portal_web import PASSWORD, Browser, header

GOOD = {"bucket": "scans", "region": "us-east-1"}


class PluginsPageTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.config = load({"SMPLDOC_DATA_DIR": self.data}, need_relay=False)
        self.accounts = Accounts(f"{self.data}/accounts.db", cost=2**10)
        self.addCleanup(self.accounts.close)
        self.tested = []
        self.portal = Portal(self.accounts, lambda actor="portal": _open(self.config, actor=actor),
                             plugin_states=lambda: self.states, plugin_test=self.fake_test)
        self.states = {}
        store = _open(self.config)
        self.acme = store.add_company("acme", "Acme")
        store.close()

    def fake_test(self, plugin):
        self.tested.append(plugin)
        return (True, "watch sees 1 matching file in s3://scans/") if plugin.settings["bucket"] == "scans" else (False, "S3Error: the bucket answered 403")

    def store(self):
        s = _open(self.config)
        self.addCleanup(s.close)
        return s

    def raise_level(self):
        s = _open(self.config)
        s.raise_feature_level(2)
        s.close()

    def admin(self):
        code = self.accounts.new_setup_code()
        b = Browser(self.portal)
        b.form("/setup")
        self.assertEqual(b.post("/setup", {"code": code, "email": "ada@example.com", "name": "Ada", "password": PASSWORD,
                                           "confirm": PASSWORD}).status, 303)
        return b

    def add(self, b, **fields):
        b.form("/admin/plugins")
        return b.post("/admin/plugins", {"company": "acme", "kind": "s3", "action-watch": "on", **fields})

    def test_only_admins_open_it_and_it_is_a_tab(self):
        self.assertEqual(Browser(self.portal).get("/admin/plugins").status, 401)
        code = self.accounts.invite("bo@example.com", "Bo", "member")
        self.accounts.set_password_with_code(code, PASSWORD)
        m = Browser(self.portal)
        m.form("/sign-in")
        m.post("/sign-in", {"email": "bo@example.com", "password": PASSWORD})
        self.assertEqual(m.get("/admin/plugins").status, 403)
        r = self.admin().get("/admin")
        self.assertIn('href="/admin/plugins"', r.text)

    def test_before_the_feature_level_is_raised_it_says_how_and_offers_no_form(self):
        r = self.admin().get("/admin/plugins")
        self.assertEqual(r.status, 200)
        self.assertIn("feature-level raise", r.text)
        self.assertNotIn('action="/admin/plugins"', r.text)

    def test_the_add_form_is_built_from_the_module_and_its_actions(self):
        self.raise_level()
        r = self.admin().get("/admin/plugins")
        for name in ("s-bucket", "s-region", "s-endpoint", "s-watch.folder", "s-watch.match", "s-key-id-file", "s-secret-file",
                     "action-watch", "action-put"):
            self.assertIn(f'name="{name}"', r.text)
        self.assertEqual(r.text.count('<form method="post" action="/admin/plugins">'), 2)  # one form for each module
        self.assertIn('<select class="sd-input" name="s-credentials"', r.text)
        self.assertIn('<option value="platform" selected>', r.text)
        self.assertNotIn('type="password"', r.text)  # no secret is ever typed in: only file paths

    def test_an_ai_plugin_shows_its_model_its_privacy_and_how_often_the_readers_agree(self):
        s = _open(self.config)
        s.raise_feature_level(2)
        s.raise_feature_level(3)
        s.close()
        b = self.admin()
        fields = {"kind": "openrouter", "name": "ai", "action-watch": "", "action-read": "on", "action-compare": "on", "s-model": "maker/model",
                  "s-key-file": "/run/secrets/k"}
        r = self.add(b, **fields)
        self.assertEqual((r.status, "fields is required" in r.text), (400, True))
        self.assertEqual(self.add(b, **fields, **{"s-fields": "total:amount"}).status, 303)
        self.states = {f"{self.acme.id}/ai/compare": {"state": "loaded", "code": None, "since": "2026-01-01", "note": "9 of 10 values the same in 3 documents"}}
        text = b.get("/admin/plugins").text
        for want in ("maker/model", "when reading failed, zero-retention", "about 1 job in 100", "9 of 10 values the same in 3 documents"):
            self.assertIn(want, text)

    def test_the_put_action_has_its_switch_and_shows_where_it_writes(self):
        self.raise_level()
        b = self.admin()
        page = b.get("/admin/plugins").text
        self.assertIn("Add: s3", page)
        self.assertIn('name="s-put.path" value=""', page)
        self.assertIn("{value.NAME}", page)
        self.assertIn('<select class="sd-input" name="s-put.values"', page)
        import re
        ids = re.findall(r'\bid="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))  # each field still its own help
        self.assertIn("A rule&#x27;s send move names the plugin.", page)
        b.form("/admin/plugins")
        r = b.post("/admin/plugins", {"company": "acme", "kind": "s3", "action-put": "on", "name": "archive", "s-bucket": "archive",
                                      "s-region": "us-east-1", "s-put.path": "../{file}"})
        self.assertEqual(r.status, 400)
        self.assertIn("no &#x27;.&#x27; or &#x27;..&#x27; pieces", r.text)
        self.assertIn('value="../{file}"', r.text)  # what was typed comes back
        self.assertIn('name="action-put" value="on" checked', r.text)  # and the switch stays on
        r = b.post("/admin/plugins", {"company": "acme", "kind": "s3", "action-put": "on", "name": "archive", "s-bucket": "archive",
                                      "s-region": "us-east-1", "s-put.path": "in/{date}/{file}", "s-put.values": "json",
                                      "s-watch.folder": "", "s-watch.match": ""})  # a switched-off action's empty fields are left out
        self.assertEqual(r.status, 303, r.text)
        page = b.get("/admin/plugins").text
        self.assertIn("s3://archive/in/{date}/{file}</code>", page)
        self.assertIn("with values.json", page)

    def test_add_then_list_test_and_delete(self):
        self.raise_level()
        b = self.admin()
        r = self.add(b, name="scans", **{"s-bucket": "scans", "s-region": "us-east-1", "s-watch.folder": "in/", "s-watch.match": r"\.pdf$",
                                         "s-endpoint": "", "s-credentials": "platform", "s-key-id-file": "", "s-secret-file": ""})
        self.assertEqual(r.status, 303, r.text)
        p = self.store().get_plugin(self.acme.id, "scans")
        self.assertEqual(p.settings, {"bucket": "scans", "region": "us-east-1", "actions": "watch", "watch.folder": "in/",
                                      "watch.match": r"\.pdf$", "credentials": "platform"})  # empty fields take the defaults
        page = b.get("/admin/plugins").text
        self.assertIn("scans", page)
        self.assertIn("s3://scans/in/", page)
        self.assertIn("Not run yet", page)
        b.form("/admin/plugins")
        r = b.post("/admin/plugins/test", {"company": "acme", "name": "scans"})
        self.assertEqual(r.status, 200)
        self.assertIn("Works: watch sees 1 matching file in s3://scans/", r.text)
        self.assertEqual([x.name for x in self.tested], ["scans"])
        b.form("/admin/plugins")
        self.assertEqual(b.post("/admin/plugins/delete", {"company": "acme", "name": "scans"}).status, 303)
        self.assertIsNone(self.store().get_plugin(self.acme.id, "scans"))

    def test_mistakes_come_back_with_the_reason_and_the_values(self):
        self.raise_level()
        b = self.admin()
        r = self.add(b, name="scans", **{"s-bucket": "scans", "s-region": "", "s-watch.folder": "in"})
        self.assertEqual(r.status, 400)
        self.assertIn("region", r.text)
        self.assertIn('value="scans"', r.text)
        r = self.add(b, name="scans", **{"s-bucket": "scans", "s-region": "us-east-1", "s-nope": "x"})
        self.assertEqual(r.status, 400)
        self.assertIn("nope", r.text)
        r = self.add(b, name="scans", kind="ftp-watch", **{"s-bucket": "scans"})
        self.assertEqual(r.status, 400)
        r = self.add(b, name="scans", **{"action-watch": "", "s-bucket": "scans", "s-region": "us-east-1"})
        self.assertEqual(r.status, 400)  # no action switched on
        self.assertIn("switch on one or more", r.text)
        self.assertEqual(self.store().list_plugins(self.acme.id), [])

    def test_settings_typed_for_an_action_that_is_off_are_named_and_kept(self):
        self.raise_level()
        b = self.admin()
        good = {"s-bucket": "scans", "s-region": "us-east-1", "s-put.values": "none"}  # a list always sends its default
        for typed in ({"s-put.path": "invoices/{file}"}, {"s-put.values": "json"}):
            r = self.add(b, name="scans", **{**good, **typed})
            self.assertEqual(r.status, 400)
            self.assertIn("under Put, which is off", r.text)
        r = self.add(b, name="scans", **{**good, "s-put.path": "invoices/{file}"})
        self.assertIn('value="invoices/{file}"', r.text)
        self.assertEqual(self.store().list_plugins(self.acme.id), [])
        self.assertEqual(self.add(b, name="scans", **good).status, 303)

    def test_two_actions_below_level_three_say_what_to_do_and_keep_the_values(self):
        self.raise_level()
        b = self.admin()
        r = self.add(b, name="shared", **{"action-put": "on", "s-bucket": "shared", "s-region": "us-east-1"})
        self.assertEqual(r.status, 400)
        self.assertIn("needs feature level 3", r.text)
        self.assertIn('value="shared"', r.text)
        self.assertEqual(self.store().list_plugins(self.acme.id), [])

    def test_the_provider_is_a_choice_and_aws_still_works_below_level_three(self):
        self.raise_level()
        b = self.admin()
        r = b.get("/admin/plugins")
        self.assertIn('<select class="sd-input" name="s-provider"', r.text)
        self.assertIn('<option value="aws" selected>', r.text)
        self.assertIn('<option value="gcs"', r.text)
        r = self.add(b, name="scans", **{"s-provider": "aws", "s-bucket": "scans", "s-region": "us-east-1"})
        self.assertEqual(r.status, 303)
        r = self.add(b, name="google", **{"s-provider": "gcs", "s-bucket": "docs"})
        self.assertEqual(r.status, 400)
        self.assertIn("needs feature level 3", r.text)
        s = _open(self.config)
        s.raise_feature_level(3)
        s.close()
        r = self.add(b, name="google", **{"s-provider": "gcs", "s-bucket": "docs"})
        self.assertEqual(r.status, 303)
        self.assertEqual(self.store().get_plugin(self.acme.id, "google").settings["provider"], "gcs")

    def test_a_failed_test_is_shown_as_a_problem(self):
        self.raise_level()
        self.store().add_plugin(self.acme.id, "other", "s3-watch", {"bucket": "other", "region": "us-east-1"})
        b = self.admin()
        b.form("/admin/plugins")
        r = b.post("/admin/plugins/test", {"company": "acme", "name": "other"})
        self.assertEqual(r.status, 200)
        self.assertIn("Not working: S3Error: the bucket answered 403", r.text)
        b.form("/admin/plugins")
        self.assertEqual(b.post("/admin/plugins/test", {"company": "acme", "name": "nope"}).status, 404)

    def test_states_from_the_running_container_are_badges(self):
        self.raise_level()
        s = self.store()
        for name in ("a", "b", "c"):
            s.add_plugin(self.acme.id, name, "s3-watch", GOOD)
        self.states = {f"{self.acme.id}/a/watch": {"state": "loaded", "code": None, "since": "2026-12-16T10:00:00Z"},
                       f"{self.acme.id}/b/watch": {"state": "broken", "code": "SD-PLUG-102", "since": "2026-12-16T11:00:00Z"}}
        page = self.admin().get("/admin/plugins").text
        self.assertIn('sd-badge--accent">Loaded', page)
        self.assertIn('sd-badge--danger">Broken', page)
        self.assertIn("SD-PLUG-102", page)
        self.assertIn('sd-badge--neutral">Not run yet', page)

    def test_import_is_all_or_nothing_and_export_is_a_file(self):
        self.raise_level()
        b = self.admin()
        good = {"plugins": [{"name": "scans", "kind": "s3-watch", "settings": GOOD}]}
        bad = {"plugins": [good["plugins"][0], {"name": "x", "kind": "s3-watch", "settings": {}}]}
        b.form("/admin/plugins")
        r = b.post("/admin/plugins/import", {"company": "acme", "file": json.dumps(bad)})
        self.assertEqual(r.status, 400)
        self.assertIn("plugin 2 (x)", r.text)
        self.assertEqual(self.store().list_plugins(self.acme.id), [])
        b.form("/admin/plugins")
        self.assertEqual(b.post("/admin/plugins/import", {"company": "acme", "file": json.dumps(good)}).status, 303)
        b.form("/admin/plugins")
        r = b.post("/admin/plugins/import", {"company": "acme", "file": json.dumps(good)})
        self.assertEqual(r.status, 400)
        self.assertIn("already exists", r.text)
        r = b.get("/admin/plugins/export?company=acme")
        self.assertEqual(r.status, 200)
        self.assertEqual(header(r, "Content-Type"), ["application/json"])
        self.assertIn('attachment; filename="smpldoc-plugins-acme.json"', header(r, "Content-Disposition"))
        self.assertEqual(json.loads(r.text), {"plugins": [{"name": "scans", "kind": "s3", "settings": {
            **GOOD, "actions": "watch", "watch.folder": "", "watch.match": "", "credentials": "platform"}}]})
        self.assertEqual(b.get("/admin/plugins/export?company=nope").status, 404)

    def test_everything_shown_is_escaped(self):
        self.raise_level()
        self.store().view.db.execute("INSERT INTO plugin VALUES (?,?,?,?)",
                                     (self.acme.id, "evil", "s3-watch", json.dumps({**GOOD, "folder": "<script>x</script>/",
                                                                                     "match": "", "credentials": "platform"})))
        self.store().view.db.execute("INSERT INTO plugin VALUES (?,?,?,?)",
                                     (self.acme.id, "old", "s3-watch", json.dumps({**GOOD, "bucket": "Not_A_Bucket", "folder": "",
                                                                                    "match": "", "credentials": "platform"})))
        page = self.admin().get("/admin/plugins").text
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", page)
        self.assertIn('sd-badge--warn">Refused', page)  # stored settings this version refuses are shown as refused

    def test_without_the_plugin_hooks_the_page_still_lists(self):
        portal = Portal(self.accounts, lambda actor="portal": _open(self.config, actor=actor))
        self.raise_level()
        self.store().add_plugin(self.acme.id, "scans", "s3-watch", GOOD)
        code = self.accounts.new_setup_code()
        b = Browser(portal)
        b.form("/setup")
        b.post("/setup", {"code": code, "email": "ada@example.com", "name": "Ada", "password": PASSWORD, "confirm": PASSWORD})
        self.assertIn("Not run yet", b.get("/admin/plugins").text)


class WiredTest(unittest.TestCase):
    """main() gives the portal the container's own plugin states and the guarded live test."""

    def test_the_container_wires_states_and_tests(self):
        from smpldoc.main import portal_plugins
        data = tempfile.mkdtemp()
        _write_json(os.path.join(data, "plugins", "state.json"), {"c1/scans/watch": {"state": "loaded", "code": None, "since": "x"}})
        states, test = portal_plugins(data, {})
        self.assertEqual(states()["c1/scans/watch"]["state"], "loaded")
        ok, why = test(Plugin("c1", "scans", "s3-watch", {"bucket": "Bad_Bucket", "region": "us-east-1"}))
        self.assertFalse(ok)
        self.assertIn("refused", why)


if __name__ == "__main__":
    unittest.main()

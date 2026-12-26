"""Modules and actions (docs/modules/): one plugin is a module, such as an S3-compatible bucket, with the actions
an operator switches on, `actions=watch,put`. The module's settings are asked once; each action has its own,
written with its name in front; each action runs, fails and pauses on its own.

Setups from before modules (`s3-watch`, `s3-put`) are still read, and below feature level 3 a setup with one
action is written in that old shape, so the versions before modules can still read the journal."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from smpldoc.domain import levels
from smpldoc.domain import plugins as pl
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.plugin_host import PluginBroken, PluginFailed, PluginHost
from tests.contracts import journaled

ROOT = Path(__file__).resolve().parents[1]
BOTH = {"bucket": "shared", "region": "us-east-1", "actions": "watch,put", "watch.folder": "in/", "put.path": "out/{file}"}


class SettingsTest(unittest.TestCase):
    def test_one_setup_with_both_actions(self):
        s = pl.validate_plugin("shared", "s3", BOTH)
        self.assertEqual(s, {"bucket": "shared", "region": "us-east-1", "credentials": "platform", "actions": "watch,put",
                             "watch.folder": "in/", "watch.match": "", "put.path": "out/{file}", "put.files": "",
                             "put.values": "none"})
        self.assertEqual(pl.action_settings(s, "watch"), {"bucket": "shared", "region": "us-east-1", "credentials": "platform",
                                                          "folder": "in/", "match": ""})
        self.assertEqual(pl.action_settings(s, "put")["path"], "out/{file}")
        self.assertNotIn("folder", pl.action_settings(s, "put"))  # an action never sees another's settings
        p = pl.Plugin("c1", "shared", "s3", s)
        self.assertEqual((pl.actions_on(p), pl.out_action(p)), (["watch", "put"], "put"))

    def test_the_actions_are_written_in_any_order_and_kept_in_the_modules(self):
        self.assertEqual(pl.validate_plugin("x", "s3", {**BOTH, "actions": " put , watch"})["actions"], "watch,put")

    def test_mistakes_about_actions_are_refused_with_a_reason(self):
        base = {"bucket": "shared", "region": "us-east-1"}
        for settings, why in (
                (base, "switch on one or more of watch, put"),
                ({**base, "actions": ""}, "switch on one or more"),
                ({**base, "actions": "watch,delete"}, "no action 'delete'"),
                ({**base, "actions": "watch,watch"}, "named twice"),
                ({**base, "actions": "watch", "put.path": "{file}"}, "put.path is used only when put is switched on"),
                ({**base, "actions": "watch", "watch.nope": "x"}, "no setting 'watch.nope'"),
                ({**base, "actions": "watch", "folder": "in/"}, "no setting 'folder'"),  # an action's setting needs its name
                ({**base, "actions": "watch,put", "put.path": "../{file}"}, "put: path"),
                ({**base, "actions": "watch", "watch.folder": "in"}, "watch: folder")):
            with self.subTest(settings=settings), self.assertRaises(pl.PluginError) as e:
                pl.validate_plugin("x", "s3", settings)
            self.assertIn(why, str(e.exception))

    def test_a_setup_from_before_modules_reads_as_the_module_with_one_action(self):
        old = {"bucket": "scans", "region": "us-east-1", "folder": "in/", "match": r"\.pdf$"}
        kind, new = pl.from_legacy("s3-watch", old)
        self.assertEqual((kind, new), ("s3", {"bucket": "scans", "region": "us-east-1", "actions": "watch",
                                              "watch.folder": "in/", "watch.match": r"\.pdf$"}))
        self.assertEqual(pl.to_legacy(kind, new), ("s3-watch", old))  # and back, for a data folder below level 3
        self.assertIsNone(pl.to_legacy("s3", BOTH))  # two actions never had one kind
        for kind, settings in (("s3", None), ("s3", "actions=watch"), ("ftp", {"actions": "watch"}), (None, None)):
            self.assertIsNone(pl.to_legacy(kind, settings), (kind, settings))  # not a setup: no older form, no error
        self.assertEqual(pl.from_legacy("s3", BOTH), ("s3", BOTH))
        self.assertEqual(pl.module_name("s3-put"), "s3")

    def test_an_export_from_before_modules_imports(self):
        old = {"plugins": [{"name": "archive", "kind": "s3-put", "settings": {"bucket": "archive", "region": "auto",
                                                                              "path": "{file}"}}]}
        [(name, kind, settings)] = pl.parse_import(json.dumps(old))
        self.assertEqual((name, kind, settings["actions"], settings["put.path"]), ("archive", "s3", "put", "{file}"))


class JournalTest(unittest.TestCase):
    """Rolling back stays safe: below level 3 the journal holds only what the versions before modules read."""

    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")

    def last(self):
        return list(self.store.journal.read())[-1]["data"]

    def test_level_three_is_read(self):
        self.assertGreaterEqual(levels.MAX_LEVEL, 3)

    def test_below_level_three_one_action_is_written_in_the_old_shape(self):
        self.store.raise_feature_level(2)
        p = self.store.add_plugin(self.acme.id, "archive", "s3", {"bucket": "archive", "region": "us-east-1",
                                                                  "actions": "put", "put.path": "{file}"})
        self.assertEqual((p.kind, p.settings["put.path"]), ("s3", "{file}"))
        event = self.last()
        self.assertEqual((event.get("v", 1), event["args"]["kind"]), (1, "s3-put"))
        self.assertEqual(event["args"]["settings"], {"bucket": "archive", "region": "us-east-1", "path": "{file}"})

    def test_below_level_three_two_actions_need_the_level_raised(self):
        self.store.raise_feature_level(2)
        with self.assertRaises(FeatureLevelTooLow) as e:
            self.store.add_plugin(self.acme.id, "shared", "s3", BOTH)
        self.assertIn("feature level 3", str(e.exception))
        self.assertIn("one plugin per action", str(e.exception))
        self.assertEqual(self.store.list_plugins(self.acme.id), [])
        with self.assertRaises(pl.PluginError):  # a mistake is told first, whatever the level
            self.store.add_plugin(self.acme.id, "shared", "s3", {**BOTH, "put.path": "../x"})

    def test_at_level_three_a_module_is_written_whole_and_replays_the_same(self):
        from smpldoc.adapters.sqlite_store import SqliteStore
        from smpldoc.domain.journaled_store import replay_into
        self.store.raise_feature_level(2)
        self.store.add_plugin(self.acme.id, "scans", "s3-watch", {"bucket": "scans", "region": "us-east-1"})
        self.store.raise_feature_level(3)
        self.store.add_plugin(self.acme.id, "shared", "s3", BOTH)
        event = self.last()
        self.assertEqual((event["v"], event["args"]["kind"], event["args"]["settings"]["actions"]), (2, "s3", "watch,put"))
        view = SqliteStore(":memory:")
        self.addCleanup(view.close)
        replay_into(view, self.store.journal.read())
        self.assertEqual(view.list_plugins(self.acme.id), self.store.list_plugins(self.acme.id))
        self.assertEqual([p.kind for p in view.list_plugins(self.acme.id)], ["s3", "s3"])

    def test_a_version_before_modules_stops_at_a_module_event_rather_than_guess(self):
        self.store.raise_feature_level(3)
        self.store.add_plugin(self.acme.id, "shared", "s3", BOTH)
        event = list(self.store.journal.read())[-1]
        before = {**levels.VERSIONS, "add_plugin": {1: 2}}
        from unittest import mock
        with mock.patch.dict(levels.VERSIONS, before), self.assertRaises(levels.JournalTooNew):
            levels.for_read(event["seq"], "add_plugin", event["data"]["v"], event["data"]["args"])

    def test_a_database_row_from_before_modules_reads_as_the_module(self):
        self.store.raise_feature_level(2)
        self.store.view.db.execute("INSERT INTO plugin VALUES (?,?,?,?)", (self.acme.id, "old", "s3-watch", json.dumps(
            {"bucket": "scans", "region": "us-east-1", "folder": "in/", "match": "", "credentials": "platform"})))
        p = self.store.get_plugin(self.acme.id, "old")
        self.assertEqual((p.kind, p.settings["actions"], p.settings["watch.folder"]), ("s3", "watch", "in/"))
        self.assertEqual(pl.validate_plugin(p.name, p.kind, p.settings)["watch.folder"], "in/")


class RollbackShapeTest(unittest.TestCase):
    """A rollback to 0.1.5 without a rebuild reads the database as it is: a one-action row keeps the old shape."""

    def test_a_one_action_row_is_kept_in_the_old_shape_and_read_as_the_module(self):
        store = journaled()
        self.addCleanup(store.close)
        acme = store.add_company("acme", "Acme")
        store.raise_feature_level(3)
        store.add_plugin(acme.id, "archive", "s3", {"bucket": "archive", "region": "us-east-1", "actions": "put"})
        store.add_plugin(acme.id, "shared", "s3", BOTH)
        rows = dict(store.view.db.execute("SELECT name, kind FROM plugin").fetchall())
        self.assertEqual(rows, {"archive": "s3-put", "shared": "s3"})
        self.assertEqual([p.kind for p in store.list_plugins(acme.id)], ["s3", "s3"])


class LevelMessageTest(unittest.TestCase):
    """Below level 3, a plugin with two actions is refused with what to do, in the commands and the portal."""

    def test_the_command_says_level_three_or_one_plugin_per_action(self):
        import io
        from smpldoc.config import load
        from smpldoc.main import _open, main
        data = tempfile.mkdtemp()
        env = {"SMPLDOC_DATA_DIR": data}

        def cli(*argv):
            out, err = io.StringIO(), io.StringIO()
            return main(list(argv), env, out=out, err=err), err.getvalue()
        store = _open(load(env, need_relay=False))  # a folder from before: `add-company` starts a new one at the highest level
        store.add_company("acme", "Acme")
        store.raise_feature_level(2)
        store.close()
        code, err = cli("plugin-add", "acme", "shared", "s3", "actions=watch,put", "bucket=shared", "region=us-east-1")
        self.assertEqual(code, 1)
        self.assertIn("needs feature level 3", err)
        self.assertNotIn("plugins need feature level 2", err)
        self.assertEqual(cli("plugin-add", "acme", "scans", "s3", "actions=watch", "bucket=scans", "region=us-east-1")[0], 0)


class EachActionAloneTest(unittest.TestCase):
    """One plugin, both actions: a broken put pauses only put; watch keeps bringing files in."""

    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.store.raise_feature_level(3)
        self.acme = self.store.add_company("acme", "Acme")
        self.store.add_plugin(self.acme.id, "shared", "s3", BOTH)
        self.calls, self.lines = [], []

        def run(request, timeout, env):
            self.calls.append(request)
            if request["action"] == "put":
                return {"ok": False, "error": "S3Error", "reason": "denied"}
            if request["call"] == "list":
                return {"ok": True, "result": {"files": [{"key": "in/a.pdf", "size": 1, "etag": "e1"}], "complete": True}}
            return {"ok": True, "result": {"files": 1, "complete": True}}
        self.host = PluginHost(self.store, tempfile.mkdtemp(), env={}, run=run, log=self.lines.append)
        self.plugin = self.host.find(self.acme.id, "shared")

    def test_each_call_carries_only_its_actions_settings(self):
        self.host.poll(10)
        [listed] = self.calls
        self.assertEqual((listed["kind"], listed["action"], listed["call"]), ("s3", "watch", "list"))
        self.assertEqual(listed["settings"]["folder"], "in/")
        self.assertNotIn("path", listed["settings"])
        self.assertNotIn("actions", listed["settings"])

    def test_a_broken_put_leaves_watch_running(self):
        for _ in range(2):
            with self.assertRaises(PluginFailed):
                self.host.put(self.plugin, [("out/a.pdf", b"x")])
        with self.assertRaises(PluginBroken):
            self.host.put(self.plugin, [("out/a.pdf", b"x")])
        states = self.host.states()
        self.assertEqual(states[f"{self.acme.id}/shared/put"]["state"], "broken")
        self.assertEqual(states[f"{self.acme.id}/shared/watch"]["state"], "loaded")
        self.assertEqual([m.receipt for m in self.host.poll(10)], ["in/a.pdf"])  # watch still works
        broken = [line for line in self.lines if line.get("event") == "plugin.broken"]
        self.assertEqual([(line["action"], line["call"]) for line in broken], [("put", "put")])

    def test_a_test_checks_each_action_and_says_which_failed(self):
        ok, said = self.host.test(self.plugin)
        self.assertFalse(ok)
        self.assertEqual(said, "watch sees 1 matching file in s3://shared/in/ (reading is checked by the first file); put: S3Error: denied")

    def test_switching_an_action_off_forgets_its_state(self):
        self.host.poll(10)
        self.assertIn(f"{self.acme.id}/shared/put", self.host.states())
        self.store.delete_plugin(self.acme.id, "shared")
        self.store.add_plugin(self.acme.id, "shared", "s3", {**{k: v for k, v in BOTH.items() if not k.startswith("put.")},
                                                             "actions": "watch"})
        self.host.poll(10)
        self.assertEqual(sorted(self.host.states()), [f"{self.acme.id}/shared/watch"])


class ProviderTest(unittest.TestCase):
    """`provider` fills in the address and region rules of each service that speaks the S3 API, so an operator
    picks a name instead of typing an address. What an action sees is the address to call."""

    def seen(self, **settings):
        s = pl.validate_plugin("b", "s3", {"bucket": "docs", "actions": "watch", **settings})
        return pl.action_settings(s, "watch")

    def test_each_provider_gives_its_address_and_region(self):
        cases = {
            (): ("", "eu-west-1"),
            (("provider", "aws"),): ("", "eu-west-1"),
            (("provider", "r2"), ("account", "0123456789abcdef0123456789abcdef")):
                ("https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com", "auto"),
            (("provider", "gcs"),): ("https://storage.googleapis.com", "auto"),
            (("provider", "spaces"),): ("https://eu-west-1.digitaloceanspaces.com", "eu-west-1"),
            (("provider", "b2"),): ("https://s3.eu-west-1.backblazeb2.com", "eu-west-1"),
            (("provider", "wasabi"),): ("https://s3.eu-west-1.wasabisys.com", "eu-west-1"),
            (("provider", "minio"), ("endpoint", "https://minio.example.test")): ("https://minio.example.test", "us-east-1"),
        }
        for given, (endpoint, region) in cases.items():
            settings = dict(given)
            if settings.get("provider") not in ("r2", "gcs", "minio"):
                settings["region"] = "eu-west-1"
            with self.subTest(given=given):
                seen = self.seen(**settings)
                self.assertEqual((seen.get("endpoint", ""), seen["region"]), (endpoint, region))

    def test_a_region_given_for_google_or_r2_is_kept(self):
        self.assertEqual(self.seen(provider="gcs", region="us")["region"], "us")

    def test_mistakes_are_refused_with_a_reason(self):
        for settings, why in (
                ({"provider": "azure", "region": "x1"}, "provider"),
                ({"provider": "r2"}, "account"),
                ({"provider": "r2", "account": "not-hex"}, "account"),
                ({"provider": "gcs", "account": "0123456789abcdef0123456789abcdef"}, "account is used only with provider=r2"),
                ({"provider": "r2", "account": "0123456789abcdef0123456789abcdef", "endpoint": "https://x.example"},
                 "endpoint is set by provider=r2"),
                ({"provider": "spaces"}, "region"),
                ({"provider": "minio"}, "endpoint"),
                ({}, "region")):
            with self.subTest(settings=settings), self.assertRaises(pl.PluginError) as e:
                pl.validate_plugin("b", "s3", {"bucket": "docs", "actions": "watch", **settings})
            self.assertIn(why, str(e.exception))

    def test_a_firebase_bucket_is_a_google_bucket(self):
        seen = self.seen(provider="gcs", bucket="demo-project.firebasestorage.app")
        self.assertEqual((seen["bucket"], seen["endpoint"]), ("demo-project.firebasestorage.app", "https://storage.googleapis.com"))

    def test_only_an_aws_setup_has_the_old_shape(self):
        aws = pl.validate_plugin("b", "s3", {"bucket": "docs", "region": "eu-west-1", "actions": "watch", "provider": "aws"})
        self.assertEqual(pl.to_legacy("s3", aws)[0], "s3-watch")
        self.assertNotIn("provider", pl.to_legacy("s3", aws)[1])
        self.assertIsNone(pl.to_legacy("s3", {"bucket": "docs", "actions": "watch", "provider": "gcs"}))

    def test_below_level_three_a_provider_other_than_aws_needs_the_level(self):
        store = journaled()
        self.addCleanup(store.close)
        acme = store.add_company("acme", "Acme")
        store.raise_feature_level(2)
        with self.assertRaises(FeatureLevelTooLow) as e:
            store.add_plugin(acme.id, "g", "s3", {"bucket": "docs", "actions": "watch", "provider": "gcs"})
        self.assertIn("feature level 3", str(e.exception))
        store.raise_feature_level(3)
        p = store.add_plugin(acme.id, "g", "s3", {"bucket": "docs", "actions": "watch", "provider": "gcs"})
        self.assertEqual(p.settings["provider"], "gcs")
        self.assertNotIn("endpoint", p.settings)  # the address is worked out, never saved

    def test_the_action_calls_the_providers_address(self):
        from smpldoc.modules import answer
        from tests.fake_s3 import FakeS3, write_key_files
        s3 = FakeS3(bucket="docs")
        self.addCleanup(s3.close)
        s3.put("in/a.pdf", b"A")
        kid, secret = write_key_files(tempfile.mkdtemp())
        settings = pl.validate_plugin("b", "s3", {"bucket": "docs", "actions": "watch", "provider": "minio", "endpoint": s3.url,
                                                  "watch.folder": "in/", "credentials": "files", "key-id-file": kid,
                                                  "secret-file": secret})
        got = answer({"kind": "s3", "action": "watch", "call": "test", "settings": pl.action_settings(settings, "watch"),
                      "args": {}, "max_bytes": 10_000_000})
        self.assertEqual(got, {"ok": True, "result": {"files": 1, "complete": True, "read": True}})


class ProviderDocsTest(unittest.TestCase):
    def test_every_provider_is_on_the_s3_page(self):
        page = (ROOT / "docs" / "modules" / "s3.md").read_text(encoding="utf-8")
        for name in pl.PROVIDERS:
            self.assertIn(f"`{name}`", page)

class DocsTest(unittest.TestCase):
    """Every module has a page in docs/modules/ with a heading per action, which the website's docs link to."""

    def test_each_action_has_its_heading_on_its_modules_page(self):
        for name, module in pl.MODULES.items():
            page = ROOT / "docs" / "modules" / f"{name}.md"
            self.assertTrue(page.is_file(), f"docs/modules/{name}.md is missing")
            headings = set(re.findall(r"^## (.+)$", page.read_text(encoding="utf-8"), re.M))
            for action in module.actions:
                self.assertIn(action.capitalize(), headings, f"docs/modules/{name}.md needs a '## {action.capitalize()}' heading")

    def test_each_action_is_its_own_file(self):
        for name, module in pl.MODULES.items():
            for action in module.actions:
                self.assertTrue((ROOT / "smpldoc" / "modules" / name / f"{action}.py").is_file(), f"{name}/{action}.py")


if __name__ == "__main__":
    unittest.main()

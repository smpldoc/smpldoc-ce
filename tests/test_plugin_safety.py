"""The check every plugin setup passes before it is saved and again each time before it runs (docs/PLUGINS.md,
"Checked before it runs"), the scan of the module code that ships in the image, and what the manager reports when
an action stops working."""
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain import plugins as pl
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.health import Health
from smpldoc.plugin_host import PluginHost, PluginMailIn
from tests.contracts import journaled
from tests.fake_s3 import REGION, FakeS3, write_key_files

ROOT = Path(__file__).resolve().parents[1]
WATCH = {"actions": "watch", "bucket": "scans", "region": "us-east-1"}
PUT = {"actions": "put", "bucket": "scans", "region": "us-east-1"}
FILES = {**WATCH, "credentials": "files", "key-id-file": "/run/secrets/id", "secret-file": "/run/secrets/key"}


class VetTest(unittest.TestCase):
    def refused(self, name="scans", kind="s3", settings=None):
        with self.assertRaises(pl.PluginError) as caught:
            pl.vet_plugin(name, kind, WATCH if settings is None else settings)
        text = str(caught.exception)
        self.assertTrue(text.isprintable(), repr(text))
        self.assertLess(len(text), 500)
        return text

    def test_good_setups_pass_unchanged(self):
        for s in (WATCH, PUT, FILES, {**WATCH, "watch.folder": "Überweisungen/2026/", "watch.match": r"^PO-\d+.*\.pdf$"},
                  {**WATCH, "provider": "minio", "endpoint": "https://minio_1.internal:9000"},
                  {**WATCH, "endpoint": "https://10.0.0.5"}, {**WATCH, "endpoint": "http://[::1]:9000"}):
            self.assertEqual(pl.vet_plugin("scans", "s3", s), pl.validate_plugin("scans", "s3", s))

    def test_a_setup_of_the_wrong_shape_is_refused_not_a_crash(self):
        for name in (None, 5, ["a"], {}, "../x", "scans\n", "a" * 100_000, "\u202e"):
            self.refused(name=name)
        for kind in (None, 5, ["s3"], {}, "../../x", "os", "__init__", "s3\n", "x" * 100_000):
            self.refused(kind=kind)
        for settings in ([], "x", 5, {1: "x"}, {**WATCH, "bucket": 5}, {**WATCH, "bucket": ["scans"]}, {**WATCH, "actions": ["watch"]},
                         {**WATCH, "actions": "__init__"}, {**WATCH, "watch.match": "a" * 5000}, {f"s{i}": "x" for i in range(5000)}):
            self.refused(settings=settings)

    def test_nothing_that_looks_like_code_is_a_setting(self):
        for extra in ("code", "script", "command", "module", "import", "__class__", "url", "watch.code", "put.__init__"):
            self.assertIn("setting", self.refused(settings={**WATCH, extra: "import os; os.system('id')"}) + " setting")

    def test_hidden_characters_are_refused(self):
        for bad in ("\n", "\x00", "\x1b[31m", "\x7f", "\x85", "\u2028", "\u202e", "\u2066", "\ud800"):
            for key in ("watch.folder", "watch.match", "endpoint"):
                self.assertIn("character", self.refused(settings={**WATCH, key: f"in{bad}/"}), (key, bad))
        self.assertIn("character", self.refused(settings={**PUT, "put.path": "{file}\n"}))

    def test_addresses_that_are_never_a_bucket_service_are_refused(self):
        for bad in ("https://169.254.169.254", "https://2852039166", "https://0xa9fea9fe", "https://[fe80::1]", "https://[::ffff:169.254.169.254]",
                    "https://0.0.0.0", "https://exam\u2025ple.com", "https://x.com:99999", "https://x.com:abc", "https://x\u00a0.com",
                    "https://good.com\\@evil.com", "https://good.com%2f.evil.com"):
            self.assertIn("endpoint", self.refused(settings={**WATCH, "endpoint": bad}), bad)

    def test_key_files_are_files_an_operator_mounted(self):
        for bad in ("/proc/self/environ", "/proc/1/environ", "/run/../proc/self/environ", "//proc/self/environ", "/sys/x", "/dev/stdin", "/run/../etc/x"):
            self.assertIn("key-id-file", self.refused(settings={**FILES, "key-id-file": bad}), bad)


class ImportTest(unittest.TestCase):
    def refused(self, text):
        with self.assertRaises(pl.PluginError) as caught:
            pl.parse_import(text)
        self.assertTrue(str(caught.exception).isprintable())
        self.assertLess(len(str(caught.exception)), 600)

    def test_malformed_files_are_refused_whole(self):
        good = {"name": "a", "kind": "s3", "settings": WATCH}
        for p in ({**good, "name": ["a"]}, {**good, "kind": ["s3"]}, {**good, "kind": {}}, {**good, "name": "a" * 200_000},
                  {**good, "name": "\u202eevil\n"}, {**good, "code": "x"}, {**good, "settings": {**WATCH, "watch.folder": "\ud800/"}}, None, 1):
            self.refused(json.dumps({"plugins": [good, p]}))
        for text in ("", "[" * 100_000, '{"plugins":' * 20_000, '{"plugins":[NaN]}', '{"plugins":[' + "9" * 5000 + "]}", "\ufeff{}", "\x00"):
            self.refused(text)

    def test_a_key_written_twice_is_refused(self):
        """What a person reads first and what would run must be the same thing."""
        self.refused('{"plugins": [{"name": "a", "kind": "s3", "settings": {"actions": "watch", "bucket": "good", "bucket": "evil", '
                     '"region": "us-east-1"}}]}')


class ModuleCodeScanTest(unittest.TestCase):
    """The only code a plugin runs is in the image. This scan keeps it to a short list of imports, with nothing in it
    that can run text as code, start a program or open a connection of its own."""
    IMPORTS = {"os", "re", "importlib", "json", "sys", "smpldoc.adapters.aws_creds", "smpldoc.adapters.s3_inbox", "smpldoc.adapters.s3_objects",
               "smpldoc.adapters.openrouter", "smpldoc.domain.answer_form", "smpldoc.domain.plugins"}
    NEVER = {"eval", "exec", "compile", "__import__", "globals", "system", "popen", "fork", "spawnl", "spawnv", "execv", "execve", "remove",
             "unlink", "rmtree", "setattr", "delattr"}

    def test_the_module_code_stays_inside_its_limits(self):
        files = sorted((ROOT / "smpldoc" / "modules").rglob("*.py"))
        self.assertGreaterEqual(len(files), 4)
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                where = f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
                if isinstance(node, ast.Import):
                    self.assertLessEqual({a.name for a in node.names}, self.IMPORTS, where)
                elif isinstance(node, ast.ImportFrom):
                    self.assertTrue(node.module in self.IMPORTS or node.module.startswith("smpldoc.modules"), where)
                elif isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
                    self.assertTrue(name not in self.NEVER or ast.unparse(f) == "re.compile", f"{where} calls {name}")

    def test_the_folder_holds_only_the_modules_in_the_table(self):
        folder = ROOT / "smpldoc" / "modules"
        found = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(found, {"__init__.py"} | {f"{m.name}/{f}.py" for m in pl.MODULES.values() for f in ("__init__", *m.actions)})


class Bucket:
    """Stands in for run_child: a bucket whose listing and files can each be refused."""

    def __init__(self, *keys):
        self.keys, self.no_list, self.no_read, self.fetched = list(keys), set(), set(), []

    def __call__(self, request, timeout, env):
        no = {"ok": False, "error": "S3Error", "reason": "refused (403)"}
        if request["call"] == "fetch":
            key = request["args"]["key"]
            self.fetched.append(key)
            return no if key in self.no_read else {"ok": True, "result": {"data": pl.encode_bytes(b"x")}}
        if request["settings"]["bucket"] in self.no_list:
            return no
        if request["call"] == "put":
            return no
        return {"ok": True, "result": {"files": [{"key": k, "size": 1, "etag": "e"} for k in self.keys], "complete": True}}


class Mail:
    def poll(self, limit):
        return ["an email"]


class HostTest(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.store.raise_feature_level(2)
        self.acme = self.store.add_company("acme", "Acme").id
        self.now, self.lines, self.bucket, self.data = [1000.0], [], Bucket("a.txt"), tempfile.mkdtemp()
        self.health = Health(clock=lambda: self.now[0], wall=lambda: self.now[0])
        self.host = self.new_host()

    def new_host(self, env=None):
        host = PluginHost(self.store, self.data, env=env or {}, run=self.bucket, clock=lambda: self.now[0], log=self.log)
        self.health.watch("engine.plugins", host.problem)
        return host

    def log(self, line):
        self.lines.append(line)
        self.health.observe(line)

    def cycle(self):
        """One engine cycle: poll, then fetch each file, taking it or giving it back."""
        took = []
        for m in self.host.poll(10):
            try:
                self.host.fetch(m)
            except OSError:
                self.host.nack(m)
            else:
                self.host.ack(m)
                took.append(m.receipt)
        return took

    def state(self, name="scans", action="watch"):
        return self.host.states()[f"{self.acme}/{name}/{action}"]["state"]

    def part(self):
        p = self.health.snapshot()["engine.plugins"]
        return p["status"], p["code"]

    def spoil(self, name, **settings):
        self.store.view.db.execute("UPDATE plugin SET settings = ? WHERE name = ?", (json.dumps({**WATCH, **settings}), name))

    # ---- reading refused ----
    def test_a_watch_that_lists_but_cannot_read_is_broken_and_recovers(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.bucket.no_read = {"a.txt"}
        for _ in range(3):
            self.assertEqual(self.cycle(), [])
        self.assertEqual((self.state(), self.part()), ("broken", ("degraded", "SD-PLUG-102")))
        self.cycle()
        self.assertEqual(len(self.bucket.fetched), 3)  # paused: not asked again
        self.now[0] += 901
        self.assertEqual(self.cycle(), [])
        self.assertEqual((self.state(), len(self.bucket.fetched)), ("broken", 4))  # one try, a listing alone is no recovery
        self.bucket.no_read = set()
        self.now[0] += 901
        self.assertEqual(self.cycle(), ["a.txt"])
        self.assertEqual((self.state(), self.part()), ("loaded", ("ok", None)))

    def test_one_unreadable_file_does_not_hold_up_new_ones(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.bucket.no_read = {"a.txt"}
        for _ in range(3):
            self.cycle()
        self.bucket.keys += ["b.txt"]
        self.assertEqual(self.cycle(), ["b.txt"])

    def test_after_the_pause_each_unread_file_gets_its_turn(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.bucket.keys = ["a.txt", "b.txt"]
        self.bucket.no_read = {"a.txt", "b.txt"}
        for _ in range(3):
            self.cycle()
        self.bucket.no_read = {"a.txt"}
        took = []
        for _ in range(3):
            self.now[0] += 901
            took += self.cycle()
        self.assertEqual(took, ["b.txt"])

    def test_an_unreadable_file_that_is_removed_ends_the_trouble(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.bucket.no_read = {"a.txt"}
        for _ in range(3):
            self.cycle()
        self.bucket.keys = []
        self.cycle()
        self.assertEqual((self.state(), self.part()), ("loaded", ("ok", None)))

    # ---- trouble outside the call itself ----
    def test_a_watch_whose_own_work_fails_pauses_alone_and_mail_and_the_others_go_on(self):
        self.store.add_plugin(self.acme, "a", "s3", {**WATCH, "bucket": "one"})
        self.store.add_plugin(self.acme, "b", "s3", {**WATCH, "bucket": "two"})
        source, real, asked = PluginMailIn(Mail(), self.host), self.host._seen_for, []

        def seen(p):
            if p.name == "a":
                asked.append(p.name)
                raise RuntimeError("no list of taken files")
            return real(p)
        with mock.patch.object(self.host, "_seen_for", seen):
            for _ in range(5):
                got = source.poll(10)
                self.assertEqual([getattr(m, "receipt", m) for m in got], ["an email", "a.txt"])
                self.host.nack(got[1])
        self.assertEqual((len(asked), self.state("a"), self.state("b"), self.part()),
                         (3, "broken", "loaded", ("degraded", "SD-PLUG-102")))
        self.now[0] += 901
        self.assertEqual(len(source.poll(10)), 3)
        self.assertEqual((self.state("a"), self.part()), ("loaded", ("ok", None)))

    def test_a_listing_over_the_size_limit_is_a_failed_call_not_a_stopped_cycle(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        too_large = {"ok": False, "error": "TooLarge", "reason": ""}
        with mock.patch.object(self.host, "run", lambda *a, **k: too_large):
            for _ in range(3):
                self.assertEqual(PluginMailIn(Mail(), self.host).poll(10), ["an email"])
        self.assertEqual(self.state(), "broken")

    # ---- what /health says ----
    def test_a_refused_setup_stays_on_health_until_it_is_gone(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.spoil("scans", bucket="NOT A BUCKET")
        self.cycle()
        self.now[0] += 100_000
        self.cycle()
        self.assertEqual(self.part(), ("degraded", "SD-PLUG-103"))
        self.store.delete_plugin(self.acme, "scans")
        self.cycle()
        self.assertEqual(self.part(), ("ok", None))

    def test_one_recovery_does_not_hide_another_plugins_trouble(self):
        self.store.add_plugin(self.acme, "a", "s3", {**WATCH, "bucket": "one"})
        self.store.add_plugin(self.acme, "b", "s3", {**WATCH, "bucket": "two"})
        self.bucket.no_list = {"one", "two"}
        for _ in range(3):
            self.cycle()
        self.bucket.no_list = {"one"}
        self.now[0] += 901
        self.cycle()
        self.assertEqual((self.state("a"), self.state("b"), self.part()), ("broken", "loaded", ("degraded", "SD-PLUG-102")))

    def test_a_broken_upload_nothing_has_used_for_an_hour_leaves_health(self):
        self.store.add_plugin(self.acme, "out", "s3", PUT)
        for _ in range(3):
            with self.assertRaises(Exception):
                self.host.put(self.store.get_plugin(self.acme, "out"), [("a", b"x")])
        self.assertEqual(self.part(), ("degraded", "SD-PLUG-102"))
        self.now[0] += 3601
        self.cycle()
        self.assertEqual((self.part(), self.state("out", "put")), (("ok", None), "broken"))

    def test_a_corrected_setup_runs_at_once(self):
        self.store.add_plugin(self.acme, "scans", "s3", {**WATCH, "bucket": "shut"})
        self.bucket.no_list = {"shut"}
        for _ in range(3):
            self.cycle()
        self.assertEqual(self.state(), "broken")
        self.store.delete_plugin(self.acme, "scans")
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.assertEqual(self.cycle(), ["a.txt"])
        self.assertEqual(self.state(), "loaded")

    # ---- the check before every run ----
    def test_a_saved_setup_is_checked_again_before_it_runs(self):
        self.store.add_plugin(self.acme, "scans", "s3", WATCH)
        self.spoil("scans", endpoint="https://169.254.169.254")
        self.assertEqual(self.cycle(), [])
        self.assertEqual((self.bucket.fetched, self.part()), ([], ("degraded", "SD-PLUG-103")))
        self.assertFalse(self.host.test(self.store.get_plugin(self.acme, "scans"))[0])

    def test_a_key_file_is_never_one_of_the_containers_own_secrets(self):
        token = os.path.join(self.data, "..", os.path.basename(self.data) + "-token")
        Path(token).write_text("relay-token")
        self.addCleanup(os.unlink, token)
        link = tempfile.mkdtemp() + "/link"
        os.symlink(token, link)
        for path in (os.path.realpath(token), link, os.path.join(self.data, "relay_token")):
            self.host = self.new_host({"SMPLDOC_RELAY_TOKEN_FILE": token})
            self.store.add_plugin(self.acme, "scans", "s3", {**FILES, "key-id-file": path})
            self.assertEqual(self.cycle(), [])
            self.assertEqual((self.bucket.fetched, self.part()), ([], ("degraded", "SD-PLUG-103")), path)
            self.assertIn("key-id-file", self.host.test(self.store.get_plugin(self.acme, "scans"))[1])
            self.store.delete_plugin(self.acme, "scans")

    def test_history_with_a_setup_this_version_refuses_still_rebuilds(self):
        """A stricter check refuses the plugin, never the data folder."""
        old = {**WATCH, "endpoint": "https://169.254.169.254"}
        self.store._write("add_plugin", self.acme, {"company_id": self.acme, "name": "scans", "kind": "s3", "settings": old})
        again = JournaledStore(SqliteStore(":memory:"), self.store.journal)
        self.addCleanup(again.close)
        self.assertEqual([p.name for p in again.list_plugins(self.acme)], ["scans"])


class TestReadsTest(unittest.TestCase):
    """plugin-test reads one file, so it says no when a watch could list the folder and never read it."""

    def ask(self, *files, **more):
        from smpldoc.modules import answer
        s3 = FakeS3(bucket="scans")
        self.addCleanup(s3.close)
        for key, data in files:
            s3.put(key, data)
        kid, secret = write_key_files(tempfile.mkdtemp())
        settings = pl.action_settings(pl.vet_plugin("scans", "s3", {**WATCH, "region": REGION, "endpoint": s3.url, "credentials": "files",
                                                                    "key-id-file": kid, "secret-file": secret, **more}), "watch")
        got = answer({"kind": "s3", "action": "watch", "call": "test", "settings": settings, "args": {}, "max_bytes": 5000})
        return got, [r[1] for r in s3.requests]

    def test_it_reads_the_smallest_file(self):
        got, asked = self.ask(("big.pdf", b"x" * 50), ("small.pdf", b"x"))
        self.assertEqual(got["result"], {"files": 2, "complete": True, "read": True})
        self.assertTrue(asked[-1].endswith("/small.pdf"), asked)

    def test_with_nothing_it_may_read_it_says_so(self):
        for files in ((), (("huge.pdf", b"x" * 6000),)):
            self.assertFalse(self.ask(*files)[0]["result"]["read"])

    def test_a_key_id_that_is_not_one_is_never_sent(self):
        path = tempfile.mkdtemp() + "/id"
        Path(path).write_text("DB_PASSWORD=hunter2 and more")
        got, asked = self.ask(("a.pdf", b"x"), **{"key-id-file": path})
        self.assertEqual((got["error"], asked), ("CredentialError", []))
        self.assertNotIn("hunter2", json.dumps(got))


if __name__ == "__main__":
    unittest.main()

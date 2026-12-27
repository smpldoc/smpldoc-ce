"""Plugins (docs/PLUGINS.md): a management layer that checks, tests and loads typed plugin setups, and the
s3 module's watch action (docs/modules/s3.md), which turns new files in a bucket folder into jobs.

The manager holds no feature code. A module is a schema plus a small file per action; every call into an
action runs in its own short-lived process with a time limit, so one that crashes or hangs costs that call only.
Setups are written here in the form from before modules (`s3-watch`), which is still read; test_modules.py
covers the module form."""
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from unittest import mock

from smpldoc.domain import levels
from smpldoc.domain import plugins as pl
from smpldoc.domain.levels import FeatureLevelTooLow
from smpldoc.domain.models import Inbound
from smpldoc.adapters.relay_pull import RelayError
from smpldoc.plugin_host import PluginHost, PluginMailIn, SeenFiles, run_child
from smpldoc.domain.plugins import action_settings
from tests.contracts import journaled
from tests.fake_s3 import ACCESS, REGION, SECRET, FakeS3, write_credentials_file, write_key_files

GOOD = {"bucket": "scans", "region": "us-east-1"}


def level_two(store):
    store.raise_feature_level(2)
    return store


class SettingsTest(unittest.TestCase):
    def test_the_watch_action_has_its_typed_settings(self):
        m = pl.MODULES["s3"]
        self.assertEqual(set(m.properties), {"provider", "bucket", "region", "account", "endpoint", "credentials", "key-id-file", "secret-file"})
        self.assertEqual(m.actions["watch"].direction, "in")
        self.assertEqual(set(m.actions["watch"].properties), {"folder", "match"})

    def test_good_settings_get_their_defaults(self):
        self.assertEqual(pl.validate_plugin("scans", "s3-watch", GOOD),
                         {"bucket": "scans", "region": "us-east-1", "actions": "watch", "watch.folder": "", "watch.match": "",
                          "credentials": "platform"})

    def test_a_full_setup(self):
        s = pl.validate_plugin("r2-drop", "s3-watch", {
            "bucket": "drop", "region": "auto", "endpoint": "https://acct.r2.cloudflarestorage.com", "folder": "in/scans/",
            "match": r"^PO-\d+\.pdf$", "credentials": "files", "key-id-file": "/run/secrets/r2_id",
            "secret-file": "/run/secrets/r2_secret"})
        self.assertEqual(s["watch.folder"], "in/scans/")
        self.assertEqual(s["credentials"], "files")

    def test_mistakes_are_refused_with_a_reason(self):
        bad = [
            ("Bad Name", "s3-watch", GOOD, "name"),
            ("scans", "ftp-watch", GOOD, "kind"),
            ("scans", "s3-watch", {"bucket": "scans"}, "region"),
            ("scans", "s3-watch", {**GOOD, "bukcet": "x"}, "bukcet"),  # a typo is an error, never ignored
            ("scans", "s3-watch", {**GOOD, "bucket": "No_Such"}, "bucket"),
            ("scans", "s3-watch", {**GOOD, "endpoint": "http://storage.example.test"}, "https"),
            ("scans", "s3-watch", {**GOOD, "endpoint": "https://user:pw@storage.example.test"}, "password"),
            ("scans", "s3-watch", {**GOOD, "folder": "in"}, "folder"),
            ("scans", "s3-watch", {**GOOD, "folder": "in/../x/"}, "folder"),
            ("scans", "s3-watch", {**GOOD, "folder": "/in/"}, "folder"),
            ("scans", "s3-watch", {**GOOD, "match": "(a+)+$"}, "match"),
            ("scans", "s3-watch", {**GOOD, "match": "(unclosed"}, "match"),
            ("scans", "s3-watch", {**GOOD, "credentials": "files"}, "key-id-file"),
            ("scans", "s3-watch", {**GOOD, "credentials": "files", "key-id-file": "id", "secret-file": "/s"}, "absolute"),
            ("scans", "s3-watch", {**GOOD, "key-id-file": "/a", "secret-file": "/b"}, "credentials=files"),
            ("scans", "s3-watch", {**GOOD, "region": 5}, "region"),
            ("scans", "s3-watch", "bucket=x", "settings"),
        ]
        for name, kind, settings, word in bad:
            with self.subTest(name=name, settings=settings):
                with self.assertRaises(pl.PluginError) as e:
                    pl.validate_plugin(name, kind, settings)
                self.assertIn(word, str(e.exception))

    def test_command_line_settings_are_read_as_key_value_pairs(self):
        self.assertEqual(pl.parse_settings(["bucket=scans", "region=us-east-1", "match=^a=b$"]),
                         {"bucket": "scans", "region": "us-east-1", "match": "^a=b$"})
        for bad in (["bucket"], ["=x"], ["bucket=a", "bucket=b"]):
            with self.assertRaises(pl.PluginError, msg=bad):
                pl.parse_settings(bad)

    def test_an_import_file_is_checked_whole_before_anything_is_added(self):
        good = {"plugins": [{"name": "scans", "kind": "s3-watch", "settings": GOOD}]}
        self.assertEqual(pl.parse_import(json.dumps(good)), [("scans", "s3", pl.validate_plugin("scans", "s3-watch", GOOD))])
        for bad, word in ((good | {"extra": 1}, "plugins"), ({"plugins": [{"name": "scans", "kind": "s3-watch"}]}, "settings"),
                          ({"plugins": [good["plugins"][0], good["plugins"][0]]}, "twice"), ({"plugins": [
                              {"name": "a", "kind": "s3-watch", "settings": {"bucket": "x"}}]}, "plugin 1 (a)")):
            with self.assertRaises(pl.PluginError) as e:
                pl.parse_import(json.dumps(bad))
            self.assertIn(word, str(e.exception))
        with self.assertRaises(pl.PluginError):
            pl.parse_import("not json")

    def test_which_files_a_watch_takes(self):
        self.assertTrue(pl.wanted("in/PO-1.pdf", "in/", r"^PO-\d+\.pdf$"))
        self.assertFalse(pl.wanted("in/notes.txt", "in/", r"^PO-\d+\.pdf$"))
        self.assertFalse(pl.wanted("in/", "in/", ""))  # a folder marker is not a file
        self.assertFalse(pl.wanted("in/sub/PO-1.pdf", "in/", ""))  # only the folder itself, not below it
        self.assertTrue(pl.wanted("in/anything", "in/", ""))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.store = journaled()
        self.addCleanup(self.store.close)
        self.a = self.store.add_company("acme", "Acme")
        self.b = self.store.add_company("beta", "Beta")

    def test_a_plugin_needs_feature_level_two(self):
        self.assertGreaterEqual(levels.MAX_LEVEL, 2)
        with self.assertRaises(FeatureLevelTooLow):
            self.store.add_plugin(self.a.id, "scans", "s3-watch", GOOD)

    def test_plugins_are_named_scoped_checked_and_journaled(self):
        level_two(self.store)
        p = self.store.add_plugin(self.a.id, "scans", "s3-watch", GOOD)
        self.assertEqual((p.name, p.kind, p.settings["watch.folder"]), ("scans", "s3", ""))
        self.assertEqual(self.store.get_plugin(self.a.id, "scans"), p)
        self.assertIsNone(self.store.get_plugin(self.b.id, "scans"))
        self.assertEqual([x.name for x in self.store.list_plugins(self.a.id)], ["scans"])
        self.assertEqual([x.name for x in self.store.list_plugins()], ["scans"])  # every company: for the container
        with self.assertRaises(ValueError):
            self.store.add_plugin(self.a.id, "scans", "s3-watch", GOOD)
        with self.assertRaises(pl.PluginError):
            self.store.add_plugin(self.a.id, "other", "s3-watch", {"bucket": "x"})
        self.assertTrue(self.store.delete_plugin(self.a.id, "scans"))
        self.assertFalse(self.store.delete_plugin(self.a.id, "scans"))
        types = [e["type"] for e in self.store.journal.read()]
        self.assertIn("plugin.added", types)
        self.assertIn("plugin.deleted", types)

    def test_a_replay_gives_the_same_plugins(self):
        from smpldoc.adapters.sqlite_store import SqliteStore
        from smpldoc.domain.journaled_store import replay_into
        level_two(self.store)
        self.store.add_plugin(self.a.id, "scans", "s3-watch", GOOD)
        view = SqliteStore(":memory:")
        self.addCleanup(view.close)
        replay_into(view, self.store.journal.read())
        self.assertEqual(view.list_plugins(self.a.id), self.store.list_plugins(self.a.id))


class ChildTest(unittest.TestCase):
    """The real child process against a local fake S3."""

    def setUp(self):
        self.s3 = FakeS3(bucket="scans")
        self.addCleanup(self.s3.close)
        self.tmp = tempfile.mkdtemp()
        kid, secret = write_key_files(self.tmp)
        self.settings = action_settings(pl.validate_plugin("scans", "s3-watch", {
            "bucket": "scans", "region": REGION, "endpoint": self.s3.url, "folder": "in/", "match": r"\.pdf$",
            "credentials": "files", "key-id-file": kid, "secret-file": secret}), "watch")

    def call(self, call, args=None, timeout=20):
        return run_child({"kind": "s3", "action": "watch", "call": call, "settings": self.settings, "args": args or {},
                          "max_bytes": 1000}, timeout=timeout, env={})

    def test_list_fetch_and_test(self):
        self.s3.put("in/a.pdf", b"%PDF-1 a")
        self.s3.put("in/b.txt", b"not this")
        self.s3.put("in/sub/c.pdf", b"not below")
        self.s3.put("other/d.pdf", b"not elsewhere")
        listed = self.call("list")
        self.assertTrue(listed["ok"], listed)
        self.assertEqual([(f["key"], f["size"]) for f in listed["result"]["files"]], [("in/a.pdf", 8)])
        self.assertTrue(listed["result"]["files"][0]["etag"])
        self.assertTrue(listed["result"]["complete"])
        got = self.call("fetch", {"key": "in/a.pdf"})
        self.assertEqual(pl.decode_bytes(got["result"]["data"]), b"%PDF-1 a")
        self.assertEqual(self.call("test")["result"], {"files": 1, "complete": True, "read": True})

    def test_the_platform_keys_can_come_from_a_shared_credentials_file(self):
        self.s3.put("in/a.pdf", b"%PDF")
        settings = {k: v for k, v in self.settings.items() if not k.endswith("-file")} | {"credentials": "platform"}
        env = {"AWS_SHARED_CREDENTIALS_FILE": write_credentials_file(self.tmp), "SMPLDOC_RELAY_TOKEN": "not-for-plugins"}
        answer = run_child({"kind": "s3", "action": "watch", "call": "test", "settings": settings, "args": {}, "max_bytes": 1000},
                           timeout=20, env=env)
        self.assertEqual(answer.get("result"), {"files": 1, "complete": True, "read": True}, answer)

    def test_a_plugin_process_sees_only_the_settings_it_may(self):
        from smpldoc.plugin_host import CHILD_ENV
        self.assertIn("AWS_SHARED_CREDENTIALS_FILE", CHILD_ENV)
        self.assertIn("AWS_PROFILE", CHILD_ENV)
        self.assertFalse([k for k in CHILD_ENV if k.startswith("SMPLDOC")])

    def test_a_file_over_the_limit_is_refused_as_too_large(self):
        self.s3.put("in/big.pdf", b"x" * 2000)
        answer = self.call("fetch", {"key": "in/big.pdf"})
        self.assertEqual((answer["ok"], answer["error"]), (False, "TooLarge"))

    def test_wrong_keys_are_a_clear_failure(self):
        with open(self.settings["secret-file"], "w") as f:
            f.write("wrong")
        answer = self.call("list")
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["error"], "S3Error")
        self.assertIn("403", answer["reason"])
        self.assertNotIn("wrong", json.dumps(answer))

    def test_a_hang_is_ended_by_the_time_limit(self):
        self.s3.hang = 5
        self.s3.server.handle_error = lambda *a: None  # the killed child leaves the fake a closed socket to answer
        started = time.monotonic()
        answer = self.call("list", timeout=1)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual((answer["ok"], answer["error"]), (False, "TimedOut"))

    def test_a_plugin_that_uses_too_much_memory_ends_alone(self):
        from unittest import mock
        import smpldoc.plugin_host as host
        with mock.patch.object(host, "MEMORY_BYTES", 64 << 20):  # far below what reading the request needs
            answer = run_child({"kind": "s3", "action": "watch", "call": "list", "settings": self.settings, "args": {},
                                "max_bytes": 10, "pad": "x" * (80 << 20)}, timeout=20, env={})
        self.assertEqual((answer["ok"], answer["error"]), (False, "Crashed"))

    def test_a_process_that_cannot_start_is_a_failed_call(self):
        for error in (BlockingIOError(11, "no process left"), OSError(12, "no memory left")):
            with mock.patch("smpldoc.plugin_host.subprocess.run", side_effect=error):
                self.assertEqual(run_child({"kind": "s3"}, env={})["error"], "NotStarted")

    def test_an_unknown_module_action_or_call_never_runs(self):
        for request in ({"kind": "nope", "action": "watch", "call": "list"}, {"kind": "s3", "action": "watch", "call": "delete"},
                        {"kind": "s3", "action": "nope", "call": "list"}, {"kind": "s3-watch", "action": "list"},
                        {"kind": "s3", "action": "__init__", "call": "client"}):
            answer = run_child({**request, "settings": self.settings, "args": {}, "max_bytes": 10}, timeout=10, env={})
            self.assertEqual((answer["ok"], answer["error"]), (False, "Refused"), request)


class KindInProcessTest(unittest.TestCase):
    """The same action code as ChildTest, called in this process, so each answer and error is checked closely."""

    def setUp(self):
        self.s3 = FakeS3(bucket="scans")
        self.addCleanup(self.s3.close)
        self.tmp = tempfile.mkdtemp()
        kid, secret = write_key_files(self.tmp)
        self.settings = action_settings(pl.validate_plugin("scans", "s3-watch", {
            "bucket": "scans", "region": REGION, "endpoint": self.s3.url, "folder": "in/", "credentials": "files",
            "key-id-file": kid, "secret-file": secret}), "watch")

    def ask(self, call, args=None, settings=None, max_bytes=1000):
        from smpldoc.modules import answer
        return answer({"kind": "s3", "action": "watch", "call": call, "settings": settings or self.settings, "args": args or {},
                       "max_bytes": max_bytes})

    def test_answers(self):
        self.s3.put("in/a.pdf", b"A")
        self.s3.put("in/b.txt", b"B")
        self.assertEqual([f["key"] for f in self.ask("list")["result"]["files"]], ["in/a.pdf", "in/b.txt"])
        self.assertEqual(pl.decode_bytes(self.ask("fetch", {"key": "in/b.txt"})["result"]["data"]), b"B")
        self.assertEqual(self.ask("test")["result"], {"files": 2, "complete": True, "read": True})

    def test_only_watched_files_are_fetched(self):
        self.s3.put("other/x.pdf", b"X")
        answer = self.ask("fetch", {"key": "other/x.pdf"})
        self.assertEqual((answer["ok"], answer["error"], answer["reason"]), (False, "ValueError", ""))  # class only

    def test_a_file_gone_since_the_listing(self):
        answer = self.ask("fetch", {"key": "in/gone.pdf"})
        self.assertEqual((answer["ok"], answer["error"]), (False, "S3Error"))
        self.assertIn("gone", answer["reason"])

    def test_unreadable_key_files(self):
        answer = self.ask("list", settings={**self.settings, "secret-file": "/nonexistent/secret"})
        self.assertEqual((answer["error"], answer["reason"]), ("CredentialError", "a key file could not be read"))

    def test_a_small_size_limit_is_for_files_not_for_the_listing(self):
        for i in range(40):
            self.s3.put(f"in/more-{i}.pdf", b"x")
        answer = self.ask("list", max_bytes=1000)
        self.assertTrue(answer["ok"], answer)
        self.assertGreaterEqual(len(answer["result"]["files"]), 40)

    def test_a_long_folder_is_listed_in_part(self):
        from smpldoc.modules.s3 import watch
        for i in range(4):
            self.s3.put(f"in/{i}.pdf", b"x")
        self.s3.put("in/bad\\name.pdf", b"x")
        with mock.patch.object(watch, "MAX_LISTED", 3):
            listed = self.ask("list")["result"]
        self.assertFalse(listed["complete"])
        self.assertEqual(len(listed["files"]), 3)
        rest = self.ask("list", {"after": listed["next"]})["result"]
        self.assertTrue(rest["complete"])
        self.assertEqual([f["key"] for f in listed["files"] + rest["files"]], [f"in/{i}.pdf" for i in range(4)])
        listed = self.ask("list")["result"]
        self.assertNotIn("in/bad\\name.pdf", [f["key"] for f in listed["files"]])  # a key it could not fetch safely

    def test_the_platform_role_is_read_from_the_environment(self):
        from unittest import mock
        settings = {k: v for k, v in self.settings.items() if not k.endswith("-file")} | {"credentials": "platform"}
        self.s3.put("in/a.pdf", b"A")
        with mock.patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": ACCESS, "AWS_SECRET_ACCESS_KEY": SECRET}):
            self.assertEqual(self.ask("test", settings=settings)["result"]["files"], 1)

    def test_serve_reads_stdin_and_writes_one_answer(self):
        import io
        import sys
        from unittest import mock
        from smpldoc.modules import serve
        request = json.dumps({"kind": "nope", "action": "list", "settings": {}, "args": {}, "max_bytes": 1}).encode()
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(request))), mock.patch.object(sys, "stdout", out):
            serve(1000)
        self.assertEqual(json.loads(out.getvalue())["error"], "Refused")


class FakeChild:
    """Stands in for run_child: answers from a script per call, and records each one."""

    def __init__(self, files=(), data=None):
        self.files, self.data, self.calls, self.fail, self.page = list(files), data or {}, [], None, 10_000

    def __call__(self, request, timeout, env):
        self.calls.append(request)
        if self.fail:
            return {"ok": False, "error": self.fail, "reason": "it broke"}
        if request["call"] in ("list", "test"):
            files = [f for f in self.files if f["bucket"] == request["settings"]["bucket"]]
            files = [{k: v for k, v in f.items() if k != "bucket"} for f in files]
            if request["call"] == "list":
                files = sorted((f for f in files if f["key"] > request["args"].get("after", "")), key=lambda f: f["key"])
                part = files[:self.page]
                return {"ok": True, "result": {"files": part, "complete": part == files, "next": part[-1]["key"] if part else ""}}
            return {"ok": True, "result": {"files": files, "complete": True} if request["call"] == "list"
                    else {"files": len(files), "complete": True, "read": True}}
        data = self.data[request["args"]["key"]]
        if len(data) > request["max_bytes"]:
            return {"ok": False, "error": "TooLarge", "reason": "larger than allowed"}
        return {"ok": True, "result": {"data": pl.encode_bytes(data)}}


def file(key, data=b"x", etag="e1", bucket="scans"):
    return {"bucket": bucket, "key": key, "size": len(data), "etag": etag}


class HostTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.store = level_two(journaled())
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")
        self.lines, self.now = [], [1000.0]
        self.child = FakeChild([file("in/a.pdf", b"AAA")], {"in/a.pdf": b"AAA"})
        self.store.add_plugin(self.acme.id, "scans", "s3-watch", {**GOOD, "folder": "in/"})
        self.host = PluginHost(self.store, self.data, env={}, log=self.lines.append, run=self.child,
                               clock=lambda: self.now[0], max_bytes=100)

    def codes(self):
        return [line.get("code") for line in self.lines if line.get("code")]

    def test_a_new_file_becomes_one_message_for_its_company(self):
        [m] = self.host.poll(10)
        self.assertIsInstance(m, Inbound)
        self.assertTrue(m.id.startswith("plugin:"))
        self.assertEqual((m.sender, m.recipient, m.verdict, m.size, m.receipt),
                         ("scans@plugins.smpldoc.invalid", "acme@plugins.smpldoc.invalid", "pass", 3, "in/a.pdf"))
        raw = self.host.fetch(m)
        from smpldoc.domain.intake import parse_mail
        mail = parse_mail(raw)
        self.assertEqual(mail.subject, "in/a.pdf")
        self.assertEqual([(p.filename, p.content_type, p.data) for p in mail.parts], [("a.pdf", "application/pdf", b"AAA")])
        self.assertTrue(mail.message_id)
        self.assertEqual(parsedate_to_datetime(message_from_bytes(raw)["Date"]), datetime(1970, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.host.fetch(m), raw)  # the same file is always the same bytes
        self.assertEqual(parse_mail(self.host.fetch(m)).message_id, mail.message_id)  # the same file, the same id
        self.assertEqual(self.host.poll(10), [])  # in flight: not handed out twice
        self.host.ack(m)
        self.assertEqual(self.host.poll(10), [])  # seen: never again

    def test_a_changed_file_is_a_new_job_and_a_nack_gives_it_back(self):
        [m] = self.host.poll(10)
        self.host.nack(m)
        [again] = self.host.poll(10)
        self.assertEqual(again.id, m.id)
        self.host.ack(again)
        self.child.files = [file("in/a.pdf", b"AAA", etag="e2")]
        [changed] = self.host.poll(10)
        self.assertNotEqual(changed.id, m.id)

    def test_seen_files_survive_a_restart(self):
        [m] = self.host.poll(10)
        self.host.ack(m)
        host = PluginHost(self.store, self.data, env={}, log=self.lines.append, run=self.child, clock=lambda: self.now[0])
        self.assertEqual(host.poll(10), [])

    def test_the_limit_is_kept(self):
        self.child.files = [file(f"in/{i}.pdf") for i in range(5)]
        self.assertEqual(len(self.host.poll(2)), 2)

    def test_every_file_of_a_very_long_folder_is_taken(self):
        self.child.files = [file(f"in/{i:03}.pdf") for i in range(25)]
        self.child.page = 10  # the folder is listed in parts, and a part is left only once its files are taken
        taken = []
        for _ in range(12):
            for m in self.host.poll(4):
                taken.append(m.receipt)
                self.host.ack(m)
        self.assertEqual(taken, [f"in/{i:03}.pdf" for i in range(25)])
        self.child.files.insert(0, file("in/000-new.pdf"))  # sorts into the first part, while the watch may be at the last
        got = [m.receipt for _ in range(4) for m in self.host.poll(4)]
        self.assertEqual(got, ["in/000-new.pdf"])

    def test_a_file_of_another_part_is_not_forgotten_and_a_deleted_one_is(self):
        self.child.files = [file(f"in/{i}.pdf") for i in range(5)]
        self.child.page = 2
        for _ in range(9):
            for m in self.host.poll(10):
                self.host.ack(m)
        self.assertEqual(len(SeenFiles(self.data, self.acme.id, "scans").files), 5)
        del self.child.files[0]
        for _ in range(4):
            self.assertEqual(self.host.poll(10), [])
        self.assertEqual(sorted(SeenFiles(self.data, self.acme.id, "scans").files), [f"in/{i}.pdf" for i in range(1, 5)])

    def slow(self, *calls):
        """The bucket hangs in these calls until the event is set."""
        go, real = threading.Event(), self.host.run

        def run(request, timeout, env):
            if request["call"] in calls:
                go.wait(10)
            return real(request, timeout, env)
        self.host.run, self.host.grace = run, 0.05
        self.addCleanup(go.set)
        return go

    def until(self, what):
        end = time.monotonic() + 5
        while not (got := what()):
            self.assertLess(time.monotonic(), end, "nothing came")
            time.sleep(0.01)
        return got

    def test_a_bucket_that_hangs_while_listing_holds_up_nothing(self):
        go, began = self.slow("list"), time.monotonic()
        for _ in range(5):
            self.assertEqual(self.host.poll(10), [])
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual((self.codes(), len(self.child.calls)), ([], 0))  # one call, still running, not five
        go.set()
        [m] = self.until(lambda: self.host.poll(10))
        self.assertEqual((m.receipt, len(self.child.calls)), ("in/a.pdf", 1))  # its answer was used, not asked for again

    def test_a_file_that_takes_long_comes_when_it_is_there(self):
        self.child.files.append(file("in/b.pdf"))
        self.child.data["in/b.pdf"] = b"B"
        go = self.slow("fetch")
        for m in self.host.poll(10):
            with self.assertRaises(OSError):  # the runner gives it back, without a strike
                self.host.fetch(m)
            self.host.nack(m)
        self.assertEqual(self.host.poll(10), [])  # nothing new is asked of a bucket that is not answering
        go.set()
        got = {}

        def take():
            for m in self.host.poll(10):
                try:
                    got[m.receipt] = self.host.fetch(m)
                    self.host.ack(m)
                except OSError:
                    self.host.nack(m)
            return len(got) == 2
        self.until(take)
        self.assertIn(b"QUFB", got["in/a.pdf"])  # each file with its own bytes
        self.assertEqual([c["args"]["key"] for c in self.child.calls if c["call"] == "fetch"], ["in/a.pdf", "in/b.pdf"])
        self.assertEqual(self.codes(), [])

    def test_a_bucket_that_never_answers_is_still_marked_broken(self):
        self.child.fail = "TimedOut"
        self.host.run, real = (lambda *a, **k: (time.sleep(0.02), real(*a, **k))[1]), self.host.run
        self.host.grace = 0.001
        self.until(lambda: self.host.poll(10) or "SD-PLUG-102" in self.codes())
        self.assertEqual(self.codes(), ["SD-PLUG-101", "SD-PLUG-101", "SD-PLUG-102"])

    def test_a_file_that_grew_past_the_limit_is_refused_as_too_large(self):
        from smpldoc.domain.errors import MessageTooLarge
        self.child.data["in/a.pdf"] = b"x" * 500
        [m] = self.host.poll(10)
        with self.assertRaises(MessageTooLarge):
            self.host.fetch(m)

    def test_a_failing_plugin_breaks_after_three_tries_and_the_rest_go_on(self):
        self.store.add_plugin(self.acme.id, "other", "s3-watch", {"bucket": "other", "region": "us-east-1"})
        self.child.files.append(file("o.pdf", bucket="other"))
        self.child.data["o.pdf"] = b"x"
        broken = {"scans"}
        real = self.child.__call__

        def flaky(request, timeout, env):
            if request["settings"]["bucket"] == "scans" and "scans" in broken:
                return {"ok": False, "error": "S3Error", "reason": "the bucket answered 500"}
            return real(request, timeout, env)
        self.host.run = flaky
        for _ in range(3):
            got = self.host.poll(10)
            self.assertEqual([m.receipt for m in got], ["o.pdf"])  # the other plugin keeps working
            for m in got:
                self.host.nack(m)
        self.assertEqual(self.codes(), ["SD-PLUG-101", "SD-PLUG-101", "SD-PLUG-102"])
        state = self.host.states()[f"{self.acme.id}/scans/watch"]
        self.assertEqual((state["state"], state["code"]), ("broken", "SD-PLUG-102"))
        calls = len(self.child.calls)
        self.host.poll(10)  # broken: left alone until the pause ends
        self.assertEqual(len([c for c in self.child.calls[calls:] if c["settings"]["bucket"] == "scans"]), 0)
        broken.clear()
        self.now[0] += 901
        self.assertIn("in/a.pdf", [m.receipt for m in self.host.poll(10)])
        self.assertEqual(self.host.states()[f"{self.acme.id}/scans/watch"]["state"], "loaded")
        self.assertEqual(self.lines[-1]["event"], "plugin.recovered")

    def test_states_are_written_for_the_commands_to_read(self):
        self.host.poll(10)
        with open(os.path.join(self.data, "plugins", "state.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved[f"{self.acme.id}/scans/watch"]["state"], "loaded")
        self.assertNotIn("in/a.pdf", json.dumps(saved))  # names and codes only, never a file name

    def test_settings_a_newer_check_refuses_are_shown_and_never_run(self):
        self.store.view.db.execute("UPDATE plugin SET settings = ? WHERE name = 'scans'",
                                   (json.dumps({**GOOD, "folder": "../", "match": "", "credentials": "platform"}),))
        self.assertEqual(self.host.poll(10), [])
        self.assertEqual(self.child.calls, [])
        self.assertEqual(self.host.states()[f"{self.acme.id}/scans"]["state"], "refused")
        self.assertEqual(self.codes(), ["SD-PLUG-103"])
        self.host.poll(10)
        self.assertEqual(self.codes(), ["SD-PLUG-103"])  # said once

    def test_a_test_call_reports_without_touching_the_state(self):
        self.assertEqual(self.host.test(self.store.get_plugin(self.acme.id, "scans")), (True, "watch sees 1 matching file in s3://scans/in/ and can read them"))
        self.child.fail = "S3Error"
        ok, why = self.host.test(self.store.get_plugin(self.acme.id, "scans"))
        self.assertFalse(ok)
        self.assertIn("it broke", why)


class SeenFilesTest(unittest.TestCase):
    def test_forgets_files_gone_from_a_complete_listing(self):
        d = tempfile.mkdtemp()
        seen = SeenFiles(d, "c1", "scans")
        seen.add("a", "e1")
        seen.add("b", "e1")
        seen.keep_only({"a"})
        self.assertTrue(SeenFiles(d, "c1", "scans").has("a", "e1"))
        self.assertFalse(SeenFiles(d, "c1", "scans").has("b", "e1"))
        self.assertFalse(SeenFiles(d, "c1", "scans").has("a", "e2"))


class MailInTest(unittest.TestCase):
    def test_the_mail_source_and_the_plugins_are_one_source_to_the_runner(self):
        from smpldoc.adapters.memory import MemoryMailIn
        base = MemoryMailIn()
        mail = PluginMailIn(base, host=None)
        self.assertEqual(mail.poll(5), [])
        base.waiting = 7
        self.assertEqual(mail.waiting, 7)  # metrics read the relay's queue through it

    def test_while_the_mail_source_is_down_the_plugins_files_are_still_taken_and_the_trouble_is_still_said(self):
        class Down:
            up = False

            def poll(self, limit):
                if not self.up:
                    raise RelayError("relay unreachable")
                return ["an email"]

        class Host:
            def poll(self, limit):
                return ["a file"]
        base = Down()
        mail = PluginMailIn(base, Host())
        self.assertEqual(mail.poll(5), ["a file"])
        self.assertIsInstance(mail.trouble, RelayError)
        base.up = True
        self.assertEqual(mail.poll(5), ["an email", "a file"])
        self.assertIsNone(mail.trouble)

    def test_with_nothing_from_a_plugin_the_mail_sources_trouble_is_raised_at_once(self):
        class Down:
            def poll(self, limit):
                raise RelayError("relay unreachable")

        class Host:
            def poll(self, limit):
                return []
        with self.assertRaises(RelayError):
            PluginMailIn(Down(), Host()).poll(5)


class EndToEndTest(unittest.TestCase):
    """A file dropped in a watched folder becomes a job, read and routed like mail."""

    def test_a_dropped_file_becomes_a_ready_job(self):
        from smpldoc.adapters.fs_blob import FileBlob
        from smpldoc.adapters.memory import MemoryMailIn
        from smpldoc.adapters.plain_text import PlainTextExtractor
        from smpldoc.domain.models import Condition
        from smpldoc.domain.runner import Runner
        s3 = FakeS3(bucket="scans")
        self.addCleanup(s3.close)
        tmp = tempfile.mkdtemp()
        kid, secret = write_key_files(tmp)
        store = level_two(journaled())
        self.addCleanup(store.close)
        acme = store.add_company("acme", "Acme")
        store.add_plugin(acme.id, "scans", "s3-watch", {"bucket": "scans", "region": REGION, "endpoint": s3.url,
                                                         "folder": "in/", "credentials": "files", "key-id-file": kid,
                                                         "secret-file": secret})
        store.add_rule(acme.id, "From the scanner", "hold", "", [Condition("from", "^scans@"), Condition("subject", "^in/")])
        s3.put("in/note.txt", b"Invoice: 4471\n")
        host = PluginHost(store, tmp, env={}, log=lambda line: None)
        runner = Runner(PluginMailIn(MemoryMailIn(), host), store, FileBlob(os.path.join(tmp, "blobs")), PlainTextExtractor())
        runner.run_once()
        [job] = store.list_jobs(acme.id)
        self.assertEqual((job.status, job.subject, job.sender), ("held", "in/note.txt", "scans@plugins.smpldoc.invalid"))
        self.assertEqual([(v.name, v.value) for v in store.list_field_values(acme.id, job.id)][:2], [("invoice", "4471"), ("smpldoc.type", "bill")])
        runner.run_once()
        self.assertEqual(len(store.list_jobs(acme.id)), 1)  # taken once

        class Down(MemoryMailIn):
            def poll(self, limit):
                raise RelayError("relay unreachable")
        s3.put("in/late.txt", b"Invoice: 4472\n")
        runner.mail = PluginMailIn(Down(), host)
        with self.assertRaises(RelayError) as caught:
            runner.run_once()  # the job is made first, then the relay's trouble is said as always
        self.assertEqual((len(store.list_jobs(acme.id)), caught.exception.summary.completed), (2, 1))


if __name__ == "__main__":
    unittest.main()

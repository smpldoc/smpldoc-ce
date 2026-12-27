"""The s3 module's put action (docs/modules/s3.md): a rule's send move can name a plugin with put on, which writes
the job's files, and optionally its values, to a bucket at a path built from fixed placeholders. Setups are
written here in the form from before modules (`s3-put`), which is still read.

The path is built in the container from a template the operator wrote, with every placeholder cleaned to a
safe path piece; the child process only writes the keys it is given, so a file name can never climb out of
the folder the template names."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from smpldoc.domain import plugins as pl
from smpldoc.domain.errors import RuleTimeout
from smpldoc.domain.models import Condition
from smpldoc.plugin_host import PluginBroken, PluginFailed, PluginHost, PluginRefused, run_child
from tests.contracts import journaled
from tests.fake_s3 import REGION, FakeS3, write_key_files

BASE = {"bucket": "archive", "region": "us-east-1"}
FIELDS = {"company": "acme", "job": "j1", "created": "2026-12-16T10:20:30Z", "plugin": "archive"}


def level_two(store):
    store.raise_feature_level(2)
    return store


class SettingsTest(unittest.TestCase):
    def test_put_is_an_out_action_with_defaults(self):
        a = pl.MODULES["s3"].actions["put"]
        self.assertEqual((a.direction, a.calls), ("out", ("put", "test")))
        s = pl.validate_plugin("archive", "s3-put", BASE)
        self.assertEqual((s["put.path"], s["put.files"], s["put.values"], s["credentials"]),
                         ("{company}/{date}/{job}/{file}", "", "none", "platform"))

    def test_good_templates(self):
        for path in ("{file}", "in/{year}/{month}/{day}/{name}.{ext}", "{company}/{value.invoice number}/{file}",
                     "Scans 2026/{plugin}-{job}/{file}"):
            self.assertEqual(pl.validate_plugin("archive", "s3-put", {**BASE, "path": path})["put.path"], path)

    def test_bad_templates_are_refused_with_a_reason(self):
        for path, why in (("{nope}/{file}", "no placeholder {nope}"), ("../{file}", "'..'"), ("/{file}", "start"),
                          ("a//{file}", "empty"), ("{file}/", "end"), ("{file", "brace"), ("a}{file}", "brace"),
                          ("a\\{file}", "character"), ("{value.}/{file}", "no placeholder"), ("a\x00/{file}", "character")):
            with self.assertRaises(pl.PluginError, msg=path) as e:
                pl.validate_plugin("archive", "s3-put", {**BASE, "path": path})
            self.assertIn(why, str(e.exception), path)

    def test_the_other_settings_are_checked_like_s3_watch(self):
        for extra, why in (({"files": "(a+)+"}, "files"), ({"files": "["}, "files"), ({"values": "xml"}, "values"),
                           ({"endpoint": "http://example.com"}, "https"), ({"credentials": "files"}, "key-id-file"),
                           ({"key-id-file": "/k"}, "only with credentials=files"), ({"folder": "in/"}, "no setting")):
            with self.assertRaises(pl.PluginError, msg=extra) as e:
                pl.validate_plugin("archive", "s3-put", {**BASE, **extra})
            self.assertIn(why, str(e.exception), extra)


class PlanTest(unittest.TestCase):
    def plan(self, names, held=(), **settings):
        s = pl.validate_plugin("archive", "s3-put", {**BASE, **settings})
        return pl.plan_upload(pl.action_settings(s, "put"), FIELDS, names, held)

    def test_each_file_gets_its_path(self):
        self.assertEqual(self.plan([("Invoice 7.pdf", 1), ("scan.PNG", 2)]),
                         [("acme/2026-12-16/j1/Invoice 7.pdf", 1), ("acme/2026-12-16/j1/scan.PNG", 2)])
        self.assertEqual(self.plan([("Invoice 7.pdf", 1), ("README", 2)], path="{year}/{month}/{day}/{name}.{ext}"),
                         [("2026/12/16/Invoice 7.pdf", 1), ("2026/12/16/README", 2)])
        [(key, _)] = self.plan([("a.pdf", 1)], [("po", "")], path="{value.po}/{file}")
        self.assertEqual(key, "_/a.pdf")  # an empty piece never makes '//' 

    def test_pieces_can_never_climb_out_or_split_the_path(self):
        [(key, _)] = self.plan([("../../etc/pass\x00wd", 1)], path="out/{file}")
        self.assertEqual(key, "out/.._.._etc_pass_wd")
        [(key, _)] = self.plan([("..", 1)], path="out/{file}")
        self.assertEqual(key, "out/_")
        [(key, _)] = self.plan([("a.pdf", 1)], [("po", "x/../y")], path="out/{value.po}/{file}")
        self.assertEqual(key, "out/x_.._y/a.pdf")
        [(key, _)] = self.plan([("x" * 400 + ".pdf", 1)], path="{file}")
        self.assertLessEqual(len(key), 200)

    def test_only_files_whose_name_matches(self):
        self.assertEqual(self.plan([("a.pdf", 1), ("b.txt", 2)], files=r"\.pdf$"), [("acme/2026-12-16/j1/a.pdf", 1)])
        self.assertEqual(self.plan([("b.txt", 2)], files=r"\.pdf$"), [])

    def test_values_as_a_json_file(self):
        plan = self.plan([("a.pdf", 1)], [("invoice", "7"), ("total", "9.50")], values="json")
        self.assertEqual(plan[0], ("acme/2026-12-16/j1/a.pdf", 1))
        self.assertEqual(plan[1][0], "acme/2026-12-16/j1/values.json")
        self.assertEqual(json.loads(plan[1][1]), {"job": "j1", "values": [["invoice", "7"], ["total", "9.50"]]})

    def test_a_value_the_path_needs_must_be_there(self):
        with self.assertRaises(pl.PluginError) as e:
            self.plan([("a.pdf", 1)], path="{value.po}/{file}")
        self.assertIn("no value 'po'", str(e.exception))

    def test_two_files_on_one_path_are_refused(self):
        with self.assertRaises(pl.PluginError) as e:
            self.plan([("a.pdf", 1), ("b.pdf", 2)], path="{job}.pdf")
        self.assertIn("same path", str(e.exception))


class KindTest(unittest.TestCase):
    """The action's code: in this process for the details, and once through the real child process."""

    def setUp(self):
        self.s3 = FakeS3(bucket="archive")
        self.addCleanup(self.s3.close)
        kid, secret = write_key_files(tempfile.mkdtemp())
        self.settings = pl.action_settings(pl.validate_plugin("archive", "s3-put", {
            **BASE, "region": REGION, "endpoint": self.s3.url, "path": "out/{file}", "credentials": "files",
            "key-id-file": kid, "secret-file": secret}), "put")

    def ask(self, call, args=None):
        from smpldoc.modules import answer
        return answer({"kind": "s3", "action": "put", "call": call, "settings": self.settings, "args": args or {}, "max_bytes": 1000})

    def test_put_writes_each_item(self):
        got = self.ask("put", {"items": [{"key": "out/a.pdf", "data": pl.encode_bytes(b"%PDF a")},
                                         {"key": "out/v.json", "data": pl.encode_bytes(b"{}")}]})
        self.assertEqual(got, {"ok": True, "result": {"written": 2}})
        self.assertEqual((self.s3.objects["out/a.pdf"], self.s3.objects["out/v.json"]), (b"%PDF a", b"{}"))

    def test_put_writes_only_under_the_templates_fixed_start(self):
        got = self.ask("put", {"items": [{"key": "elsewhere/a.pdf", "data": pl.encode_bytes(b"x")}]})
        self.assertEqual((got["ok"], got["error"]), (False, "ValueError"))
        self.assertEqual(self.s3.objects, {})

    def test_test_lists_the_fixed_start_and_says_writes_are_checked_later(self):
        self.s3.put("out/old.pdf", b"x")
        self.assertEqual(self.ask("test"), {"ok": True, "result": {"reachable": "out/"}})

    def test_a_large_upload_goes_through_the_child(self):
        data = os.urandom(3_000_000)  # far over the 1 MB a watch request needs
        got = run_child({"kind": "s3", "action": "put", "call": "put", "settings": self.settings, "max_bytes": 10_000_000,
                         "args": {"items": [{"key": "out/big.bin", "data": pl.encode_bytes(data)}]}}, timeout=30, env={})
        self.assertEqual(got, {"ok": True, "result": {"written": 1}})
        self.assertEqual(self.s3.objects["out/big.bin"], data)

    def test_an_upload_as_large_as_a_raised_size_limit_goes_through_the_child(self):
        data = os.urandom(35_000_000)
        got = run_child({"kind": "s3", "action": "put", "call": "put", "settings": self.settings, "max_bytes": 36_000_000,
                         "args": {"items": [{"key": "out/big.bin", "data": pl.encode_bytes(data)}]}}, timeout=60, env={})
        self.assertEqual(got, {"ok": True, "result": {"written": 1}})
        self.assertEqual(len(self.s3.objects["out/big.bin"]), len(data))

    def test_a_call_may_use_half_the_example_container_and_more_only_with_a_raised_size_limit(self):
        from smpldoc.plugin_host import limits
        compose = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
        container = int(re.search(r"mem_limit: (\d+)m", compose).group(1)) << 20
        self.assertLessEqual(limits(25_000_000)[0], container // 2)
        self.assertGreater(limits(100_000_000)[0], 4 * 100_000_000)
        self.assertGreater(limits(100_000_000)[1], 100_000_000 * 4 // 3)


class HostTest(unittest.TestCase):
    def setUp(self):
        self.store = level_two(journaled())
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")
        self.store.add_plugin(self.acme.id, "archive", "s3-put", BASE)
        self.store.add_plugin(self.acme.id, "scans", "s3-watch", {"bucket": "scans", "region": "us-east-1"})
        self.calls = []

        def run(request, timeout, env):
            self.calls.append(request)
            return self.answer
        self.answer = {"ok": True, "result": {"written": 1}}
        self.host = PluginHost(self.store, tempfile.mkdtemp(), env={}, run=run, log=lambda line: None)

    def test_only_out_plugins_are_found_as_send_targets(self):
        self.assertEqual(self.host.find(self.acme.id, "archive").kind, "s3")
        self.assertIsNone(self.host.find(self.acme.id, "scans"))
        self.assertIsNone(self.host.find(self.acme.id, "nope"))

    def test_put_sends_the_items_and_counts_what_was_written(self):
        p = self.host.find(self.acme.id, "archive")
        self.assertEqual(self.host.put(p, [("a/b.pdf", b"x")]), 1)
        self.assertEqual(self.calls[-1]["args"], {"items": [{"key": "a/b.pdf", "data": pl.encode_bytes(b"x")}]})

    def test_failures_break_the_plugin_and_then_stop_at_once(self):
        p = self.host.find(self.acme.id, "archive")
        self.answer = {"ok": False, "error": "S3Error", "reason": "denied"}
        for _ in range(2):
            with self.assertRaises(PluginFailed) as e:
                self.host.put(p, [("a", b"x")])
            self.assertFalse(e.exception.permanent)  # the runner tries again
        for _ in range(2):  # the third failure breaks it; from then on no call is made until the pause ends
            with self.assertRaises(PluginBroken) as e:
                self.host.put(p, [("a", b"x")])
            self.assertTrue(e.exception.permanent)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.host.states()[f"{self.acme.id}/archive/put"]["code"], "SD-PLUG-102")

    def test_a_setup_this_version_refuses_is_never_run(self):
        bad = pl.Plugin(self.acme.id, "archive", "s3-put", {**BASE, "path": "../x"})
        with self.assertRaises(PluginRefused):
            self.host.put(bad, [("a", b"x")])
        self.assertEqual(self.calls, [])

    def test_too_much_to_upload_is_refused_before_any_call(self):
        self.host.max_bytes = 10
        with self.assertRaises(Exception) as e:
            self.host.put(self.host.find(self.acme.id, "archive"), [("a", b"x" * 11)])
        self.assertEqual(type(e.exception).__name__, "MessageTooLarge")
        self.assertEqual(self.calls, [])

    def test_the_test_call_says_what_it_reached(self):
        self.answer = {"ok": True, "result": {"reachable": "out/"}}
        ok, text = self.host.test(self.host.find(self.acme.id, "archive"))
        self.assertTrue(ok)
        self.assertEqual(text, "put can reach s3://archive/out/ (writing is checked by the first upload)")


class NamesTest(unittest.TestCase):
    """A send rule names a webhook or an upload plugin, so the two never share a name in a company."""

    def setUp(self):
        self.store = level_two(journaled())
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")

    def test_an_upload_plugin_cannot_take_a_webhooks_name(self):
        self.store.add_hook(self.acme.id, "archive", "https://example.com/hook")
        with self.assertRaises(ValueError) as e:
            self.store.add_plugin(self.acme.id, "archive", "s3-put", BASE)
        self.assertIn("webhook", str(e.exception))
        self.store.add_plugin(self.acme.id, "archive", "s3-watch", {"bucket": "scans", "region": "us-east-1"})  # never a send target

    def test_a_send_names_a_webhook_or_an_upload_plugin_only(self):
        from smpldoc.cli_admin import send_target
        self.store.add_hook(self.acme.id, "approvals", "https://example.com/hook")
        self.store.add_plugin(self.acme.id, "archive", "s3-put", BASE)
        self.store.add_plugin(self.acme.id, "scans", "s3-watch", {"bucket": "scans", "region": "us-east-1"})
        self.assertEqual(send_target(self.store, self.acme.id, "approvals").url, "https://example.com/hook")
        self.assertEqual(send_target(self.store, self.acme.id, "archive").kind, "s3")
        self.assertIsNone(send_target(self.store, self.acme.id, "scans"))
        self.assertIsNone(send_target(self.store, self.acme.id, "nothing"))

    def test_a_webhook_cannot_take_an_upload_plugins_name(self):
        self.store.add_plugin(self.acme.id, "archive", "s3-put", BASE)
        with self.assertRaises(ValueError) as e:
            self.store.add_hook(self.acme.id, "archive", "https://example.com/hook")
        self.assertIn("plugin", str(e.exception))


class RunnerTest(unittest.TestCase):
    """A rule sends a job to an upload plugin: the files land at their paths and the job carries on."""

    def setUp(self):
        from smpldoc.adapters.fs_blob import FileBlob
        from smpldoc.adapters.memory import MemoryMailIn
        from smpldoc.adapters.plain_text import PlainTextExtractor
        from smpldoc.domain.runner import Runner
        self.s3 = FakeS3(bucket="archive")
        self.addCleanup(self.s3.close)
        tmp = tempfile.mkdtemp()
        kid, secret = write_key_files(tmp)
        self.store = level_two(journaled())
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")
        self.store.add_plugin(self.acme.id, "archive", "s3-put", {
            **BASE, "region": REGION, "endpoint": self.s3.url, "path": "in/{value.invoice}/{file}", "values": "json",
            "credentials": "files", "key-id-file": kid, "secret-file": secret})
        self.store.add_rule(self.acme.id, "Archive invoices", "send", "archive", [Condition("subject", "invoice")])
        self.mail = MemoryMailIn()
        self.host = PluginHost(self.store, tmp, env={}, log=lambda line: None)
        self.runner = Runner(self.mail, self.store, FileBlob(os.path.join(tmp, "blobs")), PlainTextExtractor(),
                             outputs=self.host, sleep=lambda s: None)

    def deliver(self, body):
        from tests.test_runner import mail  # the runner tests' own helper
        self.mail.deliver(mail("See attached.\n", [("inv.txt", body)], subject="Your invoice"), "s@x.test", "acme@in.test", "pass")

    def test_the_files_and_values_are_uploaded_and_the_job_is_ready(self):
        self.deliver("Invoice: 4471\n")
        self.runner.run_once()
        [job] = self.store.list_jobs(self.acme.id)
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.s3.objects["in/4471/inv.txt"], b"Invoice: 4471\n")
        self.assertEqual(json.loads(self.s3.objects["in/4471/values.json"])["values"], [["invoice", "4471"], ["smpldoc.type", "bill"], ["smpldoc.check", "no total found"]])
        values = {v.name: v.value for v in self.store.list_field_values(self.acme.id, job.id)}
        self.assertEqual(values["archive.files"], "2")
        self.assertIn(("send", "ok"), [(e.step, e.outcome) for e in self.store.list_events(self.acme.id, job.id)])

    def test_a_path_that_cannot_be_built_holds_the_job(self):
        self.deliver("no number here\n")
        self.runner.run_once()
        [job] = self.store.list_jobs(self.acme.id)
        self.assertEqual((job.status, job.error), ("held", "PathError"))
        self.assertEqual(self.s3.objects, {})

    def test_the_file_pattern_runs_in_the_guard_and_one_that_takes_too_long_holds_the_job(self):
        asked = []

        def slow(pattern, names):
            asked.append((pattern, names))
            raise RuleTimeout("too long")
        [plugin] = self.store.list_plugins(self.acme.id)
        self.runner.pick = slow
        self.store.delete_plugin(self.acme.id, plugin.name)
        self.store.add_plugin(self.acme.id, "archive", "s3", {**plugin.settings, "put.files": "^inv"})
        self.deliver("Invoice: 4472\n")
        self.runner.run_once()
        self.assertEqual(asked, [("^inv", ["inv.txt"])])
        self.assertEqual([(j.status, j.error) for j in self.store.list_jobs(self.acme.id) if j.error], [("held", "PatternTimedOut")])
        self.assertNotIn("in/4472/inv.txt", self.s3.objects)

    def test_too_much_to_upload_holds_the_job_before_anything_is_read(self):
        [rule] = self.store.list_rules(self.acme.id)
        self.store.set_rule_enabled(self.acme.id, rule.id, False)
        self.deliver("Invoice: 4471\n")
        self.runner.run_once()
        [job] = self.store.list_jobs(self.acme.id)
        self.store.move_job(self.acme.id, job.id, [job.status], "ready", send_hook="archive")  # a person sends it
        self.runner.max_message_bytes = 10
        self.runner.run_once()
        job = self.store.get_job(self.acme.id, job.id)
        self.assertEqual((job.status, job.error), ("held", "TooLarge"))
        self.assertEqual(self.s3.objects, {})

    def test_an_upload_that_fails_holds_the_job(self):
        self.s3.close()
        self.deliver("Invoice: 4471\n")
        self.runner.run_once()
        [job] = self.store.list_jobs(self.acme.id)
        self.assertEqual(job.status, "held")
        self.assertIn(job.error, ("PluginFailed", "PluginBroken"))

    def hang(self):
        """The bucket hangs until the event is set. Counts the uploads asked for."""
        go, real, asked = threading.Event(), self.host.run, []

        def run(request, timeout, env):
            asked.append(request)
            go.wait(10)
            return real(request, timeout, env)
        self.host.run, self.host.grace = run, 0.05
        self.addCleanup(go.set)
        return go, asked

    def cycle_until(self, status):
        end = time.monotonic() + 10
        while {j.status for j in self.store.list_jobs(self.acme.id) if j.send_hook == ""} != {status} or self.store.list_to_send():
            self.assertLess(time.monotonic(), end, [(j.status, j.error) for j in self.store.list_jobs(self.acme.id)])
            time.sleep(0.02)
            self.runner.run_once()

    def test_a_bucket_that_hangs_holds_up_no_mail_and_every_upload_arrives(self):
        from tests.test_runner import mail
        go, asked = self.hang()
        woken = threading.Event()
        self.host.nudge = woken.set
        self.deliver("Invoice: 1\n")
        began = time.monotonic()
        self.runner.run_once()
        self.mail.deliver(mail("Hi", message_id="<m2@x.test>", attachments=[("inv.txt", "Invoice: 2\n")], subject="Your invoice"),
                          "s@x.test", "acme@in.test", "pass")
        for _ in range(3):
            self.runner.run_once()
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(len(self.store.list_jobs(self.acme.id)), 2, "the second email was taken in meanwhile")
        self.assertEqual((len(asked), len(self.store.list_to_send())), (1, 2), "one upload runs, and both jobs keep their place")
        go.set()
        self.assertTrue(woken.wait(5), "the engine is woken when the answer is there")
        self.cycle_until("ready")
        self.assertEqual(len(asked), 2, "the first answer was used, not asked for again")
        self.assertIn("in/1/inv.txt", self.s3.objects)
        self.assertIn("in/2/inv.txt", self.s3.objects)
        for job in self.store.list_jobs(self.acme.id):
            self.assertEqual([(e.outcome, e.attempt) for e in self.store.list_events(self.acme.id, job.id) if e.step == "send"], [("ok", 1)])

    def test_an_upload_that_never_works_is_tried_three_times_then_held(self):
        calls = []

        def run(request, timeout, env):
            calls.append(1)
            time.sleep(0.02)
            return {"ok": False, "error": "TimedOut"}
        self.host.run, self.host.grace = run, 0.001
        self.deliver("Invoice: 4471\n")
        self.runner.run_once()
        self.cycle_until("held")
        self.assertEqual(len(calls), 3)


class WakeTest(unittest.TestCase):
    def test_many_late_answers_make_one_nudge(self):
        nudges = []
        host = PluginHost(None, tempfile.mkdtemp(), env={}, nudge=lambda: nudges.append(1))
        with mock.patch("smpldoc.plugin_host.threading.Timer") as timer:
            for _ in range(5):
                host._wake()
            self.assertEqual((len(nudges), timer.call_count), (1, 1), "one now, and one for all the others later")
            timer.call_args.args[1]()
        self.assertEqual(len(nudges), 2)


class CommandsTest(unittest.TestCase):
    """Through main() on a data folder like the container's: a rule or a person sends a job to the plugin."""

    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data}
        for argv in (("add-company", "acme", "Acme"), ("feature-level", "raise"),
                     ("plugin-add", "acme", "archive", "s3-put", "bucket=archive", "region=us-east-1", "path=out/{job}/{file}")):
            self.assertEqual(self.cli(*argv)[0], 0, argv)

    def cli(self, *argv):
        import io
        from smpldoc.main import main
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def test_a_send_rule_and_a_person_can_name_the_plugin(self):
        self.assertEqual(self.cli("rule-add", "acme", "Archive", "send:archive", "subject=invoice")[0], 0)
        code, _, err = self.cli("rule-add", "acme", "Nope", "send:nothing", "subject=x")
        self.assertEqual(code, 1)
        self.assertIn("no webhook or upload plugin named 'nothing'", err)
        code, out, _ = self.cli("plugin-kinds")
        self.assertIn("action put (out)", out)
        self.assertIn("{value.NAME}", out)
        code, out, _ = self.cli("plugins", "acme")
        self.assertIn("archive  s3\n  put  not run yet  s3://archive/out/{job}/{file}", out)

    def test_the_container_uploads_a_routed_job(self):
        import io
        import threading
        import time
        from smpldoc.main import main
        from tests.fake_relay import FakeRelay
        from tests.test_main import free_port
        from tests.test_runner import mail
        s3 = FakeS3(bucket="archive")
        self.addCleanup(s3.close)
        relay = FakeRelay()
        self.addCleanup(relay.close)
        kid, secret = write_key_files(tempfile.mkdtemp())
        self.cli("plugin-delete", "acme", "archive")
        self.assertEqual(self.cli("plugin-add", "acme", "archive", "s3-put", "bucket=archive", f"region={REGION}",
                                  f"endpoint={s3.url}", "path=in/{file}", "credentials=files", f"key-id-file={kid}",
                                  f"secret-file={secret}")[0], 0)
        self.assertEqual(self.cli("rule-add", "acme", "Archive", "send:archive", "subject=invoice")[0], 0)
        env = {**self.env, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok", "SMPLDOC_POLL_SECONDS": "1",
               "SMPLDOC_PORT": str(free_port())}
        relay.deliver(mail("See attached.\n", [("inv.txt", "Invoice: 7\n")], subject="Your invoice"), "s@x.test",
                      "acme@in.test", "pass")
        stop, result = threading.Event(), []
        t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop)))
        t.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and "in/inv.txt" not in s3.objects:
                time.sleep(0.1)
        finally:
            stop.set()
            t.join(15)
        self.assertEqual(s3.objects.get("in/inv.txt"), b"Invoice: 7\n")
        self.assertEqual(result, [0])


if __name__ == "__main__":
    unittest.main()

import io
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from smpldoc.adapters.relay_pull import RelayError
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.models import NewDocument, NewValue
from smpldoc.http_server import Heartbeat
from smpldoc.main import main, run_loop
from tests.contracts import journaled
from tests.fake_relay import FakeRelay
from tests.fake_smtp import FakeSmtp
from tests.test_runner import mail
from tests import make_docs
from tests.test_local_reader import needs_engines


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Summary:
    completed = failed = held = skipped = rejected = deferred = 0


class LoopTest(unittest.TestCase):
    def loop(self, runner, waits_before_stop=3):
        beat, logs, waited = Heartbeat(), [], []

        def wait(seconds):
            waited.append(seconds)
            return len(waited) >= waits_before_stop

        run_loop(runner, beat, 30, wait, logs.append)
        return beat, logs, waited

    def test_runs_repeatedly_beats_and_stops_when_told(self):
        class R:
            calls = 0
            def run_once(self):
                R.calls += 1
                s = Summary()
                s.completed = 1
                return s
        beat, logs, waited = self.loop(R())
        self.assertEqual(R.calls, 3)
        self.assertEqual(waited, [30, 30, 30])
        self.assertTrue(beat.fresh(60))
        self.assertEqual([l["event"] for l in logs], ["cycle"] * 3)
        self.assertEqual(logs[0]["completed"], 1)

    def test_relay_errors_back_off_and_never_leak_the_message(self):
        class R:
            def run_once(self):
                raise RelayError("secret relay detail")
        beat, logs, waited = self.loop(R(), waits_before_stop=5)
        self.assertEqual(waited, [60, 120, 240, 240, 240])
        self.assertTrue(all(l["event"] == "relay_error" for l in logs))
        self.assertTrue(all((l["lane"], l["component"], l["level"], l["code"]) == ("engine", "engine.mail_in", "warn", "SD-MAIL-101")
                            for l in logs))
        self.assertNotIn("secret", json.dumps(logs))

    def test_jobs_handled_while_the_relay_is_down_reach_the_metrics(self):
        error = RelayError("down")
        error.summary = Summary()
        seen = mock.Mock()
        run_loop(mock.Mock(**{"run_once.side_effect": error}), Heartbeat(), 30, lambda _s: True, lambda _l: None, metrics=seen)
        seen.handled.assert_called_once_with(error.summary)
        seen.failed.assert_called_once_with()

    def test_unexpected_errors_are_logged_by_class_only_and_do_not_stop_the_loop(self):
        class R:
            def run_once(self):
                raise ValueError("document text")
        _, logs, waited = self.loop(R())
        self.assertEqual(len(waited), 3)
        self.assertEqual(logs[0], {"lane": "engine", "component": "engine.runner", "event": "cycle_error", "level": "error",
                                   "code": "SD-RUN-101", "error": "ValueError"})

    def test_a_revoked_relay_key_has_its_own_code(self):
        from smpldoc.adapters.relay_pull import RelayAuthError
        class R:
            def run_once(self):
                raise RelayAuthError("401")
        _, logs, _ = self.loop(R())
        self.assertEqual((logs[0]["code"], logs[0]["level"]), ("SD-MAIL-102", "error"))

    def test_the_inbox_bucket_has_the_codes_of_collecting_mail(self):
        from smpldoc.adapters.s3_inbox import InboxError, InboxRefused
        for exc, code, level in ((InboxError("S3 answered 500"), "SD-MAIL-101", "warn"),
                                 (InboxRefused("S3 refused the credentials (403)"), "SD-MAIL-105", "error")):
            runner = mock.Mock(**{"run_once.side_effect": exc})
            _, logs, waited = self.loop(runner)
            self.assertEqual(logs[0], {"lane": "engine", "component": "engine.mail_in", "event": "inbox_error", "level": level,
                                       "code": code, "error": type(exc).__name__})
            self.assertEqual(waited, [60, 120, 240])

    def test_a_crash_is_not_swallowed(self):
        class Crash(BaseException):
            pass
        class R:
            def run_once(self):
                raise Crash()
        with self.assertRaises(Crash):
            self.loop(R())


class CliTest(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.data = os.path.join(self._d.name, "data")
        self.env = {"SMPLDOC_DATA_DIR": self.data}

    def run_cli(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), env if env is not None else self.env, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_add_company_creates_a_private_data_dir(self):
        code, out, _ = self.run_cli("add-company", "acme", "Acme Inc")
        self.assertEqual(code, 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.data).st_mode), 0o700)
        store = SqliteStore(os.path.join(self.data, "smpldoc.db"))
        self.addCleanup(store.close)
        self.assertIsNotNone(store.find_company_by_slug("acme"))

    def test_add_company_rejects_bad_and_duplicate_slugs(self):
        for bad in ("Acme", "a b", "../x", "", "a" * 64, "-x"):
            self.assertEqual(self.run_cli("add-company", bad, "N")[0], 1, bad)
        self.assertEqual(self.run_cli("add-company", "acme", "A")[0], 0)
        self.assertEqual(self.run_cli("add-company", "acme", "A")[0], 1)

    def test_check_config_reports_without_printing_the_token(self):
        env = {**self.env, "SMPLDOC_RELAY_URL": "https://relay.example.com", "SMPLDOC_RELAY_TOKEN": "s3cret-token"}
        code, out, err = self.run_cli("check-config", env=env)
        self.assertEqual(code, 0)
        self.assertNotIn("s3cret-token", out + err)

    def test_bad_config_exits_2(self):
        self.assertEqual(self.run_cli("run")[0], 2)  # no relay configured
        self.assertEqual(self.run_cli("nonsense")[0], 2)

    def test_public_bind_with_a_protected_route_refuses_to_start(self):
        env = {**self.env, "SMPLDOC_RELAY_URL": "http://127.0.0.1:9", "SMPLDOC_RELAY_TOKEN": "t", "SMPLDOC_BIND": "0.0.0.0"}
        from smpldoc.http_server import Route
        out, err = io.StringIO(), io.StringIO()
        code = main(["run"], env, out=out, err=err, extra_routes=[Route("/jobs", lambda r: (200, {}), public=False)])
        self.assertEqual(code, 3)
        self.assertIn("refusing", err.getvalue().lower())


class JobsCliTest(unittest.TestCase):
    """`jobs` and `job` are how an operator sees results until the portal exists."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.env = {"SMPLDOC_DATA_DIR": os.path.join(self._d.name, "data")}
        os.makedirs(self.env["SMPLDOC_DATA_DIR"])
        store = journaled(os.path.join(self.env["SMPLDOC_DATA_DIR"], "smpldoc.db"), data_dir=self.env["SMPLDOC_DATA_DIR"])
        self.addCleanup(store.close)
        company = store.add_company("acme", "Acme")
        job, _ = store.create_job(company.id, "s1", "s@x.test", "Invoice March", "rk", "received",
                                  [NewDocument("body.txt", "text/plain", "k", 9)])
        doc = store.list_documents(company.id, job.id)[0]
        store.add_event(company.id, job.id, "ingest", "ok")
        store.complete_job(company.id, job.id, [NewValue(doc.id, "total", "9.50")])
        self.job = job

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return main(list(argv), self.env, out=out, err=err), out.getvalue(), err.getvalue()

    def test_jobs_lists_each_job_with_its_status(self):
        code, out, _ = self.run_cli("jobs", "acme")
        self.assertEqual(code, 0)
        self.assertIn(self.job.id, out)
        self.assertIn("ready", out)
        self.assertIn("Invoice March", out)

    def test_job_shows_values_and_step_history(self):
        code, out, _ = self.run_cli("job", "acme", self.job.id)
        self.assertEqual(code, 0)
        self.assertIn("total", out)
        self.assertIn("9.50", out)
        self.assertIn("ingest", out)

    def test_unknown_company_or_job_is_a_clear_failure(self):
        self.assertEqual(self.run_cli("jobs", "nobody")[0], 1)
        self.assertEqual(self.run_cli("job", "acme", "nope")[0], 1)
        self.assertEqual(self.run_cli("jobs")[0], 1)

    def test_subject_text_cannot_inject_terminal_control_characters(self):
        store = journaled(os.path.join(self.env["SMPLDOC_DATA_DIR"], "smpldoc.db"), data_dir=self.env["SMPLDOC_DATA_DIR"])
        self.addCleanup(store.close)
        c = store.find_company_by_slug("acme")
        store.create_job(c.id, "s2", "s@x.test", "bad\x1b[31m\x07subject", "rk", "received", [])
        _, out, _ = self.run_cli("jobs", "acme")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)


class EndToEndTest(unittest.TestCase):
    def test_a_first_run_makes_its_data_folder_private(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        with tempfile.TemporaryDirectory() as d:
            data, stop = os.path.join(d, "data"), threading.Event()
            stop.set()  # one cycle, then the end
            env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
                   "SMPLDOC_PORT": str(free_port())}
            err = io.StringIO()
            self.assertEqual(main(["run"], env, out=io.StringIO(), err=err, stop=stop), 0, err.getvalue())
            self.assertEqual(stat.S_IMODE(os.stat(data).st_mode), 0o700)

    def test_run_pulls_mail_processes_it_and_serves_health(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        with tempfile.TemporaryDirectory() as d:
            data, port = os.path.join(d, "data"), free_port()
            env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
                   "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port)}
            self.assertEqual(main(["add-company", "acme", "Acme"], env, out=io.StringIO(), err=io.StringIO()), 0)
            relay.deliver(mail(), "s@x.test", "acme@in.test", "pass")
            stop, result, err = threading.Event(), [], io.StringIO()
            t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=err, stop=stop)))
            t.start()
            try:
                store = SqliteStore(os.path.join(data, "smpldoc.db"))
                company = store.find_company_by_slug("acme")
                deadline = time.time() + 20
                while time.time() < deadline and not [j for j in store.list_jobs(company.id) if j.status == "ready"]:
                    time.sleep(0.1)
                self.assertEqual([j.status for j in store.list_jobs(company.id)], ["ready"])
                import urllib.error
                import urllib.request
                self.assertEqual(urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5).status, 200)
                # The job turns ready inside a cycle; the heartbeat is recorded when the cycle returns.
                status = None
                while time.time() < deadline and status != 200:
                    try:
                        status = urllib.request.urlopen(f"http://127.0.0.1:{port}/readyz", timeout=5).status
                    except urllib.error.HTTPError as exc:
                        status = exc.code
                        time.sleep(0.1)
                self.assertEqual(status, 200)
                store.close()
            finally:
                stop.set()
                t.join(15)
            self.assertEqual(result, [0])
            self.assertEqual((relay.queue, relay.inflight), ([], {}), "a collected mail was not acknowledged")
            self.assertNotIn("tok", err.getvalue())
            self.assertNotIn("Invoice", err.getvalue())  # no document text in logs


class BundleEndToEndTest(unittest.TestCase):
    def test_a_real_run_writes_a_bundle_the_operators_validator_accepts(self):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        with tempfile.TemporaryDirectory() as d:
            data, port = os.path.join(d, "data"), free_port()
            env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
                   "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port)}
            self.assertEqual(main(["add-company", "acme", "Acme"], env, out=io.StringIO(), err=io.StringIO()), 0)
            relay.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]), "s@x.test", "acme@in.test", "pass")
            stop, result = threading.Event(), []
            t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop)))
            t.start()
            try:
                folder = os.path.join(data, "bundles", "acme")
                deadline = time.time() + 20
                def finished():
                    # A bundle is written under a hidden name, then renamed: wait for the renamed one.
                    return [n for n in os.listdir(folder) if not n.startswith(".")] if os.path.isdir(folder) else []
                while time.time() < deadline and not finished():
                    time.sleep(0.1)
                (bundle_id,) = finished()
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(main(["bundle-validate", os.path.join(folder, bundle_id)], {}, out=out, err=err), 0, err.getvalue())
            finally:
                stop.set()
                t.join(15)
            self.assertEqual(result, [0])
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(data, "bundles")).st_mode) & 0o077, 0)


class ReadEndToEndTest(unittest.TestCase):
    """A PDF arrives by mail, is read on this machine, and becomes a valid bundle."""

    def run_with(self, raw, extra=None):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d)
        data = os.path.join(d, "data")
        env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(free_port()), **(extra or {})}
        self.assertEqual(main(["add-company", "acme", "Acme"], env, out=io.StringIO(), err=io.StringIO()), 0)
        relay.deliver(raw, "s@x.test", "acme@in.test", "pass")
        stop, result, err = threading.Event(), [], io.StringIO()
        t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=err, stop=stop)))
        t.start()
        try:
            def done():
                return any('"cycle"' in line and json.loads(line).get("completed") for line in err.getvalue().splitlines())
            deadline = time.time() + 60
            while time.time() < deadline and not done():
                time.sleep(0.1)
        finally:
            stop.set()
            t.join(30)
        self.assertEqual(result, [0])
        return data, [json.loads(line) for line in err.getvalue().splitlines()]

    def test_health_per_part_is_served_while_it_runs(self):
        import urllib.request
        relay = FakeRelay()
        self.addCleanup(relay.close)
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d)
        port = free_port()
        env = {"SMPLDOC_DATA_DIR": os.path.join(d, "data"), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port), "SMPLDOC_READER": "off"}
        stop, err = threading.Event(), io.StringIO()
        t = threading.Thread(target=lambda: main(["run"], env, out=io.StringIO(), err=err, stop=stop))
        t.start()
        try:
            body, deadline = None, time.time() + 30
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        body = json.loads(r.read())
                    if body["checks"]["engine.runner"][0]["observedValue"] == "ok":
                        break
                except OSError:
                    pass
                time.sleep(0.1)
        finally:
            stop.set()
            t.join(30)
        self.assertEqual(body["status"], "pass")
        self.assertEqual(body["checks"]["engine.deliver"][0]["observedValue"], "off", "no mail server is set up")
        self.assertEqual(body["checks"]["engine.mail_in"][0]["observedValue"], "ok")

    def test_the_start_line_says_which_reader_is_in_use(self):
        _, logs = self.run_with(mail(), {"SMPLDOC_READER": "off"})
        self.assertEqual(logs[0]["event"], "started")
        self.assertEqual(logs[0]["reader"], "off")

    @needs_engines
    def test_a_pdf_attachment_is_read_and_bundled(self):
        from email.message import EmailMessage
        m = EmailMessage()
        m["From"], m["To"], m["Subject"], m["Message-ID"] = "s@x.test", "acme@in.test", "Scan", "<pdf-e2e@x.test>"
        m.set_content("See attached.")
        m.add_attachment(make_docs.text_pdf([["Invoice number: INV-1042"]]), maintype="application", subtype="pdf", filename="inv.pdf")
        data, logs = self.run_with(m.as_bytes())
        self.assertEqual(set(logs[0]["reader"]), {"poppler", "tesseract"})
        (bundle_id,) = [n for n in os.listdir(os.path.join(data, "bundles", "acme")) if not n.startswith(".")]
        folder = os.path.join(data, "bundles", "acme", bundle_id)
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["bundle-validate", folder], {}, out=out, err=err), 0, err.getvalue())
        self.assertNotIn("INV-1042", json.dumps(logs))  # no document text in logs
        self.assertEqual(os.listdir(os.path.join(data, "scratch")), [])


class ForwardEndToEndTest(unittest.TestCase):
    def test_a_rule_forwards_real_mail_through_the_real_service(self):
        relay, smtp = FakeRelay(), FakeSmtp()
        self.addCleanup(relay.close)
        self.addCleanup(smtp.close)
        with tempfile.TemporaryDirectory() as d:
            data, port = os.path.join(d, "data"), free_port()
            env = {"SMPLDOC_DATA_DIR": data, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok", "SMPLDOC_POLL_SECONDS": "1",
                   "SMPLDOC_PORT": str(port), "SMPLDOC_SMTP_HOST": "127.0.0.1", "SMPLDOC_SMTP_PORT": str(smtp.port),
                   "SMPLDOC_SMTP_SECURITY": "none", "SMPLDOC_MAIL_FROM": "smpldoc@example.com"}
            cli = lambda *a: main(list(a), env, out=io.StringIO(), err=io.StringIO())
            self.assertEqual(cli("add-company", "acme", "Acme"), 0)
            self.assertEqual(cli("target-add", "acme", "accounts", "ap@example.com"), 0)
            self.assertEqual(cli("rule-add", "acme", "Invoices", "forward:accounts", "subject=invoice", "body=total: 9"), 0)
            relay.deliver(mail(subject="March Invoice", attachments=[("inv.txt", "Ref: A1\n")]), "s@x.test", "acme@in.test", "pass")
            stop, result = threading.Event(), []
            t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop)))
            t.start()
            try:
                store = SqliteStore(os.path.join(data, "smpldoc.db"))
                company = store.find_company_by_slug("acme")
                deadline = time.time() + 30
                while time.time() < deadline and not [j for j in store.list_jobs(company.id) if j.status == "done"]:
                    time.sleep(0.2)
                job = store.list_jobs(company.id)[0]
                self.assertEqual(job.status, "done")
                self.assertEqual([(e.step, e.outcome) for e in store.list_events(company.id, job.id)],
                                 [("ingest", "ok"), ("extract", "ok"), ("bundle", "ok"), ("rules", "ok"), ("finish", "ok"), ("deliver", "ok")])
                store.close()
            finally:
                stop.set()
                t.join(15)
            self.assertEqual(result, [0])
            self.assertEqual(len(smtp.messages), 1)
            _, rcpts, msg = smtp.messages[0]
            self.assertIn("ap@example.com", rcpts[0])
            self.assertEqual(msg["Subject"], "March Invoice")
            names = [p.get_filename() for p in msg.walk() if p.get_filename()]
            self.assertEqual(names, ["inv.txt"])


if __name__ == "__main__":
    unittest.main()

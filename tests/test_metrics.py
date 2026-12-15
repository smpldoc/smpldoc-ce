"""Monitoring: an opt-in /metrics page in the Prometheus text format (docs/MONITORING.md). Numbers and
times only: never a sender, subject, mailbox name or anything else that came from mail."""
import io
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace

from smpldoc.adapters.relay_pull import RelayBusy, RelayError
from smpldoc.config import ConfigError, load
from smpldoc.http_server import Heartbeat, build_server, default_routes
from smpldoc.main import main, run_loop
from smpldoc.metrics import Metrics, metrics_route
from tests.fake_relay import FakeRelay
from tests.test_main import free_port, mail


def lines(text):
    return [l for l in text.splitlines() if l and not l.startswith("#")]


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.now = [1_800_000_000.0]
        self.m = Metrics(clock=lambda: self.now[0], version="9.9.9", waiting=lambda: None)

    def test_before_any_collection_it_says_so_with_zero_times(self):
        text = self.m.render()
        self.assertIn('smpldoc_info{version="9.9.9"} 1', text)
        self.assertIn("smpldoc_last_collect_success_timestamp_seconds 0", text)
        self.assertIn("smpldoc_last_collect_ok 0", text)
        self.assertNotIn("smpldoc_relay_waiting_messages", text)  # unknown: left out, not a false 0

    def test_a_good_collection_is_timed_and_counted(self):
        self.m.collected(SimpleNamespace(completed=2, failed=1, held=0))
        self.now[0] += 60
        self.m.collected(SimpleNamespace(completed=1, failed=0, held=1))
        text = self.m.render()
        self.assertIn("smpldoc_last_collect_success_timestamp_seconds 1800000060", text)
        self.assertIn("smpldoc_last_collect_attempt_timestamp_seconds 1800000060", text)
        self.assertIn("smpldoc_last_collect_ok 1", text)
        self.assertIn('smpldoc_jobs_total{outcome="completed"} 3', text)
        self.assertIn('smpldoc_jobs_total{outcome="failed"} 1', text)
        self.assertIn('smpldoc_jobs_total{outcome="held"} 1', text)

    def test_busy_time_is_counted_so_its_rate_is_how_busy_the_container_is(self):
        self.m.collected(SimpleNamespace(), seconds=2.5)
        self.m.collected(SimpleNamespace(), seconds=0.5)
        text = self.m.render()
        self.assertIn("smpldoc_last_cycle_seconds 0.5", text)
        self.assertIn("smpldoc_cycle_seconds_total 3", text)
        self.assertIn("smpldoc_cycles_total 2", text)

    def test_a_failed_collection_keeps_the_last_good_time(self):
        self.m.collected(SimpleNamespace())
        self.now[0] += 600
        self.m.failed()
        text = self.m.render()
        self.assertIn("smpldoc_last_collect_success_timestamp_seconds 1800000000", text)
        self.assertIn("smpldoc_last_collect_attempt_timestamp_seconds 1800000600", text)
        self.assertIn("smpldoc_last_collect_ok 0", text)
        self.assertIn("smpldoc_collect_errors_total 1", text)

    def test_a_paced_wait_says_when_the_next_collection_is(self):
        self.m.paced(120)
        self.assertIn("smpldoc_next_collect_timestamp_seconds 1800000120", self.m.render())

    def test_the_relay_queue_shows_when_the_relay_said_it(self):
        m = Metrics(clock=lambda: 0, version="1", waiting=lambda: 7, features={"webhook": "0.2.0"})
        self.assertIn("smpldoc_relay_waiting_messages 7", m.render())

    def test_every_line_is_a_number_with_no_text_from_mail(self):
        self.m.collected(SimpleNamespace(completed=1))
        for line in lines(self.m.render()):
            name, value = line.rsplit(" ", 1)
            float(value)
            self.assertRegex(name, r'^smpldoc_[a-z_]+(\{((version|outcome)="[a-z0-9._]+"|feature="[a-z0-9-]+",version="[0-9.]+")\})?$')


class RunLoopRecordsTest(unittest.TestCase):
    def loop(self, outcomes):
        metrics = Metrics(clock=lambda: 1.0, version="1", waiting=lambda: None)
        calls = iter(outcomes)

        class R:
            def run_once(self, collect_now=False):
                o = next(calls)
                if isinstance(o, BaseException):
                    raise o
                return o
        waits = iter([False] * (len(outcomes) - 1) + [True])
        ticks = iter(float(t) for t in range(0, 4 * len(outcomes), 2))  # each cycle takes 2 seconds
        run_loop(R(), Heartbeat(), 1, lambda s: next(waits), lambda f: None, metrics=metrics, timer=lambda: next(ticks))
        return metrics.render()

    def test_success_error_and_pacing_are_recorded(self):
        text = self.loop([SimpleNamespace(completed=1), RelayError("x"), RelayBusy(30)])
        self.assertIn('smpldoc_jobs_total{outcome="completed"} 1', text)
        self.assertIn("smpldoc_collect_errors_total 1", text)
        self.assertIn("smpldoc_next_collect_timestamp_seconds 31", text)
        self.assertIn("smpldoc_last_cycle_seconds 2", text)
        self.assertIn("smpldoc_cycles_total 1", text)


class ServedTest(unittest.TestCase):
    def test_the_route_answers_prometheus_text(self):
        m = Metrics(clock=lambda: 0, version="1", waiting=lambda: None)
        server = build_server("127.0.0.1", 0, default_routes(Heartbeat()) + [metrics_route(m)])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/metrics", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertTrue(r.headers["Content-Type"].startswith("text/plain; version=0.0.4"))
            self.assertIn(b"smpldoc_info", r.read())


class ConfigTest(unittest.TestCase):
    def test_off_unless_asked(self):
        self.assertFalse(load({"SMPLDOC_DATA_DIR": "/tmp/x"}, need_relay=False).metrics)
        self.assertTrue(load({"SMPLDOC_DATA_DIR": "/tmp/x", "SMPLDOC_METRICS": "on"}, need_relay=False).metrics)
        with self.assertRaises(ConfigError):
            load({"SMPLDOC_DATA_DIR": "/tmp/x", "SMPLDOC_METRICS": "yes please"}, need_relay=False)


class EndToEndTest(unittest.TestCase):
    def run_container(self, extra):
        relay = FakeRelay()
        self.addCleanup(relay.close)
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d)
        port = free_port()
        env = {"SMPLDOC_DATA_DIR": os.path.join(d, "data"), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port), "SMPLDOC_PORTAL": "off", **extra}
        self.assertEqual(main(["add-company", "acme", "Acme"], env, out=io.StringIO(), err=io.StringIO()), 0)
        relay.deliver(mail(attachments=[("notes.txt", "Ref: A1\n")]), "s@x.test", "acme@in.test", "pass")
        stop = threading.Event()
        t = threading.Thread(target=lambda: main(["run"], env, out=io.StringIO(), err=io.StringIO(), stop=stop))
        t.start()
        self.addCleanup(t.join, 15)
        self.addCleanup(stop.set)
        return f"http://127.0.0.1:{port}/metrics"

    def get(self, url, deadline=20):
        end = time.time() + deadline
        while True:
            try:
                with urllib.request.urlopen(url, timeout=5) as r:
                    return r.status, r.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, ""
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.1)

    def test_on_it_shows_the_last_collection(self):
        url = self.run_container({"SMPLDOC_METRICS": "on"})
        end = time.time() + 20
        while True:
            status, text = self.get(url)
            if 'smpldoc_jobs_total{outcome="completed"} 1' in text or time.time() > end:
                break
            time.sleep(0.2)
        self.assertEqual(status, 200)
        self.assertIn("smpldoc_last_collect_ok 1", text)
        self.assertIn('smpldoc_jobs_total{outcome="completed"} 1', text)

    def test_off_by_default(self):
        self.assertEqual(self.get(self.run_container({}))[0], 404)


if __name__ == "__main__":
    unittest.main()

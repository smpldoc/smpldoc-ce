"""Collect now: a person asks from the portal, the run loop wakes and asks the relay to collect sooner
(`GET /v1/messages?collect=now`), and the portal shows how it went. The relay keeps the allowance: 5 to
start, then one more each minute (docs/RELAY_PROTOCOL.md)."""
import threading
import time
import unittest

from smpldoc.adapters.memory import MemoryMailIn
from smpldoc.adapters.relay_pull import RelayBusy, RelayPull
from smpldoc.collect import Collector
from smpldoc.http_server import Heartbeat
from smpldoc.main import run_loop
from tests.fake_relay import FakeRelay
from tests import test_portal_web as pw


class RelayPullCollectNowTest(unittest.TestCase):
    def setUp(self):
        self.relay = FakeRelay()
        self.addCleanup(self.relay.close)

    def test_it_asks_the_relay_to_collect_now_and_keeps_what_is_left(self):
        mail = RelayPull(self.relay.url, "tok")
        self.relay.collect_now_remaining = 4
        mail.poll(10, collect_now=True)
        self.assertIn("collect=now", self.relay.seen[-1][1])
        self.assertEqual(mail.collect_now_remaining, 4)

    def test_an_ordinary_collection_does_not_ask(self):
        mail = RelayPull(self.relay.url, "tok")
        mail.poll(10)
        self.assertNotIn("collect=", self.relay.seen[-1][1])
        self.assertIsNone(mail.collect_now_remaining)

    def test_used_up_is_a_busy_answer_with_the_wait(self):
        self.relay.retry_after = 55
        with self.assertRaises(RelayBusy) as e:
            RelayPull(self.relay.url, "tok").poll(10, collect_now=True)
        self.assertEqual(e.exception.retry_after, 55)

    def test_other_sources_accept_the_ask_and_ignore_it(self):
        self.assertEqual(MemoryMailIn().poll(10, collect_now=True), [])


class CollectorTest(unittest.TestCase):
    def test_an_ask_is_taken_once(self):
        c = Collector(threading.Event())
        self.assertFalse(c.take())
        c.ask()
        self.assertTrue(c.pending())
        self.assertTrue(c.take())
        self.assertFalse(c.take())

    def test_an_ask_cuts_the_wait_short(self):
        c = Collector(threading.Event())
        threading.Timer(0.1, c.ask).start()
        started = time.monotonic()
        self.assertFalse(c.wait(30))
        self.assertLess(time.monotonic() - started, 5)

    def test_stopping_ends_the_wait(self):
        stop = threading.Event()
        c = Collector(stop)
        threading.Timer(0.1, stop.set).start()
        started = time.monotonic()
        self.assertTrue(c.wait(30))
        self.assertLess(time.monotonic() - started, 5)

    def test_it_remembers_the_last_answer(self):
        c = Collector(threading.Event(), clock=lambda: 1_800_000_000)
        self.assertIsNone(c.last())
        c.record(ok=True, remaining=3)
        self.assertEqual(c.last(), {"ok": True, "remaining": 3, "retry_after": None, "at": 1_800_000_000})


class LoopTest(unittest.TestCase):
    def test_the_loop_collects_now_when_asked_and_records_what_is_left(self):
        c = Collector(threading.Event())
        calls = []

        class Mail:
            collect_now_remaining = 2

        class Runner:
            mail = Mail()

            def run_once(self, collect_now=False):
                calls.append(collect_now)
                return None

        c.ask()
        run_loop(Runner(), Heartbeat(), 30, lambda s: len(calls) >= 2, lambda f: None, collect=c)
        self.assertEqual(calls, [True, False])
        self.assertEqual(c.last()["remaining"], 2)
        self.assertTrue(c.last()["ok"])

    def test_used_up_is_recorded_and_the_loop_carries_on(self):
        c = Collector(threading.Event())
        logs = []

        class Runner:
            mail = object()

            def run_once(self, collect_now=False):
                raise RelayBusy(55)

        c.ask()
        run_loop(Runner(), Heartbeat(), 30, lambda s: True, logs.append, collect=c)
        self.assertEqual(c.last(), {"ok": False, "remaining": None, "retry_after": 55, "at": c.last()["at"]})
        self.assertEqual(logs[0], {"lane": "engine", "component": "engine.mail_in", "event": "collect_now_used_up", "seconds": 55})


class RunnerTest(unittest.TestCase):
    def test_run_once_passes_the_ask_to_the_mail_source(self):
        from smpldoc.domain.runner import Runner
        seen = []

        class Mail:
            def poll(self, limit, collect_now=False):
                seen.append(collect_now)
                return []

        class Store:
            def list_pending(self):
                return []

            def list_to_deliver(self):
                return []

            def list_to_send(self):
                return []

        r = Runner(Mail(), Store(), None, None)
        r.run_once(collect_now=True)
        r.run_once()
        self.assertEqual(seen, [True, False])


class PortalCollectNowTest(unittest.TestCase):
    make, member = pw.PortalTest.make, pw.PortalTest.member  # the portal tests' fixture, not their tests

    def setUp(self):
        pw.PortalTest.setUp(self)
        self.collect = Collector(threading.Event(), clock=lambda: 1_800_000_000)
        self.portal = self.make()
        self.portal.collect = self.collect

    def test_the_jobs_page_has_a_collect_now_button_for_anyone_signed_in(self):
        b = self.member()
        page = b.form("/")
        self.assertIn('action="/collect"', page.text)
        self.assertIn("Collect now", page.text)
        r = b.post("/collect", {})
        self.assertEqual(r.status, 303)
        self.assertTrue(self.collect.take())

    def test_it_needs_a_signed_in_form(self):
        b = self.member()
        b.form("/")
        self.assertEqual(b.post("/collect", {"csrf": "wrong"}).status, 403)
        self.assertFalse(self.collect.take())
        anon = pw.Browser(self.portal)
        anon.form("/sign-in")
        self.assertIn(anon.post("/collect", {}).status, (401, 403))
        self.assertFalse(self.collect.take())

    def test_it_says_how_the_last_ask_went(self):
        b = self.member()
        self.collect.ask()
        self.assertIn("Collecting now", b.get("/").text)
        self.collect.take()
        self.collect.record(ok=True, remaining=3)
        self.assertIn("3 collect-now left", b.get("/").text)
        self.collect.record(ok=False, retry_after=55)
        self.assertIn("used up", b.get("/").text)
        self.assertIn("55 seconds", b.get("/").text)

    def test_without_a_relay_there_is_no_button(self):
        self.portal.collect = None
        self.assertNotIn('action="/collect"', self.member().get("/").text)


if __name__ == "__main__":
    unittest.main()

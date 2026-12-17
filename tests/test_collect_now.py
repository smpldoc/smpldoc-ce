"""Collect now: a person asks from the portal, the run loop wakes and asks the relay to collect sooner
(`GET /v1/messages?collect=now`), and the portal shows how it went. The relay keeps the allowance and
sets the pace (docs/RELAY_PROTOCOL.md): the container only reports what the relay said."""
import os
import pathlib
import tempfile
import threading
import time
import unittest

from smpldoc.adapters.memory import MemoryMailIn
from smpldoc.adapters.relay_pull import RelayBusy, RelayPull
from smpldoc.collect import Collector, read_pace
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


class Clock:
    def __init__(self, t=1_800_000_000):
        self.t = t

    def __call__(self):
        return self.t


class PaceTest(unittest.TestCase):
    """The relay's pace is what the container saw, never a number written into the code."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.addCleanup(self._d.cleanup)
        self.data = self._d.name

    def test_nothing_is_known_until_the_relay_has_paced_a_collection(self):
        c = Collector(threading.Event(), data_dir=self.data)
        self.assertIsNone(c.pace())
        c.paced(570)  # told to wait, but no collection seen before it: no pace yet
        self.assertIsNone(c.pace())
        self.assertIsNone(read_pace(self.data))

    def test_the_pace_is_the_time_from_the_last_collection_to_when_the_relay_says_the_next_is_due(self):
        clock = Clock()
        c = Collector(threading.Event(), clock=clock, data_dir=self.data)
        c.collected()
        clock.t += 30
        c.paced(570)
        self.assertEqual(c.pace(), 600)
        self.assertEqual(read_pace(self.data), 600)

    def test_the_pace_is_kept_for_the_load_command_and_a_bad_file_is_ignored(self):
        self.assertIsNone(read_pace(self.data))
        self.assertIsNone(read_pace(os.path.join(self.data, "missing")))
        pathlib.Path(self.data, "relay-pace.json").write_text("not json")
        self.assertIsNone(read_pace(self.data))
        pathlib.Path(self.data, "relay-pace.json").write_text('{"seconds": -5}')
        self.assertIsNone(read_pace(self.data))
        pathlib.Path(self.data, "relay-pace.json").write_text('{"seconds": 900, "at": 1}')
        self.assertEqual(read_pace(self.data), 900)

    def test_without_a_data_dir_it_still_remembers_in_memory(self):
        clock = Clock()
        c = Collector(threading.Event(), clock=clock)
        c.collected()
        clock.t += 60
        c.paced(240)
        self.assertEqual(c.pace(), 300)

    def test_the_loop_learns_the_pace_from_a_paced_answer_after_a_collection(self):
        clock = Clock()
        c = Collector(threading.Event(), clock=clock, data_dir=self.data)
        answers = [None, RelayBusy(570)]

        class Runner:
            mail = object()

            def run_once(self, collect_now=False):
                a = answers.pop(0)
                if a is not None:
                    raise a

        def wait(seconds):
            clock.t += 30
            return not answers

        run_loop(Runner(), Heartbeat(), 30, wait, lambda f: None, collect=c)
        self.assertEqual(c.pace(), 600)
        self.assertEqual(read_pace(self.data), 600)

    def test_a_used_up_collect_now_says_nothing_about_the_pace(self):
        c = Collector(threading.Event(), data_dir=self.data)
        c.collected()

        class Runner:
            mail = object()

            def run_once(self, collect_now=False):
                raise RelayBusy(55)

        c.ask()
        run_loop(Runner(), Heartbeat(), 30, lambda s: True, lambda f: None, collect=c)
        self.assertIsNone(c.pace())


class NoPlanLimitsTest(unittest.TestCase):
    """A relay's plan sets its pace and allowance. The code reports what the relay said instead."""

    def test_the_app_names_no_plan_and_no_fixed_relay_pace(self):
        root = pathlib.Path(__file__).resolve().parent.parent / "smpldoc"
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8").lower()
            for words in ("free plan", "free tier", "5 to start", "collected every 10 minutes"):
                self.assertFalse(words in text, f"{path.name} says {words!r}")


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

    def test_before_the_first_answer_it_says_the_relay_sets_the_pace(self):
        text = self.member().get("/").text
        self.assertIn("Your relay sets how often mail is collected.", text)
        self.assertNotIn("10 minutes", text)

    def test_once_the_pace_is_seen_it_says_it(self):
        clock = Clock()
        self.collect.clock = clock
        self.collect.collected()
        clock.t += 30
        self.collect.paced(570)
        b = self.member()
        self.assertIn("The relay collects mail about every 10 minutes.", b.get("/").text)
        self.collect.collected()
        clock.t += 30
        self.collect.paced(60)
        self.assertIn("about every 90 seconds.", b.get("/").text)

    def test_without_a_relay_there_is_no_button(self):
        self.portal.collect = None
        self.assertNotIn('action="/collect"', self.member().get("/").text)


if __name__ == "__main__":
    unittest.main()

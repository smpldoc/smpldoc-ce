"""Self-healing (docs/OPERATIONS.md): the engine recovers from the four ways a long-running service goes
wrong without anyone watching it. Too-large mail is refused once and shown, not fetched again and again.
A job that keeps breaking is set aside after three tries, so the rest keep moving. A hung engine is
noticed by a watchdog and the process ends, so the platform starts it again and the journal resumes the
work. A job that looks queued but has not moved for an hour is reported."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from smpldoc.adapters.fs_strikes import FileStrikes
from smpldoc.adapters.memory import MemoryBlob, MemoryMailIn, MemoryMailOut
from smpldoc.adapters.plain_text import PlainTextExtractor
from smpldoc.domain.errors import MessageTooLarge
from smpldoc.domain.runner import Runner
from smpldoc.domain.strikes import LIMIT, Strikes
from smpldoc.health import Health
from smpldoc.watchdog import Pulse, watch
from tests.contracts import journaled
from tests.test_runner import Crash, mail


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class Case(unittest.TestCase):
    def setUp(self):
        self.store, self.blob, self.mail = journaled(), MemoryBlob(), MemoryMailIn()
        self.addCleanup(self.store.close)
        self.acme = self.store.add_company("acme", "Acme")
        self.logs = []

    def runner(self, cls=Runner, **kw):
        kw.setdefault("log", self.logs.append)
        return cls(self.mail, self.store, self.blob, PlainTextExtractor(), sleep=lambda s: None, **kw)

    def jobs(self):
        return self.store.list_jobs(self.acme.id)

    def codes(self):
        return [line.get("code") for line in self.logs if line.get("code")]


class TooLarge(Case):
    def test_a_message_over_the_limit_is_never_fetched_and_shows_as_a_failed_job(self):
        fetched = []
        real = self.mail.fetch
        self.mail.fetch = lambda m: fetched.append(m) or real(m)
        self.mail.deliver(b"x" * 2000, "big@x.test", "acme@in.test", "pass")
        summary = self.runner(max_message_bytes=1000).run_once()
        self.assertEqual(fetched, [])
        (job,) = self.jobs()
        self.assertEqual((job.status, job.error, job.sender), ("failed", "TooLarge", "big@x.test"))
        self.assertEqual(self.mail.inflight, {})  # acknowledged: never handed out again
        self.assertEqual(summary.rejected, 1)
        self.assertIn("SD-MAIL-103", self.codes())

    def test_a_source_that_says_too_large_while_fetching_is_treated_the_same(self):
        self.mail.deliver(mail(), "s@x.test", "acme@in.test", "pass")
        self.mail.fetch = lambda m: (_ for _ in ()).throw(MessageTooLarge("over the limit"))
        self.runner().run_once()
        (job,) = self.jobs()
        self.assertEqual((job.status, job.error), ("failed", "TooLarge"))
        self.assertEqual(self.mail.poll(10), [])

    def test_the_same_message_twice_is_one_job(self):
        r = self.runner(max_message_bytes=10)
        for _ in range(2):
            self.mail.deliver(b"y" * 50, "s@x.test", "acme@in.test", "pass")
        self.mail._queue[1] = self.mail._queue[0]  # the relay handed the same message out again
        r.run_once()
        self.assertEqual(len(self.jobs()), 1)


class Poison(Runner):
    """Breaks, outside any step, on a job whose subject says so: a bug the steps do not catch."""

    def _decide(self, job, *a, **kw):
        if "poison" in job.subject:
            raise RuntimeError("unexpected")
        return super()._decide(job, *a, **kw)


class PoisonJobs(Case):
    def test_one_broken_job_does_not_stop_the_others(self):
        self.mail.deliver(mail(subject="poison", message_id="<p@x>"), "s@x.test", "acme@in.test", "pass")
        self.mail.deliver(mail(subject="fine", message_id="<f@x>"), "s@x.test", "acme@in.test", "pass")
        self.runner(Poison).run_once()
        by_subject = {j.subject: j.status for j in self.jobs()}
        self.assertEqual(by_subject["fine"], "ready")
        self.assertIn(by_subject["poison"], ("received", "extracting"))  # left to try again
        self.assertIn("SD-RUN-102", self.codes())

    def test_after_three_failures_the_job_is_set_aside_and_named(self):
        self.mail.deliver(mail(subject="poison"), "s@x.test", "acme@in.test", "pass")
        r = self.runner(Poison)
        for _ in range(LIMIT + 1):
            r.run_once()
        (job,) = self.jobs()
        self.assertEqual((job.status, job.error), ("failed", "Quarantined"))
        self.assertIn(("guard", "failed"), [(e.step, e.outcome) for e in self.store.list_events(self.acme.id, job.id)])
        self.assertIn("SD-RUN-103", self.codes())
        runs = len(self.logs)
        r.run_once()  # a failed job rests: nothing more happens to it
        self.assertEqual([x for x in self.logs[runs:] if x.get("code") == "SD-RUN-102"], [])

    def test_crashes_count_across_restarts(self):
        """A job that kills the process (out of memory, a hang the watchdog ends) is set aside too: the
        strike is taken before the work and only cleared after it, so a restart sees it."""
        with tempfile.TemporaryDirectory() as d:
            self.mail.deliver(mail(subject="crash"), "s@x.test", "acme@in.test", "pass")

            class Dies(Runner):
                def _decide(self, job, *a, **kw):
                    raise Crash()

            with self.assertRaises(Crash):
                self.runner(Dies, strikes=FileStrikes(d)).run_once()
            for _ in range(LIMIT - 1):
                with self.assertRaises(Crash):
                    self.runner(Dies, strikes=FileStrikes(d)).run_once()
            self.runner(Dies, strikes=FileStrikes(d)).run_once()  # a fresh start: set aside, not run again
            (job,) = self.jobs()
            self.assertEqual((job.status, job.error), ("failed", "Quarantined"))

    def test_a_good_run_clears_the_strike(self):
        s = Strikes()
        self.assertEqual(s.begin("job:1"), 1)
        s.end("job:1")
        self.assertEqual(s.begin("job:1"), 1)

    def test_a_queued_forward_that_keeps_breaking_is_set_aside(self):
        out = MemoryMailOut()
        target = self.store.add_target(self.acme.id, "books", "books@x.test")
        self.mail.deliver(mail(), "s@x.test", "acme@in.test", "pass")

        class BadCompose(Runner):
            def _compose(self, job, target):
                raise RuntimeError("unexpected")

        r = self.runner(BadCompose, mail_out=out)
        r.run_once()
        (job,) = self.jobs()
        self.store.move_job(self.acme.id, job.id, ("ready",), "ready", forward_target=target.name)
        for _ in range(LIMIT + 1):
            r.run_once()
        job = self.store.get_job(self.acme.id, job.id)
        self.assertEqual(job.forward_target, "")
        self.assertIn("SD-RUN-103", self.codes())


class SourceDrops(Case):
    """The relay goes away in the middle of a batch. That is never held against the emails in it."""

    def setUp(self):
        super().setUp()
        self.down, self.calls = set(), []
        for name in ("fetch", "ack", "nack"):
            setattr(self.mail, name, self.flaky(name, getattr(self.mail, name)))

    def flaky(self, name, real):
        def call(message):
            self.calls.append(name)
            if name in self.down:
                raise ConnectionError("relay unreachable")
            return real(message)
        return call

    def lease_ends(self):
        self.mail._queue.extend(self.mail.inflight.values())
        self.mail.inflight.clear()

    def test_an_email_that_could_not_be_fetched_however_often_becomes_a_normal_job(self):
        self.mail.deliver(mail(subject="fine"), "s@x.test", "acme@in.test", "pass")
        r = self.runner()
        self.down = {"fetch", "ack", "nack"}
        for _ in range(LIMIT + 2):
            self.assertEqual(r.run_once().deferred, 1)
            self.lease_ends()
        self.assertEqual((self.jobs(), self.codes()), ([], []))
        self.down = set()
        r.run_once()
        (job,) = self.jobs()
        self.assertEqual((job.subject, job.status), ("fine", "ready"))
        self.assertEqual(self.mail.inflight, {})

    def test_an_email_that_could_not_be_acknowledged_is_one_finished_job(self):
        self.mail.deliver(mail(subject="fine"), "s@x.test", "acme@in.test", "pass")
        r = self.runner()
        self.down = {"ack", "nack"}
        for _ in range(LIMIT + 2):
            r.run_once()
            (job,) = self.jobs()
            self.assertEqual((job.subject, job.status), ("fine", "ready"))  # it does not wait for the relay either
            self.lease_ends()
        self.assertEqual(self.codes(), [])
        self.down = set()
        r.run_once()
        self.assertEqual((len(self.jobs()), self.mail.inflight), (1, {}))

    def test_the_log_says_what_the_source_did_not_answer(self):
        self.mail.deliver(mail(), "s@x.test", "acme@in.test", "pass")
        self.down = {"fetch", "nack"}
        self.runner().run_once()
        lines = [x for x in self.logs if x["event"] == "message.waits"]
        self.assertEqual([(x.get("level", "info"), x["call"], x["error"]) for x in lines],
                         [("info", "fetch", "ConnectionError"), ("info", "nack", "ConnectionError")])

    def test_strikes_from_real_trouble_stay(self):
        """An outage takes back its own strike only: an email that breaks the engine is still set aside."""
        with tempfile.TemporaryDirectory() as d:
            self.mail.deliver(mail(), "s@x.test", "acme@in.test", "pass")

            class Dies(Runner):
                def _save_parts(self, *a):
                    raise Crash()

            for _ in range(LIMIT):
                with self.assertRaises(Crash):
                    self.runner(Dies, strikes=FileStrikes(d)).run_once()
                self.lease_ends()
                self.down = {"fetch", "nack"}
                self.runner(Dies, strikes=FileStrikes(d)).run_once()  # the last time, while it is being set aside
                self.lease_ends()
                self.down = set()
            self.runner(Dies, strikes=FileStrikes(d)).run_once()
            (job,) = self.jobs()
            self.assertEqual((job.status, job.error), ("failed", "Quarantined"))

    def test_the_other_mail_of_the_batch_carries_on(self):
        for n in range(3):
            self.mail.deliver(mail(subject=f"m{n}", message_id=f"<{n}@x>"), "s@x.test", "acme@in.test", "pass")
        real = self.mail.fetch
        self.mail.fetch = lambda m: real(m) if m.id != "mem2" else (_ for _ in ()).throw(ConnectionError())
        self.down = {"nack"}
        self.runner().run_once()
        self.assertEqual({j.subject for j in self.jobs()}, {"m0", "m2"})


class FileStrikesTest(unittest.TestCase):
    def test_counts_survive_a_new_instance_and_the_file_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            FileStrikes(d).begin("job:a")
            self.assertEqual(FileStrikes(d).begin("job:a"), 2)
            self.assertEqual(os.stat(os.path.join(d, "strikes.json")).st_mode & 0o777, 0o600)

    def test_a_damaged_file_starts_again_from_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "strikes.json"), "w") as f:
                f.write("{not json")
            self.assertEqual(FileStrikes(d).begin("job:a"), 1)

    def test_ended_keys_are_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            s = FileStrikes(d)
            s.begin("job:a")
            s.end("job:a")
            with open(os.path.join(d, "strikes.json")) as f:
                self.assertEqual(json.load(f), {})


class Watchdog(unittest.TestCase):
    def test_a_resting_engine_is_never_hung_however_long_it_waits(self):
        clock = Clock()
        p = Pulse(clock)
        p.rest()
        clock.now += 10_000
        self.assertEqual(p.stuck_for(), 0)

    def test_an_engine_that_has_not_started_is_not_hung(self):
        clock = Clock()
        p = Pulse(clock)
        clock.now += 10_000
        self.assertEqual(p.stuck_for(), 0)

    def test_the_watchdog_checks_a_tenth_of_the_limit_apart_from_a_second_to_a_minute(self):
        for limit, every, expected in ((5, None, 1.0), (100, None, 10.0), (900, None, 60.0), (900, 7, 7)):
            waits = []
            watch(Pulse(), limit, lambda f: None, lambda: None, lambda s, waits=waits: waits.append(s) or True, every=every)
            self.assertEqual(waits, [expected], (limit, every))

    def test_busy_with_no_progress_counts_up(self):
        clock = Clock()
        p = Pulse(clock)
        p.tick()
        clock.now += 50
        self.assertEqual(p.stuck_for(), 50)
        p.tick()
        self.assertEqual(p.stuck_for(), 0)

    def test_the_watchdog_logs_and_ends_the_process_once_when_stuck_too_long(self):
        clock, logs, ended = Clock(), [], []
        p = Pulse(clock)
        p.tick()
        checks = iter([False, False, False])

        def wait(_):
            clock.now += 400
            return next(checks, True)
        watch(p, 900, logs.append, lambda: ended.append(1), wait)
        self.assertEqual(ended, [1])
        self.assertEqual((logs[0]["code"], logs[0]["level"], logs[0]["seconds"]), ("SD-RUN-104", "error", 1200))

    def test_the_watchdog_stops_when_told(self):
        ended = []
        watch(Pulse(), 900, lambda f: None, lambda: ended.append(1), lambda s: True)
        self.assertEqual(ended, [])

    def test_run_loop_rests_the_pulse_while_it_waits(self):
        from smpldoc.http_server import Heartbeat
        from smpldoc.main import run_loop
        clock, seen = Clock(), []
        p = Pulse(clock)

        class R:
            def run_once(self):
                seen.append(p._busy)
                return type("S", (), {})()

        def wait(_):
            seen.append(p._busy)
            return True
        run_loop(R(), Heartbeat(), 30, wait, lambda f: None, pulse=p)
        self.assertEqual(seen, [True, False])

    def test_the_runner_pulses_on_every_step(self):
        ticks = []
        store, m = journaled(), MemoryMailIn()
        self.addCleanup(store.close)
        store.add_company("acme", "Acme")
        m.deliver(mail(), "s@x.test", "acme@in.test", "pass")
        Runner(m, store, MemoryBlob(), PlainTextExtractor(), pulse=lambda: ticks.append(1)).run_once()
        self.assertGreaterEqual(len(ticks), 3)

    def test_main_runs_the_watchdog_in_its_own_thread(self):
        import inspect
        from smpldoc import main
        src = inspect.getsource(main.main)
        self.assertIn("watch(", src)
        self.assertIn("os._exit", src)


class Stalls(Case):
    def setUp(self):
        super().setUp()
        self.clock = Clock(datetime.now(timezone.utc).timestamp())

    def queued_forward(self):
        out = MemoryMailOut()
        target = self.store.add_target(self.acme.id, "books", "books@x.test")
        self.mail.deliver(mail(), "s@x.test", "acme@in.test", "pass")
        r = self.runner(mail_out=out, clock=self.clock, pause_after=1, pause_seconds=10**9)
        r.run_once()
        (job,) = self.jobs()
        out.fail_times = 99
        self.store.move_job(self.acme.id, job.id, ("ready",), "ready", forward_target=target.name)
        r.run_once()  # fails: the breaker opens and the forward waits in the queue
        self.store.move_job(self.acme.id, job.id, ("ready",), "ready", forward_target=target.name)
        return r

    def test_a_forward_queued_for_over_an_hour_is_reported_once_and_marks_health(self):
        r = self.queued_forward()
        r.run_once()
        self.assertNotIn("SD-RUN-105", self.codes())
        self.clock.now += timedelta(minutes=61).total_seconds()
        r.run_once()
        r.run_once()
        stalled = [x for x in self.logs if x.get("code") == "SD-RUN-105"]
        self.assertEqual(len(stalled), 1)
        self.assertEqual(stalled[0]["forward"], 1)
        health = Health()
        for line in self.logs:
            health.observe(line)
        self.assertEqual(health.snapshot()["engine.flow"]["status"], "degraded")

    def test_reported_again_each_hour_and_cleared_when_it_moves(self):
        r = self.queued_forward()
        self.clock.now += 3700
        r.run_once()
        self.clock.now += 3700
        r.run_once()
        self.assertEqual(self.codes().count("SD-RUN-105"), 2)
        (job,) = self.jobs()
        self.store.settle_delivery(self.acme.id, job.id, True)
        r.run_once()
        self.assertEqual(self.logs[-1]["event"], "jobs.moving")
        health = Health()
        for line in self.logs:
            health.observe(line)
        self.assertEqual(health.snapshot()["engine.flow"]["status"], "ok")

    def test_nothing_waiting_logs_nothing(self):
        self.runner(clock=self.clock).run_once()
        self.assertEqual([x for x in self.logs if x.get("component") == "engine.flow"], [])


class Settings(unittest.TestCase):
    def test_hang_and_stall_limits_are_settings_with_safe_ranges(self):
        from smpldoc.config import ConfigError, load
        base = {"SMPLDOC_DATA_DIR": "/tmp/x"}
        c = load(base, need_relay=False)
        self.assertEqual((c.hang_seconds, c.stall_minutes), (1800, 60))
        self.assertEqual(load({**base, "SMPLDOC_HANG_SECONDS": "0"}, need_relay=False).hang_seconds, 0)
        for bad in ({"SMPLDOC_HANG_SECONDS": "10"}, {"SMPLDOC_STALL_MINUTES": "0"}):
            with self.assertRaises(ConfigError):
                load({**base, **bad}, need_relay=False)


if __name__ == "__main__":
    unittest.main()

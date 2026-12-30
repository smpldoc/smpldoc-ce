"""How busy a container is, measured from the step history it already keeps (docs/OPERATIONS.md)."""
import unittest
from datetime import datetime, timedelta, timezone

from smpldoc.domain import load

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)


def at(minutes_ago, seconds=0.0):
    return (NOW - timedelta(minutes=minutes_ago) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def job(job_id, minutes_ago, extract=2.0, bundle=0.5, rules=0.1, finish=0.1, send=None):
    """The events of one job, the way the runner writes them: each event marks the end of a step."""
    t, out = 0.0, [(job_id, "ingest", "ok", at(minutes_ago))]
    for step, took in (("extract", extract), ("bundle", bundle), ("rules", rules), ("finish", finish)):
        t += took
        out.append((job_id, step, "ok", at(minutes_ago, t)))
    if send is not None:
        t += send
        out.append((job_id, "send", "ok", at(minutes_ago, t)))
    return out


class MeasureTest(unittest.TestCase):
    def measure(self, events, days=7, poll_seconds=30, batch=10):
        return load.measure(events, NOW, days=days, poll_seconds=poll_seconds, batch=batch)

    def test_no_jobs_says_there_is_nothing_to_measure(self):
        r = self.measure([])
        self.assertEqual((r.jobs, r.busiest_hour, r.advice), (0, 0, "none"))
        self.assertIsNone(r.work_per_hour)

    def test_counts_jobs_per_day_and_the_busiest_hour_and_day(self):
        events = []
        for i in range(30):  # 30 jobs in the last hour
            events += job(f"a{i}", 5)
        for i in range(12):  # 12 jobs two days ago
            events += job(f"b{i}", 60 * 48)
        r = self.measure(events)
        self.assertEqual(r.jobs, 42)
        self.assertEqual(r.per_day, 6.0)
        self.assertEqual(r.busiest_hour, 30)
        self.assertEqual(r.busiest_day, 30)

    def test_jobs_that_arrived_before_the_window_are_left_out(self):
        r = self.measure(job("old", 60 * 24 * 8) + job("new", 10), days=7)
        self.assertEqual(r.jobs, 1)

    def test_times_each_step_and_the_whole_job(self):
        events = []
        for i in range(19):
            events += job(f"f{i}", 10, extract=1.0)
        events += job("slow", 10, extract=20.0)
        r = self.measure(events)
        steps = {s.step: s for s in r.steps}
        self.assertEqual(steps["extract"].count, 20)
        self.assertAlmostEqual(steps["extract"].p50, 1.0)
        self.assertAlmostEqual(steps["extract"].p95, 1.0)  # nearest rank: the 19th of 20
        self.assertAlmostEqual(steps["bundle"].p50, 0.5)
        self.assertAlmostEqual(r.handle_p50, 1.7)
        self.assertAlmostEqual(r.handle_max, 20.7)

    def test_a_webhook_called_while_finishing_counts_as_work(self):
        events = []
        for i in range(10):
            events += job(f"w{i}", 10, send=4.0)
        r = self.measure(events)
        self.assertEqual(r.sends, 10)
        self.assertAlmostEqual(r.work_p95, 2.7 + 4.0)

    def test_a_webhook_sent_later_by_a_person_is_counted_but_not_timed_as_work(self):
        events = job("p", 120) + [("p", "send", "ok", at(30))]
        r = self.measure(events)
        self.assertEqual(r.sends, 1)
        self.assertAlmostEqual(r.work_p95, 2.7)

    def test_retries_are_part_of_the_step_they_retry(self):
        events = [("r", "ingest", "ok", at(10)), ("r", "extract", "retry", at(10, 1)), ("r", "extract", "ok", at(10, 4)),
                  ("r", "bundle", "ok", at(10, 5)), ("r", "rules", "ok", at(10, 5.5)), ("r", "finish", "ok", at(10, 6))]
        r = self.measure(events)
        extract = {s.step: s for s in r.steps}["extract"]
        self.assertEqual(extract.count, 1)
        self.assertAlmostEqual(extract.p95, 4.0)
        self.assertAlmostEqual(r.handle_p50, 6.0)

    def test_a_job_that_never_finished_is_counted_but_not_timed(self):
        r = self.measure([("x", "ingest", "ok", at(10)), ("x", "extract", "failed", at(10, 3))])
        self.assertEqual(r.jobs, 1)
        self.assertEqual(r.unfinished, 1)
        self.assertIsNone(r.work_per_hour)

    def test_capacity_is_the_smaller_of_intake_and_work(self):
        events = []
        for i in range(10):
            events += job(f"c{i}", 10, extract=7.3)  # 8 seconds a job: 450 an hour
        r = self.measure(events, poll_seconds=30, batch=10)  # 120 cycles an hour x 10 = 1,200 an hour
        self.assertEqual(r.intake_per_hour, 1200)
        self.assertEqual(r.work_per_hour, 450)
        self.assertEqual(r.capacity_per_hour, 450)
        self.assertAlmostEqual(r.peak_use, 10 / 450)


class AdviceTest(unittest.TestCase):
    def report(self, busiest_hour, intake, work):
        events = []
        for i in range(busiest_hour):
            events += job(f"j{i}", 5, extract=3600 / work - 0.7)
        batch = intake // 120 if intake >= 120 else 1
        poll = 30 if intake >= 120 else 3600 / intake
        return load.measure(events, NOW, days=1, poll_seconds=poll, batch=batch)

    def test_under_half_of_capacity_one_container_as_it_is(self):
        r = self.report(busiest_hour=40, intake=1200, work=400)
        self.assertEqual(r.advice, "a")

    def test_intake_is_the_limit_so_take_more_per_pull(self):
        r = self.report(busiest_hour=80, intake=120, work=1000)
        self.assertEqual(r.advice, "b")
        self.assertGreater(r.suggested_batch, 1)
        self.assertLessEqual(r.suggested_batch, 100)

    def test_work_is_the_limit_so_plan_for_parallel_work(self):
        r = self.report(busiest_hour=300, intake=1200, work=400)
        self.assertEqual(r.advice, "c")

    def test_the_suggested_batch_covers_twice_the_busiest_hour(self):
        r = self.report(busiest_hour=90, intake=120, work=1000)
        self.assertEqual(r.suggested_batch, 2)  # 180 an hour over 120 cycles: 2 per pull

    def test_a_batch_must_finish_within_the_relays_lease(self):
        events = []
        for i in range(90):
            events += job(f"j{i}", 5, extract=9.3)  # 10 seconds a job: 30 fit in a 300-second lease
        r = load.measure(events, NOW, days=1, poll_seconds=600, batch=10, lease=300)
        self.assertEqual(r.lease_batch, 30)
        self.assertEqual(r.suggested_batch, 30)  # 2 x 90 an hour over 6 pulls would be 30 anyway
        r = load.measure(events, NOW, days=1, poll_seconds=1200, batch=10, lease=300)
        self.assertEqual((r.needed_batch, r.suggested_batch), (60, 30))  # the lease allows 30
        self.assertIsNone(load.measure([], NOW, days=1, poll_seconds=600, batch=10, lease=300).lease_batch)

    def test_percentiles_use_the_nearest_rank(self):
        self.assertEqual(load.percentile([], 0.95), None)
        self.assertEqual(load.percentile([5.0], 0.95), 5.0)
        self.assertEqual(load.percentile([1.0, 2.0, 3.0, 4.0], 0.5), 2.0)
        self.assertEqual(load.percentile(list(map(float, range(1, 101))), 0.95), 95.0)


if __name__ == "__main__":
    unittest.main()


class ReportTextTest(unittest.TestCase):
    """The `load` command's answer, for each limit (smpldoc/load_cli.py)."""

    def run_load(self, events, **kw):
        import io
        from types import SimpleNamespace
        from smpldoc.load_cli import run_load

        class Store:
            def list_companies(self):
                return [SimpleNamespace(id="c", slug="acme")]

            def list_event_times(self, company_id, since):
                return events
        out = io.StringIO()
        self.assertEqual(run_load([], Store(), out=out, err=io.StringIO(), now=NOW, **kw), 0)
        return out.getvalue()

    def burst(self, n, extract=2.0, send=None):
        events = []
        for i in range(n):
            events += job(f"j{i}", 5, extract=extract, send=send)
        return events

    def test_intake_limit_suggests_a_batch(self):
        out = self.run_load(self.burst(80), poll_seconds=30, batch=1)
        self.assertIn("> b) Take more mail per pull", out)
        self.assertIn("Set SMPLDOC_BATCH=2 ", out)

    def test_at_the_relays_pace_past_the_largest_batch_it_says_the_pace_is_the_limit(self):
        out = self.run_load(self.burst(900, extract=0.1), poll_seconds=30, batch=100, pace=600)
        self.assertIn("every 600s: the relay's pace", out)
        self.assertIn("> b)", out)
        self.assertIn("the relay's pace is the limit", out)

    def test_a_relay_whose_pace_is_not_known_yet_is_said_plainly(self):
        out = self.run_load(self.burst(80), poll_seconds=30, batch=1, pace=None)
        self.assertIn("relay pace     not seen yet", out)
        self.assertIn("every 30s)", out)

    def test_without_a_relay_past_the_largest_batch_it_says_to_pull_more_often(self):
        out = self.run_load(self.burst(900, extract=0.1), poll_seconds=600, batch=100)
        self.assertIn("also lower SMPLDOC_POLL_SECONDS", out)

    def test_the_lease_caps_the_suggestion_and_a_full_pull_is_explained(self):
        out = self.run_load(self.burst(90, extract=9.3), poll_seconds=30, batch=50, pace=1200, lease=300)
        self.assertIn("at least 30 of 50 finish within the relay's lease; the rest is handed back", out)
        self.assertIn("Set SMPLDOC_BATCH=30: more would not finish within the relay's lease", out)
        self.assertIn("shorten the slowest step (extract)", out)

    def test_work_limit_names_the_slowest_step_and_shows_webhook_time(self):
        out = self.run_load(self.burst(300, extract=8.3, send=1.0), poll_seconds=30, batch=10)
        self.assertIn("> c) Plan for parallel work", out)
        self.assertIn("The slowest step is extract", out)
        self.assertIn("with webhook calls 95% 10.0s", out)
        self.assertIn("webhook calls  300", out)

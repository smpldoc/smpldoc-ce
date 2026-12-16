"""The canary (docs/UPGRADES.md, "After the switch"): after a version switch, the first jobs are compared
with the jobs before it, and a rollback is recommended when they fail or stall clearly more often."""
import io
import json
import os
import stat
import tempfile
import socket
import unittest
from datetime import datetime, timedelta, timezone

from smpldoc import canary
from smpldoc.config import load
from smpldoc.domain.canary import Switch, Verdict, judge
from smpldoc.health import Health
from smpldoc.logs import Log
from smpldoc.main import _open, main

SINCE = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def at(minutes):
    return (SINCE + timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


def before(n, failed=0):
    """n jobs in the hours before the switch, the first `failed` of them failed."""
    return [(at(-600 + i), "failed" if i < failed else "ready") for i in range(n)]


def after(statuses, start=1):
    return [(at(start + i), s) for i, s in enumerate(statuses)]


SWITCH = Switch(version="0.1.2", previous="0.1.1", since=SINCE.isoformat(timespec="milliseconds"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class JudgeTest(unittest.TestCase):
    def test_no_switch_or_a_first_install_has_nothing_to_compare(self):
        self.assertEqual(judge(None, before(10), SINCE).state, "none")
        first = Switch(version="0.1.2", previous=None, since=SWITCH.since)
        self.assertEqual(judge(first, after(["failed"] * 5), SINCE + timedelta(hours=1)).state, "none")

    def test_the_first_20_jobs_going_as_before_pass(self):
        v = judge(SWITCH, before(100, failed=2) + after(["ready"] * 19 + ["failed"]), SINCE + timedelta(hours=2))
        self.assertEqual(v.state, "passed")
        self.assertEqual((v.jobs, v.bad, v.baseline_jobs, v.baseline_bad), (20, 1, 100, 2))

    def test_three_failures_early_on_recommend_a_rollback_before_the_window_closes(self):
        v = judge(SWITCH, before(100) + after(["ready"] * 7 + ["failed"] * 3), SINCE + timedelta(hours=1))
        self.assertEqual(v.state, "rollback")
        self.assertIn("3 of 10", v.reason)
        self.assertIn("0 of 100", v.reason)
        self.assertIn("SMPLDOC_IMAGE_PREVIOUS", v.next)

    def test_two_failures_are_not_enough_yet(self):
        v = judge(SWITCH, before(100) + after(["ready"] * 8 + ["failed"] * 2), SINCE + timedelta(hours=1))
        self.assertEqual(v.state, "watching")

    def test_it_must_be_clearly_worse_than_before(self):
        base = before(100, failed=20)  # 20% failed before the switch
        self.assertEqual(judge(SWITCH, base + after(["ready"] * 15 + ["failed"] * 5), SINCE + timedelta(hours=1)).state,
                         "passed")  # 25% of a full window: not double, not 10 points more
        self.assertEqual(judge(SWITCH, base + after(["ready"] * 11 + ["failed"] * 9), SINCE + timedelta(hours=1)).state,
                         "rollback")  # 45%

    def test_jobs_that_stall_count_as_bad(self):
        stalled = after(["ready"] * 5 + ["received", "extracting", "received"])
        self.assertEqual(judge(SWITCH, before(100) + stalled, SINCE + timedelta(minutes=45)).state, "rollback")
        self.assertEqual(judge(SWITCH, before(100) + stalled, SINCE + timedelta(minutes=20)).state, "watching")

    def test_after_24_hours_the_window_closes_with_the_jobs_it_has(self):
        v = judge(SWITCH, before(100) + after(["ready"] * 4), SINCE + timedelta(hours=25))
        self.assertEqual(v.state, "passed")
        self.assertEqual(v.jobs, 4)
        self.assertEqual(judge(SWITCH, before(100) + after(["ready"] * 4), SINCE + timedelta(hours=3)).state, "watching")

    def test_only_the_first_20_jobs_and_the_last_100_before_count(self):
        jobs = before(150, failed=50) + after(["ready"] * 20 + ["failed"] * 10)
        v = judge(SWITCH, jobs, SINCE + timedelta(hours=2))
        self.assertEqual((v.jobs, v.bad, v.baseline_jobs, v.baseline_bad), (20, 0, 100, 0))
        self.assertEqual(v.state, "passed")

    def test_no_jobs_before_the_switch_compares_with_zero(self):
        v = judge(SWITCH, after(["ready"] * 5 + ["failed"] * 3), SINCE + timedelta(hours=1))
        self.assertEqual(v.state, "rollback")
        self.assertEqual(v.baseline_jobs, 0)


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()

    def test_a_first_install_records_itself_with_no_previous_version(self):
        switch, changed = canary.record_start(self.data, "0.1.2", has_jobs=False, now=SINCE)
        self.assertEqual((switch.version, switch.previous), ("0.1.2", None))
        self.assertTrue(changed)
        path = os.path.join(self.data, canary.FILE)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(canary.read_switch(self.data), switch)

    def test_data_from_a_version_that_did_not_record_itself_counts_as_a_switch(self):
        switch, changed = canary.record_start(self.data, "0.1.2", has_jobs=True, now=SINCE)
        self.assertEqual(switch.previous, "an earlier version")
        self.assertTrue(changed)

    def test_the_same_version_starting_again_keeps_the_switch(self):
        first, _ = canary.record_start(self.data, "0.1.2", has_jobs=True, now=SINCE)
        again, changed = canary.record_start(self.data, "0.1.2", has_jobs=True, now=SINCE + timedelta(days=1))
        self.assertEqual(again, first)
        self.assertFalse(changed)

    def test_a_new_version_records_where_it_came_from(self):
        canary.record_start(self.data, "0.1.2", has_jobs=True, now=SINCE)
        switch, changed = canary.record_start(self.data, "0.1.3", has_jobs=True, now=SINCE + timedelta(days=3))
        self.assertTrue(changed)
        self.assertEqual((switch.version, switch.previous), ("0.1.3", "0.1.2"))
        self.assertEqual(switch.since, (SINCE + timedelta(days=3)).isoformat(timespec="milliseconds"))

    def test_a_damaged_file_is_replaced_not_trusted(self):
        with open(os.path.join(self.data, canary.FILE), "w") as f:
            f.write("{not json")
        self.assertIsNone(canary.read_switch(self.data))
        switch, changed = canary.record_start(self.data, "0.1.2", has_jobs=True, now=SINCE)
        self.assertTrue(changed)
        self.assertEqual(switch.previous, "an earlier version")


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.lines, self.now = [], [SINCE + timedelta(hours=1)]
        self.verdicts = ["watching"]
        self.health = Health()
        log = Log(self.lines.append, version="t", strict=True, observe=self.health.observe)
        self.watch = canary.Watch(lambda: Verdict(self.verdicts[-1]), log, clock=lambda: self.now[-1], switched=SINCE)

    def events(self):
        return [json.loads(line) for line in self.lines]

    def later(self, **kw):
        self.now.append(self.now[-1] + timedelta(**kw))
        self.watch.tick()

    def test_a_rollback_is_logged_with_its_code_then_again_each_hour(self):
        self.watch.tick()
        self.assertEqual(self.events(), [])
        self.verdicts.append("rollback")
        self.later(minutes=1)
        self.assertEqual(self.events(), [])  # checked every 5 minutes, not every cycle
        self.later(minutes=5)
        (line,) = self.events()
        self.assertEqual((line["level"], line["code"], line["lane"], line["component"]),
                         ("warn", "SD-UPG-101", "lifecycle", "lifecycle.upgrade"))
        self.assertEqual(self.health.snapshot()["lifecycle.upgrade"]["status"], "degraded")
        self.later(minutes=10)
        self.assertEqual(len(self.events()), 1)
        self.later(minutes=60)
        self.assertEqual(len(self.events()), 2)

    def test_it_stops_reminding_a_week_after_the_switch(self):
        self.verdicts.append("rollback")
        self.now.append(SINCE + timedelta(days=8))
        self.watch.tick()
        self.assertEqual(self.events(), [])

    def test_a_pass_is_logged_once_and_clears_the_part(self):
        self.verdicts.append("rollback")
        self.later(minutes=5)
        self.verdicts.append("passed")
        self.later(minutes=5)
        self.later(minutes=60)
        names = [e["event"] for e in self.events()]
        self.assertEqual(names, ["canary_rollback", "canary_passed"])
        self.assertEqual(self.health.snapshot()["lifecycle.upgrade"]["status"], "ok")


class InContainerTest(unittest.TestCase):
    """The record and the verdict as `status` and the engine see them, on a real data folder."""

    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.env = {"SMPLDOC_DATA_DIR": self.data, "SMPLDOC_RELAY_URL": "https://relay.example.com"}

    def status(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(main(["status"], self.env, out=out, err=err), 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_status_shows_no_upgrade_before_the_container_first_runs(self):
        self.assertEqual(self.status()["upgrade"]["canary"], "none")

    def test_status_shows_the_switch_and_recommends_a_rollback(self):
        store = _open(load(self.env, need_relay=False))
        acme = store.add_company("acme", "Acme")
        canary.record_start(self.data, "0.1.2", has_jobs=True, now=datetime.now(timezone.utc) - timedelta(hours=1))
        for i in range(4):
            job, _ = store.create_job(acme.id, f"s{i}", "a@b.test", "Hi", f"raw/{i}", "received", [])
            if i < 3:
                store.set_status(acme.id, job.id, "failed")
        store.close()
        s = self.status()
        self.assertEqual(s["upgrade"]["canary"], "rollback")
        self.assertEqual((s["upgrade"]["from"], s["upgrade"]["to"]), ("an earlier version", "0.1.2"))
        self.assertTrue(any("roll back" in step.lower() for step in s["next_steps"]))
        self.assertNotIn("acme", json.dumps(s["upgrade"]))


    def test_run_records_the_switch_logs_it_and_watches(self):
        import threading
        import time
        from tests.fake_relay import FakeRelay
        relay, port = FakeRelay(), free_port()
        self.addCleanup(relay.close)
        store = _open(load(self.env, need_relay=False))
        store.add_company("acme", "Acme")
        store.close()
        with open(os.path.join(self.data, canary.FILE), "w") as f:
            json.dump({"version": "0.0.9", "previous": None, "since": SINCE.isoformat()}, f)
        env = {**self.env, "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok", "SMPLDOC_POLL_SECONDS": "1",
               "SMPLDOC_PORT": str(port), "SMPLDOC_PORTAL": "off"}
        stop, result, err = threading.Event(), [], io.StringIO()
        t = threading.Thread(target=lambda: result.append(main(["run"], env, out=io.StringIO(), err=err, stop=stop)))
        t.start()
        try:
            deadline = time.time() + 20
            while time.time() < deadline and '"cycle"' not in err.getvalue():
                time.sleep(0.1)
        finally:
            stop.set()
            t.join(15)
        self.assertEqual(result, [0])
        switch = canary.read_switch(self.data)
        self.assertEqual(switch.previous, "0.0.9")
        lines = [json.loads(line) for line in err.getvalue().splitlines()]
        (moved,) = [e for e in lines if e["event"] == "switched"]
        self.assertEqual((moved["lane"], moved["component"], moved["from_version"], moved["to_version"]),
                         ("lifecycle", "lifecycle.upgrade", "0.0.9", switch.version))


if __name__ == "__main__":
    unittest.main()

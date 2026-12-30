"""The container's own sample document and the one answer on /health (docs/OPERATIONS.md, "One answer"): a stopped
reader, a full disk and a failing relay each say "needs repair" and name the right part, and nothing real is touched."""
import errno
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from smpldoc import sample_check
from smpldoc.adapters.local_reader import LocalReader
from smpldoc.adapters.rules_guard import GuardedEvaluator
from smpldoc.adapters.s3_storage import BucketDown
from smpldoc.domain.codes import CODES
from smpldoc.domain.errors import RuleTimeout
from smpldoc.domain.reading import Page, Reading, ReadError, Word
from smpldoc.domain.trend import CollectTrend
from smpldoc.health import Health
from smpldoc.logs import Log
from smpldoc.main import main
from smpldoc.sample_check import SampleCheck, keep_checking, sample_pdf
from tests.fake_relay import FakeRelay
from tests.test_main import free_port

TOOLS = all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "tesseract"))


class FakeReader:
    def __init__(self, text="Total: 12.50", drawn="WELL MILK", error=None):
        self.text, self.drawn, self.error = text, drawn, error

    def read(self, kind, data):
        if self.error is not None:
            raise self.error
        return Reading(tuple(Page(260.0, 130.0, source, tuple(
            Word(w, (0.1 + 0.2 * n, 0.1, 0.25 + 0.2 * n, 0.2), 1.0, 1, 1) for n, w in enumerate(words.split())))
            for source, words in (("pdf-text", self.text), ("ocr", self.drawn))), (("ocr", "fake", "1"),))


class FakeBucket:
    def __init__(self, down=False, answer=None):
        self.objects, self.down, self.answer = {}, down, answer

    def put(self, key, data):
        if self.down:
            raise BucketDown("403")
        self.objects[key] = data

    def get(self, key):
        return self.answer or self.objects.get(key)


class CheckCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.scratch, self.now = os.path.join(self.dir, "scratch"), [0.0]
        self.health = Health(clock=lambda: self.now[0], version="9.9.9")
        self.lines = []
        self.log = Log(lambda line: None, version="9.9.9", strict=True,
                       observe=lambda f: (self.lines.append(f), self.health.observe(f)))

    def check(self, reader="fake", **kw):
        c = SampleCheck(self.scratch, self.log, reader=FakeReader() if reader == "fake" else reader,
                        clock=lambda: self.now[0], sleep=lambda s: None, **kw)
        self.health.expect(c.fresh)
        return c

    def repair(self):
        return [(r["part"], r["code"]) for r in self.health.answer()["repair"]]


class SampleTest(CheckCase):
    def test_it_is_checking_until_the_sample_came_through_then_working(self):
        check = self.check()
        self.assertEqual(self.health.answer(), {"state": "checking", "repair": []})
        self.assertTrue(check.run())
        self.assertEqual(self.health.answer(), {"state": "working", "repair": []})
        self.assertEqual({f["component"] for f in self.lines}, {"engine.storage", "engine.extract", "engine.rules"})
        self.assertEqual({(f["event"], f["level"]) for f in self.lines}, {("sample.ok", "debug")})

    def test_an_old_result_says_nothing_about_now(self):
        self.check().run()
        self.now[0] += sample_check.STALE + 1
        self.assertEqual(self.health.answer()["state"], "checking")

    def test_nothing_is_left_behind(self):
        self.check().run()
        self.check(FakeReader(error=ReadError("no-reader"))).run()
        self.assertEqual(os.listdir(self.dir), ["scratch"])
        self.assertEqual(os.listdir(self.scratch), [])

    def test_a_stopped_reader_names_reading_and_clears_when_it_works_again(self):
        self.assertFalse(self.check(FakeReader(error=ReadError("no-reader"))).run())
        self.assertEqual(self.repair(), [("engine.extract", "SD-READ-105")])
        self.assertEqual(self.lines[-1]["error"], "no-reader")
        self.assertEqual(self.health.overall(), "warn", "mail is still collected, so not a 503")
        self.check().run()
        self.assertEqual(self.health.answer()["state"], "working")

    def test_a_reader_that_answers_without_the_words_is_not_working(self):
        for reader in (FakeReader(text="Total: 72.50"), FakeReader(drawn="")):
            self.assertFalse(self.check(reader).run())
            self.assertEqual(self.repair(), [("engine.extract", "SD-READ-105")])

    def test_a_reader_of_another_alphabet_need_not_know_the_drawn_letters(self):
        self.assertTrue(self.check(FakeReader(drawn="??"), languages="jpn").run())

    def test_a_full_disk_names_storage_only(self):
        with mock.patch("smpldoc.adapters.fs_blob.os.fsync", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertFalse(self.check().run())
        self.assertEqual(self.repair(), [("engine.storage", "SD-STORE-106")])
        self.assertEqual(self.health.overall(), "fail")
        self.assertEqual(os.listdir(self.scratch), [])

    def test_a_disk_that_fills_up_halfway_is_not_blamed_on_the_reader(self):
        self.check(FakeReader(error=OSError(errno.ENOSPC, "full"))).run()
        self.assertEqual(self.repair(), [("engine.storage", "SD-STORE-106")])

    def test_a_bucket_is_written_and_read_back_and_a_refusal_names_storage(self):
        bucket = FakeBucket()
        self.assertTrue(self.check(objects=lambda: bucket).run())
        self.assertEqual(list(bucket.objects), ["check/sample"], "one object, written over each time")
        for bad in (FakeBucket(down=True), FakeBucket(answer=b"old")):
            self.assertFalse(self.check(objects=lambda b=bad: b).run())
            self.assertEqual(self.repair(), [("engine.storage", "SD-STORE-106")])

    def test_rules_that_cannot_run_are_named(self):
        self.assertFalse(self.check(evaluate=mock.Mock(side_effect=RuleTimeout("slow"))).run())
        self.assertEqual(self.repair(), [("engine.rules", "SD-RULE-103")])

    def test_with_the_reader_off_a_text_file_goes_the_whole_way(self):
        self.assertTrue(self.check(reader=None).run())

    def test_a_pass_never_hides_stalled_work_or_a_broken_plugin(self):
        self.log({"lane": "engine", "component": "engine.flow", "event": "jobs.stalled", "level": "warn", "code": "SD-RUN-105"})
        self.check().run()
        self.assertEqual(self.repair(), [("engine.flow", "SD-RUN-105")])

    @unittest.skipUnless(TOOLS, "needs Poppler and Tesseract")
    def test_the_real_programs_read_both_pages(self):
        reader = LocalReader(self.scratch)
        self.assertEqual([p.source for p in reader.read("pdf", sample_pdf()).pages], ["pdf-text", "ocr"])
        self.assertTrue(self.check(reader, evaluate=GuardedEvaluator()).run(), self.lines)
        reader.tools["tesseract"] = "/bin/false"
        self.assertFalse(self.check(reader).run())
        self.assertEqual(self.repair(), [("engine.extract", "SD-READ-105")])


class AnswerTest(CheckCase):
    def test_each_repair_says_what_happened_and_what_to_do(self):
        self.log({"lane": "engine", "component": "engine.deliver", "event": "breaker.open", "level": "warn", "code": "SD-SEND-104"})
        _status, page = self.health.page()
        _level, what, do = CODES["SD-SEND-104"]
        self.assertEqual(page["answer"], {"state": "needs repair", "repair": [
            {"part": "engine.deliver", "name": "Forwarding", "code": "SD-SEND-104", "what": what, "do": do}]})


class RelayTest(CheckCase):
    def setUp(self):
        super().setUp()
        self.trend = CollectTrend(wall=lambda: self.now[0])
        self.health.watch("engine.mail_in", self.trend.problem, only=False)

    def see(self, *events):
        for event in events:
            f = {"lane": "engine", "component": "engine.runner" if event == "cycle" else "engine.mail_in", "event": event}
            if event == "relay_error":
                f.update(level="warn", code="SD-MAIL-101")
            self.now[0] += 30
            self.trend.observe(f)
            self.log(f)

    def test_failures_with_a_success_in_between_are_still_said(self):
        self.see(*["relay_error", "cycle"] * 2)
        self.assertEqual(self.repair(), [])
        self.see("relay_error", "relay_waiting")
        self.assertEqual(self.repair(), [("engine.mail_in", "SD-MAIL-106")])

    def test_one_long_outage_is_one_failure_and_is_over_when_the_relay_is_back(self):
        self.see("cycle", *["relay_error"] * 10)
        self.assertEqual(self.repair(), [("engine.mail_in", "SD-MAIL-101")])
        self.see("cycle")
        self.assertEqual(self.repair(), [])

    def test_a_refused_key_is_named_before_the_pattern(self):
        self.see(*["relay_error", "cycle"] * 3)
        self.log({"lane": "engine", "component": "engine.mail_in", "event": "relay_error", "level": "error", "code": "SD-MAIL-102"})
        self.assertEqual(self.repair(), [("engine.mail_in", "SD-MAIL-102")])

    def test_it_clears_after_enough_good_collections_or_a_day(self):
        self.see(*["relay_error", "cycle"] * 3, *["cycle"] * 14)
        self.assertEqual(self.repair(), [("engine.mail_in", "SD-MAIL-106")])
        self.see("cycle")  # the oldest failure leaves the last twenty
        self.assertEqual(self.repair(), [])
        self.see(*["relay_error", "cycle"] * 3)
        self.now[0] += 86401
        self.assertEqual(self.repair(), [])


class LoopTest(unittest.TestCase):
    def test_it_checks_again_sooner_after_a_failure_and_survives_an_error(self):
        waits, results = [], iter([True, False, RuntimeError("x")])

        class Check:
            def run(self):
                r = next(results)
                if isinstance(r, Exception):
                    raise r
                return r

        keep_checking(Check(), lambda s: waits.append(s) or len(waits) > 3)
        self.assertEqual(waits, [1, sample_check.EVERY, sample_check.AGAIN, sample_check.AGAIN])


class AskTest(CheckCase):
    def test_asking_wakes_the_check_and_waits_for_what_came_of_it(self):
        check = self.check()
        check.nudge = lambda: threading.Thread(target=check.run, daemon=True).start()
        self.assertTrue(check.ask(10))
        self.assertIsNotNone(check.last)
        check.nudge = lambda: None
        self.assertFalse(check.ask(0.01))


class RunningContainerTest(unittest.TestCase):
    def test_a_running_container_says_working_and_shows_no_job(self):
        relay, d, port = FakeRelay(), tempfile.mkdtemp(), free_port()
        self.addCleanup(relay.close)
        self.addCleanup(shutil.rmtree, d)
        env = {"SMPLDOC_DATA_DIR": os.path.join(d, "data"), "SMPLDOC_RELAY_URL": relay.url, "SMPLDOC_RELAY_TOKEN": "tok",
               "SMPLDOC_POLL_SECONDS": "1", "SMPLDOC_PORT": str(port), "SMPLDOC_READER": "off", "SMPLDOC_METRICS": "on", "SMPLDOC_RELAY_HEALTH": "on"}
        stop, err, answer = threading.Event(), io.StringIO(), None
        t = threading.Thread(target=lambda: main(["run"], env, out=io.StringIO(), err=err, stop=stop))
        t.start()
        try:
            deadline = time.time() + 30
            while time.time() < deadline and answer != {"state": "working", "repair": []}:
                time.sleep(0.1)
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        answer = json.loads(r.read())["answer"]
                except OSError:
                    pass
        finally:
            stop.set()
            t.join(30)
        self.assertEqual(answer, {"state": "working", "repair": []})
        self.assertEqual(relay.health_reports, [], "the retired setting stops no start and sends nothing")
        self.assertIn("setting.retired", err.getvalue())
        out = io.StringIO()
        main(["status"], env, out=out, err=io.StringIO())
        status = json.loads(out.getvalue())
        self.assertEqual((status["mailboxes"], status["jobs"]), ([], {}))
        self.assertNotIn("sample", err.getvalue().lower(), "a sample that went well is not written at info")


if __name__ == "__main__":
    unittest.main()

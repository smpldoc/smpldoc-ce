"""Storage outages and mail read again (docs/OPERATIONS.md, "Storage that stops taking writes" and "A job that
keeps breaking"): an outage of the storage is never held against a message or a job, it shows on /health, and
the work carries on by itself. A message that was set aside is read in full when a person reprocesses it."""
import errno
import io
import tempfile
import unittest
import urllib.error

from smpldoc.adapters.fs_strikes import FileStrikes
from smpldoc.adapters.s3_inbox import S3Error
from smpldoc.adapters.s3_objects import S3Objects
from smpldoc.adapters.s3_storage import StorageObjects
from smpldoc.adapters.memory import MemoryMailOut
from smpldoc.domain import runner as runner_mod
from smpldoc.domain.errors import StorageDown
from smpldoc.domain.runner import Runner
from smpldoc.domain.strikes import LIMIT, Strikes
from smpldoc.health import Health
from tests.fake_s3 import REGION, FakeS3
from tests.test_runner import mail
from tests.test_s3_storage import StaticCreds
from tests.test_self_healing import Case


class Outage(Case):
    def setUp(self):
        super().setUp()
        self.health, self.error = Health(), None
        real_put, real_append = self.blob.put, self.store.journal.append

        def refuse_or(real):
            def call(*a, **kw):
                if self.error is not None:
                    raise self.error
                return real(*a, **kw)
            return call
        self.blob.put, self.store.journal.append = refuse_or(real_put), refuse_or(real_append)

    def log(self, fields):
        self.logs.append(fields)
        self.health.observe(fields)

    def deliver(self, verdict="pass", **kw):
        self.mail.deliver(mail(**kw), "s@x.test", "acme@in.test", verdict)

    def storage(self):
        return self.health.snapshot()["engine.storage"]

    def test_mail_waits_out_a_long_outage_and_then_becomes_a_normal_job(self):
        self.deliver()
        r = self.runner(log=self.log)
        for error in (StorageDown("x"), OSError(errno.ENOSPC, "full")):
            self.error = error
            for _ in range(LIMIT + 2):
                self.assertEqual(r.run_once().deferred, 1)
        self.assertEqual(self.mail.inflight, {})  # given back, so the source keeps it
        self.assertEqual((self.storage()["status"], self.storage()["code"]), ("down", "SD-STORE-106"))
        self.error = None
        r.run_once()
        (job,) = self.jobs()
        self.assertEqual(job.status, "ready")
        self.assertEqual(self.storage()["status"], "ok")
        self.assertNotIn("SD-RUN-103", self.codes())

    def test_one_refusal_gives_the_rest_of_the_batch_back_untried(self):
        for n in range(3):
            self.deliver(message_id=f"<{n}@x>")
        fetched, real = [], self.mail.fetch
        self.mail.fetch = lambda m: fetched.append(m) or real(m)
        self.error = StorageDown("x")
        self.assertEqual(self.runner().run_once().deferred, 3)
        self.assertEqual(len(fetched), 1)
        self.error = None
        self.runner().run_once()
        self.assertEqual([j.status for j in self.jobs()], ["ready"] * 3)

    def test_storage_shows_as_working_again_when_only_held_mail_was_saved(self):
        self.deliver(verdict="fail")
        r = self.runner(log=self.log)
        self.error = StorageDown("x")
        r.run_once()
        self.error = None
        r.run_once()
        self.assertEqual((self.jobs()[0].status, self.storage()["status"]), ("held", "ok"))

    def test_a_job_in_progress_finishes_after_the_outage(self):
        self.deliver()
        test = self

        class DownMidJob(Runner):
            def _extract(self, job, readings):
                test.error = StorageDown("x")
                return super()._extract(job, readings)

        for _ in range(LIMIT + 2):
            self.runner(DownMidJob, log=self.log).run_once()
        self.error = None
        self.runner(log=self.log).run_once()
        self.assertEqual([j.status for j in self.jobs()], ["ready"])

    def test_a_forward_that_went_out_but_could_not_be_noted_is_not_sent_forever(self):
        self.deliver()
        r = self.runner(mail_out=MemoryMailOut(), log=self.log)
        r.run_once()
        self.store.add_target(self.acme.id, "books", "books@x.test")
        self.store.move_job(self.acme.id, self.jobs()[0].id, ["ready"], "ready", forward_target="books")
        self.error = StorageDown("x")
        for _ in range(LIMIT + 4):
            r.run_once()
        self.assertEqual(len(r.mail_out.sent), LIMIT)
        self.assertEqual(self.storage()["status"], "down")

    def test_another_kind_of_error_still_counts(self):
        self.deliver()
        self.error = OSError(errno.EPIPE, "not storage")
        r = self.runner()
        for _ in range(LIMIT):
            r.run_once()
            self.mail._queue.extend(self.mail.inflight.values())
            self.mail.inflight.clear()
        self.assertEqual(self.codes().count("SD-RUN-102"), LIMIT)

    def test_a_strike_given_back_leaves_the_earlier_ones(self):
        with tempfile.TemporaryDirectory() as d:
            for s in (Strikes(), FileStrikes(d)):
                s.begin("a"), s.begin("a")
                s.give_back("a")
                self.assertEqual(s.begin("a"), 2)
                s.give_back("a"), s.give_back("a"), s.give_back("a")
                self.assertEqual(s.begin("a"), 1)


class BucketErrors(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3(bucket="store")

    def objects(self, cls=StorageObjects):
        return cls("store", REGION, StaticCreds(), endpoint=self.s3.url)

    def test_a_bucket_that_cannot_be_used_is_storage_down(self):
        url = self.s3.url
        self.s3.close()
        o = StorageObjects("store", REGION, StaticCreds(), endpoint=url, timeout=2)
        with self.assertRaises(StorageDown) as unreachable:
            o.put("a", b"x")
        self.assertIsInstance(unreachable.exception, S3Error)  # who catches S3Error still does

    def test_a_refusal_of_one_object_is_not(self):
        self.addCleanup(self.s3.close)
        o = self.objects()
        o._opener = _Answers(400)
        with self.assertRaises(S3Error) as refused:
            o.put("a", b"x")
        self.assertNotIsInstance(refused.exception, StorageDown)
        for code in (403, 429, 503):
            o._opener = _Answers(code)
            with self.assertRaises(StorageDown):
                o.put("a", b"x")

    def test_a_plugins_bucket_is_never_the_storage(self):
        self.addCleanup(self.s3.close)
        o = self.objects(S3Objects)
        o._opener = _Answers(403)
        with self.assertRaises(S3Error) as refused:
            o.put("a", b"x")
        self.assertNotIsInstance(refused.exception, StorageDown)


class _Answers:
    def __init__(self, code):
        self.code = code

    def open(self, req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, self.code, "", {}, io.BytesIO())


class ReadAgain(Case):
    def set_aside(self, verdict="pass", **kw):
        """Mail that broke the engine while its parts were being read, now a failed job."""
        self.mail.deliver(mail(**kw), "s@x.test", "acme@in.test", verdict)
        real, runner_mod.parse_mail = runner_mod.parse_mail, lambda raw: 1 / 0
        try:
            r = self.runner()
            for _ in range(LIMIT + 1):
                r.run_once()
                self.mail._queue.extend(self.mail.inflight.values())
                self.mail.inflight.clear()
        finally:
            runner_mod.parse_mail = real
        (job,) = self.jobs()
        self.assertEqual((job.status, job.error), ("failed", "Quarantined"))
        return job

    def reprocess(self, job):
        self.assertTrue(self.store.move_job(self.acme.id, job.id, [job.status], "extracting"))
        self.runner().run_once()

    def ingested(self, job):
        return [e.outcome for e in self.store.list_events(self.acme.id, job.id) if e.step == "ingest"]

    def test_reprocessing_reads_the_email_in_full_as_a_new_job(self):
        for message_id in ("<m1@x>", ""):
            with self.subTest(message_id=message_id):
                self.setUp()
                old = self.set_aside(message_id=message_id, attachments=[("a.txt", "Invoice: 7\n")])
                self.reprocess(old)
                new = next(j for j in self.jobs() if j.id != old.id)
                self.assertEqual((new.status, new.subject, new.sender), ("ready", "Docs", "s@x.test"))
                self.assertEqual(self.ingested(new), ["ok"])  # its history starts like any other job's
                self.assertIn("a.txt", [d.filename for d in self.store.list_documents(self.acme.id, new.id)])
                self.assertIn("7", [v.value for v in self.store.list_field_values(self.acme.id, new.id)])
                self.assertEqual(self.store.get_job(self.acme.id, old.id).status, "closed")
                last = self.store.list_events(self.acme.id, old.id)[-1]
                self.assertIn(new.id, last.detail)

    def test_untrusted_mail_is_held_when_it_is_read_again(self):
        old = self.set_aside(verdict="fail")
        self.reprocess(old)
        new = next(j for j in self.jobs() if j.id != old.id)
        self.assertEqual(new.status, "held")
        self.assertEqual(self.ingested(new), ["held"])

    def test_doing_it_twice_or_after_a_crash_makes_one_job(self):
        old = self.set_aside()
        self.reprocess(old)
        self.store.move_job(self.acme.id, old.id, ["closed"], "ready")
        self.reprocess(self.store.get_job(self.acme.id, old.id))
        self.assertEqual(len(self.jobs()), 2)

    def test_mail_that_still_cannot_be_read_stays_failed(self):
        old = self.set_aside()
        real, runner_mod.parse_mail = runner_mod.parse_mail, lambda raw: 1 / 0
        try:
            self.reprocess(old)
        finally:
            runner_mod.parse_mail = real
        self.assertEqual([j.status for j in self.jobs()], ["failed"])

    def test_a_message_that_was_too_large_has_nothing_to_read_again(self):
        self.mail.deliver(b"x" * 50, "s@x.test", "acme@in.test", "pass")
        self.runner(max_message_bytes=10).run_once()
        (job,) = self.jobs()
        self.reprocess(job)
        self.assertEqual(len(self.jobs()), 1)


if __name__ == "__main__":
    unittest.main()

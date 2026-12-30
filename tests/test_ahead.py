"""Several emails at once (docs/OPERATIONS.md): the next emails are fetched and read beside the engine, which still takes
them in order and is the only one that writes. So the jobs, their steps and their order are the same as one at a time; the
time is not. A crash meanwhile must never set aside an email that did nothing wrong."""
import os
import tempfile
import threading
import unittest

from smpldoc import sizing
from smpldoc.adapters.fs_strikes import FileStrikes
from smpldoc.adapters.memory import MemoryMailIn
from smpldoc.adapters.plain_text import PlainTextExtractor
from smpldoc.adapters.relay_pull import RelayPull
from smpldoc.domain import reading as rd
from smpldoc.domain.ahead import Ahead, Size
from smpldoc.domain.errors import MessageTooLarge, StorageDown
from smpldoc.domain.runner import BATCH, CAREFUL_SECONDS, Runner
from smpldoc.plugin_host import PluginMailIn
from tests.test_runner import Crash, FakeReader, RunnerCase, scan_mail

WIDE = Size(readers=3, ahead=4)


def numbered(n, data=None):
    return scan_mail(files=((f"{n}.pdf", data or b"%PDF-1.4 " + str(n).encode()),)).replace(b"<scan@x.test>", f"<{n}@x.test>".encode()).replace(b"Subject: Scan", f"Subject: {n}".encode())


class Beside(MemoryMailIn):
    """A source like the relay: its emails can be fetched beside each other."""
    def __init__(self):
        super().__init__()
        self.fetched, self.acked, self.acks = [], [], None

    def beside(self, message):
        return True

    def fetch(self, message):
        self.fetched.append(message.id)
        return super().fetch(message)

    def ack(self, message):
        if self.acks:
            self.acks(message)
        self.acked.append(message.id)
        super().ack(message)


class Meeting:
    """Passes once `n` threads are inside at the same time, and says so when they never are."""
    def __init__(self, n):
        self.barrier, self.met = threading.Barrier(n), False

    def __call__(self):
        try:
            self.barrier.wait(5)
            self.met = True
        except threading.BrokenBarrierError:
            pass


class Case(RunnerCase):
    def setUp(self):
        super().setUp()
        self.mail, self.logs = Beside(), []

    def wide(self, reader=None, size=WIDE, cls=Runner, extractor=None, **kw):
        return cls(self.mail, self.store, self.blob, extractor or PlainTextExtractor(), sleep=self.sleeps.append, reader=reader or FakeReader(),
                   size=lambda: size, log=self.logs.append, **kw)

    def send(self, n, **kw):
        for i in range(n):
            self.deliver(numbered(i), **kw)

    def told(self):
        """Every job with what happened to it, in the order the journal has it."""
        return [(j.subject, j.status, self.steps(j), [(v.name, v.value) for v in self.store.list_field_values(self.acme.id, j.id)])
                for j in sorted(self.store.list_jobs(self.acme.id), key=lambda j: j.id)]


class SameWork(Case):
    def test_the_jobs_their_steps_and_the_order_are_the_same_as_one_at_a_time(self):
        def run(size):
            self.setUp()
            self.send(12)
            self.deliver(numbered("held"), verdict="fail")
            self.deliver(numbered("again-0", b"%PDF-1.4 0"))  # the same document as the first one
            summary = self.wide(size=size, batch=50).run_once()
            order = [(e["data"]["method"], e["data"]["args"].get("subject"), e["data"]["args"].get("step")) for e in self.store.journal.read()]
            return self.told(), order, summary
        one, many = run(Size()), run(WIDE)
        self.assertEqual(one, many)
        self.assertEqual(len(one[0]), 14)

    def test_emails_are_fetched_and_documents_read_at_the_same_time(self):
        fetching, reading = Meeting(3), Meeting(3)
        real, reader = self.mail.fetch, FakeReader()
        first = []

        def fetch(m):
            if not first:
                first.append(m)  # the engine's own
            elif not fetching.met:
                fetching()
            return real(m)
        self.mail.fetch, read = fetch, reader.read
        reader.read = lambda kind, data: (reading.met or reading(), read(kind, data))[1]
        self.send(8)
        self.wide(reader).run_once()
        self.assertTrue(fetching.met, "no three emails were fetched together")
        self.assertTrue(reading.met, "no three documents were read together")
        self.assertEqual([j[1] for j in self.told()], ["ready"] * 8)

    def test_each_email_is_fetched_once_read_once_and_acknowledged_before_the_cycle_ends(self):
        reader = FakeReader()
        self.send(9)
        self.wide(reader).run_once()
        self.assertEqual(sorted(self.mail.fetched), sorted(set(self.mail.fetched)))
        self.assertEqual((len(self.mail.fetched), len(reader.calls), len(self.mail.acked)), (9, 9, 9))
        self.assertEqual(self.mail.inflight, {})

    def test_a_job_is_saved_before_its_email_is_acknowledged(self):
        early = []
        self.mail.acks = lambda m: early.append(m.id) if not any(j.subject == str(int(m.id[3:]) - 1) for j in self.saved) else None
        real, self.saved = self.store.create_job, []
        self.store.create_job = lambda *a, **kw: (lambda made: (self.saved.append(made[0]), made)[1])(real(*a, **kw))
        self.send(6)
        self.wide().run_once()
        self.assertEqual((early, len(self.mail.acked)), ([], 6))

    def test_only_what_the_engine_would_read_is_read_and_only_what_it_would_fetch_is_fetched(self):
        reader = FakeReader()
        self.send(1)
        self.deliver(numbered("held"), verdict="fail")
        self.deliver(numbered("nobody"), recipient="nobody@in.test")
        self.deliver(numbered("large") + b"x" * 5000)
        self.wide(reader, max_message_bytes=4000).run_once()
        self.assertEqual((sorted(self.mail.fetched), len(reader.calls)), (["mem1", "mem2"], 1))


class Trouble(Case):
    def test_a_document_that_could_not_be_read_beside_others_is_read_again_alone(self):
        inside, alone, lock = [0], [], threading.Lock()

        class Tight(FakeReader):
            def read(self, kind, data):
                with lock:
                    inside[0] += 1
                try:
                    if threading.current_thread() is not threading.main_thread():
                        raise rd.ReadError("unreadable")  # memory ran short beside the others
                    alone.append(inside[0])
                    return super().read(kind, data)
                finally:
                    with lock:
                        inside[0] -= 1
        self.send(6)
        self.wide(Tight()).run_once()
        self.assertEqual([j[1] for j in self.told()], ["ready"] * 6)
        self.assertTrue(all(("Ref", "R-7") in j[3] or ("ref", "R-7") in j[3] for j in self.told()), self.told()[0])
        self.assertEqual(set(alone), {1})

    def test_an_email_that_cannot_be_fetched_waits_and_the_others_carry_on(self):
        real = self.mail.fetch
        self.mail.fetch = lambda m: (_ for _ in ()).throw(OSError("away")) if m.id == "mem3" else real(m)
        self.send(5)
        summary = self.wide().run_once()
        self.assertEqual((summary.completed, summary.deferred), (4, 1))
        self.assertEqual([m.id for m in self.mail.poll(10)], ["mem3"])

    def test_one_the_source_calls_too_large_is_shown_as_it_always_is(self):
        real = self.mail.fetch
        self.mail.fetch = lambda m: (_ for _ in ()).throw(MessageTooLarge("x")) if m.id == "mem2" else real(m)
        self.send(3)
        self.wide().run_once()
        self.assertEqual(sorted(j.error for j in self.store.list_jobs(self.acme.id)), ["", "", "TooLarge"])

    def test_storage_that_goes_down_leaves_the_rest_at_the_source(self):
        real, puts = self.blob.put, []

        def put(company, data):
            puts.append(1)
            if len(puts) > 4:
                raise StorageDown("full")
            return real(company, data)
        self.blob.put = put
        self.send(8)
        self.wide().run_once()
        done = len(self.store.list_jobs(self.acme.id))
        self.assertLess(done, 8)
        self.assertEqual(len(self.mail.poll(20)), 8 - done)

    def test_an_acknowledgement_that_fails_never_stops_the_work(self):
        self.mail.acks = lambda m: (_ for _ in ()).throw(OSError("away"))
        self.send(4)
        self.assertEqual(self.wide().run_once().completed, 4)
        self.assertEqual(sum(line["event"] == "message.waits" for line in self.logs), 4)


class Lease(Case):
    """Up to 100 emails a collection, worked on several at once, still never keeps an email past the relay's lease."""

    def test_what_cannot_begin_in_time_is_handed_back_and_each_email_is_done_once(self):
        now = [1_800_000_000]
        self.mail.lease = 300
        self.mail.acks = lambda _m: now.__setitem__(0, now[0] + 60)  # each email takes a minute
        self.send(10)
        r = self.wide(batch=100, clock=lambda: now[0])
        first = r.run_once()
        self.assertEqual((first.completed, first.deferred), (5, 5))
        self.assertIn(5, [e["count"] for e in self.logs if e.get("event") == "collect.handed_back"])
        self.assertEqual(r.run_once().completed, 5)
        jobs = self.store.list_jobs(self.acme.id)
        self.assertEqual(sorted(j.subject for j in jobs), sorted(str(i) for i in range(10)))
        self.assertEqual({j.status for j in jobs}, {"ready"})
        self.assertEqual(sorted(self.mail.acked), sorted(set(self.mail.acked)))
        self.assertEqual(len(self.mail.acked), 10)


class Crashes(Case):
    """The process dies while a bad document is read beside an email that did nothing wrong."""
    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now, self.deadly = 1000.0, threading.Event()

    def start(self):
        """A fresh process on the same data folder."""
        case, self.deadly = self, threading.Event()

        class Reader(FakeReader):
            def read(self, kind, data):
                if data.endswith(b"bad"):
                    case.deadly.set()  # the whole process dies, whatever the engine is doing
                    raise Crash()
                return super().read(kind, data)

        class Engine(PlainTextExtractor):
            def extract(self, *a):
                if case.beside:
                    case.deadly.wait(5)
                if case.deadly.is_set():
                    raise Crash()
                return super().extract(*a)
        return self.wide(Reader(), extractor=Engine(), strikes=FileStrikes(self.dir.name), clock=lambda: self.now)

    def lease_ends(self):
        for m in list(self.mail.inflight.values())[::-1]:
            self.mail.nack(m)

    def test_only_the_guilty_email_is_set_aside_and_every_other_one_is_done(self):
        self.send(2)
        self.deliver(numbered("bad", b"%PDF-1.4 bad"))
        self.deliver(numbered("last"))
        self.beside = True
        with self.assertRaises(Crash):
            self.start().run_once()
        self.beside = False  # from here nothing runs beside the engine, so a death is the engine's own email
        self.assertEqual(FileStrikes(self.dir.name).left(BATCH), 1)
        for _ in range(12):
            self.lease_ends()
            try:
                self.start().run_once()
            except Crash:
                continue
            break
        got = {j.subject or "bad": (j.status, j.error) for j in self.store.list_jobs(self.acme.id)}
        self.assertEqual(got, {"0": ("ready", ""), "1": ("ready", ""), "last": ("ready", ""), "bad": ("failed", "Quarantined")})

    def test_after_a_crash_it_goes_one_at_a_time_until_the_mail_has_come_back(self):
        self.beside = False
        FileStrikes(self.dir.name).begin(BATCH)  # what a crash leaves
        runner = self.start()
        self.send(3)
        runner.run_once()
        self.assertEqual([x for x in self.logs if x["event"] == "size"], [])
        self.now += CAREFUL_SECONDS
        self.send(3)
        runner.run_once()
        self.assertEqual([(x["readers"], x["ahead"]) for x in self.logs if x["event"] == "size"], [(3, 4)])
        self.assertEqual(FileStrikes(self.dir.name).left(BATCH), 0)  # and a good end clears it


class Helper(unittest.TestCase):
    def test_no_more_is_held_in_memory_than_allowed(self):
        class M:
            def __init__(self, i):
                self.id, self.size = str(i), 10
        messages, fetched = [M(i) for i in range(6)], []
        helper = Ahead(Size(1, 5), messages, fetch=lambda m: fetched.append(m.id) or b"", documents=lambda raw: (), read=None,
                       may_read=lambda m: False, max_bytes=25)
        for m in messages:
            helper.reached(m)
            self.assertLessEqual(sum(size for _, size in helper._raw.values()), 25)
            helper.raw(m)
        helper.finish()
        self.assertEqual(sorted(fetched), [str(i) for i in range(6)])

    def test_the_relay_can_and_a_plugins_files_cannot_be_fetched_beside_each_other(self):
        class Host:
            def owns(self, message):
                return message == "file"
        relay = PluginMailIn(RelayPull("https://relay.test", "t"), Host())
        self.assertEqual([relay.beside("mail"), relay.beside("file")], [True, False])
        self.assertFalse(PluginMailIn(MemoryMailIn(), Host()).beside("mail"))


class Sizing(unittest.TestCase):
    def machine(self, cpu="max 100000", limit="max", used=0, files=0, available=64 << 30, seen=8):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, text in {"cpu.max": cpu, "memory.max": str(limit), "memory.current": str(used), "memory.stat": f"anon 1\ninactive_file {files}\nactive_file 0\n",
                           "meminfo": f"MemTotal: 1 kB\nMemAvailable: {available >> 10} kB\n"}.items():
            with open(os.path.join(d.name, name), "w") as f:
                f.write(text)
        return sizing.auto(d.name, os.path.join(d.name, "meminfo"), seen)

    def test_it_fits_the_container(self):
        mb = 1 << 20
        for want, made in ((9 - 1, self.machine()),  # a big machine: as many as are any use
                           (2, self.machine(cpu="100000 100000", limit=512 * mb, used=60 * mb)),  # the smallest AWS machine
                           (1, self.machine(cpu="50000 100000", limit=512 * mb)),  # half a processor
                           (1, self.machine(limit=256 * mb, used=60 * mb)),  # little memory
                           (5, self.machine(cpu="400000 100000", limit=4096 * mb, used=60 * mb)),
                           (2, self.machine(cpu="100000 100000", limit=512 * mb, used=500 * mb, files=450 * mb))):  # files kept in memory are free
            self.assertEqual((made.readers, made.ahead), (want, want + 3))

    def test_a_machine_that_says_nothing_still_works(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sizing.auto(d, os.path.join(d, "none"), 2).readers, 3)

    def test_the_setting(self):
        from smpldoc.config import ConfigError, load
        base = {"SMPLDOC_DATA_DIR": "/tmp/x"}
        self.assertEqual(load(base, need_relay=False).parallel, "auto")
        self.assertEqual(sizing.sizer("auto"), sizing.auto)
        self.assertEqual(sizing.sizer(load({**base, "SMPLDOC_PARALLEL": "4"}, need_relay=False).parallel)(), Size(4, 7))
        self.assertFalse(sizing.sizer("1")().works_ahead)
        for bad in ("0", "17", "many"):
            with self.assertRaises(ConfigError):
                load({**base, "SMPLDOC_PARALLEL": bad}, need_relay=False)


if __name__ == "__main__":
    unittest.main()

"""The container's own sample document (docs/OPERATIONS.md, "One answer"): it goes the whole way, from an email to a
result, with the same reader, rules and storage a real one uses, so /health can say "working" because it was tried.

Nothing real is touched. The sample has a journal, a database and files of its own, in a scratch folder that is removed
afterwards. With bucket storage, one small object, `check/sample`, is written over and read back. Lines
about the sample's steps stay out of the log and the counts; only what came of it is said, for the part at fault:

  storage first (nothing else can work without it), then reading, then the routing rules.
"""
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage

from smpldoc.adapters.fs_blob import FileBlob
from smpldoc.adapters.fs_bundle_store import FileBundleStore
from smpldoc.adapters.fs_journal import FileJournal
from smpldoc.adapters.plain_text import PlainTextExtractor
from smpldoc.adapters.sqlite_store import SqliteStore
from smpldoc.domain.journaled_store import JournaledStore
from smpldoc.domain.models import Condition, Inbound
from smpldoc.domain.runner import DISK_DOWN, Runner

EVERY, AGAIN = 1800, 300  # seconds between checks: when the last one went well, and when it did not
STALE = 3 * EVERY  # a result older than this says nothing about now
PROBE_BYTES = 256 * 1024  # what must fit on the disk
OBJECT = "check/sample"
CODE = {"storage": "SD-STORE-106", "extract": "SD-READ-105", "rules": "SD-RULE-103"}
TOTAL, DRAWN = "12.50", ("WELL", "MILK")
# Letters as pen strokes on a 4 by 6 grid. A page of strokes has no text of its own, so it is read as a scan is.
_STROKES = {"W": "0,6 1,0 2,4 3,0 4,6", "E": "4,6 0,6 0,0 4,0|0,3 3,3", "L": "0,6 0,0 4,0", "M": "0,0 0,6 2,2 4,6 4,0",
            "I": "2,0 2,6", "K": "0,0 0,6|4,6 0,3 4,0"}


def sample_pdf(lines=("smpldoc sample document", f"Total: {TOTAL}"), drawn=DRAWN) -> bytes:
    """Two pages: one with its own text, a line for each of `lines` (plain letters, no brackets), and one that is only a drawing."""
    text = ("BT /F1 14 Tf 20 " + str(90 + 18 * max(0, len(lines) - 2)) + " Td 18 TL " + " T* ".join(f"({x}) Tj" for x in lines) + " ET").encode()
    pen, height = ["4 w 1 J 1 j"], 130 + 18 * max(0, len(lines) - 2)
    for row, word in enumerate(drawn):
        for n, letter in enumerate(word):
            for line in _STROKES[letter].split("|"):
                points = [tuple(int(c) for c in p.split(",")) for p in line.split()]
                at = [f"{30 + n * 32 + x * 5} {80 - row * 50 + y * 5}" for x, y in points]
                pen.append(f"{at[0]} m " + " ".join(f"{p} l" for p in at[1:]) + " S")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for n, content in enumerate((text, "\n".join(pen).encode())):
        objects += [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 260 %d] /Resources << /Font << /F1 3 0 R >> >> "
                    b"/Contents %d 0 R >>" % (height, 5 + 2 * n), b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content)]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return bytes(out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))


class _OneMail:
    """A mail source that holds the sample and nothing else."""

    def __init__(self, attachment, content_type, filename):
        mail = EmailMessage()
        mail["From"], mail["Subject"] = "sample@smpldoc.invalid", "Sample"
        mail.set_content("The container's own sample.")
        kind, sub = content_type.split("/")
        mail.add_attachment(attachment, maintype=kind, subtype=sub, filename=filename)
        self.raw = mail.as_bytes()

    def poll(self, batch, collect_now=False):
        return [Inbound("sample", "sample", "sample@smpldoc.invalid", "sample@smpldoc.invalid", "pass", len(self.raw))]

    def fetch(self, message):
        return self.raw

    def ack(self, message):
        pass

    nack = ack


class _Reader:
    """The reader, noting when it was the disk that stopped it."""

    def __init__(self, reader):
        self.reader, self.disk = reader, False

    def read(self, kind, data):
        try:
            return self.reader.read(kind, data)
        except OSError as exc:
            self.disk = exc.errno in DISK_DOWN
            raise


class _Text:
    """Keeps the text the search index would be given."""

    def __init__(self):
        self.text = ""

    def put(self, company, job, document, name, text):
        self.text += text + "\n"


class SampleCheck:
    def __init__(self, scratch, log, *, reader=None, languages="eng", evaluate=None, objects=None, clock=time.monotonic,
                 sleep=time.sleep):
        """scratch: a folder on the disk that holds the data. reader: None when reading PDFs and images is off.
        objects: a function that opens the storage bucket, or None when the data folder is the storage."""
        self.scratch, self.log, self.reader, self.evaluate = scratch, log, reader, evaluate
        self.objects, self.clock, self.sleep = objects, clock, sleep
        self.latin = "eng" in languages.split("+")  # another alphabet's reader need not know these letters
        self._done = None  # when the last check ended
        self.last = None  # the same, as a time a person can read
        self.nudge = lambda: None  # wakes the thread that checks (keep_checking)
        self._ended, self._runs = threading.Condition(), 0

    def fresh(self) -> bool:
        """Has the sample been through lately? /health says "working" only then."""
        return self._done is not None and self.clock() - self._done < STALE

    def run(self) -> bool:
        started = self.clock()
        bad, error = self._try()
        ms = int((self.clock() - started) * 1000)
        for part in ("storage", "extract", "rules"):
            if part == bad:  # what comes after it was not tried
                self.log({"lane": "engine", "component": f"engine.{part}", "event": "sample.failed", "level": "error",
                          "code": CODE[part], "error": error, "ms": ms})
                break
            self.log({"lane": "engine", "component": f"engine.{part}", "event": "sample.ok", "level": "debug", "ms": ms})
        self._done, self.last = self.clock(), datetime.now(timezone.utc)
        with self._ended:
            self._runs += 1
            self._ended.notify_all()
        return bad is None

    def ask(self, seconds=20) -> bool:
        """Check now, for a person who waits. False when it has not ended in time; it still goes on."""
        with self._ended:
            before = self._runs
            self.nudge()
            return self._ended.wait_for(lambda: self._runs > before, seconds)

    def _try(self):
        """(the part at fault or None, the error's class name)."""
        work = None
        try:
            try:
                os.makedirs(self.scratch, mode=0o700, exist_ok=True)
                work = tempfile.mkdtemp(prefix="sample-", dir=self.scratch)
                blob = FileBlob(os.path.join(work, "blobs"))
                probe = os.urandom(PROBE_BYTES)
                if blob.get("probe", blob.put("probe", probe)) != probe:
                    return "storage", "Different"
                if self.objects is not None:
                    bucket, mark = self.objects(), datetime.now(timezone.utc).isoformat().encode()
                    bucket.put(OBJECT, mark)
                    if bucket.get(OBJECT) != mark:
                        return "storage", "Different"
            except Exception as exc:  # noqa: BLE001 - whatever stops a save is the storage's trouble; the class only
                return "storage", type(exc).__name__
            return self._whole_way(work, blob)
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)

    def _whole_way(self, work, blob):
        if self.reader is not None:
            attachment = (sample_pdf(), "application/pdf", "sample.pdf")
        else:
            attachment = (f"Total: {TOTAL}\n".encode(), "text/plain", "sample.txt")
        seen, lines, reader = _Text(), [], _Reader(self.reader) if self.reader is not None else None
        own = os.path.join(work, "journal")
        os.makedirs(own, mode=0o700)
        store = JournaledStore(SqliteStore(":memory:"), FileJournal(own), actor="sample", scratch=lambda: SqliteStore(":memory:"))
        try:
            company = store.add_company("sample", "Sample")
            store.add_rule(company.id, "sample", "close", "", [Condition("subject", "^Sample$")])
            try:
                Runner(_OneMail(*attachment), store, blob, PlainTextExtractor(), bundles=FileBundleStore(os.path.join(work, "bundles")),
                       reader=reader, evaluate=self.evaluate, log=lines.append, index=seen, sleep=self.sleep).run_once()
            except Exception as exc:  # noqa: BLE001 - a check never stops the container
                lines.append({"error": type(exc).__name__})
            jobs = store.list_jobs(company.id)
            status = jobs[0].status if jobs else ""
        finally:
            store.close()
        trouble = [line for line in lines if line.get("error") or line.get("reason")]
        error = trouble[-1].get("error") or trouble[-1]["reason"] if trouble else "Different"
        if (reader and reader.disk) or any(str(line.get("code", "")).startswith("SD-STORE-") for line in lines):
            return "storage", error
        words = seen.text.upper()
        wanted = (TOTAL, *(DRAWN if self.reader is not None and self.latin else ()))
        if not all(w in words for w in wanted):
            return "extract", error
        return (None, "") if status == "closed" else ("rules", error)


def keep_checking(check, wait) -> None:
    """Runs in its own thread, so a slow reader or bucket holds up no mail. wait(seconds): true when the container stops."""
    pause = 1  # the first collection goes first
    while not wait(pause):
        try:
            pause = EVERY if check.run() else AGAIN
        except Exception:  # noqa: BLE001 - tried again; without a result /health stops saying "working"
            pause = AGAIN

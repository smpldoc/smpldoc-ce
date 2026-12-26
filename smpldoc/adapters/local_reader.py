"""Read PDFs and images on this machine, with no network and no AI service (docs/BUNDLE_FORMAT.md).

- A PDF's own text and word positions come from Poppler's `pdftotext -bbox-layout`.
- A page with no text of its own (a scan) is drawn as an image by `pdftoppm` and read by Tesseract.
- TIFF, JPEG and PNG files are read by Tesseract, every page of a TIFF.

Documents are untrusted input to C programs, so every call:
- runs as a separate program, never through a shell, with a clean environment;
- has a time limit, and memory, CPU and file-size limits set before it starts;
- reads its input from a private scratch folder that is removed afterwards;
- gets one PDF page at a time, drawn no larger than MAX_SIDE_PX on its long side.
The page count is checked before anything is drawn. A file that cannot be read raises `ReadError` with a
short code; nothing from the document is ever put in an error.
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from smpldoc.domain.reading import Page, Reading, ReadError, Word

MAX_SIDE_PX = 5000  # the long side of a drawn PDF page, in pixels
ASSUMED_DPI = 300  # images rarely say their real size; scanners mostly use 300
MIN_TEXT_CHARS = 20  # fewer letters and digits than this on a PDF page: read the pixels too, keep what found more
MAX_PICTURES, PICTURE_SIDE_PX, MAX_PICTURE_BYTES = 5, 2000, 15_000_000  # what an AI reader is sent (docs/modules/openrouter.md)
EXT = {"pdf": "pdf", "tiff": "tif", "jpeg": "jpg", "png": "png"}
_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}
_BAD_XML = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_VERSION = re.compile(rb"(\d+\.\d+(?:\.\d+)?)")
_XHTML = "{http://www.w3.org/1999/xhtml}"
# Set the limits in a tiny Python step, then replace it with the program: no shell, nothing to quote.
_LIMIT = ("import os,resource as r,sys\n"
          "m,c,f=(int(x) for x in sys.argv[1:4])\n"
          "r.setrlimit(r.RLIMIT_AS,(m,m));r.setrlimit(r.RLIMIT_CPU,(c,c));r.setrlimit(r.RLIMIT_FSIZE,(f,f))\n"
          "os.execv(sys.argv[4],sys.argv[4:])")


class LocalReader:
    def __init__(self, scratch_dir, *, languages="eng", max_pages=100, max_bytes=25_000_000, timeout=120.0,
                 memory_bytes=512 << 20, which=shutil.which, progress=None):
        self.scratch, self.languages, self.max_pages = scratch_dir, languages, max_pages
        self.progress = progress or (lambda: None)  # the watchdog's pulse: a long PDF is progress, page by page
        self.max_bytes, self.timeout, self.memory = max_bytes, timeout, memory_bytes
        self.tools = {name: which(name) for name in ("pdftotext", "pdftoppm", "tesseract")}
        self._versions = None

    # ---- what is installed ----------------------------------------------------------------------
    def versions(self) -> dict:
        """{"poppler": ..., "tesseract": ...} for the programs found; {} when they are missing."""
        if self._versions is None:
            self._versions = {}
            if all(self.tools.values()):
                try:
                    poppler = self._run(["pdftotext", "-v"], timeout=10)
                    tess = self._run(["tesseract", "--version"], timeout=10)
                    self._versions = {"poppler": version_in(poppler.stdout + poppler.stderr),
                                      "tesseract": version_in(tess.stdout + tess.stderr)}
                except (OSError, subprocess.SubprocessError):
                    pass
        return self._versions

    # ---- reading -----------------------------------------------------------------------------
    def read(self, kind: str, data: bytes) -> Reading:
        if kind not in EXT:
            raise ValueError(f"not a kind this reader knows: {kind!r}")
        if len(data) > self.max_bytes:
            raise ReadError("too-large")
        versions = self.versions()
        if not versions:
            raise ReadError("no-reader")
        os.makedirs(self.scratch, mode=0o700, exist_ok=True)
        work = tempfile.mkdtemp(prefix="read-", dir=self.scratch)
        try:
            path = os.path.join(work, "in." + EXT[kind])
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(data)
            if kind == "pdf":
                return self._read_pdf(work, path, versions)
            pages = tiff_pages(data) if kind == "tiff" else 1
            if pages > self.max_pages:
                raise ReadError("too-many-pages")
            done = self._ok(self._run(["tesseract", path, "stdout", "-l", self.languages, "tsv"], cwd=work,
                                      timeout=self.timeout * pages))
            found = parse_tsv(done.stdout)
            if not found:
                raise ReadError("unreadable")
            return Reading(tuple(Page(w * 72 / ASSUMED_DPI, h * 72 / ASSUMED_DPI, "ocr", tuple(words)) for w, h, words in found),
                           (("ocr", "tesseract", versions["tesseract"]),))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def pictures(self, kind: str, data: bytes) -> list:
        """The document's first pages as pictures an AI model takes: [(content type, bytes)]. Empty when there is no way to
        make them: a file that does not open, a TIFF, or pictures too large to send."""
        if kind in ("png", "jpeg"):
            out = [(f"image/{kind}", data)]
        elif kind == "pdf" and self.tools["pdftoppm"] and len(data) <= self.max_bytes:
            out = self._draw(data)
        else:
            return []
        return out if sum(len(p) for _, p in out) <= MAX_PICTURE_BYTES else []

    def pages(self, kind: str, data: bytes) -> list:
        """The same for a person looking at the document in the portal, where a TIFF is shown too. Nothing here leaves the machine."""
        made = self.searchable_pdf(kind, data) if kind == "tiff" else b""
        return self._draw(made) if made else self.pictures(kind, data)

    def searchable_pdf(self, kind: str, data: bytes) -> bytes:
        """A scan as a PDF whose text can be selected and searched: the same picture with the words under it. b"" when it
        cannot be made. A PDF is already one, so only images are taken."""
        if kind not in ("tiff", "png", "jpeg") or not self.tools["tesseract"] or len(data) > self.max_bytes:
            return b""
        pages = 1
        if kind == "tiff":
            try:
                pages = tiff_pages(data)
            except ReadError:
                return b""
        if pages > self.max_pages:
            return b""
        os.makedirs(self.scratch, mode=0o700, exist_ok=True)
        work = tempfile.mkdtemp(prefix="pdf-", dir=self.scratch)
        try:
            path = os.path.join(work, "in." + EXT[kind])
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(data)
            done = self._run(["tesseract", path, "stdout", "-l", self.languages, "pdf"], cwd=work, timeout=self.timeout * pages)
            return done.stdout if done.returncode == 0 and done.stdout.startswith(b"%PDF-") else b""
        except ReadError:
            return b""
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _draw(self, data):
        os.makedirs(self.scratch, mode=0o700, exist_ok=True)
        work, out = tempfile.mkdtemp(prefix="draw-", dir=self.scratch), []
        try:
            path = os.path.join(work, "in.pdf")
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(data)
            for n in range(1, MAX_PICTURES + 1):
                done = self._run(["pdftoppm", "-f", str(n), "-l", str(n), "-scale-to", str(PICTURE_SIDE_PX), "-gray", "-png",
                                  "-singlefile", path], cwd=work, timeout=30)
                if done.returncode != 0 or not done.stdout:
                    break  # past the last page, or a page that cannot be drawn
                out.append(("image/png", done.stdout))
        except ReadError:  # a page took too long: what was drawn before it is sent
            pass
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return out

    def _read_pdf(self, work, path, versions):
        done = self._run(["pdftotext", "-f", "1", "-l", str(self.max_pages + 1), "-bbox-layout", "-enc", "UTF-8", path, "-"],
                         cwd=work, timeout=self.timeout)
        if done.returncode != 0 and b"password" in done.stderr.lower():
            raise ReadError("encrypted")
        found = parse_bbox(self._ok(done).stdout)
        if not found:
            raise ReadError("unreadable")
        if len(found) > self.max_pages:
            raise ReadError("too-many-pages")
        pages, ocr = [], False
        for n, (w, h, words) in enumerate(found, 1):
            self.progress()
            own = _letters(words)
            if own >= MIN_TEXT_CHARS:
                pages.append(Page(w, h, "pdf-text", tuple(words)))
                continue
            dpi = render_dpi(w, h)
            image = self._ok(self._run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", str(dpi), "-gray", "-png",
                                        "-singlefile", path], cwd=work, timeout=self.timeout)).stdout
            read = self._ok(self._run(["tesseract", "stdin", "stdout", "-l", self.languages, "--dpi", str(dpi), "tsv"],
                                      cwd=work, timeout=self.timeout, data=image))
            pixels = parse_tsv(read.stdout)
            seen = pixels[0][2] if pixels else []
            if own and _letters(seen) <= own:  # a short page of real text: the PDF's own words are exact
                pages.append(Page(w, h, "pdf-text", tuple(words)))
            else:  # a scan, perhaps with a stamped page number: the pixels hold the document
                ocr = True
                pages.append(Page(w, h, "ocr", tuple(seen)))
        engines = [("split", "poppler", versions["poppler"]), ("pdf-text", "poppler", versions["poppler"])]
        if ocr:
            engines.append(("ocr", "tesseract", versions["tesseract"]))
        return Reading(tuple(pages), tuple(engines))

    # ---- running a program -------------------------------------------------------------------
    def _run(self, argv, *, timeout, cwd=None, data=None):
        tool = self.tools[argv[0]]
        limits = [str(self.memory), str(int(timeout) + 5), str(256 << 20)]
        try:
            return subprocess.run([sys.executable, "-I", "-S", "-c", _LIMIT, *limits, tool, *argv[1:]],
                                  input=data, capture_output=True, timeout=timeout, cwd=cwd, env=_ENV)
        except subprocess.TimeoutExpired:
            raise ReadError("timeout") from None

    @staticmethod
    def _ok(done):
        if done.returncode != 0:
            raise ReadError("unreadable")
        return done


# ---- pure helpers, tested with recorded output --------------------------------------------------
def parse_bbox(xhtml: bytes) -> list:
    """pdftotext -bbox-layout output -> [(width_pt, height_pt, [Word, ...]), ...], one per page."""
    try:
        root = ET.fromstring(_BAD_XML.sub(b"", xhtml))
        pages = []
        for page in root.iter(_XHTML + "page"):
            w, h = float(page.get("width")), float(page.get("height"))
            if not (w > 0 and h > 0):
                raise ValueError("page size")
            words, block_n = [], 0
            for block in page.iter(_XHTML + "block"):
                block_n += 1
                for line_n, line in enumerate(block.iter(_XHTML + "line"), 1):
                    for word in line.iter(_XHTML + "word"):
                        text = (word.text or "").strip()
                        if text:
                            box = _box(float(word.get("xMin")), float(word.get("yMin")), float(word.get("xMax")),
                                       float(word.get("yMax")), w, h)
                            words.append(Word(text, box, 1.0, block_n, line_n))
            pages.append((w, h, words))
        return pages
    except (ET.ParseError, TypeError, ValueError):
        raise ReadError("unreadable") from None


def parse_tsv(tsv: bytes) -> list:
    """tesseract ... tsv output -> [(width_px, height_px, [Word, ...]), ...], one per page."""
    pages = {}
    try:
        for row in tsv.decode("utf-8", errors="replace").splitlines()[1:]:
            if not row.strip():
                continue
            cols = row.split("\t")
            if len(cols) < 11:
                raise ValueError("short row")
            level, page_n, block, par, line = (int(c) for c in cols[:5])
            left, top, width, height = (int(c) for c in cols[6:10])
            if level == 1:
                pages[page_n] = (width, height, [])
                continue
            text = cols[11].strip() if len(cols) > 11 else ""
            if level != 5 or not text or page_n not in pages:
                continue
            w, h, words = pages[page_n]
            conf = min(max(float(cols[10]) / 100, 0.0), 1.0)
            words.append(Word(text, _box(left, top, left + width, top + height, w, h), round(conf, 4), block, par * 100000 + line))
    except ValueError:
        raise ReadError("unreadable") from None
    return [pages[n] for n in sorted(pages) if pages[n][0] > 0 and pages[n][1] > 0]


def tiff_pages(data: bytes, limit: int = 10000) -> int:
    """How many pages a TIFF holds, by walking its chain of directories. Anything odd is unreadable."""
    try:
        order = {b"II": "<", b"MM": ">"}[data[:2]]
        offset, seen = struct.unpack_from(order + "I", data, 4)[0], set()
        while offset:
            if offset in seen or offset + 2 > len(data) or len(seen) >= limit:
                raise ValueError("bad directory chain")
            seen.add(offset)
            count = struct.unpack_from(order + "H", data, offset)[0]
            offset = struct.unpack_from(order + "I", data, offset + 2 + 12 * count)[0]
    except (KeyError, struct.error, ValueError):
        raise ReadError("unreadable") from None
    if not seen:
        raise ReadError("unreadable")
    return len(seen)


def version_in(output: bytes) -> str:
    m = _VERSION.search(output)
    return m.group(1).decode() if m else "unknown"


def render_dpi(width_pt: float, height_pt: float) -> int:
    """300 dpi, or less so that the long side stays within MAX_SIDE_PX."""
    return max(1, min(ASSUMED_DPI, int(MAX_SIDE_PX * 72 / max(width_pt, height_pt))))


def _letters(words) -> int:
    return sum(c.isalnum() for word in words for c in word.text)


def _box(x0, y0, x1, y1, w, h):
    def clamp(v):
        return round(min(max(v, 0.0), 1.0), 4)
    return (clamp(x0 / w), clamp(y0 / h), clamp(x1 / w), clamp(y1 / h))

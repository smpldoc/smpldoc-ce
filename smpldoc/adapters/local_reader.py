"""Read PDFs and images on this machine, with no network and no AI service (docs/BUNDLE_FORMAT.md).

- A PDF's own text and word positions come from Poppler's `pdftotext -bbox-layout`.
- A page with no text of its own (a scan) is drawn as an image by `pdftoppm` and read by Tesseract.
- A JPEG or PNG is put on a one-page PDF so that `pdftoppm` draws it too, enlarged, turned or straightened.
- A TIFF is put on a PDF too, a page for each of its pages, when it is stored in a way a PDF can hold (`tiff_pdf`);
  any other TIFF, and any picture Poppler cannot draw, is read by Tesseract as it is, once.

Text in pixels is read several times (PASSES) and the readings are put together word by word (`combine`):
- the first reading shows how high the text is, whether it leans and whether anything was read at all;
- a page that read badly is tried turned: on its side and upside down, or, when a small drawing shows that its
  lines run at another angle (`line_angle`), the four ways they can run; the best turn is kept;
- the page is drawn again so that its words are about TEXT_PX high, the size Tesseract reads best, and upright;
- each pass reads that drawing with another page layout, threshold or size; where the readings differ, the
  text with the most confidence behind it wins, and a word only one reading found is kept if it was sure enough;
- a pass is left out where it would add nothing: all but one when two readings agree on nearly every word, the
  pass at another size when they agree on most, the passes at half size when few numbers are left in doubt; and
  once the page has used a good part of its time, only the two passes that find most are still made;
- every word says how far the readings agreed on it (`Word.agree`, `Word.others`), and what else Tesseract
  weighed for each of its characters (`Word.chars`, from `lstm_choice_mode=2`, which only hOCR output carries).

Documents are untrusted input to C programs, so every call:
- runs as a separate program, never through a shell, with a clean environment;
- has a time limit, and memory, CPU and file-size limits set before it starts;
- reads its input from a private scratch folder that is removed afterwards;
- gets one PDF page at a time, drawn no larger than MAX_SIDE_PX on its long side;
- shares one time limit with all the other readings of its page.
The page count is checked before anything is drawn. A file that cannot be read raises `ReadError` with a
short code; nothing from the document is ever put in an error.
"""
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib

from smpldoc.domain.reading import Page, Reading, ReadError, Word

MAX_SIDE_PX = 5000  # the long side of a drawn PDF page, in pixels
ASSUMED_DPI = 300  # images rarely say their real size; scanners mostly use 300
MIN_TEXT_CHARS = 20  # fewer letters and digits than this on a PDF page: read the pixels too, keep what found more
MAX_PICTURES, PICTURE_SIDE_PX, MAX_PICTURE_BYTES = 5, 2000, 15_000_000  # what an AI reader is sent (docs/modules/openrouter.md)
TEXT_PX = 28  # the height of a word, in pixels, that Tesseract reads best: it loses words below 16 and above 70
FIRST_SIDE_PX = 1500  # a picture's long side for the first reading, before the height of its text is known
MAX_ZOOM = 4  # a picture is enlarged at most this much: more adds no detail
READ_DPI = 300  # what Tesseract is told: words TEXT_PX high are ordinary print at this resolution
POOR = 0.25  # fewer than this share of the words read with confidence: the page may be on its side
UPRIGHT, CERTAIN = 20, 0.9  # this many words read with this much confidence: the page stands the right way up
LEAN_DEGREES = 1.0  # text leaning more than this is straightened: a line would drift half its height in 30 letters
SURE, FLOOR = 0.5, 0.3  # a word read with confidence; the least for a word that only one extra reading found
CHOICE = 0.1  # another character Tesseract weighed for a place in a word is kept when it was at least this likely
SETTLED = 0.98  # two readings that give this share of the words alike, each with confidence: more readings add nothing
CLEAR = 0.8  # two readings that give this share alike: the print is clear, and a reading at another size adds nothing
DOUBT = 0.25  # no more than this share of the numbers still in doubt after the full-size passes: half size adds nothing
SPEND = 0.25  # the share of a page's time limit after which only the passes made "always" are still started
ANGLE_SIDE_PX = 400  # the long side of the small drawing that shows which way the lines of text run
REDRAW_KEEPS = 0.8  # a page drawn again at a new size or angle is kept unless it reads less than this share of before
READABLE_LEAN = 10.0  # Tesseract still reads enough of a page that leans this much for `leaning` to measure it
# Each pass: (size against TEXT_PX, Tesseract page layout, threshold method, other settings, when it is made). Layout
# 6 is one block of text, 11 is scattered words. Method 0 is one threshold for the page, 2 follows uneven light
# (Sauvola). The two passes at half size cost less than half a pass each and see the page another way: print
# larger than the rest comes to the size that reads best, and marks inside a character (the stroke through a
# zero) fade. They are for numbers, so they are made when numbers are in "doubt". The pass at another size finds
# words on a page that reads badly, so it is made when the print is "unclear". The passes that find most come first
# and are made "always"; the others only while the page has time to "spare" (SPEND).
PASSES = ((1.0, 6, 2, (), "always"), (1.0, 6, 0, (), "always"), (1.0, 11, 0, (), "always"),
          (1.0, 6, 2, ("thresholding_kfactor=0.2",), "spare"), (0.5, 6, 2, (), "doubt"), (0.5, 6, 0, (), "doubt"),
          (0.7, 6, 2, (), "unclear"))
BANDS = 256  # the strips across a page that its words are sorted into when readings are put together
EXT = {"pdf": "pdf", "tiff": "tif", "jpeg": "jpg", "png": "png"}
_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"}
_BAD_XML = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ENTITY = re.compile(rb"<!ENTITY", re.I)  # neither program declares one, and one can stand for any amount of text
_VERSION = re.compile(rb"(\d+\.\d+(?:\.\d+)?)")
_XHTML = "{http://www.w3.org/1999/xhtml}"
_BBOX, _WCONF = re.compile(r"\bbbox (\d+) (\d+) (\d+) (\d+)"), re.compile(r"\bx_wconf (\d+(?:\.\d+)?)")
_PGM = re.compile(rb"P5\s+(\d+)\s+(\d+)\s+255\s")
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
            if kind != "tiff":
                try:
                    picture_pdf(kind, data)
                except ValueError:  # a kind of picture Poppler cannot be handed: Tesseract reads it as it is
                    pass
                else:
                    try:
                        width, height, words = self._read_picture(work, kind, data)
                    except ReadError as e:
                        if e.code != "unreadable":
                            raise
                    else:  # a picture Poppler could not draw after all is left to Tesseract, like the kinds above
                        return Reading((Page(width * 72 / ASSUMED_DPI, height * 72 / ASSUMED_DPI, "ocr", tuple(words)),),
                                       (("ocr", "tesseract", versions["tesseract"]),))
            pages = tiff_pages(data) if kind == "tiff" else 1
            if pages > self.max_pages:
                raise ReadError("too-many-pages")
            if kind == "tiff":
                try:
                    as_pdf = tiff_pdf(data)
                except ValueError:  # a kind of TIFF Poppler cannot be handed: Tesseract reads it as it is
                    pass
                else:
                    with open(os.open(os.path.join(work, "tiff.pdf"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                        f.write(as_pdf)
                    try:
                        seen = self._read_pdf(work, os.path.join(work, "tiff.pdf"), versions).pages
                    except ReadError as e:
                        if e.code != "unreadable":
                            raise
                    else:  # a TIFF Poppler drew blank, every page of it, is left to Tesseract like the kinds above
                        if len(seen) == pages and any(page.words for page in seen):
                            return Reading(seen, (("ocr", "tesseract", versions["tesseract"]),))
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
            size, seen = self._read_pixels(lambda zoom, angle, left, n=n, dpi=dpi: self._draw_page(work, path, n, dpi * zoom, angle, left),
                                           1.0, MAX_SIDE_PX / (max(w, h) * dpi / 72), (w, h))
            if own and _letters(seen) <= own:  # a short page of real text: the PDF's own words are exact
                pages.append(Page(w, h, "pdf-text", tuple(words)))
            else:  # a scan, perhaps with a stamped page number: the pixels hold the document
                ocr = True
                pages.append(Page(size[0], size[1], "ocr", tuple(seen)))
        engines = [("split", "poppler", versions["poppler"]), ("pdf-text", "poppler", versions["poppler"])]
        if ocr:
            engines.append(("ocr", "tesseract", versions["tesseract"]))
        return Reading(tuple(pages), tuple(engines))

    # ---- reading pixels ----------------------------------------------------------------------
    def _read_picture(self, work, kind, data):
        """(width, height, words) of a JPEG or PNG, in the picture's own pixels once its text stands upright."""
        made = {}

        def draw(zoom, angle, left):
            if angle not in made:
                made[angle] = os.path.join(work, f"picture-{len(made)}.pdf")
                with open(os.open(made[angle], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                    f.write(picture_pdf(kind, data, angle)[0])
            return self._ok(self._run(["pdftoppm", "-r", f"{72 * zoom:.2f}", "-gray", "-singlefile", made[angle]],
                                      cwd=work, timeout=left)).stdout
        _pdf, width, height = picture_pdf(kind, data)
        if width * height * 4 > self.memory:  # more pixels than the memory limit lets any program open
            raise ReadError("unreadable")
        most = min(MAX_ZOOM, MAX_SIDE_PX / max(width, height))
        (wide, high), words = self._read_pixels(draw, min(FIRST_SIDE_PX / max(width, height), most), most, (width, height))
        return wide, high, words

    def _draw_page(self, work, path, n, dpi, angle, left):
        """Page `n` of the PDF as grey pixels, turned `angle` degrees: Poppler draws it, then draws that picture turned.
        `left` is the time there is for it."""
        image = self._ok(self._run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", f"{dpi:.2f}", "-gray", "-singlefile", path],
                                   cwd=work, timeout=left)).stdout
        if not angle:
            return image
        try:
            turned = picture_pdf("pgm", image, angle)[0]
        except ValueError:
            raise ReadError("unreadable") from None
        return self._ok(self._run(["pdftoppm", "-r", "72", "-gray", "-singlefile", "-"], cwd=work, timeout=left,
                                  data=turned)).stdout

    def _read_pixels(self, draw, zoom, most, size):
        """((width, height) of the page once its text stands upright, its words) from several readings of one page.
        `draw(zoom, angle, left)` gives the page as grey pixels, `zoom` times its first size and turned `angle` degrees
        against the clock, within `left` seconds; `most` is the largest zoom; `size` is the page's own (width, height).
        The size given back is in the same units: the page's own, swapped when it was turned a quarter, and that of
        the frame around it when it was turned by any other angle, so that the boxes of the words are fractions of it.
        All the readings of a page share one time limit, that of a single call: when the first reading does not fit
        in it the page is a timeout, and when a later one does not, the readings so far are the page. Once SPEND of
        the limit is used, only the passes made "always" are started: a page that reads slowly, mostly one covered
        in specks, would otherwise take many times as long as any other for little more."""
        first, drawn, start = PASSES[0], {}, time.monotonic()
        until = start + self.timeout

        def left():
            if (seconds := until - time.monotonic()) <= 0:
                raise ReadError("timeout")
            return seconds

        def pixels(zoom, angle):
            key = (round(zoom, 4), angle)
            if key not in drawn:
                if len(drawn) == 2:  # a pass needs one size, and passes of a size follow each other: two drawings are kept
                    drawn.pop(next(iter(drawn)))
                drawn[key] = draw(zoom, angle, left())
            return drawn[key]

        def read(zoom, angle, way):
            _size, layout, method, more, _when = way
            argv = ["tesseract", "stdin", "stdout", "-l", self.languages, "--dpi", str(READ_DPI), "--psm", str(layout),
                    "-c", f"thresholding_method={method}", "-c", "lstm_choice_mode=2", "-c", "hocr_char_boxes=1"]
            for setting in more:
                argv += ["-c", setting]
            image = pixels(zoom, angle)
            found = parse_hocr(self._ok(self._run(argv + ["hocr"], timeout=left(), data=image)).stdout)
            self.progress()
            return found[0] if found else (1, 1, [])

        zoom = min(zoom, most)
        now, angle = read(zoom, 0, first), 0
        # Little was read, and too little of it for certain to say the page is upright under its specks: is it on
        # its side, upside down or at an angle?
        if not now[2] or len(_sure(now[2])) < POOR * len(now[2]) and not upright(now[2]):
            try:  # the pixels show which way the lines run, not which end is up
                slant = line_angle(draw(zoom * ANGLE_SIDE_PX / max(now[0], now[1], ANGLE_SIDE_PX), 0, left()))
            except ReadError:
                slant = None
            if slant is None or min(slant, 90 - slant) <= READABLE_LEAN:
                turns = (90, 270, 180)
            else:
                turns = (slant, slant + 90, slant + 270, slant + 180)
            for turn in turns:
                try:
                    other = read(zoom, turn, first)
                except ReadError:
                    break
                if quality(other[2]) > 1.5 * quality(now[2]) + 10:  # clearly better, by more than a word or two
                    now, angle = other, turn
                    if upright(other[2]):
                        break  # no other turn can read as well
        width, height, words = now
        for _ in range(2):  # draw it again at the best size and upright; once more if it still leans
            high, lean = text_height(words, height), leaning(words, width, height)
            better = zoom if high is None else min(max(zoom * TEXT_PX / high, zoom / 2), most)
            if max(better / zoom, zoom / better) <= 1.2:
                better = zoom
            if lean is None or abs(lean) < LEAN_DEGREES:
                lean = 0
            if better == zoom and not lean:
                break
            try:
                again = read(better, angle + lean, first)
            except ReadError:
                break
            if quality(again[2]) < REDRAW_KEEPS * quality(words):
                break  # the new drawing reads clearly less: the measure was wrong, so the drawing before it stays
            (width, height, words), zoom, angle = again, better, angle + lean
        readings, same, doubt = [words], 0.0, None
        for way in PASSES[1:]:
            if len(readings) == 2:
                same = alike(readings)
            if same >= SETTLED:
                break
            if way[4] != "always" and time.monotonic() - start > SPEND * self.timeout:
                continue
            if way[4] == "unclear" and same >= CLEAR:
                continue
            if way[4] == "doubt":
                if doubt is None:
                    doubt = in_doubt(combine(readings))
                if doubt <= DOUBT:
                    continue
            try:
                readings.append(read(min(zoom * way[0], most), angle, way)[2])
            except ReadError:  # this pass failed or took too long: the readings so far are the page
                break
        if angle % 90 == 0:
            size = (size[1], size[0]) if angle % 180 else size
        else:  # the frame around the turned page, as the last drawing shows its shape
            scale = _frame(size, angle) / max(width, height)
            size = (width * scale, height * scale)
        return size, combine(readings)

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
        root = _xml(xhtml)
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


def parse_hocr(hocr: bytes) -> list:
    """tesseract ... hocr output -> [(width_px, height_px, [Word, ...]), ...], one per page: the same words as
    `parse_tsv`, and with `lstm_choice_mode=2` and `hocr_char_boxes=1` each word also says what else each of its
    characters could be (`Word.chars`). Tesseract lists the choices by the steps of its reading, which are not
    always its characters: a list that does not hold the character it is printed under is another step's, and is
    left out."""
    try:
        root, pages = _xml(hocr), []
        for page in root.iter(_XHTML + "div"):
            if page.get("class") != "ocr_page":
                continue
            _l, _t, w, h = _hocr_box(page)
            words = []
            if not (w > 0 and h > 0):
                continue
            for block_n, block in enumerate((b for b in page.iter(_XHTML + "div") if b.get("class") == "ocr_carea"), 1):
                line_n = 0
                for line in block.iter(_XHTML + "span"):
                    if not (line.get("class") or "").startswith("ocr_"):
                        continue  # a line of whatever kind (`ocr_line`, `ocr_caption`, `ocr_header`) holds the words
                    line_n += 1
                    for word in line.iter(_XHTML + "span"):
                        if word.get("class") != "ocrx_word":
                            continue
                        title, letters = word.get("title") or "", []
                        for part in word.iter(_XHTML + "span"):
                            about = part.get("title") or ""
                            if about.startswith("x_bboxes"):
                                letters.append([part.text or "", []])
                            elif about.startswith("x_confs") and letters:
                                letters[-1][1].append((part.text or "", float(about.split()[1]) / 100))
                        text = "".join(letter for letter, _ in letters) if letters else "".join(word.itertext())
                        if not text.strip():
                            continue
                        chars = ()
                        if len(text) == len(text.strip()) == len(letters):  # one character each: the choices can be told apart
                            chars = tuple(tuple(sorted(((c, round(min(max(sure, 0.0), 1.0), 4)) for c, sure in choices
                                                        if c != letter and len(c) == 1 and sure >= CHOICE),
                                                       key=lambda choice: (-choice[1], choice[0])))
                                          if any(c == letter for c, _ in choices) else () for letter, choices in letters)
                        conf = min(max(float(_WCONF.search(title).group(1)) / 100, 0.0), 1.0)
                        words.append(Word(text.strip(), _box(*_hocr_box(word), w, h), round(conf, 4), block_n, line_n,
                                          chars=chars if any(chars) else ()))
            pages.append((w, h, words))
        return pages
    except (ET.ParseError, TypeError, ValueError, AttributeError, IndexError):
        raise ReadError("unreadable") from None


def _xml(output: bytes):
    """What a program wrote, as a tree. It writes the words of an untrusted page: bytes XML does not allow are taken out, and
    output that declares an entity is refused."""
    if _ENTITY.search(output):
        raise ValueError("an entity")
    return ET.fromstring(_BAD_XML.sub(b"", output))


def _hocr_box(element) -> tuple:
    return tuple(int(n) for n in _BBOX.search(element.get("title") or "").groups())


def picture_pdf(kind: str, data: bytes, angle: float = 0.0) -> tuple:
    """(a one-page PDF that shows the picture, width, height): the picture upright as its camera says (EXIF), then turned
    `angle` degrees against the clock. One point of the page is one pixel. The size is that of the page, so a picture
    turned a quarter has them swapped. ValueError for a picture that cannot be put in a PDF as it is: Poppler is then
    never run on it. kind: "jpeg", "png" or "pgm" (grey pixels as `pdftoppm` writes them)."""
    try:
        if kind == "jpeg":
            width, height, parts, turn, adobe = _jpeg_shape(data)
            colour, body, how = {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}.get(parts), data, "/Filter/DCTDecode/BitsPerComponent 8"
            if parts == 4 and adobe:  # Adobe's programs store four inks the other way round: unturned, the page is black
                how += "/Decode[1 0 1 0 1 0 1 0]"
            angle -= turn
        elif kind == "png":
            width, height, bits, colour_type, _c, _f, interlaced = struct.unpack_from(">IIBBBBB", data, 16)
            parts, chunks, at = {0: 1, 2: 3, 3: 1}.get(colour_type), {b"IDAT": [], b"PLTE": []}, 8
            while at + 8 <= len(data):
                size, name = struct.unpack_from(">I4s", data, at)
                if name in chunks:
                    chunks[name].append(data[at + 8:at + 8 + size])
                at += 12 + size
            palette, body = b"".join(chunks[b"PLTE"]), b"".join(chunks[b"IDAT"])
            colour = {0: "/DeviceGray", 2: "/DeviceRGB"}.get(colour_type)
            if colour_type == 3 and 3 <= len(palette) <= 768:
                colour = f"[/Indexed/DeviceRGB {len(palette) // 3 - 1}<{palette[:len(palette) // 3 * 3].hex()}>]"
            if interlaced or not body or bits not in ((1, 2, 4, 8, 16) if colour_type == 0 else (8, 16) if colour_type == 2 else (1, 2, 4, 8)):
                colour = None  # with transparency, interlaced or odd: left to Tesseract
            how = (f"/Filter/FlateDecode/BitsPerComponent {bits}/DecodeParms<</Predictor 15/Colors {parts}"
                   f"/BitsPerComponent {bits}/Columns {width}>>")
        elif kind == "pgm":
            head = _PGM.match(data)
            width, height = int(head.group(1)), int(head.group(2))
            if len(data) - head.end() != width * height:
                raise ValueError("not the pixels the header says")
            colour, body, how = "/DeviceGray", zlib.compress(data[head.end():], 1), "/Filter/FlateDecode/BitsPerComponent 8"
        else:
            raise ValueError("not a picture that fits in a PDF")
    except (struct.error, IndexError, AttributeError):
        raise ValueError("not a picture that fits in a PDF") from None
    if not colour or not 0 < width <= 65500 or not 0 < height <= 65500:
        raise ValueError("not a picture that fits in a PDF")
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    c, s = (round(c), round(s)) if angle % 90 == 0 else (c, s)
    xs, ys = (0, width * c, -height * s, width * c - height * s), (0, width * s, height * c, width * s + height * c)
    page_w, page_h = max(xs) - min(xs), max(ys) - min(ys)
    draw = (f"1 0 0 1 {-min(xs):.3f} {-min(ys):.3f} cm {c:.6f} {s:.6f} {-s:.6f} {c:.6f} 0 0 cm "
            f"{width} 0 0 {height} 0 0 cm /I Do").encode()
    image = (f"<</Type/XObject/Subtype/Image/Width {width}/Height {height}/ColorSpace {colour}{how}/Interpolate true"
             f"/Length {len(body)}>>stream\n").encode() + body + b"\nendstream"
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {page_w:.3f} {page_h:.3f}]/Contents 5 0 R"
               f"/Resources<</XObject<</I 4 0 R>>>>>>".encode(), image,
               b"<</Length %d>>stream\n" % len(draw) + draw + b"\nendstream"]
    out, places = [b"%PDF-1.4\n"], []
    for n, obj in enumerate(objects, 1):
        places.append(sum(len(part) for part in out))
        out += [b"%d 0 obj" % n, obj, b"endobj\n"]
    start = sum(len(part) for part in out)
    out += [b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1), *(b"%010d 00000 n \n" % p for p in places),
            b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start)]
    return b"".join(out), round(page_w), round(page_h)


def _jpeg_shape(data: bytes) -> tuple:
    """(width, height, colour parts, the turn its camera asks for in degrees clockwise, whether an Adobe program wrote
    it) from a JPEG's headers."""
    at, turn, adobe = 2, 0, False
    while at + 9 < len(data):
        if data[at] != 0xFF:
            raise ValueError("not a JPEG marker")
        mark = data[at + 1]
        if mark == 0xFF or mark == 0x01 or 0xD0 <= mark <= 0xD7:
            at += 1 if mark == 0xFF else 2
            continue
        size = struct.unpack_from(">H", data, at + 2)[0]
        if mark == 0xE1 and data[at + 4:at + 10] == b"Exif\0\0":
            turn = _exif_turn(data[at + 10:at + 2 + size])
        if mark == 0xEE and data[at + 4:at + 9] == b"Adobe":
            adobe = True
        if 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
            height, width, parts = struct.unpack_from(">HHB", data, at + 5)
            return width, height, parts, turn, adobe
        at += 2 + size
    raise ValueError("no size in the JPEG")


def _exif_turn(tiff: bytes) -> int:
    try:
        order = {b"II": "<", b"MM": ">"}[tiff[:2]]
        at = struct.unpack_from(order + "I", tiff, 4)[0]
        for n in range(struct.unpack_from(order + "H", tiff, at)[0]):
            tag, _kind, _count, value = struct.unpack_from(order + "HHIH", tiff, at + 2 + 12 * n)
            if tag == 0x0112:
                return {3: 180, 6: 90, 8: 270}.get(value, 0)
    except (KeyError, struct.error):
        pass
    return 0


def _sure(words) -> list:
    """The words read with confidence that hold at least three letters or digits: a page on its side reads as
    confident scraps of one or two."""
    return [w for w in words if w.confidence >= SURE and sum(c.isalnum() for c in w.text) >= 3]


def quality(words) -> float:
    """How much was read: the letters and digits of the words read with confidence, each counted by that confidence."""
    return sum(w.confidence * sum(c.isalnum() for c in w.text) for w in words if w.confidence >= SURE)


def upright(words) -> bool:
    """Whether enough words were read for certain to say the page stands the right way up, however much else on it
    is specks read as words: a page on its side or upside down reads as scraps, hardly one of them certain."""
    return sum(w.confidence >= CERTAIN and sum(c.isalnum() for c in w.text) >= 3 for w in words) >= UPRIGHT


def text_height(words, height_px):
    """The usual height of a word in pixels, or None when too few words were read with confidence to say."""
    high = sorted((w.box[3] - w.box[1]) * height_px for w in _sure(words))
    return high[len(high) // 2] if len(high) >= 5 else None


def leaning(words, width_px, height_px):
    """How far the lines of text lean, in degrees (positive: they run downhill to the right), or None when too few
    long lines were read to say. The middle value over the lines, each counted by its length."""
    lines, slopes = {}, []
    for w in _sure(words):
        lines.setdefault((w.block, w.line), []).append(w)
    for line in lines.values():
        xs = [(w.box[0] + w.box[2]) / 2 * width_px for w in line]
        ys = [(w.box[1] + w.box[3]) / 2 * height_px for w in line]
        high = sorted((w.box[3] - w.box[1]) * height_px for w in line)[len(line) // 2]
        if len(line) < 3 or max(xs) - min(xs) < 8 * high:
            continue
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        slopes.append((sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum((x - mx) ** 2 for x in xs), max(xs) - min(xs)))
    if len(slopes) < 3:
        return None
    half, run = sum(length for _, length in slopes) / 2, 0.0
    for slope, length in sorted(slopes):
        run += length
        if run >= half:
            return round(math.degrees(math.atan(slope)), 2)


def alike(readings) -> float:
    """The share of a page's words that every one of these readings gave, each with confidence: 0.0 for a page of
    fewer than five words, which is too few to say."""
    words = combine(readings)
    return sum(w.agree == 1.0 and w.confidence >= SURE for w in words) / len(words) if len(words) >= 5 else 0.0


def settled(readings) -> bool:
    """Two readings of a page that agree on nearly every word, each with confidence: the page is clean print, and
    a third reading would only repeat them."""
    return alike(readings) >= SETTLED


def in_doubt(words) -> float:
    """The share of the words with a digit in them that the readings did not all give, or gave without confidence:
    1.0 for a page with no such word, where nothing says its numbers were found at all."""
    numbers = [w for w in words if any(c.isdigit() for c in w.text)]
    return sum(w.agree < 1.0 or w.confidence < SURE for w in numbers) / len(numbers) if numbers else 1.0


def line_angle(pgm: bytes, most: int = 6000, largest: int = 4 * ANGLE_SIDE_PX ** 2):
    """How far the lines of text on a small drawing of a page are turned against upright, in degrees from 0 to 90
    (which of the four ways is up is not known), or None when the drawing shows too little to say. Print is where
    the grey changes sharply. Seen along its lines, print piles up in rows with empty rows between; seen along any
    other direction it spreads evenly. The angle with the most uneven rows is that of the lines, or of the edges of
    the paper and the columns across them, which is why the answer is only good to a quarter turn."""
    head = _PGM.match(pgm)
    if not head:
        return None
    width, height, start = int(head.group(1)), int(head.group(2)), head.end()
    if len(pgm) - start != width * height or width * height > largest:
        return None  # not the pixels it says, or more than the small drawing asked for: every one is looked at here
    edges = []
    for y in range(1, height - 1):
        at = start + y * width
        above, row, below = pgm[at - width:at], pgm[at:at + width], pgm[at + width:at + 2 * width]
        for x in range(1, width - 1):
            change = abs(row[x + 1] - row[x - 1]) + abs(below[x] - above[x])
            if change > 40:  # a sixth of the way from black to white within two pixels
                edges.append((change, x, y))
    if len(edges) < 200:
        return None
    edges.sort(reverse=True)
    edges = edges[:max(len(edges) // 4, 200)]  # the sharpest quarter: print, not the grain of a table
    points = [(x, y) for _, x, y in edges[::max(len(edges) // most, 1)]]

    def uneven(degrees):
        s, c = math.sin(math.radians(degrees)), math.cos(math.radians(degrees))
        rows = {}
        for x, y in points:
            row = int(y * c - x * s)
            rows[row] = rows.get(row, 0) + 1
        return sum(n * n for n in rows.values())
    coarse = max(range(0, 180, 3), key=uneven)
    return max((coarse + half / 2 for half in range(-5, 6)), key=uneven) % 90


def _frame(size, angle) -> float:
    """The long side of the upright frame around a page of `size` turned `angle` degrees."""
    c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    return max(size[0] * c + size[1] * s, size[0] * s + size[1] * c)


class _Spot:
    """One place on the page and what each reading saw there."""
    __slots__ = ("box", "texts", "block", "line", "first", "kept", "new", "lost", "chars")

    def __init__(self, word, first):
        self.box, self.texts, self.block, self.line = word.box, {word.text: [word.confidence, word, 1]}, word.block, word.line
        self.first, self.kept, self.new, self.lost, self.chars = first, True, not first, {}, {word.text: [word.chars]}

    def add(self, word, confidence=None):
        seen = self.texts.setdefault(word.text, [0.0, word, 0])
        seen[0] += word.confidence if confidence is None else confidence
        seen[2] += 1
        if confidence is None:
            self.chars.setdefault(word.text, []).append(word.chars)
            if word.confidence > seen[1].confidence:
                seen[1] = word

    def best(self):
        return max(self.texts.values(), key=lambda seen: (seen[0], seen[1].confidence))

    def weight(self) -> float:
        return self.best()[0]

    def word(self, readings: int):
        """The text with the most confidence behind it, with how many of the readings gave it and what else was read."""
        won = self.best()
        others = dict(self.lost)
        for text, seen in self.texts.items():
            if seen is not won:
                others[text] = others.get(text, 0.0) + seen[0]
        others = sorted(((text, round(weight, 4)) for text, weight in others.items()), key=lambda other: (-other[1], other[0]))
        return won[1], min(won[2] / readings, 1.0), tuple(others), _choices(self.chars.get(won[1].text, ()), len(won[1].text))


def _choices(chars, size) -> tuple:
    """What else each character of a word could be, over the readings that gave the word: every choice any of them
    weighed, as likely as the reading that found it likeliest."""
    places = [{} for _ in range(size)]
    for reading in chars:
        if len(reading) == size:
            for place, choices in zip(places, reading, strict=True):
                for c, sure in choices:
                    place[c] = max(place.get(c, 0.0), sure)
    if not any(places):
        return ()
    return tuple(tuple(sorted(place.items(), key=lambda choice: (-choice[1], choice[0]))) for place in places)


def combine(readings) -> list:
    """Several readings of one page as one list of words. The reading that read most is the base and keeps its lines.
    - A word of another reading that stands where one word already is votes for its text: the text with the most
      confidence behind it wins, and keeps the confidence and box of its surest reading.
    - Words of one reading that cover several words, or part of one, are that reading's other way to split the place.
      The same letters split another way are a vote for what stands there, unless more confidence is behind that split. Other letters replace what stands there
      when the readings that gave them have more confidence together than the words they replace.
    - A word where nothing was read is added, to the line it stands on or as a new line, when the confidence of the
      readings that gave it comes to FLOOR or more.
    Each word says how the readings agreed: `agree` is the share of the readings that gave its text at its place, and
    `others` is every other text read there with the confidence behind it (domain/reading.py)."""
    readings = sorted((r for r in readings if r), key=quality, reverse=True)
    if not readings:
        return []
    spots, rivals = [_Spot(w, True) for w in readings[0]], {}
    for reading in readings[1:]:
        placed, touched = [], {}  # this reading's words with the places each touches; how many of its words touch a place
        bands = {}  # the places by how far down the page they are, so that a word is held against those near it only
        for n, spot in enumerate(spots):
            for band in _bands(spot.box):
                bands.setdefault(band, []).append(n)
        for w in reading:
            area = _area(w.box)
            if not area:
                continue
            over = []
            for n in sorted({n for band in _bands(w.box) for n in bands.get(band, ())}):
                spot = spots[n]
                if spot.box[1] < w.box[3] and spot.box[3] > w.box[1]:
                    shared = _area((max(spot.box[0], w.box[0]), max(spot.box[1], w.box[1]),
                                    min(spot.box[2], w.box[2]), min(spot.box[3], w.box[3])))
                    if shared > 0.5 * min(area, _area(spot.box) or area):
                        over.append((n, shared))
                        touched[n] = touched.get(n, 0) + 1
            placed.append((w, area, over))
        loose = []  # its words that do not stand on one word alone: (word, the places it touches)
        for w, area, over in placed:
            if not over:
                spots.append(_Spot(w, False))
            elif len(over) == 1 and touched[over[0][0]] == 1 and over[0][1] > 0.5 * max(area, _area(spots[over[0][0]].box)):
                spots[over[0][0]].add(w)
            else:
                loose.append((w, {n for n, _ in over}))
        while loose:  # the words that share a place, however they are split, are one rival for all the places they touch
            words, places = [loose[0][0]], set(loose.pop(0)[1])
            grown = True
            while grown:
                grown = False
                for item in list(loose):
                    if item[1] & places:
                        words.append(item[0])
                        places |= item[1]
                        loose.remove(item)
                        grown = True
            words.sort(key=lambda w: w.box[0])
            sure = sum(w.confidence * _size(w.text) for w in words) / sum(_size(w.text) for w in words)
            rival = rivals.setdefault((tuple(sorted(places)), "".join(w.text for w in words)), [0.0, 0, 0.0, words])
            rival[0] += sure
            rival[1] += 1
            if sure > rival[2]:
                rival[2], rival[3] = sure, words
    ranked = sorted(rivals.items(), key=lambda item: -item[1][0])
    for (places, text), (weight, votes, _sure, _words) in ranked:
        stand = sorted((spots[n] for n in places), key=lambda spot: spot.box[0])
        if text == "".join(spot.best()[1].text for spot in stand):
            sizes = [_size(spot.best()[1].text) for spot in stand]
            if weight > sum(spot.weight() * size for spot, size in zip(stand, sizes, strict=True)) / sum(sizes):
                continue  # the same letters, and more behind this way to split them: it takes the place below
            for spot in stand:  # the same letters: each reading that split them this way agrees with what stands there
                for _ in range(votes):
                    spot.add(spot.best()[1], weight / votes)
            rivals.pop((places, text))
    for (places, _text), (weight, votes, _sure, words) in ranked:
        stand = sorted((spots[n] for n in places), key=lambda spot: spot.box[0])
        if (places, _text) not in rivals or not all(spot.kept for spot in stand):
            continue  # a vote counted above, or a surer rival took one of these places
        sizes = [_size(spot.best()[1].text) for spot in stand]
        if weight > sum(spot.weight() * size for spot, size in zip(stand, sizes, strict=True)) / sum(sizes):
            was = " ".join(spot.best()[1].text for spot in stand)
            for spot in stand:
                spot.kept = False
            for n, w in enumerate(words):
                new = _Spot(w, stand[0].first)
                new.texts[w.text] = [weight, w, votes]
                new.block, new.line, new.new = stand[0].block, stand[0].line, True
                if n == 0:
                    new.lost[was] = sum(spot.weight() * size for spot, size in zip(stand, sizes, strict=True)) / sum(sizes)
                spots.append(new)
        else:
            stand[0].lost[" ".join(w.text for w in words)] = stand[0].lost.get(" ".join(w.text for w in words), 0.0) + weight
    lines, order = {}, []
    for spot in spots:
        if spot.kept and spot.first:
            key = (spot.block, spot.line)
            if key not in lines:
                lines[key] = []
                order.append(key)
            lines[key].append(spot)
    spans = {key: (sorted(s.box[1] for s in line)[len(line) // 2], sorted(s.box[3] for s in line)[len(line) // 2])
             for key, line in lines.items()}
    new_block, fresh = max((key[0] for key in lines), default=0) + 1, []
    for spot in sorted((s for s in spots if s.kept and not s.first and s.weight() >= FLOOR),
                       key=lambda s: (s.box[1] + s.box[3], s.box[0])):
        middle, high, best, gap = (spot.box[1] + spot.box[3]) / 2, spot.box[3] - spot.box[1], None, None
        for key, (top, bottom) in spans.items():
            off = abs(middle - (top + bottom) / 2)
            if top < middle < bottom and off < max(high, bottom - top) / 2 and (gap is None or off < gap):
                best, gap = key, off
        if best is None:
            best = (new_block, len(fresh) + 1)
            fresh.append(best)
            lines[best], spans[best] = [], (spot.box[1], spot.box[3])
        lines[best].append(spot)
    for key in fresh:  # a new line goes before the first line of the base reading that starts below its middle
        middle = sum(spans[key]) / 2
        at = next((i for i, other in enumerate(order) if other[0] != new_block and spans[other][0] > middle), len(order))
        order.insert(at, key)
    out = []
    for key in order:
        line = lines[key]
        if any(spot.new for spot in line):
            line = sorted(line, key=lambda spot: spot.box[0])
        for spot in line:
            w, agree, others, chars = spot.word(len(readings))
            out.append(Word(w.text, w.box, w.confidence, key[0], key[1], round(agree, 4), others, chars))
    return out


def _size(text) -> int:
    return max(sum(c.isalnum() for c in text), 1)


def _bands(box) -> range:
    """The strips across the page, BANDS of them from top to bottom, that a box lies in: two boxes one above the other
    in part share a strip."""
    return range(max(int(box[1] * BANDS), 0), min(int(box[3] * BANDS), BANDS - 1) + 1)


def _area(box) -> float:
    return max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)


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


_TIFF_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8}  # bytes in a value of each type: byte, ASCII, short, long, rational
_TIFF_FILTER = {1: "/FlateDecode", 5: "/LZWDecode", 8: "/FlateDecode", 32946: "/FlateDecode", 32773: "/RunLengthDecode",
                4: "/CCITTFaxDecode"}
_BITS_BACKWARDS = bytes(int(f"{n:08b}"[::-1], 2) for n in range(256))
MAX_STRIPS = 512  # each strip of a TIFF page is a picture of its own on the PDF page


def tiff_pdf(data: bytes) -> bytes:
    """A PDF with one page for each page of the TIFF, each strip of pixels a picture on it, so that Poppler draws a
    TIFF like any scan. Nothing is decoded here: the strips go into the PDF as they are stored, and Poppler unpacks
    them inside its limits. ValueError for a TIFF that does not fit: tiles, 16 bits, separate planes, JPEG or
    fax-group-3 strips, more than MAX_STRIPS strips on a page, or anything out of place. Fits: grey, black and white,
    RGB or a palette, stored plain or packed by PackBits, LZW, Deflate or fax group 4. A page is as large as the TIFF
    says its pixels are, at ASSUMED_DPI when it does not say."""
    try:
        order = {b"II": "<", b"MM": ">"}[data[:2]]
        at, seen, objects, kids, room = struct.unpack_from(order + "I", data, 4)[0], set(), [b"", b""], [], len(data)
        while at:
            if at in seen or len(seen) >= 10000:
                raise ValueError("bad directory chain")
            seen.add(at)
            tags, at = _tiff_tags(data, order, at)

            def one(tag, default=None, tags=tags):
                return tags.get(tag, [default])[0]
            width, height, packed, ink, parts = one(256), one(257), one(259, 1), one(262), one(277, 1)
            bits, rows = tags.get(258, [1]), min(one(278, 1 << 32), one(257) or 0)
            offsets, sizes = tags.get(273, ()), tags.get(279, ())
            if (not width or not height or not 0 < width <= 65500 or not 0 < height <= 65500 or packed not in _TIFF_FILTER
                    or 322 in tags or 338 in tags or len(set(bits)) != 1 or len(bits) != parts or not rows
                    or not offsets or len(offsets) != len(sizes) or len(offsets) != -(-height // rows)
                    or len(offsets) > MAX_STRIPS or (parts > 1 and one(284, 1) != 1) or one(266, 1) not in (1, 2)
                    or any(offset + size > len(data) or not size for offset, size in zip(offsets, sizes, strict=True))):
                raise ValueError("not a TIFF that fits in a PDF")
            room -= sum(sizes)
            if room < 0:  # strips that share their bytes: the PDF would be many times the size of the file
                raise ValueError("more strips than the file holds")
            bits = bits[0]
            if (ink, parts) in ((0, 1), (1, 1)) and bits in (1, 2, 4, 8):
                colour = "/DeviceGray" + ("/Decode[1 0]" if (ink == 0) != (packed == 4) else "")
            elif (ink, parts, bits) == (2, 3, 8):
                colour = "/DeviceRGB"
            elif (ink, parts) == (3, 1) and bits in (1, 2, 4, 8) and len(tags.get(320, ())) == 3 << bits:
                table, shades = tags[320], 1 << bits  # reds, then greens, then blues, each from 0 to 65535
                colour = f"[/Indexed/DeviceRGB {shades - 1}<{bytes(table[c * shades + n] >> 8 for n in range(shades) for c in range(3)).hex()}>]"
            else:
                raise ValueError("not a TIFF that fits in a PDF")
            if packed == 4 and (bits, parts) != (1, 1):
                raise ValueError("fax strips hold black and white only")
            row = (width * bits * parts + 7) // 8
            dpi = [r * (2.54 if one(296, 2) == 3 else 1) for r in (one(282, 0.0), one(283, 0.0))]
            dpi = dpi if one(296, 2) in (2, 3) and all(50 <= r <= 2400 for r in dpi) else [ASSUMED_DPI, ASSUMED_DPI]
            page_w, page_h, draw = width * 72 / dpi[0], height * 72 / dpi[1], []
            page_at = len(objects)  # objects are numbered from 1: the page, what it draws, then its strips
            objects += [b"", b""]
            for n, (offset, size) in enumerate(zip(offsets, sizes, strict=True)):
                high, body = min(rows, height - n * rows), data[offset:offset + size]
                if one(266, 1) == 2 and (bits < 8 or packed == 4):
                    body = body.translate(_BITS_BACKWARDS)  # the first pixel of each byte is stored last
                how = ""
                if packed == 1:
                    if size != row * high:
                        raise ValueError("not the pixels the TIFF says")
                    body = zlib.compress(body, 1)
                elif packed == 32773:
                    body += b"\x80"  # where a PDF's reader stops
                elif packed == 4:
                    how = f"/DecodeParms<</K -1/Columns {width}/Rows {high}>>"
                elif one(317, 1) == 2 and bits == 8:
                    how = f"/DecodeParms<</Predictor 2/Colors {parts}/BitsPerComponent 8/Columns {width}>>"
                elif one(317, 1) != 1:
                    raise ValueError("a predictor a PDF does not have")
                objects.append((f"<</Type/XObject/Subtype/Image/Width {width}/Height {high}/ColorSpace {colour}"
                                f"/BitsPerComponent {bits}/Filter{_TIFF_FILTER[packed]}{how}/Length {len(body)}>>stream\n").encode()
                               + body + b"\nendstream")
                below = (height - n * rows - high) * 72 / dpi[1]
                draw.append(f"q {page_w:.3f} 0 0 {high * 72 / dpi[1]:.3f} 0 {below:.3f} cm /S{n} Do Q")
            content = "\n".join(draw).encode()
            names = "".join(f"/S{n} {page_at + 3 + n} 0 R" for n in range(len(offsets)))
            objects[page_at] = (f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 {page_w:.3f} {page_h:.3f}]/Contents {page_at + 2} 0 R"
                                f"/Resources<</XObject<<{names}>>>>>>").encode()
            objects[page_at + 1] = b"<</Length %d>>stream\n" % len(content) + content + b"\nendstream"
            kids.append(page_at + 1)
    except (KeyError, struct.error, IndexError, TypeError, OverflowError):
        raise ValueError("not a TIFF that fits in a PDF") from None
    if not kids:
        raise ValueError("no pages")
    objects[0] = b"<</Type/Catalog/Pages 2 0 R>>"
    objects[1] = f"<</Type/Pages/Kids[{' '.join(f'{k} 0 R' for k in kids)}]/Count {len(kids)}>>".encode()
    return _pdf_file(objects)


def _tiff_tags(data, order, at) -> tuple:
    """({tag: its values} for the tags `tiff_pdf` looks at, where the next directory is) of the TIFF directory at `at`."""
    tags, count = {}, struct.unpack_from(order + "H", data, at)[0]
    for n in range(count):
        tag, kind, many = struct.unpack_from(order + "HHI", data, at + 2 + 12 * n)
        if tag not in (256, 257, 258, 259, 262, 266, 273, 277, 278, 279, 282, 283, 284, 296, 317, 320, 322, 338):
            continue
        if kind not in _TIFF_SIZE or not 0 < many <= 1 << 16 or kind == 5 and tag not in (282, 283):
            raise ValueError("an odd tag")  # only the two resolutions are fractions
        size, where = _TIFF_SIZE[kind] * many, at + 10 + 12 * n
        start = where if size <= 4 else struct.unpack_from(order + "I", data, where)[0]
        if start + size > len(data):
            raise ValueError("a tag points outside the file")
        if kind == 5:
            pairs = struct.unpack_from(f"{order}{2 * many}I", data, start)
            tags[tag] = [top / under if under else 0.0 for top, under in zip(pairs[::2], pairs[1::2], strict=True)]
        else:
            tags[tag] = list(struct.unpack_from(f"{order}{many}{'BBHI'[kind - 1]}", data, start))
    return tags, struct.unpack_from(order + "I", data, at + 2 + 12 * count)[0]


def _pdf_file(objects) -> bytes:
    """A PDF file of these objects, numbered from 1, the first its catalog."""
    out, places = [b"%PDF-1.4\n"], []
    for n, obj in enumerate(objects, 1):
        places.append(sum(len(part) for part in out))
        out += [b"%d 0 obj\n" % n, obj, b"\nendobj\n"]
    start = sum(len(part) for part in out)
    out += [b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1), *(b"%010d 00000 n \n" % p for p in places),
            b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start)]
    return b"".join(out)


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

"""What a reader found in a PDF or an image (docs/BUNDLE_FORMAT.md), and what smpldoc takes from it.

A `Reader` adapter turns a file into a `Reading`: pages of words, each with a box (fractions of the
page, origin top left), a confidence and the block and line it belongs to. Everything here is pure:
deciding a file's kind from its first bytes, putting words into lines, and finding `Name: value`
fields. Nothing here runs a program or touches storage.
"""
from dataclasses import dataclass
import re

from .errors import SmpldocError

CONTENT_TYPE = {"pdf": "application/pdf", "tiff": "image/tiff", "jpeg": "image/jpeg", "png": "image/png"}
MAX_FIELDS, MAX_LABEL_WORDS, MAX_VALUE = 100, 4, 4096
CODES = {"too-large", "too-many-pages", "unreadable", "timeout", "no-reader", "encrypted"}
_NAME = re.compile(r"[^a-z0-9]+")


class ReadError(SmpldocError):
    """A file that cannot be read. Retrying will not help; the job goes on without it. The only text is
    a short code from CODES, never anything from the document."""

    permanent = True

    def __init__(self, code: str):
        if code not in CODES:
            raise ValueError(f"unknown read error code {code!r}")
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple  # left, top, right, bottom as fractions of the page, origin top left
    confidence: float  # 0 to 1
    block: int  # words with the same block number on a page belong together
    line: int  # and, within a block, the same line number make one line


@dataclass(frozen=True)
class Page:
    width_pt: float
    height_pt: float
    source: str  # "pdf-text": the PDF's own text; "ocr": read from pixels
    words: tuple  # of Word, in reading order


@dataclass(frozen=True)
class Reading:
    pages: tuple  # of Page
    engines: tuple  # of (step, name, version), as the manifest records them


@dataclass(frozen=True)
class LabelField:
    name: str
    value: str
    confidence: float
    evidence: tuple  # of (page index, word index), the words of the value


def sniff(data: bytes) -> str:
    """The file's kind from its first bytes: "pdf", "tiff", "jpeg", "png", or "" for anything else.
    The sender's content type and file name are never trusted for this."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    head = data[:1024]
    at = head.find(b"%PDF-")
    if at != -1 and not head[:at].strip():
        return "pdf"
    return ""


def lines(page: Page) -> list[list[tuple[int, Word]]]:
    """The page's lines in reading order, each a list of (word index, word)."""
    out, key = [], None
    for i, w in enumerate(page.words):
        if (w.block, w.line) != key:
            out.append([])
            key = (w.block, w.line)
        out[-1].append((i, w))
    return out


def plain_text(reading: Reading) -> str:
    return "\n".join(" ".join(w.text for _, w in line) for page in reading.pages for line in lines(page))


def label_fields(reading: Reading) -> list[LabelField]:
    """`Name: value` on one line: up to MAX_LABEL_WORDS words, the last ending in a colon, then the value.
    A colon inside a word (10:30, https://) is not a label."""
    out = []
    for p, page in enumerate(reading.pages):
        for line in lines(page):
            field = _label(p, line)
            if field:
                out.append(field)
                if len(out) == MAX_FIELDS:
                    return out
    return out


def _label(p, line):
    for n, (_, w) in enumerate(line[:MAX_LABEL_WORDS]):
        if ":" not in w.text:
            continue
        if not w.text.endswith(":") or w.text.count(":") != 1:
            return None
        name = _NAME.sub("_", " ".join([x.text for _, x in line[:n]] + [w.text[:-1]]).lower()).strip("_")
        value_words = line[n + 1:]
        value = " ".join(x.text for _, x in value_words)
        if not name or not value or len(value) > MAX_VALUE:
            return None
        return LabelField(name, value, round(min(x.confidence for _, x in value_words), 4),
                          tuple((p, i) for i, _ in value_words))
    return None

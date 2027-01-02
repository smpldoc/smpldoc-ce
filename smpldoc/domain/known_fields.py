"""The values a business document nearly always has, read from where they stand on the page (docs/TYPES.md, "Values").

`reading.label_fields` takes `Name: value` lines. Most invoices are laid out in columns with no colon: the label in one
place, its value to the right of it or under it. This finds a short list of labels it knows, looks beside each and then
under it, and keeps a value only when it has the right shape: a number has a digit, a date is a date, an amount is money.
Anything else is left out, never guessed. Pure: words and boxes in, fields out.
"""
from dataclasses import dataclass
import re
from typing import Optional, Sequence

from . import details
from .card import CODES, MONTHS, SYMBOLS, parse_amount, parse_date
from .reading import LabelField, Page, Reading, Word, label_fields

# name -> (shape of the value, may it stand under the label, the ways it is printed). A longer phrase is tried first.
KNOWN = {
    "invoice_number": ("number", True, ("invoice number", "invoice no", "invoice num", "invoice #", "inv no", "inv #", "bill number", "bill no")),
    "order_number": ("number", True, ("purchase order number", "purchase order no", "po number", "po no", "po #", "order number", "order no", "order #")),
    "quote_number": ("number", True, ("quote number", "quote no", "quote #", "quotation number", "quotation no")),
    "delivery_number": ("number", True, ("delivery note number", "delivery note no", "delivery number", "delivery no")),
    "account_number": ("number", True, ("account number", "account no", "account #")),
    "invoice_date": ("date", True, ("invoice date", "date of invoice", "bill date", "billing date")),
    "due_date": ("date", True, ("payment due date", "due date", "date due", "payment due", "due by", "pay by")),
    "date": ("date", True, ("issue date", "order date", "quote date", "delivery date", "statement date", "date")),
    "amount_due": ("amount", True, ("total amount due", "amount due", "balance due", "total due", "amount payable", "total payable")),
    "subtotal": ("amount", False, ("subtotal", "sub total", "net total", "net amount")),
    "tax": ("amount", False, ("sales tax", "total tax", "vat", "gst", "tax")),
    "total": ("amount", False, ("grand total", "total amount", "invoice total", "order total", "total")),
}
LAST = {"amount_due", "total", "subtotal", "tax"}  # the bottom of the page has the final figure
PHRASES = sorted(((tuple(p.split()), name) for name, (_, _, ps) in KNOWN.items() for p in ps), key=lambda x: -len(x[0]))
MAX_PAGES, MAX_WORDS = 10, 5000
COLUMNS, LINE_PT, CHAR_PT = 100, 12, 6
_NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_-]{0,39}")
_DATE = re.compile(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}")
_CENTS = re.compile(r"\d[.,]\d{2}\)?-?$")


@dataclass(frozen=True)
class _Token:
    text: str
    left: float
    right: float
    top: float
    height: float
    ref: tuple  # (page index, word index)
    confidence: float

    @property
    def key(self):
        return self.text.lower().strip(".:()")


def find(reading: Reading, have: Sequence[str] = (), doc_type: str = "", reasoned: bool = False) -> list[LabelField]:
    """The known values not already in `have`, the names read from `Name: value` lines. A label that gave one of those is
    not read again under its known name: `PO number: 5390` is one value. A receipt also gives its shop and its date,
    which have no label. `reasoned` says the page's company, date, total and number were weighed from the whole page
    (`reading.label_fields`, domain/details.py): those are then left to that answer, also where it gave none, because a
    detail it held back is one it was not sure of."""
    out, have = {}, set(have)
    taken = {_plain(name) for name in have}
    for p, page in enumerate(reading.pages[:MAX_PAGES]):
        rows = _rows(p, page)
        for r, row in enumerate(rows):
            for name, start, end in _labels(row):
                if name in have or _plain(" ".join(t.text for t in row[start:end])) in taken or (name in out and name not in LAST):
                    continue
                shape, under, _ = KNOWN[name]
                got = _beside(row[end:], shape) or (_under(row[start:end], rows[r + 1:], shape) if under else None)
                if got:
                    out[name] = got
        if p == 0 and doc_type == "receipt":
            if "merchant" not in have and (shop := _shop(rows)):
                out["merchant"] = shop
            if not {"date", "invoice_date"} & (have | set(out)) and (day := _first_date(rows)):
                out["date"] = day
    order = [name for name in (*KNOWN, "merchant") if not (reasoned and details.claims(name))]
    return [LabelField(name, " ".join(t.text for t in out[name]), round(min(t.confidence for t in out[name]), 4),
                       tuple(dict.fromkeys(t.ref for t in out[name]))) for name in order if name in out]


def _plain(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def from_text(text: str) -> Reading:
    """Plain text as a page: each character has the same width, so columns made with spaces stay columns."""
    words = []
    lines = text.splitlines()[:MAX_WORDS]
    height = max(1, len(lines)) * LINE_PT
    for n, line in enumerate(lines):
        for m in re.finditer(r"\S+", line):
            words.append(Word(m.group(), (m.start() / COLUMNS, n * LINE_PT / height, m.end() / COLUMNS, (n * LINE_PT + 10) / height), 1.0, n, 0))
            if len(words) == MAX_WORDS:
                break
    return Reading((Page(COLUMNS * CHAR_PT, height, "text", tuple(words)),), ())


# ---- rows -----------------------------------------------------------------------------------
def _rows(p, page) -> list:
    """Words on the same height make one row, whatever block the reader put them in: columns are read as separate blocks."""
    tokens = []
    for i, w in enumerate(page.words[:MAX_WORDS]):
        left, top, right, bottom = (w.box[0] * page.width_pt, w.box[1] * page.height_pt, w.box[2] * page.width_pt, w.box[3] * page.height_pt)
        parts = ["#", w.text[1:]] if w.text.startswith("#") and len(w.text) > 1 else [w.text]
        tokens += [_Token(t, left, right, top, max(bottom - top, 1.0), (p, i), w.confidence) for t in parts]
    rows = []
    for t in sorted(tokens, key=lambda t: t.top + t.height / 2):
        middle = t.top + t.height / 2
        if rows and abs(middle - rows[-1][0]) <= 0.45 * min(t.height, rows[-1][1]):
            rows[-1][2].append(t)
        else:
            rows.append([middle, t.height, [t]])
    return [sorted(row, key=lambda t: (t.left, t.ref)) for _, _, row in rows]


def _close(a, b) -> bool:
    """Whether b follows a as the next word, rather than starting a new column."""
    return b.left - a.right <= 1.0 * max(a.height, b.height)


def _goes_on(row, start, end) -> bool:
    """`Date of birth` is not `date`, and `Tax rate` is not `tax`: a one-word label that is the start of a longer one."""
    if end - start > 1 or end >= len(row) or not _close(row[end - 1], row[end]):
        return False
    after = row[end].key
    return after.isalpha() and after.upper() not in CODES and after not in MONTHS


def _labels(row):
    """(name, first token, token after the last) of each known label in the row, each word used once."""
    i = 0
    while i < len(row):
        for phrase, name in PHRASES:
            end = i + len(phrase)
            if tuple(t.key for t in row[i:end]) == phrase and not _goes_on(row, i, end) and all(_close(a, b) for a, b in zip(row[i:end], row[i + 1:end], strict=False)):
                yield name, i, end
                i = end
                break
        else:
            i += 1


# ---- values ------------------------------------------------------------------------------------
def _beside(tokens, shape) -> Optional[list]:
    tokens = [t for t in tokens if t.text not in (":", "-", "#")]
    while tokens and re.fullmatch(r"\([A-Za-z%\d.]{1,8}\)|\d{1,2}(?:\.\d+)?%", tokens[0].text):
        tokens = tokens[1:]  # Total (USD) 5.00, Tax 8% 5.00
    return _shaped(tokens, shape)


def _under(label, rows, shape) -> Optional[list]:
    """The value under a label: in the next rows, starting where the label starts or inside its width."""
    height, bottom = label[0].height, label[0].top + label[0].height
    for row in rows[:3]:
        if row[0].top - bottom > 2.5 * height:
            return None
        start = next((i for i, t in enumerate(row) if label[0].left - height <= t.left <= label[-1].right), None)
        if start is not None:
            return _shaped(row[start:], shape)
    return None


def _shaped(tokens, shape) -> Optional[list]:
    """The first words, when they are a value of this shape."""
    run = tokens[:1]
    for t in tokens[1:4]:
        if not _close(run[-1], t):
            break
        run.append(t)
    if not run:
        return None
    if shape == "number":
        first = run[0].text
        return run[:1] if _NUMBER.fullmatch(first) and any(c.isdigit() for c in first) and not _is_date(first) else None
    for n in range(len(run), 0, -1):
        text = " ".join(t.text for t in run[:n])
        if (_is_date if shape == "date" else _is_money)(text):
            return run[:n]
    return None


def _is_date(text) -> bool:
    return bool(_DATE.fullmatch(text.rstrip(","))) or parse_date(text) is not None


def _is_money(text) -> bool:
    if parse_amount(text)[0] is None:
        return False
    return bool(_CENTS.search(text)) or any(s in text for s in SYMBOLS) or any(w in CODES for w in text.split())


def _shop(rows) -> Optional[list]:
    for row in rows[:4]:
        text = " ".join(t.text for t in row)
        if 3 <= sum(c.isalpha() for c in text) and len(text) <= 60 and not any(c.isdigit() for c in text) \
                and not re.search(r"\b(?:receipt|welcome|thank)\b", text, re.IGNORECASE):
            return row
    return None


def _first_date(rows) -> Optional[list]:
    return next(([t] for row in rows for t in row if _is_date(t.text)), None)


def read(reading: Reading, doc_type: str = "") -> list[LabelField]:
    """Every value the page gives: `Name: value` lines first, then the known labels those did not cover."""
    plain = label_fields(reading)
    return plain + find(reading, have=[f.name for f in plain], doc_type=doc_type, reasoned=True)

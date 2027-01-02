"""Finds a document's company, date, total and number wherever they are printed, not only as `Label: value` on one line.

Each detail is chosen by evidence: the words beside it or above it, where it is on the page, and amounts that add up. When
two answers are about as likely, none is given: a blank gets a person's attention, a wrong value does not. An answer that
is given but could well be wrong says so (`Detail.doubt`). Pure: words with their places in, text out. US documents are assumed: 03/04/2026 is March 4 unless that cannot be.
"""
import collections
import datetime
import itertools
import re
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher

MAX_PAGES, MAX_ROWS = 10, 2000  # the details are near the front; a long report costs no more than this
MAX_WORD, MAX_LINE = 100, 1000  # characters: no detail is a word longer than this, and a row keeps the words that fit in this many
MAX_REREAD, MAX_REREAD_TWO = 60, 200  # other readings of one word, and of two, tried for the total: a long statement costs no more than this
LIKELY = 0.3  # another character a word may have is tried when its reader thought it at least this likely
LEAD = {"company": 1.2, "date": 0.8, "total": 0.8, "number": 0.8}  # how far the best answer must be ahead of the next
REMIT_POINTS = 4.0  # "Make checks payable to": strong, but it may name a person or a bank, so a clear letterhead outweighs it
WIDE = 2.0  # a few words read from pixels are one name across gaps this many times their height: a receipt's heading is widely spaced
SURE_SHORT = 0.7  # a word of three letters or fewer, read from pixels with less confidence than this, is most often no word at all
SURE_NUMBER = 0.5  # one misread character makes a number wrong, so a doubtful reading of one is not given
HEADED = 1.5
# When an answer is doubtful (`_doubt`): the readings agree less than AGREED on its words, they are read less surely than CLEAR,
# or the next answer is less than CLOSE behind. A number has no
# such sign: a doubtful one is not given at all (SURE_NUMBER).
AGREED = {"company": 0.2, "date": 0.45, "total": 0.2, "number": 0}
CLEAR = {"company": 0.5, "date": 0.5, "total": 0.5, "number": 0}
CLOSE = {"company": 2.5, "date": 1.5, "total": 0, "number": 0}
AGREED_ALONE = 0.8  # the same for a total that nothing else on the page vouches for
THANKS_POINTS = 3.5  # "Thank you for shopping at": the shop says its own name
SITE_POINTS = 3.0  # a name that is also the page's web address, before what any name gets for fitting it: the seller's, unless everyone uses that service
FIRM_POINTS = 2.5  # a name with "Inc." or "LLC" inside a sentence or a line of small print: it may be anyone's, so it needs to be printed again to win
ALONE = 99.0  # the lead of an answer with no rival
LEAST = {"company": 3.5, "date": 1.0, "total": 2.0, "number": 1.0}  # the least evidence that makes an answer


@dataclass(frozen=True)
class Detail:
    name: str
    value: str
    words: tuple  # of (page index, word index)
    doubt: str = ""  # why it may be wrong, one of DOUBTS; "" when nothing speaks against it


# Why an answer is not sure. Each is a sign that an answer may be wrong.
DOUBTS = {
    "readings-differ": "the readings of the page did not agree on it",
    "hard-to-read": "its print was hard to read",
    "close-call": "something else on the page could be it as well",
    "nothing-confirms-it": "no other amount on the page backs it up",
}

_DIGITS = str.maketrans("OoQlI|!SsBZz", "000111155822")
_MISREAD = "OoQlI|!"  # letters a picture's digits are most often read as
_AS_AMOUNT = re.compile(r"(?<![A-Za-z\d])[\d" + _MISREAD + r"]{1,3}(?:,[\d" + _MISREAD + r"]{3})*[\d" + _MISREAD + r"]{0,3}[.,][\d" + _MISREAD + r"]{2}(?![\w.,]\w)")
_AS_DATE = re.compile(r"(?<![\w/\-])[\d" + _MISREAD + r"]{1,2}([/\-])[\d" + _MISREAD + r"]{1,2}\1[\d" + _MISREAD + r"]{2,4}(?![\w/\-])")
_COMMA_CENTS = re.compile(r"(?<![\d,.])(\d{1,4}),(\d\d)(?![\d,.]|\s?\d)")
# "62/14/19": no month and no day is above 31, so the first digit was misread, most often a 0 closed up or a 1 with a foot.
_NO_SUCH_MONTH = re.compile(r"(?<![\w/.\-])([4-9])(\d)([/\-]\d{1,2}[/\-])(\d{4}|\d{2})(?![\w/\-])")
_ROUND_DIGIT = {"6": "0", "8": "0", "9": "0", "4": "1", "7": "1"}
# A 1 at either end of an amount read as a bracket: "$7.3)" is $7.31, "{4.95" is 14.95.
_BRACKET_LAST = re.compile(r"(?<![(\w.,])(\$?\d{1,4}\.\d)[)}\]](?!\w)")
_BRACKET_FIRST = re.compile(r"(?<![\w.,$])[{\[](?=\d{1,3}\.\d\d\b)(?![\d.]*[\]}])")
_MONTH_I = re.compile(r"(?i)(?<=\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))[il|](?=\d)")  # "APRI1'17": the first 1 of the day read as a letter
_LOST_POINT = re.compile(r"(?<![\w.,])(\$\s?\d{1,3}(?:,\d{3})*) (\d\d)(?![\w.,/%\-]|\s\d)")  # "$310 00": the point of large print was not seen


def _repair(text):
    """What a picture's reader most often gets wrong in a number, put right without moving a letter: "l2.5O" is 12.50,
    "03/0l/2018" is 03/01/2018, "24,45" is 24.45. Only words shaped like an amount or a date are touched, never a name."""
    def digits(m):
        return m[0].translate(_DIGITS) if sum(c.isdigit() for c in m[0]) >= len(m[0]) // 2 else m[0]

    def month(m):
        first = _ROUND_DIGIT.get(m[1], m[1]) + m[2]
        year = m[4][0] + "0" + m[4][2:] if len(m[4]) == 4 and m[4][1] in _ROUND_DIGIT and _ROUND_DIGIT[m[4][1]] == "0" else m[4]
        return f"{first}{m[3]}{year}" if 1 <= int(first) <= 12 and int(m[3][1:-1]) <= 31 else m[0]
    text = _NO_SUCH_MONTH.sub(month, _AS_DATE.sub(digits, _AS_AMOUNT.sub(digits, text)))
    text = _MONTH_I.sub("1", _BRACKET_FIRST.sub("1", _BRACKET_LAST.sub(r"\g<1>1", text)))
    text = _LOST_POINT.sub(r"\1.\2", text)
    return _COMMA_CENTS.sub(r"\1.\2", text)


@dataclass
class Row:
    """Words printed on one line of the page, whatever block they were read in, or a part of such a line."""
    words: list  # of (word index, word), left to right
    page: int
    shape: float  # the page's height over its width: turns a height into a width
    ocr: bool = False  # read from pixels: digits may have been read as letters
    text: str = field(init=False)

    def __post_init__(self):
        self.spans, at, self.cut, self.subtotal = [], 0, {}, None
        for i, w in self.words:
            self.spans.append((at, at + len(w.text), i))
            at += len(w.text) + 1
        self.text = " ".join(w.text for _, w in self.words)
        if self.ocr:
            self.text = _repair(self.text)
        self.left, self.right = self.words[0][1].box[0], max(w.box[2] for _, w in self.words)
        self.height = sorted(w.box[3] - w.box[1] for _, w in self.words)[len(self.words) // 2]

    def used(self, start, end):
        return tuple((self.page, i) for a, b, i in self.spans if a < end and b > start)

    def cells(self, gap=1.3):
        """The row cut where the gap between two words is wide: table columns, or a label and its value."""
        if gap not in self.cut:  # asked for many times over: a row is cut once
            out, wide = [[self.words[0]]], max(0.02, gap * self.height * self.shape)
            for a, b in zip(self.words, self.words[1:], strict=False):
                if b[1].box[0] - a[1].box[2] > wide:
                    out.append([])
                out[-1].append(b)
            self.cut[gap] = tuple(Row(c, self.page, self.shape, self.ocr) for c in out)
        return list(self.cut[gap])


def _trust(word):
    """How far a word can be relied on to the letter, 0 to 1: the reader's own confidence, less where the several readings
    of the page did not agree on the word. A word all the readings gave keeps its confidence; one that a single reading
    of five gave keeps three quarters of it."""
    return word.confidence * (0.7 + 0.3 * word.agree)


def _scrap(word):
    """What a picture's reader makes of a shadow, a crease or the table behind a receipt: a mark that is no letter or
    digit, or a doubtful letter or three."""
    letters = re.sub(r"[\W_]", "", word.text)
    return not letters and not re.search(r"[$#&%@]", word.text) or len(letters) <= 3 and letters.isalpha() and _trust(word) < SURE_SHORT


def _lean(page, lines):
    """How far a page read from pixels still leans: the rise of its lines for each step to the right, the middle value
    over its long lines. A scan a little askew moves the right end of a line onto the next line's height."""
    if page.source != "ocr":
        return 0.0
    slopes = []
    for line in lines:
        (_, a), (_, b) = line[0], line[-1]
        run = (b.box[0] + b.box[2] - a.box[0] - a.box[2]) / 2
        if len(line) >= 3 and run > 0.15:
            slopes.append(((b.box[1] + b.box[3] - a.box[1] - a.box[3]) / 2) / run)
    return sorted(slopes)[len(slopes) // 2] if len(slopes) >= 3 else 0.0


def _rows(pages):
    """The words in rows across the page. The reader's own lines are kept whole, and lines at one height in different
    blocks (the columns of a table, a label and its amount) make one row."""
    out = []
    for p, page in enumerate(pages[:MAX_PAGES]):
        lines, key = [], None
        for i, w in enumerate(page.words):
            if not w.text.strip() or len(w.text) > MAX_WORD or page.source == "ocr" and _scrap(w):
                continue
            if (w.block, w.line) != key:
                lines.append([])
                key = (w.block, w.line)
            lines[-1].append((i, w))
        lean, parts = _lean(page, lines), []
        for line in lines:
            level = sorted((w.box[1] + w.box[3]) / 2 - lean * (w.box[0] + w.box[2]) / 2 for _, w in line)[len(line) // 2]
            height = sorted(w.box[3] - w.box[1] for _, w in line)[len(line) // 2]
            parts.append((level, height, min(w.box[0] for _, w in line), max(w.box[2] for _, w in line), line))
        groups = []  # of the parts of one row, each (level, height, left, right, line)
        for part in sorted(parts, key=lambda x: x[0]):
            level, height, left, right, _ = part

            def off(group, level=level, height=height, left=left, right=right):
                """How far `part` is from the nearest part of this row, or None where it cannot be on that row: too far up or down
                for their heights, or printed over one of its parts."""
                near = [abs(y - level) for y, h, _, _, _ in group if abs(y - level) < max(0.5 * min(h, height), 0.35 * max(h, height))]
                over = any(min(b, right) - max(a, left) > 0.3 * min(b - a, right - left) for _, _, a, b, _ in group)
                return min(near) if near and not over else None
            fits = [g for g in groups[-4:] if off(g) is not None]
            if fits:
                min(fits, key=off).append(part)
            else:
                groups.append([part])
        for group in groups:
            words, room = sorted((x for *_, line in group for x in line), key=lambda x: x[1].box[0]), MAX_LINE
            for n, (_, w) in enumerate(words):
                room -= len(w.text) + 1
                if room < 0:  # no printed line is this long: its far end costs time and holds nothing to find
                    words = words[:max(n, 1)]
                    break
            out.append(Row(words, p, page.height_pt / (page.width_pt or 1), page.source == "ocr"))
    return out[:MAX_ROWS]


def _under(rows, i, cell, reach=3):
    """The parts of the next rows printed below `cell`, nearest first."""
    for row in rows[i + 1:i + 1 + reach]:
        if row.page != cell.page:
            return
        for c in row.cells():
            if c.left < cell.right + 0.02 and c.right > cell.left - 0.02:
                yield c


class _Votes:
    def __init__(self):
        self.points, self.shown = collections.defaultdict(float), {}

    def add(self, key, points, value, words):
        """The best evidence for an answer counts in full, being printed again only a little."""
        old = self.points.get(key)
        if old is None or points > old:
            self.shown[key] = (value, words)
        self.points[key] = points if old is None else max(old, points) + 0.3

    def best(self, lead, least=1.0):
        ranked = sorted(self.points.items(), key=lambda x: -x[1])
        if not ranked or ranked[0][1] < least or len(ranked) > 1 and ranked[0][1] - ranked[1][1] < lead:
            return None
        return ranked[0][0], *self.shown[ranked[0][0]], ranked[0][1] - ranked[1][1] if len(ranked) > 1 else ALONE


# ---- date ------------------------------------------------------------------------------------------------------------
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_M = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}"
_Y = r"((?:19|20)\d\d|\d\d)"
_NUMERIC = re.compile(r"(?<![\d/.\-])(\d{1,2})\s?([/.\-])\s?(\d{1,2})\s?[/.\-]\s?" + _Y + r"(?!\d|[/.\-]\d)")
_ISO = re.compile(r"(?<!\d)((?:19|20)\d\d)([/.\-])(\d{1,2})\2(\d{1,2})(?!\d)")
_DAY_MONTH = re.compile(r"(?<![\d.,])(\d{1,2})(?:st|nd|rd|th)?[\s/.,\-]{0,3}" + _M + r"[\s,./'’\-]{0,3}" + _Y + r"(?!\d)", re.I)
_MONTH_DAY = re.compile(r"(?<![a-z])" + _M + r"[\s./,\-]{0,3}(\d{1,2})(?:st|nd|rd|th)?[\s,./'’\-]{1,3}" + _Y + r"(?!\d|:)", re.I)
_TIME = re.compile(r"\b\d{1,2}:\d\d(?::\d\d)?\s*(?:[ap]\.?m?\b)?", re.I)
_DATE_SHAPED = re.compile(r"\W?[\dA-Za-z?!|]{1,2}([/\-])[\dA-Za-z?!|]{1,2}\1[\dA-Za-z?!|]{2,4}\W?$")  # "O?-24-11": a date with characters misread
_DATE_LABEL = re.compile(r"\bdated?\b|invoiced\b|^dat[ec]|order\s*placed", re.I)
_ITEMS = re.compile(r"\b(?:description|qty|quantity|hours|hrs|rate|item|price|product|activity)\b", re.I)
_OTHER_DATE = re.compile(r"\bdue\b|expir|\bexp\b|return|valid|until|ship|deliver|birth|\bdob\b|since|through|\bthru\b|before|order\s*(?:no\W*|number\W*|#\W*)?date|purchase|"
                         r"\bends?\b|within|period|\bfrom\b|check\s*out|arriv|depart|service|\bto\b|received|approv|\bpaid\b|print|"
                         r"start|complet|work|previous|\blast\b|next|reading|\bread\b|posted|entered|revis|\brev\b|after|as\s*of\b|effect", re.I)


def _stamp(text):
    """A rubber stamp's word, whole or as much of it as was read: "RECEIVED", "ECEIVE", "Rec'd". The day under it is the
    day the page arrived, and its letters are no name."""
    return len(text) <= 30 and any(len(w) >= 5 and (w in "received" or SequenceMatcher(None, w, "received").ratio() >= 0.8)
                                   or w in ("recd", "rcvd", "paid", "posted", "entered", "approved")
                                   for w in re.findall(r"[a-z]+", text.lower().replace("'", "")))


def dates(text):
    """[(day, start, end)] of every date in the text."""
    out = []

    def add(m, y, month, day):
        y = int(y)
        try:
            out.append((datetime.date(y if y > 99 else 2000 + y if y < 70 else 1900 + y, int(month), int(day)), m.start(), m.end()))
        except ValueError:
            pass
    for m in _ISO.finditer(text):
        add(m, m[1], m[3], m[4])
    for m in _NUMERIC.finditer(text):
        add(m, m[4], *((m[3], m[1]) if int(m[1]) > 12 else (m[1], m[3])))
    for m in _MONTH_DAY.finditer(text):
        add(m, m[3], _MONTHS.index(m[1][:3].lower()) + 1, m[2])
    for m in _DAY_MONTH.finditer(text):
        if not any(a < m.end() and b > m.start() for _, a, b in out):
            add(m, m[3], _MONTHS.index(m[2][:3].lower()) + 1, m[1])
    return out


def _date(rows, today):
    """The date as the page was read. Where a page read from pixels shows no date at all, the date that a word shaped like
    one makes with a character or two read as the digits their reader also thought likely, if that makes just one day."""
    best, any_date = _dated(rows, today)
    if any_date or not rows[0].ocr:
        return best
    earliest, latest = datetime.date(1990, 1, 1), today + datetime.timedelta(days=62)
    mended, done = [], False
    for row in rows:
        words = list(row.words)
        for k, (i, w) in enumerate(row.words):
            if len(w.chars) != len(w.text) or not _DATE_SHAPED.match(w.text):
                continue
            spots = [(n, c) for n, rival in enumerate(w.chars) for c, likely in rival if likely >= LIKELY and c.isdigit()]
            for changes in ([(a,) for a in spots], [(a, b) for a, b in itertools.combinations(spots, 2) if a[0] != b[0]]):
                days = {}
                for change in changes:
                    text = "".join(dict(change).get(n, c) for n, c in enumerate(w.text))
                    days.update({day: text for day, _, _ in dates(_repair(text)) if earliest <= day <= latest})
                if days:  # one character changed before two; two days as likely as each other are no answer
                    if len(days) == 1:
                        words[k], done = (i, replace(w, text=next(iter(days.values())))), True
                    break
        mended.append(Row(words, row.page, row.shape, row.ocr) if words != row.words else row)
    return _dated(mended, today)[0] if done else None


def _dated(rows, today):
    """(the date, whether the page has any date at all)."""
    votes, latest = _Votes(), today + datetime.timedelta(days=62)  # some bill a little ahead
    firsts = labelled = 0
    for i, row in enumerate(rows):
        cells = row.cells()
        for n, cell in enumerate(cells):
            for day, a, b in dates(cell.text):
                if not datetime.date(1990, 1, 1) <= day <= latest:
                    continue
                label = cell.text[max(0, a - 30):a]
                if n and len(label.strip()) <= 6:
                    before = cells[n - 1] if n == 1 or re.search(r"[A-Za-z]{3}", cells[n - 1].text) else cells[n - 2]  # "Invoice No. / Date   7001   8/6/26"
                    label = f"{before.text[-30:]} {label}"  # "Approved" in one column, "Date 8/6/26" in the next
                points = 1.0 + (0.5 if row.page == 0 else 0) + (0.6 if firsts == 0 else 0) + (1 if _TIME.search(row.text) else 0)
                if _amounts(row.text) and any(re.search(r"[A-Za-z]{4}", c.text) for c in cells if c is not cell):
                    points -= 0.6  # a line of what was sold: its day, what it was, its price
                firsts += 1
                above = [c for r in rows[max(0, i - 2):i] if r.page == row.page for c in r.cells() if c.left < cell.right + 0.03 and c.right > cell.left - 0.03]
                if _OTHER_DATE.search(label) or re.match(r"\s*(?:-|–|to|thru|through)\s*\d", cell.text[b:]) or any(_stamp(c.text) for c in above):
                    points -= 1.6
                elif _DATE_LABEL.search(label):
                    points += 2.5 + bool(re.search(r"inv|bill|statement|sale|trans", label, re.I)) - 0.9 * (labelled > 0)
                    labelled += 1
                votes.add(day, points, cell.text[a:b], cell.used(a, b))
            if len(cell.text) < 40 and _DATE_LABEL.search(cell.text) and not _OTHER_DATE.search(cell.text) and not dates(cell.text) \
                    and not _ITEMS.search(row.text) and sum(bool(_DATE_LABEL.search(c.text)) and not _OTHER_DATE.search(c.text) for c in cells) == 1:
                # the "Date" column of the lines sold, or one of two in a table of readings, is not the document's date
                if n + 1 < len(cells) and dates(cells[n + 1].text):
                    continue  # its value is beside it
                for under in _under(rows, i, cell):
                    if got := dates(under.text):
                        day, a, b = got[0]
                        if day <= latest and not _OTHER_DATE.search(under.text[max(0, a - 30):a]):
                            points = 4 + bool(re.search(r"inv|bill|statement", cell.text, re.I)) - 0.9 * (labelled > 0)
                            labelled += 1
                            votes.add(day, points, under.text[a:b], under.used(a, b))
                        break
                    if re.search(r"[A-Za-z]{4}", under.text):
                        break  # another heading or a sentence: this one's date is not below it
    best = votes.best(LEAD["date"], LEAST["date"])
    if best and any(k != best[0] and re.sub(r"\s", "", v).endswith(re.sub(r"\s", "", best[1])) for k, (v, _) in votes.shown.items()):
        return None, True  # "1/11/2026" beside "11/11/2026": most likely the same day with its first digit cut off or unread
    return best, bool(votes.points)


# ---- number ----------------------------------------------------------------------------------------------------------
# "No." and "Number", also as a picture's reader gives them: "Ne", "N°", "Nurnber"; and "#" read as an H before the digits.
_NO = r"\s*(?:n[o0e]s?\b\.?|n[º°]\.?|nu(?:m|rn)b[eo]r|num\b\.?|nbr\.?|#|id\b|h(?= \d))"
_INVOICE = r"\b(?:inv[o0]ice|[a-z1|!]n[vy][o0][il1|!]c[eéo])"  # "lnvoice", "Involce", "Inyoice": one letter of the word misread
_NUMBER_LABELS = (  # what a document calls its own number, best first
    ("invoice", 6, re.compile(r"(?:\binv|" + _INVOICE + r")\.?" + _NO + r"|\b(?:bill|folio)" + _NO, re.I)),
    ("invoice", 3.5, re.compile(_INVOICE + r"\b(?!\s*(?:date|to\b|total|amount|due|terms|address|for\b))", re.I)),
    ("receipt", 4.5, re.compile(r"\b(?:receipt|rcpt|rec)" + _NO, re.I)),
    ("ticket", 3.5, re.compile(r"\bt(?:icket|kt)" + _NO, re.I)),
    ("check", 3, re.compile(r"\b(?:check|chk)" + _NO, re.I)),
    ("transaction", 3, re.compile(r"\btrans?(?:action)?\.?" + _NO + r"|\btrn" + _NO, re.I)),
    ("order", 2.5, re.compile(r"\border" + _NO, re.I)),
)
_NOT_NUMBER_LABEL = re.compile(r"(?:your|customer|cust\.?|purchase|p\.?\s?o\.?|account|auth\w*|card|gift|bank|merchant|store|work|job|phone|"
                               r"service|sales|previous)\s*$", re.I)
_OWN_KIND = re.compile(r"\b(?:sales|service)\s*$", re.I)  # "Sales Receipt No.", "Service Invoice #": the document's own number
_NUMBER = re.compile(r"[#:;.,\s]*((?:[A-Z]{1,6} )?[A-Z0-9]+(?:[\-/_] ?[A-Z0-9]+)*)(?![\w.,]*\.\d\d\b)", re.I)  # "INV- 2207": a gap read after the dash
_PHONE = re.compile(r"\(?\b\d{3}\)?[\-. ]{1,2}\d{3}[\-. ]\d{4}\b")


def _number_in(text):
    """(number, start, end) at the start of the text, or None."""
    m = _NUMBER.match(text)
    if not m or _PHONE.match(text.lstrip("#: ")) or any(a <= m.start(1) for _, a, _ in dates(text)) or "$" in text[:m.end()]:
        return None
    value = re.sub(r"/ ?[A-Za-z]{3,}$", "", m[1].strip(" -/"))  # "314592/Billing No. 8": the next heading, not a part of the number
    if re.match(r" \d{2,}(?![\d/.,:\-])", text[m.start(1) + len(value):]):
        return None  # "INV52 6018": one number read with a gap in it, or two numbers
    if " " in value and not value.split(" ")[0].isupper():
        return None  # "Page 2", "of 3"
    digits = sum(c.isdigit() for c in value)
    if len(value) > 25 or digits < max(2, len(value) * 0.2) or re.match(r"\s*%|\s?[.,]\d\d\b", text[m.end():]):
        return None
    return value, m.start(1), m.start(1) + len(value)


def _closed(row):
    """The row with a number that was read in two parts made one again: "INV52 6018" where the parts all but touch. A
    space between two words is a quarter of their height or more; a gap that a reader saw inside a number is far less."""
    words = [row.words[0]]
    for i, w in row.words[1:]:
        k, last = words[-1]
        gap, height = w.box[0] - last.box[2], min(last.box[3] - last.box[1], w.box[3] - w.box[1]) * row.shape
        if -0.1 * height < gap < 0.1 * height and re.search(r"\d$", last.text) and re.fullmatch(r"\d{2,}", w.text):
            words[-1] = (k, replace(last, text=last.text + w.text, box=(last.box[0], last.box[1], w.box[2], w.box[3]), confidence=min(last.confidence, w.confidence)))
        else:
            words.append((i, w))
    return Row(words, row.page, row.shape, row.ocr) if len(words) < len(row.words) else row


def _number(rows):
    votes, called = _Votes(), {}
    rows = [_closed(row) if row.ocr else row for row in rows]

    def add(points, name, got, cell, offset=0):
        value, a, b = got
        key = (name, re.sub(r"\W", "", value).upper())
        called[key] = name
        votes.add(key, points + 0.5 * (len(key[1]) >= 4), value, cell.used(a + offset, b + offset))
    for i, row in enumerate(rows):
        cells = row.cells()
        for n, cell in enumerate(cells):
            if n + 1 < len(cells) and re.fullmatch(r"\W*(?:number|num|no)\W*", cell.text, re.I):  # "Invoice" printed over "Number"
                above = [c for r in rows[max(0, i - 2):i] if r.page == row.page for c in r.cells() if c.left < cell.right and c.right > cell.left]
                if any(re.fullmatch(r"\W*invoice\W*", c.text, re.I) for c in above) and (got := _number_in(cells[n + 1].text)):
                    add(5.5, "invoice", got, cells[n + 1])
            for name, points, label in _NUMBER_LABELS:
                for m in label.finditer(cell.text):
                    before = cell.text[:m.start()]
                    if _NOT_NUMBER_LABEL.search(before) and not (name in ("invoice", "receipt") and _OWN_KIND.search(before)):
                        continue
                    if got := _number_in(cell.text[m.end():]):
                        add(points, name, got, cell, m.end())
                    elif re.sub(r"(?i)\bdate\b|\band\b|\W", "", cell.text[m.end():]):
                        continue  # other words follow: a sentence, not a label; "Invoice No. / Date" heads two values
                    elif n + 1 < len(cells) and (got := _number_in(cells[n + 1].text)):
                        add(points - 0.2, name, got, cells[n + 1])
                    elif n == len(cells) - 1 and row.ocr and (near := _beside(rows, i, cell, _number_in)):
                        add(points - 0.5, name, _number_in(near.text), near)  # a line read a little askew: the number is a step up or down
                    else:
                        for under in _under(rows, i, cell):
                            # "05/30/2026 A40718" under "Date  Invoice #": the words below this heading only
                            part = [x for x in under.words if cell.left - 0.02 < (x[1].box[0] + x[1].box[2]) / 2 < cell.right + 0.02]
                            for c in (under, Row(part, under.page, under.shape, under.ocr)) if part else (under,):
                                if (got := _number_in(c.text)) and not re.match(r"\s+[A-Za-z]{3}", c.text[got[2]:]):  # "2210 Mill Road": a street
                                    add(points - 0.5 - 0.7 * (len(cells) >= 4), name, got, c)  # under one heading of many: a table, and its first line
                                    break
                            else:
                                continue
                            break
    if not votes.points:
        # A page headed "Invoice" with a box at its head, the headings of the box not read: the one number beside the date.
        title = next((i for i, row in enumerate(rows[:12]) if row.page == 0 and any(re.fullmatch(r"\W*invoice\W*", c.text, re.I) for c in row.cells())), None)
        for row in rows[title + 1:title + 9] if title is not None else ():
            right = [c for c in row.cells() if c.left >= 0.45] if row.page == 0 else []
            dated = [c for c in right if (d := dates(c.text)) and d[0][2] - d[0][1] >= len(c.text.strip()) - 1]
            other = [c for c in right if c not in dated]
            if dated and len(other) == 1 and re.fullmatch(r"\W{0,2}(?:[A-Z]{1,4}-?)?\d{3,10}\W?", other[0].text) and (got := _number_in(other[0].text)):
                add(2.0, "invoice", got, other[0])
                break
    # What it is called decides first: a clear order number never outweighs the invoice number beside it.
    for name, _, _ in _NUMBER_LABELS:
        kind = _Votes()
        kind.points.update({k: p for k, p in votes.points.items() if called[k] == name})
        kind.shown = votes.shown
        if kind.points:
            found = kind.best(LEAD["number"], LEAST["number"])
            return found and (f"{name}_number", *found[1:])
    return None


# ---- total -----------------------------------------------------------------------------------------------------------
_AMOUNT = re.compile(r"(?<![\d.,/:\-(])(?<!\$\d )(?<!\$\d\d )([$S]?)\s?(\d{1,3}(?:\s?,\s?\d{3})+|\d{1,6})\s?\.\s?(\d{2})(?![\d%/:]|\s?[.,]\s?\d)")
_TOTAL = re.compile(r"\btotals?\b|(?:balance|amount)\s*(?:now\s*)?(?:due|owed|owing|payable)|\bbalance\b|net\s*due|please\s*pay|pay\s*this\s*amount|"
                    r"invoice\s*amount|amount\s*(?:of\s*)?(?:this\s*)?(?:invoice|bill|enclosed)|\bdue\s*(?:now|upon)", re.I)
_BEST_TOTAL = re.compile(r"grand\s*total|(?:total|balance|amount|invoice)\s*(?:amount\s*)?(?:now\s*)?due|invoice\s*(?:total|amount)|total\s*(?:invoice|this\s*invoice|amount)|"
                         r"please\s*pay|pay\s*this\s*amount|amount\s*payable", re.I)
_NOT_TOTAL = re.compile(r"sub\s*-?\s*total|total\s*(?:tax|hours|hrs|qty|quantity|items?|labor|materials?|parts|expenses?|disc\w*|sav\w*|paid|payments?|for\s)|"
                        r"account\s*bal|reward|\bitems?\b|sold|disc(?:ount)?\b|sav(?:ed|ings?)\b|points|count|before|tender|previous|prior|forward|"
                        r"last\s|past\s*due|over\s*\d+|\d+\s*days|\bytd\b|year|budget|contract|remaining|to\s*date|beginning|opening|\btax\b|cumulative", re.I)
_AGED = re.compile(r"\d+\s*days", re.I)  # "0-30 days  31-60 days  61-90 days  Total": what is owed by age, older invoices and all
_WEAK_TOTAL = re.compile(r"^\W*(?:auth\w*\W*|sale\W*|purchase\W*|charge\W*)?(?:amount|amt)\W*$|^\W*(?:fuel|total)\s*sale\W*$|^\W*this\s*payment\W*$", re.I)
_SUB = re.compile(r"sub\s*-?\s*total|net\s*sale|merchandise", re.I)
_TAX = re.compile(r"\btax(?:es)?\b|\btx\b|\bvat\b|shipping|freight|\btip\b", re.I)
_NOT_PAID = re.compile(r"sub\s*-?\s*total|reward|disc(?:ount)?\b|sav(?:ed|ings?)\b|points|\blimit\b|available|\bfee\b|back", re.I)
_TOTAL_TAX = re.compile(r"total\s*(?:sales\s*)?tax(?:es)?", re.I)
_CHANGE = re.compile(r"\bchange\b|\bchg\b", re.I)
_PAID = re.compile(r"\bcash\b|tender|\bvisa\b|master\s*card|debit|credit|amex|\bcharge\b", re.I)
_CARD = re.compile(r"\bvisa\b|master\s*card|debit|credit|amex", re.I)
_KEY = re.compile("|".join(x.pattern for x in (_TOTAL, _SUB, _TAX, _CHANGE, _PAID)), re.I)  # a line the total is worked out from


def _amounts(text):
    return [(int(re.sub(r"\D", "", m[2])) * 100 + int(m[3]), m.start(), m.end()) for m in _AMOUNT.finditer(text)]


def _amount_text(text):
    """An amount as it is written, without the gaps a reader leaves inside it: "$49. 48" is $49.48."""
    m = _AMOUNT.search(text)
    return f"{'$' if m[1] == '$' else ''}{m[2].replace(' ', '')}.{m[3]}" if m else text.strip()


def _a_subtotal(row):
    """A line that gives the subtotal, also where a picture's reader got a letter of the word wrong: "Sublotal"."""
    if row.subtotal is None:  # asked for many times over: a row is looked at once
        row.subtotal = bool(_SUB.search(row.text) or row.ocr and any(SequenceMatcher(None, w.lower(), "subtotal").ratio() >= 0.85
                                                                      for w in re.findall(r"[A-Za-z]{7,9}", row.text)))
    return row.subtotal


def _like_total(text):
    """A word that was meant to be "total", read from a poor picture: "T0TAL", "Tota1", "TOTAI"."""
    for w in re.findall(r"[A-Za-z0-9|!]{4,6}", text):
        w = w.lower().translate(str.maketrans("01|!", "olll"))
        if w[0] in "t1i" and SequenceMatcher(None, w, "total").ratio() >= 0.8:
            return True
    if re.search(r"(?<![A-Za-z])otal\b", text, re.I):
        return True  # the edge of the picture cut its first letter off
    return False


def _beside(rows, i, cell, holds=None):
    """A value on the line above or below, to the right of `cell`: where a tilted photo puts a label's own amount, and
    where a form prints an amount under the far end of its heading. `holds` says what a value is: by default an amount."""
    holds = holds or _amounts
    middle = (cell.words[0][1].box[1] + cell.words[0][1].box[3]) / 2
    found = []
    for row in rows[max(0, i - 1):i] + rows[i + 1:i + 2]:
        if row.page != cell.page:
            continue
        cells = row.cells()
        for n, c in enumerate(cells):
            off = abs((c.words[0][1].box[1] + c.words[0][1].box[3]) / 2 - middle)
            if c.left > cell.right and off < 1.2 * cell.height and holds(c.text) and not re.search(r"[A-Za-z]{3}", c.text if holds is _amounts else "") \
                    and not any(re.search(r"[A-Za-z]{3}", x.text) and x.right > cell.left for x in cells[:n]):
                found.append((off, c))  # an amount with words before it on its line, under the label or after it, belongs to them
    return min(found, key=lambda x: x[0])[1] if found else None


def _one_apart(a, b):
    """Two amounts that may be one amount, a digit of it misread: the same digits but for one."""
    a, b = str(a), str(b)
    return a != b and len(a) == len(b) and sum(x != y for x, y in zip(a, b, strict=True)) == 1


def rivals(word):
    """What else a word read from pixels may be: what other readings of the page gave at its place, then the word with one
    character changed to a digit its reader thought likely. Never an answer by itself: a rival is taken only where the
    amounts of the page then add up, or a date that cannot be becomes one that can."""
    out = [(text, True) for text, _ in word.others[:3]]
    for k, rivals in enumerate(word.chars):
        out += [(word.text[:k] + c + word.text[k + 1:], False) for c, likely in rivals if likely >= LIKELY and c.isdigit()]
    return out


def _slashed(rows):
    """The rows of pages whose zeros have a stroke through them and were read as 6, 8 or 9, with those zeros put back, or
    None where the pages show no such thing: their numbers have five or more such digits that the reader also thought
    might be a zero, and no more zeros than that."""
    zeros, rivals, out = 0, 0, []
    for row in rows:
        words = []
        for i, w in row.words:
            text = w.text
            if row.ocr and sum(c.isdigit() for c in text) * 2 >= len(text):
                zeros += text.count("0")
                if len(w.chars) == len(text):
                    text = "".join("0" if c in "689" and any(x == "0" and likely >= LIKELY for x, likely in rival) else c for c, rival in zip(text, w.chars, strict=True))
                    rivals += sum(a != b for a, b in zip(text, w.text, strict=True))
            words.append((i, replace(w, text=text) if text != w.text else w))
        out.append(Row(words, row.page, row.shape, row.ocr))
    return out if rivals >= max(5, zeros) else None


def _keyed(row):
    """A line the total is worked out from: the total, the subtotal, the tax, what was paid, the change."""
    return bool(_KEY.search(row.text) or _like_total(row.text) or _a_subtotal(row))


def _reread(rows):
    """Every rival of a word that puts another amount on its row, as (row index, the row with the word read that way,
    whether the total is worked out from that row, the word where another reading of the page gave the rival, the
    amounts it brings). The rows of the total, the subtotal, the tax and what was paid come first."""
    out = []
    for n, row in enumerate(rows):
        if not row.ocr:
            continue
        had = {c for c, _, _ in _amounts(row.text)}
        key = _keyed(row)
        for k, (i, w) in enumerate(row.words):
            for text, heard in rivals(w):
                other = Row(row.words[:k] + [(i, replace(w, text=text))] + row.words[k + 1:], row.page, row.shape, row.ocr)
                if new := {c for c, _, _ in _amounts(other.text)} - had:
                    out.append((n, other, key, (row.page, i) if heard else None, new))
    return sorted(out, key=lambda x: not x[2])[:MAX_REREAD]


def _total(rows):
    """The total as the page was read. Where that gives no answer with two witnesses, and a word of the page may be read
    another way, the total that the amounts add up to with one word read that way, or two words on the rows the total is
    worked out from, if there is just one such total. Gives (the total, whether anything else on the page vouches for it)."""
    best, sure = _witnessed(rows)
    if sure or not rows[0].ocr:
        return best, bool(sure)
    found, rivals = {}, _reread(rows)

    def tried(*changes):
        other, pages = dict(enumerate(rows)), {row.page for _, row, *_ in changes}
        for n, row, *_ in changes:
            other[n] = row
        got, sure = _witnessed([row for row in other.values() if row.page in pages])  # a total and its parts are on one page
        # Amounts that add up, not one amount read the same way twice. Two words changed can add up by chance, so the sum must be
        # the amount beside the word "total" as well.
        if got and {"sum", "owed"} & set(sure or ()) and (len(changes) == 1 or "label" in sure):
            found[got[0]] = got
    for change in rivals:
        tried(change)
    if not found:
        keyed = [c for c in rivals if c[2]]
        for a, b in itertools.islice(((a, b) for a, b in itertools.combinations(keyed, 2) if a[0] != b[0]), MAX_REREAD_TWO):
            tried(a, b)
    if len(found) == 1:
        return next(iter(found.values())), True
    if zeroed := _slashed(rows):
        got, sure = _witnessed(zeroed)
        if got and sure:
            return got, True
    if best:  # one witness, and another reading of its own word gives an amount printed on another line of the totals: which is it?
        printed = {c for row in rows if _keyed(row) for c, _, _ in _amounts(row.text)} - {best[0]}
        if any(word in best[2] and new & printed for _, _, _, word, new in rivals):
            return None, False
    return best, False


def _witnessed(rows):
    """(the total, its witnesses where two agree on it). The total by what witnesses it: the words beside it, the subtotal and tax that add up to it, the lines above that
    add up to it, what was paid. Read from pixels, an amount with two witnesses outweighs one that only has a label."""
    votes, seen, printed, subs, taxes, paid, change, last, line, apart, ends = _Votes(), collections.defaultdict(set), {}, [], [], [], set(), [], {}, set(), {}
    said, heading, weakly, named, cards = collections.defaultdict(set), "", [], [0], set()
    other = {id(w) for row in rows if _a_subtotal(row) or _CHANGE.search(row.text) or _TAX.search(row.text) and not _TOTAL.search(_TOTAL_TAX.sub("", row.text))
             for _, w in row.words}

    def labelled(cell):
        """An amount on a line that says what else it is: the subtotal, the tax, the change."""
        return any(id(w) in other for _, w in cell.words)

    def add(kind, cents, points, text, words, at=None):
        if not cents and kind == "label" and re.search(r"balance|due", heading, re.I):
            named[0] -= 1
            return  # "Balance: 0.00" under what was paid: nothing left to pay is no total
        seen[cents].add(kind)
        if kind == "label":
            line[cents] = i if at is None else at
            said[cents].add(line[cents])
        votes.add(cents, points, text, words)
    for i, row in enumerate(rows):
        amounts = _amounts(row.text)
        for cents, a, b in amounts:
            printed.setdefault(cents, []).append((row.text[a:b], row.used(a, b)))
        if amounts:
            last.append((row.page, amounts[-1][0]))
            ends[i] = amounts[-1][0]
        if _a_subtotal(row):
            subs += [(i, amounts[-1][0])] if amounts else []
            continue
        if _CHANGE.search(row.text):
            change |= {amounts[-1][0]} if amounts else {None}  # None: change was given, how much could not be read
            continue
        if _TAX.search(row.text) and not _TOTAL.search(_TOTAL_TAX.sub("", row.text)):
            taxes += [(i, amounts[-1][0])] if amounts else []
            continue
        apart |= {cents for cents, _, _ in amounts}
        cells = row.cells()
        for n, cell in enumerate(cells if len(_AGED.findall(row.text)) < 2 else ()):
            text = cell.text
            if len(text) > 90 or _NOT_TOTAL.search(text):
                continue
            if not (_TOTAL.search(text) or _like_total(text)):
                # What a card slip, a pump or a kiosk calls the total, beside its amount: an answer where the page names no total.
                beside = cell if _amounts(text) else next((c for c in cells[n + 1:n + 3] if _amounts(c.text) or re.search(r"[A-Za-z]{3}", c.text)), None)
                if _WEAK_TOTAL.search(_AMOUNT.sub("", text).replace("$", "")) and beside and _amounts(beside.text) and not _NOT_TOTAL.search(row.text):
                    cents, a, b = _amounts(beside.text)[-1]
                    weakly.append((i, cents, beside.text[a:b], beside.used(a, b)))
                continue
            named[0] += 1
            if re.search(r"\d\s?%.*=", row.text):
                continue  # "20% = $8.80, Total = $52.80": a tip worked out for the guest, not what is owed
            points, heading = 3 + 2.5 * bool(_BEST_TOTAL.search(text)), text
            after = _TOTAL.search(text)
            if own := [x for x in _amounts(text) if not after or x[1] >= after.start()]:
                cents, a, b = own[0]
                add("label", cents, points, text[a:b], cell.used(a, b))
                continue
            beside = next((c for c in cells[n + 1:] if _amounts(c.text)), None)
            if beside and not re.search(r"[A-Za-z]{4}", beside.text):
                # A last row "Total  12.0  3,400.00" ends with the total; a heading beside its amount has just one.
                between = cells[n + 1:cells.index(beside)]
                wordy = any(re.search(r"[A-Za-z]{3}", re.sub(r"(?i)\bdue\b", "", c.text)) for c in between)
                rest = cells[cells.index(beside) + 1:]  # "Total this invoice  3,289.86  Billed to date  4,500.00": the next heading has its own amount
                where = cells[-1] if _amounts(cells[-1].text) and not any(re.search(r"[A-Za-z]{3}", c.text) for c in rest) else beside
                cents, a, b = _amounts(where.text)[-1]
                add("label", cents, points - 0.7 * wordy, where.text[a:b], where.used(a, b))  # "Order total  (in US dollars)  $43.56"
                continue
            near = None
            if after and len(text[after.end():].split()) > 2:
                continue  # "...and the outstanding balance is $25 or more,": a sentence goes on, so the line under it is no amount of its
            for under in _under(rows, i, cell) if not (len(cells) >= 3 and _ITEMS.search(row.text)) else ():  # "Description  Qty  Price  Total": under it is a line's total
                if _amounts(under.text) and not labelled(under):
                    near = under
                if near or re.search(r"[A-Za-z]{4}", under.text):
                    break
            if near := near or (_beside(rows, i, cell) if n == len(cells) - 1 else None):
                cents, a, b = _amounts(near.text)[-1]
                add("label", cents, points - 0.7, near.text[a:b], near.used(a, b))
        if amounts and _PAID.search(row.text) and not _NOT_PAID.search(row.text):
            cents, a, b = amounts[-1]
            if cents:  # "CREDIT 0.00": nothing was paid that way
                paid.append((cents, row.text[a:b], row.used(a, b)))
                cards |= {cents} if _CARD.search(row.text) else set()
    if named[0] <= 0 and not any(re.search(r"\btip\b|gratuity", row.text, re.I) for row in rows):
        for at, cents, text, words in weakly:
            add("label", cents, 2.0, text, words, at)
    # The subtotal and its tax add up to the total: each subtotal with one tax, and with every tax printed just under it.
    sums = {s + t for _, s in subs for _, t in taxes if t < s * 0.3}
    whole = None
    if subs and taxes:
        at, sub = subs[-1]
        for j, more in reversed(subs[:-1]):  # "Bar subtotal" above "Food subtotal"
            if j != at - 1 - (sub != subs[-1][1]):
                break
            sub, at = sub + more, j
        under = [t for j, t in taxes if subs[-1][0] < j <= subs[-1][0] + 5]
        if under and sum(under) <= sub * 0.15:
            whole = sub + sum(under)
            sums.add(whole)
            parts = tuple(w for cents in (subs[-1][1], *under) for w in printed[cents][-1][1])
    # Read from pixels, the word "subtotal" may be lost: the amount on the line just above the tax, with that tax, makes a
    # total that is printed beside the word "total".
    for j, tax in taxes if rows[0].ocr else ():
        above = next((ends[k] for k in (j - 1, j - 2) if k in ends and rows[k].page == rows[j].page), None)
        if not above or not 0 < tax < 0.15 * above:
            continue
        if "label" in seen[above + tax] and not any(k in (j - 1, j - 2) for k, _ in subs):
            sums.add(above + tax)
        elif any(ends.get(k) == above + tax and rows[k].page == rows[j].page for k in (j + 1, j + 2)):
            sums.add(above + tax)  # the word "total" may be lost too: the two make the amount printed just under them, a second witness
            seen[above + tax].add("under")
    for cents in sums & apart:  # printed on a line of its own, not only as the subtotal it was worked out from
        add("sum", cents, votes.points.get(cents, 0) + 2, *printed[cents][-1])
    # Read from pixels, a labelled total is surer when the amounts of the lines above add up to it.
    for k in range(2, len(last) if rows[0].ocr else 0):
        page, cents = last[k]
        for j in range(2, min(k, 12) + 1):
            part = [c for q, c in last[k - j:k] if q == page]
            if len(part) == j and sum(part) == cents and sum(c > 0 for c in part) >= 2 and "label" in seen[cents]:
                seen[cents].add("run")
                break
    # What was handed over less the change is the total: strong when that amount is printed too.
    owed = {p - c for p, _, _ in paid for c in change if c and 0 < c < p}
    for cents in owed & printed.keys():
        add("owed", cents, votes.points.get(cents, 0) + 2.5, *printed[cents][-1])
    if votes.points and max(printed) in votes.points:
        votes.points[max(printed)] += 1
    for cents, lines in said.items():
        if len(lines) > 1:
            seen[cents].add("again")  # beside "Total" and beside "Balance due": one amount read the same in two places
    exact = not change or change == {0}
    for cents, text, words in paid:  # backs up a total, or stands in for one that could not be read
        if cents in votes.points or not votes.points and exact and not owed:
            add("paid", cents, votes.points.get(cents, 2) + 0.5, text, words)
        elif exact and change:
            add("paid", cents, 2.5, text, words)  # paid exactly, no change given: it disagrees with the total that was read
    if not votes.points and printed:
        # No line names a total. The one amount the page shows is what is asked for, unless a tax or a tip was read without
        # its amount; so is the largest amount, where the amounts of three or more lines just above it add up to it.
        top = max(printed)
        unread = any(_TAX.search(row.text) and not _amounts(row.text) and re.search(r"\d", row.text) and len(row.words) <= 4 for row in rows)
        if len({c for c in printed if c}) == 1:
            blank = any((_TOTAL.search(row.text) or _like_total(row.text) or re.search(r"\btip\b|gratuity", row.text, re.I)) and not re.search(r"\d", row.text) and len(row.words) <= 3 for row in rows)
            if not unread and not blank and None not in change:
                add("only", top, 2.5, *printed[top][-1])
        else:
            for k in range(3, len(last)):
                page, part = last[k][0], []
                for q, c in reversed(last[:k]):
                    if q != page or c <= 0 or sum(part) >= top:
                        break
                    part.append(c)
                if last[k][1] == top and sum(part) == top and len(part) >= 3:
                    add("adds", top, 2.5, *printed[top][-1])
                    break
    if not rows[0].ocr:
        return votes.best(LEAD["total"], LEAST["total"]), True
    # Read from pixels, a digit may be wrong: what two witnesses agree on is taken before an amount that only has a label.
    top = max(votes.points, key=votes.points.get, default=None)
    sure = [c for c, kinds in seen.items() if len(kinds - {"run", "again"}) >= 2 or len(kinds) >= 2 and c == top]  # lines add up to any total of a part too, and a part's total is printed twice
    if sure:
        votes.points = {c: votes.points[c] for c in sure}
        best = votes.best(LEAD["total"], LEAST["total"] if len(sure) > 1 else 0)
        return best, seen[best[0]] if best else True
    best = votes.best(LEAD["total"], LEAST["total"])
    # A subtotal and a tax at a usual rate vouch for each other, so their sum stands in for a total that was not read, or
    # was read with one digit wrong.
    usual = whole and whole not in printed and 0.02 * sub <= whole - sub <= 0.12 * sub
    if usual and (not votes.points or best and _one_apart(best[0], whole) and abs(best[0] - whole) > 0.05 * whole):
        return (whole, f"{whole // 100:,}.{whole % 100:02}", best[2] if best else parts), False
    if best:
        rivals = {c for c, points in votes.points.items() if points >= 2} | {c for c, _, _ in paid}
        above = [c for i, c in subs if 0 < line.get(best[0], -1) - i <= 8]
        if any(_one_apart(best[0], c) for c in rivals) or any(best[0] < c or _one_apart(best[0], c) and best[0] > 1.15 * c for c in above):
            return None, False  # one amount misread once; a total smaller than the subtotal above it, or one digit and far more than it
        if not change and any(c != best[0] and (abs(c - best[0]) < 0.15 * best[0] or len(paid) == 1 and c in cards) for c, _, _ in paid):
            return None, False  # paid by card, so what was charged is the total: the two were read differently
    return best, False


# ---- company ---------------------------------------------------------------------------------------------------------
_STATES = ("AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|"
           "MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
_STATE_NAMES = ("Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|"
                "Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|"
                "New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|"
                "South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming")
_CITY = re.compile(r"\b(?:" + _STATES + "|" + _STATE_NAMES + r")[.,\s]*\d{5}(?!\d)|,\s*(?:" + _STATES + r")\W*$", re.I)
_ZIP = re.compile(r"\W*\d{5}(?:-\d{4})?\W*$")
_STREET = re.compile(r"^\W*\d+[\-\d]*\s+\W?\w+.*|^(?=.*\d).*\b(?:st|street|ave|avenue|blvd|boulevard|rd|road|hwy|highway|drive|dr|suite|ste|lane|ln|pkwy|parkway|"
                     r"floor)\b\.?\s*(?:[\d#,.]|$)|\bp\.?\s?o\.?\s?box\b|post\s*office\s*box|"
                     r"\b(?:suite|ste|unit|space|bldg|building|apt|room)\b\.?,?\s*#?\s*(?:[a-z]{0,2}-?\d+[a-z]?|[a-z])\W*$", re.I)  # "Hale Building, Space B2"
_CONTACT = re.compile(r"\(?\b\d{3}\)?[\-. ]{1,2}\d{3}[\-. ]\d{4}\b|www\.|@\w|\.com\b|\bfax\b|\bphone\b|\btel\b|\blic", re.I)
_LEGAL = re.compile(r"\b(?:inc|incorporated|llc|l\.l\.c|corp(?:oration)?|ltd|company|co|lp|llp|p\.?a|pllc|associates|services?|group|industries|"
                    r"enterprises|solutions|systems|supply|partners)\b\.?", re.I)
_BUYER = re.compile(r"\b(?:bill(?:ed|ing)?|sold|ship(?:ped)?|invoiced?|deliver(?:ed|y)?|(?<![\w\-])mail(?:ed)?|submitted|prepared|sent)\s*(?:to|for|address)\b|"
                    r"\bcustomer\b|\battn\b|\battention\b|\bclient\b|\bservice\s*(?:address|location|at)\b|\bjob\s*(?:site|location|address)|"
                    r"^\W*(?:to|for|property|recipient|subscriber|location)\W*$|^\W*to:|\bc/o\b", re.I)
_REMIT = re.compile(r"(?:remit(?:tance)?(?:\s*payments?)?\s*to|(?:check|payment)\s*remittance|payable\s*to|checks?\s*to|payments?\s*to|\bthank\s*you\s*for\s*choosing)\b\W*(.*)", re.I)
_THANKS = re.compile(r"\bthank(?:s|\s*you)\s*for\s*(?:shopping|dining|visiting|stopping|staying)\s*(?:at|with|by|in)\b\W*(.*)", re.I)
_ACCOUNT_NAME = re.compile(r"^\W*(?:account\s*name|beneficiary(?:\s*name)?|name\s*on\s*account)\W*$", re.I)
_BANK = re.compile(r"\brouting\b|\bswift\b|\baba\b|\biban\b|\bwir(?:e|ing)\b", re.I)  # a customer's "account name" has none of these beside it
# Words of a heading, a label or a sentence to the reader, never of a seller's name.
_NEVER_NAME = re.compile(r"\binvoice\b|receipt|\bcust\b|\bacct\b|phone|\bfax\b|\btel\b|e-?mail|www|\.com|@|\bhttps?\b|thank|please|customer|manager|description|quantity|\bqty\b|"
                         r"payment|remit|\byour?\b|\bour\b|number|cashier", re.I)
# Words that most often make a heading or a label, and now and then a name: "Order details", but "Total Lawn Care, Inc.".
_LABEL_WORD = re.compile(r"statement|received|\bcharges?\b|\bestimate\b|\bquote\b|proposal|\border\b|\bdate\b|\bpage\b|\btotals?\b|amount|balance|\bdue\b|welcome|\bterms\b|"
                         r"\bdetails?\b|server|information|\baddress\b|\bstatus\b|\bmessage\b|inquiries|instructions|\bshipment\b|\bshipping\b", re.I)
_INCORPORATED = re.compile(r"\b(?:inc|incorporated|llc|l\.l\.c|corp|corporation|ltd|company|co|lp|llp|pllc)\b\.?\W*$", re.I)
# A firm's name as the law has it, wherever it is printed: in a sentence, after a label, in the small print.
_FIRM = re.compile(r"(?<![\w&])((?:[A-Z][\w&'’.\-]*,? (?:(?:&|and|of) )?){1,5}(?:Inc|Incorporated|LLC|L\.L\.C|Corp|Corporation|Ltd|LLP|PLLC)\b\.?)")
_SMALL = {"and", "of", "the", "for", "in", "at", "by", "on", "to", "de", "la", "del", "com", "net", "org"}  # words a name has without a capital
_LINKED = re.compile(r"(?<=[A-Za-z]{3}) [a-z] (?=[A-Z][a-z]{2})")  # "Salt n Pepper": one small letter between two words of a name
# What kind of business it is, alone on the line under its name: "Cedar Grove" above "Restaurant".
_TRADE = re.compile(r"\W*(?:(?:family|bar|pizza|sushi|coffee)\s*(?:&|and)?\s*)?(?:restaurant|cafe|café|grill|grille|bar|bistro|diner|pizzeria|bakery|market|pharmacy|deli|"
                    r"kitchen|tavern|pub|steakhouse|hotel|inn|motel|bookstore|hardware)\W*$", re.I)
# Words that stand alone on a receipt or a form and name no one.
# The same words inside a name: "Cedar Grove Thai Restaurant" says what it is, as "Inc." does.
_TRADES = re.compile(r"\b(?:restaurant|cafe|café|grill|grille|bistro|diner|pizzeria|bakery|market|pharmacy|deli|kitchen|tavern|pub|steakhouse|hotel|inn|motel|bookstore)\b", re.I)
_NO_ONE = re.compile(r"\W*(?:store|sales?|register|summary|merchant|customer|copy|welcome|approved|purchase|cash|credit|debit|visa|change|subtotal|totals?|tax|items?|"
                     r"price|amount|description|qty|quantity|product|discover|mastercard|amex|account|approval|entry|suite|usa|duplicate|reprint|refund|return|from|to|"
                     r"dine(?:\s*in)?|eat\s*in|take\s*(?:out|away)|to\s*go|drive\s*thru|carry\s*out|guest\s*check|void)\W*$", re.I)
_TLD = r"(?:com|net|org|us|biz|info|co)\b"
_WEB = re.compile(r"(?<![@\w.\-])(?:https?://)?((?:[a-z0-9\-]+\.)+)" + _TLD, re.I)
# A mailbox a firm gives its customers, not a person's: its address is the firm's own.
_OFFICE_MAIL = re.compile(r"\b(?:info|sales|billing|accounting|accounts?|ar|office|support|service|contact|admin|invoices?|orders?|hello|help|receivables?|customerservice)"
                          r"@((?:[a-z0-9\-]+\.)+)" + _TLD, re.I)
_EVERYONES = {"gmail", "yahoo", "hotmail", "outlook", "comcast", "aol", "icloud", "msn", "www", "facebook", "twitter", "instagram", "google", "paypal", "linkedin",
              "youtube", "yelp", "bill", "venmo", "square", "squareup", "adobe", "intuit", "quickbooks"}
_SHARED_MAIL = re.compile(r"(?<![\w.])([a-z0-9][a-z0-9._\-]{5,30})@(?:" + "|".join(sorted(_EVERYONES)) + r")\.[a-z]{2,6}\b", re.I)
_TOWN = re.compile(r"\W*([A-Za-z .]{3,30}?),?\s+(?:" + _STATES + r")\b\W*\d{5}", re.I)
_JOINS = re.compile(r"(?:&|,|\band|\bof|\bthe|-)$", re.I)


def _name(text):
    text = re.sub(r"^(?:sold\s*by|seller|from|vendor)\s*:\s*|\s+(?:store|#|no\.?)\s*[:#]?\s*\d+\W*$", "", text.strip(), flags=re.I)
    text = text.strip(" -_.,:;|*'\"~=<>!")
    text = re.sub(r"^[^\w\s(]+(?=[A-Za-z]{3})", "", text)  # "@Hartwell": the mark of a logo read as a character
    text = re.sub(r"(?<=[A-Za-z]{3}),?\s+\d{3,}$", "", text)  # "Lakeside Fuel, 4120": the number of the shop
    return re.sub(r"^(?:[a-z]|[^\w\s]) +| +(?:[a-z]|[^\w\s.])$", "", text)  # a stray mark or letter beside it


def _a_name(text, ocr=False, headed=False):
    """Whether the text can be a seller's name. `headed`: it stands over its street and town, where three capitals are a name too."""
    letters = sum(c.isalpha() for c in text)
    if headed and re.fullmatch(r"[A-Z]{3}", text):
        return True
    if ocr and (_stamp(text) or any(SequenceMatcher(None, text.lower(), w).ratio() >= 0.8 for w in ("invoice", "receipt", "statement"))):
        return False  # a heading or a rubber stamp read a letter short: "INVOIC", "RECEIVE"
    if ocr and (re.search(r"[^\w\s&'’.,\-/()+!]|_", text) or re.search(r"(?<!\S)[a-z](?!\S)", _LINKED.sub(" ", text))):
        return False  # "i£iii#iiq", "olmant t ols": a logo read as marks and loose letters
    if ocr and any(w[0].islower() and w.lower() not in _SMALL for w in re.findall(r"[A-Za-z]{2,}", text)):
        return False  # "Wr Hcw daers", "HALE eee SUMMIT up": a name is printed with capitals, a misread logo seldom is
    solid, parts = len(re.sub(r"\s", "", text)), re.findall(r"[A-Za-z]+", re.sub(r"(?<=[A-Za-z])['’](?=[A-Za-z])", "", text))
    short = [w for w in parts if len(w) <= 2]
    if len(short) > len(parts) / 2 and not (len(parts) > len(short) and len(parts[-1]) >= 4 and all(len(w) == 1 and w.isupper() for w in parts[:len(short)])):
        return False  # "] ni VO I C 2": a picture or large print read as scraps; "J C Hartwell" starts with its initials
    if _NO_ONE.match(text):
        return False
    main = [w for w in parts if len(w) > 3]
    if len(main) >= 2 and sum(w[0].isupper() for w in main) < 0.6 * len(main):
        return False  # "Good food made with care": a sentence or a slogan, not a name
    return 4 <= letters and letters >= solid * 0.7 and len(text) <= 60 and re.search(r"[aeiouy]", text, re.I) and not re.search(r"[:#]$|[:;=] ", text) \
        and not _NEVER_NAME.search(text) and (not _LABEL_WORD.search(text) or _INCORPORATED.search(text)) and not _STREET.search(text) and not _CITY.search(text) and not dates(text) and not _PHONE.search(text) \
        and not _amounts(text)


def _plain(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _same(a, b):
    """Two readings of one name: one inside the other, the same first words, or nearly the same letters."""
    if len(a) <= 3 or len(b) <= 3:
        return False
    start = next((n for n, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    return a in b or b in a or start >= max(6, min(len(a), len(b)) // 3) or SequenceMatcher(None, a, b, False).ratio() > 0.8


def _site_fits(site, name):
    """A web or email address that carries the name: its words, or the first letters of its words ("hcsupply" for
    Harbor City Supply)."""
    plain, words = _plain(name), [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in ("the", "of", "and", "inc", "llc", "co")]
    if plain in site or site in plain:
        return True
    long = [w for w in words if len(w) >= 5]
    if long and all(w in site for w in long[:2]):
        return True
    return any(len(words) >= 2 and site.startswith("".join(w[0] for w in words[:n]) + words[n]) for n in range(1, len(words)) if len(words[n]) >= 4)


def _payee(text):
    """Who a sentence says to pay: its words up to the end of the sentence or to what else is asked."""
    return re.sub(r"^the\s+", "", re.split(r"(?<!\b[A-Z])\.(?:\s|$)|,?\s+and\s+(?:mail|send|remit|return|include)\b", text)[0], flags=re.I)


def _company(rows):
    first = [r for r in rows if r.page == 0]
    if len(first) < 4:
        return None  # a note or a scrap, not a page with a letterhead
    heights = sorted(r.height for r in first)
    usual, votes, place, joined, named = heights[len(heights) // 2] or 1, _Votes(), 0, set(), set()
    sites = {_plain(m[1]) for r in rows for m in re.finditer(r"(?:www\.|https?://|@)([a-z0-9\-]{3,30})\.[a-z]{2,6}\b", r.text, re.I)}
    sites -= _EVERYONES
    shared = {_plain(m[1]) for r in rows for m in _SHARED_MAIL.finditer(r.text)}  # at a mail service everyone uses, a small firm's name is before the @
    sites |= shared
    own = {_plain(m[1].rstrip(".").split(".")[-1]) for r in rows for web in (_WEB, _OFFICE_MAIL) for m in web.finditer(r.text)}
    own = {k for k in own if len(k) >= 3} - _EVERYONES | shared
    cells = [r.cells(WIDE if r.ocr and len(r.words) <= 8 else 1.3) for r in first]
    labels = [(i, c) for i, row in enumerate(cells) for c in row
              if len(c.text.split()) <= 6 and _BUYER.search(c.text) and not _REMIT.search(c.text)
              and not re.search(r"(?:\b(?:no|num|number|id|po|acct|account|code)|#)\W*$", c.text, re.I)]  # "Customer No." heads a number
    block, buyer_names = set(), []  # the buyer's own name and address: under a "Bill to", or beside it
    for at, b in labels:
        block.add(id(b))
        nearest = lambda c, row=cells[at]: min(row, key=lambda x: abs((x.left + x.right) - (c.left + c.right)) if x.right < c.left or x.left > c.right else -1)  # noqa: E731
        under = [(i, c) for i in range(at + 1, min(at + 6, len(cells))) for c in cells[i]
                 if c.left < b.right + 0.1 and c.right > b.left - 0.03 and nearest(c) is b]
        beside = [(at, c) for c in cells[at] if 0 <= c.left - b.right < 0.12]  # "Customer:  Prairie Schools"
        if (not under or under[0][0] > at + 2) and not beside and len(b.text.split()) <= 3 and "/" not in b.text:
            under = [(i, c) for i in range(max(0, at - 3), min(at + 4, len(cells))) for c in cells[i] if 0 <= c.left - b.right < 0.12]
        under += beside
        last = at
        for i, c in sorted(under, key=lambda x: x[0]):
            if i - last > 2:
                break  # a gap: the block has ended
            last = max(last, i)
            block.add(id(c))
        if not re.search(r"ship|deliver|service|job|location|property", b.text, re.I):
            buyer_names += [_plain(_name(c.text)) for _, c in under[:2] if id(c) in block and _a_name(_name(c.text))][:1]
    where = {}  # where each name was first printed: its row, and from where to where across the page
    everything = [_plain(c.text) for row in cells for c in row if id(c) not in block]
    everything += [_plain(r.text) for r in rows if r.page]

    def add(text, points, cell, i=None, used=None, firm=False, headed=False):
        name = _name(text)
        if not (firm or _a_name(name, cell.ocr, headed)):
            return False
        plain = _plain(name)
        if any(_same(plain, b) for b in buyer_names):
            return False
        if i is not None and any(m and _plain(m[1]) == plain for r in first[i + 1:i + 5] for m in [_TOWN.match(r.text)]):
            return False  # "DAYTON" over "Dayton, OH 45402": which branch it is, not who
        points += 1.0 * bool(_LEGAL.search(name) or _TRADES.search(name)) + 2.0 * any(_site_fits(s, name) for s in sites)
        if len(plain) >= 6:
            points += 0.7 * (sum(plain in t for t in everything) > 1)  # printed again: in the footer, on the stub, on page 2
        at = cell.text.find(name)
        votes.add(plain, points, name, used or cell.used(at, at + len(name)))
        if i is not None:
            where.setdefault(plain, (i, cell.left, cell.right))
        return True
    # The name that is also the page's web address, wherever it is printed: a logo that could not be read leaves it only there.
    for i, row in enumerate(cells):
        for cell in row:
            if id(cell) in block or _BUYER.search(cell.text):
                continue
            for a in range(len(cell.words)):
                for b in range(a + 1, min(a + 5, len(cell.words)) + 1):
                    text = " ".join(w.text for _, w in cell.words[a:b])
                    key = _plain(text)
                    if re.search(r"[.@/]\w", text):
                        continue
                    used = tuple((cell.page, k) for k, _ in cell.words[a:b])
                    if key in own and (len(key) >= 5 or i < 8 and b - a == len(cell.words)):
                        add(text, SITE_POINTS, cell, i, used, firm=True)

    for i, row in enumerate(cells):
        for n, cell in enumerate(row):
            wrapped = re.search(r"\bpayable\W*$", cell.text, re.I) and i + 1 < len(cells) and re.match(r"\W*to\s+(.*)", cells[i + 1][0].text, re.I)
            if wrapped:  # "by check payable" at the end of a line, "to the Harbor Water Authority." on the next
                add(_payee(wrapped[1]), REMIT_POINTS, cells[i + 1][0])
                continue
            if m := _THANKS.search(cell.text):
                if _name(m[1]):
                    add(_payee(m[1]), THANKS_POINTS, cell)
                continue
            if m := _REMIT.search(cell.text):
                if _name(m[1]):
                    add(_payee(m[1]), REMIT_POINTS, cell)
                else:
                    for under in list(_under(first, i, cell))[:1]:
                        add(under.text, REMIT_POINTS, under)
                continue
            if _ACCOUNT_NAME.search(cell.text) and n + 1 < len(row) and any(_BANK.search(r.text) for r in first[max(0, i - 3):i + 4]):
                add(row[n + 1].text, REMIT_POINTS, row[n + 1])  # whose bank account a transfer goes to: the seller's
                joined.add(id(row[n + 1]))
                continue
            if id(cell) in block or id(cell) in joined or n and re.search(r"[:#]$", row[n - 1].text.rstrip()):
                continue
            if n + 1 < len(row) and len(cell.text.split()) <= 3 and _ZIP.match(row[n + 1].text):
                continue  # "Dayton,   45402": a town before its zip code, the state between them not read
            sure = sum(w.confidence for _, w in cell.words) / len(cell.words)  # a logo is read a little differently each time, and still read
            if sure < 0.55:
                continue
            points = max(-1.0, 2.0 - 0.25 * place) + (min(2.0, max(0, 1.5 * (cell.height / usual - 1))) if place <= 5 and (sure >= 0.8 or not cell.ocr) else 0) + sure
            above = [c for r in cells[max(0, i - (6 if cell.ocr else 2)):i] for c in r if c.left < cell.right and c.right > cell.left]
            if any(_STREET.search(c.text) or _CITY.search(c.text) for c in above):
                points -= 1.5  # a name comes before its address
            elif any(id(c) in named for c in above):
                points -= 1.0  # and the line under a name is more often its street, its town or its motto
            follows = [c for r in cells[i + 1:i + 4] for c in r if c.left < cell.right + 0.02 and c.right > cell.left - 0.02]
            # A name printed over two lines: "Cedarline Lawn &" above "Landscaping, Inc".
            text, used = cell.text, None
            if not _a_name(_name(text), cell.ocr) and (m := _FIRM.search(text)) and len(m[1]) >= 0.8 * len(text.strip()):
                text, used = m[1], cell.used(m.start(1), m.end(1))  # "4 Hartwell Supply, Inc.": a firm's name with a stray mark beside it
            below = next((c for c in follows if c in cells[i + 1] and _a_name(_name(c.text))), None) if i + 1 < len(cells) else None
            if below and _a_name(_name(f"{text} {below.text}")) and below.words[0][1].box[1] - cell.words[0][1].box[3] < 1.2 * cell.height \
                    and len(below.text.split()) <= 4 and len(text.split()) <= 5 and not _CONTACT.search(below.text) \
                    and (_JOINS.search(text.strip()) or _LEGAL.search(below.text) and not _LEGAL.search(text)
                         or _TRADE.match(below.text) and not _TRADE.search(text)
                         or len(below.text.split()) <= 3 and _TRADES.search(below.text.split()[-1]) and not _TRADES.search(text)):
                text, used = f"{text} {below.text}", cell.used(0, len(cell.text)) + below.used(0, len(below.text))
                follows = [c for c in follows if c not in cells[i + 1]]
                joined.add(id(below))
            # A line of an address read from pixels with wide gaps is cut into parts: "3372  State St" is still a street.
            lines = [r for r in first[i + 1:i + 4] if r.ocr and len(r.words) <= 7 and r.left < cell.right + 0.02 and r.right > cell.left - 0.02]
            points += 1.0 * any(_STREET.search(c.text) or _CITY.search(c.text) for c in follows[:3])
            # At the head of the page, with its street and then its town under it: a letterhead, whatever the size of its print.
            logo = any(c.height > 1.3 * cell.height for r in cells[max(0, i - 2):i] for c in r if c.left < cell.right and c.right > cell.left)
            headed = place <= 4 and not logo and any(_STREET.search(c.text) for c in follows[:2] + lines[:1]) and any(_CITY.search(c.text) for c in follows[1:4] + lines[1:3])
            points += HEADED * headed
            points -= 0.5 * (cell.ocr and sure < 0.9)  # read with doubt: a letter of it is wrong about as often as not
            points -= 0.8 * (len(text.split()) > 6) + 1.0 * (len(row) >= 4)
            points -= 1.5 * any(_amounts(c.text) for c in row[n + 1:])  # a line of what was sold, its price at the end
            points -= 1.0 * bool(n + 1 < len(row) and _PHONE.match(row[n + 1].text.strip()))  # "Springfield office  (217) 555-0142"
            if add(text, points, cell, i, used, headed=headed and sure >= 0.8):
                named.add(id(cell))
            if not _BUYER.search(cell.text):
                for m in _FIRM.finditer(cell.text):
                    before = cell.text[:m.start()]
                    if _plain(m[1]) != _plain(_name(text)) and not re.search(r"(?:\bc/?o|\bto|\bfor|rec'?d|received|\bwith)\W*$", before, re.I) and not _stamp(m[1]):
                        add(m[1], FIRM_POINTS, cell, used=cell.used(m.start(1), m.end(1)), firm=True)
        place += sum(c.isalpha() for c in first[i].text) >= 3
    # "Cedarline Landscape" and "Cedarline Landscape Systems, Inc" are one answer, so they do not compete.
    ranked = sorted(votes.points, key=lambda k: -votes.points[k])
    words = lambda k: {w for w in re.findall(r"[a-z]{4,}", votes.shown[k][0].lower())}  # noqa: E731
    for key in ranked[1:]:
        part = words(ranked[0]) and words(key) and (words(ranked[0]) <= words(key) or words(key) <= words(ranked[0]))
        if _same(key, ranked[0]) or part:
            votes.points[ranked[0]] += 0.5
            fuller = key.startswith(ranked[0]) or ranked[0] in key or words(ranked[0]) < words(key)
            if fuller and len(votes.shown[key][0].split()) <= 6 and (votes.points[key] >= LEAST["company"] or _INCORPORATED.search(votes.shown[key][0])):
                votes.shown[ranked[0]] = votes.shown[key]  # the name in full, not the word in the logo
            del votes.points[key]
    # The line under a name is its motto or what it sells: part of the same letterhead, so no rival to it.
    if ranked and ranked[0] in where:
        i, left, right = where[ranked[0]]
        for key in ranked[1:]:
            j, a, b = where.get(key, (-1, 0, 0))
            if key in votes.points and 0 < j - i <= 2 and a < right and b > left:
                del votes.points[key]
    return votes.best(LEAD["company"], LEAST["company"])


def claims(name):
    """The detail that a line's own label says it holds: "total" for `amount_due`, "date" for `invoice_date`, "invoice_number"
    for `invoice_no`, or None."""
    text = name.replace("_", " ")
    if _TOTAL.search(text) and not _NOT_TOTAL.search(text) and not _TAX.search(text):
        return "total"
    if _DATE_LABEL.search(text) and not _OTHER_DATE.search(text):
        return "date"
    for kind, _, label in _NUMBER_LABELS:
        if label.fullmatch(text):
            return f"{kind}_number"
    return "company" if re.fullmatch(r"company|vendor|seller|supplier|merchant|payee|store", text) else None


def agrees(kind, value, found):
    """Whether a line's value and the detail reasoned from the whole page say the same thing."""
    value, found = _repair(value), _repair(found)
    if kind == "total":
        return bool({c for c, _, _ in _amounts(value)} & {c for c, _, _ in _amounts(found)})
    if kind == "date":
        return bool({d for d, _, _ in dates(value)} & {d for d, _, _ in dates(found)})
    if kind.endswith("_number"):
        return re.sub(r"\W", "", value).upper() == re.sub(r"\W", "", found).upper()
    return _same(_plain(value), _plain(found))


def _doubt(name, pages, words, lead, vouched=True):
    """Why an answer may be wrong, one of DOUBTS, or "" when nothing speaks against it."""
    used = [pages[p].words[i] for p, i in words]
    agree, sure = min((w.agree for w in used), default=1), min((w.confidence for w in used), default=1)
    if not vouched and agree < AGREED_ALONE:
        return "nothing-confirms-it"
    if agree < AGREED[name]:
        return "readings-differ"
    if sure < CLEAR[name]:
        return "hard-to-read"
    return "close-call" if lead < CLOSE[name] else ""


def find(pages, today=None):
    """The details found, each at most once, and what makes one doubtful."""
    rows, out = _rows(pages), []
    if not rows:
        return out
    if got := _company(rows):
        out.append(Detail("company", got[1], got[2], _doubt("company", pages, got[2], got[3])))
    if got := _date(rows, today or datetime.date.today()):
        text = got[1] if re.search("[A-Za-z]", got[1]) else re.sub(r" ?([/.\-]) ?", r"\1", got[1])  # "21/ 10/2026": read with a gap in it
        out.append(Detail("date", re.sub(r"(?<=\d,)[\s.\-]+(?=\d{2,4}$)", " ", re.sub("[’‘`´]", "'", text)), got[2],  # "May 3,-2026"
                          _doubt("date", pages, got[2], got[3])))
    got, vouched = _total(rows)
    if got:
        out.append(Detail("total", _amount_text(got[1]), got[2], _doubt("total", pages, got[2], ALONE, vouched)))
    if (got := _number(rows)) and min(_trust(pages[p].words[i]) for p, i in got[2]) >= SURE_NUMBER:
        out.append(Detail(got[0], got[1], got[2], _doubt("number", pages, got[2], got[3])))
    return out


def a_bill(pages):
    """Whether the pages say they ask for money or show what was paid, or list three amounts or more. Where they do not (a
    letter, a leaflet), a detail that was not found is most likely not there at all."""
    return sum(len(_amounts(row.text)) for row in _rows(pages)) >= 3 or any(_TOTAL.search(row.text) or re.search(_INVOICE + r"|\breceipt\b", row.text, re.I) for row in _rows(pages))


def an_invoice(pages):
    """Whether the pages call themselves an invoice: then a number is expected. Most till receipts have none that matters."""
    return any(re.search(_INVOICE, row.text, re.I) for row in _rows(pages))

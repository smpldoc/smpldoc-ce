"""What type of document this is (docs/TYPES.md), decided as the document is read, before any rule runs.

One question with a small answer: one of eight types, or `document` when it is none of them for sure. On top of that an
operator can name tags of their own, each found by the words printed on the document, and a tag may say which type it is.

It is meant to cost next to nothing: a few patterns over the start of the text that was read anyway, and a plain search
for a tag's words. No network, no model. Pure: the same text always gives the same answer.
"""
from dataclasses import dataclass
import re
from typing import Mapping, Sequence

from . import card

# type -> what it covers, as the portal and the docs say it. The order is the order they are offered in.
TYPES = {
    "bill": "Bills and invoices",
    "receipt": "Receipts",
    "statement": "Bank and account statements",
    "order": "Purchase orders and quotes",
    "delivery": "Delivery notes and packing slips",
    "contract": "Contracts, leases and agreements",
    "resume": "Resumes and CVs",
    "identity": "Passports, licences and other IDs",
    "document": "Anything else",
}
OTHER = "document"
FROM_CARD = {"invoice": "bill", "bill": "bill", "receipt": "receipt", "statement": "statement", "purchase-order": "order",
             "delivery-note": "delivery", "contract": "contract"}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
MAX_TAGS, MAX_MARKERS, MAX_MARKER = 50, 10, 80
START, MAX_TEXT = 4000, 200_000

_SPACES = re.compile(r"\s+")
_LINE = re.IGNORECASE | re.MULTILINE
_RESUME_NAME = re.compile(r"(?:^|[^a-z])(?:cv|resume|résumé|lebenslauf)(?:[^a-z]|$)", re.IGNORECASE)
_RESUME = [re.compile(p, _LINE) for p in (
    r"^\W*(?:(?:work|professional|relevant)\s+)?(?:experience|employment)(?:\s+history)?\W*$|^\W*berufserfahrung\W*$",
    r"^\W*education(?:\s+and\s+training)?\W*$|^\W*ausbildung\W*$|\b(?:BA|BSc|MA|MSc|MBA|PhD)\b",
    r"^\W*(?:(?:key|technical|core)\s+)?skills\W*$|^\W*kenntnisse\W*$",
    r"^\W*(?:references|certifications|languages|profile|summary|objective)\W*$")]
_RESUME_TITLE = re.compile(r"\bcurriculum\s+vitae\b|^\W*(?:resume|résumé|lebenslauf)\W*$", _LINE)
_QUOTE = re.compile(r"\bquotation\b|\bquote\b|\bestimate\b|\bangebot\b|\bdevis\b|\bpresupuesto\b", re.IGNORECASE)
_QUOTE_MORE = re.compile(r"\bvalid\s+(?:until|for)\b|\btotal\b|\bquot(?:e|ation)\s*(?:no|number|#)|\bunit\s+price\b", re.IGNORECASE)
_TENDER = re.compile(r"\bvisa\b|\bmaster\s?card\b|\bamex\b|\bdebit\b|\bcash\b|\bchange\b|\bcontactless\b|\bcard\b|\*{4}\s?\d{4}", re.IGNORECASE)
_TOTAL = re.compile(r"\btotal\b|\bsumme\b|\bamount\b", re.IGNORECASE)
_MONEY = re.compile(r"\d[.,]\d{2}(?!\d)")
SHORT = 200  # a till receipt has few words


@dataclass(frozen=True)
class Tag:
    name: str
    type: str  # the type a document with this tag has, or "" to leave the type alone
    markers: tuple  # every one of them is printed on the document


def validate_tag(name: str, settings: Mapping) -> dict:
    """The settings cleaned, or ValueError with the reason."""
    if not NAME.fullmatch(name or ""):
        raise ValueError("a tag name is lowercase letters, digits and dashes, at most 41")
    if name in TYPES:
        raise ValueError(f"{name!r} is a built-in type: pick another name for the tag")
    if set(settings) - {"type", "markers"}:
        raise ValueError("a tag has a type and markers")
    type_ = settings.get("type") or ""
    if type_ and type_ not in TYPES:
        raise ValueError(f"the type is one of {', '.join(TYPES)}")
    markers = [_SPACES.sub(" ", str(m)).strip() for m in settings.get("markers") or ()]
    markers = [m for m in markers if m]
    if not 1 <= len(markers) <= MAX_MARKERS:
        raise ValueError(f"a tag needs 1 to {MAX_MARKERS} markers: words that are always printed on that document")
    if not all(2 <= len(m) <= MAX_MARKER for m in markers):
        raise ValueError(f"a marker is 2 to {MAX_MARKER} characters")
    return {"type": type_, "markers": markers}


def decide(text: str, *, field_names: Sequence[str] = (), subject: str = "", filename: str = "",
           tags: Sequence[Tag] = ()) -> tuple[str, tuple]:
    """(type, names of the tags found). A tag that says its type wins over the built-in patterns: the operator knows
    their own documents. When two such tags name different types, the first by name decides."""
    text = text or ""
    found = sorted((t for t in _tags(text, tags)), key=lambda t: t.name)
    named = next((t.type for t in found if t.type), "")
    return named or _built_in(text[:START], field_names, subject, filename), tuple(t.name for t in found)


def _tags(text, tags):
    if not tags:
        return
    flat = _SPACES.sub(" ", text[:MAX_TEXT]).casefold()
    for tag in tags[:MAX_TAGS]:
        if tag.markers and all(_printed(m.casefold(), flat) for m in tag.markers):
            yield tag


def _printed(marker, flat) -> bool:
    """Whether the marker is there as whole words. A plain search: an operator's words are never a pattern."""
    at = flat.find(marker)
    while at != -1:
        end = at + len(marker)
        if not (at and flat[at - 1].isalnum() and marker[0].isalnum()) and \
                not (end < len(flat) and flat[end].isalnum() and marker[-1].isalnum()):
            return True
        at = flat.find(marker, at + 1)
    return False


def _built_in(text, field_names, subject, filename) -> str:
    resume = _resume_score(text, filename or subject)
    if resume >= 4:
        return "resume"
    known = FROM_CARD.get(card.classify(text, field_names, subject))
    if known:
        return known
    if resume >= 3:
        return "resume"
    if card.looks_like_identity(text):
        return "identity"
    head = "\n".join([subject] + [line for line in text.splitlines() if line.strip()][:3])
    if _QUOTE.search(head) and _QUOTE_MORE.search(text):
        return "order"
    if _TOTAL.search(text) and _TENDER.search(text) and _MONEY.search(text) and len(text.split()) <= SHORT:
        return "receipt"
    return OTHER


def _resume_score(text, name) -> int:
    return (2 * bool(_RESUME_TITLE.search(text)) + 2 * bool(_RESUME_NAME.search(name)) + sum(bool(p.search(text)) for p in _RESUME)
            if text.strip() else 0)

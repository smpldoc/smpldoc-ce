"""The quick-read card (docs/BUNDLE_FORMAT.md): what a document is, who it is between,
its dates and totals, in a few hundred bytes, so thousands can be searched without reading them.

Made offline from the document's own text and the fields already read from it, by rules in this file
that anyone can read and change. The rule for every part is the same: if it cannot be told for sure,
it is left out. An ambiguous date (03/04/2026), an amount in two currencies or a document that matches
no kind clearly is left out or called `document`, never guessed.

Pure: no I/O, no clock, no randomness. The same input always gives the same card.
"""
import datetime
import json
import re
from typing import Optional, Sequence

CARD_MAX_BYTES = 2048  # the format's limit (bundle.CARD_MAX_BYTES), measured as the writer writes it
MAX_TEXT, MAX_FIELDS, MAX_DATES, MAX_TOTALS, MAX_PARTIES = 20_000, 200, 8, 8, 10
HEAD_LINES = 3  # a kind's word in the first lines or the subject is a heading, and counts double
THRESHOLD = 3  # a kind needs at least this score: more than one passing mention

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_SPACES = re.compile(r"\s+")


def _rx(*patterns):
    return [re.compile(p, re.IGNORECASE | re.MULTILINE) for p in patterns]


# kind -> (strong patterns, 2 points each; weak patterns, 1 point each). Order breaks ties: specific first.
KINDS = {
    "delivery-note": (_rx(r"\bdelivery\s+note\b|\bpacking\s+(?:slip|list)\b|\bdispatch\s+note\b|\blieferschein\w*|"
                          r"\bbon\s+de\s+livraison\b|\balbar[aá]n\b|\bpakbon\b|\bbolla\s+di\s+consegna\b"),
                      _rx(r"\bshipped\b|\bconsignment\b|\breceived\s+by\b|\bpallets?\b|\bcarrier\b")),
    "purchase-order": (_rx(r"\bpurchase\s+order\b|\bbestellung\b|\bbon\s+de\s+commande\b|\borden\s+de\s+compra\b|\binkooporder\b",
                           r"\bp\.?\s?o\.?\s*(?:number|no\b|#)|^po_number$"),
                       _rx(r"\bplease\s+supply\b|\bship\s+to\b|\bordered\b")),
    "receipt": (_rx(r"\breceipt\b|\bquittung\b|\bkassenbon\b|\bre[çc]u\b|\brecibo\b|\bricevuta\b|\bbon\s+de\s+caisse\b",
                    r"\bthank\s+you\s+for\s+(?:your\s+)?(?:purchase|shopping)\b", r"\bchange\s+due\b", r"\bcard\s+ending\b"),
                _rx(r"\bpaid\b|\bcash\b|\bvisa\b|\bmastercard\b")),
    "statement": (_rx(r"\bstatement\b|\bkontoauszug\b|\brelev[ée]\s+de\s+compte\b|\bextracto\b|\brekeningafschrift\b",
                      r"\bopening\s+balance\b|\banfangssaldo\b", r"\bclosing\s+balance\b|\bendsaldo\b"),
                  _rx(r"\bfor\s+the\s+period\b|\btransactions?\b|\bbalance\b")),
    "bill": (_rx(r"\b(?:your|electricity|gas|water|phone|mobile|utility)\s+(?:\w+\s+)?bill\b", r"\bbilling\s+period\b",
                 r"\bmeter\b|\bz[äa]hlerstand\b"),
             _rx(r"\bamount\s+due\b|\bdirect\s+debit\b|\btariff\b")),
    "invoice": (_rx(r"\binvoice\w*|\brechnung\w*|\bfacture\w*|\bfactura\w*|\bfattura\w*|\bfactuur\w*|\bfatura\w*"),
                _rx(r"\bbill\s+to\b|\bdue\s+date\b|\bpayment\s+terms\b|\bvat\b|\bsubtotal\b|\btotal\b|\bmontant\b|\bbetrag\b|\bust\b")),
    "contract": (_rx(r"\bagreement\b|\bcontract\b|\bvertrag\b|\bcontrat\b|\bcontrato\b|\bcontratto\b|\bovereenkomst\b",
                     r"\bhereby\b|\bhiermit\b", r"\bterms\s+and\s+conditions\b", r"\bthe\s+parties\b|\bparties\b"),
                 _rx(r"\bsignature\b|\bsigned\b|\bwitness\b|\bclause\b")),
    "form": (_rx(r"\b(?:application|registration|claim|request|enrolment|enrollment)\s+form\b|\bformular\b|\bformulaire\b|\bformulario\b",
                 r"\bplease\s+complete\b|\bblock\s+capitals\b|\bbitte\s+ausf[üu]llen\b",
                 r"\bdate\s+of\s+birth\b|\bgeburtsdatum\b|\bdate\s+de\s+naissance\b"),
             _rx(r"\btick\b|\bcheck\s+box\b|\bfull\s+name\b")),
    "letter": (_rx(r"^\s*(?:dear|sehr\s+geehrte|liebe|cher|ch[èe]re|estimad[oa]|gentile|beste)\b",
                   r"\byours\s+(?:sincerely|faithfully|truly)\b|\b(?:kind|best|warm)\s+regards\b|\bmit\s+freundlichen\s+gr[üu](?:ß|ss)en\b|"
                   r"\bcordialement\b|\batentamente\b|\bdistinti\s+saluti\b|\bmet\s+vriendelijke\s+groet\b"),
               _rx(r"\bletter\b|\bwe\s+will\s+reply\b")),
}
CATEGORY = {"invoice": "financial", "bill": "financial", "receipt": "financial", "statement": "financial",
            "purchase-order": "financial", "contract": "legal", "delivery-note": "logistics", "letter": "correspondence",
            "form": "other", "document": "other"}
LABEL = {"invoice": "Invoice", "bill": "Bill", "receipt": "Receipt", "statement": "Statement", "contract": "Contract",
         "delivery-note": "Delivery note", "purchase-order": "Purchase order", "letter": "Letter", "form": "Form"}
_IDENTITY = _rx(r"\bpassport\b|\breisepass\b|\bpasseport\b|\bpasaporte\b", r"\bdate\s+of\s+birth\b|\bgeburtsdatum\b",
                r"\bnationality\b|\bstaatsangeh[öo]rigkeit\b", r"\b(?:id|identity|national\s+insurance|social\s+security)\s+(?:card|number)\b",
                r"\bdriving\s+licen[cs]e\b|\bf[üu]hrerschein\b")
ISSUER_KINDS = {"invoice", "bill", "receipt", "statement", "delivery-note", "purchase-order"}

# ---- names of fields -------------------------------------------------------------------------
ISSUER_FIELDS = ("from", "vendor", "supplier", "seller", "issuer", "company", "sender", "lieferant", "fournisseur",
                 "proveedor", "fornitore", "leverancier", "employer", "landlord")
OTHER_PARTY_FIELDS = ("bill_to", "billed_to", "sold_to", "ship_to", "deliver_to", "customer", "buyer", "client", "to",
                      "recipient", "payee", "payer", "kunde", "cliente", "klant", "employee", "tenant", "account_holder")
_NUMBER_NAME = re.compile(r"(?:^|_)(?:number|no|nr|num|nummer|numero|ref|reference|id)$|number|nummer|numero")
_NUMBERED = {"invoice", "receipt", "statement", "order", "po", "contract", "rechnung", "facture", "factura", "fattura"}  # "Invoice: 4471"
_ISSUED_WORDS = {"", "invoice", "issue", "issued", "document", "bill", "statement", "receipt", "facture", "rechnung",
                 "factura", "fattura", "letter", "dated", "datum"}

# ---- currencies ------------------------------------------------------------------------------
CODES = {"USD", "EUR", "GBP", "CHF", "CAD", "AUD", "NZD", "JPY", "CNY", "INR", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF",
         "ZAR", "MXN", "BRL", "SGD", "HKD", "TRY", "ILS", "AED"}
SYMBOLS = {"€": "EUR", "£": "GBP", "$": "USD", "₹": "INR"}
_CODE_IN_VALUE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(CODES)) + r")(?![A-Za-z])", re.IGNORECASE)
_CODE_IN_TEXT = re.compile(r"\b(" + "|".join(sorted(CODES)) + r")\b")
_GROUPING = re.compile(r"[\s'  ]")

# ---- dates -------------------------------------------------------------------------------------
MONTHS = {}
for _n, _names in enumerate([
        "january jan januar janvier enero gennaio januari janeiro ene gen janv jän",
        "february feb februar février fevrier febrero febbraio februari fevereiro févr fevr",
        "march mar märz maerz mars marzo maart março marco mär mrz",
        "april apr avril abril aprile avr",
        "may mai mayo maggio mei maio",
        "june jun juni juin junio giugno junho",
        "july jul juli juillet julio luglio julho juil",
        "august aug août aout agosto augustus ago",
        "september sep sept septembre septiembre settembre setembro set",
        "october oct oktober octobre octubre ottobre outubro okt ott out",
        "november nov novembre noviembre novembro",
        "december dec dezember décembre decembre diciembre dicembre desember dezembro dez déc dic"], 1):
    for _name in _names.split():
        MONTHS[_name] = _n
_ISO = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_DOTTED = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_NUMERIC = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$")
_DAY = re.compile(r"^(\d{1,2})(?:st|nd|rd|th|er|e|º|\.)?$")

# ---- language ------------------------------------------------------------------------------------
STOPWORDS = {
    "en": "the and for you your to of is are with this be will we our thank",
    "de": "der die das und für ihre ihr sie ist wird mit zu den dem vielen ware ein eine",
    "fr": "le les et pour vous votre est sont avec des du une merci seront",
    "es": "el los las y para su por se es con del una gracias le",
    "it": "il lo gli e per vostro è sono con del della una grazie sarà vi",
    "nl": "het een en voor uw u is zijn met van wordt bedankt worden",
    "pt": "o os e para sua seu por com da do uma obrigado será está pela",
}
_STOP = {lang: set(words.split()) for lang, words in STOPWORDS.items()}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def make_card(*, text: str, fields: Sequence[tuple[str, str]], subject: str, fallback_title: str, pages: int,
              scanned: bool = False, hint: str = "", tags: Sequence[str] = ()) -> dict:
    """A card that passes the v1.0 schema and fits in CARD_MAX_BYTES."""
    text = (text or "")[:MAX_TEXT]
    fields = [(str(n), _clean(v)) for n, v in list(fields)[:MAX_FIELDS]]
    kind = classify(text, [n for n, _ in fields], _clean(subject))
    if kind == "document":  # the type found when the document was read (domain/doctype.py), where the format has a word for it
        kind = {"bill": "invoice", "receipt": "receipt", "statement": "statement", "delivery": "delivery-note", "contract": "contract"}.get(hint, kind)
    category = CATEGORY[kind]
    if category == "other" and looks_like_identity(text):
        category = "identity"
    issuer, others = _parties(kind, text, fields)
    parties = _unique(([issuer] if issuer else []) + others)[:MAX_PARTIES]
    dates, totals = _dates(fields), _totals(fields, text)
    number = next((v[:40] for n, v in fields if v and (_NUMBER_NAME.search(n) or (n in _NUMBERED and re.search(r"\d", v)))), "")
    if kind == "document":
        title = fallback_title
    else:
        title = LABEL[kind] + (f" {number}" if number else "") + (f" from {issuer}" if issuer else "")
    recipient = next((p for p in parties if p != issuer), "")
    card = {"kind": kind, "category": category, "title": _clean(title)[:200] or "Untitled document",
            "parties": [p[:200] for p in parties], "dates": dates, "totals": totals, "pages": max(1, int(pages)),
            "language": language(text), "summary": "", "tags": []}
    card["summary"] = _summary(kind, number, issuer, recipient, dates, totals, card["pages"])
    card["tags"] = ([kind, category] if kind != "document" else []) + (["scanned"] if scanned else [])
    card["tags"] += [t for t in dict.fromkeys(tags) if t not in card["tags"]][:15]
    return _fit(card)


def looks_like_identity(text: str) -> bool:
    return sum(bool(p.search(text)) for p in _IDENTITY) >= 2


# ---- kind ----------------------------------------------------------------------------------------
def classify(text: str, field_names: Sequence[str], subject: str = "") -> str:
    """The kind with the highest score, if it reaches THRESHOLD; otherwise "document"."""
    lines = [line for line in text.splitlines() if line.strip()]
    head = "\n".join([subject] + [line for line in lines[:HEAD_LINES] if len(line.strip()) <= 60])  # headings are short
    names = "\n".join(n.replace("_", " ") for n in field_names) + "\n" + "\n".join(field_names)
    body = text[:4000]
    best, best_score = "document", THRESHOLD - 1
    for kind, (strong, weak) in KINDS.items():
        score = sum(2 for p in strong if p.search(body) or p.search(subject))
        score += sum(1 for p in weak if p.search(body))
        if any(p.search(head) for p in strong):
            score += 2
        if any(p.search(names) for p in strong):
            score += 2
        if score > best_score:
            best, best_score = kind, score
    return best


# ---- parties ---------------------------------------------------------------------------------------
def _parties(kind, text, fields):
    issuer = next((v for n, v in fields if n in ISSUER_FIELDS and v), "")
    others = [v for n, v in fields if n in OTHER_PARTY_FIELDS and v]
    if not issuer and kind in ISSUER_KINDS:
        first = next((_clean(line) for line in text.splitlines() if line.strip()), "")
        strong = KINDS[kind][0]
        if (2 <= len(first) <= 80 and ":" not in first and re.search(r"[^\W\d_]", first)
                and not any(p.search(first) for p in strong) and parse_amount(first)[0] is None and parse_date(first) is None):
            issuer = first
    return issuer, others


def _unique(values):
    seen, out = set(), []
    for v in values:
        key = v.casefold()
        if v and key not in seen:
            seen.add(key)
            out.append(v)
    return out


# ---- dates ----------------------------------------------------------------------------------------
def _date_key(name: str) -> Optional[str]:
    if "due" in name.split("_") or name.startswith("due"):
        return "due"
    if name in ("expiry", "expires", "valid_until", "expiry_date", "expiration_date"):
        return "expiry"
    if "date" not in name and name not in ("datum", "dated", "issued"):
        return None
    rest = [t for t in name.split("_") if t not in ("date", "of", "de", "du", "datum")]
    key = "_".join(rest)
    if key in _ISSUED_WORDS or name in ("datum", "dated", "issued"):
        return "issued"
    return key[:32] if re.fullmatch(r"[a-z0-9_]+", key) else None


def _dates(fields):
    out = {}
    for name, value in fields:
        key = _date_key(name)
        if key and key not in out and len(out) < MAX_DATES:
            iso = parse_date(value)
            if iso:
                out[key] = iso
    return out


def parse_date(value: str) -> Optional[str]:
    """YYYY-MM-DD, or None when the value is not a date or could be two different dates."""
    v = _SPACES.sub(" ", (value or "").strip().lower())
    for rx, order in ((_ISO, "ymd"), (_DOTTED, "dmy")):
        m = rx.match(v)
        if m:
            parts = dict(zip(order, (int(x) for x in m.groups()), strict=True))
            return _iso(parts["y"], parts["m"], parts["d"])
    m = _NUMERIC.match(v)
    if m:
        a, b, y = (int(x) for x in m.groups())
        if a > 12 >= b or a == b:
            return _iso(y, b, a)
        if b > 12 >= a:
            return _iso(y, a, b)
        return None  # 03/04/2026: March or April depends on the country, so it is left out
    tokens = [t for t in re.split(r"[\s,\-/]+", v) if t and t not in ("de", "of", "the")]
    if len(tokens) != 3:
        return None
    month = [i for i, t in enumerate(tokens) if t.rstrip(".") in MONTHS]
    if len(month) != 1 or not re.fullmatch(r"\d{4}", tokens[2]):
        return None
    day_token = tokens[1 - month[0]] if month[0] in (0, 1) else None
    d = _DAY.match(day_token or "")
    if not d:
        return None
    return _iso(int(tokens[2]), MONTHS[tokens[month[0]].rstrip(".")], int(d.group(1)))


def _iso(y, m, d):
    if not 1900 <= y <= 2100:
        return None
    try:
        return datetime.date(y, m, d).isoformat()
    except ValueError:
        return None


# ---- totals ----------------------------------------------------------------------------------------
def _total_key(name: str) -> Optional[str]:
    words = name.split("_")
    if "due" in words or "balance" in words or "outstanding" in words:
        return "amount_due"
    if "subtotal" in name or name == "sub_total":
        return "subtotal"
    if set(words) & {"tax", "vat", "gst", "mwst", "tva", "iva", "ust"} or name.endswith("tax"):
        return "tax"
    if words[0] in ("net", "netto", "net_amount"):
        return "net"
    if "total" in name or "gesamt" in name or name in ("amount", "betrag", "montant", "importe", "totale", "bedrag"):
        return "total"
    return None


def _totals(fields, text):
    out, currencies = {}, set()
    for name, value in fields:
        key = _total_key(name)
        if not key or key in out or len(out) >= MAX_TOTALS:
            continue
        amount, currency = parse_amount(value)
        if amount is not None:
            out[key] = amount
            if currency:
                currencies.add(currency)
    if not currencies:
        currencies = {m.group(1) for m in _CODE_IN_TEXT.finditer(text[:4000])}
        currencies |= {code for symbol, code in SYMBOLS.items() if symbol in text[:4000]}
    if out and len(currencies) == 1:
        out = {"currency": currencies.pop(), **out}
    return out


def parse_amount(value: str) -> tuple[Optional[str], Optional[str]]:
    """("1234.56", "EUR") from "1.234,56 €", or (None, ...) when the value is not one plain amount."""
    v = (value or "").strip()
    currency = None
    found = {code for symbol, code in SYMBOLS.items() if symbol in v} | {m.group(1).upper() for m in _CODE_IN_VALUE.finditer(v)}
    if len(found) == 1:
        currency = found.pop()
    v = _CODE_IN_VALUE.sub("", v)
    for symbol in SYMBOLS:
        v = v.replace(symbol, "")
    v = v.replace("US", "", 1) if v.startswith("US") else v
    v = v.strip()
    negative = False
    if v.startswith("(") and v.endswith(")"):
        negative, v = True, v[1:-1].strip()
    if v.startswith("-") or v.endswith("-"):
        negative, v = True, v.strip("-").strip()
    v = _GROUPING.sub("", v)
    if not re.fullmatch(r"[0-9][0-9.,]*", v) or v.endswith((".", ",")):
        return None, currency
    whole, frac = _split_decimal(v)
    if whole is None or not 1 <= len(whole.lstrip("0") or "0") <= 15 or len(frac) > 6:
        return None, currency
    amount = (whole.lstrip("0") or "0") + (f".{frac}" if frac else "")
    return ("-" + amount if negative else amount), currency


def _split_decimal(v):
    """(whole digits, decimal digits) from a number with , or . as grouping or decimal mark."""
    if "," in v and "." in v:
        dec = "," if v.rfind(",") > v.rfind(".") else "."
        grouping = "." if dec == "," else ","
        whole, _, frac = v.rpartition(dec)
        if grouping in frac or not _groups_ok(whole.split(grouping)):
            return None, ""
        return whole.replace(grouping, ""), frac
    for mark in (",", "."):
        if mark in v:
            parts = v.split(mark)
            if len(parts) == 2 and (mark == "." or len(parts[1]) != 3):
                return parts[0], parts[1]  # 12.50, 12,5: a decimal mark (a lone dot always is)
            if _groups_ok(parts):
                return "".join(parts), ""  # 1,234 or 1.234.567: grouping
            return None, ""
    return v, ""


def _groups_ok(parts):
    return 1 <= len(parts[0]) <= 3 and all(len(p) == 3 for p in parts[1:])


# ---- language ----------------------------------------------------------------------------------
def language(text: str) -> str:
    """A BCP 47 code for the commonest language by its short words, or "und" when it is not clear."""
    counts = dict.fromkeys(_STOP, 0)
    for n, m in enumerate(_WORD.finditer(text[:MAX_TEXT].lower())):
        if n >= 3000:
            break
        for lang, words in _STOP.items():
            if m.group() in words:
                counts[lang] += 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    (best, top), (_, second) = ranked[0], ranked[1]
    return best if top >= 4 and top >= second * 1.5 else "und"


# ---- summary and size ----------------------------------------------------------------------------
def _summary(kind, number, issuer, recipient, dates, totals, pages):
    parts = []
    if kind != "document":
        parts.append(LABEL[kind] + (f" {number}" if number else "") + (f" from {issuer}" if issuer else "")
                     + (f" to {recipient}" if recipient else "") + ".")
    for key, label in (("total", "Total"), ("amount_due", "Amount due")):
        if key in totals:
            parts.append(f"{label} {totals[key]}" + (f" {totals['currency']}" if "currency" in totals else "") + ".")
            break
    when = [f"{label} {dates[key]}" for key, label in (("issued", "issued"), ("due", "due")) if key in dates]
    if when:
        parts.append(", ".join(when)[0].upper() + ", ".join(when)[1:] + ".")
    parts.append(f"{pages} page." if pages == 1 else f"{pages} pages.")
    return _clean(" ".join(parts))[:500]


def _size(card) -> int:
    return len((json.dumps(card, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def _fit(card):
    """Shrink, in a fixed order, until the card fits: summary, then the long tail of each list."""
    steps = [lambda c: c.update(summary=c["summary"][:200]), lambda c: c.update(summary=""),
             lambda c: c.update(parties=[p[:60] for p in c["parties"][:4]]),
             lambda c: c.update(title=c["title"][:80]), lambda c: c.update(parties=c["parties"][:2]),
             lambda c: c.update(dates=dict(list(c["dates"].items())[:3]), totals=dict(list(c["totals"].items())[:3])),
             lambda c: c.update(parties=[], tags=c["tags"][:3])]
    for step in steps:
        if _size(card) <= CARD_MAX_BYTES:
            break
        step(card)
    return card


def _clean(value) -> str:
    return _SPACES.sub(" ", _CONTROL.sub(" ", str(value or ""))).strip()

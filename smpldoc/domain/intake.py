"""Turn raw mail bytes into documents. Mail and attachments are data: nothing here runs them."""
import codecs
import email
import re
from dataclasses import dataclass
from email import policy
from html.parser import HTMLParser
from typing import Optional

MAX_HTML = 2_000_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class Part:
    filename: str
    content_type: str
    data: bytes
    kind: str = "attachment"


@dataclass(frozen=True)
class ParsedMail:
    message_id: str
    subject: str
    parts: list


def slug_from_recipient(recipient: str) -> Optional[str]:
    """acme@in.test and Acme+tag@in.test both mean the company `acme`."""
    local, at, _ = recipient.partition("@")
    slug = local.split("+")[0].strip().lower()
    return slug if at and slug else None


def safe_filename(name: str) -> str:
    base = _CONTROL.sub("", (name or "")).replace("\\", "/").split("/")[-1].strip()
    return base[:255] if base and base not in {".", ".."} else "unnamed"


class _Text(HTMLParser):
    """The words a person would see: no scripts, styles or attributes. Table cells stay side by side."""
    BREAKS = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6", "section", "blockquote"}
    HIDDEN = {"script", "style", "head", "title", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in self.HIDDEN
        self.out.append("\n" if tag in self.BREAKS else "   " if tag in ("td", "th") else "")

    def handle_endtag(self, tag):
        self.hidden = max(0, self.hidden - (tag in self.HIDDEN))
        self.out.append("\n" if tag in self.BREAKS and tag != "br" else "")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def html_text(source: str) -> str:
    """An email that has only an HTML version, as many online receipts do, as plain text."""
    parser = _Text()
    parser.feed(source[:MAX_HTML])
    parser.close()
    lines = (line.strip() for line in "".join(parser.out).splitlines())
    return "\n".join(line for line in lines if line)


def _charset(part) -> str:
    try:
        return codecs.lookup(part.get_content_charset() or "utf-8").name
    except LookupError:
        return "utf-8"


def parse_mail(raw: bytes) -> ParsedMail:
    msg = email.message_from_bytes(raw, policy=policy.default)
    parts, body, html = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:  # noqa: S112 - a part that cannot be decoded is left out, not fatal to the email
            continue
        if filename:
            parts.append(Part(safe_filename(filename), part.get_content_type(), data))
        elif part.get_content_type() == "text/plain":
            body.append(data.decode(part.get_content_charset() or "utf-8", errors="replace"))
        elif part.get_content_type() == "text/html":
            html.append(data.decode(_charset(part), errors="replace"))
    text = "\n".join(b for b in body if b.strip()) or "\n".join(t for t in map(html_text, html) if t)
    if text:
        parts.insert(0, Part("body.txt", "text/plain", text.encode(), "body"))
    mid = _CONTROL.sub("", str(msg.get("Message-ID", "") or "")).strip()[:500]
    return ParsedMail(mid, _CONTROL.sub(" ", str(msg.get("Subject", "") or ""))[:500], parts)

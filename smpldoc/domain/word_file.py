"""The text of a Word file (.docx), with the standard library only (docs/TYPES.md). A .docx is a zip with one XML file that
holds the text. The file is untrusted: only that one part is opened, its size is limited before it is unpacked, and a file
that declares its own XML entities is refused. Nothing in it is run. Pure: bytes in, text out."""
import io
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib

PART = "word/document.xml"
MAX_XML, MAX_TEXT = 10_000_000, 256 * 1024
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def is_word(data: bytes) -> bool:
    return data.startswith(b"PK\x03\x04") and PART.encode() in data


def text(data: bytes) -> str:
    """The paragraphs, one a line, table cells side by side. "" for anything that is not a readable .docx."""
    if not is_word(data):
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z, z.open(PART) as f:
            xml = f.read(MAX_XML + 1)
        if len(xml) > MAX_XML or b"\x00" in xml or re.search(rb"<!(?:DOCTYPE|ENTITY)", xml):
            return ""
        root = ET.fromstring(xml)  # noqa: S314 - no DTD, so no entities to expand; size limited above
    except (zipfile.BadZipFile, KeyError, ET.ParseError, zlib.error, RuntimeError, NotImplementedError, EOFError, OSError, ValueError):
        return ""
    out, size = [], 0
    for node in root.iter():
        piece = node.text or "" if node.tag == _W + "t" else {"p": "\n", "br": "\n", "tab": "  ", "tc": "   "}.get(node.tag.removeprefix(_W), "")
        size += len(piece)
        if size > MAX_TEXT:
            break
        out.append(piece)
    return re.sub(r"\n\s*\n+", "\n", "".join(out)).strip()

"""Small PDFs and images for the reader tests, made here in plain Python (and, for pixels, with the
image's own pdftoppm), so the repository holds no binary test files."""
import shutil
import struct
import subprocess
import zlib


def text_pdf(pages, width=612, height=792):
    """A PDF whose pages carry their own text: one list of lines per page, Helvetica 14pt."""
    contents = []
    for lines in pages:
        ops = [b"BT /F1 14 Tf 72 720 Td 18 TL"]
        for line in lines:
            ops.append(b"(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("latin-1") + b") Tj T*")
        ops.append(b"ET")
        contents.append(b"\n".join(ops))
    resources = b"<< /Font << /F1 3 0 R >> >>"
    return _pdf(contents, [resources] * len(pages), [b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"], width, height)


def image_pdf(jpeg, px_w, px_h, width=612, height=792):
    """A PDF with one page that is only a picture (a scan): no text of its own."""
    sof = jpeg.index(b"\xff\xc0")
    space = b"/DeviceGray" if jpeg[sof + 9] == 1 else b"/DeviceRGB"  # components, from the JPEG's own frame header
    image = (b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 "
             b"/Filter /DCTDecode /Length %d >>\nstream\n" % (px_w, px_h, space, len(jpeg)) + jpeg + b"\nendstream")
    content = b"q %d 0 0 %d 0 0 cm /Im1 Do Q" % (width, height)
    return _pdf([content], [b"<< /XObject << /Im1 3 0 R >> >>"], [image], width, height)


def _pdf(contents, resources, shared, width, height):
    n = len(contents)
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(n)) + b"] /Count %d >>" % n,
            3: shared[0]}
    for i, (content, res) in enumerate(zip(contents, resources, strict=True)):
        objs[4 + 2 * i] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources " % (width, height) + res +
                           b" /Contents %d 0 R >>" % (5 + 2 * i))
        objs[5 + 2 * i] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    out, offsets = bytearray(b"%PDF-1.4\n"), {}
    for k in sorted(objs):
        offsets[k] = len(out)
        out += b"%d 0 obj\n" % k + objs[k] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for k in sorted(objs):
        out += b"%010d 00000 n \n" % offsets[k]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def render(pdf, fmt, page=1, dpi=150):
    """One page of a PDF as png, jpeg or pgm bytes, using pdftoppm. None if pdftoppm is not installed."""
    tool = shutil.which("pdftoppm")
    if not tool:
        return None
    flag = {"png": "-png", "jpeg": "-jpeg", "pgm": "-gray"}[fmt]
    args = [tool, "-r", str(dpi), flag, "-f", str(page), "-l", str(page), "-singlefile", "-"]
    if fmt != "pgm":
        args.insert(1, "-gray")
    return subprocess.run(args, input=pdf, capture_output=True, check=True, timeout=60).stdout


def pgm_pixels(pgm):
    """(width, height, bytes) from the binary PGM pdftoppm writes: "P5\n<w> <h>\n255\n" then the pixels."""
    magic, dims, maxval, pixels = pgm.split(b"\n", 3)
    assert magic == b"P5" and maxval == b"255", (magic, maxval)
    w, h = map(int, dims.split())
    return w, h, pixels[:w * h]


def tiff(pages):
    """A multi-page, uncompressed 8-bit grayscale TIFF from [(width, height, pixels), ...]."""
    out = bytearray(b"II*\x00\x00\x00\x00\x00")
    prev_link = 4  # where the offset of the next IFD is written
    for w, h, pixels in pages:
        strip = len(out)
        out += pixels
        if len(out) % 2:
            out += b"\x00"
        ifd = len(out)
        struct.pack_into("<I", out, prev_link, ifd)
        entries = [(256, 4, w), (257, 4, h), (258, 3, 8), (259, 3, 1), (262, 3, 1), (273, 4, strip),
                   (277, 3, 1), (278, 4, h), (279, 4, len(pixels))]
        out += struct.pack("<H", len(entries))
        for tag, typ, value in entries:
            out += struct.pack("<HHI", tag, typ, 1) + (struct.pack("<HH", value, 0) if typ == 3 else struct.pack("<I", value))
        prev_link = len(out)
        out += b"\x00\x00\x00\x00"
    return bytes(out)


def png_claiming(width, height):
    """A PNG header that claims a huge image, with almost no data: a decompression bomb in miniature."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b""))

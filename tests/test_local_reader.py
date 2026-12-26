"""The local reader: Poppler for a PDF's own text and page images, Tesseract for text in pixels.

The parsers are tested everywhere with recorded engine output. The tests that run the real programs
need them installed; CI runs them inside the built image, where they always are."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from smpldoc.adapters import local_reader as lr
from smpldoc.domain import reading as rd
from tests import make_docs

HAVE_ENGINES = all(shutil.which(t) for t in ("pdftotext", "pdftoppm", "tesseract"))
needs_engines = unittest.skipUnless(HAVE_ENGINES or os.environ.get("SMPLDOC_TEST_READER") == "required",
                                    "Poppler and Tesseract are not installed here (CI runs these in the image)")

BBOX = """<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd"><html xmlns="http://www.w3.org/1999/xhtml">
<head>
</head>
<body>
<doc>
  <page width="612.000000" height="792.000000">
    <flow>
      <block xMin="72.0" yMin="61.9" xMax="234.6" yMax="92.9">
        <line xMin="72.0" yMin="61.9" xMax="234.6" yMax="74.9">
          <word xMin="72.0" yMin="61.9" xMax="116.3" yMax="74.9">Invoice</word>
          <word xMin="120.2" yMin="61.9" xMax="171.6" yMax="74.9">number:</word>
          <word xMin="175.5" yMin="61.9" xMax="234.6" yMax="74.9">INV-1042\x07</word>
        </line>
        <line xMin="72.0" yMin="79.9" xMax="205.9" yMax="92.9">
          <word xMin="72.0" yMin="79.9" xMax="120.2" yMax="92.9">A&amp;B</word>
        </line>
      </block>
      <block xMin="72.0" yMin="700" xMax="700" yMax="800">
        <line xMin="72.0" yMin="700" xMax="700" yMax="800">
          <word xMin="-5" yMin="700" xMax="700" yMax="800">Off-page</word>
        </line>
      </block>
    </flow>
  </page>
  <page width="595.0" height="842.0">
  </page>
</doc>
</body>
</html>
"""

TSV = "\n".join("\t".join(map(str, row)) for row in [
    ("level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"),
    (1, 1, 0, 0, 0, 0, 0, 0, 1000, 2000, -1, ""),
    (2, 1, 1, 0, 0, 0, 100, 100, 500, 100, -1, ""),
    (4, 1, 1, 1, 1, 0, 100, 100, 500, 40, -1, ""),
    (5, 1, 1, 1, 1, 1, 100, 100, 200, 40, 96.5, "Total:"),
    (5, 1, 1, 1, 1, 2, 350, 100, 250, 40, 61.25, "9.50"),
    (5, 1, 1, 1, 2, 1, 100, 160, 100, 40, 90, " "),
    (5, 1, 1, 2, 1, 1, 100, 200, 100, 40, 88, "next"),
    (1, 2, 0, 0, 0, 0, 0, 0, 500, 500, -1, ""),
]) + "\n"


class ParseTest(unittest.TestCase):
    def test_pdf_text_pages_with_boxes_as_fractions_and_lines_kept(self):
        pages = lr.parse_bbox(BBOX.encode())
        self.assertEqual([(w, h) for w, h, _ in pages], [(612.0, 792.0), (595.0, 842.0)])
        words = pages[0][2]
        self.assertEqual([w.text for w in words], ["Invoice", "number:", "INV-1042", "A&B", "Off-page"])
        self.assertEqual([(w.block, w.line) for w in words], [(1, 1), (1, 1), (1, 1), (1, 2), (2, 1)])
        self.assertEqual(words[0].box, (round(72 / 612, 4), round(61.9 / 792, 4), round(116.3 / 612, 4), round(74.9 / 792, 4)))
        self.assertEqual(words[4].box[0], 0.0)  # clamped to the page
        self.assertEqual(words[4].box[2:], (1.0, 1.0))
        self.assertEqual({w.confidence for w in words}, {1.0})
        self.assertEqual(pages[1][2], [])

    def test_ocr_pages_with_confidence_and_tesseracts_lines(self):
        pages = lr.parse_tsv(TSV.encode())
        self.assertEqual([(w, h) for w, h, _ in pages], [(1000, 2000), (500, 500)])
        words = pages[0][2]
        self.assertEqual([(w.text, w.confidence) for w in words], [("Total:", 0.965), ("9.50", 0.6125), ("next", 0.88)])
        self.assertEqual(words[1].box, (0.35, 0.05, 0.6, 0.07))
        self.assertEqual(words[0].line, words[1].line)
        self.assertNotEqual(words[1].line, words[2].line)  # another paragraph is another line
        self.assertEqual(pages[1][2], [])

    def test_unreadable_engine_output_is_an_unreadable_file(self):
        for bad in (b"<doc><page width='x'", b"not xml at all"):
            with self.assertRaises(rd.ReadError) as c:
                lr.parse_bbox(bad)
            self.assertEqual(c.exception.code, "unreadable")
        with self.assertRaises(rd.ReadError):
            lr.parse_tsv(b"level\tpage_num\n1\tx\n")

    def test_tiff_pages_are_counted_before_anything_runs(self):
        px = (2, 2, b"\x00" * 4)
        self.assertEqual(lr.tiff_pages(make_docs.tiff([px, px, px])), 3)
        self.assertEqual(lr.tiff_pages(make_docs.tiff([px])), 1)
        for bad in (b"II*\x00", b"II*\x00\xff\xff\xff\x7f", b"II*\x00\x08\x00\x00\x00\x01"):
            with self.assertRaises(rd.ReadError):
                lr.tiff_pages(bad)

    def test_a_tiff_whose_pages_loop_is_refused(self):
        data = bytearray(make_docs.tiff([(2, 2, b"\x00" * 4)]))
        first = int.from_bytes(data[4:8], "little")
        count = int.from_bytes(data[first:first + 2], "little")
        link = first + 2 + 12 * count
        data[link:link + 4] = first.to_bytes(4, "little")  # the last page points back at the first
        with self.assertRaises(rd.ReadError):
            lr.tiff_pages(bytes(data))

    def test_versions_come_from_the_programs_own_output(self):
        self.assertEqual(lr.version_in(b"pdftotext version 25.03.0\nCopyright"), "25.03.0")
        self.assertEqual(lr.version_in(b"tesseract 5.5.0\n leptonica-1.84.1"), "5.5.0")
        self.assertEqual(lr.version_in(b"nothing"), "unknown")

    def test_a_page_is_rendered_small_enough_whatever_size_it_claims(self):
        self.assertEqual(lr.render_dpi(612, 792), 300)
        self.assertLessEqual(lr.render_dpi(14400, 14400) * 14400 / 72, lr.MAX_SIDE_PX)
        self.assertGreaterEqual(lr.render_dpi(10 ** 9, 1), 1)


class MissingEnginesTest(unittest.TestCase):
    def test_without_the_programs_every_read_is_no_reader(self):
        reader = lr.LocalReader(tempfile.mkdtemp(), which=lambda name: None)
        self.assertEqual(reader.versions(), {})
        with self.assertRaises(rd.ReadError) as c:
            reader.read("pdf", b"%PDF-1.4")
        self.assertEqual(c.exception.code, "no-reader")

    def test_size_is_checked_first(self):
        reader = lr.LocalReader(tempfile.mkdtemp(), max_bytes=10)
        with self.assertRaises(rd.ReadError) as c:
            reader.read("png", b"\x89PNG\r\n\x1a\n" + b"x" * 20)
        self.assertEqual(c.exception.code, "too-large")


class FailingProgramTest(unittest.TestCase):
    def test_what_a_program_wrote_before_it_failed_is_never_kept(self):
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch)
        output = {"pdftotext": BBOX.encode(), "pdftoppm": b"pixels", "tesseract": TSV.encode()}

        def read(kind, data, failing=None):
            """Every program writes good output; the failing one then ends with an error."""
            def run(argv, **kw):
                name = next(a for a in argv if a in output)
                return subprocess.CompletedProcess(argv, int(name == failing), output[name], b"")
            with mock.patch.object(lr.subprocess, "run", run):
                return lr.LocalReader(scratch, which=lambda name: name).read(kind, data)
        for kind, data, used in (("png", b"\x89PNG\r\n\x1a\n", ["tesseract"]),
                                 ("pdf", b"%PDF-1.4", ["pdftotext", "pdftoppm", "tesseract"])):
            self.assertEqual(len(read(kind, data).pages), 2, kind)
            for name in used:
                with self.subTest(kind=kind, failing=name), self.assertRaises(rd.ReadError) as c:
                    read(kind, data, failing=name)
                self.assertEqual(c.exception.code, "unreadable")


@needs_engines
class RealEnginesTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch)
        self.reader = lr.LocalReader(self.scratch)
        self.pdf = make_docs.text_pdf([["Invoice number: INV-1042", "Amount due: 1234.56"], ["Ref: A1"]])

    def read(self, kind, data, reader=None):
        r = (reader or self.reader).read(kind, data)
        self.assertEqual(os.listdir(self.scratch), [])  # nothing is left behind
        return r

    def fields(self, reading):
        return {f.name: f.value for f in rd.label_fields(reading)}

    def test_versions_are_known(self):
        v = self.reader.versions()
        self.assertRegex(v["poppler"], r"^\d+\.\d+")
        self.assertRegex(v["tesseract"], r"^\d+\.\d+")

    def test_a_tiff_becomes_a_searchable_pdf_and_is_shown_only_to_a_person(self):
        gray = make_docs.pgm_pixels(make_docs.render(self.pdf, "pgm"))
        tiff = make_docs.tiff([gray])
        made = self.reader.searchable_pdf("tiff", tiff)
        self.assertIn("INV-1042", rd.plain_text(self.read("pdf", made)))
        self.assertEqual([t for t, _ in self.reader.pages("tiff", tiff)], ["image/png"])
        self.assertEqual(self.reader.pictures("tiff", tiff), [])  # what an AI model may be sent: never a TIFF
        self.assertEqual((self.reader.searchable_pdf("pdf", self.pdf), self.reader.searchable_pdf("tiff", b"II*\x00")), (b"", b""))
        self.assertEqual(os.listdir(self.scratch), [])

    def test_a_pdf_with_its_own_text_is_not_ocrd(self):
        r = self.read("pdf", self.pdf)
        self.assertEqual([p.source for p in r.pages], ["pdf-text", "pdf-text"])
        self.assertEqual((r.pages[0].width_pt, r.pages[0].height_pt), (612.0, 792.0))
        self.assertEqual(self.fields(r), {"invoice_number": "INV-1042", "amount_due": "1234.56", "ref": "A1"})
        self.assertEqual([e[:2] for e in r.engines], [("split", "poppler"), ("pdf-text", "poppler")])

    def test_a_scanned_pdf_is_ocrd_page_by_page(self):
        jpeg = make_docs.render(self.pdf, "jpeg", dpi=150)
        r = self.read("pdf", make_docs.image_pdf(jpeg, 1275, 1650))
        self.assertEqual([p.source for p in r.pages], ["ocr"])
        self.assertEqual(self.fields(r).get("invoice_number"), "INV-1042")
        self.assertIn("ocr", [e[0] for e in r.engines])
        for w in r.pages[0].words:
            self.assertTrue(0 <= w.box[0] < w.box[2] <= 1 and 0 <= w.box[1] < w.box[3] <= 1 and 0 <= w.confidence <= 1, w)

    def test_png_and_jpeg(self):
        for kind in ("png", "jpeg"):
            r = self.read(kind, make_docs.render(self.pdf, kind, dpi=150))
            self.assertEqual(len(r.pages), 1, kind)
            self.assertEqual(r.pages[0].source, "ocr")
            self.assertEqual(self.fields(r).get("amount_due"), "1234.56", kind)

    def test_pictures_for_an_ai_reader(self):
        """At most the first 5 pages, drawn to a size a model reads, and nothing left behind."""
        for pages, want in ((2, 2), (7, 5)):
            got = self.reader.pictures("pdf", make_docs.text_pdf([[f"Page {n}"] for n in range(pages)]))
            self.assertEqual(len(got), want)
            for kind, data in got:
                self.assertEqual((kind, data[:8]), ("image/png", b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(max(int.from_bytes(data[16:20]), int.from_bytes(data[20:24])), lr.PICTURE_SIDE_PX)
        self.assertEqual(os.listdir(self.scratch), [])
        self.assertEqual(self.reader.pictures("jpeg", b"\xff\xd8\xff.."), [("image/jpeg", b"\xff\xd8\xff..")])
        for kind, data in (("tiff", b"II*\x00"), ("pdf", b"%PDF-1.4 broken"), ("png", b"x" * (lr.MAX_PICTURE_BYTES + 1))):
            self.assertEqual(self.reader.pictures(kind, data), [], kind)

    def test_a_multi_page_tiff(self):
        # Values long enough that OCR cannot mistake them: "A1" was once read as "Al" (Tesseract 5.5).
        pdf = make_docs.text_pdf([["Invoice number: INV-1042"], ["Order number: ORD-58213"]])
        pages = [make_docs.pgm_pixels(make_docs.render(pdf, "pgm", page=n, dpi=200)) for n in (1, 2)]
        r = self.read("tiff", make_docs.tiff(pages))
        self.assertEqual(len(r.pages), 2)
        self.assertEqual(self.fields(r), {"invoice_number": "INV-1042", "order_number": "ORD-58213"})
        self.assertEqual([e[:2] for e in r.engines], [("ocr", "tesseract")])
        self.assertAlmostEqual(r.pages[0].width_pt, 1700 * 72 / lr.ASSUMED_DPI)

    def test_too_many_pages(self):
        reader = lr.LocalReader(self.scratch, max_pages=1)
        with self.assertRaises(rd.ReadError) as c:
            self.read("pdf", self.pdf, reader)
        self.assertEqual(c.exception.code, "too-many-pages")
        px = (2, 2, b"\xff" * 4)
        with self.assertRaises(rd.ReadError) as c:
            self.read("tiff", make_docs.tiff([px, px]), reader)
        self.assertEqual(c.exception.code, "too-many-pages")

    def test_broken_files_are_unreadable_not_a_crash(self):
        for kind, data in (("pdf", b"%PDF-1.4\nnot really"), ("png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 40),
                           ("jpeg", b"\xff\xd8\xff" + b"\x00" * 40), ("tiff", b"II*\x00\x08\x00\x00\x00\x00\x00")):
            with self.assertRaises(rd.ReadError) as c:
                self.read(kind, data)
            self.assertIn(c.exception.code, {"unreadable"}, kind)

    def test_an_image_that_claims_to_be_huge_hits_the_memory_limit(self):
        with self.assertRaises(rd.ReadError) as c:
            self.read("png", make_docs.png_claiming(60000, 60000))
        self.assertIn(c.exception.code, {"unreadable", "timeout"})

    def test_a_slow_read_is_cut_off(self):
        reader = lr.LocalReader(self.scratch, timeout=0.001)
        with self.assertRaises(rd.ReadError) as c:
            self.read("png", make_docs.render(self.pdf, "png"), reader)
        self.assertEqual(c.exception.code, "timeout")


if __name__ == "__main__":
    unittest.main()

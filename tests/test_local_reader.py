"""The local reader: Poppler for a PDF's own text and page images, Tesseract for text in pixels.

The parsers are tested everywhere with recorded engine output. The tests that run the real programs
need them installed; CI runs them inside the built image, where they always are."""
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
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
# What `tesseract ... -c lstm_choice_mode=2 -c hocr_char_boxes=1 hocr` writes, cut down to two lines of one block.
HOCR = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"
    "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
 <head><title></title><meta name='ocr-system' content='tesseract 5.3.4' /></head>
 <body>
  <div class='ocr_page' id='page_1' title='image "stdin"; bbox 0 0 1000 2000; ppageno 0; scan_res 300 300'>
   <div class='ocr_carea' id='block_1_1' title="bbox 100 100 600 240">
    <p class='ocr_par' id='par_1_1' lang='eng' title="bbox 100 100 600 240">
     <span class='ocr_line' id='line_1_1' title="bbox 100 100 600 140; baseline 0 -5; x_size 40">
      <span class='ocrx_word' id='word_1_1' title='bbox 100 100 300 140; x_wconf 96'>
       <span class='ocrx_cinfo' title='x_bboxes 100 100 190 140; x_conf 99.1'>A</span>
        <span class='ocrx_cinfo' id='lstm_choices_1_1_1'>
         <span class='ocrx_cinfo' id='choice_1_1_1' title='x_confs 97.5'>A</span>
         <span class='ocrx_cinfo' id='choice_1_1_2' title='x_confs 4.25'>4</span>
        </span>
       <span class='ocrx_cinfo' title='x_bboxes 200 100 300 140; x_conf 98.2'>&amp;</span>
        <span class='ocrx_cinfo' id='lstm_choices_1_1_2'>
         <span class='ocrx_cinfo' id='choice_1_1_3' title='x_confs 95'>&amp;</span>
        </span>
      </span>
      <span class='ocrx_word' id='word_1_2' title='bbox 350 100 600 140; x_wconf 61'>
       <span class='ocrx_cinfo' title='x_bboxes 350 100 400 140; x_conf 90'>$</span>
        <span class='ocrx_cinfo' id='lstm_choices_1_2_1'>
         <span class='ocrx_cinfo' id='choice_1_2_1' title='x_confs 94'>$</span>
         <span class='ocrx_cinfo' id='choice_1_2_2' title='x_confs 24'>§</span>
        </span>
       <span class='ocrx_cinfo' title='x_bboxes 410 100 450 140; x_conf 86'>6</span>
        <span class='ocrx_cinfo' id='lstm_choices_1_2_2'>
         <span class='ocrx_cinfo' id='choice_1_2_3' title='x_confs 86'>6</span>
         <span class='ocrx_cinfo' id='choice_1_2_4' title='x_confs 33.33333'>0</span>
         <span class='ocrx_cinfo' id='choice_1_2_5' title='x_confs 79'>8</span>
         <span class='ocrx_cinfo' id='choice_1_2_6' title='x_confs 150'>9</span>
        </span>
       <span class='ocrx_cinfo' title='x_bboxes 460 100 470 140; x_conf 94'>.</span>
        <span class='ocrx_cinfo' id='lstm_choices_1_2_3'>
         <span class='ocrx_cinfo' id='choice_1_2_7' title='x_confs 91'>-</span>
         <span class='ocrx_cinfo' id='choice_1_2_8' title='x_confs 81'>6</span>
        </span>
       <span class='ocrx_cinfo' title='x_bboxes 480 100 600 140; x_conf 94'>5</span>
      </span>
     </span>
     <span class='ocr_caption' id='line_1_2' title="bbox 100 200 200 240">
      <span class='ocrx_word' id='word_1_3' title='bbox 100 200 200 240; x_wconf 88'><strong>next</strong></span>
      <span class='ocrx_word' id='word_1_4' title='bbox 300 200 400 240; x_wconf 90'> </span>
     </span>
    </p>
   </div>
  </div>
  <div class='ocr_page' id='page_2' title='image "stdin"; bbox 0 0 500 500; ppageno 1'>
  </div>
 </body>
</html>
"""


def as_hocr(tsv: str) -> bytes:
    """Tesseract's table of words (TSV) as the hOCR it writes for the same reading, with no choices for the characters."""
    pages = {}
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t")
        left, top, width, height = (int(c) for c in cols[6:10])
        if cols[0] == "1":
            pages[cols[1]] = (width, height, {})
        elif cols[0] == "5":
            text = cols[11].replace("&", "&amp;").replace("<", "&lt;")
            pages[cols[1]][2].setdefault(cols[2], {}).setdefault((cols[3], cols[4]), []).append(
                f"<span class='ocrx_word' title='bbox {left} {top} {left + width} {top + height}; x_wconf {cols[10]}'>{text}</span>")
    out = ['<html xmlns="http://www.w3.org/1999/xhtml"><body>']
    for width, height, blocks in pages.values():
        out.append(f"<div class='ocr_page' title='bbox 0 0 {width} {height}'>")
        for lines in blocks.values():
            out.append("<div class='ocr_carea'><p class='ocr_par'>" + "".join(
                f"<span class='ocr_line'>{''.join(words)}</span>" for words in lines.values()) + "</p></div>")
        out.append("</div>")
    return "\n".join(out + ["</body></html>"]).encode()


def answer(argv, tsv=TSV) -> bytes:
    """What a made-up Tesseract writes for these words, in the form it was asked for."""
    return as_hocr(tsv) if argv[-1] == "hocr" else tsv.encode()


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

    def test_hocr_gives_the_same_words_and_what_else_each_character_could_be(self):
        pages = lr.parse_hocr(HOCR.encode())
        self.assertEqual([(w, h, len(words)) for w, h, words in pages], [(1000, 2000, 3), (500, 500, 0)])
        first, total, after = pages[0][2]
        self.assertEqual((first.text, first.box, first.confidence), ("A&", (0.1, 0.05, 0.3, 0.07), 0.96))
        self.assertEqual((total.text, total.box, total.confidence), ("$6.5", (0.35, 0.05, 0.6, 0.07), 0.61))
        self.assertEqual((first.block, first.line), (total.block, total.line))
        self.assertEqual((after.text, after.block), ("next", first.block))  # a line of another kind, a word in bold
        self.assertNotEqual(after.line, first.line)
        self.assertEqual(first.chars, ())  # "4" at 0.04 for the A is too unlikely to keep: the word has no rivals
        self.assertEqual(total.chars, ((("§", 0.24),),  # surest first, the character itself left out, never above 1
                                       (("9", 1.0), ("8", 0.79), ("0", 0.3333)),
                                       (),  # choices that do not hold the character are another step's
                                       ()))  # and a character may come with none
        self.assertEqual(after.chars, ())
        for words in ([w for _w, _h, ws in lr.parse_tsv(TSV.encode()) for w in ws], [w for _w, _h, ws in lr.parse_bbox(BBOX.encode()) for w in ws]):
            self.assertEqual({w.chars for w in words}, {()})
        same = [[(w.text, w.box, w.block) for w in words] for _w, _h, words in lr.parse_hocr(as_hocr(TSV))]
        self.assertEqual(same, [[(w.text, w.box, w.block) for w in words] for _w, _h, words in lr.parse_tsv(TSV.encode())])

    def test_unreadable_engine_output_is_an_unreadable_file(self):
        for bad in (b"not hocr", b"<html xmlns='http://www.w3.org/1999/xhtml'><div class='ocr_page' title='bbox 0 0 9 9'>"
                    b"<div class='ocr_carea'><span class='ocr_line'><span class='ocrx_word' title='bbox 1 1'>x</span></span></div></div></html>"):
            with self.assertRaises(rd.ReadError) as c:
                lr.parse_hocr(bad)
            self.assertEqual(c.exception.code, "unreadable")
        for bad in (b"<doc><page width='x'", b"not xml at all"):
            with self.assertRaises(rd.ReadError) as c:
                lr.parse_bbox(bad)
            self.assertEqual(c.exception.code, "unreadable")
        with self.assertRaises(rd.ReadError):
            lr.parse_tsv(b"level\tpage_num\n1\tx\n")

    def test_engine_output_that_declares_entities_is_refused(self):
        # Neither program writes one, and a declared entity can stand for any amount of text.
        grown = b'<!DOCTYPE html [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        for parse, body in ((lr.parse_hocr, as_hocr(TSV)), (lr.parse_bbox, BBOX.encode())):
            with self.subTest(parse=parse.__name__):
                self.assertTrue(parse(body))
                with self.assertRaises(rd.ReadError) as c:
                    parse(grown + body[body.index(b"<html"):].replace(b"Total", b"&b;"))
                self.assertEqual(c.exception.code, "unreadable")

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


def word(text, left, top, sure=0.9, line=1, block=1, wide=0.1, high=0.02):
    return rd.Word(text, (left, top, round(left + wide, 4), round(top + high, 4)), sure, block, line)


class PicturePdfTest(unittest.TestCase):
    """A picture is put on a one-page PDF so that Poppler can enlarge and turn it."""
    JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08\x00\x40\x00\x30\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00" + b"\x00" * 12)

    def exif(self, turn):
        tiff = b"II*\x00\x08\x00\x00\x00\x01\x00" + b"\x12\x01\x03\x00\x01\x00\x00\x00" + bytes([turn, 0, 0, 0]) + b"\x00" * 4
        app1 = b"Exif\x00\x00" + tiff
        return self.JPEG[:2] + b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1 + self.JPEG[2:]

    def test_a_jpeg_keeps_its_bytes_and_its_size(self):
        pdf, width, height = lr.picture_pdf("jpeg", self.JPEG)
        self.assertEqual((width, height), (48, 64))
        self.assertTrue(pdf.startswith(b"%PDF-1.4") and pdf.endswith(b"%%EOF"))
        self.assertIn(self.JPEG, pdf)
        self.assertIn(b"/DCTDecode", pdf)
        self.assertIn(b"/MediaBox[0 0 48.000 64.000]", pdf)
        at = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
        self.assertTrue(pdf[at:].startswith(b"xref\n0 6\n"))

    def test_a_quarter_turn_swaps_the_sides_and_a_lean_grows_the_page(self):
        self.assertEqual(lr.picture_pdf("jpeg", self.JPEG, 90)[1:], (64, 48))
        self.assertEqual(lr.picture_pdf("jpeg", self.JPEG, 180)[1:], (48, 64))
        _pdf, width, height = lr.picture_pdf("jpeg", self.JPEG, 10)
        self.assertGreater(width, 48)
        self.assertGreater(height, 64)

    def test_the_turn_a_camera_asks_for_is_made(self):
        self.assertEqual(lr.picture_pdf("jpeg", self.exif(6))[1:], (64, 48))  # 6: turn it a quarter clockwise
        self.assertEqual(lr.picture_pdf("jpeg", self.exif(3))[1:], (48, 64))
        self.assertEqual(lr.picture_pdf("jpeg", self.exif(6), 90)[1:], (48, 64))  # and a turn back undoes it
        self.assertEqual(lr.picture_pdf("jpeg", self.exif(1))[1:], (48, 64))

    def test_four_inks_as_adobe_stores_them_are_turned_the_right_way_round(self):
        inks = self.JPEG.replace(b"\x00\x11\x08\x00\x40\x00\x30\x03", b"\x00\x14\x08\x00\x40\x00\x30\x04")
        pdf = lr.picture_pdf("jpeg", inks)[0]
        self.assertIn(b"/DeviceCMYK", pdf)
        self.assertNotIn(b"/Decode[", pdf)
        adobe = inks[:2] + b"\xff\xee\x00\x0eAdobe\x00d\x00\x00\x00\x00\x00" + inks[2:]
        self.assertIn(b"/DeviceCMYK/Filter/DCTDecode/BitsPerComponent 8/Decode[1 0 1 0 1 0 1 0]", lr.picture_pdf("jpeg", adobe)[0])
        self.assertNotIn(b"/Decode[", lr.picture_pdf("jpeg", self.JPEG[:2] + adobe[2:18] + self.JPEG[2:])[0])  # three colours: as they are

    def test_grey_pixels_and_plain_pngs_fit(self):
        pdf, width, height = lr.picture_pdf("pgm", b"P5\n3 2\n255\n" + bytes(6))
        self.assertEqual((width, height), (3, 2))
        self.assertIn(b"/DeviceGray", pdf)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (7).to_bytes(4, "big") + (5).to_bytes(4, "big") + b"\x08\x02\x00\x00\x00" \
            + b"\x00" * 4 + b"\x00\x00\x00\x03IDATabc" + b"\x00" * 4
        pdf, width, height = lr.picture_pdf("png", png)
        self.assertEqual((width, height), (7, 5))
        self.assertIn(b"/Predictor 15/Colors 3/BitsPerComponent 8/Columns 7", pdf)
        self.assertIn(b"stream\nabc\nendstream", pdf)

    def test_what_does_not_fit_is_left_to_tesseract(self):
        head = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (7).to_bytes(4, "big") + (5).to_bytes(4, "big")
        data = b"\x00" * 4 + b"\x00\x00\x00\x03IDATabc" + b"\x00" * 4
        for name, bad in (("with transparency", head + b"\x08\x06\x00\x00\x00" + data), ("interlaced", head + b"\x08\x02\x00\x00\x01" + data),
                          ("no pixels", head + b"\x08\x02\x00\x00\x00"), ("cut short", b"\x89PNG\r\n\x1a\n"), ("no size", b"\xff\xd8\xff" + b"\x00" * 40),
                          ("cut jpeg", self.JPEG[:24]), ("pgm cut short", b"P5\n3 2\n255\n" + bytes(5)), ("not a pgm", b"P6\n3 2\n255\n")):
            for kind in ("png", "jpeg", "pgm"):
                with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                    lr.picture_pdf(kind, bad)
        with self.assertRaises(ValueError):
            lr.picture_pdf("tiff", b"II*\x00")


def tiff_file(pages, order="<") -> bytes:
    """A TIFF from [{tag: value or values}, ...] with the strips of each page under "strips"; rationals are (top, under)."""
    out, link = bytearray((b"II*\x00" if order == "<" else b"MM\x00*") + b"\x00" * 4), 4
    for page in pages:
        tags, places = dict(page), []
        for strip in tags.pop("strips"):
            places.append(len(out))
            out += strip + b"\x00" * (len(strip) % 2)
        tags.setdefault(273, places)
        entries = []
        for tag, value in sorted(tags.items()):
            many = value if isinstance(value, list) else [value]
            if not many:
                continue
            kind = 5 if isinstance(many[0], tuple) else 3 if tag in (258, 259, 262, 266, 277, 284, 296, 317, 320, 338) else 4
            body = b"".join(struct.pack(order + {3: "H", 4: "I", 5: "II"}[kind], *(v if kind == 5 else (v,))) for v in many)
            if len(body) > 4:
                at = struct.pack(order + "I", len(out))
                out += body + b"\x00" * (len(body) % 2)
                body = at
            entries.append(struct.pack(order + "HHI", tag, kind, len(many)) + body.ljust(4, b"\x00"))
        struct.pack_into(order + "I", out, link, len(out))
        out += struct.pack(order + "H", len(entries)) + b"".join(entries)
        link = len(out)
        out += b"\x00" * 4
    return bytes(out)


class TiffPdfTest(unittest.TestCase):
    GREY = {256: 4, 257: 3, 258: 8, 259: 1, 262: 1, 277: 1, 278: 3, 279: 12, "strips": [bytes(range(12))]}

    def test_each_page_of_a_tiff_is_a_page_of_the_pdf_with_its_pixels_as_they_were(self):
        pdf = lr.tiff_pdf(make_docs.tiff([(4, 3, bytes(range(12))), (2, 2, b"\xff" * 4)]))
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"/Count 2", pdf)
        self.assertIn(b"/MediaBox[0 0 0.960 0.720]", pdf)  # 4 by 3 pixels at 300 to the inch, in points
        self.assertIn(b"/Width 4/Height 3/ColorSpace /DeviceGray/BitsPerComponent 8/Filter/FlateDecode", pdf)
        first = pdf[pdf.index(b">>stream\n", pdf.index(b"/Subtype/Image")) + 9:]
        self.assertEqual(zlib.decompress(first[:first.index(b"\nendstream")]), bytes(range(12)))
        self.assertEqual(lr.tiff_pdf(tiff_file([self.GREY], order=">")).count(b"/Subtype/Image"), 1)  # either byte order

    def test_strips_go_in_as_they_are_stored_one_picture_each_at_the_size_the_tiff_says(self):
        packed = [b"\x03\x00\x01\x02\x03\x03\x04\x05\x06\x07", b"\xfd\x09"]  # PackBits: two rows, then one row of nines
        pdf = lr.tiff_pdf(tiff_file([{**self.GREY, 259: 32773, 278: 2, 279: [10, 2], 282: (100, 1), 283: (50, 1), 296: 2,
                                      "strips": packed}]))
        self.assertIn(b"/MediaBox[0 0 2.880 4.320]", pdf)  # 4 pixels at 100 to the inch, 3 at 50
        self.assertIn(b"/Height 2/ColorSpace /DeviceGray/BitsPerComponent 8/Filter/RunLengthDecode", pdf)
        self.assertIn(packed[0] + b"\x80\nendstream", pdf)  # with the mark that ends a PDF's run lengths
        self.assertIn(b"q 2.880 0 0 2.880 0 1.440 cm /S0 Do Q\nq 2.880 0 0 1.440 0 0.000 cm /S1 Do Q", pdf)  # top strip first
        fax = lr.tiff_pdf(tiff_file([{**self.GREY, 258: 1, 259: 4, 262: 0, 266: 2, 279: 2, "strips": [b"\x01\x80"]}]))
        self.assertIn(b"/BitsPerComponent 1/Filter/CCITTFaxDecode/DecodeParms<</K -1/Columns 4/Rows 3>>", fax)
        self.assertIn(b"stream\n\x80\x01\nendstream", fax)  # bits stored last first are turned round
        self.assertNotIn(b"/Decode[", fax)  # a fax's black is ink
        self.assertIn(b"/DeviceGray/Decode[1 0]", lr.tiff_pdf(tiff_file([{**self.GREY, 262: 0}])))  # white stored as 0
        lzw = lr.tiff_pdf(tiff_file([{**self.GREY, 258: [8, 8, 8], 259: 5, 262: 2, 277: 3, 317: 2, 279: 2, "strips": [b"\x80\x40"]}]))
        self.assertIn(b"/DeviceRGB/BitsPerComponent 8/Filter/LZWDecode/DecodeParms<</Predictor 2/Colors 3/BitsPerComponent 8/Columns 4>>", lzw)
        palette = [n << 8 for n in (1, 2, 3, 4, 5, 6)]  # two colours: the reds, the greens, the blues
        self.assertIn(b"[/Indexed/DeviceRGB 1<010305020406>]",
                      lr.tiff_pdf(tiff_file([{**self.GREY, 258: 1, 262: 3, 320: palette, 279: 3, "strips": [b"\x50\xa0\x50"]}])))

    def test_a_tiff_that_does_not_fit_is_left_to_tesseract(self):
        for why, page in (("tiles", {**self.GREY, 322: 4}), ("16 bits", {**self.GREY, 258: 16}), ("JPEG strips", {**self.GREY, 259: 7}),
                          ("fax group 3", {**self.GREY, 258: 1, 259: 3}), ("see-through", {**self.GREY, 338: 1}),
                          ("too few pixels", {**self.GREY, 279: 11, "strips": [bytes(11)]}), ("no strips", {**self.GREY, 273: [], 279: []}),
                          ("a strip outside the file", {**self.GREY, 273: 1 << 20}), ("no size", {**self.GREY, 256: 0}),
                          ("separate planes", {**self.GREY, 258: [8, 8, 8], 262: 2, 277: 3, 284: 2, 279: 36, "strips": [bytes(36)]}),
                          ("an odd predictor", {**self.GREY, 259: 5, 317: 3}),
                          ("too many strips", {**self.GREY, 257: 600, 278: 1, 279: [4] * 600, "strips": [bytes(4)] * 600})):
            with self.subTest(why=why), self.assertRaises(ValueError):
                lr.tiff_pdf(tiff_file([page]))
        packed = bytes(400)  # strips that are one part of the file many times over would make a PDF many times its size
        with self.assertRaises(ValueError):
            lr.tiff_pdf(tiff_file([{**self.GREY, 259: 5, 257: 8, 278: 1, 273: [8] * 8, 279: [400] * 8, "strips": [packed]}]))
        with self.assertRaises(ValueError):
            lr.tiff_pdf(tiff_file([{**self.GREY, 259: 5, 279: 400, "strips": [packed]}] + [{**self.GREY, 259: 5, 273: 8, 279: 400, "strips": []}] * 3))
        with self.assertRaises(ValueError):  # a size is a whole number of pixels, whatever kind of number the TIFF stores it as
            lr.tiff_pdf(tiff_file([{**self.GREY, 256: (4, 1)}]))
        loop = bytearray(tiff_file([self.GREY]))
        struct.pack_into("<I", loop, len(loop) - 4, struct.unpack_from("<I", loop, 4)[0])
        for bad in (bytes(loop), b"II*\x00\x08\x00\x00\x00\x00\x00", b"II*\x00\xff\xff\xff\x7f", b"II*\x00\x00\x00\x00\x00", b"", b"XX"):
            with self.assertRaises(ValueError):
                lr.tiff_pdf(bad)

    def test_a_tiff_that_fits_is_read_like_a_scanned_pdf_and_any_other_by_tesseract_alone(self):
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch)
        empty = BBOX.replace("<word", "<w").replace("</word>", "</w>").encode()  # the pages of a PDF with no text of its own

        def read(data):
            asked = []

            def run(argv, **kw):
                asked.append((next(a for a in argv if a in ("pdftotext", "pdftoppm", "tesseract")), argv[-1]))
                if asked[-1][0] == "tesseract":
                    return subprocess.CompletedProcess(argv, 0, answer(argv), b"")
                return subprocess.CompletedProcess(argv, 0, empty if asked[-1][0] == "pdftotext" else b"pixels", b"")
            with mock.patch.object(lr.subprocess, "run", run):
                reader = lr.LocalReader(scratch, which=lambda name: name)
                reader._versions = {"poppler": "1", "tesseract": "1"}
                return reader.read("tiff", data), asked
        two = tiff_file([self.GREY, self.GREY])
        got, asked = read(two)
        self.assertEqual([(page.source, [w.text for w in page.words]) for page in got.pages], [("ocr", ["Total:", "9.50", "next"])] * 2)
        self.assertEqual(got.engines, (("ocr", "tesseract", "1"),))  # Poppler only carried the pixels
        self.assertEqual(asked[0][0], "pdftotext")
        self.assertEqual({(name, form) for name, form in asked if name == "tesseract"}, {("tesseract", "hocr")})
        got, asked = read(tiff_file([{**self.GREY, 259: 7}]))  # JPEG strips: not put in a PDF
        self.assertEqual(asked, [("tesseract", "tsv")])
        self.assertEqual([w.text for w in got.pages[0].words], ["Total:", "9.50", "next"])
        self.assertEqual(os.listdir(scratch), [])


class MeasureTest(unittest.TestCase):
    """What the first reading says about the page."""
    def test_quality_counts_letters_read_with_confidence(self):
        self.assertEqual(lr.quality([word("Total", 0.1, 0.1, 0.8), word("x!?", 0.3, 0.1, 0.9), word("unsure", 0.5, 0.1, 0.4)]), 0.8 * 5 + 0.9)
        self.assertEqual(lr.quality([]), 0)

    def test_text_height_is_the_usual_word_in_pixels(self):
        words = [word(f"word{n}", 0.1 * n, 0.1, high=0.02) for n in range(5)] + [word("BIG", 0.1, 0.5, high=0.2)]
        self.assertAlmostEqual(lr.text_height(words, 1000), 20)
        self.assertIsNone(lr.text_height(words[:4], 1000))  # too few to say
        self.assertIsNone(lr.text_height([word("--", 0.1 * n, 0.1) for n in range(9)], 1000))  # nothing with letters

    def test_leaning_lines_are_measured_in_degrees(self):
        def page(drop):
            return [word(f"word{n}", 0.15 * n, 0.1 * line + drop * 0.15 * n, line=line) for line in range(1, 5) for n in range(5)]
        self.assertAlmostEqual(lr.leaning(page(0.0), 1000, 1000), 0.0)
        self.assertAlmostEqual(lr.leaning(page(0.05), 1000, 1000), 2.86, places=1)  # downhill to the right
        self.assertAlmostEqual(lr.leaning(page(-0.05), 1000, 1000), -2.86, places=1)
        self.assertIsNone(lr.leaning(page(0.05)[:10], 1000, 1000))  # two lines are too few
        self.assertIsNone(lr.leaning([word("ab", 0.1 + 0.01 * n, 0.1 * line, line=line, wide=0.01) for line in range(1, 6) for n in range(3)],
                                     1000, 1000))  # short lines say little


class CombineTest(unittest.TestCase):
    """Several readings of one page become one list of words."""
    def texts(self, words):
        return [w.text for w in words]

    def test_one_reading_is_kept_as_it_is(self):
        words = [word("Total", 0.1, 0.1), word("9.50", 0.3, 0.1)]
        self.assertEqual(lr.combine([words]), words)
        self.assertEqual(lr.combine([words, []]), words)
        self.assertEqual(lr.combine([]), [])

    def test_where_readings_differ_the_text_with_most_confidence_behind_it_wins(self):
        base = [word("Total", 0.1, 0.1, 0.9), word("9.56", 0.3, 0.1, 0.7), word("more", 0.5, 0.1, 0.9), word("words", 0.7, 0.1, 0.9)]
        second = [word("Total", 0.1, 0.1, 0.8), word("9.50", 0.3, 0.1, 0.6)]
        third = [word("9.50", 0.301, 0.101, 0.65)]
        got = lr.combine([second, base, third])
        self.assertEqual(self.texts(got), ["Total", "9.50", "more", "words"])  # two readings at 0.6 and 0.65 outweigh one at 0.7
        self.assertEqual(got[1].confidence, 0.65)  # of its surest reading
        self.assertEqual(self.texts(lr.combine([base, second])), ["Total", "9.56", "more", "words"])
        self.assertEqual({(w.block, w.line) for w in got}, {(1, 1)})

    def test_a_word_only_another_reading_found_joins_its_line_or_starts_one(self):
        base = [word("Total", 0.1, 0.1, line=1), word("due", 0.5, 0.1, line=1), word("Thank", 0.1, 0.5, line=2), word("you", 0.3, 0.5, line=2)]
        extra = [word("9.50", 0.3, 0.101, 0.6), word("Subtotal", 0.1, 0.3, 0.7), word("8.00", 0.4, 0.3, 0.7), word("faint", 0.1, 0.8, 0.2)]
        got = lr.combine([base, extra])
        self.assertEqual(self.texts(got), ["Total", "9.50", "due", "Subtotal", "8.00", "Thank", "you"])  # "faint" was too unsure
        self.assertEqual([(w.block, w.line) for w in got], [(1, 1)] * 3 + [(2, 1)] * 2 + [(1, 2)] * 2)
        self.assertEqual(self.texts(lr.combine([base, [word("after", 0.1, 0.8, 0.6)]])), ["Total", "due", "Thank", "you", "after"])

    def test_a_word_across_several_replaces_them_only_when_it_is_surer(self):
        base = [word("$8)", 0.1, 0.1, 0.5, wide=0.05), word(".62", 0.16, 0.1, 0.6, wide=0.05), word("Total", 0.5, 0.1, 0.9), word("paid", 0.7, 0.1, 0.9)]
        whole = word("$81.62", 0.1, 0.1, 0.8, wide=0.11)
        got = lr.combine([base, [whole]])
        self.assertEqual(self.texts(got), ["$81.62", "Total", "paid"])
        self.assertEqual({(w.block, w.line) for w in got}, {(1, 1)})
        unsure = word("$81.62", 0.1, 0.1, 0.5, wide=0.11)
        self.assertEqual(self.texts(lr.combine([base, [unsure]])), ["$8)", ".62", "Total", "paid"])

    def test_the_same_letters_stay_split_the_way_most_readings_split_them(self):
        base = [word("OR", 0.1, 0.1, 0.6, wide=0.04), word("D-58213", 0.145, 0.1, 0.6, wide=0.12), word("Order", 0.5, 0.1, 0.9), word("no", 0.7, 0.1, 0.9)]
        whole = [word("ORD-58213", 0.1, 0.1, 0.9, wide=0.165)]
        self.assertEqual(self.texts(lr.combine([base, whole, whole])), ["ORD-58213", "Order", "no"])  # two sure readings against one
        one = [word("ORD-58213", 0.1, 0.1, 0.5, wide=0.165)]
        self.assertEqual(self.texts(lr.combine([base, one])), ["OR", "D-58213", "Order", "no"])  # one unsure reading is not

    def test_readings_that_split_a_place_the_same_other_way_count_together(self):
        base = [word("$8)", 0.1, 0.1, 0.7, wide=0.05), word(".62", 0.16, 0.1, 0.7, wide=0.05), word("Total", 0.5, 0.1, 0.9), word("paid", 0.7, 0.1, 0.9)]
        whole = [word("$81.62", 0.1, 0.1, 0.5, wide=0.11)]
        self.assertEqual(self.texts(lr.combine([base, whole])), ["$8)", ".62", "Total", "paid"])  # one at 0.5 is not surer than 0.7
        got = lr.combine([base, whole, [word("$81.62", 0.101, 0.1, 0.4, wide=0.11)]])
        self.assertEqual(self.texts(got), ["$81.62", "Total", "paid"])  # two, at 0.5 and 0.4, are
        self.assertEqual((got[0].confidence, got[0].agree, got[0].others), (0.5, round(2 / 3, 4), (("$8) .62", 0.7),)))
        pieces = [word("To", 0.5, 0.1, 0.6, wide=0.04), word("tal", 0.54, 0.1, 0.6, wide=0.06)]
        got = lr.combine([base, pieces, [word("Tota1", 0.5, 0.1, 0.8)]])
        self.assertEqual(self.texts(got), ["$8)", ".62", "Total", "paid"])  # the same letters in two pieces are a vote for "Total"
        self.assertEqual((got[2].agree, got[2].others), (round(2 / 3, 4), (("Tota1", 0.8),)))
        got = lr.combine([base, [word("Tot", 0.5, 0.1, 0.5, wide=0.06)]])
        self.assertEqual(self.texts(got), ["$8)", ".62", "Total", "paid"])
        self.assertEqual(got[2].others, (("Tot", 0.5),))  # a rival that lost is still told

    def test_every_word_says_how_the_readings_agreed(self):
        base = [word("Total", 0.1, 0.1, 0.9), word("9.56", 0.3, 0.1, 0.7), word("more", 0.5, 0.1, 0.9), word("words", 0.7, 0.1, 0.9)]
        second = [word("Total", 0.1, 0.1, 0.8), word("9.50", 0.3, 0.1, 0.6), word("extra", 0.1, 0.5, 0.6)]
        third = [word("9.50", 0.301, 0.101, 0.65), word("mare", 0.5, 0.1, 0.3)]
        got = {w.text: w for w in lr.combine([base, second, third])}
        self.assertEqual((got["Total"].agree, got["Total"].others), (round(2 / 3, 4), ()))  # two of the three readings
        self.assertEqual((got["9.50"].agree, got["9.50"].others), (round(2 / 3, 4), (("9.56", 0.7),)))
        self.assertEqual((got["more"].agree, got["more"].others), (round(1 / 3, 4), (("mare", 0.3),)))
        self.assertEqual((got["words"].agree, got["extra"].agree), (round(1 / 3, 4), round(1 / 3, 4)))
        one = lr.combine([base])
        self.assertEqual({(w.agree, w.others) for w in one}, {(1.0, ())})  # read once: nothing to agree with
        self.assertEqual({(w.agree, w.others) for _w, _h, words in lr.parse_bbox(BBOX.encode()) for w in words}, {(1.0, ())})

    def test_a_word_keeps_what_else_its_characters_could_be_over_the_readings_that_gave_it(self):
        def amount(text, sure, chars=()):
            return rd.Word(text, (0.3, 0.1, 0.4, 0.12), sure, 1, 1, chars=chars)
        first = [word("Total", 0.1, 0.1, 0.9), amount("6.86", 0.7, ((("0", 0.3),), (), (("0", 0.2), ("9", 0.15)), ()))]
        second = [word("Total", 0.1, 0.1, 0.9), amount("6.86", 0.6, ((("0", 0.5), ("8", 0.4)), (), (), (("5", 0.6),)))]
        third = [amount("0.80", 0.5, ((("6", 0.9),), (), (), ()))]
        got = {w.text: w for w in lr.combine([first, second, third])}
        self.assertEqual(got["6.86"].chars, ((("0", 0.5), ("8", 0.4)), (), (("0", 0.2), ("9", 0.15)), (("5", 0.6),)))
        self.assertEqual(got["6.86"].others, (("0.80", 0.5),))  # the choices of a text that lost are not mixed in
        self.assertEqual(got["Total"].chars, ())
        self.assertEqual(lr.combine([first])[1].chars, first[1].chars)


def stripes(degrees, side=120):
    """A small grey drawing of dark lines of "text" on white, turned `degrees` against upright (downhill to the right)."""
    s, c = math.sin(math.radians(degrees)), math.cos(math.radians(degrees))
    rows = bytes(40 if int(y * c - x * s) % 8 < 3 and int(x * c + y * s) % 5 < 3 else 255 for y in range(side) for x in range(side))
    return b"P5\n%d %d\n255\n" % (side, side) + rows


class LineAngleTest(unittest.TestCase):
    """Which way the lines of text run, from the pixels alone."""
    def test_the_angle_of_the_lines_is_found_to_a_quarter_turn(self):
        for degrees in (0, 20, 45, 70):
            with self.subTest(degrees=degrees):
                got = lr.line_angle(stripes(degrees))
                self.assertLessEqual(min(abs(got - degrees), 90 - abs(got - degrees)), 1.5)
        self.assertAlmostEqual(lr.line_angle(stripes(110)), 20, delta=1.5)  # the same lines, seen a quarter turn on

    def test_a_drawing_with_nothing_on_it_says_nothing(self):
        self.assertIsNone(lr.line_angle(b"P5\n50 50\n255\n" + b"\xff" * 2500))
        self.assertIsNone(lr.line_angle(b"P5\n50 50\n255\n" + b"\xff" * 100))  # not the pixels it says
        self.assertIsNone(lr.line_angle(b"not a drawing"))

    def test_a_drawing_larger_than_the_small_one_asked_for_is_not_walked_through(self):
        self.assertIsNotNone(lr.line_angle(stripes(20, 300)))
        self.assertIsNone(lr.line_angle(stripes(20, 900)))  # every pixel is looked at here, in Python: only a small drawing is


class TurnedPageTest(unittest.TestCase):
    """What the reader asks for, with Tesseract's answers made up: nothing here needs the programs."""
    def read(self, answers, lean=0.0, alike=False, slant=None, size=(600, 800), differ=1, numbers=True, specks=0):
        """answers: turn in degrees -> how sure Tesseract is of the words it finds on the page drawn that way.
        alike: every pass reads the same words; otherwise `differ` of the 20 words read differently in each pass.
        numbers: the words have digits in them. specks: how many scraps are read beside the words, without confidence.
        slant: what the small drawing of the page shows. `self.passes` is how many readings were made."""
        asked, self.passes = [], 0

        def draw(zoom, angle, left):
            self.assertGreater(left, 0)
            if zoom < 0.5:  # the small drawing that shows which way the lines run
                return stripes(slant) if slant is not None else b"P5\n9 9\n255\n" + b"\xff" * 81
            asked.append((round(zoom, 2), angle))
            return str(angle).encode()

        def run(argv, timeout, cwd=None, data=None):
            self.passes += 1
            turn = round(float(data.decode()) % 360, 1)
            near = min(answers, key=lambda known: abs(known - turn), default=0)
            sure = answers.get(turn, answers[near] if answers and abs(near - turn) < 5 else 0.1)
            way = "" if alike else "".join(argv[argv.index("--psm") + 1:])[:40]
            rows = [("level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"),
                    (1, 1, 0, 0, 0, 0, 0, 0, 1000, 1000, -1, "")]
            tilt = lean if turn < 1 else 0.0  # once the page is turned by its lean, its lines are level
            rows += [(5, 1, 1, 1, line, n, 100 + 150 * n, 100 * line + round(150 * n * tilt), 120, 28, sure * 100,
                      (f"word{n}" if numbers else "word" + "abcd"[n - 1]) + (way if 4 * (line - 1) + n <= differ else ""))
                     for line in range(1, 6) for n in range(1, 5)]
            rows += [(5, 1, 2, 1, 1 + n // 50, n, 100 + 15 * (n % 50), 700 + 20 * (n // 50), 8, 8, 10, "x") for n in range(specks)]
            self.assertEqual((argv[-1], "lstm_choice_mode=2" in argv, "hocr_char_boxes=1" in argv), ("hocr", True, True))
            return subprocess.CompletedProcess(argv, 0, as_hocr("\n".join("\t".join(map(str, r)) for r in rows)), b"")
        reader = lr.LocalReader(tempfile.mkdtemp(), which=lambda name: name)
        reader._run = run
        size, words = reader._read_pixels(draw, 1.0, 4.0, size)
        return size, words, asked

    def test_a_page_that_reads_well_is_read_as_it_lies(self):
        size, words, asked = self.read({0: 0.9})
        self.assertEqual(size, (600, 800))
        self.assertEqual(len(words), 20)
        self.assertEqual(asked, [(1.0, 0)])  # one size is drawn once, however many passes read it
        self.assertEqual(self.passes, sum(way[4] in ("always", "spare") for way in lr.PASSES))

    def test_a_pass_is_made_only_where_it_can_add_something(self):
        every = len(lr.PASSES)
        _size, _words, asked = self.read({0: 0.9}, differ=6)  # under CLEAR alike, over DOUBT of the numbers in doubt
        self.assertEqual((asked, self.passes), ([(1.0, 0), (0.5, 0), (0.7, 0)], every))  # each size is drawn once
        _size, _words, asked = self.read({0: 0.9}, differ=5)  # unclear print, but few of its numbers are in doubt
        self.assertEqual((asked, self.passes), ([(1.0, 0), (0.7, 0)], every - 2))
        _size, _words, asked = self.read({0: 0.9}, numbers=False)  # clear print; the one number read is in doubt
        self.assertEqual((asked, self.passes), ([(1.0, 0), (0.5, 0)], every - 1))
        self.assertEqual(lr.in_doubt([]), 1.0)  # no number was read: nothing says the numbers were found
        self.assertEqual(lr.in_doubt([word("Total", 0.1, 0.1, 0.9), word("9.50", 0.3, 0.1, 0.9), word("1.25", 0.5, 0.1, 0.4)]), 0.5)

    def test_two_readings_that_agree_on_every_word_are_enough(self):
        calls = []
        _size, words, asked = self.read({0: 0.9}, alike=True)
        self.assertEqual((asked, self.passes), ([(1.0, 0)], 2))  # no third reading, and no smaller drawing
        self.assertEqual({w.agree for w in words}, {1.0})
        reader = lr.LocalReader(tempfile.mkdtemp(), which=lambda name: name)
        reader._run = lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, answer(argv), b"")
        reader._read_pixels(lambda zoom, angle, left: b"", 1.0, 4.0, (1, 1))
        self.assertEqual(len(calls), len(lr.PASSES) - 2)  # three words are too few to call a page settled, or clear
        self.assertEqual(lr.alike([lr.parse_tsv(TSV.encode())[0][2]] * 2), 0.0)

    def test_a_page_that_reads_badly_is_tried_turned_and_the_best_turn_kept(self):
        size, words, asked = self.read({270: 0.9}, differ=6)
        self.assertEqual(size, (800, 600))  # on its side: the sides swap
        self.assertEqual(asked[:3], [(1.0, 0), (1.0, 90), (1.0, 270)])  # read for certain: upside down is not tried
        self.assertEqual({angle for _, angle in asked[3:]}, {270})
        self.assertEqual({w.confidence for w in words}, {0.9})
        size, _words, asked = self.read({180: 0.9}, differ=6)
        self.assertEqual(size, (600, 800))  # upside down: the sides stay where they were
        self.assertEqual(asked[:4], [(1.0, 0), (1.0, 90), (1.0, 270), (1.0, 180)])
        self.assertEqual({angle for _, angle in asked[4:]}, {180})
        self.assertEqual(self.read({})[2][4:], [(1.0, 0), (0.5, 0), (0.7, 0)])  # no turn helped: drawn as it lies again
        _size, _words, asked = self.read({270: 0.8})  # read well, but not for certain: every turn is tried
        self.assertEqual(asked[:4], [(1.0, 0), (1.0, 90), (1.0, 270), (1.0, 180)])

    def test_a_page_covered_in_specks_is_not_tried_turned_when_enough_of_it_reads_for_certain(self):
        _size, words, asked = self.read({0: 0.9}, specks=100)  # a sixth of what was read is words
        self.assertEqual({angle for _, angle in asked}, {0})
        self.assertEqual(sum(w.confidence == 0.9 for w in words), 20)
        _size, _words, asked = self.read({0: 0.8}, specks=100)  # the same page with no word read for certain
        self.assertEqual([angle for _, angle in asked[:4]], [0, 90, 270, 180])
        sure = [word(f"word{n}", 0.1, n / 100, 0.9) for n in range(lr.UPRIGHT)]
        self.assertTrue(lr.upright(sure))
        self.assertFalse(lr.upright(sure[1:] + [word("ab", 0.5, 0.5, 0.99)]))  # a scrap of two letters says nothing

    def test_a_page_at_an_angle_is_tried_the_four_ways_its_lines_can_run(self):
        size, words, asked = self.read({200.0: 0.9}, slant=20)
        turns = [angle for _, angle in asked[:5]]
        self.assertEqual(turns[0], 0)
        for got, want in zip(turns[1:], (20, 110, 290, 200), strict=True):
            self.assertAlmostEqual(got, want, delta=1.5)
        self.assertAlmostEqual(asked[-1][1], 200, delta=1.5)
        self.assertEqual({w.confidence for w in words}, {0.9})
        self.assertAlmostEqual(size[0] / size[1], 1.0)  # the fake drawing is square: the frame around the turned page
        c, s = abs(math.cos(math.radians(asked[-1][1]))), abs(math.sin(math.radians(asked[-1][1])))
        self.assertAlmostEqual(max(size), max(600 * c + 800 * s, 600 * s + 800 * c))
        _size, _words, asked = self.read({}, slant=3)  # nearly upright: only the quarter turns are tried
        self.assertEqual([angle for _, angle in asked[:4]], [0, 90, 270, 180])

    def test_leaning_text_is_straightened(self):
        _size, _words, asked = self.read({0: 0.9}, lean=0.05)
        self.assertEqual(asked[0], (1.0, 0))
        self.assertAlmostEqual(asked[1][1], 2.86, delta=0.1)
        self.assertEqual(len({angle for _, angle in asked[1:]}), 1)

    def test_a_new_drawing_that_reads_much_less_is_not_kept(self):
        _size, words, asked = self.read({0: 0.9, 2.9: 0.6}, lean=0.05, differ=6)  # straightened, the page reads worse (2.86 degrees)
        self.assertAlmostEqual(asked[1][1], 2.86, delta=0.1)
        self.assertEqual({angle for _, angle in asked[2:]}, {0})
        self.assertEqual(max(w.confidence for w in words), 0.9)

    def test_a_pass_that_fails_leaves_the_readings_before_it(self):
        calls = []

        def run(argv, timeout, cwd=None, data=None):
            calls.append(argv)
            if len(calls) > 2:
                raise rd.ReadError("timeout")
            return subprocess.CompletedProcess(argv, 0, answer(argv), b"")
        reader = lr.LocalReader(tempfile.mkdtemp(), which=lambda name: name)
        reader._run = run
        _size, words = reader._read_pixels(lambda zoom, angle, left: b"", 1.0, 4.0, (1, 1))
        self.assertEqual([w.text for w in words], ["Total:", "9.50", "next"])
        self.assertEqual({w.agree for w in words}, {1.0})  # both readings that were made gave them
        with self.assertRaises(rd.ReadError):  # but the first reading must work
            reader._run = mock.Mock(side_effect=rd.ReadError("timeout"))
            reader._read_pixels(lambda zoom, angle, left: b"", 1.0, 4.0, (1, 1))

    def test_all_the_readings_of_a_page_share_one_time_limit(self):
        clock, limits = [0.0], []

        def run(argv, timeout, cwd=None, data=None):
            limits.append(timeout)
            clock[0] += 10  # every reading takes 10 seconds
            return subprocess.CompletedProcess(argv, 0, answer(argv), b"")
        reader = lr.LocalReader(tempfile.mkdtemp(), which=lambda name: name, timeout=100)
        reader._run = run
        with mock.patch.object(lr.time, "monotonic", lambda: clock[0]):
            _size, words = reader._read_pixels(lambda zoom, angle, left: b"", 1.0, 4.0, (1, 1))
            # Each call gets what is left. Once SPEND of the limit is used, only the passes made "always" are started.
            self.assertEqual(limits, [100, 90, 80])
            self.assertEqual([way[4] for way in lr.PASSES[:4]], ["always", "always", "always", "spare"])
            self.assertEqual([w.text for w in words], ["Total:", "9.50", "next"])
            clock[0], reader.timeout = 0.0, 0
            with self.assertRaises(rd.ReadError) as c:
                reader._read_pixels(lambda zoom, angle, left: b"", 1.0, 4.0, (1, 1))
            self.assertEqual(c.exception.code, "timeout")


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
                return subprocess.CompletedProcess(argv, int(name == failing), answer(argv) if name == "tesseract" else output[name], b"")
            with mock.patch.object(lr.subprocess, "run", run):
                return lr.LocalReader(scratch, which=lambda name: name).read(kind, data)
        for kind, data, used in (("png", b"\x89PNG\r\n\x1a\n", ["tesseract"]),
                                 ("pdf", b"%PDF-1.4", ["pdftotext", "pdftoppm", "tesseract"])):
            self.assertEqual(len(read(kind, data).pages), 2, kind)
            for name in used:
                with self.subTest(kind=kind, failing=name), self.assertRaises(rd.ReadError) as c:
                    read(kind, data, failing=name)
                self.assertEqual(c.exception.code, "unreadable")


    def test_a_picture_poppler_cannot_draw_is_left_to_tesseract(self):
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch)
        asked = []

        def run(argv, **kw):
            asked.append(next(a for a in argv if a in ("pdftoppm", "tesseract")))
            return subprocess.CompletedProcess(argv, int(asked[-1] == "pdftoppm"), answer(argv), b"")
        with mock.patch.object(lr.subprocess, "run", run):
            reader = lr.LocalReader(scratch, which=lambda name: name)
            reader._versions = {"poppler": "1", "tesseract": "1"}
            got = reader.read("jpeg", PicturePdfTest.JPEG)
        self.assertEqual(asked, ["pdftoppm", "tesseract"])
        self.assertEqual([w.text for w in got.pages[0].words], ["Total:", "9.50", "next"])
        self.assertEqual(os.listdir(scratch), [])

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1)
        with mock.patch.object(lr.subprocess, "run", slow), self.assertRaises(rd.ReadError) as c:
            reader.read("jpeg", PicturePdfTest.JPEG)
        self.assertEqual(c.exception.code, "timeout")  # too slow is not tried again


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
        self.assertEqual(self.fields(r), {"invoice_number": "INV-1042", "amount_due": "1234.56", "ref": "A1", "total": "1234.56"})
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

    def test_a_small_picture_and_one_on_its_side_are_read(self):
        small = make_docs.render(self.pdf, "jpeg", dpi=75)  # letters 10 pixels high
        r = self.read("jpeg", small)
        self.assertEqual(self.fields(r).get("invoice_number"), "INV-1042")
        self.assertAlmostEqual(r.pages[0].width_pt / r.pages[0].height_pt, 612 / 792, places=2)
        pdf, width, height = lr.picture_pdf("jpeg", make_docs.render(self.pdf, "jpeg", dpi=150), 90)
        sideways = make_docs.render(pdf, "png", dpi=72)
        r = self.read("png", sideways)
        self.assertEqual(self.fields(r).get("amount_due"), "1234.56")
        self.assertAlmostEqual(r.pages[0].width_pt / r.pages[0].height_pt, 612 / 792, places=2)  # upright again
        r = self.read("pdf", make_docs.image_pdf(make_docs.render(pdf, "jpeg", dpi=72), width, height, 792, 612))
        self.assertEqual(self.fields(r).get("amount_due"), "1234.56")
        self.assertEqual((r.pages[0].width_pt, r.pages[0].height_pt), (612, 792))

    def test_a_picture_taken_at_an_angle_is_read(self):
        upright = make_docs.render(self.pdf, "jpeg", dpi=150)
        for angle in (33, 250):
            with self.subTest(angle=angle):
                r = self.read("png", make_docs.render(lr.picture_pdf("jpeg", upright, angle)[0], "png", dpi=72))
                self.assertEqual(self.fields(r).get("invoice_number"), "INV-1042")
                self.assertEqual(self.fields(r).get("amount_due"), "1234.56")
                for w in r.pages[0].words:
                    self.assertTrue(0 <= w.box[0] < w.box[2] <= 1 and 0 <= w.box[1] < w.box[3] <= 1, w)
                    self.assertLess(w.box[3] - w.box[1], 0.05)  # its words lie level again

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
        # Values that OCR cannot mistake: not "A1", which can be read as "Al", or a number with a gap after its letters.
        pdf = make_docs.text_pdf([["Invoice number: INV-1042"], ["Order number: 5821347"]])
        pages = [make_docs.pgm_pixels(make_docs.render(pdf, "pgm", page=n, dpi=200)) for n in (1, 2)]
        r = self.read("tiff", make_docs.tiff(pages))
        self.assertEqual(len(r.pages), 2)
        read = [(w.text, w.confidence, w.agree, w.others) for p in r.pages for w in p.words]  # shown when the fields differ
        self.assertEqual(self.fields(r), {"invoice_number": "INV-1042", "order_number": "5821347"}, read)
        self.assertEqual([e[:2] for e in r.engines], [("ocr", "tesseract")])
        self.assertAlmostEqual(r.pages[0].width_pt, 1700 * 72 / lr.ASSUMED_DPI)
        # A TIFF is drawn by Poppler like a scan, so a page on its side is turned, which Tesseract alone never did.
        lines = ["Invoice number: INV-1042", "Sold to: Harbour Lane Bakery", "Order number: 5821347", "Total due: 1,482.50"]
        w, h, pixels = make_docs.pgm_pixels(make_docs.render(make_docs.text_pdf([lines]), "pgm", dpi=200))
        side = b"".join(pixels[(h - 1 - x) * w + y:(h - 1 - x) * w + y + 1] for y in range(w) for x in range(h))
        r = self.read("tiff", make_docs.tiff([(h, w, side)]))
        self.assertEqual(self.fields(r).get("order_number"), "5821347")
        self.assertGreater(r.pages[0].height_pt, r.pages[0].width_pt)  # upright again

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

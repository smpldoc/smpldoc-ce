"""What was read from a PDF or an image (docs/BUNDLE_FORMAT.md): the file's kind from its first bytes, and
`Name: value` fields from the lines that were read, each pointing at the words it came from."""
import unittest

from smpldoc.domain import reading as rd


def page(*lines, source="ocr", conf=0.9):
    """A page whose words sit on the given lines, one block, left to right."""
    words = []
    for n, line in enumerate(lines):
        for i, text in enumerate(line.split()):
            words.append(rd.Word(text, (0.1 + i * 0.1, 0.1 + n * 0.05, 0.18 + i * 0.1, 0.14 + n * 0.05), conf, 1, n + 1))
    return rd.Page(612, 792, source, tuple(words))


class SniffTest(unittest.TestCase):
    def test_the_kind_comes_from_the_first_bytes(self):
        self.assertEqual(rd.sniff(b"%PDF-1.7\n..."), "pdf")
        self.assertEqual(rd.sniff(b"\n\r %PDF-1.4"), "pdf")  # a little junk before the header is allowed by readers
        self.assertEqual(rd.sniff(b"\x89PNG\r\n\x1a\n...."), "png")
        self.assertEqual(rd.sniff(b"\xff\xd8\xff\xe0..JFIF"), "jpeg")
        self.assertEqual(rd.sniff(b"II*\x00...."), "tiff")
        self.assertEqual(rd.sniff(b"MM\x00*...."), "tiff")

    def test_anything_else_is_not_read(self):
        for data in (b"", b"PK\x03\x04 a zip or a docx", b"GIF89a", b"Invoice: 1\n", b"<html>%PDF-", b"BM bitmap"):
            self.assertEqual(rd.sniff(data), "", data)

    def test_the_sender_cannot_choose_the_kind(self):
        # The content type and the file name are never consulted: there is no argument for them.
        self.assertEqual(rd.sniff(b"Invoice: 1\n"), "")

    def test_each_kind_has_the_content_type_the_bundle_records(self):
        self.assertEqual(rd.CONTENT_TYPE, {"pdf": "application/pdf", "tiff": "image/tiff", "jpeg": "image/jpeg", "png": "image/png"})


class LabelFieldsTest(unittest.TestCase):
    def test_a_label_ending_in_a_colon_gives_a_field_with_its_words_as_evidence(self):
        r = rd.Reading((page("Invoice number: INV-1042", "Amount due: 1234.56", "Thank you"),), ())
        fields = rd.label_fields(r)
        self.assertEqual([(f.name, f.value) for f in fields], [("invoice_number", "INV-1042"), ("amount_due", "1234.56"),
                                                                 ("total", "1234.56")])  # the last from details.py
        self.assertEqual(fields[0].evidence, ((0, 2),))
        self.assertEqual(fields[1].evidence, ((0, 5),))

    def test_confidence_is_the_weakest_word_of_the_value(self):
        words = (rd.Word("Weight:", (0.1, 0.1, 0.2, 0.2), 0.99, 1, 1), rd.Word("12", (0.3, 0.1, 0.4, 0.2), 0.95, 1, 1),
                 rd.Word("lb", (0.5, 0.1, 0.6, 0.2), 0.61, 1, 1))
        (f,) = rd.label_fields(rd.Reading((rd.Page(612, 792, "ocr", words),), ()))
        self.assertEqual((f.name, f.value, f.confidence, f.evidence), ("weight", "12 lb", 0.61, ((0, 1), (0, 2))))

    def test_a_total_the_page_does_not_bear_out_is_kept_from_a_pdf_and_not_from_a_picture(self):
        words = (rd.Word("Total:", (0.1, 0.1, 0.2, 0.2), 0.99, 1, 1), rd.Word("12", (0.3, 0.1, 0.4, 0.2), 0.95, 1, 1),
                 rd.Word("EUR", (0.5, 0.1, 0.6, 0.2), 0.61, 1, 1))
        self.assertEqual(rd.label_fields(rd.Reading((rd.Page(612, 792, "ocr", words),), ())), [])
        (f,) = rd.label_fields(rd.Reading((rd.Page(612, 792, "pdf-text", words),), ()))
        self.assertEqual((f.name, f.value), ("total", "12 EUR"))

    def test_times_urls_and_long_sentences_are_not_labels(self):
        r = rd.Reading((page("Meeting at 10:30 today", "See https://example.com/x", "This sentence is far too long to be a label: no"),), ())
        self.assertEqual(rd.label_fields(r), [])

    def test_a_label_with_nothing_after_it_is_not_a_field(self):
        self.assertEqual(rd.label_fields(rd.Reading((page("Notes:"),), ())), [])

    def test_fields_on_later_pages_point_at_their_page(self):
        r = rd.Reading((page("Nothing here"), page("Ref: A1")), ())
        (f,) = rd.label_fields(r)
        self.assertEqual((f.name, f.value, f.evidence), ("ref", "A1", ((1, 1),)))

    def test_words_on_different_lines_never_join(self):
        words = (rd.Word("Ref:", (0.1, 0.1, 0.2, 0.2), 1.0, 1, 1), rd.Word("A1", (0.1, 0.3, 0.2, 0.4), 1.0, 1, 2))
        self.assertEqual(rd.label_fields(rd.Reading((rd.Page(612, 792, "pdf-text", words),), ())), [])

    def test_there_is_a_limit(self):
        r = rd.Reading((page(*[f"F{i}: v" for i in range(rd.MAX_FIELDS + 20)]),), ())
        self.assertEqual(len(rd.label_fields(r)), rd.MAX_FIELDS)

    def test_lines_are_in_reading_order(self):
        r = rd.Reading((page("Invoice number: INV-1042", "Thank you"),), ())
        self.assertEqual([[w.text for _, w in line] for line in rd.lines(r.pages[0])],
                         [["Invoice", "number:", "INV-1042"], ["Thank", "you"]])


class ReadErrorTest(unittest.TestCase):
    def test_a_read_error_is_permanent_and_carries_only_a_code(self):
        e = rd.ReadError("too-many-pages")
        self.assertTrue(e.permanent)
        self.assertEqual((e.code, str(e)), ("too-many-pages", "too-many-pages"))
        with self.assertRaises(ValueError):
            rd.ReadError("a message with document text in it")


if __name__ == "__main__":
    unittest.main()

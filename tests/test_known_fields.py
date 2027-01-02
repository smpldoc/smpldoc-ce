"""Values from a page as it is laid out (domain/known_fields.py): beside or under a label with no colon."""
import unittest

from smpldoc.domain import known_fields as kf
from smpldoc.domain import reading as rd


def page(*items, size=10):
    """Words placed on a letter page: (x in points, y in points, text)."""
    words = []
    for block, (x, y, text) in enumerate(items):
        for w in text.split():
            width = len(w) * size * 0.5
            words.append(rd.Word(w, (x / 612, y / 792, (x + width) / 612, (y + size) / 792), 0.9, block, 0))
            x += width + size * 0.3
    return rd.Page(612, 792, "ocr", tuple(words))


def found(*items, have=(), kind="", reasoned=False):
    return {f.name: f.value for f in kf.find(rd.Reading((page(*items),), ()), have=have, doc_type=kind, reasoned=reasoned)}


class KnownFieldsTest(unittest.TestCase):
    INVOICE = ((72, 60, "Example Supply Co"), (400, 60, "INVOICE"), (380, 100, "Invoice No."), (480, 100, "4471"),
               (380, 116, "Date"), (480, 116, "12/01/2026"), (380, 132, "Due Date"), (480, 132, "Dec 31, 2026"),
               (72, 230, "Description"), (330, 230, "Qty"), (400, 230, "Unit Price"), (490, 230, "Total"),
               (72, 250, "Carton A4"), (330, 250, "24"), (400, 250, "$40.00"), (490, 250, "$960.00"),
               (400, 310, "Subtotal"), (490, 310, "$1,240.00"), (400, 326, "Sales Tax"), (490, 326, "$10.00"),
               (400, 346, "Total Due"), (490, 346, "$1,250.00"))

    def test_an_invoice_laid_out_in_columns(self):
        self.assertEqual(found(*self.INVOICE), {"invoice_number": "4471", "date": "12/01/2026", "due_date": "Dec 31, 2026",
                                                "subtotal": "$1,240.00", "tax": "$10.00", "amount_due": "$1,250.00"})

    def test_a_row_of_headings_with_the_values_under_them(self):
        self.assertEqual(found((72, 100, "Invoice Number"), (200, 100, "Invoice Date"), (320, 100, "Amount Due"),
                               (72, 114, "INV-9"), (200, 114, "2026-12-01"), (320, 114, "80.00")),
                         {"invoice_number": "INV-9", "invoice_date": "2026-12-01", "amount_due": "80.00"})

    def test_a_column_called_total_is_not_the_total(self):
        self.assertNotIn("total", found((400, 100, "Price"), (490, 100, "Total"), (400, 114, "$5.00"), (490, 114, "$10.00")))

    def test_the_last_total_wins(self):
        self.assertEqual(found((72, 100, "Total $5.00"), (72, 300, "Total $9.00"))["total"], "$9.00")

    def test_a_number_sign_against_the_number(self):
        self.assertEqual(found((72, 100, "Invoice #4471")), {"invoice_number": "4471"})

    def test_what_does_not_look_right_is_left_out(self):
        self.assertEqual(found((72, 100, "Invoice number"), (200, 100, "pending")), {})
        self.assertEqual(found((72, 100, "Total"), (200, 100, "4 items")), {})
        self.assertEqual(found((72, 100, "Due date"), (200, 100, "on receipt")), {})

    def test_the_start_of_a_longer_label_is_not_the_label(self):
        self.assertEqual(found((72, 100, "Date of birth"), (72, 114, "01 JAN 1990")), {})
        self.assertEqual(found((72, 100, "Tax rate"), (200, 100, "8.25")), {})
        self.assertEqual(found((72, 100, "Date Dec 1, 2026"), (72, 120, "Total USD 5.00")), {"date": "Dec 1, 2026", "total": "USD 5.00"})

    def test_a_value_with_a_colon_is_not_given_again_under_its_known_name(self):
        def names(*items):
            reading = rd.Reading((page(*items),), ())
            return [(f.name, f.value) for f in kf.read(reading)]
        self.assertEqual(names((72, 100, "PO number: PO-5390")), [("po_number", "PO-5390")])
        # the document's own number is reasoned from the whole page and given under its own name as well (domain/details.py)
        self.assertEqual(names((72, 100, "Invoice no: 88"), (72, 120, "Total $5.00")),
                         [("invoice_no", "88"), ("total", "$5.00"), ("invoice_number", "88")])
        # another value of the same kind, printed elsewhere, is still given
        self.assertEqual(names((72, 100, "PO number: PO-5390"), (300, 100, "Order number"), (300, 114, "778")),
                         [("po_number", "PO-5390"), ("order_number", "778")])

    def test_a_value_already_read_is_not_read_twice(self):
        self.assertEqual(found((72, 100, "Total $5.00"), have=("total",)), {})

    def test_a_detail_the_page_was_reasoned_about_is_left_to_that_answer(self):
        # The company, date, total and number come from the whole page (domain/details.py), which leaves one out when it
        # is not sure. A known label never puts it back; the values beside those four are still read.
        self.assertEqual(found(*self.INVOICE, reasoned=True), {"due_date": "Dec 31, 2026", "subtotal": "$1,240.00", "tax": "$10.00"})
        receipt = ((230, 60, "Corner Coffee"), (220, 110, "12/03/2026 08:41"), (200, 190, "TOTAL"), (350, 190, "$4.80"))
        self.assertEqual(found(*receipt, kind="receipt", reasoned=True), {})

    def test_every_value_of_a_page_is_the_reasoned_details_and_what_stands_beside_them(self):
        got = {f.name: f.value for f in kf.read(rd.Reading((page(*self.INVOICE),), ()))}
        plain = {f.name: f.value for f in rd.label_fields(rd.Reading((page(*self.INVOICE),), ()))}
        self.assertEqual(got, {**plain, "due_date": "Dec 31, 2026", "subtotal": "$1,240.00", "tax": "$10.00"})

    def test_a_receipt_also_gives_the_shop_and_the_date(self):
        items = ((230, 60, "Corner Coffee"), (240, 80, "18 High Street"), (220, 110, "12/03/2026 08:41"), (200, 190, "TOTAL"), (350, 190, "$4.80"))
        self.assertEqual(found(*items, kind="receipt"), {"merchant": "Corner Coffee", "date": "12/03/2026", "total": "$4.80"})
        self.assertNotIn("merchant", found(*items))

    def test_evidence_points_at_the_words_and_confidence_is_the_lowest(self):
        reading = rd.Reading((page((72, 100, "Total $5.00")),), ())
        (f,) = kf.find(reading)
        self.assertEqual([reading.pages[p].words[i].text for p, i in f.evidence], ["$5.00"])
        self.assertEqual(f.confidence, 0.9)

    def test_plain_text_is_read_the_same_way(self):
        got = kf.find(kf.from_text("Example Shop\n\nInvoice number   A-17\nTotal            $12.00\n"))
        self.assertEqual({f.name: f.value for f in got}, {"invoice_number": "A-17", "total": "$12.00"})


if __name__ == "__main__":
    unittest.main()

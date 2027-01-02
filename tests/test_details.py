"""The company, date, total and number found wherever they are printed (smpldoc/domain/details.py)."""
import dataclasses
import datetime
import unittest

from smpldoc.domain import reading as rd
from smpldoc.domain import details

TODAY = datetime.date(2026, 12, 1)


def page(*rows, conf=0.95, source="pdf-text"):
    """A page from rows of (left edge, text) cells. Each cell is its own block, as Poppler reads columns."""
    words = []
    for n, row in enumerate(rows):
        for c, (left, text) in enumerate(row):
            for i, w in enumerate(text.split()):
                x = left + sum(len(t) + 1 for t in text.split()[:i]) * 0.009
                words.append(rd.Word(w, (x, 0.05 + n * 0.03, x + len(w) * 0.009, 0.065 + n * 0.03), conf, n * 10 + c, 1))
    return rd.Page(612, 792, source, tuple(words))


def found(*rows, **kw):
    return {d.name: d.value for d in details.find((page(*rows, **kw),), TODAY)}


HEAD = ([(0.1, "Harbor Office Supply LLC")], [(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")])


class FindTest(unittest.TestCase):
    def test_values_under_their_headings(self):
        got = found(*HEAD, [(0.1, "Invoice #"), (0.35, "Date"), (0.6, "Amount Due")], [(0.1, "A40718"), (0.35, "05/30/2026"), (0.6, "$2,913.75")])
        self.assertEqual(got, {"company": "Harbor Office Supply LLC", "date": "05/30/2026", "total": "$2,913.75", "invoice_number": "A40718"})

    def test_values_far_to_the_right_of_their_label(self):
        got = found(*HEAD, [(0.1, "Invoice Number:"), (0.6, "58304")], [(0.1, "Invoice Date:"), (0.6, "April 28, 2026")],
                    [(0.1, "Subtotal:"), (0.8, "$1,191.14")], [(0.1, "Sales Tax:"), (0.8, "$86.36")], [(0.1, "Total Due:"), (0.8, "$1,277.50")])
        self.assertEqual((got["invoice_number"], got["date"], got["total"]), ("58304", "April 28, 2026", "$1,277.50"))

    def test_the_total_is_not_the_subtotal_the_tax_or_the_old_balance(self):
        got = found(*HEAD, [(0.1, "Previous Balance"), (0.8, "900.00")], [(0.1, "Subtotal"), (0.8, "100.00")], [(0.1, "Tax"), (0.8, "7.00")],
                    [(0.1, "TOTAL"), (0.8, "107.00")], [(0.1, "CASH"), (0.8, "120.00")], [(0.1, "CHANGE"), (0.8, "13.00")])
        self.assertEqual(got["total"], "107.00")

    def test_a_due_date_is_not_the_date(self):
        got = found(*HEAD, [(0.1, "Due Date"), (0.5, "Date")], [(0.1, "06/29/2026"), (0.5, "05/30/2026")])
        self.assertEqual(got["date"], "05/30/2026")

    def test_the_buyer_is_not_the_company(self):
        got = found([(0.1, "INVOICE")], [(0.1, "Bill To:")], [(0.1, "Prairie Cleaning Services Inc")], [(0.1, "12 Elm Street")],
                    [(0.1, "Please make checks payable to Summit Electric LLC")])
        self.assertEqual(got["company"], "Summit Electric LLC")

    def test_the_invoice_number_comes_before_an_order_number_and_a_phone_is_neither(self):
        got = found(*HEAD, [(0.1, "Order No. 55510")], [(0.1, "Invoice No. 7001")], [(0.1, "Invoice questions? 937-555-0142")])
        self.assertEqual(got["invoice_number"], "7001")
        self.assertNotIn("order_number", got)

    def test_two_equally_likely_answers_give_none(self):
        self.assertNotIn("total", found(*HEAD, [(0.1, "Total"), (0.8, "107.00")], [(0.1, "Total"), (0.8, "106.00")], [(0.1, "Deposit"), (0.8, "500.00")]))

    def test_words_that_give_nothing(self):
        self.assertEqual(details.find((), TODAY), [])
        self.assertEqual(found([(0.1, "Meeting at 10:30 today")], [(0.1, "Bring 2 chairs")]), {})
        self.assertEqual(found([(0.1, "13/45/2026")], [(0.1, "Total")]), {})

    def test_the_words_of_a_value_are_its_evidence(self):
        p = page(*HEAD, [(0.1, "Total Due:"), (0.8, "$1,277.50")])
        (d,) = [d for d in details.find((p,), TODAY) if d.name == "total"]
        self.assertEqual([p.words[i].text for _, i in d.words], ["$1,277.50"])


class CompanyTest(unittest.TestCase):
    def test_a_name_printed_over_two_lines_is_one_name(self):
        got = found([(0.1, "Cedarline Lawn &")], [(0.1, "Landscaping, Inc.")], [(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")],
                    [(0.1, "Invoice No. 7001")])
        self.assertEqual(got["company"], "Cedarline Lawn & Landscaping, Inc")

    def test_the_buyer_beside_its_label_or_named_twice_is_not_the_company(self):
        got = found([(0.1, "Invoice")], [(0.5, "Customer"), (0.62, "Prairie Schools Inc")], [(0.5, "Date"), (0.62, "05/30/2026")],
                    [(0.1, "Remit payment to: Summit Electric LLC")])
        self.assertEqual(got["company"], "Summit Electric LLC")
        got = found([(0.1, "Prairie Schools Inc")], [(0.1, "Bill to")], [(0.1, "Prairie Schools Inc")], [(0.1, "12 Elm Street")],
                    [(0.1, "Total Due"), (0.8, "$15.00")])
        self.assertNotIn("company", got)

    def test_a_customer_number_does_not_start_the_buyer(self):
        got = found([(0.1, "Harbor Office Supply LLC"), (0.6, "Customer No."), (0.8, "19146")], *HEAD[1:], [(0.1, "Total Due"), (0.8, "$15.00")])
        self.assertEqual(got["company"], "Harbor Office Supply LLC")

    def test_the_town_under_the_street_is_not_the_name(self):
        got = found([(0.3, "12 Main Street")], [(0.3, "SPRINGFIELD")], [(0.3, "217-555-0142")], [(0.1, "COFFEE"), (0.8, "3.00")],
                    [(0.1, "TOTAL"), (0.8, "3.00")])
        self.assertNotIn("company", got)

    def test_the_line_under_a_name_does_not_compete_with_it(self):
        rows = ([(0.3, "HARBOR TOOLS")], [(0.3, "LAKESIDE PLAZA")], [(0.3, "12 Main Street")], [(0.3, "217-555-0142")],
                [(0.1, "HAMMER"), (0.8, "9.00")], [(0.1, "TOTAL"), (0.8, "9.00")])
        self.assertEqual(found(*rows)["company"], "HARBOR TOOLS")

    def test_a_slogan_a_heading_and_scraps_of_a_picture_are_not_names(self):
        for text in ("Good food made with care", "CUST #", "Order Details", "] ni VO I C 2", "Company Name: Prairie Schools"):
            self.assertNotIn("company", found([(0.1, text)], *HEAD[1:], [(0.1, "Invoice No. 7001")], [(0.1, "Total Due"), (0.8, "$15.00")]), text)

    def test_a_name_with_little_behind_it_is_not_given(self):
        got = found([(0.1, "Invoice No. 7001")], [(0.1, "05/30/2026")], [(0.1, "Net 30")], [(0.1, "Rush")], [(0.1, "Blue Heron")],
                    [(0.1, "Total Due"), (0.8, "$15.00")])
        self.assertNotIn("company", got)

    def test_a_street_named_like_a_business_is_still_a_name(self):
        got = found([(0.1, "Maple Avenue")], [(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")], [(0.1, "Invoice No. 7001")])
        self.assertEqual(got["company"], "Maple Avenue")

    def test_the_name_under_a_remittance_heading(self):
        got = found([(0.1, "INVOICE")], [(0.1, "Invoice No. 7001")], [(0.1, "Total Due"), (0.8, "$15.00")], [(0.1, "Check Remittance:")],
                    [(0.1, "Summit Studios Ltd")], [(0.1, "P.O. Box 771")])
        self.assertEqual(got["company"], "Summit Studios Ltd")


    def test_a_word_of_a_label_may_be_in_a_name_that_ends_as_a_company_does(self):
        self.assertEqual(found([(0.1, "Total Lawn Care, Inc.")], *HEAD[1:], [(0.1, "Invoice No. 7001")])["company"], "Total Lawn Care, Inc")
        got = found([(0.1, "TOTAL HARBOR")], [(0.1, "UPKEEP LLC")], *HEAD[1:], [(0.1, "Invoice No. 7001")])
        self.assertEqual(got["company"], "TOTAL HARBOR UPKEEP LLC")

    def test_a_name_far_down_the_page_is_found_by_its_web_address(self):
        rows = ([(0.1, "INVOICE")], *[[(0.1, f"Lesson {n} of the autumn course"), (0.8, "$10.00")] for n in range(16)],
                [(0.1, "Total Due"), (0.8, "$160.00")], [(0.1, "Questions: billing@summitstudios.test")],
                [(0.1, "Summit Studios, LLC")], [(0.1, "P.O. Box 771")], [(0.1, "Dayton, OH 45402")])
        self.assertEqual(found(*rows)["company"], "Summit Studios, LLC")
        self.assertNotIn("company", found(*rows[:-4], [(0.1, "Summit Studios")]))  # nothing but its place speaks for it

    def test_what_a_picture_made_of_a_heading_or_a_logo_is_not_a_name(self):
        for text in ("INVOIC", "RECEIVE", "Wr Hcw daers", "olmant t ols", "HALE eee SUMMIT up"):
            self.assertNotIn("company", found([(0.1, text)], *HEAD[1:], [(0.1, "Invoice No. 7001")], source="ocr"), text)
        got = found([(0.6, "RECEIVE")], *HEAD, [(0.1, "Invoice No. 7001")], source="ocr")
        self.assertEqual(got["company"], "Harbor Office Supply LLC")

    def test_what_a_seller_does_printed_under_its_name_is_no_rival(self):
        got = found([(0.1, "Harbor Lighting")], [(0.1, "Lights For Every Garden And Path")], *HEAD[1:], [(0.1, "Invoice No. 7001")])
        self.assertEqual(got["company"], "Harbor Lighting")


class RowsTest(unittest.TestCase):
    def test_a_leaning_scan_keeps_each_amount_on_the_row_of_its_label(self):
        rows = (*HEAD, [(0.1, "Thank you for your business and please come again soon")], [(0.1, "Every plant is guaranteed for one full year from today")],
                [(0.1, "Returns are accepted within thirty days with this receipt")], [(0.1, "Subtotal"), (0.8, "$14.00")],
                [(0.1, "Tax"), (0.8, "$1.00")], [(0.1, "Total Due"), (0.8, "$15.00")])
        p = page(*rows, source="ocr")
        lean = [dataclasses.replace(w, box=(w.box[0], w.box[1] + 0.043 * w.box[0], w.box[2], w.box[3] + 0.043 * w.box[0])) for w in p.words]
        got = {d.name: d.value for d in details.find((dataclasses.replace(p, words=tuple(lean)),), TODAY)}  # the right edge is a line lower
        self.assertEqual(got["total"], "$15.00")

    def test_a_value_set_a_little_lower_than_its_taller_label_is_on_its_row(self):
        words = [rd.Word("INVOICE", (0.72, 0.098, 0.80, 0.120), 1.0, 1, 1), rd.Word("4410267", (0.83, 0.107, 0.90, 0.118), 1.0, 2, 1),
                 rd.Word("SECURITY", (0.72, 0.122, 0.80, 0.139), 1.0, 3, 1)]
        self.assertEqual([r.text for r in details._rows((rd.Page(612, 792, "pdf-text", tuple(words)),))], ["INVOICE 4410267", "SECURITY"])

    def test_marks_and_doubtful_scraps_in_a_picture_are_not_words(self):
        words = [rd.Word(t, (0.1 + i * 0.1, 0.1, 0.18 + i * 0.1, 0.12), c, 1, 1)
                 for i, (t, c) in enumerate((("|", 0.9), ("ae", 0.4), ("Harbor", 0.4), ("&", 0.9), ("Co", 0.9), ("—", 0.9), ("$", 0.9), ("5", 0.3)))]
        self.assertEqual([r.text for r in details._rows((rd.Page(612, 792, "ocr", tuple(words)),))], ["Harbor & Co $ 5"])
        self.assertEqual([r.text for r in details._rows((rd.Page(612, 792, "pdf-text", tuple(words)),))], ["| ae Harbor & Co — $ 5"])

    def test_a_word_or_a_row_too_long_to_be_print_is_not_searched(self):
        line = [rd.Word(t, (0.01 + i * 0.001, 0.1, 0.0105 + i * 0.001, 0.12), 1.0, 1, 1)
                for i, t in enumerate(["Invoice", "x" * (details.MAX_WORD + 1), "No.", "7001"] + ["and"] * 600)]
        (row,) = details._rows((rd.Page(612, 792, "pdf-text", tuple(line)),))
        self.assertTrue(row.text.startswith("Invoice No. 7001 and"))  # the long word is no part of any detail
        self.assertLessEqual(len(row.text), details.MAX_LINE)
        self.assertEqual({d.name: d.value for d in details.find((rd.Page(612, 792, "pdf-text", tuple(line)),), TODAY)}, {"invoice_number": "7001"})
        one = (rd.Page(612, 792, "pdf-text", (rd.Word("9" * 5000, (0.1, 0.1, 0.9, 0.12), 1.0, 1, 1),)),)
        self.assertEqual(details._rows(one), [])
        self.assertEqual(rd.label_fields(rd.Reading(one, ())), [])


class OddPagesTest(unittest.TestCase):
    """Whatever a reader hands over, the details are found or not found: never an error, and the same each time."""
    WORDS = ("Total", "TOTAL:", "Subtotal", "Tax", "Invoice", "No.", "Date:", "Due", "Cash", "Change", "Inc.", "Example", "Supply", "Bill", "To:",
             "payable", "to", "$", "#", "www.example.com", "St", "OH", "45402", "12.50", "$1,234.56", "l2.5O", "03/04/2026", "62/14/19", "0?-24-11",
             "99/99/9999", "2/30/2026", "00/00/00", "$7.3)", "{4.95", "24,45", "$310", "00", "INV-", "2207", "", " ", ":", "a:b", "APRI1'17", "Feb.29,", "'25")

    def reading(self, seed):
        import random
        r = random.Random(seed)

        def word():
            text = r.choice(self.WORDS) if r.random() < 0.8 else "".join(r.choice("0123456789./-$,:#OlI|!SB ()[]{}%abT") for _ in range(r.randint(0, 12)))
            x, y = r.random(), r.choice((0.1, 0.1, 0.12, r.random()))
            box = (x, y, min(1, x + r.choice((0, 0.01, 0.05, 0.3))), min(1, y + r.choice((0, 0.01, 0.02, 0.2))))
            chars = r.choice(((), (), tuple(tuple((r.choice("0123456789ol"), r.random()) for _ in range(r.randint(0, 3))) for _ in text), ((),) * r.randint(0, 5)))
            others = tuple((r.choice(self.WORDS), r.random()) for _ in range(r.randint(0, 4))) if r.random() < 0.3 else ()
            return rd.Word(text, box, r.choice((0, 0.1, 0.49, 0.5, 0.9, 1.0)), r.randint(0, 5), r.randint(0, 30), r.choice((1.0, 0.2, 0.5)), others, chars)
        return rd.Reading(tuple(rd.Page(r.choice((0, 612, 1)), r.choice((0, 792, 1)), r.choice(("ocr", "pdf-text")),
                                        tuple(word() for _ in range(r.choice((0, 1, 2, 5, 40, 120)))))
                                for _ in range(r.choice((0, 1, 1, 2)))), ())

    def test_pages_of_scraps_never_raise_and_read_the_same_twice(self):
        for seed in range(150):
            with self.subTest(seed=seed):
                reading = self.reading(seed)
                fields = rd.label_fields(reading)
                self.assertEqual(fields, rd.label_fields(reading))
                for f in fields:
                    self.assertTrue(f.evidence)
                    for p, i in f.evidence:
                        self.assertLess(i, len(reading.pages[p].words))
                found = [d.name for d in details.find(reading.pages, TODAY)]
                self.assertEqual(len(found), len({n.split("_")[-1] for n in found}))  # one answer to each


class TotalTest(unittest.TestCase):
    def test_a_subtotal_and_its_tax_stand_in_for_a_total_a_picture_did_not_show(self):
        rows = (*HEAD, [(0.1, "SUBTOTAL"), (0.8, "119.97")], [(0.1, "SALES TAX"), (0.8, "7.80")], [(0.1, "TOTAL")])
        self.assertEqual(found(*rows, source="ocr")["total"], "127.77")
        (d,) = [d for d in details.find((page(*rows, source="ocr"),), TODAY) if d.name == "total"]
        self.assertEqual([page(*rows).words[i].text for _, i in d.words], ["119.97", "7.80"])  # what it was worked out from
        self.assertNotIn("total", found(*rows))  # a PDF's own text leaves no total out
        rows = (*HEAD, [(0.1, "SUBTOTAL"), (0.8, "10.00")], [(0.1, "SALES TAX"), (0.8, "5.00")], [(0.1, "TOTAL")])
        self.assertNotIn("total", found(*rows, source="ocr"))  # no tax is half the price: one of the two was misread

    def test_a_total_read_with_one_digit_wrong_is_put_right_by_its_subtotal_and_tax(self):
        rows = (*HEAD, [(0.1, "SUB TOTAL"), (0.8, "94.97")], [(0.1, "SALES TAX"), (0.8, "7.96")], [(0.1, "TOTAL SALE"), (0.8, "182.93")])
        self.assertEqual(found(*rows, source="ocr")["total"], "102.93")
        self.assertEqual(found(*rows)["total"], "182.93")

    def test_in_a_picture_what_two_lines_agree_on_outweighs_a_label(self):
        rows = (*HEAD, [(0.1, "Subtotal"), (0.8, "9.00")], [(0.1, "Tax"), (0.8, "0.00")], [(0.1, "TOTAL"), (0.8, "23.00")], [(0.1, "CASH"), (0.8, "9.00")])
        self.assertEqual(found(*rows, source="ocr")["total"], "9.00")

    def test_in_a_picture_a_total_smaller_than_the_subtotal_above_it_is_not_given(self):
        rows = (*HEAD, [(0.1, "Subtotal:"), (0.8, "$821.94")], [(0.1, "Total Invoice:"), (0.8, "$527.04")])
        self.assertNotIn("total", found(*rows, source="ocr"))

    def test_a_subtotal_one_digit_from_the_total_does_not_stop_it(self):
        rows = (*HEAD, [(0.1, "Subtotal:"), (0.8, "$445.70")], [(0.1, "Tax:"), (0.8, "$0.00")], [(0.1, "Total Invoice:"), (0.8, "$448.70")])
        self.assertEqual(found(*rows, source="ocr")["total"], "$448.70")

    def test_words_between_a_total_and_its_amount(self):
        self.assertEqual(found(*HEAD, [(0.1, "Order Total"), (0.4, "(in US Dollars):"), (0.8, "$43.56")])["total"], "$43.56")

    def test_what_is_owed_outweighs_the_total_of_a_column(self):
        got = found(*HEAD, [(0.3, "Current"), (0.5, "Prior"), (0.7, "Total")], [(0.1, "Totals"), (0.3, "210.00"), (0.5, "12,480.35"), (0.7, "12,690.35")],
                    [(0.1, "Total Invoice Amount Due"), (0.7, "188.25")])
        self.assertEqual(got["total"], "188.25")

    def test_an_amount_in_brackets_is_not_a_total(self):
        self.assertNotIn("total", found(*HEAD, [(0.1, "TOTAL"), (0.8, "(0.34")], source="ocr"))

    def test_what_was_paid_less_the_change_is_the_total(self):
        got = found(*HEAD, [(0.1, "Cash"), (0.8, "50.00")], [(0.1, "Subtotal"), (0.8, "29.95")], [(0.1, "Payment"), (0.8, "32.38")],
                    [(0.1, "Change Due"), (0.8, "17.62")])
        self.assertEqual(got["total"], "32.38")

    def test_a_total_that_disagrees_with_what_was_paid_is_not_given(self):
        got = found(*HEAD, [(0.1, "TOTAL"), (0.8, "$2.99")], [(0.1, "TENDERED"), (0.8, "$38.90")], [(0.1, "CHANGE DUE"), (0.8, "$0.00")])
        self.assertNotIn("total", got)

    def test_an_amount_alone_on_the_next_line_of_a_tilted_photo(self):
        p = page(*HEAD, [(0.1, "Tax"), (0.8, "1.00")], [(0.1, "Total")], [(0.8, "$28.43")], [(0.1, "Thank you")])
        words = [dataclasses.replace(w, box=(w.box[0], w.box[1] - 0.02, w.box[2], w.box[3] - 0.02)) if w.text == "$28.43" else w for w in p.words]
        got = {d.name: d.value for d in details.find((dataclasses.replace(p, words=tuple(words)),), TODAY)}  # the amount a little below its label
        self.assertEqual(got["total"], "$28.43")
        got = found(*HEAD, [(0.1, "Total")], [(0.1, "Tax 1"), (0.8, "0.49")])  # that amount is the tax's
        self.assertNotIn("total", got)

    def test_a_tip_worked_out_for_the_guest_is_not_the_total(self):
        got = found(*HEAD, [(0.1, "GRAND TOTAL"), (0.8, "$44.00")], [(0.1, "18% = $7.92, Total = $51.92")], [(0.1, "20% = $8.80, Total = $52.80")])
        self.assertEqual(got["total"], "$44.00")

    def test_cash_does_not_stand_in_for_the_total_when_the_change_could_not_be_read(self):
        self.assertEqual(found(*HEAD, [(0.1, "TOTAL")], [(0.1, "VISA"), (0.8, "23.10")], [(0.1, "Thank you")])["total"], "23.10")
        self.assertNotIn("total", found(*HEAD, [(0.1, "TOTAL")], [(0.1, "CASH"), (0.8, "40.00")], [(0.1, "CHANGE")]))

    def test_in_a_picture_two_totals_one_character_apart_give_none(self):
        rows = (*HEAD, [(0.1, "TOTAL"), (0.8, "$26.99")], [(0.1, "Amount Due"), (0.8, "$26.69")])
        self.assertNotIn("total", found(*rows, source="ocr"))

    def test_gaps_inside_an_amount_are_closed_and_a_split_amount_is_not_read(self):
        self.assertEqual(found(*HEAD, [(0.1, "TOTAL"), (0.8, "$49. 48")])["total"], "$49.48")
        self.assertNotIn("total", found(*HEAD, [(0.1, "Total"), (0.8, "$1 5750.00")]))
        self.assertNotIn("total", found(*HEAD, [(0.1, "Total Due:"), (0.8, "$84.66. 00")]))

    def test_digits_read_as_letters_are_put_right_in_a_picture_only(self):
        rows = (*HEAD, [(0.1, "Date"), (0.3, "03/0l/2018")], [(0.1, "Subtotal"), (0.8, "1O,00")], [(0.1, "TOTAL"), (0.8, "l2.5O")])
        got = found(*rows, source="ocr")
        self.assertEqual((got["total"], got["date"]), ("12.50", "03/01/2018"))
        self.assertEqual(found(*rows), {"company": "Harbor Office Supply LLC"})
        self.assertEqual(details._repair("Oslo Solo LLC, lot 12, SOLD 10"), "Oslo Solo LLC, lot 12, SOLD 10")


class DateAndNumberTest(unittest.TestCase):
    def test_the_date_column_of_the_lines_sold_is_not_the_date(self):
        got = found(*HEAD, [(0.6, "August 13, 2026")], [(0.1, "Date"), (0.3, "Description"), (0.8, "Amount")],
                    [(0.1, "7/11/2026"), (0.3, "Draft the resolution"), (0.8, "$280.00")], [(0.1, "7/12/2026"), (0.3, "File it"), (0.8, "$35.00")])
        self.assertEqual(got["date"], "August 13, 2026")

    def test_a_date_under_another_heading_or_in_a_notice_is_not_the_date(self):
        got = found(*HEAD, [(0.1, "Billing Date:")], [(0.1, "Billing Period:"), (0.3, "5/19/2026 to 6/20/2026")],
                    [(0.1, "New rates took effect Oct. 1, 2025.")])
        self.assertNotIn("date", got)

    def test_the_day_it_was_approved_or_read_is_not_the_date(self):
        got = found(*HEAD, [(0.1, "Date"), (0.3, "06/30/2026")], [(0.1, "Approved"), (0.4, "Date 8/6/2026")])
        self.assertEqual(got["date"], "06/30/2026")
        got = found(*HEAD, [(0.1, "Date"), (0.3, "Read"), (0.5, "Date"), (0.7, "Read")], [(0.1, "5/19/2026"), (0.3, "22505"), (0.5, "6/20/2026"), (0.7, "22619")])
        self.assertNotIn("date", got)

    def test_a_date_that_may_be_another_with_its_first_digit_lost_is_not_given(self):
        self.assertNotIn("date", found(*HEAD, [(0.1, "1/11/2025 2:39 PM")], [(0.1, "Pick up 11/11/2025")]))

    def test_a_number_with_letters_first_and_one_sharing_a_line_with_the_date(self):
        self.assertEqual(found(*HEAD, [(0.1, "Invoice Number:"), (0.4, "QR-T510266")])["invoice_number"], "QR-T510266")
        self.assertEqual(found(*HEAD, [(0.1, "Invoice # 7KQD-XTR2-9H3M | February 13, 2026")])["invoice_number"], "7KQD-XTR2-9H3M")
        got = found(*HEAD, [(0.5, "Date"), (0.62, "Invoice No.")], [(0.5, "11/18/2026 306152")])
        self.assertEqual((got["date"], got["invoice_number"]), ("11/18/2026", "306152"))

    def test_a_doubtful_reading_of_a_number_is_not_given(self):
        rows = (*HEAD, [(0.1, "Invoice No. 7001")], [(0.1, "Total Due"), (0.8, "$15.00")])
        self.assertIn("invoice_number", found(*rows, conf=0.9, source="ocr"))
        got = found(*rows, conf=0.45, source="ocr")
        self.assertNotIn("invoice_number", got)
        self.assertEqual(got["total"], "$15.00")


def reread(p, **others):
    """The page with what else was read at a word: reread(page, **{"27.46": ("27.45",)}); every reading of five gave less."""
    words = tuple(dataclasses.replace(w, agree=0.6, others=tuple((t, 0.9) for t in others[w.text])) if w.text in others else w for w in p.words)
    return dataclasses.replace(p, words=words)


def rivals(p, **chars):
    """The page with what else a character of a word may be: rivals(page, **{"27.46": {4: "5"}}); its reader thought each half as likely."""
    words = tuple(dataclasses.replace(w, chars=tuple(((chars[w.text][n], 0.5),) if n in chars[w.text] else () for n in range(len(w.text))))
                  if w.text in chars else w for w in p.words)
    return dataclasses.replace(p, words=words)


def lifted(p, text, by=0.015):
    """The page with one word printed higher: half a line, as a page read a little askew has the far end of a line."""
    return dataclasses.replace(p, words=tuple(dataclasses.replace(w, box=(w.box[0], w.box[1] - by, w.box[2], w.box[3] - by)) if w.text == text else w for w in p.words))


def details_of(p):
    return {d.name: d.value for d in details.find((p,), TODAY)}


class SeveralReadingsTest(unittest.TestCase):
    """What a page read from pixels several times adds, and what an office scan does to the words."""

    def test_an_amount_of_large_print_that_lost_its_point_or_got_a_gap(self):
        for text, want in (("$310 00", "$310.00"), ("$2 ,600.00", "$2,600.00")):
            self.assertEqual(found(*HEAD, [(0.1, "Cleaning"), (0.8, "40.00")], [(0.1, "BALANCE DUE"), (0.8, text)], source="ocr")["total"], want, text)
        self.assertNotIn("total", found(*HEAD, [(0.1, "Total rooms"), (0.8, "310 00")], source="ocr"))  # no dollar sign: two numbers

    def test_an_amount_one_line_down_from_the_far_end_of_its_label(self):
        rows = (*HEAD, [(0.1, "Thank you for letting us look after your grounds"), (0.55, "BALANCE DUE")], [(0.1, "all through the year."), (0.8, "$2,180.00")])
        self.assertEqual(details_of(lifted(page(*rows, source="ocr"), "$2,180.00"))["total"], "$2,180.00")
        rows = (*HEAD, [(0.55, "BALANCE DUE")], [(0.6, "Deposit held"), (0.8, "$2,180.00")])
        p = page(*rows, source="ocr")
        for word in ("Deposit", "held", "$2,180.00"):
            p = lifted(p, word)
        self.assertNotIn("total", details_of(p))  # the amount has its own words before it

    def test_another_reading_of_a_word_is_taken_where_the_amounts_then_add_up(self):
        rows = (*HEAD, [(0.1, "SUBTOTAL"), (0.8, "25.40")], [(0.1, "TAX"), (0.8, "2.05")], [(0.1, "TOTAL"), (0.8, "27.46")], [(0.1, "CARD"), (0.8, "27.46")])
        p = page(*rows, source="ocr")
        self.assertEqual(details_of(reread(p, **{"27.46": ("27.45",)}))["total"], "27.45")
        # One amount printed twice and read two ways proves nothing: the same mistake is as likely in both places.
        rows = (*HEAD, [(0.1, "FUEL TOTAL"), (0.8, "18.64")], [(0.1, "CREDIT"), (0.8, "18.04")])
        p = reread(page(*rows, source="ocr"), **{"18.04": ("18.64",)})
        self.assertNotIn("total", details_of(p))

    def test_a_month_that_cannot_be_is_a_misread_first_digit(self):
        for text, want in (("62/14/19", "02/14/19"), ("41/09/2021", "11/09/2021"), ("67/15/2625", "07/15/2025")):
            self.assertEqual(found(*HEAD, [(0.1, "Date"), (0.3, text)], source="ocr")["date"], want, text)
        for text in ("47/09/2021", "62/45/19"):  # no month and no day either way
            self.assertNotIn("date", found(*HEAD, [(0.1, "Date"), (0.3, text)], source="ocr"), text)
        self.assertEqual(found(*HEAD, [(0.1, "Date"), (0.3, "13/09/2021")], source="ocr")["date"], "13/09/2021")  # the 13th of May

    def test_the_day_under_a_rubber_stamp_is_not_the_date(self):
        rows = (*HEAD, [(0.5, "ECEIVE")], [(0.5, "MAR 12 2026")], [(0.1, "Prairie Schools"), (0.8, "9 Mar 2026")], [(0.1, "Total Due"), (0.8, "$15.00")])
        got = found(*rows, source="ocr")
        self.assertEqual((got["date"], got["company"]), ("9 Mar 2026", "Harbor Office Supply LLC"))
        for word in ("RECEIVED", "CEIVE", "Rec'd", "PAID", "Posted"):
            self.assertTrue(details._stamp(word), word)
        for word in ("Receipt", "Receivables", "Prepaid Freight", "Reed"):
            self.assertFalse(details._stamp(word), word)

    def test_a_date_read_with_a_stray_mark_before_its_year(self):
        self.assertEqual(found(*HEAD, [(0.1, "Date"), (0.3, "May 3,-2026")], source="ocr")["date"], "May 3, 2026")

    def test_a_number_with_a_gap_after_its_dash_and_one_that_starts_with_a_dollar_sign(self):
        for text, want in (("QX_ 41077", "QX_ 41077"), ("INV- 2207", "INV- 2207")):
            self.assertEqual(found(*HEAD, [(0.1, "Invoice No."), (0.4, text)], source="ocr")["invoice_number"], want, text)
        for text in ("$450.00", "$K0000718305"):  # an amount, and a mark that may be an S, a 5 or nothing: not guessed
            self.assertNotIn("invoice_number", found(*HEAD, [(0.1, "Invoice No."), (0.4, text)], source="ocr"), text)

    def test_a_number_a_step_down_from_the_end_of_its_label_on_a_page_read_askew(self):
        rows = (*HEAD, [(0.3, "www.harbor.test"), (0.6, "INVOICE #:")], [(0.82, "4471B")], [(0.1, "Total Due"), (0.8, "$15.00")])
        self.assertEqual(details_of(lifted(page(*rows, source="ocr"), "4471B"))["invoice_number"], "4471B")

    def test_a_number_the_readings_did_not_agree_on_needs_more_confidence(self):
        rows = (*HEAD, [(0.1, "Invoice No. 7001")], [(0.1, "Total Due"), (0.8, "$15.00")])
        p = page(*rows, conf=0.6, source="ocr")
        self.assertIn("invoice_number", details_of(p))
        once = dataclasses.replace(p, words=tuple(dataclasses.replace(w, agree=0.2) for w in p.words))
        self.assertNotIn("invoice_number", details_of(once))

    def test_a_firm_named_in_the_small_print_needs_more_and_the_owner_of_a_bank_account_counts(self):
        rows = ([(0.1, "Order Details")], [(0.1, "Order placed 05/30/2026")], [(0.1, "Items Ordered"), (0.8, "Price")], [(0.1, "Desk lamp"), (0.8, "$15.00")],
                [(0.1, "Order Total"), (0.8, "$15.00")], [(0.1, "Conditions of Use"), (0.4, "© 1996-2026, Riverbend Trading, Inc. or its affiliates")])
        self.assertEqual(found(*rows)["company"], "Riverbend Trading, Inc")  # the one firm the page names, where no other name stands against it
        self.assertNotIn("company", found([(0.1, "Larkspur Books")], *rows))  # whose page it is may be who sold, or who took the payment
        self.assertNotIn("company", found(*rows[:-1], [(0.1, "Shipped with care by the people of Riverbend Trading, Inc. and its partners")]))
        self.assertEqual(found(*rows, [(0.1, "www.riverbendtrading.test/orders")])["company"], "Riverbend Trading, Inc")  # its web address speaks for it
        rows = ([(0.1, "INVOICE")], [(0.1, "Prairie Schools")], [(0.1, "12 Elm Street")], [(0.1, "Total Due"), (0.8, "$15.00")], [(0.1, "WIRING INSTRUCTIONS")],
                [(0.1, "Bank Name:"), (0.4, "First River Bank")], [(0.1, "Account Name:"), (0.4, "Summit & Hale LLP")], [(0.1, "Routing No:"), (0.4, "000000000")])
        self.assertEqual(found(*rows)["company"], "Summit & Hale LLP")
        self.assertNotEqual(found(*rows[:4], [(0.1, "Account Name:"), (0.4, "Jordan Avery")]).get("company"), "Jordan Avery")  # a customer's account: no bank beside it
        mine = (*rows[:4], [(0.1, "Account Name:"), (0.4, "Jordan Avery")], [(0.1, "Pay at any branch of First River Bank or by ACH")])
        self.assertNotEqual(found(*mine).get("company"), "Jordan Avery")  # nor one beside a word about banks: a transfer needs its numbers

    def test_a_piece_of_a_logo_gives_way_to_the_firm_name_that_holds_it(self):
        rows = ([(0.1, "HALE")], [(0.6, "Invoice No. 7001")], [(0.1, "Prairie Schools")], [(0.1, "12 Elm Street")], [(0.1, "Total Due"), (0.8, "$15.00")],
                [(0.1, "Please send payment within 30 days. Summit & Hale LLP thanks you.")], [(0.1, "billing@hale.test")])
        self.assertEqual(found(*rows, source="ocr")["company"], "Summit & Hale LLP")

    def test_a_name_at_the_head_of_the_page_over_its_street_and_town_is_a_letterhead(self):
        rows = ([(0.1, "Cedar Thai Dining")], [(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")], [(0.1, "Table 7"), (0.6, "Guests 2")], [(0.1, "Pad Thai"), (0.8, "12.00")],
                [(0.1, "TOTAL"), (0.8, "12.00")])
        self.assertEqual(found(*rows, conf=0.8, source="ocr")["company"], "Cedar Thai Dining")
        low = ([(0.1, "TABLE SEVEN")], [(0.1, "Pad Thai"), (0.8, "12.00")], [(0.1, "Green Curry"), (0.8, "11.00")], [(0.1, "Rice"), (0.8, "2.00")], [(0.1, "Tea"), (0.8, "2.00")],
               [(0.1, "Soup"), (0.8, "4.00")], *rows)
        self.assertNotIn("company", found(*low, conf=0.8, source="ocr"))  # far down the page it is one more line


class RivalsTest(unittest.TestCase):
    """What else a character may be, and what the readings disagreed on, used only where it makes the page add up."""

    SUMS = (*HEAD, [(0.1, "SUBTOTAL"), (0.8, "25.40")], [(0.1, "TAX"), (0.8, "2.05")], [(0.1, "TOTAL"), (0.8, "27.46")], [(0.1, "APPROVED 004417")], [(0.1, "CARD"), (0.8, "27.45")])

    def test_a_likely_digit_is_taken_where_the_amounts_then_add_up(self):
        p = page(*self.SUMS, source="ocr")
        self.assertNotIn("total", details_of(p))  # as read, the total and the card disagree
        self.assertEqual(details_of(rivals(p, **{"27.46": {4: "5"}}))["total"], "27.45")
        self.assertNotIn("total", details_of(rivals(p, **{"27.46": {4: "8"}})))  # a rival that adds up to nothing
        alone = page(*HEAD, [(0.1, "TOTAL"), (0.8, "27.46")], source="ocr")
        self.assertEqual(details_of(rivals(alone, **{"27.46": {4: "5"}}))["total"], "27.46")  # nothing to check it against: as read
        unlikely = dataclasses.replace(p, words=tuple(dataclasses.replace(w, chars=((), (), (), (), (("5", 0.2),))) if w.text == "27.46" else w for w in p.words))
        self.assertNotIn("total", details_of(unlikely))

    def test_two_words_read_another_way_must_add_up_to_the_labelled_total(self):
        rows = (*HEAD, [(0.1, "Subtotal"), (0.8, "14.80")], [(0.1, "Tax"), (0.8, "1.32")], [(0.1, "Total"), (0.8, "14.62")])
        p = rivals(reread(page(*rows, source="ocr"), **{"14.80": ("14.30",)}), **{"14.62": {1: "5"}})
        self.assertEqual(details_of(p)["total"], "15.62")
        rows = (*HEAD, [(0.1, "Subtotal"), (0.8, "14.80")], [(0.1, "Tax"), (0.8, "1.38")], [(0.1, "Total"), (0.8, "19.99")], [(0.1, "Visa"), (0.8, "15.62")], [(0.1, "Mastercard"), (0.8, "4.37")])
        p = rivals(reread(page(*rows, source="ocr"), **{"14.80": ("14.30",)}), **{"1.38": {3: "2"}})
        self.assertEqual(details_of(p)["total"], "19.99")  # two changes that add up to a payment, not to the total: chance does that too

    def test_the_amount_just_above_the_tax_is_a_subtotal_that_lost_its_word(self):
        rows = (*HEAD, [(0.1, "Soup"), (0.8, "8.00")], [(0.8, "68.00")], [(0.1, "Tax"), (0.8, "2.97")], [(0.1, "Total"), (0.8, "10.97")], [(0.1, "Balance Due"), (0.8, "70.97")])
        self.assertEqual(found(*rows, source="ocr")["total"], "70.97")
        self.assertNotIn("total", found(*rows[:4], *rows[5:], source="ocr"))  # without the tax the two totals are one digit apart, and neither is surer

    def test_a_total_with_one_witness_gives_way_when_its_other_reading_is_on_another_line_of_the_totals(self):
        rows = (*HEAD, [(0.1, "Bread"), (0.8, "2.91")], [(0.1, "6.36"), (0.3, "PURCHASE TOTAL")], [(0.1, "DEBIT TEND"), (0.8, "6.38")], [(0.1, "CHANGE"), (0.8, "0.00")])
        p = page(*rows, source="ocr")
        self.assertEqual(details_of(p)["total"], "6.38")
        self.assertNotIn("total", details_of(reread(p, **{"6.38": ("6.36",)})))
        self.assertEqual(details_of(reread(p, **{"6.38": ("2.91",)}))["total"], "6.38")  # the price of a thing sold says nothing

    def test_nothing_paid_one_way_is_not_the_total(self):
        rows = (*HEAD, [(0.1, "Applied to CASH"), (0.8, "0.00")], [(0.1, "Applied to CREDIT"), (0.8, "15.90")])
        self.assertEqual(found(*rows, source="ocr")["total"], "15.90")

    def test_zeros_with_a_stroke_read_as_six_or_eight_are_put_back_on_a_page_full_of_them(self):
        rows = (*HEAD, [(0.1, "SUB TOTAL"), (0.8, "9.06")], [(0.1, "SALES TAX"), (0.8, "6.68")], [(0.1, "TOTAL"), (0.8, "9.66")],
                [(0.1, "AMOUNT TENDERED"), (0.8, "9.68")], [(0.1, "CHANGE"), (0.8, "6.86")])
        p = page(*rows, source="ocr")
        self.assertNotIn("total", details_of(p))
        zeros = {"9.06": {3: "0"}, "6.68": {0: "0", 2: "0", 3: "0"}, "9.66": {2: "0", 3: "0"}, "9.68": {2: "0", 3: "0"}, "6.86": {0: "0", 2: "0", 3: "0"}}
        self.assertEqual(details_of(rivals(p, **zeros))["total"], "9.00")
        few = {"9.66": {2: "0", 3: "0"}, "9.68": {2: "0", 3: "0"}}  # four such digits on the page: two words that may be anything
        self.assertNotIn("total", details_of(rivals(p, **few)))

    def test_a_word_shaped_like_a_date_is_mended_where_the_page_has_no_date(self):
        for text, spots, want in (("O?-24-11", {0: "0", 1: "7"}, "07-24-11"), ("84/10/86", {6: "0"}, "04/10/06"), ("11/10/2944", {7: "0", 8: "1"}, "11/10/2014")):
            p = rivals(page(*HEAD, [(0.1, text), (0.4, "14:02")], [(0.1, "Total"), (0.8, "12.00")], source="ocr"), **{text: spots})
            self.assertNotIn("date", details_of(dataclasses.replace(p, words=tuple(dataclasses.replace(w, chars=()) for w in p.words))), text)
            self.assertEqual(details_of(p)["date"], want, text)
        two = page(*HEAD, [(0.1, "1?/05/2021"), (0.4, "14:02")], source="ocr")
        two = dataclasses.replace(two, words=tuple(dataclasses.replace(w, chars=((), (("0", 0.5), ("1", 0.5)), *[()] * 8)) if w.text == "1?/05/2021" else w for w in two.words))
        self.assertNotIn("date", details_of(two))  # October or November: as likely as each other
        dated = rivals(page(*HEAD, [(0.1, "O?-24-11")], [(0.1, "Good thru 08/31/2011")], source="ocr"), **{"O?-24-11": {0: "0", 1: "7"}})
        self.assertNotIn("date", details_of(dated))  # the page has a date, though not the day of the sale: nothing is mended


class NamesInPicturesTest(unittest.TestCase):
    TOWN = ([(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")], [(0.1, "Pad Thai"), (0.8, "12.00")], [(0.1, "TOTAL"), (0.8, "12.00")])

    def test_a_name_with_a_linking_letter_or_initials(self):
        for name in ("Salt n Pepper", "J C HARTWELL"):
            self.assertEqual(found([(0.1, name)], *self.TOWN, source="ocr").get("company"), name, name)
        for scraps in ("olmant t ols", "ni VO I C", "I C U"):
            self.assertNotIn("company", found([(0.1, scraps)], *self.TOWN, source="ocr"), scraps)

    def test_three_capitals_over_their_street_and_town_are_a_name(self):
        self.assertEqual(found([(0.1, "KRT")], *self.TOWN, source="ocr")["company"], "KRT")
        self.assertNotIn("company", found([(0.1, "KRT")], *self.TOWN[2:], [(0.1, "Tea"), (0.8, "2.00")], source="ocr"))
        self.assertNotIn("company", found([(0.1, "KRT")], *self.TOWN, conf=0.7, source="ocr"))

    def test_a_town_before_its_zip_code_and_the_end_of_an_address_are_no_name(self):
        rows = ([(0.1, "Dayton,"), (0.4, "45402")], [(0.1, "(937) 555-0142")], *self.TOWN[2:], [(0.1, "Tea"), (0.8, "2.00")])
        self.assertNotIn("company", found(*rows, source="ocr"))
        for line in ("Hale Building, Space B2", "Willow Ave Suite C", "North Terminal Unit 4"):
            self.assertNotIn("company", found([(0.1, line)], [(0.1, "Harbor Airport")], [(0.1, "Dayton, OH 45402")], *self.TOWN[2:], source="ocr"), line)

    def test_the_kind_of_business_on_the_line_under_a_name_is_part_of_it(self):
        self.assertEqual(found([(0.1, "Cedar Grove")], [(0.1, "Restaurant")], *self.TOWN, source="ocr")["company"], "Cedar Grove Restaurant")
        self.assertEqual(found([(0.1, "Cedar Grove Cafe")], [(0.1, "Restaurant")], *self.TOWN, source="ocr")["company"], "Cedar Grove Cafe")


class WiderPaperworkTest(unittest.TestCase):
    """Utility and phone bills, statements, card slips and forms."""
    TOWN = NamesInPicturesTest.TOWN

    def test_nothing_left_to_pay_is_not_the_total_and_a_card_slip_names_it_another_way(self):
        slip = (*HEAD, [(0.1, "Card Type:"), (0.4, "Visa")], [(0.1, "AUTH AMT:"), (0.5, "$37.92")], [(0.1, "BALANCE:"), (0.5, "$0.00")])
        self.assertEqual(found(*slip, source="ocr")["total"], "$37.92")
        self.assertEqual(found(*HEAD, [(0.1, "Total"), (0.8, "0.00")])["total"], "0.00")  # a total of nothing is still what it says
        named = (*HEAD, [(0.1, "AMOUNT"), (0.5, "$83.51")], [(0.1, "TOTAL")], [(0.1, "APPROVED")])
        self.assertNotIn("total", found(*named, source="ocr"))  # the total was written in by hand: the amount before it is not it
        tipped = (*HEAD, [(0.1, "AMOUNT"), (0.5, "$83.51")], [(0.1, "TIP")], [(0.1, "APPROVED")])
        self.assertNotIn("total", found(*tipped, source="ocr"))

    def test_what_was_billed_over_time_is_not_this_invoices_total(self):
        rows = (*HEAD, [(0.1, "Total Fee:"), (0.4, "4,500.00")], [(0.1, "Amount Due this Invoice"), (0.8, "3,289.86")],
                [(0.1, "Previously Billed"), (0.35, "1,210.14"), (0.5, "Contract Amount"), (0.8, "4,500.00")],
                [(0.1, "Total This Invoice"), (0.35, "3,289.86"), (0.5, "Billed To Date"), (0.8, "4,500.00")])
        for source in ("pdf-text", "ocr"):
            self.assertEqual(found(*rows, source=source)["total"], "3,289.86", source)
        again = (*HEAD, [(0.1, "Invoice Amount"), (0.8, "194.01")], [(0.1, "INVOICE DATE"), (0.3, "INVOICE NUMBER"), (0.55, "PAYMENT"), (0.75, "CUMULATIVE TOTAL")],
                 [(0.1, "01/03/2026"), (0.3, "7001"), (0.55, "0.00"), (0.75, "393.81")])
        self.assertEqual(found(*again)["total"], "194.01")

    def test_what_is_owed_by_age_is_not_the_total(self):
        rows = (*HEAD, [(0.1, "Fence cleaning"), (0.8, "$12,000.00")], [(0.1, "0-30 days"), (0.3, "31-60 days"), (0.5, "61-90 days"), (0.8, "Total")],
                [(0.1, "$12,000.00"), (0.3, "$1,700.00"), (0.5, "$0.00"), (0.8, "$13,700.00")])
        self.assertNotIn("total", found(*rows))

    def test_a_sentence_about_a_balance_or_a_charge_heads_no_amount(self):
        rows = (*HEAD, [(0.1, "TOTAL CURRENT CHARGES"), (0.8, "$110.32")], [(0.1, "TOTAL AMOUNT DUE"), (0.8, "$110.32")],
                [(0.1, "If you do not pay by the due date and the outstanding balance is $25 or more,")],
                [(0.1, "we may assess a charge of $5.00 or interest of up to 1.5% of what is owed.")])
        self.assertEqual(found(*rows, source="ocr")["total"], "$110.32")

    def test_a_total_one_card_did_not_pay_is_not_given_in_a_picture(self):
        rows = (*HEAD, [(0.1, "TOTAL"), (0.8, "10.56")], [(0.1, "CREDIT"), (0.8, "$6.81")])
        self.assertNotIn("total", found(*rows, source="ocr"))
        self.assertEqual(found(*rows)["total"], "10.56")

    def test_a_number_under_or_beside_the_two_words_of_its_heading(self):
        got = found(*HEAD, [(0.6, "Invoice")], [(0.6, "Number"), (0.8, "1136")], [(0.6, "Date"), (0.8, "8/23/2026")])
        self.assertEqual(got["invoice_number"], "1136")
        got = found(*HEAD, [(0.5, "Order No. Date"), (0.7, "96651"), (0.85, "09/20/2026")], [(0.5, "Invoice No. Date"), (0.7, "95539"), (0.85, "09/21/2026")])
        self.assertEqual((got["invoice_number"], got["date"]), ("95539", "09/21/2026"))

    def test_where_a_number_ends(self):
        self.assertEqual(found(*HEAD, [(0.1, "Invoice No. 314592/Billing No. 8")])["invoice_number"], "314592")
        self.assertEqual(found(*HEAD, [(0.1, "Invoice No, QT00031")])["invoice_number"], "QT00031")
        self.assertNotIn("invoice_number", found(*HEAD, [(0.1, "Invoice"), (0.3, "INV52 6018")]))  # one number read with a gap, or two
        self.assertEqual(found(*HEAD, [(0.1, "Invoice #"), (0.3, "27416 5")])["invoice_number"], "27416")

    def test_a_number_beside_its_label_outweighs_one_under_a_heading_of_a_table(self):
        rows = (*HEAD, [(0.5, "Invoice Number"), (0.75, "240101Q7723")],
                [(0.1, "INVOICE DATE"), (0.3, "DUE DATE"), (0.5, "INVOICE NUMBER"), (0.75, "PAYMENT")], [(0.1, "12/15/2025"), (0.3, "12/30/2025"), (0.5, "231215Q4410"), (0.75, "0.00")])
        self.assertEqual(found(*rows)["invoice_number"], "240101Q7723")

    def test_a_folio_is_a_bill_and_a_label_read_with_its_first_letter_wrong_is_still_one(self):
        self.assertEqual(found(*HEAD, [(0.1, "Folio No."), (0.3, "518204")])["invoice_number"], "518204")
        self.assertEqual(found(*HEAD, [(0.1, "dnvoice No."), (0.3, "482917")], source="ocr")["invoice_number"], "482917")

    def test_a_name_that_is_also_the_web_address_is_the_sellers(self):
        rows = ([(0.7, "Invoice 31905")], [(0.15, "cedarlawn")], [(0.1, "P.O. Box 771")], [(0.1, "Dayton, OH 45402")], [(0.1, "Bill To")], [(0.1, "Prairie Property Advisors")],
                [(0.1, "Total"), (0.8, "$842.43")], [(0.1, "(937) 555-0142"), (0.5, "www.cedarlawn.com")])
        self.assertEqual(found(*rows, source="ocr")["company"], "cedarlawn")
        rows = ([(0.85, "Hale")], [(0.85, "Mutual.")], [(0.1, "PRAIRIE BOARD OF EDUCATION")], [(0.1, "12 Elm Street")], [(0.1, "Dayton, OH 45402")], [(0.5, "AMOUNT DUE"), (0.8, "710.00")],
                [(0.1, "Pay your invoice online at www.halemutual.com/pay today.")], [(0.1, "HALE MUTUAL INSURANCE BILLING, PO BOX 12 DAYTON OH 45402")])
        self.assertEqual(found(*rows, source="ocr")["company"], "HALE MUTUAL")
        shared = ([(0.1, "Prairie Lawn Care")], *self.TOWN, [(0.1, "Find us on www.facebook.com/prairie and like Facebook")])
        self.assertEqual(found(*shared)["company"], "Prairie Lawn Care")  # a service everyone uses names no seller

    def test_a_word_of_a_form_a_line_sold_and_a_heading_are_no_names(self):
        for word in ("Store", "SALE", "FROM", "ACH INFORMATION", "Shipping Address"):
            self.assertNotIn("company", found([(0.1, word)], *self.TOWN, source="ocr"), word)
        self.assertNotIn("company", found([(0.1, "Sales Receipt")], [(0.1, "Store: QRP"), (0.6, "Workstation, 1")], *self.TOWN[2:], [(0.1, "Tea"), (0.8, "2.00")], source="ocr"))
        self.assertNotIn("company", found([(0.1, "1200 East"), (0.5, "Highway 9")], [(0.1, "Dayton, OH 45402")], *self.TOWN[2:], [(0.1, "Tea"), (0.8, "2.00")], source="ocr"))
        sold = ([(0.3, "MISC FASTENERS"), (0.6, "$3.24")], [(0.3, "MISC FASTENERS"), (0.6, "$3.96")], [(0.3, "MISC FASTENERS"), (0.6, "$4.95")], [(0.3, "TOTAL"), (0.6, "12.15")])
        self.assertEqual(found([(0.3, "HALE HARDWARE")], [(0.3, "410 Main Street")], [(0.3, "Dayton, OH 45402")], *sold, source="ocr")["company"], "HALE HARDWARE")

    def test_the_number_of_the_shop_and_the_town_it_is_in_are_not_its_name(self):
        self.assertEqual(found([(0.1, "Lakeside Fuel, 4120")], *self.TOWN, source="ocr")["company"], "Lakeside Fuel")
        self.assertNotIn("company", found([(0.1, "DAYTON Store 310025")], [(0.1, "1500 Highway 9")], [(0.1, "Dayton, OH 45402")], *self.TOWN[2:], source="ocr"))

    def test_who_a_sentence_says_to_pay(self):
        rows = ([(0.1, "Annual State Fee Invoice")], [(0.1, "Pay the fee online or by check payable")], [(0.1, "to the Harbor Water Authority.")], [(0.1, "Fee"), (0.8, "175.00")],
                [(0.1, "Total"), (0.8, "175.00")])
        self.assertEqual(found(*rows)["company"], "Harbor Water Authority")
        rows = ([(0.1, "Statement of fees")], [(0.1, "Return this part with your check, payable to R.T. Finch Trust.")], [(0.1, "Fee"), (0.8, "175.00")], [(0.1, "Total"), (0.8, "175.00")])
        self.assertEqual(found(*rows)["company"], "R.T. Finch Trust")
        rows = ([(0.1, "Invoice for a notice")], [(0.1, "Make the check payable to Dayton Gazette and mail to the address above.")], [(0.1, "Fee"), (0.8, "175.00")], [(0.1, "Total"), (0.8, "175.00")])
        self.assertEqual(found(*rows)["company"], "Dayton Gazette")

    def test_a_street_read_in_two_parts_still_makes_a_letterhead(self):
        rows = ([(0.3, "HALE WIRELESS")], [(0.3, "1400"), (0.42, "State St")], [(0.25, "Dayton, OH 45402")], *self.TOWN[2:], [(0.1, "Tea"), (0.8, "2.00")])
        self.assertEqual(found(*rows, source="ocr")["company"], "HALE WIRELESS")

    def test_a_line_that_names_the_store_is_kept_only_where_the_page_agrees(self):
        line = [rd.Word(t, (0.1 + i * 0.1, 0.5, 0.18 + i * 0.1, 0.52), 0.9, 99, 1) for i, t in enumerate(("Store:", "4120", "HARLSUM"))]
        r = rd.Reading((rd.Page(612, 792, "ocr", (*page(*HEAD, source="ocr").words, *line)),), ())
        self.assertEqual([f.value for f in rd.label_fields(r) if f.name in ("store", "company")], ["Harbor Office Supply LLC"])


class InReadingTest(unittest.TestCase):
    def test_the_total_reasoned_from_the_page_has_the_name_not_a_line_that_says_total(self):
        p = page(*HEAD, [(0.1, "Total:"), (0.2, "12.00"), (0.5, "hours")], [(0.1, "Subtotal"), (0.8, "$14.00")], [(0.1, "Tax"), (0.8, "$1.00")],
                 [(0.1, "Amount Due"), (0.8, "$15.00")])
        line = [rd.Word(t, (0.1 + i * 0.1, 0.5, 0.18 + i * 0.1, 0.52), 0.9, 99, 1) for i, t in enumerate(("Total:", "12.00"))]
        r = rd.Reading((rd.Page(612, 792, "pdf-text", (*p.words, *line)),), ())
        self.assertEqual([f.value for f in rd.label_fields(r) if f.name == "total"], ["$15.00"])

    def test_a_line_that_agrees_with_the_page_is_kept_as_it_is(self):
        line = [rd.Word(t, (0.1 + i * 0.1, 0.5, 0.18 + i * 0.1, 0.52), 0.9, 99, 1) for i, t in enumerate(("Total:", "$15.00"))]
        r = rd.Reading((rd.Page(612, 792, "pdf-text", (*page(*HEAD).words, *line)),), ())
        self.assertEqual([(f.value, f.evidence) for f in rd.label_fields(r) if f.name == "total"], [("$15.00", ((0, len(page(*HEAD).words) + 1),))])

    def test_a_line_that_says_it_is_a_detail_is_kept_only_where_the_page_agrees(self):
        def lines(source):
            rows = [("Total:", "7.66"), ("Amount", "due:", "7.68"), ("Invoice", "date:", "05/30/2026"), ("Terms:", "Net", "30")]
            words = [rd.Word(t, (0.1 + i * 0.1, 0.5 + n * 0.03, 0.18 + i * 0.1, 0.52 + n * 0.03), 0.9, 99, n) for n, row in enumerate(rows) for i, t in enumerate(row)]
            r = rd.Reading((rd.Page(612, 792, source, (*page(*HEAD).words, *words)),), ())
            return [(f.name, f.value) for f in rd.label_fields(r) if f.name != "company"]
        # Read from pixels, two totals a digit apart are one amount misread once: neither line is an answer.
        self.assertEqual(lines("ocr"), [("invoice_date", "05/30/2026"), ("terms", "Net 30"), ("date", "05/30/2026")])
        self.assertEqual(lines("pdf-text"), [("amount_due", "7.68"), ("invoice_date", "05/30/2026"), ("terms", "Net 30"), ("date", "05/30/2026"), ("total", "7.68")])

    def test_what_a_label_claims_and_whether_two_values_agree(self):
        self.assertEqual([details.claims(n) for n in ("amount_due", "subtotal", "invoice_date", "due_date", "invoice_no", "po_number", "vendor", "terms")],
                         ["total", None, "date", None, "invoice_number", None, "company", None])
        self.assertTrue(details.agrees("total", "$1,277.50 USD", "1277.50"))
        self.assertTrue(details.agrees("date", "May 30, 2026", "05/30/2026"))
        self.assertTrue(details.agrees("invoice_number", "INV 1042", "inv-1042"))
        self.assertFalse(details.agrees("total", "12.00 hours", "$15.00"))

    def test_confidence_is_the_weakest_word_of_the_value(self):
        r = rd.Reading((page(*HEAD, [(0.1, "Total Due"), (0.8, "$15.00")], conf=0.7),), ())
        self.assertEqual({f.name: f.confidence for f in rd.label_fields(r)}["total"], 0.7)

    def test_a_long_page_is_read_quickly_enough(self):
        rows = [[(0.1, f"Total item {i}"), (0.5, "Invoice No"), (0.8, f"{i}.00")] for i in range(3000)]
        self.assertIsInstance(details.find((page(*rows),), TODAY), list)


if __name__ == "__main__":
    unittest.main()


class WiderTest(unittest.TestCase):
    """Receipts and scans of many kinds."""

    def test_the_amount_under_a_line_and_its_tax_is_their_sum_whatever_it_is_called(self):
        slip = (*HEAD, [(0.1, "Soup"), (0.8, "4.50")], [(0.1, "FOOD"), (0.8, "12.38")], [(0.1, "State Tax"), (0.8, "0.75")], [(0.1, "Amcunt"), (0.8, "$13.13")],
                [(0.1, "Gratuity Not Included")])
        self.assertEqual(found(*slip, source="ocr")["total"], "$13.13")
        self.assertNotIn("total", found(*slip[:-2], [(0.1, "Amcunt"), (0.8, "$13.83")], source="ocr"))  # they do not add up to it
        direct = (*HEAD, [(0.1, "SUBTOTAL"), (0.8, "25.40")], [(0.1, "TAX"), (0.8, "2.05")], [(0.1, "TOTAL"), (0.8, "27.46")], [(0.1, "CARD"), (0.8, "27.45")])
        self.assertEqual(found(*direct, source="ocr")["total"], "27.45")  # the subtotal and its tax make the amount just under them

    def test_a_total_with_its_first_letter_cut_off_and_a_one_read_as_a_bracket(self):
        cut = (*HEAD, [(0.1, "Tea"), (0.8, "71.00")], [(0.1, "OTAL"), (0.8, "$81.63")])
        self.assertEqual(found(*cut, source="ocr")["total"], "$81.63")
        self.assertEqual(found(*HEAD, [(0.1, "Amount Due"), (0.8, "$7.3)")], source="ocr")["total"], "$7.31")
        self.assertEqual(found(*HEAD, [(0.1, "Balance Due"), (0.8, "{4.95")], source="ocr")["total"], "14.95")
        self.assertNotIn("total", found(*HEAD, [(0.1, "Amount Due"), (0.8, "(7.3)")], source="ocr"))  # in brackets: no amount
        self.assertNotIn("total", found(*HEAD, [(0.1, "Amount Due"), (0.8, "$7.3)")]))  # a PDF's own text is as printed

    def test_under_the_total_column_of_the_lines_sold_is_a_lines_total(self):
        table = (*HEAD, [(0.1, "Description"), (0.4, "Qty"), (0.6, "Price"), (0.8, "Total")], [(0.1, "Ginger tea"), (0.4, "1"), (0.6, "3.75"), (0.8, "3.75")],
                 [(0.1, "Rice bowl"), (0.4, "2"), (0.6, "6.00"), (0.8, "12.00")])
        self.assertNotIn("total", found(*table))
        self.assertEqual(found(*table, [(0.1, "Total"), (0.8, "15.75")])["total"], "15.75")

    def test_only_a_card_payment_for_another_amount_puts_the_total_in_doubt(self):
        cash = (*HEAD, [(0.1, "Amount Due"), (0.8, "$7.09")], [(0.1, "Tender"), (0.8, "$50.00")])
        self.assertEqual(found(*cash, source="ocr")["total"], "$7.09")  # the change was not read; what was handed over is more than the total
        card = (*HEAD, [(0.1, "Amount Due"), (0.8, "$7.09")], [(0.1, "VISA"), (0.8, "$9.09")])
        self.assertNotIn("total", found(*card, source="ocr"))

    def test_a_day_read_with_a_letter_for_its_one_and_a_date_read_with_gaps(self):
        self.assertEqual(found(*HEAD, [(0.1, "Table 4"), (0.6, "APRI1'26 4:03PM")], source="ocr")["date"], "APR11'26")
        self.assertEqual(found(*HEAD, [(0.1, "Bill 21/ 10/2026 19:42")], source="ocr")["date"], "21/10/2026")

    def test_a_transaction_number_and_no_number_from_a_street(self):
        self.assertEqual(found(*HEAD, [(0.1, "Tran # 5187-4"), (0.6, "04/09/26")])["transaction_number"], "5187-4")
        street = (*HEAD, [(0.1, "Invoice")], [(0.1, "12 Mill Road Suite 200")], [(0.1, "Total"), (0.8, "40.00")])
        self.assertNotIn("invoice_number", found(*street))

    def test_the_one_number_beside_the_date_under_the_word_invoice_when_no_heading_was_read(self):
        box = ([(0.1, "Harbor Office Supply LLC"), (0.8, "Invoice")], [(0.1, "410 Main Street")], [(0.1, "Dayton, OH 45402")], [(0.7, "9/1/2026"), (0.9, "4193")],
               [(0.1, "Bill To")], [(0.1, "Prairie Schools")], [(0.1, "Total"), (0.8, "40.00")])
        self.assertEqual(found(*box, source="ocr")["invoice_number"], "4193")
        two = (*box[:3], [(0.5, "9/1/2026"), (0.7, "4193"), (0.9, "0023871")], *box[4:])
        self.assertNotIn("invoice_number", found(*two, source="ocr"))  # which of the two is it?
        left = (*box[:3], [(0.1, "9/1/2026"), (0.3, "4193")], *box[4:])
        self.assertNotIn("invoice_number", found(*left, source="ocr"))  # not in the box at the head of the page
        labelled = (*box, [(0.1, "Invoice No. 7001")])
        self.assertEqual(found(*labelled, source="ocr")["invoice_number"], "7001")

    def test_what_kind_of_business_it_is_counts_for_a_name_and_joins_the_line_above(self):
        plain = ([(0.3, "BLUE HERON")], [(0.1, "Table 7"), (0.6, "Guests 2")], [(0.1, "Pad Thai"), (0.8, "12.00")], [(0.1, "TOTAL"), (0.8, "12.00")])
        self.assertNotIn("company", found(*plain, source="ocr"))  # one line at the head of a slip: too little
        self.assertEqual(found([(0.3, "BLUE HERON BAKERY")], *plain[1:], source="ocr")["company"], "BLUE HERON BAKERY")
        two = ([(0.3, "CEDAR GROVE")], [(0.3, "THAI RESTAURANT")], [(0.3, "410 Main Street")], *plain[1:])
        self.assertEqual(found(*two, source="ocr")["company"], "CEDAR GROVE THAI RESTAURANT")

    def test_a_name_read_with_doubt_needs_more_than_its_place(self):
        slip = ([(0.3, "HARTWELL FUEL")], [(0.3, "410 Main Street")], [(0.1, "Pump 4"), (0.8, "12.00")], [(0.1, "TOTAL"), (0.8, "12.00")])
        self.assertEqual(found(*slip, source="ocr")["company"], "HARTWELL FUEL")
        self.assertNotIn("company", found(*slip, conf=0.85, source="ocr"))
        self.assertEqual(found(*slip, conf=0.85)["company"], "HARTWELL FUEL")  # a PDF's own text is as printed

    def test_a_logos_mark_an_apostrophe_and_how_the_food_was_ordered(self):
        slip = ([(0.3, "@HARTWELL FUEL")], [(0.3, "410 Main Street")], [(0.1, "Pump 4"), (0.8, "12.00")], [(0.1, "TOTAL"), (0.8, "12.00")])
        self.assertEqual(found(*slip, source="ocr")["company"], "HARTWELL FUEL")
        self.assertEqual(found([(0.3, "Mr. Finch’s")], *slip[1:], source="ocr")["company"], "Mr. Finch’s")
        for words in ("Eat In", "DINE IN", "Take Out", "To Go", "Guest Check"):
            self.assertNotIn("company", found([(0.3, words)], *slip[1:], source="ocr"), words)

    def test_the_shop_a_receipt_thanks_you_for_coming_to(self):
        slip = ([(0.1, "Reg 4"), (0.6, "Cashier 12")], [(0.1, "Notebook"), (0.8, "12.00")], [(0.1, "TOTAL"), (0.8, "12.00")],
                [(0.1, "Thank you for shopping at Larkspur Books")])
        self.assertEqual(found(*slip, source="ocr")["company"], "Larkspur Books")
        self.assertNotIn("company", found(*slip[:-1], [(0.1, "Thank you for shopping with us")], source="ocr"))

    def test_a_number_label_as_a_picture_gives_it_and_the_number_of_a_sales_receipt(self):
        for label in ("Invoice Ne", "Invoice N°", "Involce No.", "Inyoice #", "Invoice Nurnber", "Invoice H"):
            self.assertEqual(found(*HEAD, [(0.5, f"{label} 10023")], source="ocr").get("invoice_number"), "10023", label)
        self.assertEqual(found(*HEAD, [(0.5, "Sales Receipt No. 10023")])["receipt_number"], "10023")
        self.assertEqual(found(*HEAD, [(0.5, "Service Invoice #"), (0.8, "10023")])["invoice_number"], "10023")
        for label in ("Sales Order No.", "Customer No.", "Invoice Net"):  # another paper's number, the buyer's, and no number at all
            self.assertFalse([k for k in found(*HEAD, [(0.5, f"{label} 10023")]) if k.endswith("number")], label)

    def test_the_one_amount_of_a_page_that_names_no_total_is_the_total(self):
        bill = (*HEAD, [(0.1, "Pond treatment, third quarter"), (0.8, "$600.00")])
        self.assertEqual(found(*bill, [(0.1, "Thank you")])["total"], "$600.00")
        self.assertEqual(found(*bill, [(0.1, "Amount"), (0.8, "$600.00")], source="ocr")["total"], "$600.00")
        self.assertNotIn("total", found(*bill, [(0.1, "Tax 40.")], source="ocr"))  # a tax was added, how much could not be read
        self.assertNotIn("total", found(*bill, [(0.1, "Tip")], source="ocr"))  # written in by hand
        self.assertNotIn("total", found(*bill, [(0.1, "Second visit"), (0.8, "$150.00")]))  # two amounts: which is asked for?

    def test_the_amount_that_the_lines_above_it_add_up_to_is_the_total_without_the_word(self):
        lines = (*HEAD, [(0.1, "Mowing"), (0.8, "$110.00")], [(0.1, "Mileage"), (0.8, "$174.72")], [(0.1, "Clerical work"), (0.8, "$27.50")])
        self.assertEqual(found(*lines, [(0.8, "$312.22")])["total"], "$312.22")
        self.assertEqual(found(*lines, [(0.8, "$312.22")], source="ocr")["total"], "$312.22")
        self.assertNotIn("total", found(*lines, [(0.8, "$412.22")]))
        self.assertNotIn("total", found(*lines[:-1], [(0.8, "$284.72")]))  # two lines add up to a third by chance too often

    def test_a_firms_name_with_a_stray_mark_before_it_is_still_the_letterhead(self):
        rows = ([(0.1, "4 Hartwell Supply, Inc.")], *HEAD[1:], [(0.1, "Bill To")], [(0.1, "Prairie Schools")], [(0.1, "Total"), (0.8, "5.00")])
        self.assertEqual(found(*rows, source="ocr")["company"], "Hartwell Supply, Inc")

    def test_a_date_with_two_kinds_of_dash_and_no_such_month_does_not_stop_the_reading(self):
        self.assertEqual(found(*HEAD, [(0.1, "Date"), (0.3, "62/14-19")], source="ocr")["date"], "02/14-19")
        self.assertNotIn("date", found(*HEAD, [(0.1, "Date"), (0.3, "62/45-19")], source="ocr"))

    def test_a_number_read_in_two_parts_that_all_but_touch_is_one_number(self):
        p = page(*HEAD, [(0.1, "Invoice"), (0.3, "INV52 6018")], source="ocr")
        self.assertNotIn("invoice_number", details_of(p))  # a space apart: one number with a gap, or two numbers
        words = [dataclasses.replace(w, box=(w.box[0] - 0.008, w.box[1], w.box[2] - 0.008, w.box[3])) if w.text == "6018" else w for w in p.words]
        self.assertEqual(details_of(dataclasses.replace(p, words=tuple(words)))["invoice_number"], "INV526018")
        self.assertNotIn("invoice_number", details_of(dataclasses.replace(p, words=tuple(words), source="pdf-text")))  # a PDF's own text has its spaces as printed

    def test_a_small_firms_name_is_before_the_at_of_its_shared_mail_address(self):
        shared = "@" + "gmail" + ".com"  # put together here: no file of the project holds an address at a real mail service
        rest = ([(0.6, "INVOICE")], [(0.6, "Invoice # 7001")], [(0.1, "Bill To")], [(0.1, "Prairie Schools")], [(0.1, "12 Elm Street")], [(0.5, "Total"), (0.8, "$400.00")])
        numbered = ([(0.1, "410 Hartwell Signs")], *rest)  # a name that starts as a street does
        self.assertEqual(found(*numbered, [(0.5, "410hartwellsigns" + shared)])["company"], "410 Hartwell Signs")
        self.assertNotIn("company", found(*numbered))
        doubtful = ([(0.1, "Hartwell Signs")], *rest)
        self.assertEqual(found(*doubtful, [(0.5, "gohartwellsigns" + shared)], conf=0.85, source="ocr")["company"], "Hartwell Signs")
        self.assertNotIn("company", found(*doubtful, [(0.5, "Questions? Write to frontdesk2026" + shared)], conf=0.85, source="ocr"))  # another mailbox

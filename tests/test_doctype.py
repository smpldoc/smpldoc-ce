"""The type a document gets as it is read (docs/TYPES.md): eight built-in types, `document` for the rest, and the
operator's own tags, found by the words printed on it."""
import time
import unittest

from smpldoc.domain import doctype as dt


def kind(text, **kw):
    return dt.decide(text, **kw)[0]


class BuiltInTypesTest(unittest.TestCase):
    CASES = {
        "bill": ["INVOICE\nExample Supply Co\nInvoice No. 4471\nTotal Due $1,240.00", "Your electricity bill\nBilling period May\nAmount due 80.00"],
        "receipt": ["Corner Coffee\n18 High Street\n12/03/2026 08:41\nFlat white 4.80\nTOTAL $4.80\nVISA **** 4242\nThank you"],
        "statement": ["Statement of account\nOpening balance 10.00\nClosing balance 12.00"],
        "order": ["PURCHASE ORDER\nPO Number PO-7781\nOrder Total $2,310.00", "QUOTATION\nExample Supply Co\nQuote No. Q-118\nTotal $860.00"],
        "delivery": ["DELIVERY NOTE\nSample Logistics\nDN-20418\n24 x Carton A4"],
        "contract": ["COMMERCIAL LEASE AGREEMENT\nThis Lease Agreement is made between the parties"],
        "resume": ["Jordan Sample\njordan@example.com 555 0100\nExperience\nWarehouse Supervisor\nEducation\nBA Business\nSkills\nExcel"],
        "identity": ["PASSPORT\nSurname SAMPLE\nNationality EXAMPLELAND\nDate of birth 01 JAN 1990"],
        "document": ["Dear customer,\nWe moved.\nKind regards", "", "Lunch menu\nSoup\nBread"],
    }

    def test_each_type_is_found_from_its_own_words(self):
        for want, texts in self.CASES.items():
            for text in texts:
                with self.subTest(want=want, text=text[:20]):
                    self.assertEqual(kind(text), want)

    def test_there_are_eight_types_and_one_for_the_rest(self):
        self.assertEqual(len(dt.TYPES), 9)
        self.assertEqual(set(self.CASES), set(dt.TYPES))

    def test_the_file_name_helps_with_a_resume(self):
        self.assertEqual(kind("Jordan Sample\nEducation\nBA Business", filename="CV_Jordan.pdf"), "resume")
        self.assertEqual(kind("Lunch menu", filename="cv.pdf"), "document")  # a name alone is not enough

    def test_a_bill_paid_by_card_is_still_a_bill(self):
        self.assertEqual(kind("INVOICE\nInvoice No. 1\nTotal $5.00\nPaid by Visa"), "bill")

    def test_it_is_light(self):
        text = "Total VISA experience education " * 20_000
        started = time.perf_counter()
        dt.decide(text, tags=[dt.Tag("t", "bill", ("nowhere",))] * dt.MAX_TAGS)
        self.assertLess(time.perf_counter() - started, 1.0)


class TagsTest(unittest.TestCase):
    POWER = dt.Tag("power-bill", "bill", ("Pacific Power", "kWh"))
    BANK = dt.Tag("bank-change", "", ("new bank details",))

    def test_a_tag_is_found_when_every_marker_is_on_the_document(self):
        text = "PACIFIC   POWER\nYou used 400 kwh"
        self.assertEqual(dt.decide(text, tags=[self.POWER]), ("bill", ("power-bill",)))
        self.assertEqual(dt.decide("Pacific Power", tags=[self.POWER]), ("document", ()))

    def test_a_marker_is_whole_words(self):
        self.assertEqual(dt.decide("Pacific Powerboats kWh", tags=[self.POWER])[1], ())

    def test_a_marker_broken_over_two_lines_is_found(self):
        self.assertEqual(dt.decide("our new bank\ndetails are", tags=[self.BANK]), ("document", ("bank-change",)))

    def test_a_tag_with_no_type_leaves_the_type_alone_and_several_can_match(self):
        text = "INVOICE\nInvoice No. 1\nPacific Power kWh\nnew bank details\nTotal $5.00"
        self.assertEqual(dt.decide(text, tags=[self.BANK, self.POWER]), ("bill", ("bank-change", "power-bill")))

    def test_what_a_tag_may_be(self):
        self.assertEqual(dt.validate_tag("rent", {"type": "contract", "markers": [" 12  Mill Road ", "rent"]}),
                         {"type": "contract", "markers": ["12 Mill Road", "rent"]})
        for name, settings in (("Bad Name", {"markers": ["rent"]}), ("rent", {"markers": []}), ("rent", {"markers": ["a"]}),
                               ("rent", {"type": "nope", "markers": ["rent"]}), ("bill", {"markers": ["rent"]}),
                               ("rent", {"markers": ["x" * 81]}), ("rent", {"markers": ["ab"] * 11})):
            with self.subTest(name=name, settings=settings), self.assertRaises(ValueError):
                dt.validate_tag(name, settings)


if __name__ == "__main__":
    unittest.main()

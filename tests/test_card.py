"""Quick-read cards (docs/BUNDLE_FORMAT.md): what a document is, who it is between, its dates and totals, in a
few hundred bytes. Made from the document's own text and fields, offline, by rules anyone can read.
Anything the rules cannot be sure of is left out rather than guessed."""
import json
import unittest

from smpldoc.domain import card as cd


def make(text, fields=(), subject="", fallback="Scan", pages=1, scanned=False):
    return cd.make_card(text=text, fields=list(fields), subject=subject, fallback_title=fallback, pages=pages, scanned=scanned)


INVOICE = """Example Supply Co
Invoice
Invoice number: INV-1042
Invoice date: 28 November 2026
Due date: 2026-12-28
Bill to: Acme Ltd
Subtotal: $1,000.00
Tax: $234.56
Total: $1,234.56
Thank you for your business. Please pay within 30 days.
"""
INVOICE_FIELDS = [("invoice_number", "INV-1042"), ("invoice_date", "28 November 2026"), ("due_date", "2026-12-28"),
                  ("bill_to", "Acme Ltd"), ("subtotal", "$1,000.00"), ("tax", "$234.56"), ("total", "$1,234.56")]


class KindTest(unittest.TestCase):
    def test_an_invoice(self):
        c = make(INVOICE, INVOICE_FIELDS)
        self.assertEqual((c["kind"], c["category"], c["language"]), ("invoice", "financial", "en"))

    def test_each_kind_from_its_own_words(self):
        samples = {
            "receipt": "Receipt\nThank you for your purchase\nPaid by card ending 4242\nChange due: 0.00",
            "statement": "Account statement\nOpening balance: 100.00\nClosing balance: 80.00\nfor the period 1-30 Nov",
            "contract": "Service Agreement\nThis agreement is made between the parties hereby agreed\nTerms and conditions\nSignature",
            "delivery-note": "Delivery note\nDelivery note number: DN-77\nItems shipped: 40 pallets\nReceived by:",
            "purchase-order": "Purchase order\nPO number: PO-5521\nPlease supply the following items\nShip to: Acme",
            "letter": "Dear Ms Smith,\nThank you for your letter of 3 November. We will reply shortly.\nYours sincerely,\nJ. Doe",
            "bill": "Your electricity bill\nBilling period: 1 Oct to 31 Oct\nMeter reading 4412\nAmount due: 88.10",
            "form": "Application form\nPlease complete all sections in block capitals\nFull name:\nDate of birth:",
        }
        for kind, text in samples.items():
            self.assertEqual(make(text)["kind"], kind, text)

    def test_other_languages(self):
        self.assertEqual(make("Rechnung\nRechnungsnummer: R-1\nDatum: 01.12.2026\nGesamtbetrag: 12,50 EUR\nVielen Dank für Ihren Auftrag")["kind"], "invoice")
        self.assertEqual(make("Facture\nNuméro de facture : F-9\nMontant total : 99,00 €\nMerci pour votre confiance")["kind"], "invoice")
        self.assertEqual(make("Lieferschein\nLieferscheinnummer: L-4\nWare erhalten")["kind"], "delivery-note")

    def test_unknown_stays_unknown(self):
        c = make("Meeting notes\nWe talked about the roadmap and the weather.")
        self.assertEqual((c["kind"], c["category"]), ("document", "other"))
        self.assertEqual(make("")["kind"], "document")

    def test_a_single_passing_word_is_not_enough(self):
        self.assertEqual(make("The project plan mentions an invoice once, among many other things to do.")["kind"], "document")

    def test_categories_follow_kinds_and_identity_documents_are_noticed(self):
        self.assertEqual(make(samples_contract())["category"], "legal")
        self.assertEqual(make("Delivery note\nDelivery note number: 1\nItems shipped")["category"], "logistics")
        self.assertEqual(make("Dear Sir,\nYours faithfully,\nA")["category"], "correspondence")
        self.assertEqual(make("Application form\nPassport number:\nDate of birth:\nNationality:")["category"], "identity")


def samples_contract():
    return "Employment Contract\nThis contract is made between the parties\nhereby agree\nSignature of employee"


class DatesTest(unittest.TestCase):
    def test_labelled_dates_become_named_iso_dates(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS)["dates"], {"issued": "2026-11-28", "due": "2026-12-28"})

    def test_date_formats(self):
        for value, iso in [("2026-12-01", "2026-12-01"), ("1 December 2026", "2026-12-01"), ("December 1, 2026", "2026-12-01"),
                           ("Dec 1 2026", "2026-12-01"), ("01-Dec-2026", "2026-12-01"), ("1. Dezember 2026", "2026-12-01"),
                           ("1er décembre 2026", "2026-12-01"), ("25/12/2026", "2026-12-25"), ("12/25/2026", "2026-12-25"),
                           ("01.12.2026", "2026-12-01"), ("2026/12/01", "2026-12-01")]:
            self.assertEqual(cd.parse_date(value), iso, value)

    def test_ambiguous_or_impossible_dates_are_left_out(self):
        for value in ("03/04/2026", "31/02/2026", "2026-13-01", "soon", "", "1/1/26", "99 December 2026"):
            self.assertIsNone(cd.parse_date(value), value)

    def test_dot_dates_are_day_first(self):
        self.assertEqual(cd.parse_date("03.04.2026"), "2026-04-03")  # the dotted style is never month-first

    def test_names(self):
        dates = make("x", [("order_date", "2026-01-02"), ("delivery_date", "2026-01-05"), ("payment_due", "2026-02-01"),
                           ("date", "2026-01-01"), ("expiry", "2027-01-01")])["dates"]
        self.assertEqual(dates, {"order": "2026-01-02", "delivery": "2026-01-05", "due": "2026-02-01", "issued": "2026-01-01",
                                 "expiry": "2027-01-01"})

    def test_the_first_value_for_a_name_wins_and_there_is_a_limit(self):
        dates = make("x", [("date", "2026-01-01"), ("date", "2026-05-05")] + [(f"d{i}_date", "2026-01-01") for i in range(40)])["dates"]
        self.assertEqual(dates["issued"], "2026-01-01")
        self.assertLessEqual(len(dates), cd.MAX_DATES)


class TotalsTest(unittest.TestCase):
    def test_labelled_amounts_with_one_currency(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS)["totals"],
                         {"currency": "USD", "subtotal": "1000.00", "tax": "234.56", "total": "1234.56"})

    def test_amount_formats(self):
        for value, amount in [("1,234.56", "1234.56"), ("1.234,56", "1234.56"), ("1 234,56", "1234.56"), ("12,50 EUR", "12.50"),
                              ("€99", "99"), ("(12.00)", "-12.00"), ("-5.5", "-5.5"), ("USD 1,000", "1000"), ("1'234.50 CHF", "1234.50"),
                              ("0.75", "0.75"), ("1,234", "1234"), ("12,5", "12.5")]:
            self.assertEqual(cd.parse_amount(value)[0], amount, value)

    def test_not_amounts(self):
        for value in ("", "n/a", "see attached", "1.2.3", "12 items and 4 boxes", "1e9", "9" * 30):
            self.assertIsNone(cd.parse_amount(value)[0], value)

    def test_currency_from_symbols_and_codes(self):
        self.assertEqual(cd.parse_amount("€12")[1], "EUR")
        self.assertEqual(cd.parse_amount("£12")[1], "GBP")
        self.assertEqual(cd.parse_amount("12 chf")[1], "CHF")
        self.assertEqual(cd.parse_amount("$12")[1], "USD")
        self.assertIsNone(cd.parse_amount("12")[1])

    def test_mixed_currencies_name_none(self):
        totals = make("x", [("total", "€12"), ("tax", "$2")])["totals"]
        self.assertNotIn("currency", totals)
        self.assertEqual(totals, {"total": "12", "tax": "2"})

    def test_a_currency_named_once_in_the_text_counts(self):
        self.assertEqual(make("All amounts in EUR\nTotal: 12.00", [("total", "12.00")])["totals"], {"currency": "EUR", "total": "12.00"})

    def test_names(self):
        totals = make("x", [("amount_due", "5"), ("balance_due", "6"), ("grand_total", "7"), ("vat", "1"), ("net_amount", "4")])["totals"]
        self.assertEqual(totals, {"amount_due": "5", "total": "7", "tax": "1", "net": "4"})


class PartiesTitleSummaryTest(unittest.TestCase):
    def test_parties_from_labelled_fields_in_order_without_repeats(self):
        c = make("x", [("from", "Example Supply Co"), ("bill_to", "Acme Ltd"), ("ship_to", "Acme Ltd"), ("vendor", " ")])
        self.assertEqual(c["parties"], ["Example Supply Co", "Acme Ltd"])

    def test_without_a_from_field_the_first_line_of_an_invoice_is_its_issuer(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS)["parties"], ["Example Supply Co", "Acme Ltd"])

    def test_title_names_the_kind_its_number_and_who_it_is_from(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS)["title"], "Invoice INV-1042 from Example Supply Co")
        po = make("Purchase order\nPO number: PO-5521\nPlease supply", [("po_number", "PO-5521")])
        self.assertEqual(po["title"], "Purchase order PO-5521")

    def test_a_label_that_is_just_the_kind_holds_its_number(self):
        self.assertEqual(make("Example Co\nInvoice: 4471\nTotal: 5", [("invoice", "4471"), ("total", "5")])["title"],
                         "Invoice 4471 from Example Co")
        self.assertEqual(make("Invoice\nInvoice: see below\nTotal: 5", [("invoice", "see below")])["title"], "Invoice")

    def test_an_unknown_document_keeps_the_subject_or_file_name(self):
        self.assertEqual(make("hello there", subject="", fallback="scan-0001")["title"], "scan-0001")

    def test_summary_is_one_plain_sentence_from_what_was_found(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS, pages=2)["summary"],
                         "Invoice INV-1042 from Example Supply Co to Acme Ltd. Total 1234.56 USD. Issued 2026-11-28, due 2026-12-28. 2 pages.")
        self.assertEqual(make("hello", pages=1)["summary"], "1 page.")

    def test_tags_say_what_kind_of_copy_it_is(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS)["tags"], ["invoice", "financial"])
        self.assertEqual(make(INVOICE, INVOICE_FIELDS, scanned=True)["tags"], ["invoice", "financial", "scanned"])


class LanguageTest(unittest.TestCase):
    def test_common_languages(self):
        cases = {"en": "Thank you for your order. The goods will be delivered to you and the invoice is attached for the account.",
                 "de": "Vielen Dank für Ihre Bestellung. Die Ware wird an Sie geliefert und die Rechnung ist für das Konto beigefügt.",
                 "fr": "Merci pour votre commande. Les marchandises vous seront livrées et la facture est jointe pour le compte.",
                 "es": "Gracias por su pedido. La mercancía se le entregará y la factura se adjunta para la cuenta del cliente.",
                 "it": "Grazie per il vostro ordine. La merce vi sarà consegnata e la fattura è allegata per il conto del cliente.",
                 "nl": "Bedankt voor uw bestelling. De goederen worden aan u geleverd en de factuur is bijgevoegd voor het account.",
                 "pt": "Obrigado pela sua encomenda. A mercadoria será entregue e a fatura está anexada para a conta do cliente."}
        for lang, text in cases.items():
            self.assertEqual(make(text)["language"], lang, text)

    def test_too_little_text_is_undetermined(self):
        self.assertEqual(make("INV-1042 1234.56")["language"], "und")
        self.assertEqual(make("")["language"], "und")


class SafetyTest(unittest.TestCase):
    def test_every_card_is_small_and_valid_for_the_schema(self):
        from smpldoc.domain import bundle
        fields = [(f"from_{i}", "P" * 300) for i in range(30)] + [("invoice_number", "N" * 500), ("total", "1" * 15)]
        c = make(("Invoice\nInvoice number: x\n" + "word " * 50_000), fields, pages=999)
        raw = json.dumps(c, ensure_ascii=False, indent=2).encode()
        self.assertLessEqual(len(raw), bundle.CARD_MAX_BYTES)
        from smpldoc.domain import schema_check
        self.assertEqual(schema_check.check(c, bundle.schema("card")), [])

    def test_control_characters_never_reach_the_card(self):
        c = make("Invoice\nInvoice number: A\x1b[31mB\nTotal: 5", [("invoice_number", "A\x1b[31mB"), ("from", "Evil\x00Co\n")])
        self.assertNotRegex(json.dumps(c), r"\\u00(0|1)|\\u007f|\\n")

    def test_the_same_input_gives_the_same_card(self):
        self.assertEqual(make(INVOICE, INVOICE_FIELDS), make(INVOICE, INVOICE_FIELDS))


if __name__ == "__main__":
    unittest.main()

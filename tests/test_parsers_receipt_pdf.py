"""Tests for parsers/receipt_pdf.py, on the made-up PDFs of tests/make_receipt_pdf.py."""

import io
import unittest
from pathlib import Path
from unittest import mock

from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from statement_etl.autoimport import gmail
from statement_etl.parsers import grab, green_gsm, receipt_pdf
from statement_etl.parsers.common import StatementError
from tests import make_receipt_pdf as pdfs
from tests.test_parsers_apple import message

FIXTURES = Path(__file__).parent / "fixtures"
PRIVATE = ("Juan", "Dela Cruz", "example.test", "A-A1", "1000000001", "840", "1,150", "Grill")


def read(pages):
    return receipt_pdf.read_receipt(io.BytesIO(pdfs.pdf_bytes(*pages)))


def changed(pages, old, new):
    """The pages with `old` replaced by `new` wherever it's printed."""
    assert any(old in text for lines in pages for _x, _top, text in lines)
    return [[(x, top, text.replace(old, new)) for x, top, text in lines] for lines in pages]


class SameAsTheEmailTest(unittest.TestCase):
    """The PDF and the email it was printed from give the same receipt."""

    def test_grab(self):
        for pages, email in (
            (pdfs.FOOD, "food_gcash"),
            (pdfs.RIDE, "ride_grabpay"),
            (pdfs.RIDE_CARD, "ride_card"),
        ):
            with self.subTest(email):
                text = (FIXTURES / f"grab/{email}.txt").read_text(encoding="utf-8")
                self.assertEqual(read(pages), (grab, grab.parse_receipt(text)))

    def test_green_gsm(self):
        html = (FIXTURES / "green_gsm/ride_card.html").read_text(encoding="utf-8")
        receipt = green_gsm.parse_receipt(gmail.html_text(message(html)))
        self.assertEqual(read(pdfs.GREEN_GSM), (green_gsm, receipt))

    def test_food_printed_in_one_column(self):
        left = [line for line in pdfs.FOOD[0][1:-1] if line[0] < 283 or line[1] < 393]
        right = [line for line in pdfs.FOOD[0][1:-1] if line not in left]
        total = pdfs.FOOD[1][3:5]
        stacked = [left, [(115 + x - 288, top, text) for x, top, text in right], total]
        self.assertEqual(read(stacked), read(pdfs.FOOD))

    def test_print_dates_of_other_countries(self):
        for printed in ("28/12/2026, 09:15", "28.12.26, 09:15", "2026-12-28 09:15"):
            with self.subTest(printed):
                pages = changed(pdfs.RIDE, "12/28/26, 9:15 AM", printed)
                self.assertEqual(read(pages), read(pdfs.RIDE))


class RefusedTest(unittest.TestCase):
    def assert_refused(self, error, pages):
        with self.assertRaises(StatementError) as raised:
            read(pages)
        self.assertIn(error, str(raised.exception))
        for private in PRIVATE:
            self.assertNotIn(private, str(raised.exception))

    def test_more_than_one_receipt(self):
        for pages in (pdfs.FOOD + pdfs.RIDE, pdfs.RIDE + pdfs.RIDE, pdfs.GREEN_GSM + pdfs.FOOD):
            self.assert_refused("more than one receipt", pages)
        self.assert_refused("more than one receipt", [pdfs.GREEN_GSM[0]] + [[]] * 10)

    def test_no_text_or_another_sender(self):
        self.assert_refused("scan or a screenshot", [[]])
        maya = [[(34, 94, "You sent ₱ 1,150.00 as payment for SAMPLE SHOP INC.")]]
        self.assert_refused("isn't a receipt from Grab or Green GSM", maya)
        shop = changed(pdfs.GREEN_GSM, "GREEN", "SAMPLE")
        self.assert_refused("the payment is to another shop", shop)

    def test_not_a_pdf_or_locked(self):
        with self.assertRaisesRegex(StatementError, "couldn't be read as a PDF"):
            receipt_pdf.read_receipt(io.BytesIO(b"Juan Dela Cruz"))
        locked = PdfminerException(PDFPasswordIncorrect())
        with (
            mock.patch("statement_etl.parsers.common.pdfplumber.open", side_effect=locked),
            self.assertRaisesRegex(StatementError, "locked with a password"),
        ):
            receipt_pdf.read_receipt(io.BytesIO())

    def test_an_unknown_way_of_paying(self):
        error = "paid in a way the app doesn't know"
        self.assert_refused(error, changed(pdfs.FOOD, "GCash", "Juan Cash"))
        self.assert_refused(error, pdfs.ride("210.00", "Cash 210.00"))
        self.assert_refused(error, changed(pdfs.GREEN_GSM, "Visa 400000XXXXXX1234", "Juan Wallet"))

    def test_ride_payments_and_totals(self):
        for error, pages in (
            (
                "more than one payment method (2)",
                pdfs.ride("210.00", "GCash 100.00", "1234 110.00"),
            ),
            ("do not add up to the total", pdfs.ride("210.00", "GCash 100.00")),
            ('no payment method after "Paid by"', pdfs.ride("210.00", "GCash")),
            ('no payment method after "Paid by"', pdfs.ride("210.00", "Juan Dela Cruz GCash ₱")),
            ("its two totals are different", pdfs.ride("210.00", "GCash 210.00", breakdown="1.00")),
            ("the total is 0.00", pdfs.ride("0.00", "GCash 0.00")),
        ):
            with self.subTest(error):
                self.assert_refused(error, pages)

    def test_a_missing_field(self):
        for error, pages, label in (
            ("no booking code", pdfs.FOOD, "Booking code"),
            ("no pick-up time", pdfs.FOOD, "Pick-up time:"),
            ("no total", pdfs.FOOD, "TOTAL (INCL. TAX)"),
            ("no payment method", pdfs.FOOD, "Payment Method:"),
            ("no receipt summary", pdfs.FOOD, "Receipt Summary"),
            ("no booking ID", pdfs.RIDE, "Booking ID:"),
            ("no pick-up date", pdfs.RIDE, "Picked up on"),
            ("no total", pdfs.RIDE, "₱"),
            ("no payment method", pdfs.RIDE, "Paid by"),
            ("no transaction date", pdfs.GREEN_GSM, "Transaction Date/Time"),
        ):
            with self.subTest(error, label=label):
                self.assert_refused(error, changed(pages, label, "x"))


if __name__ == "__main__":
    unittest.main()

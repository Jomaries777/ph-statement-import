"""
Tests for parsers/maya_receipt.py. The emails in tests/fixtures/maya_receipt/ are
made up, shaped like Maya's; html_text() is what the import gives the parser.
"""

import base64
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from statement_etl.autoimport import gmail
from statement_etl.autoimport.email_lines import email_lines
from statement_etl.parsers import maya_receipt
from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import payment_label

FIXTURES = Path(__file__).parent / "fixtures/maya_receipt"
CARD = (FIXTURES / "card.html").read_text(encoding="utf-8")
QRPH = (FIXTURES / "qrph.html").read_text(encoding="utf-8")
CARD_DOTS = "&bull;&bull;&bull;&bull; " * 3
PRIVATE = ("Juan", "09170005678", "11111111-aaaa", "SAMPLE", "1,500")


def message(html):
    data = base64.urlsafe_b64encode(html.encode()).decode()
    return {"payload": {"mimeType": "text/html", "body": {"data": data}}}


def parse(html, old="", new="", count=-1):
    """The receipt, with `old` in the email replaced by `new` (`count` times, or everywhere)."""
    assert old in html
    return maya_receipt.parse_receipt(gmail.html_text(message(html.replace(old, new, count))))


class MayaReceiptTest(unittest.TestCase):
    def assert_refused(self, error, *args):
        with self.assertRaises(StatementError) as raised:
            parse(*args)
        self.assertIn(error, str(raised.exception))
        for private in PRIVATE:
            self.assertNotIn(private, str(raised.exception))

    def test_paid_by_card(self):
        r = parse(CARD)
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment, r.payee),
            (
                "purchase",
                "11111111-aaaa-4bbb-8ccc-000000000001",
                date(2026, 12, 5),
                Decimal("1500.00"),
                "card:1234",
                "SAMPLE SHOP INC",
            ),
        )

    def test_paid_by_qr_ph_keeps_only_the_last_4_digits(self):
        r = parse(QRPH)  # with purchase details, and a dot in the shop's name
        self.assertEqual(
            (r.date, r.total, r.payment, r.payee),
            (date(2026, 12, 6), Decimal("420.00"), "qrph:5678", "SAMPLE TERMINAL .PH"),
        )
        self.assertNotIn("0917000", str(r))
        self.assertEqual(payment_label(r.payment), "QR Ph account ending 5678")
        self.assertEqual(parse(QRPH, "09170005678", "012340005678").payment, "qrph:5678")

    def test_a_shop_with_a_space_after_it_or_an_address(self):
        for old, new in (
            ("SAMPLE SHOP INC", "SAMPLE SHOP INC "),
            ('<div class="merchant-address">', '<div class="merchant-address">1 Sample St.'),
        ):
            with self.subTest(new):
                self.assertEqual(parse(CARD, old, new).payee, "SAMPLE SHOP INC")

    def test_to_transaction(self):
        t = maya_receipt.to_transaction(parse(CARD))
        self.assertEqual(
            (t.source, t.date, t.payee, t.amount, t.memo),
            ("maya_receipt", date(2026, 12, 5), "SAMPLE SHOP INC", Decimal("-1500.00"), None),
        )

    def test_an_unknown_way_of_paying(self):
        for paid_with in ("Maya Wallet", "1234", "Juan 09170005678", "&bull;&bull; 1234", ""):
            with self.subTest(paid_with):
                error = "paid in a way the app doesn't know"
                self.assert_refused(error, CARD, CARD_DOTS + "1234", paid_with)

    def test_the_two_copies_must_agree(self):
        error = "don't agree"
        self.assert_refused(error, CARD, "₱1,500.00", "₱1,600.00")
        self.assert_refused(error, CARD, '-name">SAMPLE SHOP INC', '-name">SAMPLE SHOPPE')

    def test_nothing_is_guessed(self):
        for error, old, new in (
            ('no "Paid" status', "Paid<", "Voided<"),
            ('no "Paid" status', "Paid<", "Pending<"),
            ("no shop and total in pesos", "₱", "$"),
            ("the total is 0.00", "1,500.00", "0.00"),
            ("no payment date", "Payment Date and Time", "Void Date and Time"),
            ("could not read the payment date", "5 Dec 2026", "35 Dec 2026"),
            ("no reference number", "Request Ref. No.:", "Ref:"),
            ("no shop and total in pesos", "You sent", "Your transaction has been voided from"),
        ):
            with self.subTest(error, new=new):
                self.assert_refused(error, CARD, old, new)

    def test_open_email_puts_the_total_next_to_the_payment(self):
        lines = {line["text"]: line["amount"] for line in email_lines(message(QRPH))}
        self.assertEqual(lines["You sent ₱ 420.00 as payment for SAMPLE TERMINAL .PH."], "₱420.00")
        self.assertEqual(lines["6 Dec 2026, 9:05AM (PHT)"], "")
        self.assertEqual(lines["Subtotal"], "₱420.00")


if __name__ == "__main__":
    unittest.main()

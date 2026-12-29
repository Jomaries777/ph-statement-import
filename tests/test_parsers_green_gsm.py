"""
Tests for parsers/green_gsm.py. The email in tests/fixtures/green_gsm/ is made
up, shaped like the ones 2C2P sends; html_text() is what the import gives the parser.
"""

import base64
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from statement_etl.autoimport import gmail
from statement_etl.autoimport.email_lines import email_lines
from statement_etl.parsers import green_gsm
from statement_etl.parsers.common import StatementError

HTML = (Path(__file__).parent / "fixtures/green_gsm/ride_card.html").read_text(encoding="utf-8")


def message(html):
    """The email as Gmail gives it: two plain-text parts and an HTML part, all HTML."""
    data = base64.urlsafe_b64encode(html.encode()).decode()
    return {
        "payload": {
            "mimeType": "multipart/alternative",
            "parts": [
                {"mimeType": mime, "body": {"data": data}}
                for mime in ("text/plain", "text/plain", "text/html")
            ],
        }
    }


def parse(old="", new=""):
    """The receipt, with `old` in the email replaced by `new`."""
    assert old in HTML
    return green_gsm.parse_receipt(gmail.html_text(message(HTML.replace(old, new))))


class GreenGsmTest(unittest.TestCase):
    def test_ride_paid_by_card(self):
        r = parse()
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment),
            ("ride", "1000000001", date(2026, 12, 5), Decimal("1150.00"), "card:1234"),
        )

    def test_to_transaction(self):
        t = green_gsm.to_transaction(parse())
        self.assertEqual(
            (t.source, t.key, t.date, t.payee, t.amount, t.memo),
            (
                "green_gsm",
                "1000000001",
                date(2026, 12, 5),
                "Green GSM",
                Decimal("-1150.00"),
                None,
            ),
        )

    def test_other_ways_of_paying(self):
        for printed, key in (
            ("GCash", "gcash"),
            ("MasterCard 500000******9876", "card:9876"),
            ("Some Wallet 09170000000", "Some Wallet"),  # no number is kept
        ):
            with self.subTest(printed):
                self.assertEqual(parse("Visa 400000XXXXXX1234", printed).payment, key)
        no_code = parse("Approval Code: 000001", "")
        self.assertEqual(no_code.payment, "card:1234")

    def test_nothing_is_guessed(self):
        for old, new, error in (
            (green_gsm.MERCHANT, "SAMPLE SHOP INC.", "another shop"),
            ("1,150.00 PHP", "20.00 USD", "paid in USD"),
            ("1,150.00 PHP", "0.00 PHP", "nothing to import"),
            ("payment of 1,150.00", "payment of 1,000.00", "are different"),
            ("<b>Total</b>", "", "no total"),
            ("Paid via: Visa 400000XXXXXX1234", "", "no payment method"),
            ("Transaction Reference", "Reference", "no transaction reference"),
            ("Date/Time : 05-Dec-2026", "Date/Time : 05-Foo-2026", "could not read"),
            ("Date/Time", "", "no transaction date"),
            ("You made a payment of", "Voided:", "no payment found"),
        ):
            with self.subTest(error):
                with self.assertRaises(StatementError) as raised:
                    parse(old, new)
                self.assertIn(error, str(raised.exception))
                self.assertNotIn("SAMPLE SHOP", str(raised.exception))

    def test_open_email_shows_text_once_with_amounts_by_their_labels(self):
        lines = email_lines(message(HTML))
        self.assertIn({"text": "Total", "amount": "1,150.00 PHP"}, lines)
        self.assertIn({"text": "SAMPLERIDE0001", "amount": "1,150.00 PHP"}, lines)
        texts = [line["text"] for line in lines]
        self.assertEqual(texts.count("Dear Juan Sample,"), 1)
        self.assertNotIn("<", "".join(texts))


if __name__ == "__main__":
    unittest.main()

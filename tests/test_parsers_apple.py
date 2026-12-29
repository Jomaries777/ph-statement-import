"""
Tests for parsers/apple.py. The emails in tests/fixtures/apple/ are made up,
shaped like Apple's two layouts; html_text() is what the import gives the parser.
"""

import base64
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from statement_etl.autoimport import gmail
from statement_etl.autoimport.email_lines import email_lines
from statement_etl.parsers import apple
from statement_etl.parsers.common import StatementError

FIXTURES = Path(__file__).parent / "fixtures/apple"
LAYOUT_1 = (FIXTURES / "subscription_gcash.html").read_text(encoding="utf-8")
LAYOUT_2 = (FIXTURES / "two_items_gcash.html").read_text(encoding="utf-8")
LAYOUTS = {"layout 1": LAYOUT_1, "layout 2": LAYOUT_2}
PRIVATE = ("Juan", "Sample St", "Sample City", "juan@example.test")


def message(html):
    data = base64.urlsafe_b64encode(html.encode()).decode()
    return {"payload": {"mimeType": "text/html", "body": {"data": data}}}


def parse(html, old="", new="", count=-1):
    """The receipt, with `old` in the email replaced by `new` (`count` times, or everywhere)."""
    assert old in html
    return apple.parse_receipt(gmail.html_text(message(html.replace(old, new, count))))


class AppleTest(unittest.TestCase):
    def assert_refused(self, error, *args):
        with self.assertRaises(StatementError) as raised:
            parse(*args)
        self.assertIn(error, str(raised.exception))
        for private in PRIVATE:
            self.assertNotIn(private, str(raised.exception))

    def test_layout_1(self):
        r = parse(LAYOUT_1)
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment),
            ("purchase", "SAMPLE0001", date(2026, 12, 5), Decimal("1120.00"), "gcash"),
        )

    def test_layout_2_with_two_items_is_one_receipt_for_the_total(self):
        r = parse(LAYOUT_2)
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment),
            ("purchase", "SAMPLE0002", date(2026, 12, 5), Decimal("1344.00"), "gcash"),
        )

    def test_to_transaction(self):
        t = apple.to_transaction(parse(LAYOUT_1))
        self.assertEqual(
            (t.source, t.key, t.date, t.payee, t.amount, t.memo),
            ("apple", "SAMPLE0001", date(2026, 12, 5), "Apple", Decimal("-1120.00"), None),
        )

    def test_other_ways_of_paying(self):
        for layout, html in LAYOUTS.items():
            for printed, key in (
                ("Visa .... 1234", "card:1234"),
                ("American Express .... 9876", "card:9876"),
                ("Invoice.MAYA", "MAYA"),
            ):
                with self.subTest(f"{layout}, {printed}"):
                    self.assertEqual(parse(html, "Invoice.GCASH", printed).payment, key)

    def test_no_subtotal_or_no_vat(self):
        self.assertEqual(parse(LAYOUT_2, "Subtotal", "").total, Decimal("1344.00"))
        no_vat = LAYOUT_1.replace("₱1,000.00", "₱1,120.00").replace("VAT charged at 12%", "")
        no_vat = no_vat.replace("<div><p>₱120.00<!-- --> </p></div>", "")
        self.assertEqual(parse(no_vat).total, Decimal("1120.00"))

    def test_an_unknown_way_of_paying_is_refused_without_the_name_after_it(self):
        for layout, html in LAYOUTS.items():
            for printed in ("Apple Account", "Store Credit", "", "Invoice.", "Visa"):
                with self.subTest(f"{layout}, {printed!r}"):
                    self.assert_refused(
                        "a way the app doesn't know", html, "Invoice.GCASH", printed
                    )

    def test_paid_in_two_ways_is_refused(self):
        gcash = "<p>Invoice.GCASH<br/></p><div><p>₱1,120.00<br/></p></div>"
        part_gcash = gcash.replace("1,120", "1,000")
        balance = "<p>Apple Account<br/></p><div><p>₱120.00<br/></p></div>"
        self.assert_refused("more than one way", LAYOUT_1, gcash, balance + part_gcash)
        self.assert_refused("don't add up", LAYOUT_1, gcash, part_gcash + balance)
        self.assert_refused("more than one way", LAYOUT_2, "Invoice.GCASH", "Visa .... 1234", 1)

    def test_nothing_is_guessed(self):
        for error, *args in (
            ("no date and order ID", LAYOUT_1, "Order ID:", ""),
            ("could not read the date", LAYOUT_1, "December 5", "Decembre 5"),
            ("no subtotal in pesos", LAYOUT_1, "₱", "$"),
            ("nothing to import", LAYOUT_1, "₱1,120.00", "₱0.00"),
            ("don't add up", LAYOUT_1, "₱1,000.00", "₱900.00"),
            ("no order ID", LAYOUT_2, "ORDER ID", ""),
            ("more than one order ID", LAYOUT_2, "SAMPLE0002", "SAMPLE0003", 1),
            ("no invoice date", LAYOUT_2, "05 Dec 2026", ""),
            ("could not read the invoice date", LAYOUT_2, "05 Dec", "05 Foo"),
            ("no total in pesos", LAYOUT_2, "₱", "$"),
            ("no total in pesos", LAYOUT_2, "TOTAL", ""),
            ("more than one total", LAYOUT_2, "1,344.00", "1,000.00", 1),
            ("nothing to import", LAYOUT_2, "1,344.00", "0.00"),
            ("don't add up", LAYOUT_2, "1,200.00", "1,100.00"),
        ):
            with self.subTest(error):
                self.assert_refused(error, *args)

    def test_open_email_layout_1(self):
        lines = [(line["text"], line["amount"]) for line in email_lines(message(LAYOUT_1))]
        for expected in (
            ("Sample Comics & Books", "₱1,120.00"),
            ("Inclusive of VAT at 12%", "₱120.00"),
            ("Subtotal", "₱1,000.00"),
            ("VAT charged at 12%", "₱120.00"),
            ("Invoice.GCASH", "₱1,120.00"),
        ):
            self.assertIn(expected, lines)

    def test_open_email_layout_2_is_shown_once(self):
        lines = [(line["text"], line["amount"]) for line in email_lines(message(LAYOUT_2))]
        for expected in (
            ("Sample Video", "₱ 224.00"),
            ("Sample Comics & Books", "₱ 1,120.00"),
            ("Subtotal", "₱ 1,200.00"),
            ("TOTAL", "₱ 1,344.00"),
            ("Copyright © 2026 Apple Distribution International Ltd.", ""),
        ):
            self.assertEqual(lines.count(expected), 1, expected)


if __name__ == "__main__":
    unittest.main()

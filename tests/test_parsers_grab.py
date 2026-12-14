"""
Tests for parsers/grab.py: reading a Grab e-receipt email's text (food and
ride), the payment method, and the neutral Transaction.

Run from the project folder:  python -m unittest discover tests

The fixtures in tests/fixtures/grab/ are made-up receipts, in the form
gmail.message_text() returns them: one line, tags out, whitespace collapsed.
"""

import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from statement_etl.parsers import grab
from statement_etl.parsers.common import StatementError

FIXTURES = Path(__file__).parent / "fixtures/grab"
FOOD = (FIXTURES / "food_gcash.txt").read_text(encoding="utf-8").strip()
RIDE_GRABPAY = (FIXTURES / "ride_grabpay.txt").read_text(encoding="utf-8").strip()
RIDE_CARD = (FIXTURES / "ride_card.txt").read_text(encoding="utf-8").strip()


class ParseReceiptTests(unittest.TestCase):
    def test_food_receipt(self):
        r = grab.parse_receipt(FOOD)
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment),
            ("food", "A-A1FOOD0000001AV", date(2026, 12, 12), Decimal("750.00"), "gcash"),
        )
        self.assertEqual(
            r.details,
            "Sample Wings & Steaks - Sample Mall: "
            "1x ½ kg Garlic Parmesan (12 pcs / 1 Dozen) Bleu Cheese",
        )

    def test_ride_paid_with_grabpay(self):
        r = grab.parse_receipt(RIDE_GRABPAY)
        self.assertEqual(
            (r.kind, r.booking_id, r.date, r.total, r.payment, r.details),
            (
                "ride",
                "A-A1RIDE0000001AV",
                date(2026, 12, 6),
                Decimal("225.00"),
                "grabpay",
                "Standard | Taxi ride, 2.18 km",
            ),
        )

    def test_ride_paid_by_card(self):
        r = grab.parse_receipt(RIDE_CARD)
        self.assertEqual(
            (r.payment, r.total, r.details),
            ("card:1234", Decimal("363.00"), "Standard ride, 8.75 km"),
        )

    def test_unescapes_html_entities(self):
        r = grab.parse_receipt(FOOD.replace("₱", "&#8369;"))
        self.assertEqual(r.total, Decimal("750.00"))

    def test_food_date_is_manila_date(self):
        text = FOOD.replace("12 Dec 26 11:46 +0800", "13 Dec 26 00:30 +0800")
        self.assertEqual(grab.parse_receipt(text).date, date(2026, 12, 13))

    def test_amount_with_thousands_separator(self):
        text = FOOD.replace("TOTAL (INCL. TAX) ₱ 750.00", "TOTAL (INCL. TAX) ₱ 1,250.00")
        self.assertEqual(grab.parse_receipt(text).total, Decimal("1250.00"))

    def test_unknown_payment_label_is_kept(self):
        text = RIDE_GRABPAY.replace("Paid by GrabPay Wallet 225.00", "Paid by Cash 225.00")
        self.assertEqual(grab.parse_receipt(text).payment, "Cash")

    def test_split_payment_is_an_error(self):
        text = RIDE_GRABPAY.replace(
            "Paid by GrabPay Wallet 225.00", "Paid by GrabPay Wallet 100.00 1234 125.00"
        )
        with self.assertRaisesRegex(StatementError, "more than one payment method"):
            grab.parse_receipt(text)

    def test_ride_without_learn_more(self):
        text = RIDE_GRABPAY.replace("Learn more ", "")
        self.assertEqual(grab.parse_receipt(text).payment, "grabpay")

    def ride_paid_by(self, paid_by: str, total: str = "225.00") -> str:
        """RIDE_GRABPAY with its payment section and total replaced."""
        text = RIDE_GRABPAY.replace("Paid by GrabPay Wallet 225.00", f"Paid by {paid_by}")
        return text.replace("Total Paid ₱225.00", f"Total Paid ₱{total}")

    def test_payment_ends_at_the_total_not_at_look_alike_text(self):
        cases = [
            ("GCash 225.00 Your Trip 2.18 km", "225.00", grab.PAYMENT_GCASH),
            (
                "GrabPay Wallet 1,234.50 Learn more Your Trip 2.18 km",
                "1,234.50",
                grab.PAYMENT_GRABPAY,
            ),
            ("9876 363.00 Your Trip 2.18 km", "363.00", grab.card_payment("9876")),
        ]
        for paid_by, total, expected in cases:
            with self.subTest(paid_by=paid_by):
                receipt = grab.parse_receipt(self.ride_paid_by(paid_by, total))
                self.assertEqual(receipt.payment, expected)

    def test_split_payment_that_adds_up_is_an_error(self):
        text = self.ride_paid_by("GCash 100.00 1234 125.00 Your Trip 2.18 km")
        with self.assertRaisesRegex(StatementError, "more than one payment method"):
            grab.parse_receipt(text)

    def test_payments_that_do_not_add_up_are_an_error(self):
        for paid_by in ("GCash 100.00 Your Trip 2.18 km", "GCash 300.00 Learn more"):
            text = self.ride_paid_by(paid_by)
            with (
                self.subTest(paid_by=paid_by),
                self.assertRaisesRegex(StatementError, "do not add up to the total"),
            ):
                grab.parse_receipt(text)

    def test_split_payment_error_has_no_receipt_text(self):
        text = RIDE_GRABPAY.replace(
            "Paid by GrabPay Wallet 225.00", "Paid by GrabPay Wallet 100.00 1234 125.00"
        )
        with self.assertRaises(StatementError) as caught:
            grab.parse_receipt(text)
        self.assertNotIn("Sample", str(caught.exception))
        self.assertNotIn("GrabPay", str(caught.exception))

    def test_zero_total_is_an_error(self):
        # Nothing to import; the error names no receipt text
        cases = {
            "ride, only the total": RIDE_GRABPAY.replace("Total Paid ₱225.00", "Total Paid ₱0.00"),
            "ride, total and payment": self.ride_paid_by("GrabPay Wallet 0.00", "0.00"),
            "food": FOOD.replace("TOTAL (INCL. TAX) ₱ 750.00", "TOTAL (INCL. TAX) ₱ 0.00"),
        }
        for case, text in cases.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(StatementError, "total is 0.00") as caught:
                    grab.parse_receipt(text)
                self.assertNotIn("Sample", str(caught.exception))
                self.assertNotIn("A-A1", str(caught.exception))

    def test_no_payment_pairs_is_an_error(self):
        with self.assertRaisesRegex(StatementError, "no payment method"):
            grab.parse_ride_payment("Paid by Learn more", Decimal("0.00"))

    def test_food_four_digit_year_is_an_error(self):
        text = FOOD.replace("12 Dec 26 11:46", "12 Dec 2026 11:46")
        with self.assertRaisesRegex(StatementError, "pick-up"):
            grab.parse_receipt(text)

    def test_not_a_food_or_ride_receipt(self):
        with self.assertRaisesRegex(StatementError, "food or ride"):
            grab.parse_receipt("Hope you enjoyed your groceries! TOTAL ₱ 10.00")

    def test_missing_total_is_an_error(self):
        text = FOOD.replace("TOTAL (INCL. TAX) ₱ 750.00", "")
        with self.assertRaisesRegex(StatementError, "total"):
            grab.parse_receipt(text)


class PaymentLabelTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(grab.card_payment("1234"), "card:1234")
        self.assertEqual(grab.payment_label(grab.PAYMENT_GCASH), "GCash")
        self.assertEqual(grab.payment_label(grab.PAYMENT_GRABPAY), "GrabPay Wallet")
        self.assertEqual(grab.payment_label("card:1234"), "Card ending 1234")
        self.assertEqual(grab.payment_label("Cash"), "Cash")


class ToTransactionTests(unittest.TestCase):
    def test_to_transaction(self):
        t = grab.to_transaction(grab.parse_receipt(RIDE_GRABPAY))
        self.assertEqual(
            (t.source, t.key, t.payee, t.amount, t.memo),
            (
                "grab",
                "A-A1RIDE0000001AV",
                "Grab",
                Decimal("-225.00"),
                "Standard | Taxi ride, 2.18 km · Grab Ref: A-A1RIDE0000001AV",
            ),
        )

    def test_food_payee(self):
        t = grab.to_transaction(grab.parse_receipt(FOOD))
        self.assertEqual((t.payee, t.date), ("GrabFood", date(2026, 12, 12)))

    def test_long_memo_keeps_the_ref(self):
        items = "x" * 300
        text = FOOD.replace("Bleu Cheese", items)
        t = grab.to_transaction(grab.parse_receipt(text))
        self.assertLessEqual(len(t.memo), 200)
        self.assertTrue(t.memo.endswith(" · Grab Ref: A-A1FOOD0000001AV"))
        self.assertIn("… · ", t.memo)


if __name__ == "__main__":
    unittest.main()

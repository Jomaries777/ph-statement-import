"""
Tests for ynab_api/format.py: neutral Transactions -> YNAB transaction dicts.

Run from the project folder:  python -m unittest discover tests

All data here is made up.
"""

import unittest
from datetime import date, datetime
from decimal import Decimal

import ynab

from statement_etl.transaction import Transaction, transaction_ref
from statement_etl.ynab_api import format as ynab_format
from tests.fakes import ynab_txn


class AmountsTest(unittest.TestCase):
    def test_to_milliunits(self):
        self.assertEqual(ynab_format.to_milliunits(Decimal("-249.00")), -249000)
        self.assertEqual(ynab_format.to_milliunits(Decimal("1234.56")), 1234560)
        self.assertEqual(ynab_format.to_milliunits(Decimal("0.01")), 10)
        self.assertEqual(ynab_format.to_milliunits(Decimal(0)), 0)


class ImportIdTest(unittest.TestCase):
    def test_format(self):
        import_id = ynab_format.make_import_id("gcash", "1000000000002")
        self.assertTrue(import_id.startswith("ETLPH:"))
        self.assertEqual(len(import_id), 36)  # YNAB's limit
        self.assertRegex(import_id[len("ETLPH:") :], r"^[0-9a-f]{30}$")

    def test_stable(self):
        self.assertEqual(
            ynab_format.make_import_id("gcash", "1000000000002"),
            ynab_format.make_import_id("gcash", "1000000000002"),
        )

    def test_pinned_value(self):
        # Users' YNAB accounts already hold ids made this way. If this changes,
        # re-importing a statement would duplicate every transaction.
        self.assertEqual(
            ynab_format.make_import_id("gcash", "1000000000002"),
            "ETLPH:707f7b0d95f2bb43995f608f704d67",
        )

    def test_is_the_prefix_and_the_transaction_ref(self):
        # The GoTyme memo's "Ref: ..." is this hash part
        self.assertEqual(
            transaction_ref("gotyme", "28 Oct 2026|0.00|500.00|3568.34|0"),
            "9ac288af95f6925425a5154d159507",
        )
        self.assertEqual(
            ynab_format.make_import_id("gotyme", "28 Oct 2026|0.00|500.00|3568.34|0"),
            "ETLPH:9ac288af95f6925425a5154d159507",
        )

    def test_differs_by_source_and_id(self):
        ids = {
            ynab_format.make_import_id("gcash", "1000000000002"),
            ynab_format.make_import_id("gcash", "1000000000003"),
            ynab_format.make_import_id("maya", "1000000000002"),
        }
        self.assertEqual(len(ids), 3)


class YnabTransactionTest(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(
            ynab_format.ynab_transaction(
                datetime(2026, 10, 2, 18, 50),
                "Test Shop",
                Decimal("-12.34"),
                "ID",
                memo="note",
                flag_color="red",
            ),
            {
                "date": "2026-10-02",
                "payee_name": "Test Shop",
                "import_id": "ID",
                "amount": -12340,
                "memo": "note",
                "flag_color": "red",
            },
        )

    def test_defaults_and_plain_date(self):
        t = ynab_format.ynab_transaction(date(2026, 1, 5), "Test", Decimal("1"), "ID")
        self.assertEqual(t["date"], "2026-01-05")
        self.assertIsNone(t["memo"])
        self.assertIsNone(t["flag_color"])


class ToYnabTest(unittest.TestCase):
    def test_shape(self):
        t = Transaction(
            source="gcash",
            key="1000000000002",
            date=datetime(2026, 10, 5, 8, 15),
            payee="Test Shop",
            amount=Decimal("-249.00"),
            memo="GCash Ref: 1000000000002",
        )
        self.assertEqual(
            ynab_format.to_ynab(t),
            {
                "date": "2026-10-05",
                "payee_name": "Test Shop",
                "import_id": "ETLPH:707f7b0d95f2bb43995f608f704d67",
                "amount": -249000,
                "memo": "GCash Ref: 1000000000002",
                "flag_color": None,
            },
        )

    def test_flagged_is_red(self):
        t = Transaction("gcash", "R1", date(2026, 10, 2), "Test", Decimal("50"), flagged=True)
        self.assertEqual(ynab_format.to_ynab(t)["flag_color"], "red")
        self.assertIsNone(ynab_format.to_ynab(t)["memo"])

    def test_import_id_comes_from_source_and_key(self):
        t = Transaction("maya", "K1", date(2026, 10, 2), "Test", Decimal("1"))
        self.assertEqual(
            ynab_format.to_ynab(t)["import_id"], ynab_format.make_import_id("maya", "K1")
        )


GRAB_TXN = Transaction(
    source="grab",
    key="A-A1RIDE0000001AV",
    date=datetime(2026, 12, 6, 9, 30),
    payee="Grab",
    amount=Decimal("-225.00"),
    memo="Standard | Taxi ride, 2.18 km · Grab Ref: A-A1RIDE0000001AV",
)


class ToYnabReceiptTest(unittest.TestCase):
    def test_receipt_has_no_import_id(self):
        d = ynab_format.to_ynab_receipt(GRAB_TXN, cleared=False)
        self.assertIsNone(d["import_id"])
        self.assertEqual(d["cleared"], "uncleared")
        self.assertEqual(d["amount"], -225000)

    def test_cleared_receipt(self):
        self.assertEqual(ynab_format.to_ynab_receipt(GRAB_TXN, cleared=True)["cleared"], "cleared")

    def test_other_fields_match_to_ynab(self):
        receipt = ynab_format.to_ynab_receipt(GRAB_TXN, cleared=False)
        statement_row = ynab_format.to_ynab(GRAB_TXN)
        for key in ("date", "payee_name", "amount", "memo", "flag_color"):
            self.assertEqual(receipt[key], statement_row[key])
        self.assertEqual(receipt["date"], "2026-12-06")


class WaitsForStatementTest(unittest.TestCase):
    def test_uncleared_entry(self):
        cases = {
            "receipt, blank memo": ynab_txn(cleared="uncleared"),
            "older receipt": ynab_txn(cleared="uncleared", memo=GRAB_TXN.memo),
            "entered by hand": ynab_txn(cleared="uncleared", memo="Lunch with friends"),
        }
        for name, transaction in cases.items():
            with self.subTest(name):
                self.assertTrue(ynab_format.waits_for_statement(transaction))

    def test_the_sdks_own_status(self):
        # the SDK returns an enum, not a plain string
        status = ynab.TransactionClearedStatus.UNCLEARED
        self.assertTrue(ynab_format.waits_for_statement(ynab_txn(cleared=status)))

    def test_others_dont_wait(self):
        cases = {
            "cleared": ynab_txn(cleared="cleared"),
            "reconciled": ynab_txn(cleared="reconciled"),
            "imported": ynab_txn(cleared="uncleared", import_id="ETLPH:aaa"),
            "matched with a statement row": ynab_txn(
                cleared="uncleared", matched_transaction_id="txn-statement-1"
            ),
            "other side of a transfer": ynab_txn(
                cleared="uncleared", transfer_account_id="acc-other"
            ),
        }
        for name, transaction in cases.items():
            with self.subTest(name):
                self.assertFalse(ynab_format.waits_for_statement(transaction))


class IsReceiptTest(unittest.TestCase):
    def test_receipt(self):
        self.assertTrue(ynab_format.is_receipt(ynab_txn(memo=GRAB_TXN.memo)))

    def test_not_a_receipt(self):
        cases = {
            "has an import_id": ynab_txn(import_id="ETLPH:aaa", memo=GRAB_TXN.memo),
            "no memo": ynab_txn(memo=None),
            "hand-entered memo": ynab_txn(memo="Lunch with friends"),
            "ref not at the end": ynab_txn(memo="Grab Ref: A-A1RIDE0000001AV paid in cash"),
            "lowercase booking id": ynab_txn(memo="Grab Ref: A-a1ride"),
            # YNAB merged a statement row into it: it is the statement's now
            "matched with a statement row": ynab_txn(
                memo=GRAB_TXN.memo, matched_transaction_id="txn-statement-1"
            ),
        }
        for name, transaction in cases.items():
            with self.subTest(name):
                self.assertFalse(ynab_format.is_receipt(transaction))


if __name__ == "__main__":
    unittest.main()

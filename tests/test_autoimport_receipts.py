"""
Tests for autoimport/receipts.py: Grab e-receipt emails imported by the runner.
They use the made-up inbox, store and YNAB login of tests/test_autoimport.py.
"""

import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ynab

from statement_etl.autoimport import receipts, runner
from statement_etl.parsers import grab
from statement_etl.ynab_api import client
from tests import test_autoimport as base
from tests.fakes import ACCOUNT_ID, PLAN_ID, old_grab_payments, ynab_txn

FIXTURES = Path(__file__).parent / "fixtures" / "grab"
GCASH_FOOD = (FIXTURES / "food_gcash.txt").read_text()
GRABPAY_RIDE = (FIXTURES / "ride_grabpay.txt").read_text()
CARD_RIDE = (FIXTURES / "ride_card.txt").read_text()

GCASH = {"account_id": ACCOUNT_ID, "account_name": "GCash", "enabled": True}
GRABPAY = {"account_id": base.OTHER_ACCOUNT_ID, "account_name": "GrabPay", "enabled": True}
DONT_IMPORT = {"account_id": "", "account_name": "", "enabled": False}


class ReceiptTest(base.RunnerTest):
    """A user with Grab turned on, and a fake YNAB upload."""

    def setUp(self):
        super().setUp()
        self.upload = mock.Mock(
            side_effect=lambda *args: SimpleNamespace(transactions=[ynab_txn(id="txn-grab")])
        )
        for patcher in (
            mock.patch.object(receipts, "store", self.store),
            mock.patch.object(receipts, "gmail", self.gmail),
            mock.patch.object(client, "import_transactions", self.upload),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_user(self, payments=None, **fields):
        """A user whose Grab payment methods are mapped as `payments` says (GCash by default)."""
        super().add_user()
        self.store.save_user(
            base.SUB,
            payment_methods={"gcash": GCASH} if payments is None else payments,
            receipt_senders={receipts.SOURCE_KEY: True},
        )
        if fields:
            self.store.save_user(base.SUB, **fields)

    def add_receipt(self, msg_id, text, received=base.NEW):
        self.gmail.add(
            msg_id, received=received, query=receipts.EMAIL_QUERY, attachment=None, body=text
        )

    def run_of(self, msg_id):
        return self.runs()[f"{msg_id}:{receipts.SOURCE_KEY}"]


class SettingsTest(ReceiptTest):
    """payment_methods() and sender_enabled()."""

    def add_old_user(self, payments):
        """A user whose settings were last saved when Grab was the only sender."""
        super().add_user()
        user = self.store.users[base.SUB]
        del user["payment_methods"], user["receipt_senders"]
        user.update(old_grab_payments(payments))

    def test_nothing_saved_means_off(self):
        self.assertEqual(receipts.payment_methods({}), {})
        self.assertEqual(receipts.payment_methods({"grab_payments": ""}), {})
        self.assertFalse(receipts.sender_enabled({}, "grab"))

    def test_an_old_grab_setup_still_imports_into_the_same_account(self):
        self.add_old_user({"gcash": GCASH})
        self.add_receipt("r-1", GCASH_FOOD)
        self.assertEqual(runner.poll_all()["runs"], 1)
        self.assertEqual(self.upload.call_args.args[1], ACCOUNT_ID)

    def test_an_old_grab_setup_turns_on_no_other_sender(self):
        self.add_old_user({"gcash": GCASH})
        user = self.store.get_user(base.SUB)
        self.assertTrue(receipts.sender_enabled(user, "grab"))
        self.assertFalse(receipts.sender_enabled(user, "2c2p"))

    def test_an_old_setup_with_every_method_off_stays_off(self):
        self.add_old_user({"gcash": DONT_IMPORT})
        self.assertFalse(receipts.sender_enabled(self.store.get_user(base.SUB), "grab"))

    def test_grab_off_imports_nothing_though_a_method_is_mapped(self):
        self.add_user(receipt_senders={"grab": False})
        self.add_receipt("r-1", GCASH_FOOD)
        self.assertEqual(runner.poll_all()["runs"], 0)
        self.upload.assert_not_called()


class ImportTest(ReceiptTest):
    def test_receipt_imports_into_the_mapped_account(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)

        self.assertEqual(runner.poll_all()["runs"], 1)

        self.upload.assert_called_once()
        transactions, account_id, plan_id, token = self.upload.call_args.args
        self.assertEqual((account_id, plan_id, token), (ACCOUNT_ID, PLAN_ID, "ynab-access-1"))
        self.assertEqual(len(transactions), 1)
        self.assertIsNone(transactions[0]["import_id"])
        self.assertEqual(transactions[0]["cleared"], "uncleared")
        self.assertEqual(transactions[0]["amount"], -750000)
        run = self.run_of("r-1")
        self.assertEqual((run["status"], run["created"], run["skipped"]), (runner.OK, 1, 0))
        self.assertEqual((run["account_id"], run["account_name"]), (ACCOUNT_ID, "GCash"))
        self.assertEqual((run["wallet"], run["wallet_name"]), ("grab", "Grab · GCash"))
        self.assertEqual(run["received_at"], base.NEW)
        # which YNAB transaction it became, and nothing about the purchase
        self.assertIsNone(transactions[0]["memo"])
        self.assertEqual((run["ynab_transaction_id"], run["plan_id"]), ("txn-grab", PLAN_ID))
        for purchase in ("750", "A-A1FOOD0000001AV", "Sample"):
            self.assertNotIn(purchase, str(run))

    def test_grabpay_receipt_is_cleared(self):
        self.add_user({grab.PAYMENT_GRABPAY: GRABPAY})
        self.add_receipt("r-1", GRABPAY_RIDE)
        runner.poll_all()
        transactions, account_id, _plan, _token = self.upload.call_args.args
        self.assertEqual(account_id, base.OTHER_ACCOUNT_ID)
        self.assertEqual(transactions[0]["cleared"], "cleared")

    def test_unmapped_card_is_recorded_as_no_account(self):
        self.add_user({"gcash": GCASH})
        self.add_receipt("r-1", CARD_RIDE)
        self.assertEqual(runner.poll_all()["runs"], 1)
        self.upload.assert_not_called()
        run = self.run_of("r-1")
        self.assertEqual(run["status"], runner.NO_WALLET)
        # the run isn't tried again, so the message says what to do about this one
        self.assertEqual(
            run["message"],
            "Paid with Card ending 1234, which has no YNAB account."
            " Choose one in Settings for future receipts, and enter this one in YNAB yourself.",
        )
        self.assertEqual((run["account_id"], run["created"]), ("", 0))
        self.assertNotIn("ynab_transaction_id", run)

    def test_dont_import_method_is_skipped(self):
        self.add_user({"gcash": GCASH, grab.card_payment("1234"): DONT_IMPORT})
        self.add_receipt("r-1", CARD_RIDE)
        self.assertEqual(runner.poll_all()["runs"], 0)
        self.upload.assert_not_called()
        self.assertEqual(self.runs(), {})

    def test_unreadable_receipt_is_a_parse_error(self):
        self.add_user()
        self.add_receipt("r-1", "Your Grab E-Receipt, but not one we can read")
        runner.poll_all()
        self.upload.assert_not_called()
        run = self.run_of("r-1")
        self.assertEqual(run["status"], runner.PARSE_ERROR)
        self.assertTrue(run["message"])

    def test_unexpected_parse_failure_is_a_parse_error(self):
        # a parser bug mustn't stop the user's poll: the statements still run
        # and last_checked moves on
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.gmail.add("s-1")  # a GCash statement in the same poll
        with (
            mock.patch.object(grab, "parse_receipt", side_effect=IndexError("A-A1FOOD0000001AV")),
            self.assertLogs(receipts.log, level="WARNING") as logs,
        ):
            self.assertEqual(runner.process_user(self.store.get_user(base.SUB)), 2)
        run = self.run_of("r-1")
        self.assertEqual(
            (run["status"], run["message"]), (runner.PARSE_ERROR, "The receipt couldn't be read.")
        )
        self.import_statement.assert_called_once()
        self.assertGreater(self.store.get_user(base.SUB)["last_checked"], base.LAST_CHECKED)
        # the log names the exception's type, never its text
        self.assertIn("IndexError", "\n".join(logs.output))
        self.assertNotIn("A-A1FOOD0000001AV", "\n".join(logs.output))

    def test_receipt_is_imported_once(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        runner.poll_all()
        self.assertEqual(runner.poll_all()["runs"], 0)
        self.upload.assert_called_once()

    def test_nothing_is_searched_when_no_method_is_on(self):
        self.add_user({"gcash": DONT_IMPORT})
        self.add_receipt("r-1", GCASH_FOOD)
        runner.poll_all()
        queries = [query for query, _after in self.gmail.searches]
        self.assertNotIn(receipts.EMAIL_QUERY, queries)
        self.assertEqual(self.runs(), {})

    def test_the_search_starts_a_little_before_the_last_check(self):
        self.add_user()
        runner.poll_all()
        self.assertIn(
            (receipts.EMAIL_QUERY, base.LAST_CHECKED - runner.SEARCH_OVERLAP),
            self.gmail.searches,
        )

    def test_other_ynab_errors_are_recorded(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.upload.side_effect = ynab.ApiException(status=400, reason="Bad Request")
        runner.poll_all()
        run = self.run_of("r-1")
        self.assertEqual(run["status"], runner.YNAB_ERROR)
        self.assertEqual(run["message"], "YNAB returned HTTP 400.")

    def test_ynab_busy_records_nothing(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.upload.side_effect = ynab.ApiException(status=429, reason="Too Many Requests")
        with self.assertRaises(ynab.ApiException):
            runner.process_user(self.store.get_user(base.SUB))
        self.assertEqual(self.runs(), {})
        self.assertEqual(self.store.get_user(base.SUB)["last_checked"], base.LAST_CHECKED)
        self.assertIsNone(self.store.get_user(base.SUB).get("progress"))


class OrderTest(ReceiptTest):
    def test_receipts_import_before_statements(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD, received=base.NEW + timedelta(minutes=5))
        self.gmail.add("s-1")  # a GCash statement, received earlier
        calls = mock.Mock()
        calls.attach_mock(self.upload, "receipt")
        calls.attach_mock(self.import_statement, "statement")

        self.assertEqual(runner.poll_all()["runs"], 2)

        self.assertEqual([c[0] for c in calls.mock_calls], ["receipt", "statement"])

    def test_the_page_lists_receipts_first(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.gmail.add("s-1")
        seen = []
        self.store.set_progress = lambda sub, record: seen.append(
            [email["source"] for email in record["emails"]]
        )
        runner.poll_all()
        self.assertEqual(seen[0], ["grab", "gcash"])


class LoggingTest(ReceiptTest):
    def test_logs_have_no_receipt_text(self):
        self.add_user({"gcash": GCASH})
        self.add_receipt("r-1", GCASH_FOOD)
        self.add_receipt("r-2", CARD_RIDE)
        with self.assertLogs(level="DEBUG") as logs:
            runner.poll_all()
        text = "\n".join(logs.output)
        for private in ("Sample Wings", "A-A1FOOD0000001AV", "A-A1RIDE0000002AV", "Sample Tower"):
            self.assertNotIn(private, text)
        self.assertIn("grab", text)


if __name__ == "__main__":
    unittest.main()

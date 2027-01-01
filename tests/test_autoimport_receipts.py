"""
Tests for autoimport/receipts.py: receipt emails imported by the runner.
They use the made-up inbox, store and YNAB login of tests/test_autoimport.py.
"""

import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ynab

from statement_etl.autoimport import receipts, runner
from statement_etl.parsers import grab, green_gsm
from statement_etl.parsers.receipt import PAYMENT_GRABPAY, card_payment, qrph_payment
from statement_etl.ynab_api import client, duplicates
from tests import test_autoimport as base
from tests.fakes import ACCOUNT_ID, PLAN_ID, old_grab_payments, ynab_txn

FIXTURES = Path(__file__).parent / "fixtures" / "grab"
GCASH_FOOD = (FIXTURES / "food_gcash.txt").read_text()
GRABPAY_RIDE = (FIXTURES / "ride_grabpay.txt").read_text()
CARD_RIDE = (FIXTURES / "ride_card.txt").read_text()
GREEN_GSM_RIDE = (FIXTURES.parent / "green_gsm/ride_card.html").read_text()
APPLE_LAYOUT_1 = (FIXTURES.parent / "apple/subscription_gcash.html").read_text()
APPLE_LAYOUT_2 = (FIXTURES.parent / "apple/two_items_gcash.html").read_text()
MAYA_CARD = (FIXTURES.parent / "maya_receipt/card.html").read_text()
MAYA_QRPH = (FIXTURES.parent / "maya_receipt/qrph.html").read_text()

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
        self.in_ynab = []  # the account's entries that look like the receipt
        for patcher in (
            mock.patch.object(duplicates, "same_receipts", lambda *args: list(self.in_ynab)),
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
            receipt_senders={receipts.GRAB.key: True},
        )
        if fields:
            self.store.save_user(base.SUB, **fields)

    def add_receipt(self, msg_id, text, received=base.NEW):
        self.gmail.add(
            msg_id, received=received, query=receipts.GRAB.email_query, attachment=None, body=text
        )

    def run_of(self, msg_id):
        return self.runs()[f"{msg_id}:{receipts.GRAB.key}"]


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
        self.assertEqual(transactions[0]["amount"], -840000)
        run = self.run_of("r-1")
        self.assertEqual((run["status"], run["created"], run["skipped"]), (runner.OK, 1, 0))
        self.assertEqual((run["account_id"], run["account_name"]), (ACCOUNT_ID, "GCash"))
        self.assertEqual((run["wallet"], run["wallet_name"]), ("grab", "Grab · GCash"))
        self.assertEqual(run["received_at"], base.NEW)
        # which YNAB transaction it became, and nothing about the purchase
        self.assertIsNone(transactions[0]["memo"])
        self.assertEqual((run["ynab_transaction_id"], run["plan_id"]), ("txn-grab", PLAN_ID))
        for purchase in ("840", "A-A1FOOD0000001AV", "Sample"):
            self.assertNotIn(purchase, str(run))

    def test_grabpay_receipt_is_cleared(self):
        self.add_user({PAYMENT_GRABPAY: GRABPAY})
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
        self.add_user({"gcash": GCASH, card_payment("1234"): DONT_IMPORT})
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
        self.assertNotIn(receipts.GRAB.email_query, queries)
        self.assertEqual(self.runs(), {})

    def test_the_search_starts_a_little_before_the_last_check(self):
        self.add_user()
        runner.poll_all()
        self.assertIn(
            (receipts.GRAB.email_query, base.LAST_CHECKED - runner.SEARCH_OVERLAP),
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


class UploadedFirstTest(ReceiptTest):
    """An email whose receipt was already uploaded as a PDF, or typed in YNAB."""

    def test_the_email_isnt_added_again(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.in_ynab = [ynab_txn(id="txn-uploaded")]
        with self.assertLogs(level="DEBUG") as logs:
            runner.poll_all()
        self.upload.assert_not_called()
        run = self.run_of("r-1")
        self.assertEqual((run["status"], run["created"]), (runner.ALREADY_IN_YNAB, 0))
        self.assertIn("If this is a second purchase, enter it in YNAB", run["message"])
        self.assertEqual((run["ynab_transaction_id"], run["plan_id"]), ("txn-uploaded", PLAN_ID))
        for private in ("GrabFood", "840", "A-A1FOOD0000001AV"):
            self.assertNotIn(private, str(run) + "\n".join(logs.output))

    def test_a_second_equal_email_is_another_purchase(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        self.in_ynab = [ynab_txn(id="txn-uploaded")]
        runner.poll_all()
        self.add_receipt("r-2", GCASH_FOOD, received=datetime.now(UTC))
        runner.poll_all()
        self.upload.assert_called_once()
        self.assertEqual(self.run_of("r-2")["status"], runner.OK)

    def test_two_equal_emails_are_both_added(self):
        self.add_user()

        def add(*_args):
            added = ynab_txn(id=f"txn-{len(self.in_ynab)}")
            self.in_ynab.append(added)
            return SimpleNamespace(transactions=[added])

        self.upload.side_effect = add
        self.add_receipt("r-1", GCASH_FOOD)
        self.add_receipt("r-2", GCASH_FOOD)
        runner.poll_all()
        self.assertEqual(self.upload.call_count, 2)

    def test_only_senders_that_can_be_uploaded_are_looked_up(self):
        uploadable = {key for key, sender in receipts.SENDERS.items() if sender.uploadable}
        self.assertEqual(uploadable, {"grab", "green_gsm"})
        self.add_user({"gcash": GCASH}, receipt_senders={"apple": True})
        self.in_ynab = [ynab_txn(id="txn-1")]
        self.gmail.add(
            "a-1", query=receipts.APPLE.email_query, attachment=None, body="", html=APPLE_LAYOUT_1
        )
        runner.poll_all()
        self.upload.assert_called_once()

    def test_a_busy_ynab_records_nothing(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        busy = mock.Mock(side_effect=ynab.ApiException(status=503))
        with mock.patch.object(duplicates, "same_receipts", busy):
            runner.poll_all()
        self.assertEqual(self.runs(), {})
        self.upload.assert_not_called()


class GreenGsmTest(ReceiptTest):
    """Green GSM's receipts: their own switch, the same payment methods."""

    CARD = {card_payment("1234"): GCASH}

    def add_ride(self, msg_id, html=GREEN_GSM_RIDE):
        # As 2C2P sends it: the plain text is the same HTML, twice
        query = receipts.GREEN_GSM.email_query
        self.gmail.add(msg_id, query=query, attachment=None, body=html + html, html=html)

    def searched(self):
        return {
            sender.key
            for sender in receipts.SENDERS.values()
            if sender.email_query in [query for query, _after in self.gmail.searches]
        }

    def test_a_ride_goes_to_the_cards_account(self):
        self.add_user(self.CARD, receipt_senders={"green_gsm": True})
        self.add_ride("g-1")

        self.assertEqual(runner.poll_all()["runs"], 1)
        self.assertEqual(runner.poll_all()["runs"], 0)  # once

        self.upload.assert_called_once()
        (sent,), account_id, plan_id, _token = self.upload.call_args.args
        self.assertEqual((account_id, plan_id), (ACCOUNT_ID, PLAN_ID))
        self.assertEqual((sent["payee_name"], sent["amount"]), ("Green GSM", -1150000))
        self.assertEqual((sent["import_id"], sent["memo"]), (None, None))
        self.assertEqual((sent["cleared"], str(sent["date"])), ("uncleared", "2026-12-05"))
        run = self.runs()["g-1:green_gsm"]
        self.assertEqual(run["status"], runner.OK)
        self.assertEqual(
            (run["wallet"], run["wallet_name"]), ("green_gsm", "Green GSM · Card ending 1234")
        )
        for purchase in ("1150", "1,150", "1000000001", "Juan", "400000"):
            self.assertNotIn(purchase, str(run))

    def test_a_card_with_no_account_or_set_to_dont_import(self):
        self.add_user({"gcash": GCASH}, receipt_senders={"green_gsm": True})
        self.add_ride("g-1")
        runner.poll_all()
        run = self.runs()["g-1:green_gsm"]
        self.assertEqual(run["status"], runner.NO_WALLET)
        self.assertIn("Card ending 1234, which has no YNAB account", run["message"])

        self.add_user(
            {"gcash": GCASH, card_payment("1234"): DONT_IMPORT}, receipt_senders={"green_gsm": True}
        )
        self.add_ride("g-2")
        runner.poll_all()
        self.assertNotIn("g-2:green_gsm", self.runs())
        self.upload.assert_not_called()

    def test_another_shops_receipt_adds_nothing(self):
        self.add_user(self.CARD, receipt_senders={"green_gsm": True})
        self.add_ride("g-1", GREEN_GSM_RIDE.replace(green_gsm.MERCHANT, "SAMPLE SHOP INC."))
        runner.poll_all()
        self.assertEqual(self.runs()["g-1:green_gsm"]["status"], runner.PARSE_ERROR)
        self.upload.assert_not_called()

    def test_only_the_senders_that_are_on_are_searched(self):
        every = set(receipts.SENDERS)
        for on in ({"grab"}, {"green_gsm"}, {"apple"}, every - {"apple"}, every, set()):
            with self.subTest(on):
                self.gmail.searches.clear()
                self.add_user(self.CARD, receipt_senders={key: True for key in on})
                runner.poll_all()
                self.assertEqual(self.searched(), on)

    def test_a_record_from_before_reads_grab_only(self):
        base.RunnerTest.add_user(self)
        user = self.store.users[base.SUB]
        for saved in ({"receipt_senders": {"grab": True}}, old_grab_payments(self.CARD)):
            with self.subTest(list(saved)):
                self.gmail.searches.clear()
                user.pop("receipt_senders", None)
                user["payment_methods"] = old_grab_payments(self.CARD)["grab_payments"]
                if "receipt_senders" not in saved:
                    del user["payment_methods"]
                user.update(saved)
                runner.poll_all()
                self.assertEqual(self.searched(), {"grab"})

    def test_the_log_and_progress_name_the_sender_and_no_purchase(self):
        self.add_user(self.CARD, receipt_senders={"grab": True, "green_gsm": True})
        self.add_receipt("r-1", CARD_RIDE)
        self.add_ride("g-1")
        seen = []
        self.store.set_progress = lambda sub, record: seen.append(
            [email["wallet_name"] for email in record["emails"]]
        )
        with self.assertLogs(level="DEBUG") as logs:
            runner.poll_all()
        self.assertEqual(seen[0], ["Grab", "Green GSM"])
        text = "\n".join(logs.output)
        self.assertIn("green_gsm", text)
        for private in ("1000000001", "Juan", "1,150", "1234"):
            self.assertNotIn(private, text)


class AppleTest(ReceiptTest):
    """Apple's receipts, in both layouts."""

    PRIVATE = ("Juan", "Sample St", "juan@example.test", "SAMPLE000", "1,120", "1,344", "1120")

    def add_apple(self, msg_id, html):
        self.gmail.add(
            msg_id, query=receipts.APPLE.email_query, attachment=None, body="", html=html
        )

    def test_both_layouts_go_to_the_account_that_paid_once(self):
        self.add_user({"gcash": GCASH}, receipt_senders={"apple": True})
        self.add_apple("a-1", APPLE_LAYOUT_1)
        self.add_apple("a-2", APPLE_LAYOUT_2)

        self.assertEqual(runner.poll_all()["runs"], 2)
        self.assertEqual(runner.poll_all()["runs"], 0)  # once per email

        amounts = []
        for call in self.upload.call_args_list:
            (sent,), account_id, plan_id, _token = call.args
            self.assertEqual((account_id, plan_id), (ACCOUNT_ID, PLAN_ID))
            self.assertEqual((sent["payee_name"], sent["memo"]), ("Apple", None))
            self.assertEqual((sent["cleared"], str(sent["date"])), ("uncleared", "2026-12-05"))
            self.assertIsNone(sent["import_id"])
            amounts.append(sent["amount"])
        self.assertEqual(sorted(amounts), [-1344000, -1120000])  # one each, for the total
        for msg_id in ("a-1", "a-2"):
            run = self.runs()[f"{msg_id}:apple"]
            self.assertEqual((run["status"], run["wallet_name"]), (runner.OK, "Apple · GCash"))
            for private in self.PRIVATE:
                self.assertNotIn(private, str(run))

    def test_a_card_mapped_unmapped_and_set_to_dont_import(self):
        for payments, status in (
            ({card_payment("1234"): GCASH}, runner.OK),
            ({"gcash": GCASH}, runner.NO_WALLET),
            ({"gcash": GCASH, card_payment("1234"): DONT_IMPORT}, None),
        ):
            for name, html in (("1", APPLE_LAYOUT_1), ("2", APPLE_LAYOUT_2)):
                with self.subTest(f"layout {name}, {status}"):
                    self.upload.reset_mock()
                    self.add_user(payments, receipt_senders={"apple": True})
                    msg_id = f"a-{name}-{status}"
                    self.add_apple(msg_id, html.replace("Invoice.GCASH", "Visa .... 1234"))
                    runner.poll_all()
                    run = self.runs().get(f"{msg_id}:apple")
                    self.assertEqual(run and run["status"], status)
                    self.assertEqual(self.upload.called, status == runner.OK)

    def test_an_unknown_payment_adds_nothing_and_keeps_the_name_private(self):
        self.add_user({"gcash": GCASH}, receipt_senders={"apple": True})
        self.add_apple("a-1", APPLE_LAYOUT_1.replace("Invoice.GCASH", "Apple Account"))
        self.add_apple("a-2", APPLE_LAYOUT_2.replace("Invoice.GCASH", "Apple Account"))
        with self.assertLogs(level="DEBUG") as logs:
            runner.poll_all()
        self.upload.assert_not_called()
        for msg_id in ("a-1", "a-2"):
            self.assertEqual(self.runs()[f"{msg_id}:apple"]["status"], runner.PARSE_ERROR)
        for private in self.PRIVATE:
            self.assertNotIn(private, "\n".join(logs.output) + str(self.runs()))


class MayaTest(ReceiptTest):
    """Maya's receipts: by card or QR Ph, and sometimes in two emails."""

    PRIVATE = ("Juan", "0917000", "SAMPLE", "11111111-aaaa", "22222222-aaaa", "1,500", "420")

    def add_maya(self, msg_id, html, received=base.NEW):
        self.gmail.add(
            msg_id,
            received=received,
            query=receipts.MAYA.email_query,
            attachment=None,
            body="",
            html=html,
        )

    def add_maya_user(self, payments=None):
        both = {card_payment("1234"): GCASH, qrph_payment("5678"): GRABPAY}
        self.add_user(
            both if payments is None else payments, receipt_senders={"maya_receipt": True}
        )

    def run_of(self, msg_id):
        return self.runs().get(f"{msg_id}:maya_receipt")

    def assert_nothing_private(self, text):
        for private in self.PRIVATE:
            self.assertNotIn(private, text)

    def test_card_and_qr_ph_go_to_the_account_that_paid(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_CARD)
        self.add_maya("m-2", MAYA_QRPH)
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(runner.poll_all()["runs"], 2)
            self.assertEqual(runner.poll_all()["runs"], 0)  # once per email

        sent = {}
        for call in self.upload.call_args_list:
            (transaction,), account_id, _plan, _token = call.args
            sent[account_id] = transaction
        card, qrph = sent[ACCOUNT_ID], sent[base.OTHER_ACCOUNT_ID]
        self.assertEqual((card["payee_name"], card["amount"]), ("SAMPLE SHOP INC", -1500000))
        self.assertEqual((qrph["payee_name"], qrph["amount"]), ("SAMPLE TERMINAL .PH", -420000))
        for transaction in (card, qrph):
            self.assertEqual((transaction["cleared"], transaction["memo"]), ("uncleared", None))
            self.assertIsNone(transaction["import_id"])
        self.assertEqual(self.run_of("m-1")["wallet_name"], "Maya · Card ending 1234")
        self.assertEqual(self.run_of("m-2")["wallet_name"], "Maya · QR Ph account ending 5678")
        self.assert_nothing_private("\n".join(logs.output) + str(self.runs()))
        self.assert_nothing_private(str(self.store.progress_history))

    def test_unmapped_and_set_to_dont_import(self):
        methods = ((card_payment("1234"), MAYA_CARD), (qrph_payment("5678"), MAYA_QRPH))
        for payment, html in methods:
            for row, status in ((None, runner.NO_WALLET), (DONT_IMPORT, None)):
                with self.subTest(payment, status=status):
                    self.store.runs.clear()
                    self.add_maya_user({"gcash": GCASH, **({payment: row} if row else {})})
                    msg_id = f"m-{payment[:4]}-{status}"
                    self.add_maya(msg_id, html)
                    runner.poll_all()
                    run = self.run_of(msg_id)
                    self.assertEqual(run and run["status"], status)
        self.upload.assert_not_called()

    def assert_repeat(self, msg_id):
        run = self.run_of(msg_id)
        self.assertEqual((run["status"], run["created"]), (runner.SAME_PAYMENT, 0))
        self.assertIn("Same payment as another email", run["message"])
        self.assertNotIn("ynab_transaction_id", run)

    def test_two_emails_in_one_check_are_one_payment(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_CARD)
        self.add_maya("m-2", MAYA_CARD)
        self.assertEqual(runner.poll_all()["runs"], 2)
        self.upload.assert_called_once()
        repeats = [m for m in ("m-1", "m-2") if self.run_of(m)["status"] != runner.OK]
        self.assertEqual(len(repeats), 1)
        self.assert_repeat(repeats[0])

    def test_the_second_email_in_a_later_check_is_the_same_payment(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_CARD)
        runner.poll_all()
        self.store.clear_runs(base.SUB)
        self.add_maya("m-2", MAYA_CARD, received=datetime.now(UTC))
        runner.poll_all()
        self.upload.assert_called_once()
        self.assert_repeat("m-2")

    def test_the_second_email_when_the_first_had_a_problem(self):
        self.add_maya_user({"gcash": GCASH})
        self.add_maya("m-1", MAYA_CARD)
        runner.poll_all()
        self.assertEqual(self.run_of("m-1")["status"], runner.NO_WALLET)
        # entered by hand, as the first one's message says; mapped for next time
        self.add_maya_user()
        self.add_maya("m-2", MAYA_CARD)
        runner.poll_all()
        self.upload.assert_not_called()
        self.assert_repeat("m-2")

    def test_a_busy_ynab_leaves_both_emails_for_the_next_check(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_CARD)
        self.add_maya("m-2", MAYA_CARD)
        works, self.upload.side_effect = self.upload.side_effect, ynab.ApiException(status=503)
        runner.poll_all()
        self.assertEqual(self.runs(), {})
        self.upload.reset_mock()
        self.upload.side_effect = works
        runner.poll_all()
        self.upload.assert_called_once()

    def test_the_same_shop_and_amount_twice_are_two_payments(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_CARD)
        self.add_maya("m-2", MAYA_CARD.replace("11111111-aaaa", "33333333-aaaa"))
        runner.poll_all()
        self.assertEqual(self.upload.call_count, 2)

    def test_an_unreadable_receipt_keeps_the_email_private(self):
        self.add_maya_user()
        self.add_maya("m-1", MAYA_QRPH.replace("09170005678", "Juan 09170005678"))
        with self.assertLogs(level="DEBUG") as logs:
            runner.poll_all()
        self.assertEqual(self.run_of("m-1")["status"], runner.PARSE_ERROR)
        self.upload.assert_not_called()
        self.assert_nothing_private("\n".join(logs.output) + str(self.runs()))

    def test_only_maya_keeps_a_reference(self):
        self.add_user()
        self.add_receipt("r-1", GCASH_FOOD)
        runner.poll_all()
        self.assertNotIn("reference_hash", self.runs()["r-1:grab"])

    def test_maya_off_isnt_searched(self):
        self.add_user({card_payment("1234"): GCASH})  # Grab on, from before Maya
        self.add_maya("m-1", MAYA_CARD)
        runner.poll_all()
        self.assertIsNone(self.run_of("m-1"))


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
        for private in ("Sample Grill", "A-A1FOOD0000001AV", "A-A1RIDE0000002AV", "Sample Tower"):
            self.assertNotIn(private, text)
        self.assertIn("grab", text)


if __name__ == "__main__":
    unittest.main()

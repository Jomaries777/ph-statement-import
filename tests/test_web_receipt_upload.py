"""
Tests for web/receipt_upload.py and ynab_api/duplicates.py: the /receipts/upload
page's requests, with the made-up PDFs of tests/make_receipt_pdf.py and the
in-memory YNAB of tests/e2e/fake_ynab.py.
"""

import io
import threading
import unittest
from datetime import date, timedelta
from unittest import mock

import ynab

from statement_etl.autoimport import store as real_store
from statement_etl.parsers import receipt_pdf
from statement_etl.web import app as web
from statement_etl.web import state as web_state
from statement_etl.ynab_api import client
from tests import make_receipt_pdf as pdfs
from tests import test_web_auto_import as hosted
from tests.e2e import fake_ynab

ACCOUNT = fake_ynab.EXISTING_ACCOUNT_ID
OTHER_ACCOUNT = fake_ynab.NEW_ACCOUNT_ID
FOOD_DAY = date(2026, 12, 9)


class UploadMixin:
    def parse(self, *pages, data=None):
        data = pdfs.pdf_bytes(*pages) if data is None else data
        return self.client.post(
            "/api/receipt/parse",
            data={"pdf": (io.BytesIO(data), "receipt.pdf")},
            content_type="multipart/form-data",
        )


class LocalTest(UploadMixin, unittest.TestCase):
    """Local mode: no Google sign-in, a YNAB token typed on the page."""

    def setUp(self):
        web_state.STORE.clear()
        self.addCleanup(web_state.STORE.clear)
        self.ynab = fake_ynab.FakeYnab()
        self.enterContext(self.ynab.patch())
        self.client = web.app.test_client()
        self.client.post("/api/token", json={"token": fake_ynab.TOKEN})

    def post(self, step, account_id=ACCOUNT, **fields):
        body = {"plan_id": fake_ynab.PLAN_ID, "account_id": account_id, **fields}
        return self.client.post(f"/api/receipt/{step}", json=body)

    def added(self, account_id=ACCOUNT):
        return [t for t in self.ynab.transactions(account_id) if t.var_date.year == 2026]

    def in_ynab(self, day=FOOD_DAY, payee="GrabFood", amount=-840000, **fields):
        return self.ynab._add(ACCOUNT, day, payee, amount, **fields)

    def found(self):
        return [f["kind"] for f in self.post("check").get_json()["found"]]

    def test_read_check_and_add(self):
        response = self.parse(*pdfs.FOOD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "payee": "GrabFood",
                "date": "2026-12-09",
                "amount": "₱840.00",
                "paid_with": "GCash",
                "account_id": "",
            },
        )
        self.assertEqual(self.post("check").get_json(), {"found": []})

        sent = mock.Mock(wraps=client.import_transactions)
        with mock.patch.object(client, "import_transactions", sent):
            response = self.post("upload", seen=[])
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"/accounts/{ACCOUNT}", response.get_json()["ynab_url"])
        (transaction,) = sent.call_args.args[0]
        self.assertEqual((transaction["import_id"], transaction["memo"]), (None, None))
        self.assertEqual(transaction["cleared"], "uncleared")
        (added,) = self.added()
        self.assertEqual(
            (added.payee_name, added.var_date, added.amount, added.approved),
            ("GrabFood", FOOD_DAY, -840000, False),
        )

    def test_a_grabpay_receipt_is_cleared(self):
        self.parse(*pdfs.RIDE)
        with mock.patch.object(client, "import_transactions") as sent:
            self.post("upload")
        self.assertEqual(sent.call_args.args[0][0]["cleared"], "cleared")

    def test_the_same_pdf_again_asks_first(self):
        self.parse(*pdfs.GREEN_GSM)
        self.assertEqual(self.post("upload").status_code, 200)

        self.parse(*pdfs.GREEN_GSM)
        (found,) = self.post("check").get_json()["found"]
        self.assertEqual(
            (found["kind"], found["payee"], found["date"], found["amount"]),
            ("entry", "Green GSM", "2026-12-05", "₱1,150.00"),
        )
        # Not without the user having seen it, e.g. it was added after the check
        response = self.post("upload", seen=[])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["found"], [found])
        self.assertEqual(len(self.added()), 1)
        # Another purchase, says the user
        self.assertEqual(self.post("upload", seen=[found["id"]]).status_code, 200)
        self.assertEqual(len(self.added()), 2)

    def test_what_may_be_the_same_purchase(self):
        self.parse(*pdfs.FOOD)
        ten, eleven = timedelta(days=10), timedelta(days=11)
        row = {"payee": "Payment to Sample", "import_id": "ETLPH:1"}
        for name, entry, expected in (
            ("statement row 10 days later", {"day": FOOD_DAY + ten, **row}, ["statement"]),
            ("statement row 10 days before", {"day": FOOD_DAY - ten, **row}, ["statement"]),
            ("statement row 11 days later", {"day": FOOD_DAY + eleven, **row}, []),
            ("statement row 11 days before", {"day": FOOD_DAY - eleven, **row}, []),
            ("statement row, other amount", {"amount": -840010, **row}, []),
            ("by hand, another payee", {"payee": "Lunch"}, []),
            ("by hand, another day", {"day": FOOD_DAY + timedelta(days=1)}, []),
            ("a refund", {"amount": 840000}, []),
            ("the same", {}, ["entry"]),
        ):
            with self.subTest(name):
                transaction = self.in_ynab(**entry)
                self.assertEqual(self.found(), expected)
                transaction.deleted = True
        self.assertEqual(self.found(), [])  # deleted ones don't count

    def test_a_double_click_adds_it_once(self):
        self.parse(*pdfs.FOOD)
        adding, go_on = threading.Event(), threading.Event()
        send = client.import_transactions

        def slowly(*args):
            adding.set()
            go_on.wait(5)
            return send(*args)

        cookie = self.client.get_cookie("session").value
        second = web.app.test_client()
        second.set_cookie("session", cookie)
        with mock.patch.object(client, "import_transactions", slowly):
            first = threading.Thread(target=self.post, args=("upload",))
            first.start()
            adding.wait(5)
            body = {"plan_id": fake_ynab.PLAN_ID, "account_id": ACCOUNT}
            answer = second.post("/api/receipt/upload", json=body)
            go_on.set()
            first.join()
        self.assertEqual(answer.status_code, 400)
        self.assertEqual(self.post("upload").status_code, 400)  # nor a later one
        self.assertEqual(len(self.added()), 1)

    def test_no_answer_from_ynab_keeps_the_receipt(self):
        self.parse(*pdfs.FOOD)
        send = client.import_transactions

        def added_but_no_answer(*args):
            send(*args)
            raise TimeoutError("Juan Dela Cruz")

        with (
            mock.patch.object(client, "import_transactions", added_but_no_answer),
            self.assertLogs("statement_etl", "WARNING") as logs,
        ):
            response = self.post("upload")
        self.assertEqual(response.status_code, 502)
        self.assertIn("Look in YNAB before trying again", response.get_json()["error"])
        self.assertNotIn("Juan", "".join(logs.output) + response.text)
        self.assertEqual(self.post("upload").status_code, 409)  # the next try finds it
        self.assertEqual(len(self.added()), 1)

    def test_a_ynab_error_keeps_the_receipt(self):
        self.parse(*pdfs.FOOD)
        busy = mock.Mock(side_effect=ynab.ApiException(status=503, reason="Busy"))
        with mock.patch.object(client, "import_transactions", busy):
            self.assertEqual(self.post("upload").status_code, 502)
        self.assertEqual(self.post("upload").status_code, 200)

    def test_incomplete_requests(self):
        for step in ("check", "upload"):
            self.assertEqual(self.post(step).get_json()["error"], "Read a receipt first.")
        self.parse(*pdfs.FOOD)
        for step in ("check", "upload"):
            for body in (None, [], {}, {"plan_id": "p"}, {"plan_id": 1, "account_id": 2}):
                with self.subTest(step, body=body):
                    response = self.client.post(f"/api/receipt/{step}", json=body)
                    self.assertEqual(response.status_code, 400)
        self.client.post("/oauth/logout")
        response = self.post("upload")
        self.assertEqual((response.status_code, response.get_json()["reconnect"]), (401, True))
        self.assertEqual(self.added(), [])

    def test_a_refused_pdf_leaves_nothing_waiting(self):
        self.assertEqual(self.client.post("/api/receipt/parse").status_code, 400)
        self.parse(*pdfs.FOOD)
        response = self.parse(*pdfs.FOOD, *pdfs.RIDE)
        self.assertEqual(response.status_code, 400)
        self.assertIn("more than one receipt", response.get_json()["error"])
        self.assertEqual(self.post("upload").get_json()["error"], "Read a receipt first.")

    def test_an_unexpected_problem_says_nothing_about_the_receipt(self):
        with (
            mock.patch.object(receipt_pdf, "read_receipt", side_effect=KeyError("Juan")),
            self.assertLogs("statement_etl", "WARNING") as logs,
        ):
            response = self.parse(*pdfs.FOOD)
        self.assertEqual(response.get_json()["error"], "The receipt couldn't be read.")
        self.assertNotIn("Juan", "".join(logs.output))

    def test_only_what_the_page_shows_is_kept(self):
        self.parse(*pdfs.FOOD)
        kept = str(web_state.STORE)
        for private in ("Juan", "A-A1FOOD0000001AV", "Chicken", "Grill"):
            self.assertNotIn(private, kept)
        # A reload shows it again, and the browser keeps no copy of the page
        page = self.client.get("/receipts/upload")
        self.assertIn("GrabFood", page.text)
        self.assertEqual(page.headers["Cache-Control"], "no-store")

    def test_the_statement_and_the_receipt_dont_mix(self):
        self.parse(*pdfs.FOOD)
        self.assertIsNone(self.client.get("/api/status").get_json()["parsed"])
        body = {"plan_id": fake_ynab.PLAN_ID, "account_id": ACCOUNT}
        self.assertEqual(self.client.post("/api/upload", json=body).status_code, 400)

    def test_the_menu_in_local_mode(self):
        for path in ("/", "/receipts/upload", "/transfer-rules"):
            self.assertIn('href="/receipts/upload"', self.client.get(path).text)
        self.assertNotIn('href="/receipts"', self.client.get("/").text)


class SignedInTest(UploadMixin, hosted.AutoImportWebTest):
    """Hosted mode: the account is chosen from the payment methods in Settings."""

    def account_for(self, methods, **user):
        self.store.users.clear()
        methods = {k: {"account_id": "a-1", "account_name": "x", **m} for k, m in methods.items()}
        self.sign_in_google(payment_methods=methods, **user)
        return self.parse(*pdfs.FOOD).get_json()["account_id"]

    def test_the_mapped_account(self):
        self.assertEqual(self.account_for({"gcash": {"enabled": True}}), "a-1")
        self.assertEqual(self.account_for({"gcash": {"enabled": False}}), "")
        self.assertEqual(self.account_for({"card:1234": {"enabled": True}}), "")
        page = self.client.get("/receipts/upload").text
        self.assertIn('data-has-saved-ynab="true"', page)
        self.assertIn(f'data-plan-id="{hosted.PLAN_ID}"', page)

    def test_not_signed_in_not_invited_or_unreadable(self):
        page = self.client.get("/receipts/upload").text
        self.assertIn('data-has-saved-ynab="false"', page)
        self.assertNotIn('id="ynab-token"', page)  # hosted: the YNAB login only
        self.assertEqual(self.parse(*pdfs.FOOD).get_json()["account_id"], "")
        on = {"gcash": {"enabled": True}}
        self.assertEqual(self.account_for(on, email=hosted.UNINVITED_EMAIL), "")
        self.assertEqual(self.account_for(on), "a-1")
        self.store.users[hosted.SUB][real_store.PAYMENT_METHODS] = "not encrypted"
        self.assertEqual(self.parse(*pdfs.FOOD).get_json()["account_id"], "")

    def test_reading_is_rate_limited(self):
        for _ in range(10):
            self.assertEqual(self.client.post("/api/receipt/parse").status_code, 400)
        self.assertEqual(self.client.post("/api/receipt/parse").status_code, 429)

    def test_the_login_comes_back_here(self):
        self.client.get("/oauth/login?next=/receipts/upload")
        with self.client.session_transaction() as browser:
            self.assertEqual(browser["oauth_next"], "/receipts/upload")


if __name__ == "__main__":
    unittest.main()

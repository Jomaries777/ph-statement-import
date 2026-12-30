"""
The web page, driven the way a user would in headless Chromium (Playwright),
against the fake YNAB (fake_ynab.py) and made-up statement PDFs (make_pdf.py).

Each test gets a fresh browser context (new session cookie) and a fresh fake
YNAB. Elements are found by the page's own ids (#pdf, #parse-btn, #ynab-token,
#account, #upload-btn, ...).

On a failure a screenshot and a Playwright trace go to test-results/
(open the trace with: python -m playwright show-trace <file>.zip).

Skipped when Playwright isn't installed. With REQUIRE_E2E=1 (set in CI) a
missing Playwright or Chromium is an error instead.

Setup:
    pip install -r requirements-dev.txt
    python -m playwright install chromium
    REQUIRE_E2E=1 python -m unittest tests.e2e.test_web_flow -v
"""

import os
import re
import tempfile
import unittest
import urllib.parse
from datetime import date
from pathlib import Path
from unittest import mock

import tests  # noqa: F401 - the safety net: nothing reaches YNAB or the keyring
from statement_etl import local_settings
from tests import make_receipt_pdf
from tests.e2e import fake_ynab, make_pdf
from tests.e2e.fake_server import FakeServer
from tests.hosted import PUBLIC_URL, hosted_mode

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

REQUIRE_E2E = os.environ.get("REQUIRE_E2E") == "1"
RESULTS_DIR = Path(__file__).resolve().parents[2] / "test-results"
TIMEOUT_MS = 10_000

# Made up; the generated PDFs aren't encrypted, so any password opens them
PDF_PASSWORD = "not-a-real-password"


@unittest.skipIf(
    sync_playwright is None and not REQUIRE_E2E,
    "Playwright not installed (pip install -r requirements-dev.txt)",
)
class BrowserTest(unittest.TestCase):
    """Headless Chromium on the web app with the fake YNAB; hosted = True for hosted mode."""

    hosted = False

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise RuntimeError("REQUIRE_E2E=1 but Playwright is not installed")
        if cls.hosted:
            cls.enterClassContext(hosted_mode())  # before the server takes the app
        cls.server = FakeServer().start()
        cls.addClassCleanup(cls.server.stop)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        try:
            cls.browser = cls.playwright.chromium.launch()
        except PlaywrightError as e:
            if REQUIRE_E2E:
                raise
            raise unittest.SkipTest(
                f"Chromium not installed (python -m playwright install chromium): {e}"
            ) from None
        cls.addClassCleanup(cls.browser.close)
        expect.set_options(timeout=TIMEOUT_MS)

    def setUp(self):
        self.server.reset()
        self.ynab = self.server.ynab
        self.context = self.browser.new_context()
        self.context.set_default_timeout(TIMEOUT_MS)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        # Errors in the browser console, e.g. code the Content-Security-Policy blocked
        self.console_errors = []
        self.page.on("console", lambda m: m.type == "error" and self.console_errors.append(m.text))
        # networkidle: the page's start-up /api/status call has finished, so it
        # can't undo what the test does next
        self.page.goto(self.server.url, wait_until="networkidle")

    def tearDown(self):
        # unittest marks the outcome before tearDown runs
        failed = not getattr(self._outcome, "success", True)
        name = re.sub(r"[^\w.-]", "_", self.id())
        try:
            if failed:
                RESULTS_DIR.mkdir(exist_ok=True)
                self.page.screenshot(path=RESULTS_DIR / f"{name}.png", full_page=True)
                self.context.tracing.stop(path=RESULTS_DIR / f"{name}-trace.zip")
            else:
                self.context.tracing.stop()
        finally:
            self.context.close()


class WebFlowTest(BrowserTest):
    """Local mode: the 4 steps with a personal access token."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        folder = Path(cls.tmp.name)
        cls.balanced_pdf = folder / "balanced.pdf"
        cls.gap_pdf = folder / "with_gap.pdf"
        cls.extended_pdf = folder / "extended.pdf"
        make_pdf.balanced(cls.balanced_pdf)
        make_pdf.with_gap(cls.gap_pdf)
        # The balanced statement plus one later row, as the next month's
        # statement would overlap the last one
        make_pdf.make_statement(
            cls.extended_pdf,
            make_pdf.BALANCED_ROWS
            + [
                make_pdf.Row(
                    "2025-09-06 07:45 PM",
                    "Payment to Sample Bakery",
                    "9990000000005",
                    "50.00",
                    "",
                    "1200.00",
                )
            ],
            make_pdf.BALANCED_STARTING,
            "1200.00",
        )
        super().setUpClass()

    # ---- user actions ----------------------------------------------------------

    def parse(self, pdf, password=PDF_PASSWORD):
        """Step 1: pick GCash, choose the PDF, type the password, Parse."""
        page = self.page
        page.select_option("#source", "gcash")
        page.set_input_files("#pdf", str(pdf))
        page.fill("#password", password)
        page.click("#parse-btn")
        expect(page.locator("#parse-btn")).to_have_text("Parse")

    def connect(self, token=fake_ynab.TOKEN):
        """Step 2: type the personal access token, Connect."""
        self.page.fill("#ynab-token", token)
        self.page.click("#token-btn")
        expect(self.page.locator("#token-btn")).to_have_text("Connect")

    def choose_account(self, account_id):
        """Step 3: the only plan is picked by itself; choose the account."""
        expect(self.page.locator("#plan")).to_have_value(fake_ynab.PLAN_ID)
        self.page.select_option("#account", account_id)

    def upload(self):
        """Step 4: Upload, and wait until it's done."""
        self.page.click("#upload-btn")
        expect(self.page.locator("#upload-btn")).not_to_have_text("Uploading…")

    def preview_rows(self):
        return self.page.locator("#preview-table tbody tr")

    def result_rows(self):
        return self.page.locator("#results-table tbody tr")

    def created(self, account_id):
        """Transactions the app created in the fake YNAB account."""
        return [t for t in self.ynab.transactions(account_id) if t.import_id]

    # ---- scenarios ---------------------------------------------------------------

    def test_happy_path_through_all_four_steps(self):
        page = self.page
        account = fake_ynab.EXISTING_ACCOUNT_ID

        # 1. Statement
        self.parse(self.balanced_pdf)
        expect(page.locator("#parse-msg")).to_have_text(
            "Parsing successful: 4 GCash transactions from balanced.pdf"
        )
        expect(self.preview_rows()).to_have_count(4)
        expect(self.preview_rows().nth(1)).to_contain_text(
            "Payment to Sample Coffee Shop, Merchant Transaction Number: TEST0000001"
        )
        expect(page.locator("#preview-totals")).to_have_text(
            "Total debit 500.00 · Total credit 750.00 · matches statement ✓"
        )
        expect(page.locator("#balance-msg")).to_be_hidden()
        expect(page.locator("#parse-steps")).to_be_hidden()  # the message above says it all
        expect(page.locator("#card-parse")).to_have_class(re.compile(r"\bcomplete\b"))

        # 2. YNAB
        self.connect()
        expect(page.locator("#status-pill")).to_have_text("● Connected")
        expect(page.locator("#ynab-on-label")).to_have_text(
            "● Connected with your personal access token"
        )
        expect(page.locator("#ynab-token")).to_have_value("")

        # 3. Plan & Account
        expect(page.locator("#account option")).to_have_count(3)  # "Choose…" + 2
        self.choose_account(account)
        expect(page.locator("#start-check")).to_have_text(
            "✓ Starting balance matches YNAB: 1,000.00"
        )

        # 4. Upload
        expect(page.locator("#upload-summary")).to_have_text(
            f"4 transactions → {fake_ynab.PLAN_NAME} / "
            f"{fake_ynab.EXISTING_ACCOUNT_NAME} (cash) – ₱1,000.00"
        )
        expect(page.locator("#upload-btn")).to_have_text("Upload 4 transactions to YNAB")
        expect(page.locator("#upload-btn")).to_be_enabled()
        expect(page.locator("#categorize-row")).to_be_hidden()  # hosted mode only
        self.upload()
        expect(page.locator("#upload-msg")).to_have_text(
            "Import successful: 4 transactions created in YNAB (unapproved)"
        )
        expect(self.result_rows()).to_have_count(4)
        expect(self.result_rows().nth(1)).to_contain_text("Sample Coffee Shop")
        expect(self.result_rows().nth(1)).to_contain_text("GCash Ref: 9990000000002")
        expect(self.result_rows().nth(1)).to_contain_text("-₱150.25")
        expect(page.locator("#results-table tbody tr.missing")).to_have_count(0)
        expect(page.locator("#end-check")).to_have_text("✓ Ending balance matches YNAB: 1,250.00")
        expect(page.locator("#upload-steps li")).to_have_text(
            [
                "Statement read: 4 rows",
                "Starting balance checked",
                "Uploaded 4 transactions to YNAB",
                "Ending balance checked",
            ]
        )
        expect(page.locator("#upload-steps li.done")).to_have_count(4)
        expect(page.locator("#upload-elapsed")).to_contain_text("Finished in")
        expect(page.locator("#ynab-link")).to_have_attribute(
            "href", f"https://app.ynab.com/{fake_ynab.PLAN_ID}/accounts/{account}"
        )
        expect(page.locator("#upload-skipped")).to_be_hidden()
        expect(page.locator("#upload-btn")).to_have_text("Nothing new to upload")
        expect(page.locator("#upload-btn")).to_be_disabled()

        # What the fake YNAB received
        created = self.created(account)
        self.assertEqual(len(created), 4)
        self.assertEqual(self.ynab.balance(account), 1_250_000)
        self.assertFalse(any(t.approved for t in created))
        self.assertEqual([t.amount for t in created], [500_000, -150_250, 250_000, -349_750])
        # Nothing on the page was blocked by the Content-Security-Policy
        self.assertEqual(self.console_errors, [])

    def test_reupload_skips_what_is_already_in_ynab(self):
        page = self.page
        account = fake_ynab.EXISTING_ACCOUNT_ID
        self.parse(self.balanced_pdf)
        self.connect()
        self.choose_account(account)
        self.upload()
        expect(page.locator("#upload-msg")).to_contain_text("4 transactions created")

        # The same statement again: nothing new to upload
        self.parse(self.balanced_pdf)
        start = page.locator("#start-check")
        expect(start).to_contain_text("4 transactions already in YNAB. Only 0 will be uploaded.")
        expect(page.locator("#upload-btn")).to_have_text("Nothing new to upload")
        expect(page.locator("#upload-btn")).to_be_disabled()

        # A later statement that overlaps it: only the new row is added
        self.parse(self.extended_pdf)
        expect(start).to_contain_text("4 transactions already in YNAB. Only 1 will be uploaded.")
        # YNAB's balance as of the day before the statement starts is 1,000.00:
        # the 4 rows it already has are dated inside the statement
        expect(start).to_contain_text("Starting balance matches YNAB.")
        expect(start.locator("dd")).to_have_text(["1,000.00", "1,000.00", "1,200.00"])
        expect(page.locator("#upload-btn")).to_have_text("Upload 1 transaction to YNAB")
        self.upload()
        expect(page.locator("#upload-msg")).to_have_text(
            "Import successful: 1 transactions created in YNAB (unapproved)"
        )
        expect(page.locator("#upload-skipped")).to_have_text("Skipped 4 already imported")
        expect(self.result_rows()).to_have_count(1)
        expect(self.result_rows().first).to_contain_text("Sample Bakery")
        expect(page.locator("#end-check")).to_have_text("✓ Ending balance matches YNAB: 1,200.00")

        # No duplicates in YNAB
        created = self.created(account)
        self.assertEqual(len(created), 5)
        self.assertEqual(len({t.import_id for t in created}), 5)
        self.assertEqual(self.ynab.balance(account), 1_200_000)

    def test_balance_gap_shows_and_flags_correction_rows(self):
        page = self.page
        account = fake_ynab.EXISTING_ACCOUNT_ID
        self.parse(self.gap_pdf)
        expect(page.locator("#parse-msg")).to_have_text(
            "Parsing successful: 4 GCash transactions from with_gap.pdf (+3 balance corrections)"
        )
        warning = page.locator("#balance-msg")
        expect(warning).to_be_visible()
        expect(warning.locator("strong")).to_have_text(
            "⚠ Balance does not add up — 3 correction rows added"
        )
        expect(warning.locator("dt")).to_have_text(
            [
                "2025-09-01 08:15 AM · STARTING BALANCE CORRECTION",
                "2025-09-03 06:05 PM · Refund from Sample Coffee Shop",
                "2025-09-04 09:30 AM · MISSING TRANSACTIONS IN GCASH STATEMENT",
            ]
        )
        expect(warning.locator("dd")).to_have_text(["+100.00", "+50.00", "-50.00"])
        expect(self.preview_rows()).to_have_count(7)
        missing = page.locator("#preview-table tbody tr.missing")
        expect(missing).to_have_count(3)
        expect(missing.first).to_contain_text("S9990000000011")

        self.connect()
        self.choose_account(account)
        expect(page.locator("#start-check")).to_have_text(
            "✓ Starting balance matches YNAB: 1,000.00"
        )
        expect(page.locator("#upload-btn")).to_have_text("Upload 7 transactions to YNAB")
        self.upload()
        expect(page.locator("#upload-msg")).to_contain_text("7 transactions created")
        expect(self.result_rows()).to_have_count(7)
        flagged = page.locator("#results-table tbody tr.missing")
        expect(flagged).to_have_count(3)
        expect(flagged.nth(0)).to_contain_text("STARTING BALANCE CORRECTION")
        expect(flagged.nth(1)).to_contain_text("Refund from Sample Coffee Shop")
        expect(flagged.nth(2)).to_contain_text("MISSING TRANSACTIONS IN GCASH STATEMENT")
        expect(page.locator("#end-check")).to_have_text("✓ Ending balance matches YNAB: 1,400.00")

        # Correction rows are red-flagged in YNAB, the statement's own rows aren't
        red = [t for t in self.created(account) if t.flag_color and t.flag_color.value == "red"]
        self.assertEqual(len(red), 3)
        self.assertTrue(all(re.fullmatch(r"GCash Ref: [SRM]\d+", t.memo) for t in red))
        self.assertEqual(self.ynab.balance(account), 1_400_000)

    def test_new_account_gets_the_statement_starting_balance(self):
        page = self.page
        account = fake_ynab.NEW_ACCOUNT_ID
        self.parse(self.balanced_pdf)
        self.connect()
        self.choose_account(account)
        expect(page.locator("#start-check")).to_have_text(
            "ⓘ New YNAB account: its Starting Balance (250.00) will be set to the "
            "statement starting balance (1,000.00) when you upload."
        )
        self.upload()
        expect(page.locator("#upload-msg")).to_contain_text("4 transactions created")
        expect(page.locator("#start-check")).to_have_text(
            "ⓘ New YNAB account: Starting Balance set from 250.00 to 1,000.00 "
            "(the statement starting balance)."
        )
        expect(page.locator("#end-check")).to_have_text("✓ Ending balance matches YNAB: 1,250.00")
        expect(page.locator("#upload-steps li")).to_have_text(
            [
                "Statement read: 4 rows",
                "Starting balance checked",
                "Uploaded 4 transactions to YNAB",
                "Ending balance checked",
            ]
        )
        expect(page.locator("#upload-steps li.done")).to_have_count(4)
        expect(page.locator("#upload-elapsed")).to_contain_text("Finished in")

        starting = [
            t
            for t in self.ynab.transactions(account)
            if t.payee_name == fake_ynab.STARTING_BALANCE_PAYEE
        ]
        self.assertEqual([t.amount for t in starting], [1_000_000])
        self.assertEqual(self.ynab.balance(account), 1_250_000)
        # The other account is untouched
        self.assertEqual(self.ynab.balance(fake_ynab.EXISTING_ACCOUNT_ID), 1_000_000)

    def test_wrong_token_stays_disconnected(self):
        page = self.page
        self.connect("wrong-token")
        expect(page.locator("#ynab-msg")).to_have_text(
            "YNAB rejected this token. Copy it again from YNAB Developer Settings."
        )
        expect(page.locator("#status-pill")).to_have_text("○ Not connected")
        expect(page.locator("#ynab-off")).to_be_visible()
        expect(page.locator("#ynab-on")).to_be_hidden()
        expect(page.locator("#card-target")).to_have_class(re.compile(r"\bdisabled\b"))
        expect(page.locator("#plan")).to_have_value("")
        self.assertNotIn("get_plans", [method for method, _ in self.ynab.calls])

    def test_not_a_pdf_shows_an_error(self):
        page = self.page
        page.set_input_files(
            "#pdf",
            [
                {
                    "name": "notes.pdf",
                    "mimeType": "application/pdf",
                    "buffer": b"This is a text file, not a PDF.",
                }
            ],
        )
        page.click("#parse-btn")
        expect(page.locator("#parse-msg")).to_contain_text("Could not read the PDF")
        expect(page.locator("#parse-msg")).to_have_class(re.compile(r"\berr\b"))
        # The step it stopped at turns red; the ones after it never ran
        expect(page.locator("#parse-steps li.failed")).to_have_text("Opening the PDF")
        expect(page.locator("#parse-steps li.todo")).to_have_count(1)
        expect(page.locator("#preview")).to_be_hidden()
        expect(page.locator("#card-parse")).not_to_have_class(re.compile(r"\bcomplete\b"))

    def test_disconnect_goes_back_to_token_entry(self):
        page = self.page
        self.connect()
        expect(page.locator("#status-pill")).to_have_text("● Connected")
        page.click("#disconnect-btn")
        expect(page.locator("#status-pill")).to_have_text("○ Not connected")
        expect(page.locator("#ynab-off")).to_be_visible()
        expect(page.locator("#ynab-on")).to_be_hidden()
        expect(page.locator("#plan option")).to_have_text(["— connect to YNAB first —"])

        # Still disconnected after a reload: the server forgot the token
        page.reload(wait_until="networkidle")
        expect(page.locator("#status-pill")).to_have_text("○ Not connected")
        expect(page.locator("#ynab-off")).to_be_visible()

    def test_reload_restores_the_preview_and_connection(self):
        page = self.page
        self.parse(self.balanced_pdf)
        self.connect()
        expect(page.locator("#status-pill")).to_have_text("● Connected")

        page.reload(wait_until="networkidle")
        expect(page.locator("#parse-msg")).to_have_text(
            "Parsing successful: 4 GCash transactions from balanced.pdf"
        )
        expect(self.preview_rows()).to_have_count(4)
        expect(page.locator("#preview-totals")).to_contain_text("matches statement ✓")
        expect(page.locator("#status-pill")).to_have_text("● Connected")
        # Plans are loaded again, so the upload can carry on
        self.choose_account(fake_ynab.EXISTING_ACCOUNT_ID)
        expect(page.locator("#upload-btn")).to_have_text("Upload 4 transactions to YNAB")

    def test_transfer_rules_are_saved_on_this_computer(self):
        page = self.page
        settings = Path(self.tmp.name) / "settings.json"
        self.enterContext(mock.patch.dict(os.environ, {"LOCAL_SETTINGS_PATH": str(settings)}))
        self.connect()
        page.click("#transfer-rules-link")
        expect(page.locator("#ynab-on")).to_be_visible()
        expect(page.locator("#plan")).to_have_value(fake_ynab.PLAN_ID)  # the only plan

        page.click("#add-rule-btn")
        expect(page.locator("#rules-table th")).to_have_text(
            [
                "From: Bank #1",
                "Bank #1 shows (money out)",
                "",
                "To: Bank #2",
                "Bank #2 shows (money in)",
                "",
            ]
        )
        rule = page.locator("#rules-table tbody tr")
        # The plan's first two accounts are picked; Bank #2 is then changed
        expect(rule.locator("select").first).to_have_value(fake_ynab.EXISTING_ACCOUNT_ID)
        rule.locator("select").last.select_option(fake_ynab.NEW_ACCOUNT_ID)
        rule.locator("input").first.fill("Transfer to 0917123")
        expect(rule.locator("input").last).to_have_attribute("placeholder", "Optional")
        page.click("#save-btn")
        expect(page.locator("#save-msg")).to_have_text("Saved 1 rule.")

        page.reload(wait_until="networkidle")
        expect(rule.locator("input").first).to_have_value("Transfer to 0917123")
        expect(rule.locator("select").last).to_have_value(fake_ynab.NEW_ACCOUNT_ID)
        self.assertTrue(settings.exists())
        self.assertEqual(self.console_errors, [])

    def test_a_rule_from_another_plan_switches_to_the_same_named_accounts(self):
        # e.g. saved before a YNAB "fresh start", which gives every account a new id
        page = self.page
        settings = Path(self.tmp.name) / "old-plan-settings.json"
        self.enterContext(mock.patch.dict(os.environ, {"LOCAL_SETTINGS_PATH": str(settings)}))
        local_settings.save_settings(
            transfer_plan_id="old-plan",
            transfer_pairs=[
                {
                    "account_1_id": "old-wallet",
                    "account_1_name": fake_ynab.EXISTING_ACCOUNT_NAME,
                    "description_1": "Transfer to 0917123",
                    "account_2_id": "old-closed-bank",
                    "account_2_name": "Closed Bank",
                    "description_2": "",
                }
            ],
        )
        self.connect()
        page.click("#transfer-rules-link")
        rule = page.locator("#rules-table tbody tr")
        expect(rule.locator("select").first).to_have_value(fake_ynab.EXISTING_ACCOUNT_ID)
        # No account of that name in this plan: marked, and saving says which bank
        expect(rule.locator("select").last.locator("option:checked")).to_have_text(
            "Closed Bank (not in this plan)"
        )
        page.click("#save-btn")
        expect(page.locator("#save-msg")).to_have_text(
            "Rule 1: Closed Bank isn't an open account in this plan. Choose Bank #2 again."
        )

        rule.locator("select").last.select_option(fake_ynab.NEW_ACCOUNT_ID)
        page.click("#save-btn")
        expect(page.locator("#save-msg")).to_have_text("Saved 1 rule.")
        saved = local_settings.load_settings()["transfer_pairs"][0]
        self.assertEqual(
            (saved["account_1_id"], saved["account_2_id"]),
            (fake_ynab.EXISTING_ACCOUNT_ID, fake_ynab.NEW_ACCOUNT_ID),
        )

    def test_a_row_matching_a_transfer_rule_becomes_a_ynab_transfer(self):
        page = self.page
        settings = Path(self.tmp.name) / "rules-upload-settings.json"
        self.enterContext(mock.patch.dict(os.environ, {"LOCAL_SETTINGS_PATH": str(settings)}))
        gcash, gotyme = fake_ynab.EXISTING_ACCOUNT_ID, fake_ynab.NEW_ACCOUNT_ID
        local_settings.save_settings(
            # make_pdf.BALANCED_ROWS[2]: "Cash-in from Test Bank", +250.00
            transfer_pairs=[
                {
                    "account_1_id": gcash,
                    "account_1_name": fake_ynab.EXISTING_ACCOUNT_NAME,
                    "description_1": "cash-in from test bank",
                    "account_2_id": gotyme,
                    "account_2_name": "GoTyme",
                    "description_2": "",
                }
            ],
        )
        self.parse(self.balanced_pdf)
        self.connect()
        self.choose_account(gcash)
        expect(self.preview_rows().nth(2).locator(".transfer-badge")).to_have_text("→ GoTyme")
        expect(page.locator("#preview-table .transfer-badge")).to_have_count(1)

        self.upload()
        expect(page.locator("#upload-msg")).to_have_text(
            "Import successful: 4 transactions created in YNAB (unapproved) · 1 transfer"
        )
        expect(page.locator("#upload-steps")).to_contain_text("1 row marked as transfer")
        # YNAB added the other side to the GoTyme account by itself
        other_sides = [t for t in self.ynab.transactions(gotyme) if t.transfer_account_id]
        self.assertEqual(
            [(t.amount, t.transfer_account_id) for t in other_sides], [(-250000, gcash)]
        )
        self.assertEqual(self.console_errors, [])


class ReceiptUploadTest(BrowserTest):
    """/receipts/upload in local mode: a receipt PDF, a token, an account."""

    def setUp(self):
        super().setUp()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.food = make_receipt_pdf.write(folder / "food.pdf", *make_receipt_pdf.FOOD)
        self.two = make_receipt_pdf.write(
            folder / "two.pdf", *make_receipt_pdf.FOOD, *make_receipt_pdf.RIDE
        )
        self.page.click("#receipts-link")
        expect(self.page.locator("h1")).to_have_text("Upload a receipt")

    def read(self, pdf):
        self.page.set_input_files("#pdf", str(pdf))
        self.page.click("#read-btn")

    def grab_food(self):
        transactions = self.ynab.transactions(fake_ynab.EXISTING_ACCOUNT_ID)
        return [t for t in transactions if t.payee_name == "GrabFood"]

    def test_add_a_receipt_and_the_same_one_again(self):
        page = self.page
        add = page.locator("#upload-btn")
        self.read(self.food)
        expect(page.locator("#receipt")).to_contain_text("GrabFood")
        expect(page.locator("#receipt")).to_contain_text("₱840.00")
        expect(page.locator("#receipt")).to_contain_text("Dec 9, 2026 · paid with GCash")
        expect(add).to_be_disabled()

        page.fill("#ynab-token", fake_ynab.TOKEN)
        page.click("#token-btn")
        expect(page.locator("#plan")).to_have_value(fake_ynab.PLAN_ID)
        page.select_option("#account", fake_ynab.EXISTING_ACCOUNT_ID)
        expect(add).to_have_text("Add to YNAB")
        expect(add).to_be_enabled()
        add.click()
        expect(page.locator("#upload-msg")).to_contain_text("GrabFood ₱840.00 was added to YNAB")
        expect(page.locator("#ynab-link")).to_be_visible()
        expect(add).to_be_disabled()
        self.assertEqual(len(self.grab_food()), 1)

        # The same PDF again: it asks first
        self.read(self.food)
        expect(page.locator("#found")).to_contain_text("may already be in YNAB")
        expect(page.locator("#found li")).to_have_text("GrabFood · Dec 9, 2026 · ₱840.00")
        expect(add).to_have_text("Add anyway")
        self.assertEqual(len(self.grab_food()), 1)
        page.reload(wait_until="networkidle")  # still waiting, and still connected
        expect(page.locator("#receipt")).to_contain_text("GrabFood")
        page.select_option("#account", fake_ynab.EXISTING_ACCOUNT_ID)
        expect(add).to_have_text("Add anyway")
        add.click()
        expect(page.locator("#upload-msg")).to_contain_text("was added to YNAB")
        self.assertEqual(len(self.grab_food()), 2)
        self.assertEqual(self.console_errors, [])

    def test_an_entry_added_after_the_check(self):
        page = self.page
        self.read(self.food)
        page.fill("#ynab-token", fake_ynab.TOKEN)
        page.click("#token-btn")
        page.select_option("#account", fake_ynab.EXISTING_ACCOUNT_ID)
        expect(page.locator("#upload-btn")).to_be_enabled()
        account = fake_ynab.EXISTING_ACCOUNT_ID
        self.ynab._add(account, date(2026, 12, 9), "GrabFood", -840000)
        page.click("#upload-btn")
        expect(page.locator("#found")).to_contain_text("may already be in YNAB")
        expect(page.locator("#upload-btn")).to_have_text("Add anyway")
        self.assertEqual(len(self.grab_food()), 1)

    def test_a_refused_pdf(self):
        self.read(self.food)
        expect(self.page.locator("#receipt")).to_be_visible()
        self.read(self.two)
        expect(self.page.locator("#receipt-msg")).to_contain_text("more than one receipt")
        expect(self.page.locator("#receipt")).to_be_hidden()
        expect(self.page.locator("#upload-btn")).to_be_disabled()


class HostedWebFlowTest(BrowserTest):
    """Hosted mode (PUBLIC_URL set): YNAB login is the only way to connect."""

    hosted = True

    def test_only_the_ynab_login_shows(self):
        page = self.page
        expect(page.locator("#connect-btn")).to_be_visible()
        expect(page.locator("#connect-btn")).to_have_text("Connect with YNAB login")
        for token_part in ("#ynab-token", "#token-btn", "#token-note", "#remember-row"):
            expect(page.locator(token_part)).to_have_count(0)
        expect(page.locator("#status-pill")).to_have_text("○ Not connected")
        self.assertEqual(self.console_errors, [])

    def test_connect_goes_to_the_ynab_login_page(self):
        page = self.page
        redirects = []

        def login(route):
            # The app's redirect to YNAB, not followed: nothing reaches the real YNAB
            # (page.route() doesn't see requests that come from a redirect)
            response = route.fetch(max_redirects=0)
            redirects.append(response.headers["location"])
            route.fulfill(body="Fake YNAB login page")

        page.route("**/oauth/login", login)
        page.click("#connect-btn")
        expect(page.locator("body")).to_have_text("Fake YNAB login page")
        self.assertEqual(len(redirects), 1)
        self.assertTrue(redirects[0].startswith("https://app.ynab.com/oauth/authorize?"))
        query = urllib.parse.parse_qs(urllib.parse.urlparse(redirects[0]).query)
        self.assertEqual(query["redirect_uri"], [f"{PUBLIC_URL}/oauth/callback"])
        self.assertEqual(query["response_type"], ["code"])


if __name__ == "__main__":
    unittest.main()

"""
Tests for web/auto_import.py and its page (/auto-import): conditional blueprint
registration, Google sign-in and invite list, single-use YNAB refresh token
rotation, password testing, Turn off and delete, Cloud Scheduler OIDC checks,
rate limits, privacy disclosures, and headless Chromium page flow.

Run from the project folder:  python -m unittest discover tests

Firestore is replaced with FakeStore (tests/fakes.py); Google OAuth / Gmail,
autoimport.runner, google.oauth2.id_token and YNAB OAuth are mocked. All data
here is made up.
"""

import base64
import copy
import dataclasses
import json
import os
import re
import time
import unittest
import urllib.error
import urllib.parse
from datetime import UTC, date, datetime, timedelta
from unittest import mock

import google.auth.exceptions
import ynab

from statement_etl import pipeline, sources
from statement_etl.autoimport import gmail, receipts, runner
from statement_etl.web import app as web
from statement_etl.web import auto_import, config, settings, token_store, ynab_oauth
from statement_etl.web import receipts as web_receipts
from statement_etl.web import state as web_state
from statement_etl.ynab_api import client
from tests.e2e import fake_ynab
from tests.e2e.fake_server import FakeServer
from tests.fakes import (
    ACCOUNT_ID,
    ENCRYPTION_KEY,
    PLAN_ID,
    FakeStore,
    fake_client,
    old_grab_payments,
    response,
    ynab_txn,
)
from tests.hosted import HOSTED_ENV, PUBLIC_URL, SECRETS, hosted_mode

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

REQUIRE_E2E = os.environ.get("REQUIRE_E2E") == "1"

PROJECT_ID = "test-project"
SCHEDULER_EMAIL = f"scheduler-invoker@{PROJECT_ID}.iam.gserviceaccount.com"
PUBSUB_EMAIL = f"pubsub-push@{PROJECT_ID}.iam.gserviceaccount.com"
GOOGLE_CLIENT_ID = "test-google-client-id.apps.googleusercontent.com"
GOOGLE_CLIENT_SECRET = "test-google-client-secret"

SUB = "100000000000000000001"
ALLOWED_EMAIL = "juan@example.test"
FAMILY_NAME = "Dela Cruz"
UNINVITED_EMAIL = "stranger@example.test"
GMAIL_REFRESH_TOKEN = "1//made-up-gmail-refresh-token"
OLD_YNAB_REFRESH = "made-up-old-ynab-refresh"
NEW_YNAB_REFRESH = "made-up-new-ynab-refresh"
NEW_YNAB_ACCESS = "made-up-new-ynab-access"
OTHER_ACCOUNT_ID = "33333333-3333-3333-3333-333333333333"

AUTO_IMPORT_SECRETS = {
    **SECRETS,
    "GOOGLE_CLIENT_SECRET": GOOGLE_CLIENT_SECRET,
    "ENCRYPTION_KEYS": ENCRYPTION_KEY,
    # Leading/trailing spaces and mixed case, read from APP_CONFIG (never deploy.yml)
    "ALLOWED_GOOGLE_EMAILS": "  Juan@Example.test , maria@example.test  ",
}
AUTO_IMPORT_ENV = {
    **HOSTED_ENV,
    "GOOGLE_CLIENT_ID": GOOGLE_CLIENT_ID,
    "GCP_PROJECT_ID": PROJECT_ID,
    "APP_CONFIG": json.dumps(AUTO_IMPORT_SECRETS),
}

AUTO_IMPORT_ROUTES = (
    ("GET", "/auto-import"),
    ("GET", "/auto-import/runs"),
    ("GET", "/google/login"),
    ("GET", "/google/callback"),
    ("POST", "/api/auto-import"),
    ("GET", "/settings"),
    ("POST", "/api/settings"),
    ("GET", "/receipts"),
    ("POST", "/api/receipts/senders"),
    ("GET", "/api/receipts/details"),
    ("GET", "/receipts/msg1"),
    ("POST", "/api/auto-import/test"),
    ("POST", "/api/auto-import/delete"),
    ("POST", "/api/auto-import/ynab-session"),
    ("POST", "/api/auto-import/runs/clear"),
    ("POST", "/tasks/poll-gmail"),
)

SECOND_SOURCE = dataclasses.replace(
    sources.SOURCES["gcash"],
    key="samplebank",
    name="SampleBank",
    email_query="from:statements@samplebank.example.test has:attachment filename:pdf",
    attachment_pattern=r"\.pdf$",
    password_inputs=("birth_date",),
    build_password=lambda inputs: inputs["birth_date"].replace("-", ""),
)

# A source without email_query: it works for manual upload but isn't on /auto-import
NO_EMAIL_SOURCE = dataclasses.replace(
    sources.SOURCES["gcash"], key="nomail", name="NoMailBank", email_query=None
)


def valid_settings_payload(
    *,
    account_id=ACCOUNT_ID,
    account_name="GCash Wallet",
    last_name="Dela Cruz",
    mobile_last4="1234",
):
    return {
        "plan_id": PLAN_ID,
        "plan_name": "Test Plan",
        "mappings": {
            "gcash": {
                "account_id": account_id,
                "account_name": account_name,
                "enabled": True,
            }
        },
        "password_inputs": {
            "gcash": {
                "last_name": last_name,
                "mobile_last4": mobile_last4,
            }
        },
    }


def gcash_and_gotyme_payload(*, gotyme_account_id=OTHER_ACCOUNT_ID):
    """Settings with GCash on ACCOUNT_ID and GoTyme on `gotyme_account_id`."""
    payload = valid_settings_payload()
    payload["mappings"]["gotyme"] = {
        "account_id": gotyme_account_id,
        "account_name": "GoTyme Everyday",
        "enabled": True,
    }
    payload["password_inputs"]["gotyme"] = {"birth_date": "1990-05-15"}
    return payload


# =============================================================================
# DISABLED MODES - live app starts unchanged when Google settings are absent
# =============================================================================


class DisabledRoutesTest(unittest.TestCase):
    """None of the auto-import routes exist unless HOSTED and GOOGLE_CLIENT_ID are both set."""

    def assert_auto_import_off(self, client):
        index = client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertNotIn(b"/auto-import", index.data)
        for method, path in AUTO_IMPORT_ROUTES:
            with self.subTest(method=method, path=path):
                response = client.open(path, method=method)
                self.assertEqual(response.status_code, 404)

    def test_off_in_local_mode(self):
        self.assertFalse(config.HOSTED)
        self.assert_auto_import_off(web.app.test_client())

    def test_off_in_local_mode_even_with_google_client_id(self):
        local_with_google = {
            "PUBLIC_URL": "",
            "GOOGLE_CLIENT_ID": GOOGLE_CLIENT_ID,
            "GOOGLE_CLIENT_SECRET": GOOGLE_CLIENT_SECRET,
            "ENCRYPTION_KEYS": ENCRYPTION_KEY,
        }
        with hosted_mode(local_with_google):
            self.assertFalse(config.HOSTED)
            self.assertFalse(web.AUTO_IMPORT)
            self.assert_auto_import_off(web.app.test_client())

    def test_off_in_hosted_mode_without_google_client_id(self):
        # Every merge to main deploys; GOOGLE_CLIENT_ID may still be empty then
        env = {**HOSTED_ENV, "GOOGLE_CLIENT_ID": ""}
        with hosted_mode(env):
            self.assertTrue(config.HOSTED)
            self.assertFalse(web.AUTO_IMPORT)
            self.assert_auto_import_off(web.app.test_client())

    def test_hosted_with_google_client_id_requires_secret_and_encryption_keys(self):
        bad_env = {
            **HOSTED_ENV,
            "GOOGLE_CLIENT_ID": GOOGLE_CLIENT_ID,
            "GOOGLE_CLIENT_SECRET": "",
            "ENCRYPTION_KEYS": "",
        }
        with self.assertRaises(SystemExit) as caught, hosted_mode(bad_env):
            pass
        message = str(caught.exception)
        self.assertIn("GOOGLE_CLIENT_SECRET", message)
        self.assertIn("ENCRYPTION_KEYS", message)
        self.assertNotIn(GOOGLE_CLIENT_ID, message)


# =============================================================================
# BASE TEST CASE - hosted mode with GOOGLE_CLIENT_ID and FakeStore
# =============================================================================


class AutoImportWebTest(unittest.TestCase):
    """Hosted mode with auto-import turned on and FakeStore in place of Firestore."""

    def setUp(self):
        self.patch_dict(web_state.STORE, {}, clear=True)
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("YNAB_CLIENT_", "GOOGLE_", "ALLOWED_GOOGLE_", "GCP_"))
        }
        # No Gemini key unless the test's hosted env has one; empty, so a .env
        # file can't add one
        clean_env["GEMINI_API_KEY"] = ""
        self.patch_dict(os.environ, clean_env, clear=True)
        self.enterContext(hosted_mode(AUTO_IMPORT_ENV))

        for name in ("available", "store_name", "load_token", "save_token", "delete_token"):
            self.patch(
                token_store,
                name,
                side_effect=AssertionError(f"hosted mode called token_store.{name}()"),
            )

        self.store = FakeStore()
        self.patch(auto_import, "store", new=self.store)
        self.patch(web_receipts, "store", new=self.store)
        self.client = web.app.test_client()

    def patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def patch_dict(self, target, values, **kwargs):
        patcher = mock.patch.dict(target, values, **kwargs)
        self.addCleanup(patcher.stop)
        patcher.start()

    def set_ynab_state(self, **fields):
        fields.setdefault("last_seen", time.time())
        with self.client.session_transaction() as sess:
            sess["sid"] = "test-sid"
        web_state.STORE["test-sid"] = fields
        return fields

    def ynab_state(self):
        with self.client.session_transaction() as sess:
            return web_state.STORE.get(sess.get("sid"), {})

    def connect_ynab_oauth(self, refresh_token=OLD_YNAB_REFRESH):
        return self.set_ynab_state(
            access_token="old-ynab-access",
            refresh_token=refresh_token,
            token_kind="oauth",
            expires_at=time.time() + 3600,
        )

    def sign_in_google(
        self,
        *,
        sub=SUB,
        email=ALLOWED_EMAIL,
        family_name=FAMILY_NAME,
        enabled=False,
        plan_id=PLAN_ID,
        ynab_refresh_token=OLD_YNAB_REFRESH,
        **extra_user_fields,
    ):
        """Signed in, with Gmail, YNAB and the plan set up; ynab_refresh_token=None: no YNAB."""
        if ynab_refresh_token:
            extra_user_fields["ynab_refresh_token"] = ynab_refresh_token
        self.store.save_user(
            sub,
            email=email,
            family_name=family_name,
            gmail_refresh_token=GMAIL_REFRESH_TOKEN,
            enabled=enabled,
            plan_id=plan_id,
            **{"plan_name": "Test Plan", **extra_user_fields},
        )
        with self.client.session_transaction() as sess:
            sess["google_sub"] = sub


# =============================================================================
# PAGE RENDERING, GENERIC SOURCE ROWS & STRICT CSP
# =============================================================================


class PageViewTest(AutoImportWebTest):
    def test_every_page_has_the_menu_with_its_own_entry_marked(self):
        entries = {
            "/": "Manual upload",
            "/auto-import": "Auto-import",
            "/receipts": "Auto-import",
            "/receipts/upload": "Manual upload",
            "/settings": "Connections and payment",
            "/transfer-rules": "Transfer rules",
            "/privacy": None,
            "/terms": None,
        }
        for signed_in in (False, True):
            if signed_in:
                self.sign_in_google()
            for path, entry in entries.items():
                with self.subTest(path, signed_in=signed_in):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertRegex(response.text, r'<a href="/"[^>]*>Statements</a>')
                    self.assertIn('href="/receipts"', response.text)
                    self.assertIn('href="/settings"', response.text)
                    marked = re.findall(r'aria-current="page"[^>]*>([^<]+)</a>', response.text)
                    self.assertEqual(marked, [entry] if entry else [])

    def test_other_pages_point_to_settings_until_set_up(self):
        def points_to_settings():
            pages = {"/auto-import": 'id="mapping-table"', "/receipts": 'id="grab-btn"'}
            shown = set()
            for path, content in pages.items():
                html = self.client.get(path).text
                self.assertNotEqual("Go to Settings" in html, content in html)
                shown.add("Go to Settings" in html)
            self.assertEqual(len(shown), 1)  # both alike
            return shown.pop()

        self.assertTrue(points_to_settings())  # signed out
        self.sign_in_google(ynab_refresh_token=None)
        self.assertTrue(points_to_settings())
        self.sign_in_google(plan_id="")
        self.assertTrue(points_to_settings())
        self.sign_in_google()
        self.assertFalse(points_to_settings())

    def test_main_page_links_to_auto_import_in_hosted_mode(self):
        page = self.client.get("/").data
        self.assertIn(b'id="auto-import-link"', page)
        self.assertIn(b'href="/auto-import"', page)

    def test_no_inline_scripts_or_styles_and_security_headers_present(self):
        self.sign_in_google(
            enabled=True,
            plan_id=PLAN_ID,
            plan_name="Test Plan",
            mappings={
                "gcash": {"account_id": ACCOUNT_ID, "account_name": "GCash", "enabled": True}
            },
        )
        self.store.write_run(
            SUB,
            "msg-1",
            "gcash",
            account_id=ACCOUNT_ID,
            status=runner.OK,
            created=4,
            skipped=1,
            message="",
            received_at=datetime(2026, 10, 30, 1, 2, tzinfo=UTC),
        )
        for path, expected_status in (
            ("/auto-import", 200),
            ("/auto-import?not_invited=1", 403),
            ("/settings", 200),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, expected_status)
                for header, value in web.SECURITY_HEADERS.items():
                    self.assertEqual(response.headers[header], value)
                script = "settings.js" if path == "/settings" else "auto_import.js"
                self.assertIn(f'<script src="/static/{script}">'.encode(), response.data)
                self.assertIn(b'<link rel="stylesheet" href="/static/app.css">', response.data)
                self.assertNotIn(b"<script>", response.data)
                self.assertNotIn(b"<style", response.data)
                self.assertNotIn(b"style=", response.data)
                self.assertIn(b'href="/privacy"', response.data)

        with self.client.get("/static/auto_import.js") as js_resp:
            self.assertEqual(js_resp.status_code, 200)

    def test_lists_only_sources_with_email_query_and_renders_generic_inputs(self):
        # A Source without email_query must not appear; any Source with one,
        # like the patched-in SampleBank, renders with no source special cases.
        self.patch_dict(sources.SOURCES, {"samplebank": SECOND_SOURCE, "nomail": NO_EMAIL_SOURCE})
        self.sign_in_google()
        html = self.client.get("/auto-import").data.decode()

        self.assertIn('data-source="gcash"', html)
        self.assertIn('data-source="gotyme"', html)
        self.assertIn('data-source="samplebank"', html)
        self.assertNotIn('data-source="nomail"', html)
        self.assertNotIn("NoMailBank", html)

        # Generic inputs from each Source.password_inputs, with family_name prefilled
        self.assertIn('data-input="last_name"', html)
        self.assertIn('value="Dela Cruz"', html)
        self.assertIn("from Google · edit", html)
        self.assertIn('data-input="mobile_last4"', html)
        self.assertIn('data-input="birth_date"', html)

    def test_gotyme_row_asks_for_the_date_of_birth_in_a_date_field(self):
        self.sign_in_google()
        html = self.client.get("/auto-import").data.decode()
        row = html.split('<tr data-wallet="gotyme"', 1)[1].split("</tr>", 1)[0]

        self.assertRegex(row, r'type="date"\s+data-input="birth_date"\s+aria-label="Date of birth"')
        self.assertIn('autocomplete="bday"', row)
        self.assertIn("Asked once. GoTyme PDF password: date of birth as MMDDYYYY.", row)
        self.assertNotIn('data-input="last_name"', row)  # GCash's inputs stay on GCash's row

    def test_maya_rows_ask_for_their_password_inputs(self):
        self.sign_in_google(given_name="Juan")
        html = self.client.get("/auto-import").data.decode()

        def row(wallet):
            return html.split(f'<tr data-wallet="{wallet}"', 1)[1].split("</tr>", 1)[0]

        wallet = row("maya")
        self.assertRegex(wallet, r'data-input="first_name"[^>]*value="Juan"')
        self.assertRegex(wallet, r'data-input="last_name"[^>]*value="Dela Cruz"')
        self.assertIn('data-input="mobile_last5"', wallet)
        self.assertIn('maxlength="5"', wallet)
        card = row("maya_credit_card")
        self.assertIn('data-input="birth_date"', card)
        self.assertIn('data-input="mobile_last6"', card)
        self.assertIn("date of birth as DDMmmYYYY + last 6 of mobile", card)
        self.assertIn("date of birth as YYYYMMDD", row("bpi_credit_card"))

    def test_edit_shows_the_saved_password_inputs(self):
        # "Edit mappings" must not lose what was saved: each field shows the
        # saved value, ahead of the last name from Google
        mapping = {"account_id": ACCOUNT_ID, "account_name": "GCash", "enabled": True}
        self.sign_in_google(
            enabled=True,
            plan_id=PLAN_ID,
            mappings={"gcash": mapping, "gotyme": {**mapping, "account_id": "acct-2"}},
            password_inputs={
                "gcash": {"last_name": "Santos", "mobile_last4": "1234"},
                "gotyme": {"birth_date": "1990-05-15"},
            },
        )
        html = self.client.get("/auto-import").data.decode()

        def row(wallet):
            return html.split(f'<tr data-wallet="{wallet}"', 1)[1].split("</tr>", 1)[0]

        gcash = row("gcash")
        self.assertRegex(gcash, r'data-input="last_name"[^>]*value="Santos"')
        self.assertRegex(gcash, r'data-input="mobile_last4"[^>]*value="1234"')
        self.assertNotIn("from Google · edit", gcash)
        # "+ Add another GCash account" starts from Google's last name, not this account's
        self.assertRegex(gcash, r'data-input="last_name"[^>]*data-prefill="Dela Cruz"')
        self.assertRegex(row("gotyme"), r'data-input="birth_date"[^>]*value="1990-05-15"')

    def test_active_view_shows_newest_20_runs_and_status_badges(self):
        self.sign_in_google(
            enabled=True,
            plan_id=PLAN_ID,
            plan_name="My Budget",
            last_checked=datetime(2026, 10, 31, 1, 15, tzinfo=UTC),
            mappings={
                "gcash": {
                    "account_id": ACCOUNT_ID,
                    "account_name": "GCash Wallet",
                    "enabled": True,
                }
            },
        )
        # Write 22 runs; only the newest 20 appear on the page
        for i in range(22):
            status = runner.OK if i != 21 else runner.BALANCE_MISMATCH
            self.store.write_run(
                SUB,
                f"msg-{i:02d}",
                "gcash",
                account_id=ACCOUNT_ID,
                status=status,
                created=i,
                skipped=1,
                message="Balance note" if status == runner.BALANCE_MISMATCH else "",
                received_at=datetime(2026, 10, 30, 1, 2, tzinfo=UTC),
            )
            # Distinct ran_at timestamps so ordering is deterministic
            self.store.runs[SUB][f"msg-{i:02d}:gcash"]["ran_at"] = datetime(
                2026, 10, 30, 1, i, tzinfo=UTC
            )

        html = self.client.get("/auto-import").data.decode()
        self.assertIn('id="auto-on-view">', html)
        self.assertIn('id="auto-setup-view" class="hidden">', html)
        self.assertIn("Oct 31, 09:15 AM PHT", html)
        self.assertIn("My Budget ✓", html)
        self.assertRegex(html, r"<td>GCash</td>\s*<td>GCash Wallet</td>")
        self.assertIn("⚠ Balance", html)
        self.assertIn("21 created · 1 skipped · Balance note", html)
        self.assertIn("✓ Imported", html)
        self.assertIn(">20 created · 1 skipped<", html)
        self.assertIn(">2 created · 1 skipped<", html)
        self.assertNotIn(">1 created · 1 skipped<", html)  # oldest two dropped at limit=20
        self.assertNotIn(">0 created · 1 skipped<", html)

    def test_a_run_shows_its_transfers(self):
        run = {"source": "gcash", "status": "ok", "created": 20, "skipped": 1, "transfers": 3}
        self.assertEqual(
            auto_import.format_run(run, {})["result"], "20 created · 1 skipped · 3 transfers"
        )

    def test_a_run_shows_only_when_gemini_failed(self):
        run = {"source": "gcash", "status": "ok", "created": 286, "skipped": 0, "categorized": 240}
        self.assertEqual(auto_import.format_run(run, {})["result"], "286 created · 0 skipped")
        failed = {**run, "categorized": None, "categorize_error": "Gemini ran out of time."}
        self.assertEqual(
            auto_import.format_run(failed, {})["result"],
            "286 created · 0 skipped · Not categorized: Gemini ran out of time.",
        )

    def test_a_run_keeps_the_account_it_imported_into(self):
        mappings = {"gcash": {"account_id": ACCOUNT_ID, "account_name": "GCash1", "enabled": True}}
        # Imported into Sample6; the mapping has pointed at GCash1 since
        run = {"source": "gcash", "account_id": "old-id", "account_name": "Sample6", "status": "ok"}
        shown = auto_import.format_run(run, mappings)
        self.assertEqual((shown["wallet"], shown["account"]), ("GCash", "Sample6"))

        # A run saved before runs kept their account name shows today's mapping
        older = {"source": "gcash", "account_id": "old-id", "status": "ok"}
        self.assertEqual(auto_import.format_run(older, mappings)["account"], "GCash1")
        self.assertEqual(auto_import.format_run(older, {})["account"], "old-id")

    def test_ynab_oauth_next_returns_to_auto_import_and_blocks_open_redirects(self):
        login = self.client.get("/oauth/login?next=/auto-import")
        self.assertEqual(login.status_code, 302)
        with self.client.session_transaction() as sess:
            state = sess["oauth_state"]
            self.assertEqual(sess["oauth_next"], "/auto-import")
        tokens = {"access_token": "tok", "refresh_token": "rt", "expires_in": 7200}
        with mock.patch.object(ynab_oauth, "exchange_token", return_value=tokens):
            cb = self.client.get(f"/oauth/callback?code=c1&state={state}")
        self.assertEqual(cb.headers["Location"], "/auto-import")

        # An external URL in ?next=... falls back to "/"
        self.client.get("/oauth/login?next=https://evil.example.test")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["oauth_next"], "/")


# =============================================================================
# GOOGLE SIGN-IN & INVITE LIST
# =============================================================================


class GoogleSignInTest(AutoImportWebTest):
    def callback(self, query, expected_state="google-state-1"):
        with self.client.session_transaction() as sess:
            sess.pop("google_oauth_state", None)
            if expected_state is not None:
                sess["google_oauth_state"] = expected_state
        return self.client.get("/google/callback?" + urllib.parse.urlencode(query))

    def test_login_redirects_to_google_consent_with_offline_prompt(self):
        response = self.client.get("/google/login")
        self.assertEqual(response.status_code, 302)
        parsed = urllib.parse.urlparse(response.headers["Location"])
        self.assertEqual(
            f"{parsed.scheme}://{parsed.netloc}{parsed.path}", gmail.GOOGLE_AUTHORIZE_URL
        )
        query = urllib.parse.parse_qs(parsed.query)
        with self.client.session_transaction() as sess:
            saved_state = sess["google_oauth_state"]
        self.assertEqual(query["client_id"], [GOOGLE_CLIENT_ID])
        self.assertEqual(query["redirect_uri"], [f"{PUBLIC_URL}/google/callback"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["prompt"], ["consent"])
        self.assertEqual(query["state"], [saved_state])
        self.assertIn("https://www.googleapis.com/auth/gmail.readonly", query["scope"][0])

    def test_callback_checks_error_and_state(self):
        err_resp = self.callback({"error": "access_denied"})
        self.assertEqual(err_resp.headers["Location"], "/settings?google_error=access_denied")

        for query, saved_state in (
            ({"code": "c", "state": "wrong"}, "google-state-1"),
            ({"code": "c"}, "google-state-1"),
            ({"code": "c", "state": "google-state-1"}, None),
        ):
            with (
                self.subTest(query=query, saved_state=saved_state),
                mock.patch.object(gmail, "exchange_code") as exchange,
            ):
                response = self.callback(query, saved_state)
                self.assertEqual(
                    response.headers["Location"], "/settings?google_error=state_mismatch"
                )
                exchange.assert_not_called()

    def test_callback_handles_exchange_failure(self):
        with mock.patch.object(gmail, "exchange_code", side_effect=gmail.GmailError("bad code")):
            response = self.callback({"code": "c", "state": "google-state-1"})
        self.assertEqual(
            response.headers["Location"], "/settings?google_error=token_exchange_failed"
        )
        self.assertEqual(self.store.users, {})

    def test_callback_rejects_missing_refresh_token_with_clear_message(self):
        tokens = {"access_token": "ga", "id_token": "id-tok"}  # no refresh_token
        claims = {
            "sub": SUB,
            "email": ALLOWED_EMAIL,
            "email_verified": True,
            "family_name": FAMILY_NAME,
        }
        with (
            mock.patch.object(gmail, "exchange_code", return_value=tokens),
            mock.patch.object(gmail, "decode_id_token", return_value=claims),
        ):
            response = self.callback({"code": "c", "state": "google-state-1"})
        self.assertEqual(
            response.headers["Location"], "/settings?google_error=missing_refresh_token"
        )
        self.assertEqual(self.store.users, {})
        with self.client.session_transaction() as sess:
            self.assertNotIn("google_sub", sess)

        page = self.client.get(response.headers["Location"]).data.decode()
        self.assertIn("did not return a refresh token", page)
        self.assertIn("Third-party access", page)

    def test_unverified_email_is_rejected_before_the_invite_list(self):
        tokens = {
            "access_token": "ga",
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "id_token": "id-tok",
        }
        base = {"sub": SUB, "email": ALLOWED_EMAIL, "family_name": FAMILY_NAME}
        for verified in ({"email_verified": False}, {"email_verified": "true"}, {}):
            with (
                self.subTest(verified=verified),
                mock.patch.object(gmail, "exchange_code", return_value=tokens),
                mock.patch.object(gmail, "decode_id_token", return_value={**base, **verified}),
            ):
                response = self.callback({"code": "c", "state": "google-state-1"})
                self.assertEqual(
                    response.headers["Location"], "/settings?google_error=email_not_verified"
                )
                self.assertEqual(self.store.users, {})
                with self.client.session_transaction() as sess:
                    self.assertNotIn("google_sub", sess)

        page = self.client.get(response.headers["Location"]).data.decode()
        self.assertIn("hasn&#39;t verified this account&#39;s email address", page)

    def test_non_allowlisted_email_shows_friendly_page_and_stores_nothing(self):
        tokens = {
            "access_token": "ga",
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "id_token": "id-tok",
        }
        claims = {
            "sub": SUB,
            "email": UNINVITED_EMAIL,
            "email_verified": True,
            "family_name": "Visitor",
        }
        with (
            mock.patch.object(gmail, "exchange_code", return_value=tokens),
            mock.patch.object(gmail, "decode_id_token", return_value=claims),
        ):
            response = self.callback({"code": "c", "state": "google-state-1"})

        self.assertEqual(response.headers["Location"], "/auto-import?not_invited=1")
        self.assertEqual(self.store.users, {})
        with self.client.session_transaction() as sess:
            self.assertNotIn("google_sub", sess)

        friendly = self.client.get(response.headers["Location"])
        self.assertEqual(friendly.status_code, 403)
        friendly_text = " ".join(friendly.data.decode().split())
        self.assertIn("Invite only", friendly_text)
        self.assertIn("Ask the owner for an invite", friendly_text)

        # Cannot turn auto-import on via the API either
        self.connect_ynab_oauth()
        save_resp = self.client.post("/api/auto-import", json=valid_settings_payload())
        self.assertEqual(save_resp.status_code, 401)
        self.assertEqual(self.store.users, {})

    def test_allowlisted_email_matches_case_insensitively_after_trimming(self):
        tokens = {
            "access_token": "ga",
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "id_token": "id-tok",
        }
        claims = {
            "sub": SUB,
            "email": "  JUAN@EXAMPLE.TEST  ",
            "email_verified": True,
            "family_name": f"  {FAMILY_NAME}  ",
            "given_name": " Juan ",
        }
        with (
            mock.patch.object(gmail, "exchange_code", return_value=tokens),
            mock.patch.object(gmail, "decode_id_token", return_value=claims),
        ):
            response = self.callback({"code": "c", "state": "google-state-1"})

        self.assertEqual(response.headers["Location"], "/settings")
        with self.client.session_transaction() as sess:
            self.assertEqual(sess["google_sub"], SUB)
            self.assertNotIn("google_oauth_state", sess)

        saved = self.store.get_user(SUB)
        self.assertIsNotNone(saved)
        self.assertFalse(saved["enabled"])
        self.assertEqual(saved["email"], "JUAN@EXAMPLE.TEST")
        self.assertEqual(saved["family_name"], FAMILY_NAME)
        self.assertEqual(saved["given_name"], "Juan")  # for Maya's first-name input
        self.assertNotEqual(saved["gmail_refresh_token"], GMAIL_REFRESH_TOKEN)
        self.assertEqual(self.store.decrypt(saved["gmail_refresh_token"]), GMAIL_REFRESH_TOKEN)


# =============================================================================
# SAVING SETTINGS & SINGLE-USE YNAB REFRESH TOKEN ROTATION
# =============================================================================


class SaveSettingsTest(AutoImportWebTest):
    def post(self, payload):
        return self.client.post("/api/auto-import", json=payload)

    def test_requires_google_and_ynab_and_invite_list(self):
        self.assertEqual(self.post(valid_settings_payload()).status_code, 401)

        # Signed in earlier, then removed from ALLOWED_GOOGLE_EMAILS
        self.sign_in_google(email="removed@example.test")
        self.connect_ynab_oauth()
        self.assertEqual(self.post(valid_settings_payload()).status_code, 403)

        # Invited Google user, but YNAB not connected
        self.store.users.clear()
        self.sign_in_google(email=ALLOWED_EMAIL, ynab_refresh_token=None)
        web_state.STORE.clear()
        no_ynab = self.post(valid_settings_payload())
        self.assertEqual(no_ynab.status_code, 401)
        self.assertTrue(no_ynab.get_json()["reconnect"])

    def test_rejects_two_enabled_sources_mapped_to_same_account(self):
        self.sign_in_google()
        self.connect_ynab_oauth()

        with mock.patch.object(ynab_oauth, "refresh") as refresh:
            response = self.post(gcash_and_gotyme_payload(gotyme_account_id=ACCOUNT_ID))
        self.assertEqual(response.status_code, 400)
        self.assertIn("same YNAB account", response.get_json()["error"])
        refresh.assert_not_called()  # validated before rotating the YNAB token

    def test_saves_gcash_and_gotyme_to_their_own_accounts(self):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}

        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
            response = self.post(gcash_and_gotyme_payload())

        self.assertEqual(response.status_code, 200)
        saved = self.store.get_user(SUB)
        accounts = {key: m["account_id"] for key, m in saved["mappings"].items()}
        self.assertEqual(
            accounts,
            {
                "gcash": ACCOUNT_ID,
                "gotyme": OTHER_ACCOUNT_ID,
                "gotyme_goalsave": "",
                "bpi_credit_card": "",
                "maya": "",
                "maya_credit_card": "",
            },
        )
        self.assertEqual(
            json.loads(self.store.decrypt(saved["password_inputs"]["gotyme"])),
            {"birth_date": "1990-05-15"},
        )

    def test_categorize_is_off_without_a_gemini_key(self):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
            self.client.post(
                "/api/settings",
                json={"plan_id": PLAN_ID, "payment_methods": {}, "categorize": True},
            )
        self.assertFalse(self.store.get_user(SUB)["categorize"])
        self.assertNotIn('id="categorize"', self.client.get("/settings").get_data(as_text=True))

    def test_rejects_a_date_of_birth_that_is_not_a_date(self):
        self.sign_in_google()
        self.connect_ynab_oauth()

        for bad_date in ("05151990", "1990-02-30", ""):  # MMDDYYYY typed in; no Feb 30; blank
            payload = gcash_and_gotyme_payload()
            payload["password_inputs"]["gotyme"] = {"birth_date": bad_date}
            with self.subTest(birth_date=bad_date):
                response = self.post(payload)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("mappings", self.store.users[SUB])  # nothing saved

    def test_rejects_missing_or_invalid_password_inputs(self):
        self.sign_in_google()
        self.connect_ynab_oauth()

        for bad_inputs in (
            {"last_name": "Dela Cruz"},  # missing mobile_last4
            {"last_name": "   ", "mobile_last4": "1234"},  # blank last_name
            {"last_name": "Dela Cruz", "mobile_last4": "12ab"},  # fails gcash.build_password
            None,
        ):
            payload = valid_settings_payload()
            payload["password_inputs"]["gcash"] = bad_inputs
            with self.subTest(bad_inputs=bad_inputs):
                response = self.post(payload)
                self.assertEqual(response.status_code, 400)

    def test_checks_the_maya_mobile_digits(self):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
        cases = {
            "maya": (
                {"first_name": "Juan", "last_name": "Dela Cruz", "mobile_last5": "1234"},
                {"first_name": "Juan", "last_name": "Dela Cruz", "mobile_last5": "12345"},
                "Last 5 of mobile must be 5 digits.",
            ),
            "maya_credit_card": (
                {"birth_date": "2000-01-01", "mobile_last6": "12345"},
                {"birth_date": "2000-01-01", "mobile_last6": "123456"},
                "Last 6 of mobile must be 6 digits.",
            ),
        }
        for key, (bad_inputs, good_inputs, error) in cases.items():
            payload = valid_settings_payload()
            payload["mappings"][key] = {
                "account_id": OTHER_ACCOUNT_ID,
                "account_name": "Maya",
                "enabled": True,
            }
            with self.subTest(key):
                payload["password_inputs"][key] = bad_inputs
                response = self.post(payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.get_json()["error"])
                payload["password_inputs"][key] = good_inputs
                with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
                    self.assertEqual(self.post(payload).status_code, 200)

    def test_rejects_unknown_or_unsupported_source_key(self):
        self.sign_in_google()
        self.connect_ynab_oauth()

        self.patch_dict(sources.SOURCES, {"nomail": NO_EMAIL_SOURCE})
        for bad_key in ("unknown_wallet", "nomail"):  # nomail has no email_query
            payload = {
                "plan_id": PLAN_ID,
                "plan_name": "Test Plan",
                "mappings": {
                    bad_key: {"account_id": ACCOUNT_ID, "account_name": "Acct", "enabled": True}
                },
                "password_inputs": {bad_key: {}},
            }
            with self.subTest(bad_key=bad_key):
                response = self.post(payload)
                self.assertEqual(response.status_code, 400)

    def test_rotates_single_use_ynab_refresh_token_and_drops_it_from_session(self):
        self.sign_in_google()
        self.connect_ynab_oauth(refresh_token=OLD_YNAB_REFRESH)
        rotated = {
            "access_token": NEW_YNAB_ACCESS,
            "refresh_token": NEW_YNAB_REFRESH,
            "expires_in": 7200,
        }

        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated) as refresh:
            response = self.post(valid_settings_payload())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"enabled": True})

        # 1. Refreshed once using the session's old refresh token
        refresh.assert_called_once_with(OLD_YNAB_REFRESH)

        # 2. Stored the NEW refresh token encrypted in Firestore (never double-encrypted)
        saved = self.store.get_user(SUB)
        self.assertTrue(saved["enabled"])
        self.assertIsInstance(saved["last_checked"], datetime)
        self.assertNotEqual(saved["ynab_refresh_token"], NEW_YNAB_REFRESH)
        self.assertEqual(self.store.decrypt(saved["ynab_refresh_token"]), NEW_YNAB_REFRESH)
        self.assertEqual(self.store.decrypt(saved["gmail_refresh_token"]), GMAIL_REFRESH_TOKEN)
        self.assertEqual(
            json.loads(self.store.decrypt(saved["password_inputs"]["gcash"])),
            {"last_name": "Dela Cruz", "mobile_last4": "1234"},
        )

        # 3. Browser session keeps only the new short-lived access token; refresh_token is gone
        session_ynab = self.ynab_state()
        self.assertEqual(session_ynab["access_token"], NEW_YNAB_ACCESS)
        self.assertNotIn("refresh_token", session_ynab)

        # Editing mappings in the same session reuses the stored YNAB refresh token
        # without re-encrypting secrets or overwriting last_checked
        first_checked = saved["last_checked"]
        updated = valid_settings_payload(account_id=OTHER_ACCOUNT_ID, account_name="Other Wallet")
        with mock.patch.object(ynab_oauth, "refresh") as second_refresh:
            edit_resp = self.post(updated)
        self.assertEqual(edit_resp.status_code, 200)
        second_refresh.assert_not_called()

        after_edit = self.store.get_user(SUB)
        self.assertEqual(after_edit["last_checked"], first_checked)
        self.assertEqual(after_edit["mappings"]["gcash"]["account_id"], OTHER_ACCOUNT_ID)
        self.assertEqual(self.store.decrypt(after_edit["ynab_refresh_token"]), NEW_YNAB_REFRESH)
        self.assertEqual(self.store.decrypt(after_edit["gmail_refresh_token"]), GMAIL_REFRESH_TOKEN)

    def test_saving_starts_gmail_push_for_the_user(self):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}

        with (
            mock.patch.object(ynab_oauth, "refresh", return_value=rotated),
            mock.patch.object(runner, "start_watch") as start_watch,
        ):
            response = self.post(valid_settings_payload())

        self.assertEqual(response.status_code, 200)
        start_watch.assert_called_once()
        user = start_watch.call_args.args[0]
        self.assertEqual(user["sub"], SUB)
        self.assertEqual(self.store.decrypt(user["gmail_refresh_token"]), GMAIL_REFRESH_TOKEN)

    def test_failed_ynab_refresh_returns_401_and_clears_session_ynab(self):
        self.sign_in_google()
        self.connect_ynab_oauth()
        with mock.patch.object(
            ynab_oauth, "refresh", side_effect=urllib.error.URLError("ynab unreachable")
        ):
            response = self.post(valid_settings_payload())
        self.assertEqual(response.status_code, 401)
        self.assertTrue(response.get_json()["reconnect"])
        self.assertNotIn("access_token", self.ynab_state())
        self.assertNotIn("refresh_token", self.ynab_state())
        self.assertFalse(self.store.get_user(SUB)["enabled"])


# =============================================================================
# PROGRESS - the import running now, at the top of Recent imports
# =============================================================================


def two_gcash_payload(first7="0917123", second7="0918765", second_account=OTHER_ACCOUNT_ID):
    """Settings with two GCash accounts, told apart by their mobile numbers' first 7 digits."""
    payload = valid_settings_payload()
    payload["mappings"]["gcash"]["source"] = "gcash"
    payload["mappings"]["gcash-2"] = {
        "source": "gcash",
        "account_id": second_account,
        "account_name": "GCash2",
        "enabled": True,
    }
    payload["password_inputs"]["gcash"]["mobile_first7"] = first7
    payload["password_inputs"]["gcash-2"] = {
        "last_name": "Dela Cruz",
        "mobile_last4": "5678",
        "mobile_first7": second7,
    }
    return payload


class SeveralWalletsTest(AutoImportWebTest):
    def save(self, payload):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
            return self.client.post("/api/auto-import", json=payload)

    def test_saves_two_gcash_accounts(self):
        self.assertEqual(self.save(two_gcash_payload()).status_code, 200)
        saved = self.store.get_user(SUB)
        self.assertEqual(
            {wallet: (m["source"], m["account_id"]) for wallet, m in saved["mappings"].items()},
            {
                "gcash": ("gcash", ACCOUNT_ID),
                "gcash-2": ("gcash", OTHER_ACCOUNT_ID),
                "gotyme": ("gotyme", ""),
                "gotyme_goalsave": ("gotyme_goalsave", ""),
                "bpi_credit_card": ("bpi_credit_card", ""),
                "maya": ("maya", ""),
                "maya_credit_card": ("maya_credit_card", ""),
            },
        )
        inputs = json.loads(self.store.decrypt(saved["password_inputs"]["gcash-2"]))
        self.assertEqual(inputs["mobile_first7"], "0918765")  # encrypted with the password inputs

        html = self.client.get("/auto-import").get_data(as_text=True)
        self.assertIn('<tr data-wallet="gcash-2" data-source="gcash"', html)
        self.assertIn('value="0918765"', html)
        self.assertIn("+ Add another GCash account", html)
        self.assertNotIn("+ Add another GoTyme account", html)  # GoTyme has no account_input
        self.assertRegex(html, r"<td>GCash · 0918765</td>\s*<td><strong>GCash2</strong></td>")

    def test_rejects_unclear_accounts(self):
        cases = [
            (two_gcash_payload(first7=""), "enter the first 7 digits of mobile for each"),
            (two_gcash_payload(second7="0917123"), "same first 7 digits of mobile"),
            (two_gcash_payload(second7="12345"), "must look like 0917123"),
            (two_gcash_payload(second_account=ACCOUNT_ID), "cannot use the same YNAB account"),
        ]
        for payload, error in cases:
            with self.subTest(error):
                response = self.save(payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.get_json()["error"])

    def test_one_account_needs_no_digits(self):
        self.assertEqual(self.save(valid_settings_payload()).status_code, 200)
        saved = self.store.get_user(SUB)
        self.assertEqual(saved["mappings"]["gcash"]["source"], "gcash")
        inputs = json.loads(self.store.decrypt(saved["password_inputs"]["gcash"]))
        self.assertNotIn("mobile_first7", inputs)

    def test_only_sources_with_an_account_input_can_have_several(self):
        payload = valid_settings_payload()
        payload["mappings"]["gotyme-2"] = {"source": "gotyme", "enabled": False}
        response = self.save(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Only one GoTyme account can be mapped.")

    def test_a_wallet_id_must_match_its_source(self):
        payload = valid_settings_payload()
        payload["mappings"]["gotyme-2"] = {"source": "gcash", "enabled": False}
        self.assertEqual(self.save(payload).get_json()["error"], "Invalid wallet 'gotyme-2'.")

    def test_a_run_for_an_account_not_on_the_page(self):
        run = {
            "source": "gcash",
            "status": runner.NO_WALLET,
            "wallet_name": "GCash · 0999000",
            "message": "This statement is for 0999000****.",
        }
        shown = auto_import.format_run(run, {})
        self.assertEqual(
            (shown["wallet"], shown["account"], shown["badge_text"], shown["result"]),
            ("GCash · 0999000", "—", "⚠ No account", "This statement is for 0999000****."),
        )


GOALSAVE_ACCOUNT_ID = "44444444-4444-4444-4444-444444444444"


def goalsave_payload(first5="22222", second5="11111", second_enabled=True):
    """Settings with two GoalSave accounts: the date of birth on the first row only."""
    payload = valid_settings_payload()
    payload["mappings"]["gotyme_goalsave"] = {
        "source": "gotyme_goalsave",
        "account_id": OTHER_ACCOUNT_ID,
        "account_name": "GoalSave Emergency",
        "enabled": True,
    }
    payload["mappings"]["gotyme_goalsave-2"] = {
        "source": "gotyme_goalsave",
        "account_id": GOALSAVE_ACCOUNT_ID if second_enabled else "",
        "account_name": "GoalSave Travel" if second_enabled else "",
        "enabled": second_enabled,
    }
    payload["password_inputs"]["gotyme_goalsave"] = {
        "birth_date": "1990-05-15",
        "goalsave_last5": first5,
    }
    payload["password_inputs"]["gotyme_goalsave-2"] = {"goalsave_last5": second5}
    return payload


class SettingsTest(AutoImportWebTest):
    """GET /settings and POST /api/settings: the plan, payment methods and Gemini."""

    def save(self, payload):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
            return self.client.post("/api/settings", json=payload)

    def payload(self, payment_methods, **fields):
        return {
            "plan_id": PLAN_ID,
            "plan_name": "Test Plan",
            "payment_methods": payment_methods,
            **fields,
        }

    def row(self, account_id=OTHER_ACCOUNT_ID, **extra):
        return {"enabled": True, "account_id": account_id, "account_name": "Wallet", **extra}

    def test_saves_grab_payments_encrypted(self):
        grab = {
            "gcash": self.row(),
            "grabpay": {"enabled": False},
            "cards": [self.row(last4="1234")],
        }
        self.assertEqual(self.save(self.payload(grab)).status_code, 200)

        saved = self.store.get_user(SUB)
        self.assertNotIn(OTHER_ACCOUNT_ID, saved["payment_methods"])  # not plain text
        self.assertEqual(
            receipts.payment_methods(saved),
            {
                "gcash": {
                    "account_id": OTHER_ACCOUNT_ID,
                    "account_name": "Wallet",
                    "enabled": True,
                },
                "grabpay": {"account_id": "", "account_name": "", "enabled": False},
                "card:1234": {
                    "account_id": OTHER_ACCOUNT_ID,
                    "account_name": "Wallet",
                    "enabled": True,
                },
            },
        )

    def test_saving_leaves_grab_as_it_was(self):
        # someone new hasn't turned it on; the switch is on /receipts
        self.assertEqual(self.save(self.payload({"gcash": self.row()})).status_code, 200)
        self.assertEqual(self.store.get_user(SUB)["receipt_senders"], {"grab": False})
        self.assertIn("turn them on in Receipts", self.client.get("/settings?saved=1").text)

        self.store.save_user(SUB, receipt_senders={"grab": True})
        self.assertEqual(
            self.client.post("/api/settings", json=self.payload({"gcash": self.row()})).status_code,
            200,
        )
        self.assertEqual(self.store.get_user(SUB)["receipt_senders"], {"grab": True})
        self.assertNotIn("turn them on in Receipts", self.client.get("/settings?saved=1").text)

    def test_a_grab_setup_from_before_payment_methods(self):
        # shown on the page as it was, and one copy left after a save
        gcash = {"account_id": OTHER_ACCOUNT_ID, "account_name": "Wallet", "enabled": True}
        self.sign_in_google()
        self.store.users[SUB].update(old_grab_payments({"gcash": gcash}))

        with mock.patch.object(settings, "render_template", return_value="") as render:
            self.client.get("/settings")
        shown = render.call_args.kwargs["payment_methods"]
        self.assertEqual(shown["gcash"], gcash)

        self.assertEqual(self.save(self.payload(shown)).status_code, 200)
        saved = self.store.get_user(SUB)
        self.assertNotIn("grab_payments", saved)
        self.assertEqual(receipts.payment_methods(saved)["gcash"], gcash)
        self.assertEqual(saved["receipt_senders"], {"grab": True})

    def test_page_shows_grab_rows(self):
        self.sign_in_google()

        html = self.client.get("/settings").data.decode()

        self.assertIn("Payment methods", html)
        for payment, label in (("gcash", "GCash"), ("grabpay", "GrabPay Wallet")):
            self.assertRegex(html, rf'<tr[^>]*data-payment="{payment}"')
            self.assertIn(f'aria-label="YNAB account for {label}"', html)
        self.assertIn("+ Add a card", html)
        self.assertNotIn('data-payment="card"', html.split("<template")[0])  # none saved

    def test_page_shows_saved_grab_card(self):
        row = {"enabled": True, "account_id": OTHER_ACCOUNT_ID, "account_name": "BPI Visa"}
        self.sign_in_google()
        self.connect_ynab_oauth()
        payload = self.payload({"gcash": self.row(), "cards": [{"last4": "1234", **row}]})
        self.assertEqual(self.save(payload).status_code, 200)

        html = self.client.get("/settings").data.decode()

        self.assertRegex(html, r'<tr[^>]*data-payment="card"')
        self.assertIn('value="1234"', html)
        self.assertIn(f'<option value="{OTHER_ACCOUNT_ID}" selected>BPI Visa</option>', html)

    def test_qr_ph_accounts_are_saved_shown_and_removed(self):
        # the same digits as a card: a different payment method
        methods = {"cards": [self.row(last4="1234")], "qrph": [self.row(last4="1234")]}
        self.assertEqual(self.save(self.payload(methods)).status_code, 200)
        saved = receipts.payment_methods(self.store.get_user(SUB))
        self.assertEqual(set(saved), {"card:1234", "qrph:1234"})
        self.assertEqual(saved["qrph:1234"]["account_id"], OTHER_ACCOUNT_ID)

        shown = self.client.get("/settings").text.split("<template")[0]
        self.assertRegex(shown, r'<tr[^>]*data-payment="qrph"')
        self.assertIn('aria-label="YNAB account for QR Ph account ending 1234"', shown)
        self.assertIn('aria-label="YNAB account for Card ending 1234"', shown)

        self.assertEqual(self.save(self.payload({"cards": methods["cards"]})).status_code, 200)
        self.assertEqual(
            set(receipts.payment_methods(self.store.get_user(SUB))),
            {"card:1234"},
        )

    def test_wrong_qr_ph_accounts_are_refused(self):
        too_many = [self.row(last4=f"100{n}") for n in range(settings.MAX_QRPH + 1)]
        for qrph, error in (
            ([self.row(last4="123")], "QR Ph account last 4 must be 4 digits."),
            ([self.row(last4="09170001234")], "QR Ph account last 4 must be 4 digits."),
            (
                [self.row(last4="1234")] * 2,
                "Two QR Ph accounts have the same last 4 digits (1234).",
            ),
            (too_many, "At most 5 QR Ph accounts."),
            ("1234", "Invalid QR Ph accounts."),
            (
                [self.row(last4="1234", account_id="")],
                "Choose a YNAB account for payments with QR Ph account ending 1234.",
            ),
        ):
            with self.subTest(error):
                response = self.save(self.payload({"qrph": qrph}))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.get_json()["error"], error)

    def test_page_context_returns_saved_rows_in_the_post_shape(self):
        grab = {"gcash": self.row(), "cards": [self.row(last4="1234")]}
        self.assertEqual(self.save(self.payload(grab)).status_code, 200)
        with mock.patch.object(settings, "render_template", return_value="") as render:
            self.client.get("/settings")
        shown = render.call_args.kwargs["payment_methods"]
        self.assertEqual(shown["gcash"], self.row())
        self.assertEqual(shown["grabpay"], {"enabled": False, "account_id": "", "account_name": ""})
        self.assertEqual(shown["cards"], [self.row(last4="1234")])

    def test_grab_may_share_the_gcash_account(self):
        grab = {"gcash": self.row(account_id=ACCOUNT_ID), "grabpay": self.row(ACCOUNT_ID)}
        self.assertEqual(self.save(self.payload(grab)).status_code, 200)

    def test_grab_card_needs_four_digits(self):
        for last4 in ("123", "12345", "abcd", ""):
            grab = {"cards": [self.row(last4=last4)]}
            response = self.save(self.payload(grab))
            self.assertEqual(response.status_code, 400, last4)
            self.assertEqual(response.get_json()["error"], "Card last 4 must be 4 digits.")

    def test_two_grab_cards_with_same_digits(self):
        grab = {"cards": [self.row(last4="1234"), self.row(last4="1234")]}
        response = self.save(self.payload(grab))
        self.assertEqual(response.status_code, 400)
        self.assertIn("1234", response.get_json()["error"])

    def test_too_many_grab_cards(self):
        cards = [self.row(last4=f"100{n}") for n in range(settings.MAX_CARDS + 1)]
        response = self.save(self.payload({"cards": cards}))
        self.assertEqual(response.status_code, 400)
        self.assertIn("At most", response.get_json()["error"])

    def test_an_enabled_grab_row_needs_an_account(self):
        response = self.save(self.payload({"gcash": self.row(account_id="")}))
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose a YNAB account", response.get_json()["error"])

    def test_a_bad_grab_row_rejects_the_whole_save(self):
        self.save(self.payload({"cards": [self.row(last4="12")]}))
        self.assertNotIn("payment_methods", self.store.get_user(SUB))

    def test_nothing_mapped_saves_the_plan_with_the_checks_off(self):
        # how someone new starts: Settings first, then the wallets on /auto-import
        self.sign_in_google(plan_id="")
        self.assertEqual(self.save(self.payload({}, plan_id=PLAN_ID)).status_code, 200)
        user = self.store.get_user(SUB)
        self.assertEqual((user["plan_id"], user["enabled"]), (PLAN_ID, False))
        self.assertIn(b'id="mapping-table"', self.client.get("/auto-import").data)

    def test_needs_the_payment_methods_and_a_plan(self):
        for payload in ({"plan_id": PLAN_ID}, self.payload({}, plan_id="")):
            with self.subTest(payload):
                self.assertEqual(self.save(payload).status_code, 400)

    def test_delete_removes_grab_payments(self):
        self.save(self.payload({"gcash": self.row()}))
        with mock.patch.object(gmail, "revoke"):
            self.assertEqual(self.client.post("/api/auto-import/delete").status_code, 200)
        self.assertIsNone(self.store.get_user(SUB))


class SeparateSavesTest(AutoImportWebTest):
    """/settings and /auto-import each save only their own fields."""

    ROTATED = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
    GCASH = {"enabled": True, "account_id": OTHER_ACCOUNT_ID, "account_name": "Wallet"}
    OFF = {"gcash": {"enabled": False}}

    def setUp(self):
        super().setUp()
        self.sign_in_google(receipt_senders={"grab": True})
        self.connect_ynab_oauth()

    def save_wallets(self, **changes):
        with mock.patch.object(ynab_oauth, "refresh", return_value=self.ROTATED):
            return self.client.post(
                "/api/auto-import", json={**valid_settings_payload(), **changes}
            )

    def save_settings(self, **changes):
        payload = {"plan_id": PLAN_ID, "payment_methods": {"gcash": self.GCASH}, **changes}
        with mock.patch.object(ynab_oauth, "refresh", return_value=self.ROTATED):
            return self.client.post("/api/settings", json=payload)

    def saved(self):
        return copy.deepcopy(self.store.users[SUB])

    def test_neither_save_erases_the_others(self):
        self.assertEqual(self.save_wallets().status_code, 200)
        wallets = self.saved()
        self.assertEqual(self.save_settings().status_code, 200)
        both = self.saved()
        for field in ("mappings", "password_inputs", "last_checked"):
            self.assertEqual(both[field], wallets[field])

        self.assertEqual(self.save_wallets(mappings=self.OFF).status_code, 200)
        after = self.saved()
        for field in ("payment_methods", "receipt_senders", "plan_name", "categorize"):
            self.assertEqual(after[field], both[field])
        self.assertTrue(after["enabled"])  # Grab is still on

        self.client.post("/api/receipts/senders", json={"grab": False})
        off = self.saved()
        changed = {field for field in off if off[field] != after.get(field)}
        self.assertEqual(changed, {"receipt_senders", "enabled"})
        self.save_settings()  # saving the payment methods doesn't turn it on again
        self.assertEqual(self.saved()["receipt_senders"], {"grab": False})

    def test_an_old_grab_setup_survives_a_save_of_the_wallets(self):
        gcash = {"account_id": OTHER_ACCOUNT_ID, "account_name": "Wallet", "enabled": True}
        self.store.users[SUB].update(old_grab_payments({"gcash": gcash}), enabled=True)
        self.assertEqual(self.save_wallets(mappings=self.OFF).get_json(), {"enabled": True})
        self.assertEqual(receipts.payment_methods(self.store.get_user(SUB)), {"gcash": gcash})

    def test_a_page_from_before_settings_changes_nothing(self):
        before = self.saved()
        response = self.save_wallets(grab_payments={"gcash": self.GCASH})
        self.assertEqual(response.status_code, 409)
        self.assertIn("Reload", response.get_json()["error"])
        self.assertEqual(self.saved(), before)

    def test_wallets_listed_from_another_plan_are_refused(self):
        before = self.saved()
        response = self.save_wallets(plan_id="another-plan")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Reload", response.get_json()["error"])
        self.assertEqual(self.saved(), before)

    def test_turning_the_last_one_off_and_on_again(self):
        self.save_wallets()
        old = datetime(2026, 1, 1, tzinfo=UTC)
        self.store.save_user(SUB, last_checked=old, gmail_watch_expires=datetime.now(UTC))

        with mock.patch.object(auto_import, "_stop_gmail_push") as stop:
            self.assertEqual(self.save_wallets(mappings=self.OFF).get_json(), {"enabled": False})
        stop.assert_called_once_with(GMAIL_REFRESH_TOKEN)
        self.assertEqual(self.store.list_enabled_users(), [])
        self.assertIsNone(self.store.get_user(SUB)["gmail_watch_expires"])

        # emails that came while it was off aren't imported
        self.assertEqual(self.save_wallets().get_json(), {"enabled": True})
        self.assertGreater(self.store.get_user(SUB)["last_checked"], old)

    def test_changing_the_plan_asks_first_then_clears_the_wallets(self):
        self.save_wallets()
        before = self.saved()

        response = self.save_settings(plan_id="another-plan")
        self.assertEqual((response.status_code, response.get_json()["plan_change"]), (409, True))
        self.assertEqual(self.saved(), before)

        response = self.save_settings(
            plan_id="another-plan", payment_methods={}, confirm_plan_change=True
        )
        self.assertEqual(response.status_code, 200)
        after = self.saved()
        self.assertEqual(after["plan_id"], "another-plan")
        self.assertEqual(
            {(m["account_id"], m["enabled"]) for m in after["mappings"].values()}, {("", False)}
        )
        self.assertEqual(after["password_inputs"], before["password_inputs"])
        self.assertFalse(after["enabled"])


class ReceiptsPageTest(AutoImportWebTest):
    """/receipts: Grab on or off, and the receipts imported so far."""

    GCASH = {"account_id": ACCOUNT_ID, "account_name": "GCash", "enabled": True}

    def setUp(self):
        super().setUp()
        self.sign_in_google()
        self.connect_ynab_oauth()

    def imported(self, msg_id, **fields):
        """A receipt's run, as autoimport/receipts.py records it."""
        run = {
            "wallet_name": "Grab · GCash",
            "account_id": ACCOUNT_ID,
            "account_name": "GCash",
            "status": runner.OK,
            "received_at": datetime(2026, 12, 5, 3, 0, tzinfo=UTC),
            "ynab_transaction_id": f"txn-{msg_id}",
            "plan_id": PLAN_ID,
        }
        self.store.write_run(SUB, msg_id, "grab", **{**run, **fields})

    def switch(self, on):
        return self.client.post("/api/receipts/senders", json={"grab": on})

    def details(self, *transactions, error=None):
        """GET the details, with YNAB answering with these transactions (or failing)."""
        self.ynab = mock.MagicMock()
        self.ynab.get_transactions.return_value = response(transactions=list(transactions))
        self.ynab.get_transactions.side_effect = error
        with (
            mock.patch.object(client, "ynab_client", return_value=fake_client()),
            mock.patch.object(ynab, "TransactionsApi", return_value=self.ynab),
        ):
            return self.client.get("/api/receipts/details")

    def test_turning_grab_on_and_off(self):
        methods = self.store.encrypt(json.dumps({"gcash": self.GCASH}))
        self.store.users[SUB].update(payment_methods=methods, receipt_senders={"grab": False})
        self.assertIn("Turn on Grab", self.client.get("/receipts").text)

        self.assertEqual(self.switch(True).status_code, 200)
        user = self.store.get_user(SUB)
        self.assertEqual((user["receipt_senders"], user["enabled"]), ({"grab": True}, True))
        self.assertIn("last_checked", user)  # older receipts aren't imported
        self.assertIn("Turn off Grab", self.client.get("/receipts").text)

        self.assertEqual(self.switch(False).status_code, 200)
        user = self.store.get_user(SUB)
        self.assertEqual((user["receipt_senders"], user["enabled"]), ({"grab": False}, False))
        self.assertEqual(user["payment_methods"], methods)

    def test_on_without_a_payment_method_reads_nothing_and_says_so(self):
        self.switch(True)
        self.assertFalse(self.store.get_user(SUB)["enabled"])
        self.assertIn(
            "until a payment method has a YNAB account", self.client.get("/receipts").text
        )

    def test_a_grab_user_from_before_has_it_on(self):
        self.store.users[SUB].update(old_grab_payments({"gcash": self.GCASH}))
        self.assertIn("Turn off Grab", self.client.get("/receipts").text)

    def test_each_sender_has_its_own_switch(self):
        methods = self.store.encrypt(json.dumps({"gcash": self.GCASH}))
        self.store.users[SUB].update(payment_methods=methods, receipt_senders={"grab": True})
        html = self.client.get("/receipts").text
        self.assertIn("Turn off Grab", html)
        self.assertIn("Turn on Green GSM", html)

        for key, on, saved in (
            ("green_gsm", True, {"grab": True, "green_gsm": True}),
            ("grab", False, {"grab": False, "green_gsm": True}),
            ("green_gsm", False, {"grab": False, "green_gsm": False}),
        ):
            self.client.post("/api/receipts/senders", json={key: on})
            user = self.store.get_user(SUB)
            self.assertEqual(user["receipt_senders"], saved)
            self.assertEqual(user["enabled"], any(saved.values()))

    def test_turning_on_green_gsm_leaves_an_old_grab_setup_on(self):
        self.store.users[SUB].update(old_grab_payments({"gcash": self.GCASH}))
        self.client.post("/api/receipts/senders", json={"green_gsm": True})
        self.assertEqual(
            self.store.get_user(SUB)["receipt_senders"], {"grab": True, "green_gsm": True}
        )

    def test_green_gsm_receipts_are_listed_and_open(self):
        self.store.write_run(
            SUB,
            "ride",
            "green_gsm",
            wallet_name="Green GSM · Card ending 1234",
            account_name="BPI",
            status=runner.OK,
        )
        html = self.client.get("/receipts").text
        self.assertIn("Green GSM receipt</strong>", html)
        self.assertIn("paid with Card ending 1234", html)
        answer = self.open_email("ride")
        self.assertEqual(answer.status_code, 200)
        self.assertIn("Green GSM receipt email", answer.text)

    def test_apple_receipts_are_listed_and_open(self):
        saved = {"grab": True, "green_gsm": True}  # from before Apple: it's off
        methods = self.store.encrypt(json.dumps({"gcash": self.GCASH}))
        self.store.users[SUB].update(payment_methods=methods, receipt_senders=saved)
        self.assertIn("Turn on Apple", self.client.get("/receipts").text)
        self.client.post("/api/receipts/senders", json={"apple": True})
        self.assertEqual(self.store.get_user(SUB)["receipt_senders"], {**saved, "apple": True})

        self.store.write_run(
            SUB,
            "purchase",
            "apple",
            wallet_name="Apple · GCash",
            account_name="GCash",
            status=runner.OK,
        )
        self.assertIn("Apple receipt</strong>", self.client.get("/receipts").text)
        answer = self.open_email("purchase")
        self.assertEqual(answer.status_code, 200)
        self.assertIn("Apple receipt email", answer.text)

    def test_maya_receipts_are_listed_with_the_repeat_marked(self):
        self.assertIn("Turn on Maya", self.client.get("/receipts").text)
        self.client.post("/api/receipts/senders", json={"maya_receipt": True})
        self.assertIs(self.store.get_user(SUB)["receipt_senders"]["maya_receipt"], True)

        store_run = {"wallet_name": "Maya · QR Ph account ending 5678", "account_name": ""}
        note = "Same payment as another email, so it wasn't added again."
        self.store.write_run(
            SUB, "repeat", "maya_receipt", status=runner.SAME_PAYMENT, message=note, **store_run
        )
        listed = self.client.get("/receipts").text
        self.assertIn("Maya receipt</strong>", listed)
        self.assertIn('<span class="badge muted-badge">Repeat email</span>', listed)
        self.assertIn("so it wasn&#39;t added again.", listed)
        self.assertIn("paid with QR Ph account ending 5678", listed)

    def test_switching_needs_a_sender_and_finished_settings(self):
        for body in ({}, {"grab": "yes"}, {"2c2p": True}, {"grab": True, "2c2p": True}, []):
            with self.subTest(body):
                self.assertEqual(
                    self.client.post("/api/receipts/senders", json=body).status_code, 400
                )
        self.sign_in_google(plan_id="")
        self.assertEqual(self.switch(True).status_code, 400)

    def test_needs_google_sign_in_and_the_invite_list(self):
        self.sign_in_google(email=UNINVITED_EMAIL)
        self.assertEqual(self.switch(True).status_code, 403)
        self.assertEqual(self.client.get("/api/receipts/details").status_code, 403)
        with self.client.session_transaction() as browser:
            browser.clear()
        self.assertEqual(self.switch(True).status_code, 401)
        self.assertEqual(self.client.get("/api/receipts/details").status_code, 401)

    def test_every_receipt_has_its_status_and_email_link(self):
        self.imported("msg1")
        self.imported(
            "msg2",
            wallet_name="Grab · Card ending 1234",
            account_name="",
            status=runner.NO_WALLET,
            message="Paid with Card ending 1234, which has no YNAB account.",
            ynab_transaction_id=None,
        )
        self.store.write_run(SUB, "msg3", "gcash", status=runner.OK)

        html = self.client.get("/receipts").text

        for msg_id in ("msg1", "msg2"):
            self.assertIn(f'href="/receipts/{msg_id}">Open email</a>', html)
        self.assertNotIn("msg3", html)  # a statement
        self.assertIn("✓ Imported", html)
        self.assertIn("⚠ No account", html)
        self.assertIn("which has no YNAB account.", html)
        self.assertIn('data-msg-id="msg1" data-in-ynab', html)
        self.assertNotIn('data-msg-id="msg2" data-in-ynab', html)

    def open_email(self, msg_id, *, text="<p>Total <b>Paid</b></p>", error=None):
        """GET one receipt's email, with Gmail answering with this HTML (or failing)."""
        data = base64.urlsafe_b64encode(text.encode()).decode()
        email = {"payload": {"mimeType": "text/html", "body": {"data": data}}}
        with (
            mock.patch.object(gmail, "refresh_access_token", return_value="ga"),
            mock.patch.object(gmail, "get_message", return_value=email, side_effect=error) as get,
        ):
            self.get_message = get
            return self.client.get(f"/receipts/{msg_id}")

    def test_open_email_shows_its_text_and_keeps_nothing(self):
        self.imported("msg1")
        before = copy.deepcopy((self.store.users, self.store.runs))

        answer = self.open_email(
            "msg1", text="<p>Total Paid</p><p>&lt;script&gt;x()&lt;/script&gt;"
        )

        self.assertEqual(answer.status_code, 200)
        self.assertIn("Total Paid", answer.text)
        self.assertIn("&lt;script&gt;x()&lt;/script&gt;", answer.text)
        self.assertNotIn("<script>x()", answer.text)
        self.assertEqual(answer.headers["Cache-Control"], "no-store")
        self.get_message.assert_called_once_with("ga", "msg1")
        self.assertEqual((self.store.users, self.store.runs), before)

    def test_only_the_users_own_receipts_can_be_opened(self):
        self.imported("msg1")
        self.store.write_run(SUB, "statement", "gcash", status=runner.OK)
        self.store.write_run("someone-else", "theirs", "grab", status=runner.OK)
        for msg_id in ("statement", "theirs", "unknown", "msg1:grab", "a.b"):
            with self.subTest(msg_id):
                self.assertEqual(self.open_email(msg_id).status_code, 404)
                self.get_message.assert_not_called()

        self.sign_in_google(email=UNINVITED_EMAIL)
        self.assertEqual(self.open_email("msg1").status_code, 403)
        with self.client.session_transaction() as browser:
            browser.clear()
        self.assertEqual(self.open_email("msg1").status_code, 401)
        self.get_message.assert_not_called()

    def test_open_email_says_what_went_wrong(self):
        self.imported("msg1")
        for error, status, text in (
            (gmail.GmailError("gone", status=404), 404, "isn&#39;t in your Gmail any more"),
            (gmail.GmailError("revoked", status=400), 502, "Connect Gmail again"),
            (gmail.GmailError("down"), 502, "Try again in a minute"),
            (ValueError("secret text"), 500, "couldn&#39;t be shown"),
        ):
            with self.subTest(status=status, text=text):
                answer = self.open_email("msg1", error=error)
                self.assertEqual(answer.status_code, status)
                self.assertIn(text, answer.text)
                self.assertNotIn("secret text", answer.text)
                self.assertIn("Back to Receipts", answer.text)
        self.assertIn("no text to show", self.open_email("msg1", text="").text)

    def test_recent_imports_has_no_receipts_and_clearing_it_keeps_them_here(self):
        self.imported("msg1")
        self.store.write_run(SUB, "msg2", "gcash", wallet_name="My GCash", status=runner.OK)
        html = self.client.get("/auto-import/runs").text
        self.assertIn("My GCash", html)
        self.assertNotIn("Grab", html)

        self.client.post("/api/auto-import/runs/clear")

        self.assertNotIn("My GCash", self.client.get("/auto-import/runs").text)
        self.assertIn('data-msg-id="msg1"', self.client.get("/receipts").text)

    def test_details_come_from_ynab_in_one_request(self):
        self.imported("msg1")
        self.imported("moved")
        self.imported("deleted")
        self.imported("old", ynab_transaction_id=None)  # from before the IDs were saved
        before = copy.deepcopy((self.store.users, self.store.runs))
        paid = {"payee_name": "GrabFood", "amount": -1120000, "var_date": date(2026, 12, 5)}

        answer = self.details(
            ynab_txn(id="txn-msg1", account_name="GCash", **paid),
            ynab_txn(id="txn-moved", account_name="Cash", **paid),
            ynab_txn(id="txn-deleted", deleted=True, **paid),
            ynab_txn(id="another", payee_name="Not a receipt"),
        )

        shown = {"payee": "GrabFood", "date": "Dec 05, 2026", "amount": "₱1,120.00"}
        self.assertEqual(
            answer.get_json(),
            {
                "receipts": {
                    "msg1": {**shown, "account": "GCash"},
                    "moved": {**shown, "account": "Cash"},
                    "deleted": None,
                }
            },
        )
        self.ynab.get_transactions.assert_called_once_with(PLAN_ID, since_date=date(2026, 11, 5))
        # Nothing about the purchase is kept
        self.assertEqual((self.store.users, self.store.runs), before)

    def test_details_without_ynab_or_receipts(self):
        self.assertEqual(self.details().get_json(), {"receipts": {}})
        self.ynab.get_transactions.assert_not_called()

        self.imported("msg1")
        down = ynab.exceptions.ServiceException(status=503, reason="Service Unavailable")
        answer = self.details(error=down)
        self.assertEqual(answer.status_code, 502)
        self.assertIn("error", answer.get_json())
        # A plan deleted in YNAB: so are its transactions
        gone = ynab.exceptions.NotFoundException(status=404, reason="Not Found")
        self.assertEqual(self.details(error=gone).get_json(), {"receipts": {"msg1": None}})


class GoalSaveWalletsTest(AutoImportWebTest):
    """GoTyme GoalSave: one PDF for every account (Source.shared_password and
    account_column), so the date of birth is asked once and the digits always."""

    save = SeveralWalletsTest.save  # sign in, connect YNAB, save the settings

    def saved_inputs(self, wallet_id):
        stored = self.store.get_user(SUB)["password_inputs"][wallet_id]
        return json.loads(self.store.decrypt(stored))

    def test_the_date_of_birth_is_saved_with_every_account(self):
        self.assertEqual(self.save(goalsave_payload()).status_code, 200)
        self.assertEqual(
            self.saved_inputs("gotyme_goalsave"),
            {"birth_date": "1990-05-15", "goalsave_last5": "22222"},
        )
        self.assertEqual(
            self.saved_inputs("gotyme_goalsave-2"),
            {"birth_date": "1990-05-15", "goalsave_last5": "11111"},
        )

    def test_a_dont_import_account_keeps_only_its_digits(self):
        self.assertEqual(self.save(goalsave_payload(second_enabled=False)).status_code, 200)
        self.assertEqual(self.saved_inputs("gotyme_goalsave-2"), {"goalsave_last5": "11111"})

    def test_rejects_unclear_goalsave_accounts(self):
        no_birth_date = goalsave_payload()
        del no_birth_date["password_inputs"]["gotyme_goalsave"]["birth_date"]
        cases = [
            (goalsave_payload(second5=""), "Enter the GoalSave No. (last 5 digits) for each"),
            (goalsave_payload(second5="22222"), "same goalsave no. (last 5 digits)"),
            (goalsave_payload(second5="5320"), "GoalSave No. must be its last 5 digits"),
            (no_birth_date, "Enter Date of birth for GoTyme GoalSave."),
        ]
        for payload, error in cases:
            with self.subTest(error):
                response = self.save(payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.get_json()["error"])

    def test_one_mapped_account_needs_its_digits(self):
        payload = goalsave_payload()
        del payload["mappings"]["gotyme_goalsave-2"]
        del payload["password_inputs"]["gotyme_goalsave-2"]
        payload["password_inputs"]["gotyme_goalsave"]["goalsave_last5"] = ""
        response = self.save(payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.get_json()["error"],
            "Enter the GoalSave No. (last 5 digits) for each GoTyme GoalSave account.",
        )

    def test_the_page_asks_for_the_date_of_birth_once(self):
        self.assertEqual(self.save(goalsave_payload()).status_code, 200)
        html = self.client.get("/auto-import").get_data(as_text=True)
        self.assertIn(
            '<tr data-wallet="gotyme_goalsave-2" data-source="gotyme_goalsave" '
            'data-source-name="GoTyme GoalSave" data-shared-password="true">',
            html,
        )
        self.assertEqual(html.count("Uses the date of birth above"), 1)  # the added row
        self.assertIn("Asked once for every GoTyme GoalSave account.", html)
        self.assertIn('data-pattern="^\\d{5}$"', html)
        self.assertIn("+ Add another GoTyme GoalSave account", html)

    def test_a_run_shows_a_row_per_account(self):
        run = {
            "source": "gotyme_goalsave",
            "status": runner.NO_WALLET,
            "wallet_name": "GoTyme GoalSave",
            "received_at": datetime(2026, 11, 2, 1, 2, tzinfo=UTC),
            "created": 5,
            "skipped": 0,
            "duration_seconds": 9,
            "categorize_error": "Gemini is busy.",
            "accounts": [
                {
                    "wallet_name": "GoTyme GoalSave · 22222",
                    "account_name": "GoalSave Emergency",
                    "status": runner.OK,
                    "created": 5,
                    "skipped": 0,
                    "message": "",
                },
                {
                    "wallet_name": "GoTyme GoalSave · 61022",
                    "account_name": "",
                    "status": runner.NO_WALLET,
                    "created": 0,
                    "skipped": 0,
                    "message": "This statement has GoalSave No. 61022. Add it on this page.",
                },
            ],
        }
        first, second = auto_import.format_runs(run, {})
        self.assertEqual(
            (first["received"], first["wallet"], first["account"], first["badge_text"]),
            ("Nov 02, 09:02 AM", "GoTyme GoalSave · 22222", "GoalSave Emergency", "✓ Imported"),
        )
        self.assertEqual(
            first["result"], "5 created · 0 skipped · Not categorized: Gemini is busy."
        )
        self.assertEqual(first["duration"], "Took 9s")
        self.assertEqual(
            (second["received"], second["wallet"], second["account"], second["badge_text"]),
            ("same email", "GoTyme GoalSave · 61022", "—", "⚠ No account"),
        )
        self.assertEqual(
            second["result"], "This statement has GoalSave No. 61022. Add it on this page."
        )
        self.assertEqual(second["duration"], "")

    def test_a_run_with_one_account_is_one_row(self):
        run = {"source": "gcash", "status": runner.OK, "created": 1, "skipped": 0}
        self.assertEqual(auto_import.format_runs(run, {}), [auto_import.format_run(run, {})])


class CategorizeSettingTest(AutoImportWebTest):
    """The server has a Gemini key: each user can turn categorizing on."""

    def setUp(self):
        env = {**AUTO_IMPORT_ENV, "GEMINI_API_KEY": "test-gemini-key"}
        self.enterContext(mock.patch.dict(AUTO_IMPORT_ENV, env))
        super().setUp()

    def save(self, **payload):
        self.sign_in_google()
        self.connect_ynab_oauth()
        rotated = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}
        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
            response = self.client.post(
                "/api/settings", json={"plan_id": PLAN_ID, "payment_methods": {}, **payload}
            )
        self.assertEqual(response.status_code, 200)
        return self.store.get_user(SUB)

    def test_saved_when_ticked(self):
        self.assertTrue(self.save(categorize=True)["categorize"])
        html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('<input id="categorize" type="checkbox" checked>', html)
        self.assertIn("With Gemini, after each import", self.client.get("/auto-import").text)
        self.assertIn("at least 80% sure", html)

    def test_off_says_where_to_turn_it_on(self):
        self.save(categorize=False)
        html = self.client.get("/auto-import").get_data(as_text=True)
        self.assertIn("turn it on in Settings", html)

    def test_off_unless_ticked(self):
        for value in (False, "yes", None):
            with self.subTest(categorize=value):
                self.assertFalse(self.save(categorize=value)["categorize"])

    def test_the_running_import_lists_gemini_only_when_on(self):
        now = datetime.now(UTC)
        progress = {
            "emails": [{"source": "gcash", "account_name": "GCash"}],
            "index": 0,
            "step": pipeline.STEP_CATEGORIZE,
            "started_at": now - timedelta(seconds=20),
            "updated_at": now,
        }
        on = auto_import.format_progress({**progress, "categorize": True}, now)
        self.assertEqual(
            on["rows"][0]["steps"][-1], {"label": "Categorizing with Gemini", "state": "now"}
        )
        self.assertEqual((on["done_steps"], on["total_steps"]), (4, 5))
        off = auto_import.format_progress({**progress, "step": pipeline.STEP_UPLOAD}, now)
        self.assertEqual(off["total_steps"], 4)


class RunProgressTest(AutoImportWebTest):
    def progress(self, updated_ago=timedelta(seconds=2)):
        now = datetime.now(UTC)
        return {
            "emails": [
                {"source": "gcash", "account_name": "GCash1", "received_at": now},
                {"source": "gotyme", "account_name": "GoTyme2"},
            ],
            "index": 0,
            "step": pipeline.STEP_UPLOAD,
            "rows": 72,
            "started_at": now - timedelta(seconds=12),
            "updated_at": now - updated_ago,
        }

    def recent_imports(self):
        response = self.client.get("/auto-import/runs")
        self.assertEqual(response.status_code, 200)
        return response.data.decode()

    def test_the_running_import_shows_its_steps_and_whats_waiting(self):
        self.sign_in_google(enabled=True, progress=self.progress())

        html = self.recent_imports()

        self.assertIn('data-running="true"', html)
        self.assertIn("Importing 1 of 2 new statements", html)
        self.assertIn("⟳ Importing", html)
        self.assertIn('<li class="done">PDF downloaded</li>', html)
        self.assertIn('<li class="done">72 rows read</li>', html)
        self.assertIn('<li class="now">Uploading to YNAB</li>', html)
        self.assertIn('<li class="todo">Checking the balance</li>', html)
        self.assertIn('<progress max="4" value="2">', html)
        self.assertRegex(
            html,
            r"<td>GoTyme</td>\s*<td>GoTyme2</td>\s*<td><span class=\"badge muted-badge\">Waiting",
        )
        # The whole page shows the same card
        self.assertIn(
            '<li class="now">Uploading to YNAB</li>', self.client.get("/auto-import").data.decode()
        )

    def test_progress_leaves_receipts_out(self):
        grab, gcash = {"source": "grab"}, {"source": "gcash", "wallet_name": "GCash"}
        progress = {**self.progress(), "emails": [grab, gcash, gcash]}

        # Receipts go first, so on a receipt every statement waits
        shown = auto_import.format_progress({**progress, "index": 0, "step": receipts.STEP_RECEIPT})
        self.assertEqual([row["state"] for row in shown["rows"]], ["waiting", "waiting"])

        shown = auto_import.format_progress({**progress, "index": 1})
        self.assertEqual([row["state"] for row in shown["rows"]], ["running", "waiting"])
        self.assertEqual(shown["summary"], "Importing 1 of 2 new statements")

        self.assertIsNone(auto_import.format_progress({**progress, "emails": [grab], "index": 0}))

    def test_progress_that_stopped_updating_shows_as_stopped(self):
        self.sign_in_google(enabled=True, progress=self.progress(updated_ago=timedelta(minutes=5)))

        html = self.recent_imports()

        self.assertIn('data-running="false"', html)
        self.assertIn("⚠ Stopped", html)
        self.assertIn("tried again at the next check", html)
        self.assertNotIn("<progress", html)

    def test_a_finished_run_shows_its_time_and_where_a_failed_one_stopped(self):
        self.sign_in_google(enabled=True)
        self.store.write_run(
            SUB,
            "msg-1",
            "gcash",
            account_name="GCash1",
            status=runner.YNAB_ERROR,
            message="YNAB returned HTTP 400.",
            step=pipeline.STEP_UPLOAD,
            duration_seconds=41,
        )

        html = self.recent_imports()

        self.assertIn("Stopped at: Uploading to YNAB. YNAB returned HTTP 400.", html)
        self.assertIn("Took 41s", html)
        self.assertIn('data-running="false"', html)

    def test_needs_google_sign_in_and_the_invite_list(self):
        self.assertEqual(self.client.get("/auto-import/runs").status_code, 401)
        self.sign_in_google(email=UNINVITED_EMAIL)
        self.assertEqual(self.client.get("/auto-import/runs").status_code, 403)


# =============================================================================
# CLEAR THE RUN LOG
# =============================================================================


class ClearRunsTest(AutoImportWebTest):
    def test_no_runs_yet_says_no_emails_imported(self):
        # statements and Grab receipts alike, so not "statement emails"
        self.sign_in_google(enabled=True, plan_id=PLAN_ID, plan_name="My Budget")
        html = self.client.get("/auto-import").data.decode()
        self.assertIn("No emails imported yet.", html)

    def test_clear_hides_the_runs_but_keeps_them_as_imported(self):
        self.sign_in_google(enabled=True, plan_id=PLAN_ID, plan_name="My Budget")
        self.store.write_run(SUB, "msg-1", "gcash", account_id=ACCOUNT_ID, status=runner.OK)
        self.assertIn('id="clear-runs-btn"', self.client.get("/auto-import").data.decode())

        response = self.client.post("/api/auto-import/runs/clear")

        self.assertEqual(response.get_json(), {"cleared": True})
        html = self.client.get("/auto-import").data.decode()
        self.assertNotIn('id="runs-table"', html)
        self.assertNotIn('id="clear-runs-btn"', html)
        self.assertIn("No imports since you cleared the list.", html)
        self.assertNotIn("No emails imported yet.", html)
        # Still in the run log, so the email is never imported again
        self.assertTrue(self.store.run_exists(SUB, "msg-1", "gcash"))

    def test_needs_google_sign_in_and_the_invite_list(self):
        self.assertEqual(self.client.post("/api/auto-import/runs/clear").status_code, 401)
        self.sign_in_google(email=UNINVITED_EMAIL)
        self.assertEqual(self.client.post("/api/auto-import/runs/clear").status_code, 403)


# =============================================================================
# EDIT MAPPINGS - auto-import's saved YNAB connection
# =============================================================================


class SavedYnabSessionTest(AutoImportWebTest):
    """POST /api/auto-import/ynab-session, called by "Edit mappings"."""

    ROTATED = {"access_token": NEW_YNAB_ACCESS, "refresh_token": NEW_YNAB_REFRESH}

    def post(self):
        return self.client.post("/api/auto-import/ynab-session")

    def test_uses_the_saved_refresh_token_when_the_browser_session_has_ended(self):
        self.sign_in_google(enabled=True, ynab_refresh_token=OLD_YNAB_REFRESH)

        with mock.patch.object(ynab_oauth, "refresh", return_value=self.ROTATED) as refresh:
            response = self.post()

        self.assertEqual(response.get_json(), {"connected": True})
        refresh.assert_called_once_with(OLD_YNAB_REFRESH)
        # YNAB replaced the refresh token: Firestore keeps the new one for the runner
        saved = self.store.get_user(SUB)
        self.assertEqual(self.store.decrypt(saved["ynab_refresh_token"]), NEW_YNAB_REFRESH)
        # The browser gets only the short-lived access token
        session_ynab = self.ynab_state()
        self.assertEqual(session_ynab["access_token"], NEW_YNAB_ACCESS)
        self.assertNotIn("refresh_token", session_ynab)

    def test_a_working_browser_session_is_used_as_is(self):
        self.sign_in_google(enabled=True, ynab_refresh_token=OLD_YNAB_REFRESH)
        self.connect_ynab_oauth()

        with mock.patch.object(ynab_oauth, "refresh") as refresh:
            response = self.post()

        self.assertEqual(response.get_json(), {"connected": True})
        refresh.assert_not_called()

    def test_not_connected_without_a_saved_token_or_when_ynab_rejects_it(self):
        self.sign_in_google(enabled=True, ynab_refresh_token=None)
        with mock.patch.object(ynab_oauth, "refresh") as refresh:
            self.assertEqual(self.post().get_json(), {"connected": False})
        refresh.assert_not_called()

        self.store.save_user(SUB, ynab_refresh_token=OLD_YNAB_REFRESH)
        revoked = urllib.error.HTTPError("https://app.ynab.com", 401, "Unauthorized", {}, None)
        with mock.patch.object(ynab_oauth, "refresh", side_effect=revoked):
            self.assertEqual(self.post().get_json(), {"connected": False})
        self.assertNotIn("access_token", self.ynab_state())

    def test_waits_for_a_running_import_and_gives_up_after_a_while(self):
        self.sign_in_google(enabled=True, ynab_refresh_token=OLD_YNAB_REFRESH)
        self.patch(runner, "LOCK_WAIT_SECONDS", new=0)
        with runner.run_lock_held(), mock.patch.object(ynab_oauth, "refresh") as refresh:
            response = self.post()
        self.assertEqual(response.status_code, 503)
        refresh.assert_not_called()

    def test_needs_gmail_and_the_invite_list(self):
        self.assertEqual(self.post().status_code, 401)
        self.sign_in_google(email=UNINVITED_EMAIL, ynab_refresh_token=OLD_YNAB_REFRESH)
        self.assertEqual(self.post().status_code, 403)


# =============================================================================
# TEST PASSWORD & TURN OFF AND DELETE
# =============================================================================


class TestPasswordRouteTest(AutoImportWebTest):
    def test_runs_runner_test_password_with_typed_inputs(self):
        self.sign_in_google()
        inputs = {"last_name": "Dela Cruz", "mobile_last4": "1234"}
        with mock.patch.object(
            runner,
            "test_password",
            return_value=(True, "The password opens your newest GCash statement."),
        ) as test_pw:
            response = self.client.post(
                "/api/auto-import/test", json={"source": "gcash", "inputs": inputs}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {"ok": True, "message": "The password opens your newest GCash statement."},
        )
        called_user, called_source, called_inputs, called_account = test_pw.call_args.args
        self.assertEqual(called_user["sub"], SUB)
        self.assertEqual(called_source, "gcash")
        self.assertEqual(called_inputs, inputs)
        self.assertIsNone(called_account)  # one GCash account: its newest email

    def test_validates_source_inputs_and_surfaces_gmail_error(self):
        self.sign_in_google()
        self.assertEqual(
            self.client.post(
                "/api/auto-import/test", json={"source": "nope", "inputs": {}}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/auto-import/test", json={"source": "gotyme", "inputs": {}}
            ).status_code,
            400,  # no birth_date
        )
        self.assertEqual(
            self.client.post(
                "/api/auto-import/test",
                json={"source": "gcash", "inputs": {"last_name": "Dela Cruz"}},
            ).status_code,
            400,
        )

        with mock.patch.object(
            runner, "test_password", side_effect=gmail.GmailError("Google API returned HTTP 503")
        ):
            response = self.client.post(
                "/api/auto-import/test",
                json={
                    "source": "gcash",
                    "inputs": {"last_name": "Dela Cruz", "mobile_last4": "1234"},
                },
            )
        self.assertEqual(response.status_code, 502)
        self.assertIn("Could not reach Gmail", response.get_json()["error"])


class DeleteSettingsTest(AutoImportWebTest):
    def test_deletes_user_and_runs_then_revokes_decrypted_token_and_clears_google_session(self):
        self.sign_in_google(enabled=True)
        self.store.write_run(SUB, "msg-1", "gcash", status=runner.OK, created=2, skipped=0)
        self.set_ynab_state(access_token="keep-ynab-session", token_kind="oauth")

        events = []
        real_delete = self.store.delete_user

        def track_delete(sub):
            events.append(("delete_user", sub))
            real_delete(sub)

        def track_revoke(token):
            events.append(("revoke", token))

        with (
            mock.patch.object(self.store, "delete_user", side_effect=track_delete),
            mock.patch.object(gmail, "revoke", side_effect=track_revoke),
        ):
            response = self.client.post("/api/auto-import/delete")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"deleted": True, "revoked": True, "warning": None})
        self.assertEqual(
            events,
            [("delete_user", SUB), ("revoke", GMAIL_REFRESH_TOKEN)],
        )
        self.assertIsNone(self.store.get_user(SUB))
        self.assertEqual(self.store.list_runs(SUB), [])
        with self.client.session_transaction() as sess:
            self.assertNotIn("google_sub", sess)
        self.assertEqual(self.ynab_state()["access_token"], "keep-ynab-session")

    def test_stops_gmail_push_before_revoking_when_a_watch_was_started(self):
        self.sign_in_google(enabled=True, gmail_watch_expires=datetime.now(UTC))
        events = []

        with (
            mock.patch.object(gmail, "refresh_access_token", return_value="gmail-access") as access,
            mock.patch.object(gmail, "stop", side_effect=lambda t: events.append(("stop", t))),
            mock.patch.object(gmail, "revoke", side_effect=lambda t: events.append(("revoke", t))),
        ):
            response = self.client.post("/api/auto-import/delete")

        self.assertEqual(response.status_code, 200)
        access.assert_called_once_with(GMAIL_REFRESH_TOKEN)
        self.assertEqual(events, [("stop", "gmail-access"), ("revoke", GMAIL_REFRESH_TOKEN)])

    def test_a_failed_stop_still_revokes_and_deletes(self):
        self.sign_in_google(enabled=True, gmail_watch_expires=datetime.now(UTC))

        with (
            mock.patch.object(gmail, "refresh_access_token", side_effect=gmail.GmailError("down")),
            mock.patch.object(gmail, "revoke") as revoke,
        ):
            response = self.client.post("/api/auto-import/delete")

        self.assertEqual(response.get_json()["revoked"], True)
        revoke.assert_called_once_with(GMAIL_REFRESH_TOKEN)
        self.assertIsNone(self.store.get_user(SUB))

    def test_revoke_failure_still_finishes_delete_and_returns_warning(self):
        self.sign_in_google(enabled=True)
        self.store.write_run(SUB, "msg-1", "gcash", status=runner.OK, created=1, skipped=0)

        with mock.patch.object(gmail, "revoke", side_effect=gmail.GmailError("network down")):
            response = self.client.post("/api/auto-import/delete")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["deleted"])
        self.assertFalse(body["revoked"])
        self.assertIn("Third-party access", body["warning"])
        self.assertIsNone(self.store.get_user(SUB))
        self.assertEqual(self.store.list_runs(SUB), [])
        with self.client.session_transaction() as sess:
            self.assertNotIn("google_sub", sess)


# =============================================================================
# CLOUD SCHEDULER ROUTE - /tasks/poll-gmail
# =============================================================================


class PollTaskTest(AutoImportWebTest):
    def test_rejects_missing_or_invalid_oidc_token_before_any_work(self):
        with mock.patch.object(runner, "poll_all") as poll_all:
            # Missing / wrong scheme
            self.assertEqual(self.client.post("/tasks/poll-gmail").status_code, 403)
            self.assertEqual(
                self.client.post(
                    "/tasks/poll-gmail", headers={"Authorization": "Basic abc"}
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/tasks/poll-gmail", headers={"Authorization": "Bearer   "}
                ).status_code,
                403,
            )

            # Exception from verify_oauth2_token -> 403
            with mock.patch.object(
                auto_import.google.oauth2.id_token,
                "verify_oauth2_token",
                side_effect=ValueError("Wrong audience"),
            ):
                resp = self.client.post(
                    "/tasks/poll-gmail", headers={"Authorization": "Bearer forged-token"}
                )
                self.assertEqual(resp.status_code, 403)

            # Wrong service account email -> 403
            for bad_claims in (
                {"email": f"other-sa@{PROJECT_ID}.iam.gserviceaccount.com", "email_verified": True},
                {"email": ALLOWED_EMAIL, "email_verified": True},
                {"email": SCHEDULER_EMAIL, "email_verified": False},
                {"email": SCHEDULER_EMAIL},
            ):
                with (
                    self.subTest(bad_claims=bad_claims),
                    mock.patch.object(
                        auto_import.google.oauth2.id_token,
                        "verify_oauth2_token",
                        return_value=bad_claims,
                    ),
                ):
                    resp = self.client.post(
                        "/tasks/poll-gmail", headers={"Authorization": "Bearer valid-but-wrong-sa"}
                    )
                    self.assertEqual(resp.status_code, 403)

            # Missing project ID -> 403 before verify
            with (
                mock.patch.dict(os.environ, {"GCP_PROJECT_ID": ""}),
                mock.patch.object(
                    auto_import.google.auth,
                    "default",
                    side_effect=google.auth.exceptions.DefaultCredentialsError("no metadata"),
                ),
            ):
                resp = self.client.post(
                    "/tasks/poll-gmail", headers={"Authorization": "Bearer some-token"}
                )
                self.assertEqual(resp.status_code, 403)

            poll_all.assert_not_called()

    def test_verifies_audience_from_public_url_never_request_host_and_runs_poll(self):
        counts = {"users": 1, "runs": 2, "failed": 0, "deferred": 0}
        valid_claims = {"email": SCHEDULER_EMAIL, "email_verified": True}

        with (
            mock.patch.object(
                auto_import.google.oauth2.id_token,
                "verify_oauth2_token",
                return_value=valid_claims,
            ) as verify,
            mock.patch.object(runner, "poll_all", return_value=counts) as poll_all,
        ):
            response = self.client.post(
                "/tasks/poll-gmail",
                headers={
                    "Authorization": "Bearer oidc-jwt-token",
                    "Host": "attacker.example.test",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), counts)
        poll_all.assert_called_once_with()
        token_arg, request_arg = verify.call_args.args
        self.assertEqual(token_arg, "oidc-jwt-token")
        self.assertIsInstance(request_arg, auto_import.google.auth.transport.requests.Request)
        self.assertEqual(verify.call_args.kwargs["audience"], f"{PUBLIC_URL}/tasks/poll-gmail")

    def test_falls_back_to_google_auth_default_project_id_on_cloud_run(self):
        counts = {"users": 0, "runs": 0, "failed": 0, "deferred": 0}
        claims = {
            "email": "scheduler-invoker@metadata-project.iam.gserviceaccount.com",
            "email_verified": True,
        }
        with (
            mock.patch.dict(os.environ, {"GCP_PROJECT_ID": ""}),
            mock.patch.object(
                auto_import.google.auth, "default", return_value=(None, "metadata-project")
            ),
            mock.patch.object(
                auto_import.google.oauth2.id_token, "verify_oauth2_token", return_value=claims
            ),
            mock.patch.object(runner, "poll_all", return_value=counts),
        ):
            response = self.client.post(
                "/tasks/poll-gmail", headers={"Authorization": "Bearer oidc-jwt"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), counts)


# =============================================================================
# GMAIL PUSH ROUTE - /tasks/gmail-push
# =============================================================================


def push_body(data):
    """A Pub/Sub push request body; `data` is the message's payload (dict, or raw text)."""
    raw = json.dumps(data).encode() if isinstance(data, dict) else data.encode()
    return {
        "message": {"data": base64.b64encode(raw).decode(), "messageId": "1"},
        "subscription": f"projects/{PROJECT_ID}/subscriptions/gmail-push",
    }


class PushTaskTest(AutoImportWebTest):
    BODY = push_body({"emailAddress": ALLOWED_EMAIL, "historyId": "12345"})

    def push(self, body=BODY, claims=None, token="oidc-jwt-token"):
        """POST /tasks/gmail-push with a token that verifies to `claims` (Pub/Sub's by default)."""
        claims = claims or {"email": PUBSUB_EMAIL, "email_verified": True}
        with mock.patch.object(
            auto_import.google.oauth2.id_token, "verify_oauth2_token", return_value=claims
        ) as verify:
            response = self.client.post(
                "/tasks/gmail-push",
                json=body,
                headers={"Authorization": f"Bearer {token}", "Host": "attacker.example.test"},
            )
        return response, verify

    def test_imports_for_the_pushed_address_and_answers_204(self):
        with mock.patch.object(runner, "process_push", return_value=runner.PUSH_DONE) as process:
            response, verify = self.push()

        self.assertEqual((response.status_code, response.data), (204, b""))
        process.assert_called_once_with(ALLOWED_EMAIL)
        # The audience comes from PUBLIC_URL, never from the request's Host header
        self.assertEqual(verify.call_args.kwargs["audience"], f"{PUBLIC_URL}/tasks/gmail-push")

    def test_busy_answers_503_so_pubsub_sends_it_again(self):
        with mock.patch.object(runner, "process_push", return_value=runner.PUSH_BUSY):
            self.assertEqual(self.push()[0].status_code, 503)

    def test_ignored_and_failed_pushes_answer_204_so_pubsub_does_not_retry(self):
        for status in (runner.PUSH_IGNORED, runner.PUSH_FAILED):
            with (
                self.subTest(status=status),
                mock.patch.object(runner, "process_push", return_value=status),
            ):
                self.assertEqual(self.push()[0].status_code, 204)

    def test_a_message_without_an_address_answers_204_and_imports_nothing(self):
        bad_bodies = [
            None,
            {},
            {"message": {}},
            {"message": {"data": "not base64!"}},
            push_body("not json"),
            push_body({"historyId": "12345"}),
            push_body({"emailAddress": 42}),
            push_body({"emailAddress": "   "}),
            {"message": {"data": base64.b64encode(b'["a list"]').decode()}},
        ]
        with mock.patch.object(runner, "process_push") as process:
            for body in bad_bodies:
                with self.subTest(body=body):
                    self.assertEqual(self.push(body=body)[0].status_code, 204)
        process.assert_not_called()

    def test_rejects_a_missing_or_wrong_token_before_any_work(self):
        with mock.patch.object(runner, "process_push") as process:
            # No token, or not a bearer token
            self.assertEqual(self.client.post("/tasks/gmail-push", json=self.BODY).status_code, 403)
            self.assertEqual(self.push(token="")[0].status_code, 403)

            # Signed for another account: the scheduler's token doesn't work here
            for bad_claims in (
                {"email": SCHEDULER_EMAIL, "email_verified": True},
                {"email": ALLOWED_EMAIL, "email_verified": True},
                {"email": PUBSUB_EMAIL, "email_verified": False},
            ):
                with self.subTest(bad_claims=bad_claims):
                    self.assertEqual(self.push(claims=bad_claims)[0].status_code, 403)

            # A token that doesn't verify (wrong audience, expired, forged)
            with mock.patch.object(
                auto_import.google.oauth2.id_token,
                "verify_oauth2_token",
                side_effect=ValueError("Wrong audience"),
            ):
                response = self.client.post(
                    "/tasks/gmail-push", json=self.BODY, headers={"Authorization": "Bearer forged"}
                )
                self.assertEqual(response.status_code, 403)
        process.assert_not_called()

    def test_pubsub_token_does_not_work_on_the_poll_route(self):
        claims = {"email": PUBSUB_EMAIL, "email_verified": True}
        with (
            mock.patch.object(
                auto_import.google.oauth2.id_token, "verify_oauth2_token", return_value=claims
            ),
            mock.patch.object(runner, "poll_all") as poll_all,
        ):
            response = self.client.post(
                "/tasks/poll-gmail", headers={"Authorization": "Bearer pubsub-token"}
            )
        self.assertEqual(response.status_code, 403)
        poll_all.assert_not_called()


# =============================================================================
# RATE LIMITS, PRIVACY PAGE & NO PERSONAL DATA IN LOGS
# =============================================================================


class LimitsPrivacyAndLoggingTest(AutoImportWebTest):
    def test_google_and_auto_import_api_routes_are_rate_limited(self):
        for _ in range(20):
            self.assertEqual(
                self.client.get(
                    "/google/login", headers={"X-Forwarded-For": "203.0.113.10"}
                ).status_code,
                302,
            )
        limited = self.client.get("/google/login", headers={"X-Forwarded-For": "203.0.113.10"})
        self.assertEqual(limited.status_code, 429)
        self.assertIn("Too many requests", limited.get_json()["error"])

        for _ in range(20):
            self.assertEqual(
                self.client.post(
                    "/api/auto-import", headers={"X-Forwarded-For": "203.0.113.11"}
                ).status_code,
                401,
            )
        self.assertEqual(
            self.client.post(
                "/api/auto-import", headers={"X-Forwarded-For": "203.0.113.11"}
            ).status_code,
            429,
        )

    def test_privacy_page_includes_limited_use_and_auto_import_disclosures(self):
        privacy = self.client.get("/privacy").data.decode()
        # 1. Google API Services User Data Policy Limited Use statement
        self.assertIn("Google API Services User Data Policy", privacy)
        self.assertIn("Limited Use requirements", privacy)
        self.assertIn("https://developers.google.com/terms/api-services-user-data-policy", privacy)
        # 2. What auto-import stores and for how long
        self.assertIn("encrypted in\n      the app before being written to Firestore", privacy)
        self.assertIn("until you turn auto-import off", privacy)
        # 3. Statement-only search and no stored email content beyond run log
        self.assertIn("gmail.readonly", privacy)
        self.assertIn("No email body, PDF or statement transaction is\n      stored", privacy)
        # 4. Turn off and delete
        self.assertIn("Turn off and delete my data", privacy)
        self.assertIn("revokes the app's Google token", privacy)

    def test_never_logs_email_token_or_password_input(self):
        sensitive = [
            ALLOWED_EMAIL,
            UNINVITED_EMAIL,
            FAMILY_NAME,
            "1234",
            "delacruz1234",
            GMAIL_REFRESH_TOKEN,
            OLD_YNAB_REFRESH,
            NEW_YNAB_REFRESH,
            NEW_YNAB_ACCESS,
            "secret-oidc-token",
        ]
        tokens = {
            "access_token": "secret-google-access",
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "id_token": "id-tok",
        }
        claims = {
            "sub": SUB,
            "email": ALLOWED_EMAIL,
            "email_verified": True,
            "family_name": FAMILY_NAME,
        }
        rotated = {
            "access_token": NEW_YNAB_ACCESS,
            "refresh_token": NEW_YNAB_REFRESH,
            "expires_in": 7200,
        }

        with self.assertLogs(level="DEBUG") as logs:
            with self.client.session_transaction() as sess:
                sess["google_oauth_state"] = "s1"
            with (
                mock.patch.object(gmail, "exchange_code", return_value=tokens),
                mock.patch.object(gmail, "decode_id_token", return_value=claims),
            ):
                self.client.get("/google/callback?code=c1&state=s1")

            self.connect_ynab_oauth()
            card = {"last4": "1234", "enabled": True, "account_id": "a1", "account_name": "Card"}
            with mock.patch.object(ynab_oauth, "refresh", return_value=rotated):
                for path, payload in (
                    (
                        "/api/settings",
                        {"plan_id": PLAN_ID, "payment_methods": {"cards": [card]}},
                    ),
                    ("/api/auto-import", valid_settings_payload()),
                ):
                    self.assertEqual(self.client.post(path, json=payload).status_code, 200)

            # Force the unexpected-PDF-error branch, which logs only the exception class
            with mock.patch.object(
                runner,
                "test_password",
                side_effect=RuntimeError(f"failed for {ALLOWED_EMAIL} {FAMILY_NAME} 1234"),
            ):
                self.assertEqual(
                    self.client.post(
                        "/api/auto-import/test",
                        json={
                            "source": "gcash",
                            "inputs": {"last_name": FAMILY_NAME, "mobile_last4": "1234"},
                        },
                    ).status_code,
                    400,
                )

            with mock.patch.object(gmail, "revoke"):
                self.assertEqual(self.client.post("/api/auto-import/delete").status_code, 200)

        combined = "\n".join(logs.output)
        self.assertIn("RuntimeError", combined)
        for item in sensitive:
            self.assertNotIn(item, combined)


# =============================================================================
# HEADLESS CHROMIUM FLOW - strict CSP, Test button, Save -> W3, Delete
# =============================================================================


@unittest.skipIf(
    sync_playwright is None and not REQUIRE_E2E,
    "Playwright not installed (pip install -r requirements-dev.txt)",
)
class AutoImportBrowserTest(unittest.TestCase):
    """Drive /auto-import in headless Chromium to verify JS, DOM and strict CSP."""

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise RuntimeError("REQUIRE_E2E=1 but Playwright is not installed")
        cls.enterClassContext(hosted_mode(AUTO_IMPORT_ENV))
        cls.store = FakeStore()
        cls.enterClassContext(mock.patch.object(auto_import, "store", cls.store))
        cls.enterClassContext(mock.patch.object(web_receipts, "store", cls.store))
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
        expect.set_options(timeout=10_000)

    def setUp(self):
        self.server.reset()
        self.store.users.clear()
        self.store.runs.clear()
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.console_errors = []
        self.page.on("console", lambda m: m.type == "error" and self.console_errors.append(m.text))

    def tearDown(self):
        self.context.close()

    def sign_in(self):
        """Google and YNAB sign-in, as the buttons do, back on /settings."""
        page = self.page
        # 1. Simulate Google OAuth sign-in via /google/login -> /google/callback
        tokens = {
            "access_token": "ga",
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "id_token": "id-tok",
        }
        claims = {
            "sub": SUB,
            "email": ALLOWED_EMAIL,
            "email_verified": True,
            "family_name": FAMILY_NAME,
        }
        page.route(
            "https://accounts.google.com/**",
            lambda route: route.fulfill(body="google-consent"),
        )
        with (
            mock.patch.object(gmail, "exchange_code", return_value=tokens),
            mock.patch.object(gmail, "decode_id_token", return_value=claims),
        ):
            login_resp = page.request.get(f"{self.server.url}/google/login", max_redirects=0)
            state = urllib.parse.parse_qs(
                urllib.parse.urlparse(login_resp.headers["location"]).query
            )["state"][0]
            page.goto(
                f"{self.server.url}/google/callback?code=c1&state={state}",
                wait_until="networkidle",
            )

        # 2. Simulate YNAB OAuth sign-in returning to /settings
        ynab_tokens = {
            "access_token": fake_ynab.TOKEN,
            "refresh_token": OLD_YNAB_REFRESH,
            "expires_in": 7200,
        }
        with mock.patch.object(ynab_oauth, "exchange_token", return_value=ynab_tokens):
            ynab_login = page.request.get(
                f"{self.server.url}/oauth/login?next=/settings", max_redirects=0
            )
            ynab_state = urllib.parse.parse_qs(
                urllib.parse.urlparse(ynab_login.headers["location"]).query
            )["state"][0]
            page.goto(
                f"{self.server.url}/oauth/callback?code=yc1&state={ynab_state}",
                wait_until="networkidle",
            )

    ROTATED = {
        "access_token": fake_ynab.TOKEN,
        "refresh_token": NEW_YNAB_REFRESH,
        "expires_in": 7200,
    }

    def save(self, path):
        """Click Save, with YNAB's token refresh faked, and wait for its answer
        and for the page that the script opens after it.

        A click doesn't navigate, so waiting for "networkidle" would return at
        once, and the POST could reach the real refresh() and fail. Returning
        before the new page opens would let it interrupt the test's next goto().
        """
        page = self.page
        with mock.patch.object(ynab_oauth, "refresh", return_value=self.ROTATED):
            expect(page.locator("#save-btn")).to_be_enabled()
            with page.expect_navigation():
                with page.expect_response(
                    lambda r: r.url.endswith(path) and r.request.method == "POST"
                ) as save:
                    page.click("#save-btn")
                self.assertEqual(save.value.status, 200)

    def test_setup_test_turn_on_and_delete_in_browser(self):
        page = self.page

        # Main page shows the Auto-import header link
        page.goto(self.server.url, wait_until="networkidle")
        expect(page.locator("#auto-import-link")).to_be_visible()
        page.click("#auto-import-link")
        expect(page.locator("h1")).to_have_text("Auto-import from Gmail")

        page.click("text=Go to Settings")
        expect(page.locator("h1")).to_have_text("Settings")
        expect(page.locator("#save-btn")).to_be_disabled()

        self.sign_in()
        expect(page.locator("#gmail-on-label")).to_contain_text(ALLOWED_EMAIL)

        # 3. Single plan auto-selects. GCash goes to an account, and a card is
        #    added. A card needs its digits; the cap greys out "+ Add a card"
        expect(page.locator("#plan")).to_have_value(fake_ynab.PLAN_ID)
        gcash = page.locator('tr[data-payment="gcash"] .account-select')
        gcash.select_option(fake_ynab.NEW_ACCOUNT_ID)
        page.click("#add-card-btn")
        card = page.locator('tr[data-payment="card"]')
        expect(card.locator(".account-select")).to_be_enabled()
        expect(page.locator("#save-msg")).to_contain_text("Card last 4 must be 4 digits.")
        expect(page.locator("#save-btn")).to_be_disabled()
        card.locator("input[data-last4]").fill("9876")
        card.locator(".account-select").select_option(fake_ynab.EXISTING_ACCOUNT_ID)
        expect(page.locator("#save-msg")).to_be_hidden()
        for _ in range(settings.MAX_CARDS - 1):
            page.click("#add-card-btn")
        expect(page.locator("#add-card-btn")).to_be_disabled()
        page.locator('tr[data-payment="card"] .remove-last4-btn').last.click()
        expect(page.locator("#add-card-btn")).to_be_enabled()
        for _ in range(settings.MAX_CARDS - 2):
            page.locator('tr[data-payment="card"] .remove-last4-btn').last.click()
        expect(page.locator('tr[data-payment="card"]')).to_have_count(1)
        #    A QR Ph account works the same, with its own cap
        page.click("#add-qrph-btn")
        qrph = page.locator('tr[data-payment="qrph"]')
        expect(page.locator("#save-msg")).to_contain_text("QR Ph account last 4 must be 4 digits.")
        expect(page.locator("#save-btn")).to_be_disabled()
        qrph.locator("input[data-last4]").fill("9876")  # as the card: that's fine
        expect(page.locator("#save-msg")).to_be_hidden()
        page.click("#add-qrph-btn")
        qrph.last.locator("input[data-last4]").fill("9876")
        expect(page.locator("#save-msg")).to_contain_text("Two QR Ph accounts have the same")
        qrph.last.locator(".remove-last4-btn").click()
        expect(qrph).to_have_count(1)
        qrph.locator(".account-select").select_option(fake_ynab.NEW_ACCOUNT_ID)
        self.save("/api/settings")
        expect(page.locator("#page-msg")).to_contain_text("Saved")

        # 3a. Turn on Grab, on the Receipts page
        page.click("text=turn them on in Receipts")
        expect(page.locator("#card-receipts")).to_contain_text("No receipts yet")
        page.click("#grab-btn")
        expect(page.locator("#grab-btn")).to_have_text("Turn off Grab")
        expect(page.locator("#green_gsm-btn")).to_have_text("Turn on Green GSM")
        page.click("#green_gsm-btn")
        expect(page.locator("#green_gsm-btn")).to_have_text("Turn off Green GSM")
        expect(page.locator("#grab-btn")).to_have_text("Turn off Grab")
        self.assertTrue(self.store.get_user(SUB)["enabled"])

        # No wallet is on yet, so the statements' page shows them to choose from
        page.click("text=Statements")
        page.click("#auto-import-link")
        last_name_input = page.locator('tr[data-source="gcash"] input[data-input="last_name"]')
        expect(last_name_input).to_have_value(FAMILY_NAME)

        # 3b. Pick the wallet's YNAB account and fill mobile_last4
        page.select_option('tr[data-wallet="gcash"] .account-select', fake_ynab.EXISTING_ACCOUNT_ID)
        page.fill('tr[data-wallet="gcash"] input[data-input="mobile_last4"]', "1234")

        # 4. Test password button
        with mock.patch.object(
            runner,
            "test_password",
            return_value=(True, "The password opens your newest GCash statement."),
        ):
            page.click('tr[data-wallet="gcash"] .test-btn')
            expect(page.locator("#test-msg-gcash")).to_contain_text(
                "✓ The password opens your newest GCash statement."
            )

        # 4b. A second GCash account: same row, emptied, told apart by its mobile digits
        page.click('.add-wallet-btn[data-source="gcash"]')
        second = page.locator('tr[data-wallet="gcash-2"]')
        expect(second.locator('input[data-input="last_name"]')).to_have_value(FAMILY_NAME)
        expect(second.locator('input[data-input="mobile_last4"]')).to_have_value("")
        expect(second.locator(".remove-wallet-btn")).to_be_visible()
        second.locator(".account-select").select_option(fake_ynab.NEW_ACCOUNT_ID)
        second.locator('input[data-input="mobile_last4"]').fill("5678")
        expect(page.locator("#save-msg")).to_contain_text("enter the first 7 digits of mobile")
        expect(page.locator("#save-btn")).to_be_disabled()
        page.fill('tr[data-wallet="gcash"] input[data-account-input]', "0917123")
        second.locator("input[data-account-input]").fill("0917123")
        expect(page.locator("#save-msg")).to_contain_text("same first 7 digits")
        second.locator("input[data-account-input]").fill("0918765")
        expect(page.locator("#save-msg")).to_be_hidden()

        # 5. Save -> back to the W3 active view
        self.save("/api/auto-import")

        expect(page.locator("#auto-on-view")).to_be_visible()
        expect(page.locator("#card-active")).to_contain_text("On")
        expect(page.locator("#wallets-table tbody tr")).to_have_text(
            [
                f"GCash · 0917123 {fake_ynab.EXISTING_ACCOUNT_NAME}",
                f"GCash · 0918765 {fake_ynab.NEW_ACCOUNT_NAME}",
                "GoTyme Not imported",
                "GoTyme GoalSave Not imported",
                "BPI Credit Card Not imported",
                "Maya Not imported",
                "Maya Credit Card Not imported",
            ]
        )
        saved = self.store.get_user(SUB)["mappings"]
        self.assertEqual(saved["gcash-2"]["source"], "gcash")
        self.assertEqual(saved["gcash-2"]["account_id"], fake_ynab.NEW_ACCOUNT_ID)

        # Recent imports refreshes itself: an import that starts shows its steps
        now = datetime.now(UTC)
        self.store.save_user(
            SUB,
            progress={
                "emails": [{"source": "gcash", "account_name": "GCash", "received_at": now}],
                "index": 0,
                "step": pipeline.STEP_READ,
                "rows": None,
                "started_at": now,
                "updated_at": now,
            },
        )
        page.evaluate("refreshRuns()")
        expect(page.locator("#card-runs li.now")).to_have_text("Reading the statement")
        expect(page.locator("#card-runs")).to_have_attribute("data-running", "true")
        self.store.save_user(SUB, progress=None)
        page.evaluate("refreshRuns()")
        expect(page.locator("#card-runs li.now")).to_have_count(0)

        # 6. The browser's own YNAB session ends (30 minutes idle). "Edit mappings"
        #    connects with auto-import's saved YNAB token instead of asking to log in.
        web_state.STORE.clear()
        rotated_again = {**self.ROTATED, "refresh_token": "made-up-third-ynab-refresh"}
        with mock.patch.object(ynab_oauth, "refresh", return_value=rotated_again):
            with page.expect_response(
                lambda r: r.url.endswith("/api/auto-import/ynab-session")
            ) as reconnect:
                page.click("#edit-btn")
            self.assertEqual(reconnect.value.status, 200)
            expect(page.locator("#auto-setup-view")).to_be_visible()
        expect(page.locator("#ynab-off")).to_be_hidden()
        expect(page.locator('tr[data-wallet="gcash"] .account-select')).to_have_value(
            fake_ynab.EXISTING_ACCOUNT_ID
        )
        expect(page.locator('tr[data-wallet="gcash-2"] input[data-account-input]')).to_have_value(
            "0918765"
        )
        page.click("#cancel-edit-btn")

        # 7. The payment methods weren't touched by saving the wallets
        page.click("#settings-link")
        expect(page.locator("#ynab-on")).to_be_visible()
        expect(gcash).to_be_enabled()
        expect(gcash).to_have_value(fake_ynab.NEW_ACCOUNT_ID)
        expect(page.locator('tr[data-payment="grabpay"] .account-select')).to_have_value("")
        expect(card.locator("input[data-last4]")).to_have_value("9876")
        expect(card.locator(".account-select")).to_have_value(fake_ynab.EXISTING_ACCOUNT_ID)
        expect(qrph.locator("input[data-last4]")).to_have_value("9876")
        expect(qrph.locator(".account-select")).to_have_value(fake_ynab.NEW_ACCOUNT_ID)

        # 8. Turn off and delete
        with mock.patch.object(gmail, "revoke"):
            page.click("#delete-btn")
            expect(page.locator("#page-msg")).to_contain_text("deleted")
            expect(page.locator("#settings-form")).to_be_hidden()
        self.assertEqual(self.store.users, {})

        # Strict CSP allowed every script and stylesheet on the page
        self.assertEqual(self.console_errors, [])

    def test_imported_receipts_in_browser(self):
        page = self.page
        self.sign_in()
        self.save("/api/settings")
        paid = self.server.ynab._add(
            fake_ynab.EXISTING_ACCOUNT_ID, date.today(), "GrabFood", -120000
        )
        for msg_id, transaction_id in (("kept", paid.id), ("gone", "deleted"), ("old", None)):
            self.store.write_run(
                SUB,
                msg_id,
                "grab",
                wallet_name="Grab · GCash",
                account_name="GCash",
                status=runner.OK,
                received_at=datetime.now(UTC),
                ynab_transaction_id=transaction_id,
                plan_id=fake_ynab.PLAN_ID,
            )

        page.goto(f"{self.server.url}/receipts")
        row = page.locator('li[data-msg-id="kept"]')
        expect(row.locator(".receipt-payee")).to_have_text("GrabFood")
        expect(row.locator(".receipt-amount")).to_have_text("₱120.00")
        expect(row.locator(".receipt-account")).to_have_text(fake_ynab.EXISTING_ACCOUNT_NAME)
        expect(page.locator('li[data-msg-id="gone"] .badge')).to_have_text("Not in YNAB any more")
        expect(page.locator('li[data-msg-id="old"] .badge')).to_have_text("✓ Imported")
        expect(page.locator("#details-msg")).to_be_hidden()
        self.assertEqual(self.console_errors, [])

        # YNAB can't be reached: the rows stay, with one message
        page.route("**/api/receipts/details", lambda route: route.abort())
        page.reload()
        expect(page.locator("#details-msg")).to_contain_text("couldn't be read from YNAB")
        expect(page.locator("#receipt-list li")).to_have_count(3)

        # "Open email" shows it in the app
        html = "<table><tr><td>Total Paid</td><td>₱120.00</td></tr></table>"
        data = base64.urlsafe_b64encode(html.encode()).decode()
        email = {"payload": {"mimeType": "text/html", "body": {"data": data}}}
        with (
            mock.patch.object(gmail, "refresh_access_token", return_value="ga"),
            mock.patch.object(gmail, "get_message", return_value=email),
        ):
            row.locator("a.receipt-email").click()
            expect(page.locator("#email-lines li")).to_have_text(
                re.compile(r"Total Paid\s*₱120.00")
            )
        page.click("text=Back to Receipts")
        expect(page.locator("#receipt-list li")).to_have_count(3)

    def test_goalsave_asks_for_the_date_of_birth_once_in_browser(self):
        page = self.page
        self.sign_in()
        expect(page.locator("#plan")).to_have_value(fake_ynab.PLAN_ID)
        self.save("/api/settings")
        page.goto(f"{self.server.url}/auto-import", wait_until="networkidle")

        # The first GoalSave row: its digits, its YNAB account, the date of birth
        first = page.locator('tr[data-wallet="gotyme_goalsave"]')
        expect(first.locator(".small-note")).to_contain_text(
            "Asked once for every GoTyme GoalSave account."
        )
        first.locator(".account-select").select_option(fake_ynab.EXISTING_ACCOUNT_ID)
        first.locator('input[data-input="birth_date"]').fill("1990-05-15")
        expect(page.locator("#save-msg")).to_contain_text(
            "Enter the GoalSave No. (last 5 digits) for each GoTyme GoalSave account."
        )
        first.locator("input[data-account-input]").fill("22222")
        expect(page.locator("#save-msg")).to_be_hidden()

        # An added row: digits and YNAB account only
        page.click('.add-wallet-btn[data-source="gotyme_goalsave"]')
        second = page.locator('tr[data-wallet="gotyme_goalsave-2"]')
        expect(second.locator(".shared-note")).to_have_text("Uses the date of birth above")
        expect(second.locator("input[data-input]")).to_have_count(0)
        expect(second.locator(".test-btn")).to_be_hidden()
        second.locator(".account-select").select_option(fake_ynab.NEW_ACCOUNT_ID)
        expect(page.locator("#save-btn")).to_be_disabled()
        second.locator("input[data-account-input]").fill("5791")
        expect(page.locator("#save-msg")).to_contain_text("GoalSave No. must be its last 5 digits")
        second.locator("input[data-account-input]").fill("22222")
        expect(page.locator("#save-msg")).to_contain_text("same goalsave no. (last 5 digits)")
        second.locator("input[data-account-input]").fill("11111")
        expect(page.locator("#save-msg")).to_be_hidden()

        self.save("/api/auto-import")

        expect(page.locator("#wallets-table tbody tr")).to_contain_text(
            [
                f"GoTyme GoalSave · 22222 {fake_ynab.EXISTING_ACCOUNT_NAME}",
                f"GoTyme GoalSave · 11111 {fake_ynab.NEW_ACCOUNT_NAME}",
            ]
        )
        stored = self.store.get_user(SUB)["password_inputs"]
        self.assertEqual(
            json.loads(self.store.decrypt(stored["gotyme_goalsave-2"])),
            {"birth_date": "1990-05-15", "goalsave_last5": "11111"},
        )
        self.assertEqual(self.console_errors, [])


if __name__ == "__main__":
    unittest.main()

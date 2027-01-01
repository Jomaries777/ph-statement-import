"""
Shared fakes for the tests: pdfplumber words and pages, GCash rows, YNAB SDK
objects, the auto-import store. Importing this module also loads the safety
net in tests/__init__.py.

All data here is made up. Never put a real statement, name, account or
reference number in a test.
"""

import base64
import copy
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

from statement_etl.autoimport import store

# =============================================================================
# PDF WORDS - in the shape pdfplumber's page.extract_words() returns
# =============================================================================

CHAR_WIDTH = 5  # every fake word is 5 points wide per character


def word(text, x0, top=100.0):
    """One pdfplumber word starting at x0."""
    return {
        "text": text,
        "x0": float(x0),
        "x1": float(x0 + CHAR_WIDTH * len(text)),
        "top": float(top),
    }


def right_word(text, x1, top=100.0):
    """One right-aligned word (an amount) ending at x1."""
    return word(text, x1 - CHAR_WIDTH * len(text), top)


def words_from(text, x0, top=100.0):
    """Words of `text` laid out left to right from x0, one space apart."""
    words = []
    for part in text.split():
        words.append(word(part, x0, top))
        x0 += CHAR_WIDTH * (len(part) + 1)
    return words


class FakePage:
    def __init__(self, words):
        self.words = words

    def extract_words(self, **kwargs):
        return list(self.words)


class FakePDF:
    """Stands in for pdfplumber.open(): a context manager with .pages."""

    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# =============================================================================
# GCASH TABLE LAYOUT - x positions of each column on a fake GCash page
# =============================================================================

DESC_X = 130  # Description starts here (after the AM/PM word)
REF_X = 330  # Reference No. starts here
DEBIT_X1 = 450  # right edge of the "Debit" label and debit amounts
CREDIT_X1 = 510  # right edge of the "Credit" label and credit amounts
BALANCE_X1 = 580  # right edge of the "Balance" label and balances


def gcash_header(top):
    """The table header line of a GCash page."""
    return (
        words_from("Date and Time", 20, top)
        + [
            word("Description", DESC_X, top),
            word("Reference", REF_X, top),
            word("No.", REF_X + 50, top),
        ]
        + [
            right_word("Debit", DEBIT_X1, top),
            right_word("Credit", CREDIT_X1, top),
            right_word("Balance", BALANCE_X1, top),
        ]
    )


def gcash_line(top, date_time, description, reference, debit="", credit="", balance="0.00"):
    """One GCash transaction line: "2026-10-01 09:00 AM <description> <ref> <amount> <balance>"."""
    day, clock, am_pm = date_time.split()
    words = [word(day, 20, top), word(clock, 75, top), word(am_pm, 105, top)]
    words += words_from(description, DESC_X, top)
    words.append(word(reference, REF_X, top))
    if debit:
        words.append(right_word(debit, DEBIT_X1, top))
    if credit:
        words.append(right_word(credit, CREDIT_X1, top))
    words.append(right_word(balance, BALANCE_X1, top))
    return words


def gcash_row(date_time, description, reference, debit="", credit="", balance="0.00"):
    """A parsed GCash row, as gcash.parse_transactions() returns it."""
    return {
        "Date and Time": date_time,
        "Description": description,
        "Reference No.": reference,
        "Debit": debit,
        "Credit": credit,
        "Balance": balance,
    }


# =============================================================================
# YNAB SDK - stand-ins for the SDK's models and API client
# =============================================================================

PLAN_ID = "11111111-1111-1111-1111-111111111111"
ACCOUNT_ID = "22222222-2222-2222-2222-222222222222"


def fake_client():
    """A MagicMock usable as `with ynab_client(token) as api_client:`."""
    client = mock.MagicMock()
    client.__enter__.return_value = client
    return client


def response(**data):
    """An SDK response: response(transactions=[...]).data.transactions."""
    return SimpleNamespace(data=SimpleNamespace(**data))


def ynab_txn(**fields):
    """A YNAB transaction as the SDK returns it."""
    defaults = {
        "id": "txn-1",
        "import_id": None,
        "deleted": False,
        "payee_name": "Test Payee",
        "category_id": None,
        "category_name": None,
        "account_name": "Test Wallet",
        "transfer_account_id": None,
        "subtransactions": [],
        "amount": 0,
        "memo": None,
        "var_date": "2026-10-01",
        "flag_color": None,
        "cleared": "cleared",  # the SDK's TransactionClearedStatus, a str enum
        "matched_transaction_id": None,
    }
    return SimpleNamespace(**{**defaults, **fields})


def ynab_account(**fields):
    """A YNAB account as the SDK returns it."""
    defaults = {
        "id": ACCOUNT_ID,
        "name": "Test Wallet",
        "type": SimpleNamespace(value="checking"),
        "balance": 0,
        "balance_formatted": "₱0.00",
        "deleted": False,
        "closed": False,
    }
    return SimpleNamespace(**{**defaults, **fields})


# =============================================================================
# AUTO-IMPORT STORE - in memory, in place of statement_etl/autoimport/store.py
# =============================================================================

# A made-up Fernet key. Tests that save secrets set it with
#   mock.patch.dict(os.environ, ENCRYPTION_KEYS=ENCRYPTION_KEY)
ENCRYPTION_KEY = base64.urlsafe_b64encode(b"made-up key for tests, 32 bytes!").decode()


def old_grab_payments(payments):
    """`payments` as the app saved them when Grab was the only sender, for FakeStore.users."""
    return {store.OLD_PAYMENT_METHODS: store.encrypt(json.dumps(payments))}


class FakeStore:
    """The functions of autoimport/store.py, keeping records in dicts instead of Firestore.

        with mock.patch.object(runner, "store", FakeStore()):

    Secrets are encrypted the same way as by the real store (it needs
    ENCRYPTION_KEYS), so get_user() returns them encrypted, as Firestore would.
    tests/test_autoimport_store.py checks the two have the same functions.
    """

    DecryptError = store.DecryptError
    PAYMENT_METHODS = store.PAYMENT_METHODS
    OLD_PAYMENT_METHODS = store.OLD_PAYMENT_METHODS
    encrypt = staticmethod(store.encrypt)
    decrypt = staticmethod(store.decrypt)

    def __init__(self):
        self.users = {}  # sub -> record fields
        self.runs = {}  # sub -> {"{msg_id}:{source_key}": run fields}
        self.progress_history = []  # every set_progress() record, in order

    def get_user(self, sub):
        if sub not in self.users:
            return None
        return {"sub": sub, **copy.deepcopy(self.users[sub])}

    def save_user(self, sub, **fields):
        user = self.users.setdefault(sub, {})
        user.update(store.encrypt_secrets(fields))
        if store.PAYMENT_METHODS in fields:  # as save_user() does
            user.pop(store.OLD_PAYMENT_METHODS, None)

    def list_enabled_users(self):
        return [self.get_user(sub) for sub, user in self.users.items() if user.get("enabled")]

    def delete_user(self, sub):
        self.users.pop(sub, None)
        self.runs.pop(sub, None)

    def set_last_checked(self, sub, when):
        self.save_user(sub, last_checked=when)

    def save_ynab_tokens(self, sub, tokens):
        self.save_user(sub, ynab_refresh_token=tokens["refresh_token"])

    def run_exists(self, sub, msg_id, source_key):
        return f"{msg_id}:{source_key}" in self.runs.get(sub, {})

    def reference_seen(self, sub, reference_hash):
        runs = self.runs.get(sub, {}).values()
        return any(run.get("reference_hash") == reference_hash for run in runs)

    def receipt_entry_seen(self, sub, transaction_id):
        runs = self.runs.get(sub, {}).values()
        return any(run.get("ynab_transaction_id") == transaction_id for run in runs)

    def write_run(self, sub, msg_id, source_key, **result):
        record = {**result, "source": source_key, "ran_at": datetime.now(UTC)}
        self.runs.setdefault(sub, {})[f"{msg_id}:{source_key}"] = record

    def list_runs(self, sub, limit=20, after=None, wanted=None):
        runs = [
            {**run, "msg_id": key.partition(":")[0]}
            for key, run in self.runs.get(sub, {}).items()
            if after is None or run["ran_at"] > after
        ]
        runs.sort(key=lambda run: run["ran_at"], reverse=True)
        runs = [r for r in runs[: store.MAX_RUNS_READ] if wanted is None or wanted(r)]
        return copy.deepcopy(runs[:limit])

    def set_progress(self, sub, progress):
        self.save_user(sub, progress=copy.deepcopy(progress))
        self.progress_history.append(copy.deepcopy(progress))

    def clear_progress(self, sub):
        self.save_user(sub, progress=None)

    def clear_runs(self, sub):
        self.save_user(sub, runs_cleared_at=datetime.now(UTC))

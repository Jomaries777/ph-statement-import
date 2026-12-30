"""
ph-statement-import - is this purchase already in YNAB?

A receipt has no import_id, so YNAB adds it every time it's sent. Before a
receipt is added, this looks in its account for an entry that may be the same
purchase:

    same_receipts()        - the same payee, date and amount: the same receipt,
                             from an email or a PDF, or typed by hand
    find_same_purchases()  - those, and statement rows that may be it

Two real purchases can look the same, so nothing is decided here: the upload
page asks (web/receipt_upload.py), and auto-import checks which entries it made
itself (autoimport/receipts.py).
"""

from datetime import date, timedelta

import ynab

from statement_etl.ynab_api.client import ynab_client

# YNAB matches a statement row with an entry up to 10 days away
STATEMENT_DAYS = timedelta(days=10)


def same_receipts(receipt: dict, account_id, plan_id, access_token=None) -> list:
    """The account's entries with the receipt's payee, date and amount.

    receipt - from ynab_api.format.to_ynab_receipt():
              {"date": "2026-12-03", "payee_name": "Grab", "amount": -210000, ...}
    -> [<ynab.TransactionDetail>], or [] if there are none
    Raises ynab.ApiException if YNAB rejects the request.
    """
    since = date.fromisoformat(receipt["date"])
    found = _account_transactions(account_id, plan_id, since, access_token)
    return [t for t in found if _is_same(t, receipt)]


def find_same_purchases(receipt: dict, account_id, plan_id, access_token=None) -> list:
    """same_receipts(), then the statement rows with its amount within 10 days.

    A statement row has its own payee and date, so only the amount can be
    compared. It has an import_id; an entry typed by hand has none.
    """
    day = date.fromisoformat(receipt["date"])
    found = _account_transactions(account_id, plan_id, day - STATEMENT_DAYS, access_token)
    same = [t for t in found if _is_same(t, receipt)]
    rows = [
        t
        for t in found
        if t.import_id is not None
        and t.amount == receipt["amount"]
        and abs(t.var_date - day) <= STATEMENT_DAYS
        and t not in same
    ]
    return same + rows


def _is_same(transaction, receipt: dict) -> bool:
    return (
        transaction.payee_name == receipt["payee_name"]
        and transaction.var_date == date.fromisoformat(receipt["date"])
        and transaction.amount == receipt["amount"]
    )


def _account_transactions(account_id, plan_id, since: date, access_token) -> list:
    with ynab_client(access_token) as api_client:
        found = (
            ynab.TransactionsApi(api_client)
            .get_transactions_by_account(plan_id, account_id, since_date=since)
            .data.transactions
        )
    return [t for t in found if not t.deleted]

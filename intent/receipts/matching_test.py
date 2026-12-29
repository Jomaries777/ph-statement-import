"""
ph-statement-import - step 0 of intent/receipts/spec.md: does YNAB match a
receipt with a blank memo to its statement row?

Run by hand, once, against a spare YNAB plan. It isn't part of the app.

It sends made-up transactions the way the app does (client.import_transactions):
    case A  one receipt with a blank memo, then its statement row
    case B  two receipts of the same amount and date, then their two rows
    case C  one receipt with a memo, as the app sends today, to compare with A

Before anything is sent, the account must be empty or have only its Starting
Balance, so an account in real use is refused.

How to run it, from the repository's root folder:
    1. In YNAB, make a new plan and a new account in it (any type, balance 0).
    2. Put your YNAB token in .env as BEARER_TOKEN.
    3. Find the two ids:
           python -m statement_etl.ynab_api.accounts
    4. Send the transactions, then print what YNAB has:
           python -m intent.receipts.matching_test create --plan-id ID --account-id ID
    5. Send the same statement rows again, as when a statement is imported twice.
       YNAB should skip all four, and each case should still have what it had:
           python -m intent.receipts.matching_test resend --plan-id ID --account-id ID
    6. In YNAB, open the account and approve the matches, then repeat step 5.

"show" instead of "resend" only prints.

The output has only made-up transactions and their ids, never the token.
Delete the spare plan when done.
"""

import argparse
from datetime import date, timedelta
from decimal import Decimal

import ynab

from statement_etl.ynab_api.balance import ALL_HISTORY, STARTING_BALANCE_PAYEE
from statement_etl.ynab_api.client import import_transactions, ynab_client
from statement_etl.ynab_api.format import ynab_transaction

RECEIPT_PAYEE = "GrabFood"
STATEMENT_PAYEE = "TEST STATEMENT PAYEE"

# case -> (amount, how many, the receipt's memo). Each case has its own amount,
# so YNAB can't match across cases and show() can tell them apart.
CASES = {
    "A": (Decimal("-100.00"), 1, None),
    "B": (Decimal("-200.00"), 2, None),
    "C": (Decimal("-300.00"), 1, "Test memo of a receipt"),
}


def receipt(case: str, on: date) -> dict:
    """A receipt as the app sends it: no import_id, uncleared.

    receipt("A", date(2026, 12, 1)) -> {"payee_name": "GrabFood", "amount": -100000,
                                        "import_id": None, "memo": None, ...}
    """
    amount, _, memo = CASES[case]
    transaction = ynab_transaction(on, RECEIPT_PAYEE, amount, import_id=None, memo=memo)
    return {**transaction, "cleared": "uncleared"}


def statement_row(case: str, number: int, on: date) -> dict:
    """A statement row as the app sends it: with an import_id, cleared.

    statement_row("B", 2, date(2026, 12, 3)) -> {"import_id": "TEST:B:2", ...}
    """
    return ynab_transaction(
        on,
        STATEMENT_PAYEE,
        CASES[case][0],
        import_id=f"TEST:{case}:{number}",
        memo=f"Statement row {case}{number}",
    )


def transactions_in(plan_id: str, account_id: str) -> list:
    """Every transaction in the account that isn't deleted."""
    with ynab_client() as api_client:
        found = (
            ynab.TransactionsApi(api_client)
            .get_transactions_by_account(plan_id, account_id, since_date=ALL_HISTORY)
            .data.transactions
        )
    return [t for t in found if not t.deleted]


def create(plan_id: str, account_id: str) -> None:
    """Send the receipts one by one, then all the statement rows, two days later."""
    in_use = [
        t for t in transactions_in(plan_id, account_id) if t.payee_name != STARTING_BALANCE_PAYEE
    ]
    if in_use:
        raise SystemExit(
            f"Stopped, nothing sent: this account already has {len(in_use)} transactions."
            " Use a new account in a spare plan."
        )

    bought = date.today() - timedelta(days=5)
    for case, (_, count, _) in CASES.items():
        for _ in range(count):
            sent = import_transactions([receipt(case, bought)], account_id, plan_id)
            print(f"Sent receipt {case}: {', '.join(sent.transaction_ids)}")

    send_statement_rows(plan_id, account_id, bought + timedelta(days=2))


def send_statement_rows(plan_id: str, account_id: str, on: date) -> None:
    """Send every case's statement rows in one call, as a statement import does."""
    rows = [
        statement_row(case, number, on)
        for case, (_, count, _) in CASES.items()
        for number in range(1, count + 1)
    ]
    sent = import_transactions(rows, account_id, plan_id)
    print(f"Sent {len(rows)} statement rows: {', '.join(sent.transaction_ids)}")
    print(f"Skipped by YNAB as already imported: {len(sent.duplicate_import_ids or [])}")


def resend(plan_id: str, account_id: str) -> None:
    """Send the statement rows again; refused unless create() ran on this account."""
    if not any(t.payee_name == RECEIPT_PAYEE for t in transactions_in(plan_id, account_id)):
        raise SystemExit("Stopped, nothing sent: run create on this account first.")
    send_statement_rows(plan_id, account_id, date.today() - timedelta(days=3))


def show(plan_id: str, account_id: str) -> None:
    """Print each case's transactions as YNAB has them now."""
    found = transactions_in(plan_id, account_id)
    for case, (amount, count, _) in CASES.items():
        of_case = [t for t in found if t.amount == int(amount * 1000)]
        print(f"\nCase {case}: {count} bought, {len(of_case)} in YNAB")
        for t in of_case:
            print(f"  id        {t.id}")
            print(f"  matched   {t.matched_transaction_id}")
            print(f"  import_id {t.import_id}")
            print(f"  date      {t.var_date}")
            print(f"  payee     {t.payee_name}")
            print(f"  memo      {t.memo!r}")
            print(f"  cleared   {getattr(t.cleared, 'value', t.cleared)}, approved {t.approved}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Test how YNAB matches receipts (spec step 0)")
    parser.add_argument("action", choices=["create", "resend", "show"])
    parser.add_argument("--plan-id", required=True)
    parser.add_argument("--account-id", required=True)
    args = parser.parse_args()
    if args.action == "create":
        create(args.plan_id, args.account_id)
    elif args.action == "resend":
        resend(args.plan_id, args.account_id)
    show(args.plan_id, args.account_id)


if __name__ == "__main__":
    main()

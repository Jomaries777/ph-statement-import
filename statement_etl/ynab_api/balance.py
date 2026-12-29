"""
ph-statement-import - check a statement's balances against the YNAB account.

Reusable for every e-wallet / bank: it only needs the statement's balance (a
Decimal, e.g. from parsers.gcash.statement_balances()) and the YNAB plan /
account. Nothing here is GCash-specific.

How it works:
    1. Read      - get the account's current balance from YNAB, or
                   its balance as of a date, leaving out whatever
                   YNAB has dated after it (e.g. receipts
                   imported before the statement) and entries
                   no statement has confirmed yet                (get_account_balance,
                                                                  balance_as_of,
                                                                  read_balance_as_of)
    2. New?      - a newly created account has only one
                   transaction: payee "Starting Balance",
                   category "Inflow: Ready to Assign"            (find_new_account_starting_balance)
    3. Compare   - before the upload, the YNAB balance (as of the
                   day before the statement starts) should equal
                   the statement's starting balance              (check_starting_balance)
    4. Set       - on a new account, set that Starting Balance
                   transaction to the statement's starting
                   balance, just before the upload               (set_new_account_starting_balance)
    5. Message   - text for a match, a mismatch or a new account (balance_check_message,
                                                                  new_account_message,
                                                                  waiting_message)

A mismatch is only a warning: the upload can still go ahead. Since both checks
compare balances as of the statement's dates, it usually means YNAB is missing
some transactions, or has extra ones, dated inside or before the statement
period.

The check after the upload (YNAB balance vs. the statement's ending balance)
is ynab_api.client.check_ending_balance(). It returns the same result shape, so
balance_check_message() works for both.

Used by ph-statement-import: pipeline.py (command line) and web/upload.py
(web page).

Requirements:
    pip install ynab
"""

from datetime import date, timedelta
from decimal import Decimal

import ynab

from statement_etl.ynab_api.client import ynab_client
from statement_etl.ynab_api.format import is_receipt, waits_for_statement

# What YNAB puts on the one transaction of a newly created account
STARTING_BALANCE_PAYEE = "Starting Balance"
STARTING_BALANCE_CATEGORY = "Inflow: Ready to Assign"

# get_transactions_by_account() only returns the last year unless given a
# since_date; this reaches back far enough to see an account's whole history
ALL_HISTORY = date(1970, 1, 1)

# How far before a balance's date read_balance_as_of() looks for entries still
# waiting for their statement; one left uncleared for longer counts again
WAITING_LOOKBACK = timedelta(days=365)


# =============================================================================
# READ - the account balance and transactions in YNAB
# =============================================================================


def get_account_balance(plan_id, account_id, access_token=None):
    """AccountsApi.get_account_by_id(): the account's current balance in YNAB.

    Includes cleared and uncleared transactions, approved or not (the same
    "Working Balance" YNAB shows). Returned in currency units as a Decimal:
    5924560 milliunits -> Decimal("5924.56").

    access_token is the web app's token; None uses $BEARER_TOKEN.
    Raises ynab.ApiException (or a subclass) if YNAB rejects the request.
    """
    with ynab_client(access_token) as api_client:
        account = ynab.AccountsApi(api_client).get_account_by_id(plan_id, account_id).data.account
    return Decimal(account.balance) / 1000


def balance_as_of(plan_id, account_id, as_of, access_token=None):
    """Only the balance from read_balance_as_of(): Decimal("1613.00")."""
    return read_balance_as_of(plan_id, account_id, as_of, access_token)[0]


def read_balance_as_of(plan_id, account_id, as_of, access_token=None):
    """The account's balance in YNAB on the end of day `as_of`, as a
    statement ending that day would show it: the current balance minus the
    transactions dated after it, and minus entries no statement has confirmed.

    Returns (balance, waiting). waiting is {"count", "total"} for the entries
    dated up to as_of that were left out because they still wait for their
    statement (format.waits_for_statement), or None when there are none, so
    the caller can say so (waiting_message()).

    Such an entry is left out whatever its date: a card often charges a
    receipt in its next cycle, so counting it would make this statement's
    check a false mismatch. Once a statement row matches it, YNAB clears it
    and it counts again. GrabPay receipts go in cleared and always count. So
    does the other side of a transfer.

    Deleted transactions are ignored, and so is the account's "Starting
    Balance" transaction: it is the opening balance, so it counts even though
    YNAB dates a new account's one on the day it was created, which can be
    after an older statement.

    Balance 1,000.00, a cleared -250.00 entry dated 2026-12-02, as_of 2026-11-30
        -> (1,250.00, None)
    The same, plus an uncleared -363.00 receipt dated 2026-11-20
        -> (1,613.00, {"count": 1, "total": -363.00})

    as_of is a date; access_token as in get_account_balance().
    Raises ynab.ApiException (or a subclass) if YNAB rejects the request.
    """
    # 1. The current balance, which counts everything in the account
    current = get_account_balance(plan_id, account_id, access_token)
    # 2. The transactions from a year before as_of on: those dated after it,
    #    and entries that may still wait for their statement
    with ynab_client(access_token) as api_client:
        recent = _account_transactions(api_client, plan_id, account_id, as_of - WAITING_LOOKBACK)
    # 3. Take out what a statement ending on as_of doesn't show
    left_out = [t for t in recent if _not_in_balance_as_of(t, as_of)]
    balance = current - _total(left_out)
    waiting = [t for t in left_out if t.var_date <= as_of]
    return balance, {"count": len(waiting), "total": _total(waiting)} if waiting else None


def _total(transactions):
    """The transactions' amounts added up, in pesos: milliunits -> Decimal."""
    return Decimal(sum(t.amount for t in transactions)) / 1000


def _not_in_balance_as_of(transaction, as_of):
    """Does read_balance_as_of() leave this transaction out? Dated after as_of,
    or still waiting for its statement; never the Starting Balance.

    -250.00 dated 2026-12-02, as_of 2026-11-30             -> True
    uncleared receipt dated 2026-11-20, as_of 2026-11-30   -> True
    uncleared hand entry dated 2026-11-20                  -> True
    uncleared side of a transfer dated 2026-11-20          -> False
    """
    if _is_starting_balance(transaction):
        return False
    return transaction.var_date > as_of or waits_for_statement(transaction)


def _account_transactions(api_client, plan_id, account_id, since_date=None):
    """TransactionsApi.get_transactions_by_account(), without deleted ones."""
    transactions = (
        ynab.TransactionsApi(api_client)
        .get_transactions_by_account(plan_id, account_id, since_date=since_date)
        .data.transactions
    )
    return [t for t in transactions if not t.deleted]


def _is_starting_balance(transaction):
    return (
        transaction.payee_name == STARTING_BALANCE_PAYEE
        and transaction.category_name == STARTING_BALANCE_CATEGORY
    )


def find_new_account_starting_balance(plan_id, account_id, access_token=None):
    """Is the account newly created? Returns its Starting Balance transaction if
    so, None otherwise.

    New means that, apart from entries waiting for their statement (receipts
    are added before the first one), the account has exactly one transaction,
    with payee "Starting Balance" and category "Inflow: Ready to Assign". A
    cleared entry made by hand means it is not new; an uncleared one looks
    the same as a receipt, so it doesn't.
    """
    with ynab_client(access_token) as api_client:
        # Quick look at the last year first: most accounts are ruled out here
        recent = _account_transactions(api_client, plan_id, account_id)
        if _only_starting_balance(recent) is None:
            return None
        # Make sure there's nothing older than a year either
        everything = _account_transactions(api_client, plan_id, account_id, ALL_HISTORY)
    return _only_starting_balance(everything)


def _only_starting_balance(transactions):
    """The Starting Balance transaction if it is the only one, apart from
    entries waiting for their statement and older receipts; else None.

    [Starting Balance, uncleared "GrabFood"]                      -> the Starting Balance
    [Starting Balance, receipt "... Grab Ref: A-A1RIDE0000001AV"] -> the Starting Balance
    [Starting Balance, cleared "Lunch with friends"]              -> None
    []                                                            -> None
    """
    others = [
        t
        for t in transactions
        if _is_starting_balance(t) or not (waits_for_statement(t) or is_receipt(t))
    ]
    return others[0] if len(others) == 1 and _is_starting_balance(others[0]) else None


# =============================================================================
# COMPARE - statement balance vs. YNAB balance (before the upload)
# =============================================================================


def compare_balance(
    kind,
    statement_balance,
    ynab_before,
    ynab_after,
    new_account=None,
    already_in_ynab=0,
    to_upload=None,
    waiting=None,
):
    """Result of one balance check, used by both checks.

    Returns {"kind", "statement", "ynab_before", "ynab_after", "difference",
    "matches", "new_account", "waiting"}:
      kind         "starting" or "ending"
      ynab_before  YNAB balance before the upload (None if not known)
      ynab_after   YNAB balance after the upload (for the starting check:
                   what it will be, ynab_before + the statement's transactions)
      difference   YNAB - statement: ynab_before for "starting", ynab_after
                   for "ending" (+ means YNAB has more)
      new_account  starting check only: {"current": Decimal} when the account
                   is newly created; its Starting Balance is set on upload,
                   so the balances will match
      waiting      {"count", "total"} of the entries not counted because no
                   statement has confirmed them (read_balance_as_of()), or None
      already_in_ynab, to_upload
                   starting check only: how many of the statement's
                   transactions YNAB already has (skipped on upload) and how
                   many will really be added
    """
    compared = ynab_before if kind == "starting" else ynab_after
    difference = compared - statement_balance
    return {
        "kind": kind,
        "statement": statement_balance,
        "ynab_before": ynab_before,
        "ynab_after": ynab_after,
        "difference": difference,
        "matches": difference == 0 or new_account is not None,
        "new_account": new_account,
        "already_in_ynab": already_in_ynab,
        "to_upload": to_upload,
        "waiting": waiting,
    }


def check_starting_balance(
    starting_balance,
    statement_total,
    account_id,
    plan_id,
    access_token=None,
    already_in_ynab=0,
    to_upload=None,
    as_of=None,
):
    """Before the upload: does the YNAB account balance equal the statement's
    starting balance?

    starting_balance - Decimal, the statement's starting balance
    statement_total  - Decimal, sum of ALL the statement's transactions, the
                       ones already in YNAB included: the starting balance
                       plus them is the balance as of the statement's end
                       (for "YNAB balance AFTER upload")
    already_in_ynab, to_upload
                     - counts from ynab_api.client.find_already_imported(), for
                       the "X transactions already in YNAB" line
    as_of            - date, the day before the statement starts: the YNAB
                       balance is read as of then, leaving out later entries
                       (None: the whole current balance)

    Read only: a new account is reported in "new_account", and its Starting
    Balance is changed later by set_new_account_starting_balance().
    Raises ynab.ApiException if YNAB can't be read.
    """
    waiting = None
    if as_of is None:
        ynab_before = get_account_balance(plan_id, account_id, access_token)
    else:
        ynab_before, waiting = read_balance_as_of(plan_id, account_id, as_of, access_token)
    starting_txn = find_new_account_starting_balance(plan_id, account_id, access_token)
    if starting_txn is not None:
        # The Starting Balance will be replaced by the statement's
        new_account = {"current": Decimal(starting_txn.amount) / 1000}
        ynab_after = starting_balance + statement_total
    else:
        new_account = None
        ynab_after = ynab_before + statement_total
    return compare_balance(
        "starting",
        starting_balance,
        ynab_before,
        ynab_after,
        new_account,
        already_in_ynab,
        to_upload,
        waiting,
    )


# =============================================================================
# SET - a new account's Starting Balance (just before the upload)
# =============================================================================


def set_new_account_starting_balance(starting_balance, account_id, plan_id, access_token=None):
    """If the account is newly created, set its Starting Balance transaction to
    the statement's starting balance (TransactionsApi.update_transaction).

    Checks again right before changing anything, so an account that got other
    transactions in the meantime is left alone.

    Returns {"from": Decimal, "to": Decimal} for a new account (unchanged if it
    already matched), None if the account isn't new.
    """
    starting_txn = find_new_account_starting_balance(plan_id, account_id, access_token)
    if starting_txn is None:
        return None

    current = Decimal(starting_txn.amount) / 1000
    if current != starting_balance:
        # Only the amount changes; payee, category and date stay as YNAB made them
        update = ynab.PutTransactionWrapper(
            transaction=ynab.ExistingTransaction(amount=int(starting_balance * 1000))
        )
        with ynab_client(access_token) as api_client:
            ynab.TransactionsApi(api_client).update_transaction(plan_id, starting_txn.id, update)
    return {"from": current, "to": starting_balance}


# =============================================================================
# MESSAGE - text for the command line and the web page
# =============================================================================


def balance_check_message(check):
    """Text for a check from check_starting_balance() or
    ynab_api.client.check_ending_balance(). A mismatch, or transactions already in
    YNAB, gives several lines:

        3 transactions already in YNAB. Only 22 will be uploaded.
        Starting balance does not match YNAB. You can still import.
        Statement starting balance: 7,873.54
        YNAB balance BEFORE upload: -2,598.98
        YNAB balance AFTER upload: -5,197.96

    "AFTER upload" is the balance as of the statement's end: the balance before
    plus all the statement's transactions, the ones already in YNAB included.

    Entries that weren't counted add a line, on a match too (waiting_message()).
    """
    kind = check["kind"]
    new_account = check.get("new_account")
    already = check.get("already_in_ynab") or 0
    if new_account:
        if new_account["current"] == check["statement"]:
            return (
                "New YNAB account: its Starting Balance already equals the "
                f"statement starting balance ({check['statement']:,.2f})."
            )
        return (
            f"New YNAB account: its Starting Balance ({new_account['current']:,.2f}) "
            f"will be set to the statement starting balance "
            f"({check['statement']:,.2f}) when you upload."
        )
    not_counted = waiting_message(check)
    if check["matches"] and not already:
        match = f"{kind.capitalize()} balance matches YNAB: {check['statement']:,.2f}"
        return f"{match}\n{not_counted}" if not_counted else match

    lines = []
    if already:
        lines.append(
            f"{already} transactions already in YNAB. Only {check['to_upload']} will be uploaded."
        )
    if check["matches"]:
        lines.append("Starting balance matches YNAB.")
    elif kind == "starting":
        lines.append("Starting balance does not match YNAB. You can still import.")
    else:
        lines.append(
            "Ending balance does not match YNAB. Make any adjustment in YNAB as you see fit."
        )
    if not_counted:
        lines.append(not_counted)
    lines.append(f"Statement {kind} balance: {check['statement']:,.2f}")
    if check["ynab_before"] is not None:
        lines.append(f"YNAB balance BEFORE upload: {check['ynab_before']:,.2f}")
    if check["ynab_after"] is not None:
        lines.append(f"YNAB balance AFTER upload: {check['ynab_after']:,.2f}")
    return "\n".join(lines)


def waiting_message(check):
    """The entries a check didn't count, in words; "" when there are none.

    {"waiting": {"count": 2, "total": Decimal("-480")}, ...}
        -> "2 uncleared entries (-480.00 in total) aren't counted: no statement
            has confirmed them yet."
    """
    waiting = check.get("waiting")
    if not waiting:
        return ""
    if waiting["count"] == 1:
        return (
            f"1 uncleared entry ({waiting['total']:,.2f}) isn't counted:"
            " no statement has confirmed it yet."
        )
    return (
        f"{waiting['count']} uncleared entries ({waiting['total']:,.2f} in total) aren't"
        " counted: no statement has confirmed them yet."
    )


def new_account_message(result):
    """Text for the result of set_new_account_starting_balance()."""
    if result["from"] == result["to"]:
        return (
            "New YNAB account: its Starting Balance already equals the statement "
            f"starting balance ({result['to']:,.2f})."
        )
    return (
        f"New YNAB account: Starting Balance set from {result['from']:,.2f} to "
        f"{result['to']:,.2f} (the statement starting balance)."
    )

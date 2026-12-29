"""
ph-statement-import - the Receipts page (Blueprint "receipts"): whose receipts
are read from Gmail, and the ones imported so far. Hosted mode with
GOOGLE_CLIENT_ID only, like auto-import.

    GET  /receipts             - Grab on or off, and Imported receipts
    POST /api/receipts/senders - turn a sender on or off
    GET  /api/receipts/details - payee, date and amount of the listed receipts

The run log says which emails were imported, but nothing about the purchase.
So the page first shows what's saved (status, account and a link to the email),
then asks for the details, which are read from YNAB each time and never stored.
Which account each payment method goes to is on /settings; importing itself is
autoimport/receipts.py.
"""

import urllib.parse
from datetime import UTC, date, datetime, timedelta

import ynab
from flask import Blueprint, jsonify, render_template, request

from statement_etl.autoimport import receipts, runner, store
from statement_etl.web import auto_import
from statement_etl.web.limits import AUTO_IMPORT_LIMIT, limiter
from statement_etl.web.state import error_response
from statement_etl.web.ynab_auth import ynab_call
from statement_etl.ynab_api.client import transactions_since

blueprint = Blueprint("receipts", __name__)

MAX_RECEIPTS = 50  # listed, among the last store.MAX_RUNS_READ imports
# A receipt's date in YNAB may be before its email's, e.g. if the user changed it
DATE_MARGIN = timedelta(days=30)


# =============================================================================
# PAGE
# =============================================================================


def _list_receipts(user: dict) -> list[dict]:
    """The user's newest receipt runs. "Clear" on Recent imports doesn't hide them."""
    return store.list_runs(user["sub"], limit=MAX_RECEIPTS, wanted=receipts.is_receipt_run)


def _email_link(email: str, msg_id: str) -> str:
    """Gmail's address for one message, in the account it's in if several are signed in.

    ("juan@example.test", "18c2f0a1b2")
    -> "https://mail.google.com/mail/?authuser=juan%40example.test#all/18c2f0a1b2"
    """
    account = urllib.parse.quote(email, safe="")
    return f"https://mail.google.com/mail/?authuser={account}#all/{urllib.parse.quote(msg_id)}"


def _format_receipt(run: dict, email: str) -> dict:
    """One receipt's run as the page shows it, before YNAB's details.

    {"msg_id": "18c2f0a1b2", "wallet_name": "Grab · GCash", "account_name": "GCash",
     "status": "ok", "ynab_transaction_id": "t1", ...}
    -> {"msg_id": "18c2f0a1b2", "paid_with": "GCash", "account": "GCash",
        "in_ynab": True, "badge_kind": "ok", "badge_text": "✓ Imported", ...}
    """
    status = run.get("status", "")
    badge_kind, badge_text = auto_import.RUN_BADGES.get(status, ("warn", status or "Unknown"))
    note = (run.get("message") or "").strip()
    if run.get("categorize_error"):  # the import itself worked
        note = " ".join(filter(None, [note, f"Not categorized: {run['categorize_error']}"]))
    return {
        "msg_id": run["msg_id"],
        "received": auto_import.format_time(run.get("received_at") or run.get("ran_at")),
        "paid_with": (run.get("wallet_name") or "").partition(" · ")[2],
        "account": run.get("account_name") or "",
        "badge_kind": badge_kind,
        "badge_text": badge_text,
        "note": note or ("" if status == runner.OK else "Nothing was sent to YNAB."),
        # Receipts from before the run kept YNAB's IDs have no details to ask for
        "in_ynab": bool(run.get("ynab_transaction_id")),
        "email_link": _email_link(email, run["msg_id"]),
    }


@blueprint.get("/receipts")
def page():
    """GET /receipts -> 200 HTML (templates/receipts.html).

    Until Gmail, YNAB and the plan are set up, it only points to /settings.
    """
    user = auto_import.signed_in_user() or {}
    set_up = auto_import.is_set_up(user)
    try:
        grab_on = receipts.sender_enabled(user, receipts.SOURCE_KEY)
        has_payment_method = receipts.any_method_on(user)
    except (store.DecryptError, ValueError):
        grab_on = has_payment_method = False
    return render_template(
        "receipts.html",
        set_up=set_up,
        grab_on=grab_on,
        has_payment_method=has_payment_method,
        max_receipts=MAX_RECEIPTS,
        receipts=[_format_receipt(run, user["email"]) for run in _list_receipts(user)]
        if set_up
        else [],
    )


# =============================================================================
# SENDERS
# =============================================================================


@blueprint.post("/api/receipts/senders")
@limiter.limit(AUTO_IMPORT_LIMIT)
def save_senders():
    """Turn reading a sender's receipts on or off. Nothing else is changed.

    POST /api/receipts/senders {"grab": true} -> {"saved": True}
    """
    user, error = auto_import.gmail_user()
    if error:
        return error
    if not auto_import.is_set_up(user):
        return error_response("Finish Settings first.", 400)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get(receipts.SOURCE_KEY), bool):
        return error_response("Expected a sender to turn on or off.", 400)

    senders = {
        **(user.get("receipt_senders") or {}),
        receipts.SOURCE_KEY: body[receipts.SOURCE_KEY],
    }
    auto_import.save_and_switch(user, receipt_senders=senders)
    return jsonify({"saved": True})


# =============================================================================
# DETAILS - from YNAB, never stored
# =============================================================================


@blueprint.get("/api/receipts/details")
@limiter.limit(AUTO_IMPORT_LIMIT)
def details():
    """What each listed receipt looks like in YNAB now, by email ID.

    GET /api/receipts/details
    -> {"receipts": {"18c2f0a1b2": {"payee": "GrabFood", "date": "Dec 05, 2026",
                                    "amount": "₱120.00", "account": "GCash"},
                     "18c2f0a1b3": None}}   # not in YNAB any more

    One YNAB request per plan (nearly always one), not per receipt: YNAB
    allows 200 an hour. Receipts with no saved YNAB ID aren't in the answer.
    """
    user, error = auto_import.gmail_user()
    if error:
        return error
    by_plan: dict[str, list[dict]] = {}
    for run in _list_receipts(user):
        if run.get("ynab_transaction_id") and run.get("plan_id"):
            by_plan.setdefault(run["plan_id"], []).append(run)

    found: dict[str, dict | None] = {}
    for plan_id, runs in by_plan.items():
        since = min(_received_date(run) for run in runs) - DATE_MARGIN
        transactions, error = ynab_call(
            lambda token, plan_id=plan_id, since=since: _plan_transactions(plan_id, since, token)
        )
        if error:
            return error
        for run in runs:
            found[run["msg_id"]] = _format_details(transactions.get(run["ynab_transaction_id"]))
    return jsonify({"receipts": found})


def _received_date(run: dict) -> date:
    return (run.get("received_at") or run.get("ran_at") or datetime.now(UTC)).date()


def _plan_transactions(plan_id: str, since: date, token: str) -> dict:
    """transactions_since(), or {} for a plan that was deleted in YNAB."""
    try:
        return transactions_since(since, plan_id, token)
    except ynab.exceptions.NotFoundException:
        return {}


def _format_details(transaction) -> dict | None:
    """A YNAB transaction -> what the page shows; None stays None (it was deleted).

    Receipts are in pesos only (parsers/grab.py refuses others). Money in,
    e.g. one the user turned into a refund, gets a plus sign.
    """
    if transaction is None:
        return None
    amount = transaction.amount / 1000  # milliunits -> pesos
    return {
        "payee": transaction.payee_name or "",
        "date": transaction.var_date.strftime("%b %d, %Y"),
        "amount": f"{'+' if amount > 0 else ''}₱{abs(amount):,.2f}",
        "account": transaction.account_name,
    }

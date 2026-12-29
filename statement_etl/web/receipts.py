"""
ph-statement-import - the Receipts page (Blueprint "receipts"): whose receipts
are read from Gmail, and the ones imported so far. Hosted mode with
GOOGLE_CLIENT_ID only, like auto-import.

    GET  /receipts             - whose receipts are read, and Imported receipts
    GET  /receipts/<msg_id>    - one receipt's email, as text ("Open email")
    POST /api/receipts/senders - turn a sender on or off
    GET  /api/receipts/details - payee, date and amount of the listed receipts

The run log says which emails were imported, but nothing about the purchase.
So the page first shows what's saved (status, account and a link to the email),
then asks for the details, which are read from YNAB each time and never stored.
The email is read from Gmail the same way. It's shown here, not linked to in
Gmail, because Gmail has no link to one message that works on a phone.
Which account each payment method goes to is on /settings; importing itself is
autoimport/receipts.py.
"""

import re
from datetime import UTC, date, datetime, timedelta

import ynab
from flask import Blueprint, current_app, jsonify, make_response, render_template, request

from statement_etl.autoimport import gmail, receipts, runner, store
from statement_etl.autoimport.email_lines import email_lines
from statement_etl.web import auto_import
from statement_etl.web.limits import AUTO_IMPORT_LIMIT, limiter
from statement_etl.web.state import error_response
from statement_etl.web.ynab_auth import ynab_call
from statement_etl.ynab_api.client import transactions_since

blueprint = Blueprint("receipts", __name__)

MAX_RECEIPTS = 50  # listed, among the last store.MAX_RUNS_READ imports
# A receipt's date in YNAB may be before its email's, e.g. if the user changed it
DATE_MARGIN = timedelta(days=30)
MSG_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


# =============================================================================
# PAGE
# =============================================================================


def _list_receipts(user: dict) -> list[dict]:
    """The user's newest receipt runs. "Clear" on Recent imports doesn't hide them."""
    return store.list_runs(user["sub"], limit=MAX_RECEIPTS, wanted=receipts.is_receipt_run)


def _format_receipt(run: dict) -> dict:
    """One receipt's run as the page shows it, before YNAB's details.

    {"msg_id": "18c2f0a1b2", "source": "grab", "wallet_name": "Grab · GCash",
     "account_name": "GCash", "status": "ok", "ynab_transaction_id": "t1", ...}
    -> {"msg_id": "18c2f0a1b2", "sender": "Grab", "paid_with": "GCash", "account": "GCash",
        "in_ynab": True, "badge_kind": "ok", "badge_text": "✓ Imported", ...}
    """
    status = run.get("status", "")
    badge_kind, badge_text = auto_import.RUN_BADGES.get(status, ("warn", status or "Unknown"))
    note = (run.get("message") or "").strip()
    if run.get("categorize_error"):  # the import itself worked
        note = " ".join(filter(None, [note, f"Not categorized: {run['categorize_error']}"]))
    return {
        "msg_id": run["msg_id"],
        "sender": receipts.SENDERS[run["source"]].name,
        "received": auto_import.format_time(run.get("received_at") or run.get("ran_at")),
        "paid_with": (run.get("wallet_name") or "").partition(" · ")[2],
        "account": run.get("account_name") or "",
        "badge_kind": badge_kind,
        "badge_text": badge_text,
        "note": note or ("" if status == runner.OK else "Nothing was sent to YNAB."),
        # Receipts from before the run kept YNAB's IDs have no details to ask for
        "in_ynab": bool(run.get("ynab_transaction_id")),
    }


@blueprint.get("/receipts")
def page():
    """GET /receipts -> 200 HTML (templates/receipts.html).

    Until Gmail, YNAB and the plan are set up, it only points to /settings.
    """
    user = auto_import.signed_in_user() or {}
    set_up = auto_import.is_set_up(user)
    switches = receipts.saved_senders(user)
    try:
        has_payment_method = receipts.any_method_on(user)
    except (store.DecryptError, ValueError):
        has_payment_method = False
    return render_template(
        "receipts.html",
        set_up=set_up,
        senders=[
            {"key": s.key, "name": s.name, "about": s.about, "on": switches.get(s.key) is True}
            for s in receipts.SENDERS.values()
        ],
        has_payment_method=has_payment_method,
        max_receipts=MAX_RECEIPTS,
        receipts=[_format_receipt(run) for run in _list_receipts(user)] if set_up else [],
    )


@blueprint.get("/receipts/<msg_id>")
@limiter.limit(AUTO_IMPORT_LIMIT)
def email(msg_id):
    """One receipt's email as text, read from Gmail now and not stored.

    GET /receipts/18c2f0a1b2 -> 200 HTML (templates/receipt_email.html)
    Only emails in the user's run log as receipts, so no other email can be
    opened here. A problem is said on the page, with its HTTP status.
    """
    user, error = auto_import.gmail_user()
    if error:
        body, status = error
        return _email_page(status, error=body.get_json()["error"])
    sender = _sender_of(user, msg_id)
    if sender is None:
        return _email_page(404, error="This isn't one of your imported receipts.")
    try:
        token = gmail.refresh_access_token(store.decrypt(user["gmail_refresh_token"]))
        lines = email_lines(gmail.get_message(token, msg_id))
    except gmail.GmailError as e:
        if e.status == 404:
            return _email_page(404, error="This email isn't in your Gmail any more.")
        if e.status in (400, 401):  # Google no longer accepts the saved connection
            return _email_page(
                502, error="Gmail refused the saved connection. Connect Gmail again in Settings."
            )
        return _email_page(502, error="Could not reach Gmail right now. Try again in a minute.")
    except store.DecryptError:
        return _email_page(
            500, error="Your saved Gmail connection couldn't be read. Connect it again in Settings."
        )
    except Exception as e:  # noqa: BLE001 - its text may hold the email's
        current_app.logger.warning("Could not show a receipt email: %s", type(e).__name__)
        return _email_page(500, error="This email couldn't be shown.")
    if not lines:
        return _email_page(200, error="This email has no text to show.")
    return _email_page(200, lines=lines, sender=sender.name)


def _sender_of(user: dict, msg_id: str) -> receipts.Sender | None:
    """Who sent this receipt, or None if it isn't in the user's run log as one."""
    if not MSG_ID_RE.fullmatch(msg_id):
        return None
    for sender in receipts.SENDERS.values():
        if store.run_exists(user["sub"], msg_id, sender.key):
            return sender
    return None


def _email_page(status: int, **context):
    """templates/receipt_email.html, which the browser mustn't keep either."""
    page = make_response(render_template("receipt_email.html", **context), status)
    page.headers["Cache-Control"] = "no-store"
    return page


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
    if (
        not isinstance(body, dict)
        or not body
        or not all(key in receipts.SENDERS and isinstance(on, bool) for key, on in body.items())
    ):
        return error_response("Expected a sender to turn on or off.", 400)

    senders = {**receipts.saved_senders(user), **body}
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

    Receipts are in pesos only (the parsers refuse others). Money in,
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

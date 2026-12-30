"""
ph-statement-import - upload a receipt email saved as a PDF (Blueprint
"receipt_upload"). In every mode, and without Google sign-in.

    GET  /receipts/upload      - the page (templates/receipt_upload.html)
    POST /api/receipt/parse    - ① read the PDF (in memory only)
    POST /api/receipt/check    - ④ may the chosen account already have it?
    POST /api/receipt/upload   - ④ add it to YNAB

Steps ② (connecting to YNAB) and ③ (plan and account) use the same routes as the
statement page: ynab_auth.py and upload.py.

The PDF is dropped once it's read. What it says (payee, date, amount and how it
was paid) stays in this browser's state["receipt"] until it's added.

A receipt has no import_id, so YNAB would add it every time. So /api/receipt/upload
looks for the same purchase first, and answers 409 with what it found unless the
page says the user has seen those entries ("seen").

Signed in with Google, the account its payment method goes to is already chosen.
"""

import io

from flask import Blueprint, current_app, jsonify, make_response, render_template, request

from statement_etl.autoimport import receipts, store
from statement_etl.parsers import receipt_pdf
from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import PAYMENT_GRABPAY, payment_label
from statement_etl.web import auto_import
from statement_etl.web.config import AUTO_IMPORT, HOSTED
from statement_etl.web.limits import PARSE_LIMIT, limiter
from statement_etl.web.state import error_response, session_state
from statement_etl.web.ynab_auth import ynab_call
from statement_etl.ynab_api import client, duplicates
from statement_etl.ynab_api.format import to_ynab_receipt

blueprint = Blueprint("receipt_upload", __name__)

NOTHING_READ = "Read a receipt first."


# =============================================================================
# PAGE
# =============================================================================


def _google_user() -> dict:
    """The signed-in, invited Google user's record, or {}: this page works without one."""
    if not AUTO_IMPORT:
        return {}
    user = auto_import.signed_in_user()
    return user if user and auto_import.is_email_allowed(user.get("email", "")) else {}


@blueprint.get("/receipts/upload")
def page():
    """GET /receipts/upload -> 200 HTML, with the receipt that was read before a
    reload or the YNAB login, if there is one."""
    user = _google_user()
    receipt = session_state().get("receipt")
    html = render_template(
        "receipt_upload.html",
        token_allowed=not HOSTED,
        has_saved_ynab=bool(user.get("gmail_refresh_token") and user.get("ynab_refresh_token")),
        plan_id=user.get("plan_id") or "",
        receipt=_shown(receipt, user) if receipt else None,
    )
    response = make_response(html)
    response.headers["Cache-Control"] = "no-store"
    return response


def _shown(receipt: dict, user: dict) -> dict:
    """What the page shows for the receipt that was read.

    {"transaction": {"date": "2026-12-05", "payee_name": "GrabFood", "amount": -840000, ...},
     "payment": "gcash"}
    -> {"payee": "GrabFood", "date": "2026-12-05", "amount": "₱840.00", "paid_with": "GCash",
        "account_id": "<the YNAB account GCash goes to in Settings>" or ""}
    """
    transaction = receipt["transaction"]
    return {
        "payee": transaction["payee_name"],
        "date": transaction["date"],
        "amount": _pesos(transaction["amount"]),
        "paid_with": payment_label(receipt["payment"]),
        "account_id": _mapped_account(user, receipt["payment"]),
    }


def _mapped_account(user: dict, payment: str) -> str:
    """The YNAB account this payment method goes to in Settings, or "" if none does."""
    try:
        method = receipts.payment_methods(user).get(payment) or {}
    except (store.DecryptError, ValueError):
        return ""  # the user picks the account
    return method.get("account_id", "") if method.get("enabled") is True else ""


def _pesos(milliunits: int) -> str:
    """-840000 -> "₱840.00", as printed on the receipt."""
    return f"₱{abs(milliunits) / 1000:,.2f}"


# =============================================================================
# ① READ
# =============================================================================


@blueprint.post("/api/receipt/parse")
@limiter.limit(PARSE_LIMIT)
def parse():
    """Read the uploaded PDF and keep the receipt for the upload.

    POST /api/receipt/parse (form: pdf) -> _shown()
    """
    upload = request.files.get("pdf")
    if not upload or not upload.filename:
        return error_response("Choose a PDF file.", 400)
    state = session_state()
    state.pop("receipt", None)  # a file that can't be read never leaves the last one waiting
    try:
        parser, receipt = receipt_pdf.read_receipt(io.BytesIO(upload.read()))
    except StatementError as e:  # its message is written to be shown
        return error_response(str(e), 400)
    except Exception as e:  # noqa: BLE001 - its text may hold the receipt's
        current_app.logger.warning("Could not read a receipt PDF: %s", type(e).__name__)
        return error_response("The receipt couldn't be read.", 400)
    state["receipt"] = {
        # As an email makes it: a GrabPay receipt is already paid from the wallet
        "transaction": to_ynab_receipt(
            parser.to_transaction(receipt), cleared=receipt.payment == PAYMENT_GRABPAY
        ),
        "payment": receipt.payment,
    }
    return jsonify(_shown(state["receipt"], _google_user()))


# =============================================================================
# ④ ADD TO YNAB
# =============================================================================


def _target() -> tuple[dict, str, str]:
    """The request's JSON, and the plan and account it names ("" if it doesn't)."""
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    plan_id, account_id = body.get("plan_id"), body.get("account_id")
    if not isinstance(plan_id, str) or not isinstance(account_id, str):
        return body, "", ""
    return body, plan_id, account_id


def _found_json(found: list) -> list[dict]:
    """The entries that may be the same purchase, as the page lists them.

    kind: "statement" for a row a statement brought in, else "entry"
    """
    return [
        {
            "id": str(t.id),
            "kind": "statement" if t.import_id else "entry",
            "payee": t.payee_name or "",
            "date": str(t.var_date),
            "amount": _pesos(t.amount),
        }
        for t in found
    ]


@blueprint.post("/api/receipt/check")
def check():
    """Entries in the chosen account that may be this purchase.

    POST /api/receipt/check {"plan_id": "...", "account_id": "..."}
    -> {"found": [{"id": "t1", "kind": "entry", "payee": "GrabFood",
                   "date": "2026-12-05", "amount": "₱840.00"}]}
    """
    receipt = session_state().get("receipt")
    _, plan_id, account_id = _target()
    if not receipt:
        return error_response(NOTHING_READ, 400)
    if not plan_id or not account_id:
        return error_response("Choose a plan and an account.", 400)
    found, error = ynab_call(
        lambda token: duplicates.find_same_purchases(
            receipt["transaction"], account_id, plan_id, token
        )
    )
    return error or jsonify({"found": _found_json(found)})


@blueprint.post("/api/receipt/upload")
def upload():
    """Add the receipt to YNAB, unapproved.

    POST /api/receipt/upload {"plan_id": "...", "account_id": "...", "seen": ["t1"]}
    -> {"ynab_url": "https://app.ynab.com/..."}
    -> 409 {"error": "...", "found": [...]} when the account has an entry that may
       be this purchase and its ID isn't in "seen" (the ones the page showed)
    """
    state = session_state()
    body, plan_id, account_id = _target()
    if not plan_id or not account_id:
        return error_response("Choose a plan and an account.", 400)
    seen = body.get("seen") if isinstance(body.get("seen"), list) else []

    # Taken out first, so a second click finds nothing to add
    receipt = state.pop("receipt", None)
    if not receipt:
        return error_response(NOTHING_READ, 400)
    transaction = receipt["transaction"]
    added = False
    try:
        found, error = ynab_call(
            lambda token: duplicates.find_same_purchases(transaction, account_id, plan_id, token)
        )
        if error:
            return error
        if any(str(t.id) not in seen for t in found):
            return error_response(
                "This receipt may already be in YNAB.", 409, found=_found_json(found)
            )
        _, error = ynab_call(
            lambda token: client.import_transactions([transaction], account_id, plan_id, token)
        )
        if error:
            return error
        added = True
    except Exception as e:  # noqa: BLE001 - e.g. no answer: it may have been added
        current_app.logger.warning("Could not add a receipt: %s", type(e).__name__)
        return error_response(
            "YNAB didn't answer. Look in YNAB before trying again, because the receipt "
            "may have been added.",
            502,
        )
    finally:
        if not added:
            state["receipt"] = receipt
    return jsonify({"ynab_url": f"https://app.ynab.com/{plan_id}/accounts/{account_id}"})

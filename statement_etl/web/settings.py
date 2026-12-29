"""
ph-statement-import - the Settings page (Blueprint "settings"): what statements
and receipts share. Hosted mode with GOOGLE_CLIENT_ID only, like auto-import.

    GET  /settings     - Gmail, YNAB and its plan, payment methods, Gemini,
                         and "Turn off and delete"
    POST /api/settings - validate and save the plan, payment methods and Gemini

The wallets and their PDF passwords are on /auto-import. Each page saves only
its own fields, so neither erases the other's. The Google sign-in, YNAB token
and saving helpers are in web/auto_import.py.

A payment method (GCash, GrabPay Wallet, or the last 4 digits of a card or a QR
Ph account) goes to one YNAB account, whichever sender the receipt is from (autoimport/receipts.py).
"""

import re

from flask import Blueprint, jsonify, render_template, request

from statement_etl.autoimport import receipts, store
from statement_etl.categorize import MIN_CONFIDENCE
from statement_etl.parsers.receipt import (
    CARD_PREFIX,
    PAYMENT_GCASH,
    PAYMENT_GRABPAY,
    QRPH_PREFIX,
    card_payment,
    payment_label,
    qrph_payment,
)
from statement_etl.web import auto_import, config
from statement_etl.web.limits import AUTO_IMPORT_LIMIT, limiter
from statement_etl.web.state import error_response

blueprint = Blueprint("settings", __name__)

MAX_CARDS = 5
MAX_QRPH = 5
LAST4_RE = re.compile(r"\d{4}")


# =============================================================================
# PAGE
# =============================================================================


def _payment_rows(user: dict) -> dict:
    """The saved payment methods in the shape the settings POST takes, for the page.

    {"gcash": {"account_id": "a1", "account_name": "GCash", "enabled": True},
     "card:1234": {"account_id": "a2", "account_name": "BPI", "enabled": True}}
    -> {"gcash": {"enabled": True, "account_id": "a1", "account_name": "GCash"},
        "grabpay": {"enabled": False, "account_id": "", "account_name": ""},
        "cards": [{"last4": "1234", "enabled": True, "account_id": "a2",
                   "account_name": "BPI"}],
        "qrph": []}  # accounts that pay by QR Ph, like the cards

    Nothing saved (or unreadable) shows the same rows, all off.
    """
    try:
        saved = receipts.payment_methods(user)
    except (store.DecryptError, ValueError):
        saved = {}
    off = {"enabled": False, "account_id": "", "account_name": ""}

    def rows_with(prefix: str) -> list[dict]:
        return [
            {"last4": payment.removeprefix(prefix), **off, **row}
            for payment, row in saved.items()
            if payment.startswith(prefix)
        ]

    return {
        "gcash": {**off, **saved.get(PAYMENT_GCASH, {})},
        "grabpay": {**off, **saved.get(PAYMENT_GRABPAY, {})},
        "cards": rows_with(CARD_PREFIX),
        "qrph": rows_with(QRPH_PREFIX),
    }


@blueprint.get("/settings")
def page():
    """GET /settings -> 200 HTML (templates/settings.html).

    ?google_error=... comes from Google sign-in, ?saved=1 from a save.
    """
    user = auto_import.signed_in_user() or {}
    return render_template(
        "settings.html",
        gmail_connected=bool(user.get("gmail_refresh_token")),
        gmail_email=user.get("email", ""),
        google_error=auto_import.google_error_text(request.args.get("google_error")),
        has_stored_data=bool(user),
        has_saved_ynab=bool(user.get("ynab_refresh_token")),
        saved=request.args.get("saved") == "1",
        wallets_on=auto_import.wallets_on(user),
        plan_id=user.get("plan_id", ""),
        plan_name=user.get("plan_name", ""),
        payment_methods=_payment_rows(user),
        any_sender_on=any(receipts.saved_senders(user).values()),
        max_cards=MAX_CARDS,
        max_qrph=MAX_QRPH,
        categorize_available=config.CATEGORIZE_AVAILABLE,
        categorize=bool(user.get("categorize")),
        min_confidence=MIN_CONFIDENCE,
    )


# =============================================================================
# SAVE
# =============================================================================


def _clean_payment_row(raw: object, label: str) -> tuple[dict | None, str | None]:
    """One payment method's `{"enabled", "account_id", "account_name"}`, cleaned.

    ({"enabled": True, "account_id": " a1 ", "account_name": "GCash"}, "GrabPay Wallet")
    -> ({"account_id": "a1", "account_name": "GCash", "enabled": True}, None)
    An enabled row needs an account; a disabled one is saved with none.
    """
    if not isinstance(raw, dict):
        return None, f"Invalid payment method {label}."
    enabled = raw.get("enabled") is True
    account_id = account_name = ""
    if enabled:
        account_id = str(raw.get("account_id") or "").strip()
        account_name = str(raw.get("account_name") or "").strip()
        if not account_id:
            return None, f"Choose a YNAB account for payments with {label}."
    return {
        "account_id": account_id,
        "account_name": account_name or account_id,
        "enabled": enabled,
    }, None


def _validate_payment_methods(raw: object) -> tuple[dict | None, str | None]:
    """Validate the `payment_methods` of a POST /api/settings; returns `(cleaned, error_message)`.

    {"gcash": {"enabled": True, "account_id": "a1", "account_name": "GCash"},
     "cards": [{"last4": "1234", "enabled": True, "account_id": "a2", "account_name": "BPI"}]}
    -> ({"gcash": {"account_id": "a1", "account_name": "GCash", "enabled": True},
         "card:1234": {"account_id": "a2", "account_name": "BPI", "enabled": True}}, None)

    "qrph" is a list like "cards", saved as "qrph:1234".
    Payment methods may share a YNAB account with each other and with the
    wallets: a receipt is one transaction, so there's no balance check to conflict.
    """
    if not isinstance(raw, dict):
        return None, "Invalid payment methods."
    cleaned = {}
    for key, payment in (("gcash", PAYMENT_GCASH), ("grabpay", PAYMENT_GRABPAY)):
        if key in raw:
            row, err = _clean_payment_row(raw[key], payment_label(payment))
            if err:
                return None, err
            cleaned[payment] = row
    for field, noun, most, payment_of in (
        ("cards", "card", MAX_CARDS, card_payment),
        ("qrph", "QR Ph account", MAX_QRPH, qrph_payment),
    ):
        rows = raw.get(field) or []
        if not isinstance(rows, list):
            return None, f"Invalid {noun}s."
        if len(rows) > most:
            return None, f"At most {most} {noun}s."
        for given in rows:
            last4 = given.get("last4") if isinstance(given, dict) else None
            last4 = last4.strip() if isinstance(last4, str) else ""
            if not LAST4_RE.fullmatch(last4):
                return None, f"{noun[0].upper()}{noun[1:]} last 4 must be 4 digits."
            payment = payment_of(last4)
            if payment in cleaned:
                return None, f"Two {noun}s have the same last 4 digits ({last4})."
            row, err = _clean_payment_row(given, payment_label(payment))
            if err:
                return None, err
            cleaned[payment] = row
    return cleaned, None


@blueprint.post("/api/settings")
@limiter.limit(AUTO_IMPORT_LIMIT)
def save():
    """Save the plan, payment methods and Gemini, and the YNAB connection.

    POST /api/settings {"plan_id": "...", "plan_name": "...", "payment_methods": {...},
                        "categorize": false}
    -> {"saved": True}

    YNAB accounts belong to a plan, so choosing another plan turns every wallet
    off (their password inputs are kept). With a wallet on, that needs
    "confirm_plan_change": true; without it nothing is saved:
    -> 409 {"error": "...", "plan_change": True}
    """
    user, error = auto_import.gmail_user()
    if error:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return error_response("Expected a JSON object.", 400)
    plan_id = str(body.get("plan_id") or "").strip()
    if not plan_id:
        return error_response("Choose a YNAB plan.", 400)
    payment_methods, validation_error = _validate_payment_methods(body.get("payment_methods"))
    if validation_error:
        return error_response(validation_error, 400)

    fields = {
        "plan_id": plan_id,
        "plan_name": str(body.get("plan_name") or "").strip() or plan_id,
        "payment_methods": payment_methods,
        # Turned on and off on /receipts. Written here too because a record from
        # when Grab was the only sender has no switch, just the mappings that
        # this save replaces.
        "receipt_senders": receipts.saved_senders(user),
        # Gemini categorizes what each import creates; only where the server can
        "categorize": config.CATEGORIZE_AVAILABLE and body.get("categorize") is True,
    }
    if user.get("plan_id") not in (None, "", plan_id):
        if auto_import.wallets_on(user) and body.get("confirm_plan_change") is not True:
            return error_response(
                "Changing the YNAB plan clears the account of every wallet on Auto-import,"
                " because accounts belong to a plan. Statements aren't imported until you"
                " choose accounts there again.",
                409,
                plan_change=True,
            )
        fields["mappings"] = {
            wallet_id: {**mapping, "account_id": "", "account_name": "", "enabled": False}
            for wallet_id, mapping in (user.get("mappings") or {}).items()
        }

    ynab_err = auto_import.rotate_ynab_refresh_token(user["sub"], user)
    if ynab_err:
        return ynab_err

    auto_import.save_and_switch(user, **fields)
    return jsonify({"saved": True})

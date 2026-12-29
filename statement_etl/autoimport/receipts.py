"""
ph-statement-import - Grab e-receipts: the emails Grab sends after each ride or
food order, imported into YNAB as one transaction per receipt.

Unlike a statement, a receipt isn't a PDF with a password. Each one says how it
was paid (GCash, GrabPay Wallet, or a card's last 4 digits), and the user maps
each of those to a YNAB account in the auto-import settings. Every sender's
receipts share those payment methods (payment_methods()); whose receipts are
read is saved apart from them (sender_enabled()).

runner.process_user() calls these, in its steps 3 and 4, before the statements:
    find_new_receipts(...)   - search Gmail for "Your Grab E-Receipt" emails since
                               the last check, oldest first, skipping emails
                               already in the run log
    process_receipt(...)     1. the email's text (HTML, no attachment)
                             2. parse it (grab.parse_receipt)
                             3. the YNAB account its payment method is mapped to
                             4. upload one transaction with no import_id, so YNAB
                                matches the statement's row onto it later, then
                                let Gemini pick its category if the user turned
                                that on (runner.categorize_created)
                             5. record the run, with its status and the YNAB
                                transaction it made

What happens when something fails, the same as for a statement email:
    - A receipt that can't be read (PARSE_ERROR) or whose payment method isn't
      in Settings (NO_WALLET) is recorded as that email's run, so it isn't
      tried again every 15 minutes, nor when the method is mapped later: the
      NO_WALLET message says to enter that one in YNAB by hand. A parser bug
      is a PARSE_ERROR too, so it never stops the statements in the same poll.
    - A method set to "Don't import" records nothing and uploads nothing.
    - YNAB busy (429) or down (5xx) raises and records nothing, so the next poll
      tries again. Any other YNAB error is recorded as YNAB_ERROR.

This module and runner.py use each other, so each imports the other as a module
and reads its names only inside functions, which is safe.

Logs: one line per run, with a hash of the user's Google ID, "grab" and the
status. Never the receipt's text, merchant, items, places, booking ID, email
address or a token.
"""

import json
import logging
from datetime import UTC, datetime

import ynab

from statement_etl import pipeline
from statement_etl.autoimport import gmail, runner, store
from statement_etl.parsers import grab
from statement_etl.parsers.common import StatementError
from statement_etl.ynab_api import client, format

log = logging.getLogger(__name__)

SOURCE_KEY = "grab"  # the run log's source for receipts
EMAIL_QUERY = 'from:no-reply@grab.com subject:"Your Grab E-Receipt"'
STEP_RECEIPT = "receipt"  # reading the email, shown on the page while it runs


def is_receipt_run(run: dict) -> bool:
    """Is this run (or the email a running import is on) a receipt, not a statement?

    {"source": "grab"} -> True; {"source": "gcash"} -> False
    """
    return run.get("source") == SOURCE_KEY


def payment_methods(user: dict) -> dict:
    """Which YNAB account each way of paying a receipt goes to, decrypted.

    {"payment_methods": <encrypted>}
    -> {"gcash": {"account_id": "...", "account_name": "GCash", "enabled": True},
        "card:1234": {"account_id": "...", "account_name": "BPI", "enabled": False}}

    The keys are grab.PAYMENT_GCASH, grab.PAYMENT_GRABPAY and grab.card_payment().
    A record not saved since Grab was the only sender has them as `grab_payments`.
    {} when the user never set any.
    """
    saved = user.get(store.PAYMENT_METHODS) or user.get(store.OLD_PAYMENT_METHODS)
    return json.loads(store.decrypt(saved)) if saved else {}


def sender_enabled(user: dict, sender: str) -> bool:
    """Has the user turned on receipts from this sender?

    ({"receipt_senders": {"grab": True}}, "grab") -> True
    ({"grab_payments": <encrypted, GCash on>}, "grab") -> True: a record from
        when Grab was the only sender, on if any payment method was
    ({"grab_payments": <encrypted, GCash on>}, "2c2p") -> False: no other
        sender is ever turned on for them
    """
    senders = user.get("receipt_senders")
    if senders is not None:
        return senders.get(sender) is True
    return sender == SOURCE_KEY and any_method_on(user)


def receipts_on(user: dict) -> bool:
    """Are any receipts read? A sender is on, and a payment method goes to an account."""
    return sender_enabled(user, SOURCE_KEY) and any_method_on(user)


def any_method_on(user: dict) -> bool:
    """Does at least one payment method go to a YNAB account?"""
    return any(method.get("enabled") for method in payment_methods(user).values())


def find_new_receipts(user: dict, gmail_token: str) -> list[str]:
    """Grab receipt emails that aren't in the run log yet, oldest first.

    find_new_receipts(user, "token") -> ["18c2f0a1b2"]
    [] without searching when Grab is off, or no payment method is turned on.
    """
    if not receipts_on(user):
        return []
    # As find_new_emails(): from a little before the last check
    since = (user.get("last_checked") or datetime.now(UTC)) - runner.SEARCH_OVERLAP
    messages = gmail.list_messages(gmail_token, EMAIL_QUERY, after=since)
    return [
        m["id"]
        for m in reversed(messages)  # Gmail lists the newest first
        if not store.run_exists(user["sub"], m["id"], SOURCE_KEY)
    ]


def process_receipt(
    user: dict,
    msg_id: str,
    gmail_token: str,
    ynab_token: str,
    progress: "runner.Progress",
) -> str | None:
    """Import one receipt into the account its payment method is mapped to and
    record the run; returns its status, or None for a method set to "Don't import".

    progress shows each step on the page as it starts (see runner.Progress).
    Raises, recording nothing, when Gmail or YNAB may work next time.
    """
    received_at = runner.email_received_at(gmail_token, msg_id)
    progress.next_email(received_at)
    result = {"created": 0, "skipped": 0, "message": ""}
    target = {"account_id": "", "account_name": "", "wallet": SOURCE_KEY, "wallet_name": "Grab"}
    status = _import_receipt(user, msg_id, gmail_token, ynab_token, result, target, progress)
    if status is None:
        return None

    # 5. Record the run, so this email isn't imported again
    store.write_run(
        user["sub"],
        msg_id,
        SOURCE_KEY,
        **target,
        status=status,
        received_at=received_at,
        step=progress.step,  # where it stopped, for a failed run
        duration_seconds=progress.seconds(),
        **result,
    )
    log.info("Auto-import run: user %s, %s, %s.", runner.user_id(user), SOURCE_KEY, status)
    return status


def _import_receipt(user, msg_id, gmail_token, ynab_token, result, target, progress) -> str | None:
    """Steps 1-4 of process_receipt(). Fills in `result` and `target` and returns
    the run's status, or None for a method set to "Don't import"."""
    # 1. The email (a Gmail error raises, so the next poll tries again)
    progress.report(STEP_RECEIPT, {})
    message = gmail.get_message(gmail_token, msg_id)

    # 2. Its text, parsed
    try:
        receipt = grab.parse_receipt(gmail.message_text(message))
    except StatementError as e:  # its message is written to be shown
        result["message"] = str(e)
        return runner.PARSE_ERROR
    except Exception as e:  # a bug, e.g. a layout we don't know: its text may hold the receipt's
        log.warning(
            "Auto-import: user %s, a Grab receipt couldn't be read (%s).",
            runner.user_id(user),
            type(e).__name__,
        )
        result["message"] = "The receipt couldn't be read."
        return runner.PARSE_ERROR

    # 3. The account for how it was paid
    label = grab.payment_label(receipt.payment)
    target["wallet_name"] = f"Grab · {label}"
    mapping = payment_methods(user).get(receipt.payment)
    if mapping is None:
        # Recorded and not tried again, so say what to do about this one
        result["message"] = (
            f"Paid with {label}, which has no YNAB account."
            " Choose one in Settings for future receipts, and enter this one in YNAB yourself."
        )
        return runner.NO_WALLET
    if mapping.get("enabled") is not True:
        return None  # "Don't import"
    target.update(account_id=mapping["account_id"], account_name=mapping.get("account_name", ""))

    # 4. Upload it, unapproved. A GrabPay receipt is already paid from the wallet.
    progress.report(pipeline.STEP_UPLOAD, {"count": 1})
    transaction = format.to_ynab_receipt(
        grab.to_transaction(receipt), cleared=receipt.payment == grab.PAYMENT_GRABPAY
    )
    try:
        uploaded = client.import_transactions(
            [transaction], mapping["account_id"], user["plan_id"], ynab_token
        )
    except ynab.ApiException as e:
        if runner.try_again_later(e):
            raise  # YNAB is busy or down: nothing recorded, so the next poll tries again
        result["message"] = f"{runner.safe_reason(e)}."
        return runner.YNAB_ERROR
    created = uploaded.transactions or []
    result["created"] = len(created)
    if created:  # which YNAB transaction this email became
        result.update(ynab_transaction_id=str(created[0].id), plan_id=user["plan_id"])
    runner.categorize_created(user, created, ynab_token, result, progress)
    return runner.OK

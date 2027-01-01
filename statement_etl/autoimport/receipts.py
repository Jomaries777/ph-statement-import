"""
ph-statement-import - receipts: the emails Grab, Green GSM, Apple and Maya send
after each purchase, imported into YNAB as one transaction per receipt.

Unlike a statement, a receipt isn't a PDF with a password. Each one says how it
was paid (GCash, GrabPay Wallet, or the last 4 digits of a card or a QR Ph
account), and the user maps
each of those to a YNAB account in Settings. Every sender's receipts share those
payment methods (payment_methods()); whose receipts are read is saved apart from
them (sender_enabled()).

To add a sender: write its parser (parsers/receipt.py), then add it to SENDERS.

runner.process_user() calls these, in its steps 3 and 4, before the statements:
    find_new_receipts(...)   - search Gmail for each turned-on sender's receipts
                               since the last check, oldest first, skipping
                               emails already in the run log
    process_receipt(...)     1. the email's text (HTML, no attachment)
                             2. parse it (Sender.parser); stop if another email
                                was for the same payment (Sender.repeats)
                             3. the YNAB account its payment method is mapped to
                             4. stop if the account already has it, from an
                                uploaded PDF (Sender.uploadable). Else upload one
                                transaction with no import_id, so YNAB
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
    - A second email for the same payment (SAME_PAYMENT) uploads nothing, also
      when the first one failed: its message already says what to do.
    - A receipt that's already in the account, and that no other run stands for
      (ALREADY_IN_YNAB), uploads nothing. Its run then stands for that entry, so
      a second email with the same payee, date and amount is added.
    - A method set to "Don't import" records nothing and uploads nothing.
    - YNAB busy (429) or down (5xx) raises and records nothing, so the next poll
      tries again. Any other YNAB error is recorded as YNAB_ERROR.

This module and runner.py use each other, so each imports the other as a module
and reads its names only inside functions, which is safe.

Logs: one line per run, with a hash of the user's Google ID, the sender's
key and the status. Never the receipt's text, merchant, items, places, booking ID, email
address or a token.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from types import ModuleType

import ynab

from statement_etl import pipeline
from statement_etl.autoimport import gmail, runner, store
from statement_etl.parsers import apple, grab, green_gsm, maya_receipt
from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import PAYMENT_GRABPAY, payment_label
from statement_etl.ynab_api import client, duplicates, format

log = logging.getLogger(__name__)

STEP_RECEIPT = "receipt"  # reading the email, shown on the page while it runs


@dataclass(frozen=True)
class Sender:
    """Someone whose receipts can be read."""

    key: str  # the run log's source, and the name of its switch: never change it
    name: str  # shown on the page
    about: str  # what its receipts are for, shown next to the name
    email_query: str  # the Gmail search: only its receipts, no other email
    parser: ModuleType  # has parse_receipt(text) and to_transaction(receipt)
    html_only: bool = False  # its plain text isn't plain: read the HTML part
    repeats: bool = False  # one payment can come in two emails, with the same reference
    uploadable: bool = False  # its emails can also be uploaded as a PDF (parsers/receipt_pdf.py)


GRAB = Sender(
    key=grab.SOURCE,
    name="Grab",
    about="rides and food",
    email_query='from:no-reply@grab.com subject:"Your Grab E-Receipt"',
    parser=grab,
    uploadable=True,
)
GREEN_GSM = Sender(
    key=green_gsm.SOURCE,
    name="Green GSM",
    about="rides",
    # 2C2P sends other shops' receipts too, and "Your payment has been voided"
    email_query='from:noreply@2c2p.com subject:"payment to green and smart mobility"',
    parser=green_gsm,
    html_only=True,
    uploadable=True,
)
APPLE = Sender(
    key=apple.SOURCE,
    name="Apple",
    about="subscriptions and App Store",
    # Apple's other emails, like "Your Subscription is Confirmed", show prices but aren't charges
    email_query=(
        "from:no_reply@email.apple.com "
        'subject:("Your receipt from Apple" OR "Your invoice from Apple")'
    ),
    parser=apple,
    html_only=True,
)
MAYA = Sender(
    key=maya_receipt.SOURCE,
    name="Maya",
    about="shops paid through Maya",
    # Not "Failed payment", "Voided payment" or statements. Gmail also looks in the
    # sender's name, so this finds the ones that come through Apple's Hide My Email.
    email_query='from:noreply@maya.ph subject:"Successful payment"',
    parser=maya_receipt,
    html_only=True,
    repeats=True,
)
SENDERS = {s.key: s for s in (GRAB, GREEN_GSM, APPLE, MAYA)}  # as listed on the page


def is_receipt_run(run: dict) -> bool:
    """Is this run (or the email a running import is on) a receipt, not a statement?

    {"source": "grab"} -> True; {"source": "gcash"} -> False
    """
    return run.get("source") in SENDERS


def payment_methods(user: dict) -> dict:
    """Which YNAB account each way of paying a receipt goes to, decrypted.

    {"payment_methods": <encrypted>}
    -> {"gcash": {"account_id": "...", "account_name": "GCash", "enabled": True},
        "card:1234": {"account_id": "...", "account_name": "BPI", "enabled": False}}

    The keys are PAYMENT_GCASH, PAYMENT_GRABPAY, card_payment() and
    qrph_payment() of parsers/receipt.py.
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
    ({"grab_payments": <encrypted, GCash on>}, "green_gsm") -> False: no other
        sender is ever turned on for them
    """
    senders = user.get("receipt_senders")
    if senders is not None:
        return senders.get(sender) is True
    return sender == GRAB.key and any_method_on(user)


def saved_senders(user: dict) -> dict[str, bool]:
    """The user's switches, for a save that changes only some of them.

    {"receipt_senders": {"grab": True}}            -> {"grab": True}
    {"grab_payments": <encrypted, GCash on>}       -> {"grab": True}
    settings that can't be read, or none           -> {"grab": False}
    """
    senders = user.get("receipt_senders")
    if senders is not None:
        return dict(senders)
    try:
        return {GRAB.key: sender_enabled(user, GRAB.key)}
    except (store.DecryptError, ValueError):
        return {GRAB.key: False}


def receipts_on(user: dict) -> bool:
    """Are any receipts read? A sender is on, and a payment method goes to an account."""
    return any(sender_enabled(user, key) for key in SENDERS) and any_method_on(user)


def any_method_on(user: dict) -> bool:
    """Does at least one payment method go to a YNAB account?"""
    return any(method.get("enabled") for method in payment_methods(user).values())


def reference_hash(sender: Sender, reference: str) -> str:
    """A receipt's reference as the run log keeps it, to recognize a second email.

    One way: Maya's references are long random codes, so the hash can't be
    turned back into one, and it says nothing about the purchase.
    """
    return hashlib.sha256(f"{sender.key}:{reference}".encode()).hexdigest()


def find_new_receipts(user: dict, gmail_token: str) -> list[tuple[Sender, str]]:
    """Receipt emails that aren't in the run log yet, oldest first per sender.

    find_new_receipts(user, "token") -> [(GRAB, "18c2f0a1b2")]
    Only senders that are on are searched, and none if no payment method is.
    """
    if not receipts_on(user):
        return []
    # As find_new_emails(): from a little before the last check
    since = (user.get("last_checked") or datetime.now(UTC)) - runner.SEARCH_OVERLAP
    return [
        (sender, m["id"])
        for sender in SENDERS.values()
        if sender_enabled(user, sender.key)
        # Gmail lists the newest first
        for m in reversed(gmail.list_messages(gmail_token, sender.email_query, after=since))
        if not store.run_exists(user["sub"], m["id"], sender.key)
    ]


def process_receipt(
    user: dict,
    sender: Sender,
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
    target = {
        "account_id": "",
        "account_name": "",
        "wallet": sender.key,
        "wallet_name": sender.name,
    }
    status = _import_receipt(
        user, sender, msg_id, gmail_token, ynab_token, result, target, progress
    )
    if status is None:
        return None

    # 5. Record the run, so this email isn't imported again
    store.write_run(
        user["sub"],
        msg_id,
        sender.key,
        **target,
        status=status,
        received_at=received_at,
        step=progress.step,  # where it stopped, for a failed run
        duration_seconds=progress.seconds(),
        **result,
    )
    log.info("Auto-import run: user %s, %s, %s.", runner.user_id(user), sender.key, status)
    return status


def _import_receipt(
    user, sender, msg_id, gmail_token, ynab_token, result, target, progress
) -> str | None:
    """Steps 1-4 of process_receipt(). Fills in `result` and `target` and returns
    the run's status, or None for a method set to "Don't import"."""
    # 1. The email (a Gmail error raises, so the next poll tries again)
    progress.report(STEP_RECEIPT, {})
    message = gmail.get_message(gmail_token, msg_id)

    # 2. Its text, parsed
    try:
        text = gmail.html_text(message) if sender.html_only else gmail.message_text(message)
        receipt = sender.parser.parse_receipt(text)
    except StatementError as e:  # its message is written to be shown
        result["message"] = str(e)
        return runner.PARSE_ERROR
    except Exception as e:  # a bug, e.g. a layout we don't know: its text may hold the receipt's
        log.warning(
            "Auto-import: user %s, a %s receipt couldn't be read (%s).",
            runner.user_id(user),
            sender.name,
            type(e).__name__,
        )
        result["message"] = "The receipt couldn't be read."
        return runner.PARSE_ERROR

    # 3. The account for how it was paid, unless another email had this payment
    label = payment_label(receipt.payment)
    target["wallet_name"] = f"{sender.name} · {label}"
    if sender.repeats:
        reference = reference_hash(sender, receipt.booking_id)
        if store.reference_seen(user["sub"], reference):
            result["message"] = "Same payment as another email, so it wasn't added again."
            return runner.SAME_PAYMENT
        result["reference_hash"] = reference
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
        sender.parser.to_transaction(receipt), cleared=receipt.payment == PAYMENT_GRABPAY
    )
    try:
        if sender.uploadable:
            entry = _entry_made_by_hand(user, transaction, mapping["account_id"], ynab_token)
            if entry:
                result.update(ynab_transaction_id=str(entry.id), plan_id=user["plan_id"])
                result["message"] = (
                    "YNAB already had an entry with this payee, date and amount, so it wasn't"
                    " added again. If this is a second purchase, enter it in YNAB yourself."
                )
                return runner.ALREADY_IN_YNAB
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


def _entry_made_by_hand(user: dict, transaction: dict, account_id: str, ynab_token: str):
    """The account's entry for this receipt that no email made, or None.

    The user uploaded the receipt's PDF, or typed it in YNAB. An entry another
    email made is another purchase: two equal rides on one day are both added.
    """
    found = duplicates.same_receipts(transaction, account_id, user["plan_id"], ynab_token)
    return next((t for t in found if not store.receipt_entry_seen(user["sub"], str(t.id))), None)

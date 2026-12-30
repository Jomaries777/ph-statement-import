"""
ph-statement-import - what the receipt parsers share (grab.py, green_gsm.py,
apple.py, maya_receipt.py).

A receipt parser reads one email's text into a Receipt, or raises a
StatementError whose message is shown to the user. This has the Receipt, the
payment keys, and helpers to cut fields out of the text:

    normalise(text)       - entities and whitespace, so every email reads the same
    find(...)             - the text after a known label
    to_total(), parse_date()
    payment_key("1234")   -> "card:1234", what Settings maps to a YNAB account
    payment_label("card:1234") -> "Card ending 1234", for showing it
    qrph_payment("1234")  -> "qrph:1234", an account that paid by QR Ph
    to_transaction(...)   - the Receipt as a neutral Transaction (transaction.py)

The same card has the same key whoever the receipt is from, so it's set up once.
What was bought isn't read: the YNAB memo is left blank, and the email has it.
"""

import html
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from statement_etl.parsers.common import StatementError
from statement_etl.transaction import Transaction

PAYMENT_GCASH = "gcash"
PAYMENT_GRABPAY = "grabpay"
CARD_PREFIX = "card:"
QRPH_PREFIX = "qrph:"

# What a receipt prints as its payment method -> payment key.
PAYMENT_KEYS = {"GCash": PAYMENT_GCASH, "GrabPay Wallet": PAYMENT_GRABPAY}
# The other way round, for showing a key in words.
PAYMENT_LABELS = {PAYMENT_GCASH: "GCash", PAYMENT_GRABPAY: "GrabPay Wallet"}

AMOUNT = r"([\d,]+\.\d{2})"


@dataclass(frozen=True)
class Receipt:
    """One receipt.

    Receipt(kind="ride", booking_id="A-A1RIDE0000001AV", date=date(2026, 12, 3),
            total=Decimal("210.00"), payment="grabpay")
    """

    kind: str  # e.g. "food", "ride" or "purchase"
    booking_id: str  # the sender's own number for it
    date: date  # the local (Manila) date printed on it
    total: Decimal  # pesos paid
    payment: str  # a key from payment_key(), card_payment() or qrph_payment()
    payee: str = ""  # the shop, for a sender whose receipts are from many


# =============================================================================
# PAYMENT METHODS
# =============================================================================


def card_payment(last4: str) -> str:
    """The payment key for a card.

    "1234" -> "card:1234"
    """
    return CARD_PREFIX + last4


def qrph_payment(last4: str) -> str:
    """The payment key for a wallet or bank account that paid by QR Ph.

    "1234" -> "qrph:1234"
    """
    return QRPH_PREFIX + last4


def is_known_payment(payment: str) -> bool:
    """Is this a payment key the app has a name for, and not just what was printed?

    "gcash", "card:1234" -> True; "Cash" -> False
    """
    return payment in PAYMENT_LABELS or payment.startswith((CARD_PREFIX, QRPH_PREFIX))


def payment_label(payment: str) -> str:
    """A payment key in words; a key that is not known is returned as it is.

    "gcash" -> "GCash"        "card:1234" -> "Card ending 1234"        "Cash" -> "Cash"
    """
    if payment in PAYMENT_LABELS:
        return PAYMENT_LABELS[payment]
    if payment.startswith(CARD_PREFIX):
        return f"Card ending {payment[len(CARD_PREFIX) :]}"
    if payment.startswith(QRPH_PREFIX):
        return f"QR Ph account ending {payment[len(QRPH_PREFIX) :]}"
    return payment


def payment_key(label: str) -> str:
    """The payment key for a label printed on a receipt.

    "GrabPay Wallet" -> "grabpay"      "1234" -> "card:1234"      "Cash" -> "Cash"
    """
    if label in PAYMENT_KEYS:
        return PAYMENT_KEYS[label]
    if re.fullmatch(r"\d{4}", label):
        return card_payment(label)
    return label


# =============================================================================
# FIELDS - `sender` ("Grab") starts the error the user sees
# =============================================================================


def normalise(text: str) -> str:
    """Unescape HTML entities and collapse whitespace.

    "Diner &amp;  Grill\\n" -> "Diner & Grill"
    """
    return " ".join(html.unescape(text).split())


def find(sender: str, pattern: str, text: str, what: str) -> re.Match[str]:
    """The first match of pattern in text, or a StatementError naming what is missing."""
    match = re.search(pattern, text)
    if not match:
        raise StatementError(f"{sender} receipt: no {what} found")
    return match


def to_amount(text: str) -> Decimal:
    """Pesos from printed text.

    "1,250.00" -> Decimal("1250.00")
    """
    return Decimal(text.replace(",", ""))


def to_total(sender: str, text: str) -> Decimal:
    """The receipt's total in pesos; a total of zero is a StatementError, as
    there is nothing to import.

    "1,250.00" -> Decimal("1250.00")        "0.00" -> StatementError
    """
    total = to_amount(text)
    if total <= 0:
        raise StatementError(f"{sender} receipt: the total is 0.00, so there's nothing to import")
    return total


def parse_date(sender: str, text: str, date_format: str, what: str) -> date:
    """A printed date, or a StatementError.

    ("Grab", "09 Dec 26", "%d %b %y", "pick-up date") -> date(2026, 12, 9)
    """
    try:
        return datetime.strptime(text, date_format).date()
    except ValueError:
        raise StatementError(f"{sender} receipt: could not read the {what} {text!r}") from None


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt, source: str, payee: str) -> Transaction:
    """The Receipt as a neutral Transaction: an outflow, with the sender's number as its key.

    (Receipt(ride, "A-A1RIDE0000001AV", 2026-12-03, 210.00, ...), "grab", "Grab")
        -> Transaction(source="grab", key="A-A1RIDE0000001AV", payee="Grab",
                       amount=Decimal("-210.00"), memo=None)

    The memo stays blank, also after a statement row matches the receipt
    (intent/receipts/spec.md); the email says what was bought.
    """
    return Transaction(
        source=source,
        key=receipt.booking_id,
        date=receipt.date,
        payee=payee,
        amount=-receipt.total,
    )

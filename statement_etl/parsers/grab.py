"""
ph-statement-import - Grab e-receipt parser (food and rides).

Parse the text of a "Your Grab E-Receipt" email. Unlike the other sources this
reads an email's text, not a PDF: Grab sends no attachment, and the receipt is
the email itself. autoimport/gmail.py message_text() gives that text.

Output (a Receipt, one per email):
    kind        - "food" or "ride"
    booking_id  - e.g. "A-A1RIDE0000001AV"
    date        - the local (Manila) date printed on the receipt
    total       - pesos paid, e.g. Decimal("225.00")
    payment     - a key: "gcash", "grabpay", "card:1234", or the printed label
                  (e.g. "Cash") when it is none of those
    details     - memo text, e.g. "Standard | Taxi ride, 2.18 km"

to_transaction() turns a Receipt into a neutral Transaction (transaction.py).
payment_label() turns a payment key back into words, e.g. "Card ending 1234".

How it works:
    1. Normalise - unescape HTML entities and collapse whitespace, so
                   text/plain and tag-stripped HTML read the same  (normalise)
    2. Kind      - "Hope you enjoyed your food!" or "your ride!"   (parse_receipt)
    3. Fields    - booking id, date, total, payment and details    (parse_food,
                   are cut out of the text between known labels     parse_ride)

Grab is not in sources.py, which lists PDF statements; the email import wires
it up separately.

Usage:
    python -m statement_etl.parsers.grab receipt.txt
"""

import argparse
import html
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from statement_etl.parsers.common import StatementError
from statement_etl.transaction import Transaction

# =============================================================================
# RECEIPT SETTINGS - Grab-specific; change these if the email wording changes
# =============================================================================

SOURCE = "grab"
KIND_FOOD = "food"
KIND_RIDE = "ride"
PAYEES = {KIND_FOOD: "GrabFood", KIND_RIDE: "Grab"}

PAYMENT_GCASH = "gcash"
PAYMENT_GRABPAY = "grabpay"
CARD_PREFIX = "card:"

# What the receipt prints after "Paid by" / "Payment Method:" -> payment key.
PAYMENT_KEYS = {"GCash": PAYMENT_GCASH, "GrabPay Wallet": PAYMENT_GRABPAY}
# The other way round, for showing a key in words.
PAYMENT_LABELS = {PAYMENT_GCASH: "GCash", PAYMENT_GRABPAY: "GrabPay Wallet"}

MEMO_LIMIT = 200  # YNAB's memo limit
MEMO_ELLIPSIS = "…"

AMOUNT = r"([\d,]+\.\d{2})"
FOOD_DATE_FORMAT = "%d %b %y"  # "12 Dec 26"
RIDE_DATE_FORMAT = "%d %B %Y"  # "06 December 2026"
# One payment: "GrabPay Wallet 225.00" or "1234 363.00" (a label is words or 4 digits).
PAYMENT_PAIR = re.compile(rf"\s*([A-Za-z][A-Za-z ]*?|\d{{4}})\s+{AMOUNT}(?!\d)")


# =============================================================================
# PAYMENT METHODS
# =============================================================================


def card_payment(last4: str) -> str:
    """The payment key for a card.

    "1234" -> "card:1234"
    """
    return CARD_PREFIX + last4


def payment_label(payment: str) -> str:
    """A payment key in words; a key that is not known is returned as it is.

    "gcash" -> "GCash"        "card:1234" -> "Card ending 1234"        "Cash" -> "Cash"
    """
    if payment in PAYMENT_LABELS:
        return PAYMENT_LABELS[payment]
    if payment.startswith(CARD_PREFIX):
        return f"Card ending {payment[len(CARD_PREFIX) :]}"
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
# PARSE
# =============================================================================


@dataclass(frozen=True)
class Receipt:
    """One Grab e-receipt.

    Receipt(kind="ride", booking_id="A-A1RIDE0000001AV", date=date(2026, 12, 6),
            total=Decimal("225.00"), payment="grabpay",
            details="Standard | Taxi ride, 2.18 km")
    """

    kind: str  # "food" or "ride"
    booking_id: str
    date: date
    total: Decimal
    payment: str  # a key from payment_key()
    details: str  # memo text before the Grab Ref


def normalise(text: str) -> str:
    """Unescape HTML entities and collapse whitespace.

    "Steaks &amp;  Wings\\n" -> "Steaks & Wings"
    """
    return " ".join(html.unescape(text).split())


def find(pattern: str, text: str, what: str) -> re.Match[str]:
    """The first match of pattern in text, or a StatementError naming what is missing."""
    match = re.search(pattern, text)
    if not match:
        raise StatementError(f"Grab receipt: no {what} found")
    return match


def to_amount(text: str) -> Decimal:
    """Pesos from printed text.

    "1,250.00" -> Decimal("1250.00")
    """
    return Decimal(text.replace(",", ""))


def to_total(text: str) -> Decimal:
    """The receipt's total in pesos; a total of zero is a StatementError, as
    there is nothing to import.

    "1,250.00" -> Decimal("1250.00")        "0.00" -> StatementError
    """
    total = to_amount(text)
    if total <= 0:
        raise StatementError("Grab receipt: the total is 0.00, so there's nothing to import")
    return total


def parse_date(text: str, date_format: str, what: str) -> date:
    """A printed date, or a StatementError.

    ("12 Dec 26", "%d %b %y") -> date(2026, 12, 12)
    """
    try:
        return datetime.strptime(text, date_format).date()
    except ValueError:
        raise StatementError(f"Grab receipt: could not read the {what} {text!r}") from None


def parse_receipt(text: str) -> Receipt:
    """Read a Grab e-receipt email's text.

    FOOD text -> Receipt(kind="food", booking_id="A-A1FOOD0000001AV", ...)
    Anything else that is not a food or ride receipt raises StatementError.
    """
    text = normalise(text)
    if "Hope you enjoyed your food!" in text:
        return parse_food(text)
    if "Hope you enjoyed your ride!" in text:
        return parse_ride(text)
    raise StatementError("Not a Grab food or ride receipt")


def parse_food(text: str) -> Receipt:
    """A GrabFood receipt, from normalised text.

    Pick-up time: 12 Dec 26 11:46 +0800 -> date 2026-12-12 (the printed local date)
    """
    booking_id = find(r"Booking code (\S+)", text, "booking code").group(1)
    picked_up = find(r"Pick-up time: (\d{1,2} \w{3} \d{2})(?!\d)", text, "pick-up time").group(1)
    total = find(rf"TOTAL \(INCL\. TAX\) ₱\s*{AMOUNT}", text, "total").group(1)
    payment = find(r"Payment Method: (.+?) Description:", text, "payment method").group(1)
    place = find(r"Pick up location: (.+?) Drop off location", text, "pick up location").group(1)
    items = find(r"Description: Amount: (.+?) Subtotal", text, "items").group(1)
    items = " ".join(re.sub(r"₱\s*[\d,]+\.\d{2}", "", items).split())
    return Receipt(
        kind=KIND_FOOD,
        booking_id=booking_id,
        date=parse_date(picked_up, FOOD_DATE_FORMAT, "pick-up date"),
        total=to_total(total),
        payment=payment_key(payment),
        details=f"{place}: {items}",
    )


def parse_ride(text: str) -> Receipt:
    """A Grab ride receipt, from normalised text.

    "Grab E-Receipt Standard | Taxi Hope you enjoyed ... Your Trip 2.18 km"
        -> details "Standard | Taxi ride, 2.18 km"
    """
    booking_id = find(r"Booking ID: (\S+)", text, "booking ID").group(1)
    picked_up = find(r"Picked up on (\d{1,2} \w+ \d{4})", text, "pick-up date").group(1)
    total = to_total(find(rf"Total Paid ₱\s*{AMOUNT}", text, "total").group(1))
    ride_type = find(r"Grab E-Receipt (.+?) Hope you enjoyed", text, "ride type").group(1)
    details = f"{ride_type} ride"
    distance = re.search(r"Your Trip ([\d.]+) km", text)
    if distance:
        details += f", {distance.group(1)} km"
    return Receipt(
        kind=KIND_RIDE,
        booking_id=booking_id,
        date=parse_date(picked_up, RIDE_DATE_FORMAT, "pick-up date"),
        total=total,
        payment=parse_ride_payment(text, total),
        details=details,
    )


def parse_ride_payment(text: str, total: Decimal) -> str:
    """The payment key from the "<label> <amount>" pairs right after "Paid by".

    The receipt's total says where the pairs end: they are read one after
    another until their amounts add up to the total, and the text after that
    (footer, trip details) is ignored. Any label is kept, known or not.

    ("Paid by GrabPay Wallet 225.00 Learn more ...", 225.00) -> "grabpay"
    ("Paid by GrabPay Wallet 100.00 1234 125.00", 225.00)    -> StatementError (two methods)
    ("Paid by GCash 100.00 Your Trip 2.18 km", 225.00)        -> StatementError (no match)
    ("Paid by Learn more", 0.00)                              -> StatementError (none)
    """
    start = find(r"Paid by ", text, "payment method").end()
    labels: list[str] = []
    paid = Decimal(0)
    while paid < total and (match := PAYMENT_PAIR.match(text, start)):
        labels.append(match.group(1))
        paid += to_amount(match.group(2))
        start = match.end()
    if not labels:
        raise StatementError('Grab receipt: no payment method after "Paid by"')
    if paid != total:
        raise StatementError("Grab receipt: the payment amounts do not add up to the total")
    if len(labels) > 1:
        raise StatementError(
            f"Grab receipt: paid with more than one payment method ({len(labels)}); "
            "split payments are not supported"
        )
    return payment_key(labels[0])


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt) -> Transaction:
    """The Receipt as a neutral Transaction: an outflow, with the booking ID as its key.

    Receipt(ride, "A-A1RIDE0000001AV", 2026-12-06, 225.00, ...)
        -> Transaction(source="grab", key="A-A1RIDE0000001AV", payee="Grab",
                       amount=Decimal("-225.00"),
                       memo="Standard | Taxi ride, 2.18 km · Grab Ref: A-A1RIDE0000001AV")

    The memo is at most 200 characters: a long details is shortened with "…",
    never the Grab Ref, which finds the row again.
    """
    ref = f" · Grab Ref: {receipt.booking_id}"
    details = receipt.details
    if len(details) + len(ref) > MEMO_LIMIT:
        details = details[: MEMO_LIMIT - len(ref) - len(MEMO_ELLIPSIS)].rstrip() + MEMO_ELLIPSIS
    return Transaction(
        source=SOURCE,
        key=receipt.booking_id,
        date=receipt.date,
        payee=PAYEES[receipt.kind],
        amount=-receipt.total,
        memo=details + ref,
    )


def main(argv: list[str] | None = None) -> int:
    """Print the Receipt read from a text file.

    python -m statement_etl.parsers.grab receipt.txt
    """
    parser = argparse.ArgumentParser(description="Parse a Grab e-receipt's text.")
    parser.add_argument("text_file", type=Path, help="the receipt email's text")
    args = parser.parse_args(argv)
    try:
        print(parse_receipt(args.text_file.read_text(encoding="utf-8")))
    except StatementError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

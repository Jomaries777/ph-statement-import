"""
ph-statement-import - Grab e-receipt parser (food and rides).

Parse the text of a "Your Grab E-Receipt" email. Unlike the other sources this
reads an email's text, not a PDF: Grab sends no attachment, and the receipt is
the email itself. autoimport/gmail.py message_text() gives that text.

The same email saved as a PDF has the same words in another order, so a ride
has its own parse_ride_pdf(). parsers/receipt_pdf.py opens the PDF and puts
food's two columns back in the email's order for parse_receipt().

Output (a Receipt, one per email; parsers/receipt.py):
    kind        - "food" or "ride"
    booking_id  - e.g. "A-A1RIDE0000001AV"
    date        - the local (Manila) date printed on the receipt
    total       - pesos paid, e.g. Decimal("210.00")
    payment     - a key: "gcash", "grabpay", "card:1234", or the printed label
                  (e.g. "Cash") when it is none of those

to_transaction() turns a Receipt into a neutral Transaction (transaction.py).

How it works:
    1. Normalise - unescape HTML entities and collapse whitespace, so
                   text/plain and tag-stripped HTML read the same  (normalise)
    2. Kind      - "Hope you enjoyed your food!" or "your ride!"   (parse_receipt)
    3. Fields    - booking id, date, total and payment are cut     (parse_food,
                   out of the text between known labels             parse_ride)

What was bought (the restaurant, the items, the route) isn't read: the YNAB
memo is left blank, and the email has it.

Grab is not in sources.py, which lists PDF statements; the email import wires
it up separately.

Usage:
    python -m statement_etl.parsers.grab receipt.txt
"""

import argparse
import re
import sys
from decimal import Decimal
from pathlib import Path

from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import (
    AMOUNT,
    Receipt,
    find,
    normalise,
    parse_date,
    payment_key,
    to_amount,
    to_total,
)
from statement_etl.parsers.receipt import to_transaction as receipt_transaction
from statement_etl.transaction import Transaction

# =============================================================================
# RECEIPT SETTINGS - Grab-specific; change these if the email wording changes
# =============================================================================

SOURCE = "grab"
SENDER = "Grab"  # starts each error message
KIND_FOOD = "food"
KIND_RIDE = "ride"

FOOD_GREETING = "Hope you enjoyed your food!"
RIDE_GREETING = "Hope you enjoyed your ride!"
PAYEES = {KIND_FOOD: "GrabFood", KIND_RIDE: "Grab"}

FOOD_DATE_FORMAT = "%d %b %y"  # "09 Dec 26"
RIDE_DATE_FORMAT = "%d %B %Y"  # "03 December 2026"
# One payment: "GrabPay Wallet 210.00" or "1234 355.00" (a label is words or 4 digits).
PAYMENT_PAIR = re.compile(rf"\s*([A-Za-z][A-Za-z ]*?|\d{{4}})\s+{AMOUNT}(?!\d)")


# =============================================================================
# PARSE
# =============================================================================


def parse_receipt(text: str) -> Receipt:
    """Read a Grab e-receipt email's text.

    FOOD text -> Receipt(kind="food", booking_id="A-A1FOOD0000001AV", ...)
    Anything else that is not a food or ride receipt raises StatementError.
    """
    text = normalise(text)
    if FOOD_GREETING in text:
        return parse_food(text)
    if RIDE_GREETING in text:
        return parse_ride(text)
    raise StatementError("Not a Grab food or ride receipt")


def parse_food(text: str) -> Receipt:
    """A GrabFood receipt, from normalised text.

    Pick-up time: 09 Dec 26 10:30 +0800 -> date 2026-12-09 (the printed local date)
    """
    booking_id = find(SENDER, r"Booking code (\S+)", text, "booking code").group(1)
    picked_up = find(
        SENDER, r"Pick-up time: (\d{1,2} \w{3} \d{2})(?!\d)", text, "pick-up time"
    ).group(1)
    total = find(SENDER, rf"TOTAL \(INCL\. TAX\) ₱\s*{AMOUNT}", text, "total").group(1)
    payment = find(SENDER, r"Payment Method: (.+?) Description:", text, "payment method").group(1)
    return Receipt(
        kind=KIND_FOOD,
        booking_id=booking_id,
        date=parse_date(SENDER, picked_up, FOOD_DATE_FORMAT, "pick-up date"),
        total=to_total(SENDER, total),
        payment=payment_key(payment),
    )


def parse_ride(text: str) -> Receipt:
    """A Grab ride receipt, from normalised text.

    Picked up on 03 December 2026 -> date 2026-12-03
    """
    booking_id = find(SENDER, r"Booking ID: (\S+)", text, "booking ID").group(1)
    picked_up = find(SENDER, r"Picked up on (\d{1,2} \w+ \d{4})", text, "pick-up date").group(1)
    total = to_total(SENDER, find(SENDER, rf"Total Paid ₱\s*{AMOUNT}", text, "total").group(1))
    return Receipt(
        kind=KIND_RIDE,
        booking_id=booking_id,
        date=parse_date(SENDER, picked_up, RIDE_DATE_FORMAT, "pick-up date"),
        total=total,
        payment=parse_ride_payment(text, total),
    )


def parse_ride_payment(text: str, total: Decimal) -> str:
    """The payment key from the "<label> <amount>" pairs right after "Paid by".

    The receipt's total says where the pairs end: they are read one after
    another until their amounts add up to the total, and the text after that
    (footer, trip details) is ignored. Any label is kept, known or not.

    ("Paid by GrabPay Wallet 210.00 Learn more ...", 210.00) -> "grabpay"
    ("Paid by GrabPay Wallet 100.00 1234 110.00", 210.00)    -> StatementError (two methods)
    ("Paid by GCash 100.00 Your Trip 3.40 km", 210.00)        -> StatementError (no match)
    ("Paid by Learn more", 0.00)                              -> StatementError (none)
    """
    start = find(SENDER, r"Paid by ", text, "payment method").end()
    pairs: list[tuple[str, Decimal]] = []
    paid = Decimal(0)
    while paid < total and (match := PAYMENT_PAIR.match(text, start)):
        pairs.append((match.group(1), to_amount(match.group(2))))
        paid += pairs[-1][1]
        start = match.end()
    return one_payment(pairs, total)


def one_payment(pairs: list[tuple[str, Decimal]], total: Decimal) -> str:
    """The payment key, when one method paid the whole total.

    ([("GCash", 210.00)], 210.00)                     -> "gcash"
    ([("GCash", 100.00), ("1234", 110.00)], 210.00)   -> StatementError
    """
    labels = [label for label, _amount in pairs]
    paid = sum(amount for _label, amount in pairs)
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


def parse_ride_pdf(lines: list[str]) -> Receipt:
    """A Grab ride receipt from the lines of its email saved as a PDF.

    There the total is above its label, and the passenger's name is between
    "Passenger Paid by" and the payment method:

        ₱210.00 / Total Paid / ... / Total Paid 210.00 / Passenger Paid by /
        Juan Dela Cruz / GCash 210.00 / Profile
    """
    text = normalise(" ".join(lines))
    booking_id = find(SENDER, r"Booking ID: (\S+)", text, "booking ID").group(1)
    picked_up = find(SENDER, r"Picked up on (\d{1,2} \w+ \d{4})", text, "pick-up date").group(1)
    total = to_total(SENDER, find(SENDER, rf"₱\s*{AMOUNT} Total Paid\b", text, "total").group(1))
    breakdown = find(SENDER, rf"\bTotal Paid {AMOUNT}(?!\d)", text, "total in the breakdown")
    if to_amount(breakdown.group(1)) != total:
        raise StatementError(f"{SENDER} receipt: its two totals are different")

    # Only a line that is a payment is read: the name's line is skipped
    pairs = []
    start = next((n for n, line in enumerate(lines) if line.endswith("Paid by")), len(lines))
    for line in lines[start + 1 :]:
        if line == "Profile":
            break
        if match := PAYMENT_PAIR.fullmatch(line):
            pairs.append((match.group(1), to_amount(match.group(2))))
    return Receipt(
        kind=KIND_RIDE,
        booking_id=booking_id,
        date=parse_date(SENDER, picked_up, RIDE_DATE_FORMAT, "pick-up date"),
        total=total,
        payment=one_payment(pairs, total),
    )


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt) -> Transaction:
    """The Receipt as a neutral Transaction, with the payee for its kind.

    Receipt(ride, "A-A1RIDE0000001AV", 2026-12-03, 210.00, ...)
        -> Transaction(source="grab", key="A-A1RIDE0000001AV", payee="Grab",
                       amount=Decimal("-210.00"), memo=None)
    """
    return receipt_transaction(receipt, SOURCE, PAYEES[receipt.kind])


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

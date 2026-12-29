"""
ph-statement-import - Green GSM ride receipt parser (emails sent by 2C2P).

Parse the text of 2C2P's "RECEIPT FOR YOUR PAYMENT TO GREEN AND SMART MOBILITY
PHILIPPINES INC." email. 2C2P handles the payments of many shops, so a receipt
for any other shop is refused.

The email's plain text is really HTML, twice, so the text to give this is
autoimport/gmail.py html_text(): the HTML part with its tags out.

Output (a Receipt, one per email; parsers/receipt.py):
    kind        - "ride"
    booking_id  - the Transaction Reference, e.g. "1000000001"
    date        - the local (Manila) date printed on the receipt
    total       - pesos paid, e.g. Decimal("150.00")
    payment     - "card:1234", or the printed name (e.g. "Cash") if it's not a card

Where the ride went isn't in the email. The YNAB memo is left blank.
"""

import re

from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import (
    AMOUNT,
    Receipt,
    card_payment,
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
# RECEIPT SETTINGS - change these if the email wording changes
# =============================================================================

SOURCE = "green_gsm"
SENDER = "Green GSM"  # starts each error message
PAYEE = "Green GSM"
KIND_RIDE = "ride"
MERCHANT = "GREEN AND SMART MOBILITY PHILIPPINES INC."
CURRENCY = "PHP"

DATE_FORMAT = "%d-%b-%Y"  # "05-Dec-2026"
MASKED_CARD = re.compile(r"[X*][ -]?(\d{4})$")  # "Visa 400000XXXXXX1234"


# =============================================================================
# PARSE
# =============================================================================


def parse_receipt(text: str) -> Receipt:
    """Read a Green GSM receipt email's text.

    "... You made a payment of 150.00 PHP to GREEN AND SMART MOBILITY PHILIPPINES INC. ..."
        -> Receipt(kind="ride", booking_id="1000000001", total=Decimal("150.00"), ...)
    Another shop, another currency or a missing field raises StatementError.
    """
    text = normalise(text)
    paid = find(SENDER, rf"You made a payment of {AMOUNT} ([A-Z]{{3}}) to ", text, "payment")
    if not text.startswith(MERCHANT, paid.end()):
        raise StatementError("Not a Green GSM receipt: the payment is to another shop")
    if paid.group(2) != CURRENCY:
        raise StatementError(f"{SENDER} receipt: paid in {paid.group(2)}, not in pesos")
    total = to_total(SENDER, paid.group(1))
    printed_total = find(SENDER, rf"\bTotal {AMOUNT} {CURRENCY}\b", text, "total").group(1)
    if to_amount(printed_total) != total:
        raise StatementError(f"{SENDER} receipt: the amount paid and the total are different")
    reference = find(SENDER, r"Transaction Reference: (\d+)", text, "transaction reference")
    printed = find(
        SENDER, r"Transaction Date/Time ?: (\d{1,2}-\w{3}-\d{4})\b", text, "transaction date"
    )
    return Receipt(
        kind=KIND_RIDE,
        booking_id=reference.group(1),
        date=parse_date(SENDER, printed.group(1), DATE_FORMAT, "transaction date"),
        total=total,
        payment=parse_payment(text),
    )


def parse_payment(text: str) -> str:
    """The payment key from "Paid via", which "Approval Code" or the item list follows.

    "Paid via: Visa 400000XXXXXX1234 Approval Code: ..." -> "card:1234"
    "Paid via: Some Wallet 09170000000 Description ..."  -> "Some Wallet": the key is
        saved in the run log, so an account or mobile number is left out
    """
    label = find(
        SENDER, r"Paid via: (.+?) (?:Approval Code|Description)\b", text, "payment method"
    ).group(1)
    card = MASKED_CARD.search(label)
    if card:
        return card_payment(card.group(1))
    name = find(SENDER, r"^[A-Za-z][A-Za-z ]*", label, "payment method").group().strip()
    return payment_key(name)


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt) -> Transaction:
    """The Receipt as a neutral Transaction.

    Receipt(ride, "1000000001", 2026-12-05, 150.00, ...)
        -> Transaction(source="green_gsm", key="1000000001", payee="Green GSM",
                       amount=Decimal("-150.00"), memo=None)
    """
    return receipt_transaction(receipt, SOURCE, PAYEE)

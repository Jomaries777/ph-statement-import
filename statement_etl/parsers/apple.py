"""
ph-statement-import - Apple receipt parser (subscriptions, iCloud+, App Store).

Parse the text of Apple's "Your receipt from Apple." and "Your invoice from
Apple." emails. Either subject can have either of two layouts:

    layout 1    December 5, 2026 Order ID: ... Subtotal ... Invoice.GCASH ₱1,120.00
    layout 2    BILLED TO Invoice.GCASH ... INVOICE DATE 05 Dec 2026 ... TOTAL ₱ 1,344.00
                all of it twice, for computers and for phones

Some of the emails have a plain-text part and some don't, so the text to give
this is autoimport/gmail.py html_text(): the HTML part with its tags out.

Output (a Receipt, one per email; parsers/receipt.py):
    kind        - "purchase"
    booking_id  - the Order ID, e.g. "SAMPLE0001"
    date        - the date Apple prints, often a day before the email arrives in Manila
    total       - pesos paid for everything in the email, e.g. Decimal("1120.00")
    payment     - "gcash", "card:1234", or the printed name (e.g. "MAYA") if it's
                  another "Invoice." method

The user's name and address are printed right after the payment method, so only
a known pattern is read there, and no error message quotes the text: the payment
key and the message are both saved in the run log.
"""

import re
from decimal import Decimal

from statement_etl.parsers.common import StatementError
from statement_etl.parsers.receipt import (
    AMOUNT,
    PAYMENT_GCASH,
    Receipt,
    card_payment,
    find,
    normalise,
    parse_date,
    to_amount,
    to_total,
)
from statement_etl.parsers.receipt import to_transaction as receipt_transaction
from statement_etl.transaction import Transaction

# =============================================================================
# RECEIPT SETTINGS - change these if the email wording changes
# =============================================================================

SOURCE = "apple"
SENDER = "Apple"  # starts each error message
PAYEE = "Apple"
KIND_PURCHASE = "purchase"

INVOICE_KEYS = {"GCASH": PAYMENT_GCASH}  # "Invoice.GCASH" -> payment key

PESOS = rf"₱ ?{AMOUNT}"
# "Subtotal ₱1,000.00 VAT charged at 12% ₱120.00": together they are the total
SUBTOTAL = rf"\bSubtotal {PESOS}(?: VAT charged at [\d.]+% {PESOS})?"
# "Invoice.GCASH", or "Visa .... 1234"
PAYMENT = r"(?:Invoice\.([A-Za-z]+)|[A-Za-z]+(?: [A-Za-z]+)? \.{4} ?(\d{4}))(?!\S)"


# =============================================================================
# PARSE
# =============================================================================


def parse_receipt(text: str) -> Receipt:
    """Read an Apple receipt email's text, in either layout.

    "... BILLED TO Invoice.GCASH ... INVOICE DATE 05 Dec 2026 ... TOTAL ₱ 1,344.00 ..."
        -> Receipt(kind="purchase", date=date(2026, 12, 5), total=Decimal("1344.00"),
                   payment="gcash", ...)
    Paid in two ways, another currency or a missing field raises StatementError.
    """
    text = normalise(text)
    return _parse_layout_2(text) if "INVOICE DATE" in text else _parse_layout_1(text)


def _parse_layout_1(text: str) -> Receipt:
    order = find(
        SENDER, r"\b([A-Z][a-z]+ \d{1,2}, \d{4}) Order ID: (\w+)", text, "date and order ID"
    )
    subtotal = find(SENDER, SUBTOTAL, text, "subtotal in pesos")
    # Straight after the subtotal and VAT, so a second way of paying isn't skipped
    paid = re.compile(rf" {PAYMENT} {PESOS}").match(text, subtotal.end())
    if not paid:
        raise _unknown_payment()
    total = to_total(SENDER, paid.group(3))
    _check_sum(subtotal, total)
    return Receipt(
        kind=KIND_PURCHASE,
        booking_id=order.group(2),
        date=parse_date(SENDER, order.group(1), "%B %d, %Y", "date"),
        total=total,
        payment=_payment(paid),
    )


def _parse_layout_2(text: str) -> Receipt:
    order_id = _same_in_both_copies(r"\bORDER ID (\w+)", text, "order ID")
    printed_date = _same_in_both_copies(
        r"\bINVOICE DATE (\d{1,2} \w{3} \d{4})\b", text, "invoice date"
    )
    total = to_total(SENDER, _same_in_both_copies(rf"\bTOTAL {PESOS}", text, "total in pesos"))
    for subtotal in re.finditer(SUBTOTAL, text):  # not every email has one
        _check_sum(subtotal, total)
    billed = [
        re.compile(PAYMENT).match(text, label.end()) for label in re.finditer("BILLED TO ", text)
    ]
    payments = {_payment(paid) if paid else None for paid in billed}
    if len(payments) != 1 or None in payments:
        raise _unknown_payment()
    return Receipt(
        kind=KIND_PURCHASE,
        booking_id=order_id,
        date=parse_date(SENDER, printed_date, "%d %b %Y", "invoice date"),
        total=total,
        payment=payments.pop(),
    )


def _same_in_both_copies(pattern: str, text: str, what: str) -> str:
    """What the pattern finds; a StatementError if the two copies don't agree."""
    found = find(SENDER, pattern, text, what).group(1)
    if set(re.findall(pattern, text)) != {found}:
        raise StatementError(f"{SENDER} receipt: it has more than one {what}")
    return found


def _check_sum(subtotal: re.Match[str], total: Decimal) -> None:
    """A StatementError if a SUBTOTAL match doesn't add up to the total.

    Then part of it was paid another way, or the layout has changed.
    """
    parts = [to_amount(amount) for amount in subtotal.groups() if amount]
    if sum(parts) != total:
        raise StatementError(f"{SENDER} receipt: the subtotal and VAT don't add up to the total")


def _payment(paid: re.Match[str]) -> str:
    """The payment key of a PAYMENT match.

    "Invoice.GCASH" -> "gcash"      "Visa .... 1234" -> "card:1234"      "Invoice.MAYA" -> "MAYA"
    """
    name, last4 = paid.group(1), paid.group(2)
    return card_payment(last4) if last4 else INVOICE_KEYS.get(name.upper(), name)


def _unknown_payment() -> StatementError:
    return StatementError(
        f"{SENDER} receipt: paid in a way the app doesn't know, or in more than one way"
    )


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt) -> Transaction:
    """The Receipt as a neutral Transaction.

    Receipt(purchase, "SAMPLE0001", 2026-12-05, 1120.00, ...)
        -> Transaction(source="apple", key="SAMPLE0001", payee="Apple",
                       amount=Decimal("-1120.00"), memo=None)
    """
    return receipt_transaction(receipt, SOURCE, PAYEE)

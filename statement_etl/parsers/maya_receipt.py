"""
ph-statement-import - Maya receipt parser (paying a shop through Maya).
maya.py is the Maya wallet's statement, not this.

Parse the text of Maya's "Maya | Successful payment to <SHOP>" emails:

    Request Ref. No.: <code> ... You sent ₱ 1,500.00 as payment for SAMPLE SHOP INC.
    ₱1,500.00 SAMPLE SHOP INC Transaction Details Status Paid
    Payment Date and Time 5 Dec 2026, 8:15PM ... Payment Method •••• •••• •••• 1234

The emails' plain-text part, if any, holds HTML markup, so the text to give this
is autoimport/gmail.py html_text(): the HTML part with its tags out.

Output (a Receipt; parsers/receipt.py):
    kind        - "purchase"
    booking_id  - the Request Ref. No.: the same in both emails when Maya sends two
    date        - the payment's date, in Philippine time
    total       - pesos paid, e.g. Decimal("1500.00")
    payment     - "card:1234", or "qrph:1234" for a payment by QR Ph
    payee       - the shop's name as printed

For QR Ph, Maya prints the full number of the account that paid, and not which
wallet or bank it's from. Only its last 4 digits leave this parser, and no error
message quotes the email: both are saved in the run log.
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
    qrph_payment,
    to_total,
)
from statement_etl.parsers.receipt import to_transaction as receipt_transaction
from statement_etl.transaction import Transaction

# =============================================================================
# RECEIPT SETTINGS - change these if the email wording changes
# =============================================================================

SOURCE = "maya_receipt"  # "maya" is the wallet's statement
SENDER = "Maya"  # starts each error message
KIND_PURCHASE = "purchase"

PESOS = rf"₱ ?{AMOUNT}"
REFERENCE = r"\bRequest Ref\. No\.: ?([\w-]{8,})(?!\S)"
# The sentence, then the total and shop again above the details
PAID_TO = rf"\bYou sent {PESOS} as payment for (.+?) ?\. {PESOS} (.+?) Transaction Details\b"
STATUS_PAID = r"\bStatus Paid\b"
PAID_AT = r"\bPayment Date and Time (\d{1,2} \w{3} \d{4}), \d{1,2}:\d{2} ?[AP]M\b"
# "•••• •••• •••• 1234" for a card, or a full account number for QR Ph
PAYMENT = r"\bPayment Method (?:(?:•{4} ?){3}(\d{4})|\d{6,12}(\d{4}))(?!\S)"


# =============================================================================
# PARSE
# =============================================================================


def parse_receipt(text: str) -> Receipt:
    """Read a Maya receipt email's text.

    "... You sent ₱ 1,500.00 as payment for SAMPLE SHOP INC. ..."
        -> Receipt(kind="purchase", date=date(2026, 12, 5), total=Decimal("1500.00"),
                   payment="card:1234", payee="SAMPLE SHOP INC", ...)
    Not paid, another currency, an unknown way of paying or a missing field
    raises StatementError.
    """
    text = normalise(text)
    paid_to = find(SENDER, PAID_TO, text, "shop and total in pesos")
    amount, shop, amount_again, shop_again = paid_to.groups()
    # The shop's address, if there is one, comes after its name
    if amount != amount_again or not f"{shop_again} ".startswith(f"{shop} "):
        raise StatementError(f"{SENDER} receipt: its two copies of the shop and total don't agree")
    find(SENDER, STATUS_PAID, text, '"Paid" status')
    paid_at = find(SENDER, PAID_AT, text, "payment date")
    paid_with = re.search(PAYMENT, text)
    if not paid_with:
        raise StatementError(f"{SENDER} receipt: paid in a way the app doesn't know")
    card, account = paid_with.groups()
    return Receipt(
        kind=KIND_PURCHASE,
        booking_id=find(SENDER, REFERENCE, text, "reference number").group(1),
        date=parse_date(SENDER, paid_at.group(1), "%d %b %Y", "payment date"),
        total=to_total(SENDER, amount),
        payment=card_payment(card) if card else qrph_payment(account),
        payee=shop,
    )


# =============================================================================
# NEUTRAL TRANSACTION
# =============================================================================


def to_transaction(receipt: Receipt) -> Transaction:
    """The Receipt as a neutral Transaction, with the shop as its payee.

    Receipt(purchase, "11111111-...", 2026-12-05, 1500.00, payee="SAMPLE SHOP INC", ...)
        -> Transaction(source="maya_receipt", key="11111111-...", payee="SAMPLE SHOP INC",
                       amount=Decimal("-1500.00"), memo=None)
    """
    return receipt_transaction(receipt, SOURCE, receipt.payee)

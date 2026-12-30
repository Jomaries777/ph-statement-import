"""
ph-statement-import - read a receipt email that was saved as a PDF.

    read_receipt(file) -> (grab, Receipt(kind="ride", ...))

In Gmail that's an email's own menu > Print > Save as PDF. The PDF has real text,
but in the order it's printed in, not the email's:

    Green GSM - the same order: its parser reads it as it is
    Grab ride - some labels and values swap places: grab.parse_ride_pdf()
    Grab food - two columns side by side, "Order Details" and "Receipt Summary".
                Read across, a line has a piece of each, so the columns are taken
                apart here and put one after the other, as in the email

The browser prints the date and title above each page, and the address and page
number below. They could land in the middle of a receipt, so they're dropped.

Every problem is a StatementError whose message is shown to the user. None of
them quotes the PDF: it has a name and an email address, and errors are logged.
"""

from types import ModuleType

from pdfplumber.utils.exceptions import PdfminerException

from statement_etl.parsers import grab, green_gsm
from statement_etl.parsers.common import PasswordError, StatementError, group_lines, open_pdf
from statement_etl.parsers.receipt import Receipt, is_known_payment, normalise

# =============================================================================
# SETTINGS - change these if Gmail's print layout or an email's wording changes
# =============================================================================

# Text that is in each receipt exactly once
GREEN_GSM_GREETING = "You made a payment of"
GREETINGS = (grab.FOOD_GREETING, grab.RIDE_GREETING, GREEN_GSM_GREETING)

FOOD_RIGHT_COLUMN = ["Receipt", "Summary"]  # the heading that starts it
COLUMN_MARGIN = 3  # points

MAX_PAGES = 10  # one receipt is 1 or 2

NO_TEXT = (
    "This PDF has no text the app can read, so it may be a scan or a screenshot. "
    "Open the email in Gmail, then Print and Save as PDF."
)
LOCKED = "This PDF is locked with a password. Save it again without one."
SEVERAL = (
    "This PDF has more than one receipt. In Gmail, open the ⋮ menu of just one email, "
    "then Print and Save as PDF."
)
OTHER_SENDER = "This isn't a receipt from Grab or Green GSM. Only those two can be uploaded."


# =============================================================================
# READ
# =============================================================================


def read_receipt(pdf) -> tuple[ModuleType, Receipt]:
    """The receipt in this PDF (a path or an open file), and the parser of who sent it.

    parser.to_transaction(receipt) makes it a neutral Transaction.
    """
    lines = _read_lines(pdf)
    text = normalise(" ".join(_text(line) for line in lines))
    if not text:
        raise StatementError(NO_TEXT)
    found = [greeting for greeting in GREETINGS for _ in range(text.count(greeting))]
    if not found:
        raise StatementError(OTHER_SENDER)
    if len(found) > 1:
        raise StatementError(SEVERAL)

    if found == [GREEN_GSM_GREETING]:
        parser, receipt = green_gsm, green_gsm.parse_receipt(text)
    elif found == [grab.RIDE_GREETING]:
        parser, receipt = grab, grab.parse_ride_pdf([_text(line) for line in lines])
    else:
        parser, receipt = grab, grab.parse_receipt(_food_text(lines))
    if not is_known_payment(receipt.payment):
        raise StatementError(f"{parser.SENDER} receipt: paid in a way the app doesn't know")
    return parser, receipt


def _read_lines(pdf) -> list[list[dict]]:
    """Every page's lines, each a list of pdfplumber words, without what the browser added."""
    lines = []
    try:
        with open_pdf(pdf) as document:
            if len(document.pages) > MAX_PAGES:
                raise StatementError(SEVERAL)
            for page in document.pages:
                lines += _without_print_marks(
                    [line["words"] for line in group_lines(page.extract_words())]
                )
    except PasswordError:
        raise StatementError(LOCKED) from None
    except PdfminerException:
        raise StatementError("This file couldn't be read as a PDF.") from None
    return lines


def _without_print_marks(lines: list[list[dict]]) -> list[list[dict]]:
    """A page's lines without "12/28/26, 9:15 AM Gmail - ..." and "https://mail... 1/2"."""
    if lines and _is_print_date(_text(lines[0])):
        lines = lines[1:]
    if lines and _text(lines[-1]).startswith("https://"):
        lines = lines[:-1]
    return lines


def _is_print_date(text: str) -> bool:
    """Does the line start with a date and time in digits, in any country's order?

    "12/28/26, 9:15 AM Gmail - Your Grab E-Receipt" -> True
    """
    day, _, rest = text.partition(" ")
    digits = day.rstrip(",").replace(".", "/").replace("-", "/").split("/")
    return len(digits) == 3 and all(d.isdigit() for d in digits) and rest[:1].isdigit()


def _text(line: list[dict]) -> str:
    """[{"text": "Total"}, {"text": "Paid"}] -> "Total Paid" """
    return " ".join(word["text"] for word in line)


def _food_text(lines: list[list[dict]]) -> str:
    """A Grab food receipt's text in the email's order: what's above the two
    columns, then the left column, then the right one, across all pages.

    If they're printed one below the other, everything is in the right one, in order.
    """
    above, left, right = [], [], []
    column_x = None
    for line in lines:
        if column_x is None:
            column_x = _heading_x(line)
        if column_x is None:
            above.append(_text(line))
            continue
        left.append(_text([word for word in line if word["x0"] < column_x]))
        right.append(_text([word for word in line if word["x0"] >= column_x]))
    if column_x is None:
        raise StatementError(f"{grab.SENDER} receipt: no receipt summary found")
    return " ".join(above + left + right)


def _heading_x(line: list[dict]) -> float | None:
    """Where the right column starts, if this line has its heading."""
    texts = [word["text"] for word in line]
    for n in range(len(texts) - 1):
        if texts[n : n + 2] == FOOD_RIGHT_COLUMN:
            return line[n]["x0"] - COLUMN_MARGIN
    return None

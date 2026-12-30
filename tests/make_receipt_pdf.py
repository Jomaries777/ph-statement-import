"""
Made-up receipt PDFs for the tests, written by hand (no dependencies).

Each is laid out as Chrome prints that email from Gmail: the same text at about the
same places, with the date and title the browser adds above each page and the address
below. The values are those of the emails in tests/fixtures/, so a test can compare
the two. Names, places and references are made up.

    write(path, *pages)  - pages of (x, top, text)
    FOOD, RIDE, RIDE_CARD, GREEN_GSM  - ready-made ones
"""

SIZE = 8
CHAR_WIDTH = 0.5  # of SIZE, for every character
# Characters outside Latin-1, at codes this PDF's font doesn't use otherwise
EXTRA = {"₱": 0x80, "⋮": 0x81}

PRINTED = "12/28/26, 9:15 AM Gmail - {}"
ADDRESS = "https://mail.example.test/mail/u/0/?view=pt&search=all&permmsgid=msg-f%3A1000… {}/{}"


def page(title, number, of, *lines):
    """One printed page: the browser's line above and below, and the email's between."""
    return [
        (24, 16, PRINTED.format(title)),
        *lines,
        (24, 770, ADDRESS.format(number, of).replace("…", "...")),
    ]


def _header(title, sender):
    return [
        (313, 54, "Juan Dela Cruz <juan@example.test>"),
        (34, 94, title),
        (34, 109, "1 message"),
        (34, 132, f"{sender} Wed, Dec 9, 2026 at 11:05 AM"),
        (34, 154, "To: juan@example.test"),
    ]


GRAB_TITLE = "Your Grab E-Receipt"
GRAB_SENDER = "Grab <no-reply@example.test>"

FOOD = [
    page(
        GRAB_TITLE,
        1,
        2,
        *_header(GRAB_TITLE, GRAB_SENDER),
        (115, 296, "Hope you enjoyed your food!"),
        (115, 327, "TOTAL"),
        (283, 327, "DATE | TIME"),
        (115, 342, "₱ 840.00"),
        (283, 342, "Pick-up time: 09 Dec 26 10:30 +0800"),
        # Two columns, whose lines aren't at the same heights
        (115, 393, "Order Details"),
        (288, 393, "Receipt Summary"),
        (115, 414, "Vehicle type:"),
        (299, 422, "Payment Method:"),
        (115, 426, "GrabFood"),
        (299, 436, "GCash"),
        (115, 443, "Issued to"),
        (115, 455, "Juan Dela Cruz"),
        (299, 460, "Description:"),
        (430, 460, "Amount:"),
        (115, 472, "Booking code"),
        (115, 483, "A-A1FOOD0000001AV"),
        (299, 483, "1x 1 kg Fried Chicken (6"),
        (431, 490, "₱ 749.00"),
        (299, 497, "pcs / 1 Bucket)"),
        (115, 512, "Sample Grill & Diner"),
        (299, 533, "Subtotal"),
        (431, 533, "₱ 749.00"),
        (299, 547, "Delivery Fee"),
        (431, 547, "₱ 91.00"),
    ),
    page(
        GRAB_TITLE,
        2,
        2,
        (115, 40, "Profile:"),
        (115, 52, "Personal"),
        (299, 48, "TOTAL (INCL. TAX)"),
        (431, 48, "₱ 840.00"),
        (115, 120, "Stay organised! Tag your rides as Personal or Business in the app"),
    ),
]


def ride(total, *payments, booking_id="A-A1RIDE0000001AV", day="03 December 2026", breakdown=None):
    """A Grab ride. The page ends between "Passenger Paid by" and how it was paid."""
    return [
        page(
            GRAB_TITLE,
            1,
            2,
            *_header(GRAB_TITLE, GRAB_SENDER),
            (115, 200, "Hope you enjoyed"),
            (115, 220, "your ride!"),
            (115, 240, f"Picked up on {day}"),
            (115, 252, f"Booking ID: {booking_id}"),
            (115, 290, f"₱{total}"),
            (115, 305, "Total Paid"),
            (115, 340, "Breakdown"),
            (115, 355, f"Fare {total}"),
            (115, 380, f"Total Paid {breakdown or total}"),
            (115, 400, "Passenger Paid by"),
        ),
        page(
            GRAB_TITLE,
            2,
            2,
            (115, 40, "Juan Dela Cruz"),
            *((115, 55 + 15 * n, payment) for n, payment in enumerate(payments)),
            (115, 100, "Profile"),
            (115, 112, "PERSONAL"),
            (115, 140, "Got an issue? We've got your back."),
        ),
    ]


RIDE = ride("210.00", "GrabPay Wallet 210.00")
RIDE_CARD = ride("355.00", "1234 355.00", booking_id="A-A1RIDE0000002AV", day="22 October 2026")

GSM_TITLE = "RECEIPT FOR YOUR PAYMENT TO GREEN AND SMART MOBILITY PHILIPPINES INC."
GREEN_GSM = [
    page(
        GSM_TITLE,
        1,
        1,
        *_header(GSM_TITLE, "2C2P SERVICE <noreply@example.test>"),
        (430, 188, "05-Dec-2026 08:15:00"),
        (512, 199, "PM"),
        (441, 211, "Transaction Receipt"),
        (86, 235, "Dear Juan Dela Cruz,"),
        (86, 266, "You made a payment of 1,150.00 PHP to GREEN"),
        (86, 289, "AND SMART MOBILITY PHILIPPINES INC."),
        (86, 365, "Merchant"),
        (86, 376, "GREEN AND SMART MOBILITY PHILIPPINES INC."),
        (86, 410, "Invoice Number: 00000000-sample-invoice"),
        (86, 421, "Transaction Reference: 1000000001"),
        (86, 433, "Transaction Date/Time : 05-Dec-2026 08:15:00 PM"),
        (86, 444, "Paid via: Visa 400000XXXXXX1234"),
        (86, 455, "Approval Code: 000001"),
        (86, 490, "Description"),
        (490, 490, "Amount"),
        (86, 524, "SAMPLERIDE0001"),
        (474, 524, "1,150.00 PHP"),
        (391, 559, "Total"),
        (474, 559, "1,150.00 PHP"),
    )
]


def _hex(text):
    return "".join(f"{EXTRA.get(c) or ord(c):02x}" for c in text)


def pdf_bytes(*pages):
    """The PDF of these pages; each is a list of (x, distance from the top, text)."""
    unicode_map = "\n".join(f"<{code:02x}> <{ord(c):04x}>" for c, code in EXTRA.items())
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapType 2 def\n"
        "1 begincodespacerange <00> <ff> endcodespacerange\n"
        f"{len(EXTRA)} beginbfchar\n{unicode_map}\nendbfchar\n"
        "1 beginbfrange <20> <7e> <0020> endbfrange\n1 beginbfrange <a0> <ff> <00a0> endbfrange\n"
        "endcmap end end"
    )
    widths = " ".join([str(int(CHAR_WIDTH * 1000))] * 224)
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "",  # the page tree, below
        "<< /Type /Font /Subtype /Type1 /BaseFont /SampleFont /FirstChar 32 /LastChar 255 "
        f"/Widths [{widths}] /ToUnicode 4 0 R /FontDescriptor 5 0 R >>",
        f"<< /Length {len(cmap)} >>\nstream\n{cmap}\nendstream",
        "<< /Type /FontDescriptor /FontName /SampleFont /Flags 32 /FontBBox [0 -200 500 800] "
        "/Ascent 800 /Descent -200 /CapHeight 700 /ItalicAngle 0 /StemV 80 >>",
    ]
    kids = []
    for lines in pages:
        content = "\n".join(
            f"BT /F1 {SIZE} Tf {x} {792 - top - SIZE} Td <{_hex(text)}> Tj ET"
            for x, top, text in lines
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"

    out, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    return (
        f"{out}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF\n"
    ).encode("ascii")


def write(path, *pages):
    path.write_bytes(pdf_bytes(*pages))
    return path

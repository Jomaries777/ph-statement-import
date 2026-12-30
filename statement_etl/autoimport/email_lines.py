"""
ph-statement-import - an email as lines of text, to show it on the Receipts page.

    email_lines(gmail.get_message("token", "18c2f0a1b2"))
    -> [{"text": "Total Paid", "amount": "₱210.00"}, {"text": "GCash", "amount": ""}, ...]

gmail.message_text() is for the parsers and joins everything into one line.
This keeps the email's own lines, and puts an amount next to what it's for.

Only text comes out, never HTML, so nothing in the email can load a picture,
follow a link or run in the page. Also left out: links around a whole block (ads
and buttons, which wouldn't work here), lines of only dots or symbols, and what
the email itself hides (Apple's has a second copy of the receipt, for phones).
"""

import re
from html.parser import HTMLParser

from statement_etl.autoimport import gmail

# Tags that start a new line; everything else (b, span, a) is part of one
BLOCK_TAGS = frozenset(
    ("address", "article", "blockquote", "br", "div", "footer", "header", "hr", "li", "ol", "p")
    + ("h1", "h2", "h3", "h4", "h5", "h6", "section", "ul")
    + ("table", "tbody", "td", "tfoot", "th", "thead", "tr")
)
SKIPPED_TAGS = frozenset(("script", "style", "title"))  # their text isn't the email's
VOID_TAGS = frozenset(("br", "col", "hr", "img", "input", "link", "meta"))  # have no end tag
HIDDEN_RE = re.compile(r"display:\s*none", re.IGNORECASE)
AMOUNT_RE = re.compile(r"[-+]?\s*₱?\s*-?[\d,]+\.\d{2}(?: PHP)?")


def email_lines(message: dict) -> list[dict]:
    """The lines of a message from gmail.get_message(): of its HTML, or else its plain text."""
    parts = gmail.text_parts(message)
    if not parts["text/html"]:
        lines = (" ".join(line.split()) for line in "\n".join(parts["text/plain"]).splitlines())
        return [{"text": line, "amount": ""} for line in lines if line]
    html = "\n".join(parts["text/html"])
    parser = _LineParser()
    parser.feed(html)
    parser.close()
    # A link or hidden block that never ends would hide the rest: keep the text of them all
    if parser.links or parser.hidden:
        parser = _LineParser(keep_links=bool(parser.links), keep_hidden=bool(parser.hidden))
        parser.feed(html)
        parser.close()
    parser.end_line()
    return parser.lines


class _LineParser(HTMLParser):
    """Collects `lines` from an email's HTML."""

    def __init__(self, keep_links=False, keep_hidden=False):
        super().__init__()  # turns &amp; and the like into characters
        self.keep_links = keep_links
        self.keep_hidden = keep_hidden
        self.lines: list[dict] = []
        self.text = ""  # the line so far
        self.rows: list[int] = []  # for each table row we're in, where its lines start
        self.layout_rows: set[int] = set()  # how deep the rows are that held other rows
        self.links = 0  # how many <a> we're in
        self.in_block_link = False
        self.skipped = 0
        self.hidden_tag = ""  # the tag of the hidden block we're in
        self.hidden = 0  # how many of that tag we're in, to know where the block ends

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            self.hidden += tag == self.hidden_tag
            return
        hides = HIDDEN_RE.search(dict(attrs).get("style") or "")
        if hides and tag not in VOID_TAGS and not self.keep_hidden:
            self.end_line()
            self.hidden_tag, self.hidden = tag, 1
            return
        if tag in SKIPPED_TAGS:
            self.skipped += 1
        elif tag == "a":
            self.links += 1
        elif tag in BLOCK_TAGS:
            self.end_line()
            self.in_block_link = bool(self.links) and not self.keep_links
            if tag == "tr":
                self.rows.append(len(self.lines))

    def handle_endtag(self, tag):
        if self.hidden:
            self.hidden -= tag == self.hidden_tag
            return
        if tag in SKIPPED_TAGS:
            self.skipped = max(0, self.skipped - 1)
        elif tag == "a":
            self.links = max(0, self.links - 1)
            if not self.links:
                self.in_block_link = False
        elif tag in BLOCK_TAGS:
            self.end_line()
            if tag == "tr" and self.rows:
                self.layout_rows.discard(len(self.rows))
                self.rows.pop()
                self.layout_rows.add(len(self.rows))

    def handle_data(self, data):
        if not self.skipped and not self.hidden and not self.in_block_link:
            self.text += data

    def end_line(self):
        line, self.text = " ".join(self.text.split()), ""
        if not any(character.isalnum() for character in line):
            return
        label = self.label_of(line) if AMOUNT_RE.fullmatch(line) else None
        if label:
            label["amount"] = line
        else:
            self.lines.append({"text": line, "amount": ""})

    def label_of(self, amount):
        """The line an amount is for, or None.

        The first line of its table row: "Fare" and "742.00". An amount in a table
        of its own goes with the row that table is in: "Sample Video" and "₱ 224.00".
        Else, if it says it's money, the line before: "Subtotal", then "₱200.00".
        Also in a row that already held other rows, like one around the whole
        email: its first line is far above, e.g. the email's date.
        """
        previous = self.lines[-1] if self.lines and ("₱" in amount or "PHP" in amount) else None
        if previous and not previous["amount"] and len(self.rows) in self.layout_rows:
            return previous
        for start in reversed(self.rows[-2:]):
            if start < len(self.lines):
                if not self.lines[start]["amount"]:
                    return self.lines[start]
                break
        return previous if previous and not previous["amount"] else None

"""
ph-statement-import - an email as lines of text, to show it on the Receipts page.

    email_lines(gmail.get_message("token", "18c2f0a1b2"))
    -> [{"text": "Total Paid", "amount": "₱225.00"}, {"text": "GCash", "amount": ""}, ...]

gmail.message_text() is for the parsers and joins everything into one line.
This keeps the email's own lines, and puts an amount next to what it's for.

Only text comes out, never HTML, so nothing in the email can load a picture,
follow a link or run in the page. Also left out: links around a whole block (ads
and buttons, which wouldn't work here) and lines of only dots or symbols.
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
    if parser.links:  # a link that never ends would hide the rest: keep every link's text
        parser = _LineParser(keep_links=True)
        parser.feed(html)
        parser.close()
    parser.end_line()
    return parser.lines


class _LineParser(HTMLParser):
    """Collects `lines` from an email's HTML."""

    def __init__(self, keep_links=False):
        super().__init__()  # turns &amp; and the like into characters
        self.keep_links = keep_links
        self.lines: list[dict] = []
        self.text = ""  # the line so far
        self.rows: list[int] = []  # for each table row we're in, where its lines start
        self.links = 0  # how many <a> we're in
        self.in_block_link = False
        self.skipped = 0

    def handle_starttag(self, tag, attrs):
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
        if tag in SKIPPED_TAGS:
            self.skipped = max(0, self.skipped - 1)
        elif tag == "a":
            self.links = max(0, self.links - 1)
            if not self.links:
                self.in_block_link = False
        elif tag in BLOCK_TAGS:
            self.end_line()
            if tag == "tr" and self.rows:
                self.rows.pop()

    def handle_data(self, data):
        if not self.skipped and not self.in_block_link:
            self.text += data

    def end_line(self):
        line, self.text = " ".join(self.text.split()), ""
        if not any(character.isalnum() for character in line):
            return
        # An amount goes with the first line of its table row: "Fare" and "742.00"
        first = self.rows[-1] if self.rows else len(self.lines)
        has_label = first < len(self.lines) and not self.lines[first]["amount"]
        if AMOUNT_RE.fullmatch(line) and has_label:
            self.lines[first]["amount"] = line
            return
        self.lines.append({"text": line, "amount": ""})

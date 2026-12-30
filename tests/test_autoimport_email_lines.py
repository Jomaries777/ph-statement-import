"""Tests for autoimport/email_lines.py. The email is made up, shaped like a Grab receipt."""

import base64
import unittest

from statement_etl.autoimport.email_lines import email_lines

RECEIPT_HTML = """
<html><head><title>Not shown</title><style>td { color: red }</style></head>
<body><!--[if mso]><p>Not shown</p><![endif]-->
<table><tr><td>
  <div>Hope you enjoyed your ride!</div>
  <table><tr><td>Total Paid</td><td><div>₱210.00</div></td></tr></table>
  <table>
    <tr><td> Fare </td><td><div> 218.00 </div></td></tr>
    <tr><td>Ride Cover
      <div>To remove it, <a href="https://example.test">opt out here</a>.</div></td>
      <td>7.00</td></tr>
  </table>
  <a href="https://example.test"><div>An ad<p>Learn more</p></div></a>
  <img src="https://example.test/track.png"><div>⋮</div>
  <div>Food &amp; Co<br>&lt;b&gt;Sample St&lt;/b&gt;</div>
</td></tr></table></body></html>
"""


def message(text, mime="text/html"):
    data = base64.urlsafe_b64encode(text.encode()).decode()
    return {"payload": {"mimeType": mime, "body": {"data": data}}}


def shown(*args):
    return [(line["text"], line["amount"]) for line in email_lines(message(*args))]


class EmailLinesTest(unittest.TestCase):
    def test_receipt(self):
        self.assertEqual(
            shown(RECEIPT_HTML),
            [
                ("Hope you enjoyed your ride!", ""),
                ("Total Paid", "₱210.00"),
                ("Fare", "218.00"),
                ("Ride Cover", "7.00"),
                ("To remove it, opt out here.", ""),
                ("Food & Co", ""),
                ("<b>Sample St</b>", ""),  # text that looks like HTML: the page escapes it
            ],
        )

    def test_a_link_that_never_ends_hides_nothing(self):
        self.assertEqual(
            shown("<p>Total</p><a href='x'><p>Booking</p><p>Sample St</p>"),
            [("Total", ""), ("Booking", ""), ("Sample St", "")],
        )

    def test_an_amount_without_a_label_keeps_its_own_line(self):
        self.assertEqual(shown("<p>Total</p><p>210.00</p>"), [("Total", ""), ("210.00", "")])

    def test_a_peso_amount_goes_with_the_line_before_it(self):
        self.assertEqual(
            shown("<p>₱5.00</p><p>Total</p><p>₱210.00</p><p>₱9.00</p>"),
            [("₱5.00", ""), ("Total", "₱210.00"), ("₱9.00", "")],
        )

    def test_what_the_email_hides_is_left_out(self):
        self.assertEqual(
            shown(
                "<div>Shown<div style='Display: none'><div>Copy</div><p>Copy<br></div>"
                "<img style='display:none'>Also shown</div>"
            ),
            [("Shown", ""), ("Also shown", "")],
        )

    def test_a_hidden_block_that_never_ends_hides_nothing(self):
        self.assertEqual(
            shown("<p>Total</p><div style='display:none'><p>Copy</p>"),
            [("Total", ""), ("Copy", "")],
        )

    def test_plain_text_and_empty_messages(self):
        self.assertEqual(
            shown("Total  210.00\n\n Paid\n", "text/plain"), [("Total 210.00", ""), ("Paid", "")]
        )
        self.assertEqual(email_lines({}), [])


if __name__ == "__main__":
    unittest.main()

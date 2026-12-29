# Plan: receipts, step 4, Apple (from intent.md 2026-12-29)
From: [spec.md](spec.md). Status: draft, waiting for approval.

Step 4 reads Apple receipts from Gmail (subscriptions, iCloud+, App Store), as Grab's and Green GSM's are read today. Accepted when both of Apple's layouts go to the YNAB account that paid, once per email.

## Decisions

These need the product owner's approval.

1. **One email is one transaction, for the total.** An email that lists two subscriptions is still one entry, because it has one total and one way of paying. The payee is always `Apple`, not the app's name.
2. **The date is the one Apple prints.** It's often the day before the email arrives in Manila. YNAB can still match the statement row, which may be up to 10 days away.
3. **GCash and cards are read; anything else isn't guessed.** GCash and Visa have been seen. A receipt paid another way, or in two ways (part Apple Account balance, part GCash), is recorded with a message and nothing is added to YNAB. The statement still brings in what GCash or the card paid.
4. **Only receipts are opened.** Apple's other emails ("Your Subscription is Confirmed", "Your Subscription is Expiring", price increases) also show prices, but they aren't charges.
5. **Apple starts off**, with its own switch on Receipts, and uses the payment methods already in Settings. If GCash is set up there, nothing else is needed.
6. **One pull request.**

## What changes for the user

| Page | Change |
|---|---|
| Receipts | "Read receipts from" lists Apple too, with On/Off. Imported receipts shows all three. |
| Open email | Works for Apple. An email that holds a second copy of itself for phones is shown once, and amounts sit next to what they're for. |
| YNAB | Payee `Apple`, blank memo, uncleared, unapproved, on the date printed on the receipt |
| Privacy | Names the Apple search |

## Files that change

| File | Change |
|---|---|
| `statement_etl/parsers/apple.py` | New: text to `Receipt`, for both layouts |
| `statement_etl/autoimport/receipts.py` | Apple in the list of senders |
| `statement_etl/autoimport/email_lines.py` | Leaves out the hidden second copy, and joins more amounts to their labels |
| `templates/receipts.html`, `templates/privacy.html` | Name Apple |
| `README.md`, `docs/getting-started.md`, `docs/architecture.md` | The new sender |

The switches, the queue, Settings and the run log already work for any sender, so they don't change.

## How the main parts work

**Finding the emails.** `from:no_reply@email.apple.com subject:("Your receipt from Apple" OR "Your invoice from Apple")`. Tried on the owner's Gmail: it finds all 43 of 2026, and none of Apple's other emails.

**Reading one.** Both subjects are used for both layouts, so the layout is recognized from the text. Some emails have a plain-text part and some don't, but all have an HTML part, so that's the one read. Values here are made up:

| Field | Layout 1 | Layout 2 |
|---|---|---|
| Date | `December 5, 2026`, before `Order ID:` | `INVOICE DATE` `05 Dec 2026` |
| Paid with | `Invoice.GCASH`, after `Subtotal` | `BILLED TO` `Invoice.GCASH` or `Visa .... 1234` |
| Total | The amount next to the payment method | `TOTAL` `₱ 1,250.00` |
| Reference | `Order ID:` | `ORDER ID` |

`Invoice.GCASH` becomes `gcash`, and `Visa .... 1234` becomes `card:1234`: the same keys as for Grab. The reference is used only while importing.

**Checks before anything is added:**

- Where the email prints a subtotal and VAT, they must add up to the total. This also catches a receipt paid in two ways.
- Layout 2 holds everything twice, for computers and for phones. Both copies must have the same order ID and total.
- Another currency, a zero total or a missing field is recorded as "couldn't be read" with the reason.

**The name and address stay private.** In layout 2 the owner's name and home address come right after the payment method. Only a known pattern is taken from that spot, and an error message never quotes the text around it, because the message is saved in the run log.

## Order of work

1. Made-up emails built like the real ones: each layout, one with two items, one paid by card. Then the parser, tests first.
2. Apple in the list of senders, with the search.
3. Open email: one copy, amounts next to labels. Grab's and Green GSM's tests must pass unchanged.
4. The page wording, the privacy page and the docs.

## Risks

- **A third layout appears.** The receipt is recorded as not readable, never with a guessed amount. The statement still brings the purchase in.
- **Layout 1 paid by card hasn't been seen.** The card receipts found, from 2024 and 2025, are layout 2. Layout 1 is read with the same card pattern, and refused if Apple writes it differently.
- **Renewal emails are turned off in Apple's settings.** No email means no receipt. The statement still brings the purchase in.
- **Refunds.** No Apple refund email was found, so none is read. A refund comes in with the statement.
- **Two charges of the same amount within 10 days**, such as a weekly plan. YNAB may match a statement row to the wrong one of the two. The totals stay right, as for Grab.
- **Going back to the old version.** Apple's runs would show under Recent imports, and no new ones would be read. Nothing is lost.

## Proof

Before the pull request, with the output pasted in it:

```bash
python -m unittest discover tests
```

```bash
ruff format --check . && ruff check .
```

| Test | Shows |
|---|---|
| Each layout gives payee, date, amount and payment method | The parser |
| Two items in one email | One transaction, for the total |
| GCash and a card, mapped, unmapped and "Don't import" | The step's acceptance rule |
| The same email checked twice | Once per email |
| Paid two ways, an unknown method, another currency, zero total, copies that differ, a missing field | Nothing guessed |
| Every error message, for an email with a name and address | Neither is ever in the message, the store or the logs |
| Apple on with the others off, and the reverse | Only chosen senders are searched |
| A record from before this step | Grab and Green GSM stay as they were, Apple off |
| Open email for each layout | Shown once, with the amounts |

The parser is also tried on the real emails already looked at, outside the repo: two of each layout, one of them paid by card. Only pass or fail goes in the pull request.

Screenshots of Receipts and Open email with made-up data, on a computer and a phone width.

By hand, after it's live: the owner turns on Apple, and the next real receipt shows in Imported receipts and in the right YNAB account.

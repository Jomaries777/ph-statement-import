# Plan: receipts, step 3, Green GSM (from intent.md 2026-12-29)
From: [spec.md](spec.md). Status: approved 2026-12-29.

Step 3 reads Green GSM ride receipts from Gmail, as Grab's are read today. Accepted when a receipt goes to the YNAB account its card is mapped to.

## Decisions

These need the product owner's approval.

1. **Only Green GSM's emails are opened.** 2C2P sends receipts for many merchants. The Gmail search names Green GSM, so another merchant's receipt is never opened. The spec first meant any 2C2P receipt, with unknown merchants waiting for review.
2. **Green GSM starts off.** It gets its own switch on Receipts, next to Grab's. Emails from before it's turned on aren't imported. (Built: except ones from about the last hour, as for Grab, because each search starts an hour before the last check.)
3. **It uses the payment methods already in Settings.** A card that Grab uses needs no new setup. A card with no account is recorded with a message, as for Grab.
4. **One pull request.** Nothing existing moves to another page this time.

## What changes for the user

| Page | Change |
|---|---|
| Receipts | "Read receipts from" lists Grab and Green GSM, each with On/Off. Imported receipts shows both. |
| Open email | Works for Green GSM too, with each amount next to its label |
| Settings | The words say "receipts" instead of "Grab receipts" |
| YNAB | Payee `Green GSM`, blank memo, uncleared, unapproved, on the date printed on the receipt |
| Privacy | Names the Green GSM search |

## Files that change

| File | Change |
|---|---|
| `statement_etl/parsers/receipt.py` | New: the `Receipt` class, payment keys and shared helpers, moved out of `grab.py` |
| `statement_etl/parsers/grab.py` | Uses them. What it reads doesn't change. |
| `statement_etl/parsers/green_gsm.py` | New: text to `Receipt` |
| `statement_etl/autoimport/receipts.py` | A short list of senders (key, name, Gmail search, parser) in place of the single Grab one |
| `statement_etl/autoimport/runner.py` | The queue and progress carry each receipt's sender |
| `statement_etl/autoimport/gmail.py` | The text of an email's HTML part, for senders whose plain text isn't plain |
| `statement_etl/autoimport/email_lines.py` | Reads "150.00 PHP" as an amount too |
| `statement_etl/web/receipts.py`, `templates/receipts.html`, `templates/receipt_email.html`, `static/receipts.js` | One switch per sender. Open email accepts any sender's receipts. |
| `statement_etl/web/settings.py`, `templates/settings.html`, `templates/privacy.html` | Wording, and which senders are on |
| `docs/getting-started.md`, `docs/architecture.md` | The new sender |

## How the main parts work

**Finding the emails.** `from:noreply@2c2p.com subject:"payment to green and smart mobility"`. Tried on the owner's Gmail: it finds the receipts. 2C2P's "Your payment has been voided" emails, sent after a ₱10 card check, have another subject and aren't read.

**Reading one.** The HTML part is turned into text, then:

| Field | From |
|---|---|
| Amount | `You made a payment of 150.00 PHP to GREEN AND SMART MOBILITY PHILIPPINES INC.` It must equal the `Total`. |
| Date | `Transaction Date/Time : 05-Dec-2026 08:15:00 PM` |
| Paid with | `Paid via: Visa 400000XXXXXX1234` becomes `card:1234`, the same key as for Grab |
| Reference | `Transaction Reference: …`, used only while importing |

Another merchant, another currency, a zero total or a missing field is recorded as "couldn't be read" with the reason, and nothing is added to YNAB.

**Each sender's runs** are saved under its own key: `grab` as before, `green_gsm` for this one. Existing Grab runs and settings stay as they are.

## Order of work

1. Move the shared parts out of `grab.py`. Every Grab test must pass unchanged, apart from imports.
2. Tests with a made-up email built like the real one (two plain-text parts and an HTML part, all markup), then the parser.
3. The sender list, with tests for each sender on and off.
4. The pages, the privacy page and the docs.

## Risks

- **Grab stops working.** The highest cost, because its code moves. Step 1 changes no behavior, and a user record saved by today's version is tested.
- **The layout changes.** The receipt is recorded as not readable, never with a guessed amount. The statement still brings the purchase in.
- **A payment type not seen yet.** The receipt read in full was paid by Visa card. Anything that isn't a card is recorded with its printed name and no account.
- **Two rides with the same amount on one day.** Each has its own email, so both are added, as for Grab.
- **Going back to the old version.** Green GSM's runs would show under Recent imports, and no new ones would be read. Nothing is lost.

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
| The made-up email gives payee, date, amount and card | The parser |
| Another merchant, USD, zero total, total that differs, missing card | Nothing guessed |
| Mapped card, unmapped card, "Don't import" | The step's acceptance rule |
| Grab on and Green GSM off, the reverse, both, neither | Only chosen senders are searched |
| A record from before this step | Grab stays on, Green GSM off |
| Turning one switch leaves the other alone | Saves don't erase each other |
| Open email for each sender, and for a statement email | Only receipts can be opened |
| Nothing about the purchase is in the store or the logs | Privacy |

Screenshots of Receipts with made-up data, on a computer and a phone width.

By hand, after it's live: the owner turns on Green GSM, and the next real ride shows in Imported receipts and in the right YNAB account.

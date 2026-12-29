# Plan: receipts, step 5, Maya (from intent.md 2026-12-29)
From: [spec.md](spec.md). Status: approved 2026-12-29.

Step 5 reads the receipts Maya sends after a shop is paid through it, as Grab's, Green GSM's and Apple's are read today. Accepted when a payment goes to the YNAB account that paid, and only once when its email comes twice.

## Decisions

Approved by the product owner.

1. **A number on the receipt is an account the user adds, not "Maya Wallet".** This changes the spec. Payments by QR Ph show the number of the account that paid. The owner's receipts have two different numbers, and nothing in the email says which wallet or bank each belongs to. So Settings gets **+ Add a QR Ph account**, by last 4 digits, as cards work today. Only those 4 digits are saved, never the full number.
2. **One payment is one transaction, even if its email comes twice.** Both emails have the same reference number. The first is imported. The second is listed in Imported receipts with "Same payment as another email, so it wasn't added again", and nothing goes to YNAB.
3. **The payee is the shop's name as Maya prints it**, for example `SAMPLE SHOP INC`. No renaming.
4. **Only successful payments are read.** "Failed payment" and "Voided payment" emails are left alone. If a payment is voided after its receipt was imported, the owner deletes that entry in YNAB. One void email was found in 2026.
5. **Maya starts off**, with its own switch on Receipts. Cards already in Settings work without setting them up again.
6. **One pull request.**

## What changes for the user

| Page | Change |
|---|---|
| Settings | Payment methods gets **+ Add a QR Ph account** (last 4 digits), next to **+ Add a card** |
| Receipts | "Read receipts from" lists Maya too, with On/Off. Imported receipts shows all four. |
| Open email | Works for Maya, with the total next to the payment it's for |
| YNAB | Payee is the shop, blank memo, uncleared, unapproved, on the payment date |
| Privacy | Names the Maya search, the QR Ph digits and the saved reference code |

## Files that change

| File | Change |
|---|---|
| `statement_etl/parsers/maya_receipt.py` | New: text to `Receipt`. `maya.py` is already the wallet statement's parser. |
| `statement_etl/parsers/receipt.py` | The `qrph:1234` payment key and its label; an optional payee for receipts that name a shop |
| `statement_etl/autoimport/receipts.py` | Maya in the list of senders; the check for a second email |
| `statement_etl/autoimport/store.py` | Finds a run by its reference code |
| `statement_etl/autoimport/email_lines.py` | The total goes with its own line, not the date above it |
| `statement_etl/web/settings.py`, `templates/settings.html`, `static/settings.js` | QR Ph accounts |
| `templates/receipts.html`, `templates/privacy.html` | Name Maya; the "same payment" message |
| `README.md`, `docs/getting-started.md`, `docs/architecture.md` | The new sender and QR Ph accounts |

The sender's key is `maya_receipt`, because `maya` is already the wallet statement's key in the run log.

## How the main parts work

**Finding the emails.** `from:noreply@maya.ph subject:"Successful payment"`. Checked on the owner's Gmail: 13 emails in 2026, for 11 payments. It also finds the ones that come through Apple's Hide My Email, where the address is an `icloud.com` one but the sender's name is still `noreply@maya.ph`. Maya's statements, failed payments and voids have other subjects.

**Reading one.** Some emails have a plain-text part, but it holds HTML markup, so the HTML part is read. Values here are made up:

| Field | In the email |
|---|---|
| Shop and total | `You sent ₱ 1,500.00 as payment for SAMPLE SHOP INC.` |
| Status | `Status` `Paid` |
| Date | `Payment Date and Time` `5 Dec 2026, 8:15PM` (Philippine time) |
| Paid with | `Payment Method`: `•••• •••• •••• 1234` for a card, or a full account number for QR Ph |
| Reference | `Request Ref. No.:` |

A card becomes `card:1234`, the same key as for the other senders. An account number becomes `qrph:1234`, from its last 4 digits.

**Checks before anything is added:**

- The shop and total are printed twice, and both must agree.
- The status must be `Paid`.
- Another currency, a zero total, a missing field or an unknown way of paying is recorded as "couldn't be read" with the reason. The message never quotes the email, because an account number or name could be in it.

**Recognizing the second email.** The reference is a long random code. The run log saves a one-way hash of it, which can't be turned back into the reference and says nothing about the purchase. Before importing, the app looks for a run of the same user with the same hash:

- Found, whatever its status: the new email is recorded as the same payment. It has a status of its own, shown as "Repeat email", because "Imported" would say that something was added. If the first one had a problem, its message already says what to do, and repeating it could add the payment twice.
- Not found: it's imported, and the hash is saved with its run.

A method set to "Don't import" still records nothing, for either email. "Clear" keeps the hashes, and "Turn off and delete" removes them. Other senders' runs don't change.

## Order of work

1. Made-up emails built like the real ones: a card, and QR Ph with purchase details. One through Hide My Email isn't needed: only the sender's address differs, and the app reads that only through the Gmail search. Then the parser, tests first.
2. The QR Ph key, and adding, saving and removing accounts in Settings.
3. Maya in the list of senders, and the check for a second email.
4. Open email. The tests of the other senders must pass unchanged.
5. The page wording, the privacy page and the docs.

## Risks

- **A payment straight from the Maya wallet hasn't been identified.** The receipts looked at were paid by card or QR Ph. If Maya prints something else for the wallet, the receipt is recorded as not readable. The statement still brings the payment in.
- **Two accounts with the same last 4 digits.** Settings refuses the second one, as it does for cards. A card and a QR Ph account may share digits.
- **The first receipt from a new account.** It's recorded with "has no YNAB account" and its last 4 digits, so the owner knows which one to add. That one is entered by hand.
- **The same shop paid twice for the same amount.** The references differ, so both are imported.
- **Someone imitating Maya.** Gmail also matches the sender's name, which can be faked. An entry made that way is unapproved, so it can be seen and rejected in YNAB.
- **Saving the run fails after the upload.** The next check, or the second email, can add the payment again. The gap exists for every sender, and step 7 closes it.
- **Going back to the old version.** Maya's runs would show under Recent imports, and saving Settings there would drop the QR Ph accounts. No YNAB entry is lost.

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
| Card and QR Ph receipts give shop, date, amount and payment method | The parser |
| Mapped, unmapped and "Don't import", for both | The step's acceptance rule |
| Two emails with one reference, in one check and in two; the first imported, and the first with a problem | One payment, one transaction |
| Same shop and amount, different references | Both imported |
| Shop or total that disagree, not `Paid`, another currency, zero total, an unknown method, a missing field | Nothing guessed |
| Every error, saved run and log line, for an email with a name, account number and reference | None of them is ever there |
| Settings: add, save, reload and remove a QR Ph account; wrong or repeated digits | Set up once, kept right |
| A record from before this step | Other senders and cards stay as they were, Maya off |
| Maya on with the others off, and the reverse | Only chosen senders are searched |
| Open email | The total is next to the payment, not the date |

The parser is also tried on the real emails already looked at, outside the repo: two paid by card, and three by QR Ph, two of them the same payment. The void email must be refused. Only pass or fail goes in the pull request.

Screenshots of Settings, Receipts and Open email with made-up data, on a computer and a phone width.

By hand, after it's live: the owner adds the QR Ph accounts, turns on Maya, and the next real receipt shows in Imported receipts and in the right YNAB account.

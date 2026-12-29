# Spec: receipts from Gmail to YNAB
From: [intent.md](intent.md), approved 2026-12-29. Status: approved 2026-12-29, including concern 2 (the balance check leaves out uncleared entries).
Changed and approved 2026-12-29: Green GSM, Apple and Maya now come before manual upload. See "Order of delivery" and "Senders".

## Areas of concern

These need the product owner's decision or attention before the build.

1. **The design rests on an untested YNAB behavior.** If YNAB doesn't match a blank-memo receipt to its statement row, every GCash and card purchase is counted twice. Step 0 tests this, and a failure stops the build.
2. **The balance check would ignore uncleared entries typed by hand.** Today it counts them, on purpose (`test_uncleared_hand_entry_counts`). With blank memos, a receipt and an uncleared hand entry look the same, so both would be left out. See "Recognizing receipts".
3. **No real "email saved as PDF" has been read yet.** The upload parsers need one sample per layout, starting with GrabFood, Grab ride and Green GSM, before step 6. Names, places, references and card digits are changed before anything is committed.
4. **The privacy page is out of date now.** It says auto-import opens only emails with statement PDFs, but Grab receipts are already read. Step 1 fixes it.

## Behavior

### A receipt in YNAB

| Field | Value |
|---|---|
| Payee | `GrabFood`, `Grab` (rides), `Green GSM`, `Apple`, or the shop named on a Maya receipt |
| Memo | Blank. The app never writes one, also after the statement is matched. YNAB may add its own. |
| Amount and date | The total and local date on the receipt |
| Account | The one its payment method is mapped to |
| `import_id` | None, so YNAB treats it as entered by the user and can match the statement row to it |
| Cleared | Uncleared for GCash and cards. Cleared for GrabPay, which has no statement in the app. |
| Approved | No, as for every import |

Receipts already in YNAB keep their memos.

### Receipts: auto-import

- Each sender is off until the user turns it on. Someone already using Grab keeps it on.
- One **Payment methods** table serves every sender: GCash, GrabPay Wallet, cards by last 4 digits, and QR Ph accounts by last 4 digits (from step 5), each going to a YNAB account or "Don't import".
- **Imported receipts** lists each one with its payee, date, amount, account, and an **Open email** link. The link shows the email's text in the app, read from Gmail at that moment and not stored (changed 2026-12-29: a link into Gmail didn't open the email when the product owner tried it). Payee, date and amount are read from YNAB when the page is shown, not stored. If YNAB can't be reached, the row still shows its status and link.
- "Clear" on Recent imports doesn't remove anything from this list.
- Receipts imported before this change show only what was saved: account, status and the email link.

### Receipts: manual upload

1. The user picks one PDF: a receipt email saved as a PDF.
2. The app works out the sender and shows the payee, date, amount and payment method.
3. The user picks the YNAB account. When signed in with Google, the mapped account is already chosen.
4. The app checks for the same purchase in YNAB (see "No duplicates"), then the user confirms.

It works in local and hosted mode, without Google sign-in. The PDF is read in memory and discarded, so there's no email link afterwards. A PDF from an unsupported sender, or one with no readable text (a screenshot or a scan), is refused with a message that says why.

### Needs review

An emailed receipt waits here when its payment method isn't mapped, its merchant isn't known, its currency isn't PHP, it can't be read, or it may already be in YNAB. Each row shows the reason, **Open email**, and:

- **Import to…** an account the user picks, if the receipt could be read and is in PHP. For an unknown merchant, the user also types the payee. The app reads the email again, so the purchase isn't stored while it waits.
- **Dismiss**. The email isn't tried again.

### Pages

```
Statements                 Receipts                    Settings
├─ Auto-import             ├─ Auto-import              ├─ Gmail
│   wallets, passwords,    │   senders, imported       ├─ YNAB and plan
│   recent imports         │   receipts, needs review  ├─ Payment methods
└─ Manual upload           └─ Manual upload            ├─ Transfer rules
                               receipt PDF             └─ Turn off and delete
```

`/` stays the statement upload and `/auto-import` stays statement auto-import, so bookmarks and the Google sign-in return still work. New: `/receipts`, `/receipts/upload` and `/settings`. Local mode has no auto-import, so it shows only the two Manual upload pages and Transfer rules.

## Design

### Recognizing receipts without a memo

This answers the intent's second open question.

`is_receipt()` in `ynab_api/format.py` looks for `Grab Ref: …` at the end of the memo. Two checks in `ynab_api/balance.py` need it: `balance_as_of()`, so a charge the bank hasn't shown isn't a mismatch, and `find_new_account_starting_balance()`, so a new account still gets its Starting Balance.

The new rule uses only what YNAB already returns. A transaction is **waiting for its statement** when it is uncleared, has no `import_id`, has no `matched_transaction_id`, and isn't a transfer. Both checks leave those out.

- It works the same signed in, signed out and in local mode.
- It fits what "uncleared" means in YNAB: the bank hasn't confirmed it yet.
- **Transfers must still count.** YNAB adds the other side of a transfer with no `import_id`, and that side is how the second wallet's row is found (`ynab_api/transfers.py`).
- The old memo rule stays for new accounts, so older receipts are still ignored there.

The cost: if a hand entry stays uncleared because its amount is wrong, the check no longer reports a mismatch. So when entries are left out, the result says so: "2 uncleared entries, ₱480.00 in total, aren't counted."

Considered and not chosen: saving receipt IDs and passing them to these checks (doesn't work signed out or locally), and marking receipts with a flag color (a flag on every receipt).

### No duplicates

| Case | What stops it |
|---|---|
| The same email, checked twice | The run log, as today |
| Uploaded as a PDF, then the email arrives | Auto-import looks in the account for an entry with the same payee, date and amount that no saved run made. If there is one, the receipt goes to Needs review. |
| The email was imported, then the PDF is uploaded | Upload finds the same payee, date and amount, and asks before adding |
| The statement was imported first | Upload and "Import to…" also look for an imported row with the same amount within 10 days, and ask before adding |
| "Import to…" clicked twice | The run is claimed in a Firestore transaction before the upload |

Two real purchases can have the same payee, date and amount. That's why nothing is skipped silently, and why auto-import ignores entries it made itself.

To know which entries it made, each receipt's run also saves `ynab_transaction_id` and `plan_id`. The list of imported receipts uses them too. Whether the ID survives YNAB's matching is part of step 0.

Known limit: if saving the run fails after the upload, the next check finds the entry and sends the receipt to Needs review. That's better than today, when it's added again.

### Senders

Each sender has a key, a Gmail search, and a function from text to a `Receipt`. The `Receipt` class and payment keys move out of `parsers/grab.py` into a shared module. Email and PDF give the same receipt in a different text order, so each sender's parser is tested on both.

**2C2P (Green GSM).** 2C2P is a payment processor, so its email names the merchant. Two real receipts had this shape (values made up):

| Field | Example |
|---|---|
| Sender and subject | `noreply@2c2p.com`, `RECEIPT FOR YOUR PAYMENT TO <MERCHANT>` |
| Amount | `You made a payment of 150.00 PHP to <MERCHANT>` |
| Date | `Transaction Date/Time : 05-Dec-2026 08:15:00 PM` |
| Paid with | `Paid via: Visa 400000XXXXXX1234` |

Only receipts for `GREEN AND SMART MOBILITY PHILIPPINES INC.` are read, with the payee `Green GSM`. Checked 2026-12-29: the email has two plain-text parts and one HTML part, and all three hold the same HTML markup. `gmail.message_text()` would return that markup twice, so this sender is read from the HTML part.

**Apple.** Subscriptions and App Store purchases, 43 emails in 2026. Looked at again on 2026-12-29: the ones opened from 2026 were paid with GCash, and two older ones with a Visa card.

| Field | Example (made up) |
|---|---|
| Sender and subject | `no_reply@email.apple.com`, `Your receipt from Apple.` or `Your invoice from Apple.` Either subject can have either layout. |
| Layout 1 | `December 5, 2026`, the items, `Subtotal`, then how it was paid and the total: `Invoice.GCASH` `₱100.00` |
| Layout 2 | `INVOICE DATE` `05 Dec 2026`, `BILLED TO` `Invoice.GCASH` or `Visa .... 1234`, the items, `TOTAL` `₱ 1,250.00`. The email holds all of it twice, for computers and for phones. |

One email is one transaction, for the total, also when it lists several items. The printed date is often the day before the email arrives in Manila. Not seen yet: an Apple receipt paid with Apple Account balance, or in two ways.

**Maya.** The receipt for paying a shop through Maya, by card or by QR Ph. 13 emails in 2026, for 11 payments.

| Field | Example (made up) |
|---|---|
| Sender and subject | `noreply@maya.ph`, `Maya \| Successful payment to <SHOP>` |
| Amount | `You sent ₱ 1,500.00 as payment for <SHOP>` |
| Date | `Payment Date and Time` `5 Dec 2026, 8:15PM` |
| Paid with | `Payment Method`: a card's last 4 digits, or for QR Ph the number of the account that paid |

Changed 2026-12-29 in [plan-step-5.md](plan-step-5.md): a number was first taken to mean "Maya Wallet", but real receipts have more than one, and none says which wallet or bank it belongs to. So the user adds each as a QR Ph account. Only its last 4 digits are saved. Maya sometimes sends one payment's receipt twice, as two emails with the same reference number, so checking the email's ID isn't enough. The run log keeps a one-way hash of the reference to recognize the second one.

Looked at on 2026-12-29 and not added: Starbucks reloads and Globe bill payments don't say how they were paid, Cebu Pacific gives only a code, BPI Online's are mostly transfers and card payments, and the rest are few or not in pesos. Their purchases still come from the statements.

### Settings

`grab_payments` becomes `payment_methods` (encrypted, same keys: `gcash`, `grabpay`, `card:1234`) and `receipt_senders`. Someone with only `grab_payments` gets their mappings copied and Grab kept on. No other sender is turned on for them.

## Privacy

- The run log also keeps the YNAB transaction and plan IDs. From step 5 it also keeps a one-way hash of a Maya receipt's reference. It never keeps a merchant, item, amount or booking ID.
- `privacy.html` changes in the same step as the behavior it describes.
- "Turn off and delete" already removes the runs, so it removes the new IDs too.
- Logs never contain a receipt's text.

## Order of delivery

Each step is its own pull request, and the app works after each one.

| Step | What | Accepted when |
|---|---|---|
| 0 | Test YNAB's matching in a spare plan | The results are recorded below |
| 1 | Blank memo, the new "waiting for its statement" rule, saved YNAB IDs, privacy page | A Grab receipt followed by its statement leaves one transaction, with no false balance warning |
| 2 | Statements, Receipts and Settings pages; imported receipts list; shared payment methods | An existing Grab user has nothing to set up again |
| 3 | Green GSM through 2C2P, from Gmail | The receipt goes to the account its card is mapped to |
| 4 | Apple, from Gmail | Both layouts go to the account that paid, once per email |
| 5 | Maya, from Gmail | A payment goes to the card's or QR Ph account's YNAB account, also once when its email comes twice |
| 6 | Manual upload of receipt PDFs: Grab and Green GSM | A saved email can be imported in local mode, and uploading it again asks first |
| 7 | Needs review | An unmapped receipt can be imported from the page, once |

The order changed on 2026-12-29: receipts from Gmail import on their own, about 100 a year from the three new senders, while a PDF has to be saved by hand each time. Manual upload was step 3, Green GSM step 4 and Needs review step 5.

Until step 7, a receipt that can't be placed is recorded with a message, as today.

### Step 0: the test

On a test account in a spare YNAB plan, through the API:

1. Create a receipt: no `import_id`, no memo, uncleared, `GrabFood`, -100.00.
2. Import a statement row: with an `import_id`, cleared, its own payee and memo, -100.00, dated two days later.
3. Read both back, approve the match in YNAB, and read them again. Note the count, IDs, payee, memo, `cleared` and `matched_transaction_id`.
4. Repeat with two receipts of the same amount and date.

| Result | Then |
|---|---|
| One transaction, with the receipt's payee | Build as designed, whatever the memo is |
| The payee becomes the statement's text | Back to the product owner: short payees are a constraint |
| The receipt's ID is gone | Save the surviving ID instead |
| Two separate transactions | Stop |

**Results, 2026-12-29:** passed, so step 1 can start.

- Each receipt and its statement row became **one** transaction, also for two receipts of the same amount and date. Two days apart, matched at once, before anything was approved in YNAB.
- It keeps the receipt's ID, date and payee (`GrabFood`), and gets `matched_transaction_id`. The statement row turned it from uncleared to **cleared**.
- **The memo stays blank.** YNAB doesn't copy the statement's memo. A receipt that has a memo keeps its own.
- The statement row isn't listed in the account any more, so its `import_id` can't be seen there. YNAB's response to the import does list both IDs, eight for four rows.

After approving the matches in YNAB:

- The transaction keeps the receipt's ID, date, payee and blank memo, and now has the statement row's `import_id`.
- Sending the same statement rows again added nothing: YNAB skipped all four.

Not tested: sending the statement again **before** the matches are approved. Then the `import_id` isn't visible in the account, so `find_already_imported()` would count those rows as new in its message. This is the same today for receipts with a memo.

## Out of scope

Screenshots and photos, foreign-currency receipts, several emails for one purchase, reading any receipt with AI, emails from before a sender was turned on, refunds, and tips added later.

## The intent's open questions

| Question | Status |
|---|---|
| Does YNAB match a blank-memo receipt? | Carried into step 0 |
| How does the statement page recognize receipts when signed out? | Answered under "Recognizing receipts", if concern 2 is accepted |

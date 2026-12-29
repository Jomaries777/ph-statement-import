# Design: Receipts as their own section, and more senders than Grab

Status: Draft, for approval
Date: 2026-12-29
Builds on: [Grab e-receipts in auto-import](2026-12-14-grab-receipts-design.md)

## Intent

Grab receipts already go to YNAB on their own. This design makes receipts a first-class part of the app: more senders, one place to say which YNAB account each payment method belongs to, and pages of their own, apart from statements.

It also changes what a receipt looks like in YNAB. The memo stays blank until the statement arrives, and the link back to the email lives in the app.

## Goals

- A receipt email becomes one unapproved YNAB transaction with the right payee and account, and a **blank memo**.
- When the statement is imported, YNAB keeps one transaction, and its memo is the statement's text.
- From the app, each imported receipt links to its email in Gmail.
- The app has separate **Statements** and **Receipts** sections, each with **Auto-import** and **Manual upload**.
- A second sender, 2C2P (the payment processor that sends Green GSM's receipts), works without mapping the same card twice.
- A receipt the app can't place waits in **Needs review**.

## Non-goals

- Reading any receipt from any sender, with or without AI.
- Receipts in a foreign currency. The card statement shows a different amount in pesos, so YNAB can't match them.
- Several emails for one purchase (e.g. a payment confirmation, then an official receipt).
- Importing emails from before a sender was turned on.
- Refunds, cancelled orders, tips added later.

## Anti-goals (failures even if it "works")

- A purchase counted twice in YNAB.
- A receipt filed under a guessed account.
- A statement import that reports a false balance mismatch, or misses a new account's Starting Balance, because receipt memos are now blank.
- Purchase details stored on the server when they can be read from YNAB or Gmail instead.

## Decisions

| | Decision | By |
|---|---|---|
| Payee | One short name per service: `GrabFood`, `Grab` (rides), `Green GSM`. Not the restaurant. | User |
| Memo | Blank until the statement arrives | User |
| Link to the email | In the app, not in the memo | User |
| Sections | Statements and Receipts, each with Auto-import and Manual upload | User |
| Payment methods | One table shared by every sender | Designer |
| Unclear receipts | Needs review, never a guess | Designer |
| Senders | A few, each with its own parser | Designer |

YNAB's API has no attachment field on a transaction, so the email itself can't go into YNAB. The payee and memo decisions together mean the restaurant and items are no longer visible in YNAB; they're in the email.

This replaces two choices in the Grab design: the memo ending in `Grab Ref: <booking ID>`, and "importing receipts by hand" as a non-goal.

## Phase 0: test the memo before building

The plan rests on two things YNAB's API documentation doesn't settle: that a blank-memo receipt still matches, and what the memo is afterwards.

In a spare YNAB plan, on a test account:

1. Create the receipt through the API: no `import_id`, no memo, `uncleared`, payee `GrabFood`, -100.00.
2. Import the statement row through the API: with an `import_id`, `cleared`, the statement's payee and memo, -100.00, dated two days later.
3. Read the account's transactions back. Note how many there are, and each one's `id`, `memo`, `payee_name`, `import_id`, `matched_transaction_id` and `cleared`.
4. Approve the match in YNAB, and read them again.
5. Repeat with two receipts of the same amount and date.

| Result | What it means |
|---|---|
| One transaction, with the statement's memo | Build as designed |
| One transaction, memo still blank | The app fills it in (Design 3) |
| Payee changed to the statement's text | Stop and decide: the short payee is a goal |
| The receipt's `id` is gone | Save the surviving `id` after matching, or Design 1 and 2 break |
| Two transactions that aren't matched | Stop: the approach doesn't hold |

Record the result in this document before starting Phase 1.

## Design

### 1. Remember which transaction each receipt made

The run log has one entry per email, with the Gmail message ID in its document ID. A receipt's run also saves **`ynab_transaction_id`** (from the upload's response) and `plan_id`.

- **Open email:** `https://mail.google.com/mail/?authuser=<their address>#all/<message ID>`, built when the page is shown.
- **Open YNAB:** opens the account. The design assumes no link to a single transaction.
- **The list's date, payee and amount are read from YNAB**, using the saved IDs, and not stored. If YNAB can't be reached, the row still shows its status and email link.
- The Receipts list has its own paging. "Clear" on Recent imports hides runs there (`runs_cleared_at`) and must not hide them here.

Receipts imported before this change have no saved transaction ID. They show the email link only.

### 2. Recognise a receipt without its memo

`is_receipt()` (`ynab_api/format.py`) looks for a memo ending `Grab Ref: A-…`. Two checks in `ynab_api/balance.py` depend on it:

- `balance_as_of()` leaves out uncleared receipts, so a charge the bank hasn't shown yet isn't a false mismatch.
- `find_new_account_starting_balance()` ignores receipts, so a new account still gets its Starting Balance.

`is_receipt()` takes the set of known receipt transaction IDs, and returns true for a transaction in the set. The old memo test stays for receipts already in YNAB. The rule that a matched receipt no longer counts as one stays too.

`ynab_api/` shouldn't read Firestore, so callers pass the IDs down: the runner has the user, and the manual page has `google_sub` in the session when the person is signed in with Google.

**Known gap.** On the manual page without Google sign-in, and in local mode, the app has no IDs. An uncleared receipt then looks like an entry made by hand, so the balance check can warn wrongly, and a new account's Starting Balance may not be set. For the first, the warning text should mention receipts. For the second, turn on receipts after the account's first statement, or sign in. Marking receipts in YNAB with a flag color would close the gap, at the cost of a flag on every receipt; not chosen.

### 3. Fill in the memo, only if Phase 0 says so

If YNAB leaves the memo blank after a match, the runner updates it after a statement import: for each new row matched to a known receipt whose memo is still blank, set the memo to the row's. Never overwrite a memo that has text, since the user may have typed it.

If the update fails, the import still counts as done, and its result says the memos weren't filled in.

### 4. One Payment methods table

Today `grab_payments` maps Grab's payment methods to YNAB accounts. A card is the same card whoever sends the receipt, so this becomes two settings:

- `payment_methods` (encrypted, as now): `gcash`, `grabpay`, `card:1234` → YNAB account, or "Don't import".
- `receipt_senders`: which senders are on. Each is off until the user turns it on.

A user with `grab_payments` and no `payment_methods` gets their mappings copied over and Grab turned on. No other sender is turned on for them. The keys keep their names.

`card:1234` is the last 4 digits only. If two cards share them, the user can't map both; the existing duplicate check already says so.

### 5. A second sender: 2C2P

2C2P is a payment processor, so its email names the merchant. Two real Green GSM receipts were read for this design. Both have:

| Field | Example (made up) |
|---|---|
| Sender and subject | `noreply@2c2p.com`, `RECEIPT FOR YOUR PAYMENT TO <MERCHANT>` |
| Amount and merchant | `You made a payment of 150.00 PHP to <MERCHANT>` |
| Date | `Transaction Date/Time : 05-Dec-2026 08:15:00 PM` |
| Paid with | `Paid via: Visa 400000XXXXXX1234` |
| Reference | `Transaction Reference: 1000000001` |

- **Merchant → payee is a list in the parser**, starting with `GREEN AND SMART MOBILITY PHILIPPINES INC.` → `Green GSM`. Another merchant goes to Needs review until it's added.
- **Amounts not in PHP** go to Needs review.
- **Check the message's text early.** Read through the Gmail connector, the body was HTML markup and the whole receipt appeared twice. `gmail.message_text()` doesn't strip tags from a `text/plain` part, so confirm what it returns for a real email, strip tags if needed, and read one copy.
- Transactions go in **uncleared**, as Grab's card receipts do.

`parsers/grab.py` has the `Receipt` class, payment keys and labels that every sender needs. Move those to a shared module. Each sender then provides a key, a Gmail query, and a function from text to `Receipt`, and `autoimport/receipts.py` loops over the senders that are on.

### 6. Needs review

A receipt lands here when its payment method isn't mapped, its merchant isn't known, its currency isn't PHP, or it can't be read. These are recorded today as `NO_WALLET` or `PARSE_ERROR`, with a message telling the user to enter it by hand.

Each row shows the reason, the email link, and:

- **Import to…** an account the user picks, when the receipt could be read. The app reads the email again, so nothing about the purchase is stored while it waits. For an unknown merchant, the user also confirms the payee.
- **Dismiss**, which keeps the run, so the email isn't tried again.

"Import to…" must be safe to click twice. Receipts have no `import_id`, so YNAB won't catch a repeat: claim the run in a Firestore transaction before uploading.

If the statement has already been imported, the receipt would be a duplicate: YNAB matches later imports to earlier entries, not the other way round. Before uploading, look for an imported row in that account with the same amount within 10 days, and ask before adding.

### 7. Pages

```
Statements                 Receipts                    Settings
├─ Auto-import             ├─ Auto-import              ├─ Gmail
│   wallets, passwords,    │   senders, imported       ├─ YNAB and plan
│   recent imports         │   receipts, needs review  ├─ Payment methods
└─ Manual upload           └─ Manual upload            ├─ Transfer rules
    today's page               Phase 5                 └─ Turn off and delete
```

- `/` stays the statement upload page and `/auto-import` stays statement auto-import, so bookmarks and the Google sign-in return still work. New: `/receipts`, `/receipts/upload` and `/settings`. `/transfer-rules` keeps its address.
- Receipts shows a count when something needs review.
- Auto-import is hosted and invite-only. In local mode, Receipts is hidden until manual receipt upload exists.
- Manual receipt upload has no tab until Phase 5. No empty pages.

### 8. Manual receipt upload (last)

Upload a PDF or screenshot, check the payee, date, amount and account, then import. The user always confirms; nothing goes to YNAB straight from the reading.

Left open: how to read a screenshot. Sending it to Gemini shares the receipt with another service, so it needs its own opt-in, like categorizing has. Typing the details beside the picture is the fallback. There's no email to link to, and the file isn't kept.

## Phases

Each one is a separate pull request, and the app works after each.

| | What | Done when |
|---|---|---|
| 0 | Test the memo in a spare plan | The result is written above |
| 1 | Grab: blank memo, saved transaction IDs, `is_receipt()` by ID, memo fill-in if needed | A receipt then a statement gives one transaction with the statement's memo, and no false mismatch |
| 2 | Statements / Receipts / Settings pages, imported receipts list, shared payment methods | An existing Grab user's mappings still work without setting anything up again |
| 3 | 2C2P, with Green GSM | A Green GSM receipt goes to the account its card is mapped to |
| 4 | Needs review actions | An unmapped receipt can be imported from the page, once |
| 5 | Manual receipt upload | Needs its own short design first |

## Privacy

`privacy.html` must change with the phase that makes it true:

- **Phase 1:** the run log also keeps the YNAB transaction and plan IDs.
- **Phase 2:** it describes receipts: which senders are searched, and that the receipt is the email's text. It now mentions only statement emails with PDF attachments and says other emails are never opened, which leaves out Grab receipts.
- **Phase 3:** 2C2P is searched only when turned on.

"Turn off and delete" already removes the runs, so it removes the saved IDs. Logs still never contain a receipt's text, merchant or items.

## Risks and known limits

- **YNAB's matching is the foundation.** Phase 0 tests it. The limits in the Grab design still apply: equal amounts, and the receipt in YNAB first.
- **Less to go on in YNAB.** With the same payee and a blank memo, two receipts of the same amount can only be told apart in the app.
- **A crash between the upload and saving the run** still creates the receipt twice on the next check, and now without a booking ID in the memo to show it. Accepted in the Grab design; still rare.
- **Email layouts change.** A changed layout must fail into Needs review, not produce a wrong amount.

## Tests

- `is_receipt()` with a known ID, an unknown ID, an old `Grab Ref` memo, and a matched receipt.
- Balance checks and new-account detection with blank-memo receipts, with and without IDs.
- The memo is filled in only when blank, and only for matched receipts.
- `grab_payments` converts to `payment_methods`; an existing user gets no new sender turned on.
- 2C2P: a normal receipt, an unknown merchant, a non-PHP amount, an unmapped card, and a changed layout.
- "Import to…" clicked twice makes one transaction.
- Fixtures are anonymized, in the shape `gmail.message_text()` returns.

## Open questions

1. What does Phase 0 show for the memo, the payee and the surviving ID?
2. Should a new account's Starting Balance be handled better when the app has no receipt IDs, or is the known gap in Design 2 acceptable?
3. How should a screenshot be read (Phase 5)?

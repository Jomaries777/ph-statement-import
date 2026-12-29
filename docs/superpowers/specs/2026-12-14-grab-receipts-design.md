# Design: Grab e-receipts in auto-import

Status: Draft, for approval
Date: 2026-12-14
Changes proposed in: [Receipts from Gmail to YNAB](../../../intent/receipts/spec.md) (blank memo, shared payment methods, manual receipt upload)

## Intent

Auto-import should also read the "Your Grab E-Receipt" emails from `no-reply@grab.com` and add each Grab purchase (GrabFood orders and rides) to YNAB. Each receipt goes into the YNAB account that paid for it: GCash, GoTyme or GrabPay.

Why: GrabPay has no statement this app imports, so today GrabPay spending only reaches YNAB if it's typed in by hand. GCash and GoTyme charges do arrive, but only with the monthly statement, and only as a bare statement line. A receipt arrives minutes after the purchase and says what was bought: the merchant, the items, the route.

## Goals

- Each new Grab receipt email becomes one YNAB transaction, unapproved, within the usual push / 15-minute poll.
- It goes to the YNAB account mapped to its payment method (GCash, GrabPay Wallet, or a card by its last 4 digits).
- When the GCash or GoTyme statement imports later, YNAB merges the statement row into the receipt's transaction instead of adding a second one.
- The run log shows each receipt like a statement run, with the same statuses.

## Non-goals

- Importing receipts by hand (upload page, command line). They're emails; auto-import only.
- Importing old receipts. Like statements, only emails after auto-import was turned on (`last_checked`) are read.
- A GrabPay statement source.
- Refunds, cancelled orders, tips added later.

## Anti-goals (failures even if it "works")

- A GCash or GoTyme charge counted twice in YNAB.
- A GCash or GoTyme statement run turning into "balance mismatch" because receipts are in the account.
- A receipt filed under the wrong account because its payment method was guessed.

## Approaches considered

| | How duplicates are avoided | Trade-off |
|---|---|---|
| **A. Let YNAB match them (chosen)** | The receipt is created with **no `import_id`**, so YNAB treats it as "user-entered". When the statement row is imported later (with its `import_id`), YNAB matches it to the receipt: same account, same amount, date within ±10 days. One transaction stays. | No matching code of ours. Depends on the receipt total equalling the statement amount, and on the receipt being in YNAB before the statement row. |
| B. Skip on statement import | Receipts get their own `import_id`; the GCash / GoTyme import skips rows that look like a Grab receipt already in YNAB. | Our own matching logic per bank, tied to each bank's wording for Grab charges. |
| C. Only GrabPay creates transactions | GCash / GoTyme receipts only add details to the statement rows later. | GCash / GoTyme Grab spending still waits for the statement. The user wants all three now. |

The user picked A. YNAB's API spec states the matching rule (`import_id` on `SaveTransaction`): "If import_id is omitted or specified as null, the transaction will be treated as a 'user-entered' transaction. As such, it will be eligible to be matched against transactions later being imported (via DI, FBI, or API)."

## What a receipt says

Read from the email's text (`gmail.message_text()`); there is no attachment. Two layouts, seen in real emails:

| | GrabFood | Ride |
|---|---|---|
| Marker | "Hope you enjoyed your food!" | "Hope you enjoyed your ride!" |
| Booking ID | `Booking code A-A1FOOD0000001AV` | `Booking ID: A-A1RIDE0000001AV` |
| Date | `Pick-up time: 12 Dec 26 11:46 +0800` | `Picked up on 06 December 2026` (date only) |
| Total | `TOTAL (INCL. TAX) ₱ 750.00` | `Total Paid ₱225.00` |
| Paid with | `Payment Method: GCash` / `GrabPay Wallet` | `Paid by` … `GrabPay Wallet` / `1234` (card's last 4) |
| Details | merchant (`Pick up location`), items, fees | ride type, pick-up and drop-off places |

## Design

1. **Parser: `statement_etl/parsers/grab.py`.** `parse_receipt(text) -> Receipt` with: kind (food / ride), booking ID, date, total, payment method (`"GCash"`, `"GrabPay Wallet"` or `"card 1234"`), and details for the memo. It raises `StatementError` with a message fit for the run log when a required field is missing or the receipt shows more than one payment method. `to_transaction(receipt) -> Transaction`, outflow, `source="grab"`, `key=` the booking ID.
2. **YNAB: no `import_id` for receipts.** `ynab_api/format.py` gets one clear way to build a transaction without an `import_id` (YNAB's "user-entered"), used only for receipts. Statement transactions are unchanged.
3. **Settings: one Grab row per payment method** on `/auto-import`: GCash, GrabPay Wallet, and any number of cards by last 4 digits, each mapped to a YNAB account or "Don't import". Stored with the user's other mappings, encrypted where the other inputs are. Each row maps to a YNAB account, not to a GCash wallet: a receipt doesn't say which GCash number paid, so a user with several GCash accounts picks the one they use with Grab (designer's call).
4. **Runner.** In `process_user()` step 3, find new Grab emails like statement emails (Gmail search, skipping message IDs already in the run log). For each: parse, look up the account by payment method, upload the one transaction, optionally let Gemini categorize it (same switch as statements), record the run. A payment method with no mapping is recorded as `NO_WALLET` with "Paid with Card ending 1234, which isn't mapped on this page. Map it for future receipts, and enter this one in YNAB yourself." The run isn't retried. Parse failures are `PARSE_ERROR`. YNAB errors behave as for statements (retry later on 429/5xx).
5. **Cleared status (designer's call).** `import_transactions()` sends every transaction as `"cleared"`. Receipts paid by GCash or a card go in **uncleared**: the bank hasn't confirmed them yet, and YNAB matches a later import against uncleared, user-entered transactions. The statement import then clears them. GrabPay receipts go in **cleared**, because no statement will ever clear them and the receipt is the only record.
6. **Balance checks as of a date, statements only.** `check_ending_balance()` today compares the statement's ending balance with the whole YNAB account balance. With receipts, the account can already hold Grab charges dated after the statement ends, so the check would wrongly report a mismatch. It changes to compare with the YNAB balance **as of the statement's last date** (account balance minus transactions dated after it). The starting check (`starting_balance_check()`, used by the manual upload page) gets the same treatment (designer's call): balance as of the day before the statement's first row. Its "after upload" figure then adds every statement row, which is right as of the statement's end, including rows YNAB will merge into a receipt. This also fixes the same false warnings from anything else entered by hand.
7. **New YNAB accounts (designer's call).** `find_new_account_starting_balance()` treats an account as new only when its one transaction is "Starting Balance". A new user's receipts can land before their first statement, so receipt transactions (no `import_id`, memo ending in a Grab booking ID) are ignored by that test. Otherwise the first statement would never set the Starting Balance and would end in "balance mismatch".

Gmail query: `from:no-reply@grab.com subject:"Your Grab E-Receipt"`.

## How it shows in YNAB (proposed, the builder may refine)

| | Payee | Memo |
|---|---|---|
| GrabFood | `GrabFood` | `Sample Wings & Steaks - Sample Mall: 1x ½ kg Garlic Parmesan · Grab Ref: A-A1FOOD0000001AV` |
| Ride | `Grab` | `Standard \| Taxi ride, 2.18 km · Grab Ref: A-A1RIDE0000001AV` |

Ride memos carry the ride type and distance, not the route: rides paid by card print the two places with no times, so they can't be told apart reliably. Every memo ends with `Grab Ref: <booking ID>`, which lets the user find the email from YNAB and lets the app recognise a receipt in YNAB. The payee stays short so YNAB's payee rules and categories work across merchants.

## Constraints and known limits

- **Matching needs the receipt first.** A statement row already in YNAB when its receipt arrives won't be matched; the receipt becomes a duplicate. Receipts arrive within minutes and statements monthly, so this only happens if a statement is imported by hand mid-month. Documented, not handled.
- **Matching needs equal amounts.** If GCash or GoTyme charges a different amount than the receipt total (e.g. a fee), YNAB won't match, and the user deletes one by hand.
- **Two identical charges** (same amount, close dates, same account) may match either way round. Both are Grab, so the result is still right.
- **No `import_id` means no YNAB-side duplicate check for receipts.** The run log (Gmail message ID) is the only guard. If the upload succeeds and writing the run fails, the next poll creates the receipt again. Rare; accepted.
- Receipts are one API call each, well inside the 40-second time budget.
- Logs never contain the receipt text, merchant, items or places (same rule as statements).

## Left to the builder

- Exact storage shape for the payment-method mappings, reusing the wallet mapping model where it fits.
- Whether Grab is a `Source` in `sources.py` or a separate, smaller registry entry: pick whichever reads clearer to a newcomer, given that `Source` today assumes a PDF statement.
- Memo length: at most 200 characters, shortening the details and never the ref.
- Fixtures: anonymized copies of the food, ride (GrabPay) and ride (card) emails' text, in the shape `gmail.message_text()` returns. The designer read three real ones through the Gmail connector (food paid by GCash, a ride paid by GrabPay Wallet, a ride paid by card) and will save them, with names, places, booking IDs and card digits changed, as `tests/fixtures/grab/*.txt` at the start of the plan. Rides come in two variants: "Standard | Taxi" with no breakdown, and "Standard" with a Breakdown table (fare, pickup fare, Ride Cover).

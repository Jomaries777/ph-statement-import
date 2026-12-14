# Grab e-receipts in auto-import: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Auto-import reads each "Your Grab E-Receipt" email and adds the purchase to the YNAB account that paid for it (GCash, GoTyme card, GrabPay), and lets YNAB merge it with the statement row that arrives later.

**Architecture:** A parser (`parsers/grab.py`) turns the email's text into a `Receipt` and a neutral `Transaction`. `ynab_api/format.py` makes it a YNAB "user-entered" transaction (no `import_id`), so YNAB matches the later statement row to it. A small module, `autoimport/receipts.py`, finds and imports receipt emails; the runner calls it before statements. The statement balance checks change to compare "as of" the statement's dates, so receipts outside the period don't cause false mismatches.

**Tech Stack:** Python 3, Flask, `ynab` SDK, `unittest`, ruff. Tests: `python -m unittest discover tests`.

**Spec:** [docs/superpowers/specs/2026-12-14-grab-receipts-design.md](../specs/2026-12-14-grab-receipts-design.md)

## Global Constraints

- Readability first: module docstrings with usage, numbered step comments, docstrings with input → output examples, one obvious place per job (CONTRIBUTING.md).
- Receipts are sent with **no `import_id`** (`null`). Statement transactions are unchanged.
- GCash and card receipts are sent `"cleared": "uncleared"`; GrabPay receipts `"cleared": "cleared"`. Everything is `approved: False`, as now.
- Gmail query: `from:no-reply@grab.com subject:"Your Grab E-Receipt"`.
- Run-log source key: `"grab"`. Never rename it (the run log is keyed by it).
- Payees: `GrabFood` for food orders, `Grab` for rides. Every receipt memo ends with `Grab Ref: <booking ID>`.
- Logs never contain receipt text, merchant, items or places.
- Only emails after `last_checked` are read (no backfill).
- Branches, stacked, one commit per task unless the task says otherwise; branch the first from `origin/main` in a worktree (the main checkout has someone's uncommitted test changes): `fix/balance-as-of-dates` (Task 1) → `feat/grab-receipt-parser` (Tasks 2–3) → `feat/grab-auto-import` (Tasks 4–6). Commit locally; push and open PRs only after asking the user.
- `ruff format --check .` and `ruff check .` pass at the end of each task.

## Review Focus

1. **HTML entities in the text.** `gmail.message_text()` strips tags but doesn't unescape, so merchants arrive as `Sample Wings &amp; Steaks` and the peso sign may be `&#8369;`. Expected: the payee/memo shows `&` and amounts parse. Test in Task 2 (`test_unescapes_html_entities`).
2. **Late-night food orders.** `Pick-up time: 13 Dec 26 00:30 +0800` is 12 Dec in UTC. Expected: the YNAB date is the Manila date, 13 Dec. Test in Task 2 (`test_food_date_is_manila_date`).
3. **Amounts with thousands separators.** `TOTAL (INCL. TAX) ₱ 1,250.00`. Expected: `Decimal("1250.00")`. Test in Task 2 (`test_amount_with_thousands_separator`).
4. **A payment method the user hasn't mapped** (a new card, `Cash`, or a split `Paid by GrabPay Wallet 100.00 1234 125.00`). Expected: never filed under a guessed account. Unmapped → `NO_WALLET` with the method named; split → `PARSE_ERROR`. Tests in Task 2 (`test_split_payment_is_an_error`) and Task 5 (`test_unmapped_card_is_recorded_as_no_account`).
5. **A receipt and its statement found in the same run.** Expected: the receipt is uploaded first, so YNAB can match the statement row to it. Test in Task 5 (`test_receipts_import_before_statements`).

---

### Task 1: Balance checks as of the statement's dates

Branch `fix/balance-as-of-dates` from `origin/main`. Also commit the spec and this plan here (first commit: `docs: Grab receipts design and plan`).

**Files:**
- Modify: `statement_etl/ynab_api/balance.py` (add `balance_as_of()`; `check_starting_balance()` takes `as_of`)
- Modify: `statement_etl/ynab_api/client.py` (`check_ending_balance()` takes `as_of`)
- Modify: `statement_etl/pipeline.py` (`starting_balance_check()`, `ending_balance_check()`, `import_statement()` pass the dates)
- Test: `tests/test_ynab_balance.py`, `tests/test_pipeline.py`

**Interfaces:**
- Produces: `balance_as_of(plan_id, account_id, as_of: date, access_token=None) -> Decimal`: the account balance minus non-deleted transactions dated after `as_of`. `check_ending_balance(..., as_of: date | None = None)` and `check_starting_balance(..., as_of: date | None = None)`: `None` keeps today's whole-balance behaviour.
- Dates: the starting check uses the day before the earliest transaction date; the ending check uses the latest transaction date (from the YNAB dicts' `"date"`, `YYYY-MM-DD`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ynab_balance.py
def test_balance_as_of_leaves_out_later_transactions(self):
    # account balance 1000.00; a -250.00 transaction dated 2026-12-02; one dated 2026-11-30
    self.assertEqual(
        balance.balance_as_of(PLAN_ID, ACCOUNT_ID, date(2026, 11, 30)), Decimal("1250.00")
    )


def test_balance_as_of_ignores_deleted_transactions(
    self,
): ...  # deleted later txn doesn't change it


# tests/test_pipeline.py
def test_ending_check_ignores_receipts_after_the_statement(self):
    # statement ends 2026-11-30 at 500.00; YNAB balance 250.00 because of a -250.00 entry on 2026-12-02
    result = pipeline.import_statement(rows, transactions, ACCOUNT_ID, PLAN_ID)
    self.assertTrue(result.ending_check["matches"])


def test_starting_check_ignores_entries_inside_the_period(self):
    # first row 2026-11-01, statement starts at 800.00; YNAB 550.00 because of a -250.00 entry on 2026-11-12
    check = pipeline.starting_balance_check(rows, transactions, ACCOUNT_ID, PLAN_ID)
    self.assertTrue(check["matches"])
```

- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_ynab_balance tests.test_pipeline -v`. Expected: `AttributeError: ... 'balance_as_of'` and two assertion failures.

- [ ] **Step 3: Implement.** `balance_as_of()` reads `get_account_by_id` and `_account_transactions(..., since_date=as_of + 1 day)`, then subtracts their amounts. In `pipeline`, pass `as_of` from the transactions' dates. Update the module docstrings' "How it works" lists and the "A mismatch usually means YNAB already has transactions after the statement period" line, which this fixes.

- [ ] **Step 4: Run the full suite:** `python -m unittest discover tests`. Expected: all pass. Existing tests that build YNAB fakes may need the extra `get_transactions_by_account` call faked.

- [ ] **Step 5: Commit:** `fix: compare statement balances with YNAB as of the statement's dates`

---

### Task 2: Grab receipt parser

Branch `feat/grab-receipt-parser` from `fix/balance-as-of-dates`.

**Files:**
- Create: `tests/fixtures/grab/food_gcash.txt`, `ride_grabpay.txt`, `ride_card.txt` (contents below, each one line, as `gmail.message_text()` returns HTML-only mail: tags out, whitespace collapsed)
- Create: `statement_etl/parsers/grab.py`
- Test: `tests/test_parsers_grab.py`

`food_gcash.txt`:
```
Hope you enjoyed your food! TOTAL ₱ 750.00 DATE | TIME Pick-up time: 12 Dec 26 11:46 +0800 Order Details Vehicle type: GrabFood Issued to Juan Dela Cruz Booking code A-A1FOOD0000001AV Pick up location: Sample Wings &amp; Steaks - Sample Mall Drop off location: Home Profile: Personal Receipt Summary Payment Method: GCash Description: Amount: 1x ½ kg Garlic Parmesan (12 pcs / 1 Dozen) ₱ 655.00 Bleu Cheese Subtotal ₱ 655.00 Delivery Fee ₱ 94.00 Green Programme Fee ₱ 1.00 TOTAL (INCL. TAX) ₱ 750.00 Rate your meal! Stay organised! Tag your rides as Personal or Business in the app Help Centre Copyright © 2021 GrabTaxi Holdings Pte. Ltd. All rights reserved.
```
`ride_grabpay.txt`:
```
Grab E-Receipt Standard | Taxi Hope you enjoyed your ride! Picked up on 06 December 2026 Booking ID: A-A1RIDE0000001AV Total Paid ₱225.00 4.9 Compliments for driver Great Personality Total Paid 225.00 Passenger Juan Dela Cruz Profile PERSONAL Paid by GrabPay Wallet 225.00 Learn more No more collecting receipts or processing claims. Got an issue? We've got your back. Lost Item Your Trip 2.18 km • 11 mins ⋮ ⋮ ⋮ Sample Office Bldg 6:33PM Sample Mall Entrance 6:45PM Grab Philippines Level 27 Sample Tower Pasig City, 1600 Philippines Follow us © Grab 2026
```
`ride_card.txt`:
```
Grab E-Receipt Standard Hope you enjoyed your ride! Picked up on 19 October 2026 Booking ID: A-A1RIDE0000002AV Total Paid ₱363.00 5.0 Compliments for driver Excellent Service Breakdown Fare 341.00 Mandatory Pickup Fare 15.00 Ride Cover opt-in To remove Ride Cover for future rides, opt out here . 7.00 Total Paid 363.00 Passenger Juan Dela Cruz Profile PERSONAL Paid by 1234 363.00 Learn more No more collecting receipts or processing claims. Your Trip 8.75 km ⋮ ⋮ Sample Tower Driveway Sample Office Bldg Grab Philippines © Grab 2026
```

**Interfaces:**
- Produces (in `statement_etl/parsers/grab.py`):
  - `PAYMENT_GCASH = "gcash"`, `PAYMENT_GRABPAY = "grabpay"`, `card_payment(last4: str) -> str` (`"1234"` → `"card:1234"`), `payment_label(payment: str) -> str` (`"gcash"` → `"GCash"`, `"grabpay"` → `"GrabPay Wallet"`, `"card:1234"` → `"Card ending 1234"`, anything else → itself).
  - `@dataclass(frozen=True) class Receipt`: `kind: str` (`"food"` / `"ride"`), `booking_id: str`, `date: date`, `total: Decimal`, `payment: str` (a key as above; an unknown label is kept as its text, e.g. `"Cash"`), `details: str` (memo text before the ref).
  - `parse_receipt(text: str) -> Receipt`. Raises `StatementError` (from `parsers/common.py`) with a message fit for the run log.
  - `to_transaction(receipt: Receipt) -> Transaction`: `source="grab"`, `key=booking_id`, `amount=-total`, payee `GrabFood` / `Grab`, `memo=f"{details} · Grab Ref: {booking_id}"`, at most 200 characters, shortening `details` with `…` and never the ref.

- [ ] **Step 1: Write the failing tests** in `tests/test_parsers_grab.py` (read fixtures with `Path(__file__).parent / "fixtures/grab"`):

```python
def test_food_receipt(self):
    r = grab.parse_receipt(FOOD)
    self.assertEqual(
        (r.kind, r.booking_id, r.date, r.total, r.payment),
        ("food", "A-A1FOOD0000001AV", date(2026, 12, 12), Decimal("750.00"), "gcash"),
    )
    self.assertEqual(
        r.details,
        "Sample Wings & Steaks - Sample Mall: 1x ½ kg Garlic Parmesan (12 pcs / 1 Dozen) Bleu Cheese",
    )


def test_ride_paid_with_grabpay(self):
    r = grab.parse_receipt(RIDE_GRABPAY)
    self.assertEqual(
        (r.kind, r.booking_id, r.date, r.total, r.payment, r.details),
        (
            "ride",
            "A-A1RIDE0000001AV",
            date(2026, 12, 6),
            Decimal("225.00"),
            "grabpay",
            "Standard | Taxi ride, 2.18 km",
        ),
    )


def test_ride_paid_by_card(self):
    r = grab.parse_receipt(RIDE_CARD)
    self.assertEqual(
        (r.payment, r.total, r.details), ("card:1234", Decimal("363.00"), "Standard ride, 8.75 km")
    )


def test_unescapes_html_entities(
    self,
): ...  # FOOD with "₱" replaced by "&#8369;" still parses 750.00
def test_food_date_is_manila_date(self): ...  # "13 Dec 26 00:30 +0800" -> date(2026, 12, 13)
def test_amount_with_thousands_separator(
    self,
): ...  # TOTAL (INCL. TAX) ₱ 1,250.00 -> Decimal("1250.00")
def test_unknown_payment_label_is_kept(self): ...  # "Paid by Cash 225.00" -> payment "Cash"
def test_split_payment_is_an_error(self):
    text = RIDE_GRABPAY.replace(
        "Paid by GrabPay Wallet 225.00", "Paid by GrabPay Wallet 100.00 1234 125.00"
    )
    with self.assertRaisesRegex(StatementError, "more than one payment method"):
        grab.parse_receipt(text)


def test_not_a_food_or_ride_receipt(
    self,
): ...  # "Hope you enjoyed your groceries!" -> StatementError
def test_missing_total_is_an_error(self): ...  # StatementError naming what's missing
def test_to_transaction(self):
    t = grab.to_transaction(grab.parse_receipt(RIDE_GRABPAY))
    self.assertEqual(
        (t.source, t.key, t.payee, t.amount, t.memo),
        (
            "grab",
            "A-A1RIDE0000001AV",
            "Grab",
            Decimal("-225.00"),
            "Standard | Taxi ride, 2.18 km · Grab Ref: A-A1RIDE0000001AV",
        ),
    )


def test_long_memo_keeps_the_ref(
    self,
): ...  # 300-char items -> len(memo) <= 200, endswith ref, "…" before " · "
```

- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_parsers_grab -v`. Expected: `ModuleNotFoundError: statement_etl.parsers.grab`.

- [ ] **Step 3: Implement `statement_etl/parsers/grab.py`.** First normalise: `html.unescape()`, then collapse whitespace, so text/plain or HTML-stripped input both work. Kind from `Hope you enjoyed your food!` / `your ride!`. Food: booking from `Booking code`, date from `Pick-up time: DD Mon YY` (take the printed local date; ignore the time and offset), total from `TOTAL (INCL. TAX) ₱`, payment from `Payment Method: <label> Description:`, details = `Pick up location` up to `Drop off location`, `: `, then the items between `Description: Amount:` and `Subtotal` with `₱ n.nn` removed. Ride: `Booking ID:`, `Picked up on DD Month YYYY`, the first `Total Paid ₱`, ride type = text between `Grab E-Receipt` and `Hope you enjoyed`, distance from `Your Trip <n> km`. Payment = the `<label> <amount>` pairs after `Paid by`, up to `Learn more` or the end; more than one pair is an error. Labels: `GCash` → `gcash`, `GrabPay Wallet` → `grabpay`, 4 digits → `card:NNNN`. Module docstring in the style of `parsers/gotyme.py`, stating that it reads an email's text, not a PDF.

- [ ] **Step 4: Run them to see them pass:** `python -m unittest tests.test_parsers_grab -v`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: parse Grab e-receipt emails`

---

### Task 3: Receipts as YNAB "user-entered" transactions

**Files:**
- Modify: `statement_etl/ynab_api/format.py`, `statement_etl/ynab_api/client.py`, `statement_etl/ynab_api/balance.py`
- Test: `tests/test_ynab_format.py`, `tests/test_ynab_client.py`, `tests/test_ynab_balance.py`

**Interfaces:**
- Consumes: `Transaction` from `grab.to_transaction()`; the memo ends with `Grab Ref: A-…`.
- Produces:
  - `to_ynab_receipt(t: Transaction, cleared: bool) -> dict`: same keys as `to_ynab()`, with `"import_id": None` and `"cleared": "cleared"` or `"uncleared"`.
  - `is_receipt(transaction) -> bool` in `format.py`: a YNAB `TransactionDetail` with `import_id` None and a memo matching `RECEIPT_REF_RE = re.compile(r"Grab Ref: A-[A-Z0-9]+$")`.
  - `import_transactions()` sends `t.get("cleared", "cleared")` and `t.get("import_id")`.
  - `find_new_account_starting_balance()` treats an account as new when, apart from receipts, its only transaction is the Starting Balance.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ynab_format.py
def test_receipt_has_no_import_id(self):
    d = format.to_ynab_receipt(grab_txn, cleared=False)
    self.assertIsNone(d["import_id"])
    self.assertEqual(d["cleared"], "uncleared")
    self.assertEqual(d["amount"], -225000)


# tests/test_ynab_client.py
def test_import_sends_receipts_uncleared_without_import_id(
    self,
): ...  # NewTransaction has import_id None, cleared "uncleared"
def test_statement_rows_still_cleared(self): ...  # unchanged default


# tests/test_ynab_balance.py
def test_account_with_only_receipts_is_still_new(
    self,
): ...  # Starting Balance + 2 receipts -> returns the Starting Balance txn
def test_account_with_a_hand_entry_is_not_new(
    self,
): ...  # Starting Balance + memo without "Grab Ref:" -> None
```

- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_ynab_format tests.test_ynab_client tests.test_ynab_balance -v`

- [ ] **Step 3: Implement** the three functions above. Update `format.py`'s docstring field list (import_id may be null for receipts, and why: YNAB matches a later import to a "user-entered" transaction with the same account and amount within ±10 days).

- [ ] **Step 4: Run the full suite:** `python -m unittest discover tests`. Expected: all pass.

- [ ] **Step 5: Commit:** `feat: send Grab receipts to YNAB as user-entered transactions`

---

### Task 4: Grab payment settings

Branch `feat/grab-auto-import` from `feat/grab-receipt-parser`.

**Files:**
- Create: `statement_etl/autoimport/receipts.py` (module docstring and `grab_payments()` only; Task 5 adds the rest)
- Modify: `statement_etl/web/auto_import.py` (`_validate_settings()`, `save_settings()`, the page context)
- Test: `tests/test_web_auto_import.py`, `tests/test_autoimport.py`

**Interfaces:**
- Stored on the user document as `grab_payments`: `store.encrypt(json.dumps({...}))` of `{payment key: {"account_id", "account_name", "enabled": bool}}`, e.g. `{"gcash": {...}, "grabpay": {...}, "card:1234": {...}}`.
- POST `/api/auto-import` body gains `"grab_payments": {"gcash": {"enabled", "account_id", "account_name"}, "grabpay": {...}, "cards": [{"last4": "1234", "enabled", "account_id", "account_name"}]}`; optional, absent means Grab off.
- Produces: `_validate_grab_payments(raw: object) -> tuple[dict | None, str | None]` in `web/auto_import.py`, and `receipts.grab_payments(user: dict) -> dict` (decrypted; `{}` when none).
- Rules: an enabled row needs an account; `last4` must match `^\d{4}$`; there can be no two cards with the same digits and at most `MAX_WALLETS_PER_SOURCE` cards. Grab rows **may** share a YNAB account with each other and with statement wallets (the "same YNAB account" check stays for statement wallets only). "Map at least one" counts enabled Grab rows too.

- [ ] **Step 1: Write the failing tests:** `test_saves_grab_payments_encrypted` (stored value isn't plain JSON; `receipts.grab_payments(user)` returns the dict), `test_grab_may_share_the_gcash_account`, `test_grab_card_needs_four_digits` (error `"Card last 4 must be 4 digits."`), `test_two_grab_cards_with_same_digits` (error), `test_grab_only_settings_are_enough`, `test_no_grab_payments_keeps_grab_off` (`grab_payments(user) == {}`).
- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_web_auto_import tests.test_autoimport -v`
- [ ] **Step 3: Implement** the validation and storage. `DELETE` ("Turn off and delete") already deletes the user document; add a test that `grab_payments` goes with it.
- [ ] **Step 4: Run the full suite.** Expected: all pass.
- [ ] **Step 5: Commit:** `feat: save which account each Grab payment method goes to`

---

### Task 5: Import receipt emails

**Files:**
- Modify: `statement_etl/autoimport/receipts.py`, `statement_etl/autoimport/runner.py` (`process_user()` steps 3–4 and its module docstring; `Progress`)
- Test: `tests/test_autoimport_receipts.py`, `tests/test_autoimport.py`

**Interfaces:**
- Consumes: `grab.parse_receipt()`, `grab.to_transaction()`, `grab.PAYMENT_GRABPAY`, `grab.payment_label()`, `format.to_ynab_receipt()`, `client.import_transactions()`, `receipts.grab_payments()`, `runner._categorize()`, `runner.SEARCH_OVERLAP`, the runner's status constants, `gmail.get_message()` / `gmail.message_text()`.
- Produces (in `autoimport/receipts.py`):
  - `SOURCE_KEY = "grab"`, `EMAIL_QUERY = 'from:no-reply@grab.com subject:"Your Grab E-Receipt"'`, `STEP_RECEIPT = "receipt"`.
  - `find_new_receipts(user: dict, gmail_token: str) -> list[str]`: message IDs since `last_checked - SEARCH_OVERLAP`, oldest first, not in the run log. `[]` when `grab_payments(user)` has nothing enabled.
  - `process_receipt(user, msg_id, gmail_token, ynab_token, progress) -> str`: steps (1) read text (`progress.report(STEP_RECEIPT, {})`), (2) parse, (3) look up the payment's mapping, (4) upload one transaction (`progress.report(pipeline.STEP_UPLOAD, {"count": 1})`), `cleared = receipt.payment == PAYMENT_GRABPAY`, then `_categorize()`, (5) `store.write_run(sub, msg_id, "grab", account_id, account_name, wallet="grab", wallet_name=f"Grab · {payment_label(payment)}", status, received_at, created, skipped=0, message, step, duration_seconds)`. Returns the status.
  - Statuses: OK; `PARSE_ERROR` with the `StatementError` text; `NO_WALLET` with `f"Paid with {payment_label(p)}, which isn't mapped on this page. Map it for future receipts, and enter this one in YNAB yourself."` for an unmapped method (nothing uploaded); a disabled method ("Don't import") records nothing and is skipped like a disabled wallet. YNAB 429/5xx raises (nothing recorded); other YNAB errors → `YNAB_ERROR`.
- `process_user()`: step 3 also collects `receipts.find_new_receipts()`; step 4 builds `Progress` with the receipts **first** (`{"source": "grab", "wallet_name": "Grab", "account_name": ""}`), processes them, then statements. The return count includes receipts.

- [ ] **Step 1: Write the failing tests** (extend `FakeGmail` from `tests/test_autoimport.py` with text-only messages; fake `client.import_transactions`):
  - `test_receipt_imports_into_the_mapped_account`: the GCash food fixture plus a `gcash` mapping → one upload to that account with `import_id` None and `cleared` "uncleared", and the run is `OK`, created 1.
  - `test_grabpay_receipt_is_cleared`
  - `test_unmapped_card_is_recorded_as_no_account`: `ride_card` with only `gcash` mapped → no upload; run `NO_WALLET`, message contains `Card ending 1234`.
  - `test_dont_import_method_is_skipped`: no upload, no run.
  - `test_unreadable_receipt_is_a_parse_error`
  - `test_receipt_is_imported_once`: a second poll finds no new receipts.
  - `test_ynab_busy_records_nothing`: 429 → raises from `process_user()`, no run, `last_checked` unchanged.
  - `test_receipts_import_before_statements`: one receipt and one GCash statement in the same poll → `import_transactions` called for the receipt before `pipeline.import_statement`.
  - `test_logs_have_no_receipt_text`: `assertLogs` output contains neither the merchant nor the booking ID.
- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_autoimport_receipts tests.test_autoimport -v`
- [ ] **Step 3: Implement** `receipts.py` (module docstring in the runner's style: what starts it, the steps, what each failure does) and the runner changes. The two modules use each other: each imports the other as a module (`from statement_etl.autoimport import runner`) and reads its names only inside functions, which is safe; say so in one line in `receipts.py`'s docstring.
- [ ] **Step 4: Run the full suite.** Expected: all pass.
- [ ] **Step 5: Commit:** `feat: import Grab e-receipts with auto-import`

---

### Task 6: The auto-import page and docs

**Files:**
- Modify: `statement_etl/web/templates/auto_import.html`, `statement_etl/web/static/auto_import.js`, `statement_etl/web/auto_import.py` (`RUN_STEPS`, `format_progress()`, page context), `README.md`, `docs/architecture.md`, `docs/getting-started.md`
- Test: `tests/test_web_auto_import.py`, `tests/e2e/test_web_flow.py` if it covers the mappings card

**Interfaces:**
- Consumes: the POST shape and `receipts.grab_payments()` from Task 4; `receipts.STEP_RECEIPT`.
- Page: under the e-wallet rows in the mappings step, a "Grab receipts" group: a GCash row and a GrabPay Wallet row (YNAB account select with "Don't import", the same control the wallet rows use), the saved card rows (last 4 input + account select + remove), and "+ Add a card". Help line: `Each Grab receipt goes to the account that paid. GCash and card receipts merge with the statement row when it's imported.` The "Auto-import is on" card lists the enabled Grab rows. `saveSettings()` sends `grab_payments` as in Task 4.
- Progress: for a `grab` row the steps are `("receipt", "Reading the receipt", "Receipt read")`, upload, and Gemini when on; no PDF or balance steps. The summary says `Importing 1 of 3 new emails` (not "statement emails").

- [ ] **Step 1: Write the failing tests:** `test_page_shows_grab_rows`, `test_page_shows_saved_grab_card`, `test_format_progress_receipt_steps` (labels `["Reading the receipt", "Uploading to YNAB"]` for a grab row with categorize off), `test_summary_says_new_emails`.
- [ ] **Step 2: Run them to see them fail:** `python -m unittest tests.test_web_auto_import -v`
- [ ] **Step 3: Implement** the template, JS and progress changes. Add a short "Grab receipts" section to `docs/getting-started.md` (what to map, the matching rule and its two limits from the spec), and add `parsers/grab.py` and `autoimport/receipts.py` to `docs/architecture.md`.
- [ ] **Step 4: Check it in the browser.** Run the app locally (`python -m statement_etl.web` with the hosted test settings `tests/e2e/test_web_flow.py` uses). Map GCash and add a card, save, reload, and confirm the rows come back. Then run `python -m unittest discover tests`, `ruff format --check .` and `ruff check .`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat: map Grab payment methods on the auto-import page`

---

## After the last task

On the hosted app (the user's call to deploy): turn on Grab with GCash mapped, wait for a real Grab receipt, and confirm it shows in YNAB uncleared with payee GrabFood or Grab. When that month's GCash statement imports, confirm YNAB merged the row into the receipt instead of adding a second one. That merge is the one thing the tests can't prove.

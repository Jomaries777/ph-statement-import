# Plan: receipts, steps 0 and 1 (from intent.md 2026-12-29)
From: [spec.md](spec.md), approved 2026-12-29. Status: approved 2026-12-29.

Two pull requests. Step 1 starts only when step 0's result is recorded in the spec and is one the spec says to build on. Steps 2 to 5 get their own plans.

## Files that change

**Step 0: test YNAB's matching**

| File | Change |
|---|---|
| `intent/receipts/matching_test.py` | New, run by hand. `create` adds the receipts and statement rows; `show` prints what YNAB has. It also sends one receipt with a memo, as the app does today, to compare with. |
| `intent/receipts/spec.md` | The results, under "Step 0: the test" |

**Step 1: blank memo**

| File | Change |
|---|---|
| `statement_etl/parsers/grab.py` | `to_transaction()` sets no memo. Remove `details`, the code that reads items and places for it, and `MEMO_LIMIT`. |
| `statement_etl/ynab_api/format.py` | New `waits_for_statement(transaction)`: uncleared, no `import_id`, no `matched_transaction_id`, no `transfer_account_id`. `is_receipt()` stays for receipts that still have the old memo. |
| `statement_etl/ynab_api/balance.py` | New `read_balance_as_of()` leaves out what `waits_for_statement()` says, and also returns how many entries it left out and their total. `balance_as_of()` returns only its balance, so its other callers don't change. `_only_starting_balance()` ignores those and old receipts. `balance_check_message()` adds the "aren't counted" line. |
| `statement_etl/ynab_api/client.py` | `check_ending_balance()` uses `read_balance_as_of()` |
| `statement_etl/web/static/app.js` | Only if the new line doesn't show as it is: `showBalanceCheck()` already prints extra message lines |
| `statement_etl/autoimport/runner.py` | Add how many entries weren't counted to a statement run's message. Not their total: the message is stored, and the spec keeps amounts out of the run log. |
| `statement_etl/autoimport/receipts.py` | Save `ynab_transaction_id` and `plan_id` with the run |
| `statement_etl/web/templates/privacy.html` | Say that Grab receipt emails are read, what a run keeps, and that payment methods are stored encrypted |
| `docs/getting-started.md`, `docs/architecture.md` | Blank memo, and the new balance rule |
| `tests/` | See Proof |

## Order of work

**Step 0**

1. Write `matching_test.py`, using the app's own `import_transactions()` so the test sends what the app sends. It takes the plan and account IDs, and refuses an account that has anything besides its Starting Balance, so it can't touch a real one.
2. The owner runs it on their computer with their own YNAB token, in a spare plan: `create`, then `show`, approve the matches in YNAB, then `show` again. The token never goes in the repo or the chat.
3. Record the results in the spec, and check them against its table.

**Step 1**

1. Tests first for `waits_for_statement()`, then the function.
2. `read_balance_as_of()` and the two balance checks, then the message line.
3. New-account detection.
4. Blank memo in the Grab parser. This comes after 1 to 3, so no commit has blank memos with the old balance rule.
5. Save the YNAB IDs with the run.
6. Privacy page and docs.

## Risks

- **YNAB doesn't match a blank-memo receipt.** Step 0 finds out before any app code changes.
- **A new account's Starting Balance.** An account whose only other entries are uncleared ones typed by hand now counts as new, so its Starting Balance is set to the statement's. Today, any hand entry prevents that. It follows from the approved rule, because those entries look the same as receipts. The manual page still says so before the upload; auto-import does it without asking.
- **Transfers.** If the other side of a transfer were left out, statements between the user's own wallets would show false mismatches. It has its own test.
- **Uncleared entries older than a year** count again, as receipts do today (`WAITING_LOOKBACK`).
- **Gemini categorizing** no longer sees the restaurant or ride details for a receipt, only the payee, amount and account.
- **Receipts already in YNAB** keep their memos and must behave as before.

## Proof

Run before the pull request, with the output pasted in it:

```bash
python -m unittest discover tests
```

```bash
ruff format --check . && ruff check .
```

New or changed tests:

| Test | Shows |
|---|---|
| `waits_for_statement()`: receipt, cleared, imported, matched, transfer | The rule itself |
| `test_uncleared_hand_entry_counts` becomes "is left out" | The approved change of behavior |
| An uncleared transfer side still counts | No false mismatch between wallets |
| New account with a blank-memo receipt, with an old receipt, and with a cleared hand entry | Only the last is not new |
| The message names the number and total left out, and says nothing when there are none | The user can see it |
| A Grab receipt is sent with no memo, for all three fixtures | Blank memo |
| A receipt's run has the YNAB ID, and no merchant, amount or booking ID | Privacy |

By hand, after deploying: one real Grab receipt arrives with a blank memo, and the next statement leaves one transaction with no false balance warning.

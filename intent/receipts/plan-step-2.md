# Plan: receipts, step 2 (from intent.md 2026-12-29)
From: [spec.md](spec.md), approved 2026-12-29. Status: approved 2026-12-29, with the four decisions below. Step numbers here are from before 2026-12-29: manual upload is now step 6 and Needs review step 7.

Step 2 is the Statements, Receipts and Settings pages, the list of imported receipts, and shared payment methods. Accepted when an existing Grab user has nothing to set up again.

## Decisions

The spec doesn't settle these. The product owner accepted each one with the plan.

1. **Three pull requests instead of one.** The spec says one per step, but this step replaces the whole auto-import page. Smaller ones are safer to check, and the app works after each.
2. **"Categorize with Gemini" moves to Settings.** It applies to statements and receipts, and the spec doesn't place it.
3. **Changing the YNAB plan clears every chosen account.** Accounts belong to a plan. The page says so and asks first. Imports stay off until accounts are chosen again.
4. **The receipts list covers the last 200 imports**, statements included, and shows at most 50 receipts. Older ones stay in YNAB. An unlimited list needs an index set up by hand in Google Cloud.

## What changes for the user

| Page | Has |
|---|---|
| `/` and `/auto-import` (Statements) | Manual upload as today. Auto-import with the wallets, PDF passwords and Recent imports, now statements only. |
| `/receipts` (Receipts) | Grab on or off, and Imported receipts with **Open email** |
| `/settings` (Settings) | Gmail, YNAB and plan, Payment methods, Gemini, a link to Transfer rules, Turn off and delete |

- Every page gets the same menu at the top. Receipts' Manual upload joins it in step 3.
- Local mode shows only the statement upload and Transfer rules, because Receipts has nothing there until step 3.
- Someone new starts in Settings, where Google sign-in returns. `/auto-import` and `/receipts` send them there until Gmail and YNAB are connected.
- A receipt that couldn't be imported is in Imported receipts with its message, until step 5 adds Needs review.

## Files that change

**2a: shared payment methods (nothing to see yet)**

| File | Change |
|---|---|
| `statement_etl/autoimport/store.py` | `payment_methods` is encrypted like `grab_payments`. `receipt_senders` is `{"grab": true}`, in plain text: it has nothing private. |
| `statement_etl/autoimport/receipts.py` | `payment_methods(user)` and `sender_enabled(user, "grab")`. With only `grab_payments` saved, the first returns those, and Grab is on if any of them is. No other sender is ever turned on this way. |
| `statement_etl/web/auto_import.py` | Saving writes the new fields. `store.save_user()` removes `grab_payments` in the same write. |

**2b: Settings page and menu**

| File | Change |
|---|---|
| `statement_etl/web/settings.py`, `templates/settings.html`, `static/settings.js` | New: the page, and `POST /api/settings` for plan, payment methods and Gemini |
| `statement_etl/web/templates/nav.html` | New: the menu, included by every page |
| `statement_etl/web/static/ynab_connect.js` | New: the YNAB connection and account lists, moved out of `auto_import.js` so both pages use one copy |
| `statement_etl/web/auto_import.py`, `templates/auto_import.html`, `static/auto_import.js` | Keep wallets, passwords and Recent imports. `POST /api/auto-import` saves only those. Google sign-in returns to `/settings`. |
| `statement_etl/web/app.py`, `templates/index.html`, `templates/transfer_rules.html`, `static/app.css` | Register the page, show the menu |
| `statement_etl/web/ynab_auth.py`, `web/transfer_rules.py`, `autoimport/receipts.py`, `templates/privacy.html`, `templates/terms.html` | Added while building: YNAB login returns to `/settings`, messages name Settings, and the legal pages show the menu |

Also settled while building 2b:

- Background checks are on while any wallet or any payment method is. Turning the last one off stops Gmail's notifications, and turning one on again starts from that moment, so emails from in between aren't imported.
- The page asks before a plan change only when a wallet has an account to lose.

**2c: Receipts page**

| File | Change |
|---|---|
| `statement_etl/web/receipts.py`, `templates/receipts.html`, `static/receipts.js` | New: the page, `POST /api/receipts/senders`, and `GET /api/receipts/details` |
| `statement_etl/autoimport/store.py` | `list_runs()` also returns each run's email ID, which the link needs |
| `statement_etl/ynab_api/client.py` | Read a plan's transactions since a date, to find receipts by ID |
| `statement_etl/web/auto_import.py` | Recent imports leaves receipts out |
| `statement_etl/web/templates/privacy.html` | Payee, date and amount are read from YNAB to show them, and not stored |

Also settled while building 2c:

- Grab's switch is only on Receipts. Saving Settings used to turn Grab on with the first payment method; now it leaves the switch alone and links to Receipts.
- The auto-import page is "On" when a wallet is on. With only receipts on, it shows the wallets to choose from.
- The import running now is shown for statements only, like Recent imports.
- `list_runs()` reads a page at a time, up to 200 runs, because Recent imports refreshes on its own.

`docs/getting-started.md` and `docs/architecture.md` change with each part they describe.

## How the main parts work

**Saving one page never erases another.** Today one save sends everything, and a save without Grab forgets it. Each page now saves only its own fields. An auto-import page left open from before the update still sends `grab_payments`: it's refused with "Reload the page", so it can't overwrite anything.

**On and off.** Background checks run while any wallet or any sender is on. Turning off the last one stops them; stored settings stay until "Turn off and delete". As today, Grab receipts are searched for only if Grab is on and at least one payment method goes to an account.

**The receipts list.** The page appears first with what's saved: status, account and **Open email**. It then asks for payee, date and amount.

- One YNAB request per plan, not per receipt. YNAB allows 200 an hour.
- Reading the whole plan also finds a receipt the user moved to another account.
- Not found: "Not in YNAB any more". YNAB can't be reached: the rows stay as they are, with one message.
- Receipts imported before step 1 have no saved YNAB ID, so they show status, account and link only.
- "Clear" on Recent imports doesn't affect this list.

**Open email** shows the email's text on a page in the app (`GET /receipts/<msg_id>`, `autoimport/email_lines.py`, `templates/receipt_email.html`). It's read from Gmail each time and not stored, and only emails imported as receipts can be opened. Changed while building 2c, approved by the product owner on 2026-12-29: the link to Gmail didn't open the email.

## Order of work

1. 2a: tests for the fallback from `grab_payments`, then the code.
2. 2b: tests for the separate saves, then Settings and the menu, then take those parts off the auto-import page.
3. 2c: email IDs and the YNAB read, then the page, then take receipts out of Recent imports. Last, so no receipt is ever missing from both lists.

Each part is merged and live before the next one starts.

## Risks

- **An existing setup stops importing.** The highest cost, so 2a ships alone and is tested with a record saved by today's version.
- **Going back to the old version after 2a.** Once settings are saved again, the old version sees no Grab mappings and stops reading receipts until they're set up again. Statements aren't affected.
- **The Gmail link.** Gmail doesn't document opening a message by its ID in the browser. The owner checks one link by hand before 2c is merged. It failed on 2026-12-29. A link that searches Gmail would depend on the same kind of address, so the app shows the email itself.
- **Two YNAB connections.** YNAB's refresh token works once, so the pages keep using the existing `/api/auto-import/ynab-session` and its lock. No second way to refresh is added.
- **Saving while an import runs.** That import finishes with the settings it started with, as today.

## Proof

Before each pull request, with the output pasted in it:

```bash
python -m unittest discover tests
```

```bash
ruff format --check . && ruff check .
```

| Part | Test | Shows |
|---|---|---|
| 2a | A record with only `grab_payments` still imports a Grab receipt into the same account | Nothing to set up again |
| 2a | The same record after a save has the new fields and not the old one | One copy of the mappings |
| 2a | All methods on "Don't import", or nothing saved: Grab stays off | No surprise emails read |
| 2b | Saving wallets keeps payment methods and senders, and the reverse | Saves don't erase each other |
| 2b | The old page's save is refused and changes nothing | Safe during the update |
| 2b | Changing the plan clears the accounts, and only after confirming | No import into the wrong plan |
| 2b | Every page, signed out, signed in, not invited and in local mode | No dead ends |
| 2c | The list with YNAB up, YNAB down, a deleted transaction, and a receipt from before step 1 | Every row has its status and link |
| 2c | "Clear" empties Recent imports, not Imported receipts | The spec's rule |
| 2c | Nothing about the purchase is written to the store | Privacy |

2b and 2c also get screenshots, with made-up data, on a computer and a phone width.

By hand, after each part is live: the owner opens the pages and checks that their Grab accounts are still there. After 2c: one real receipt is listed, and its link opens the email.

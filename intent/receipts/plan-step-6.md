# Plan: receipts, step 6, upload a receipt PDF (from intent.md 2026-12-29)
From: [spec.md](spec.md). Status: approved 2026-12-30.

Step 6 adds a page for a receipt email saved as a PDF, for Grab (food and rides) and Green GSM. Accepted when a saved email can be imported in local mode, and uploading it again asks first.

## Decisions

Approved by the product owner.

1. **One PDF, one receipt.** Gmail groups emails with the same subject, so **Print all** on a Grab conversation can put many receipts in one PDF. Such a PDF is refused, with how to print just one: open that email's ⋮ menu, then **Print**.
2. **The app never decides on its own that an upload is a duplicate.** If YNAB may already have the purchase, the page shows the entry it found and asks. The user can still add it.
3. **An email that comes after its PDF was uploaded isn't added.** It's listed in Imported receipts as "Already in YNAB", with **Open email**. If it was really a second purchase with the same payee, date and amount, the user enters it by hand until step 7 adds a button for it. This check covers Grab and Green GSM, the two that can be uploaded.
4. **Nothing about an uploaded receipt is saved.** It isn't listed in Imported receipts, because that list is made from emails. It's in YNAB only.
5. **Only Grab and Green GSM.** Apple and Maya PDFs are refused with a message naming the two that work. Gmail already brings the others in.
6. **One pull request.**

## Needed before the build

Real saved PDFs, sent in the chat and never put in the repo: one Grab food, one Grab ride and one Green GSM, saved the way the owner will save them. If that will also be from the iPhone, one from there too, because its PDF can have the text in another order.

## What changes for the user

| Page | Change |
|---|---|
| Receipts | Two pages under it, like Statements: **Manual upload** and **Auto-import** |
| Receipts, Manual upload (`/receipts/upload`) | New. Works without Google sign-in, in local and hosted mode |
| Imported receipts | "Already in YNAB" for an email whose purchase was uploaded first |
| YNAB | The same entry an email makes: payee, blank memo, unapproved, uncleared (cleared for GrabPay) |
| Privacy | Names the receipt upload: read in memory, not stored |

The new page has four steps:

1. **Receipt.** Choose the PDF and click **Read**. The page shows the payee, date, amount and how it was paid.
2. **YNAB.** Connect, as on Statements.
3. **Plan and account.** Signed in with Google, the plan and the account for that payment method are already chosen, and can be changed. If the method is set to "Don't import" or has no account, none is chosen.
4. **Add to YNAB.** If YNAB may already have it, the page shows that entry and the button becomes **Add anyway**.

## Files that change

| File | Change |
|---|---|
| `statement_etl/parsers/receipt_pdf.py` | New: a PDF's text, which sender it's from, and the `Receipt` |
| `statement_etl/parsers/grab.py` | Reads the PDF's text order too |
| `statement_etl/parsers/green_gsm.py` | Only if the real sample needs it |
| `statement_etl/ynab_api/duplicates.py` | New: finds an entry that may be the same purchase |
| `statement_etl/web/receipt_upload.py`, `templates/receipt_upload.html`, `static/receipt_upload.js` | New: the page |
| `templates/index.html`, `static/app.js` | The connect step moves to a file both upload pages use. Nothing changes on Statements. |
| `templates/nav.html`, `web/app.py`, `web/state.py` | The menu, in every mode; the new page; the receipt waiting in memory |
| `autoimport/receipts.py`, `autoimport/runner.py`, `autoimport/store.py`, `web/auto_import.py` | The check before an email is added, and its status |
| `templates/privacy.html`, `README.md`, `docs/getting-started.md`, `docs/architecture.md` | The new page |

## How the main parts work

**Reading the PDF.** It's opened in memory with `pdfplumber`, as statements are. Tried on 2026-12-29 by printing emails to PDF from a browser, outside the repo. These copies are close to a Gmail PDF but not the same:

| Email | Result with today's parser |
|---|---|
| Green GSM (made up) | Read correctly |
| Grab ride (real) | Refused: "no total found" |
| Grab food | Not tried |

The Grab ride has every field, in another order. Values here are made up:

| Field | In the PDF |
|---|---|
| Total | `₱210.00` above its label, then `Total Paid 210.00` in the breakdown |
| Paid with | `Passenger Paid by`, the passenger's name, then `GGCash 210.00`. The first G is the logo. |

So Grab's PDF gets its own rules for these two fields. The email's rules don't change. The exact rules are written from the real samples.

**Checks before anything is shown as read:**

- Exactly one receipt is in the PDF.
- The total and the amount paid must agree.
- The payment method must be one the app knows. The name printed near it is never shown, kept or logged.
- A PDF with no text (a scan or screenshot), a locked one, another sender or a missing field is refused with the reason. No message quotes the PDF.

**Looking for the same purchase.** In the chosen account, the app looks for:

| Found | Shown as |
|---|---|
| Same payee, date and amount | "This receipt may already be in YNAB" |
| An imported statement row with the same amount, within 10 days | "This may already be in YNAB from your statement" |

Two things keep this safe:

- The app looks again when **Add to YNAB** is clicked, so an entry added since then is seen.
- After it's added, the receipt is dropped from memory, so a second click can't add it twice.

**An email that arrives later.** Before adding a Grab or Green GSM email, auto-import looks in the account for the same payee, date and amount. An entry that another email made doesn't count, so two equal rides from Gmail are both added. The run log already keeps those entries' YNAB IDs. This costs one more YNAB request for each new receipt.

**Memory.** The PDF itself is discarded once it's read. Its payee, date, amount and payment method stay in this browser's session on the server until it's added. In hosted mode they go after 30 minutes without use, as for statements.

## Order of work

1. Look at the real PDFs. Make PDFs with made-up values that have the same text order, then the parser, tests first.
2. The search for the same purchase.
3. The connect step both pages share. The Statements tests must pass unchanged.
4. The page and the menu.
5. The check in auto-import.
6. The privacy page and the docs.

## Risks

- **Gmail's PDF differs from the copies tried here.** That's why the build starts with real samples. If one can't be read reliably, that receipt is left out of this step and the owner is told.
- **Different ways of saving give different text.** Chrome, Edge, "Microsoft Print to PDF" and the iPhone may not agree. Only what the samples cover is promised. Others are read correctly or refused.
- **The payee was renamed in YNAB.** The same-payee search misses it. Uploading then adds a second entry, which is unapproved and can be deleted.
- **It was uploaded to another account than its email goes to.** The search is in one account, so both are added.
- **The email comes while the user is uploading.** Both could look at the same moment and find nothing. The time for it is a second or two.
- **YNAB doesn't answer after the click.** The page says to look in YNAB before trying again. A second try also searches first.
- **Going back to the old version.** Runs marked "Already in YNAB" would show that text with a warning color. No YNAB entry is lost.

## Changes while building

- An email that's "Already in YNAB" keeps the ID of the entry it found, so Imported receipts can show its payee, date and amount, and a second email with the same ones is added as another purchase.
- If YNAB doesn't answer while a receipt is being added, the page says to look in YNAB first, and keeps the receipt. Trying again finds the entry if it was added.
- The made-up PDFs are written by a test helper (`tests/make_receipt_pdf.py`), not saved in the repo, which ignores every PDF.
- `green_gsm.py` didn't change: its PDF has the same text order as its email.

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
| A PDF of each layout gives the same receipt as its email | The parser |
| Several receipts, no text, locked, not a PDF, another sender, a missing field, totals that disagree, an unknown payment method | Refused with a reason |
| Every error and log line, for a PDF with a name, email address and booking number | None of them is ever there |
| Read, connect, choose, add, then the same PDF again | The step's acceptance rule, in a browser in local mode |
| The purchase is there from an email, from a statement 10 days away, and from one 11 days away | It asks, asks, and doesn't ask |
| Double click on **Add to YNAB** | One entry |
| The PDF first, then the email; two equal rides by email | One entry; two entries |
| Signed in: method mapped, not mapped, "Don't import" | The right account is chosen, or none |
| The Statements page | Unchanged |

The parser is also tried on the owner's real PDFs, outside the repo. Only pass or fail goes in the pull request.

Screenshots of the new page with made-up data, before and after reading, and when the purchase may already be in YNAB, at computer and phone width.

By hand, after it's live: the owner uploads one saved receipt, sees it in the right YNAB account, uploads it again and is asked first.

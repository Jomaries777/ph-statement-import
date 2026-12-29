# Intent: receipts from Gmail to YNAB
Author: Jomaries777 (repo owner). Status: approved 2026-12-29. Apple and Maya added 2026-12-29, at the product owner's request.

## Problem
Spending reaches YNAB only when the monthly statement is imported, or when it's typed in by hand.
Receipts arrive by email soon after a purchase, but only Grab's are imported today, and only from Gmail.
Statement and receipt settings share one auto-import page, which gets harder to follow with each new sender.

## Proposed outcome
A receipt becomes one YNAB transaction, with the right payee and in the account that paid for it.
Receipts come in two ways: automatically from Gmail, or by uploading the receipt email saved as a PDF.
When the statement is imported later, the purchase is still in YNAB only once.
The app links each receipt imported from Gmail to its email.
Statements and Receipts are separate sections, each with auto-import and manual upload.

## Affected users and systems
People who use auto-import, and people who upload by hand.
Gmail (read-only), the YNAB API, the app's saved settings and import history, and its privacy page.
Senders: Grab (already working from Gmail), then Green GSM, whose receipts are sent by 2C2P, then Apple and Maya.

## Constraints
The app leaves a receipt's memo blank and never fills it in later, even after the statement is matched.
YNAB transactions can't hold attachments, so the link to the email lives in the app.
Payees stay short: "GrabFood", not the restaurant's name.
The app never guesses an account. A receipt it can't place waits for review.
The same receipt imported from Gmail and uploaded as a PDF must not be added twice.
Purchase details and uploaded PDFs aren't stored on the server.
Out of scope: screenshots and photos, foreign-currency receipts, several emails for one purchase, and reading any receipt with AI.

## Open questions
None for the product owner. Two to settle in the spec:
- Does YNAB match a receipt with a blank memo to its statement row? Test this before building.
- How does the statement upload page recognize receipts already in YNAB when the user isn't signed in with Google? Without this, its balance check can give a false warning.

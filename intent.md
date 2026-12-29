# Intent: receipts from Gmail to YNAB
Author: Jomaries777 (repo owner). Status: draft.

## Problem
Spending reaches YNAB only when the monthly statement is imported, or when it's typed in by hand.
Receipts arrive by email soon after a purchase, but only Grab's are imported today.
Statements and receipts also share one auto-import page, which gets harder to follow with each new sender.

## Proposed outcome
A receipt email becomes one YNAB transaction, with the right payee and in the account that paid for it.
The memo stays blank until the statement arrives, and the purchase is never counted twice.
The app links each imported receipt to its email.
Statements and Receipts are separate sections, each with auto-import and manual upload.

## Affected users and systems
People who use the app's auto-import, and people who upload by hand.
Gmail (read-only), the YNAB API, the app's saved settings and import history, and its privacy page.
Senders: Grab (already working), then Green GSM through 2C2P.

## Constraints
YNAB transactions can't hold attachments, so the receipt stays in Gmail and the link lives in the app.
Payees stay short: "GrabFood", not the restaurant's name.
The app never guesses an account. A receipt it can't place waits for review.
Purchase details aren't stored on the server.
Not now: foreign-currency receipts, several emails for one purchase, and reading any receipt with AI.

## Open questions
Does YNAB fill in a blank memo when it matches the statement to the receipt? Test this before building.
How should the app recognize receipts on the manual statement page when the user isn't signed in with Google?
How should an uploaded screenshot of a receipt be read?

Design: [docs/superpowers/specs/2026-12-29-receipts-design.md](docs/superpowers/specs/2026-12-29-receipts-design.md)

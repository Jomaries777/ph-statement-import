# Getting started: run the app on your computer

This guide takes you from downloading the code to your first statement in YNAB. You don't need to know Python. Follow the steps for your operating system, and copy each command as it is.

The app runs only on your computer. It opens in your web browser, but the page is served from your own machine (`http://localhost:5050`), not the internet. Your statement PDF is never saved to disk, and your data goes only to YNAB.

**Time needed:** about 15 minutes the first time, then about 1 minute each time after.

## What you need

- **A YNAB account.**
- **Your statement PDF** and its password. For GCash, request a transaction history in the GCash app; it arrives by email. For GoTyme (Everyday Deposit Account), request a statement in the GoTyme app; it arrives by email.
- **Python 3.13.** Check whether you have it:

  | OS | Check | If it's missing |
  |---|---|---|
  | macOS | `python3 --version` in **Terminal** | Install from [python.org/downloads](https://www.python.org/downloads/), or `brew install python@3.13` |
  | Windows | `py --version` in **PowerShell** | Install from [python.org/downloads](https://www.python.org/downloads/). On the first screen, tick **Add python.exe to PATH**. |
  | Linux | `python3 --version` | Install `python3` and `python3-venv` with your package manager |

  It should print `Python 3.13` or newer. Other 3.x versions may work, but 3.13 is the one the tests run on.

## Step 1: Download the code

Choose one:

- **With git:**
  ```bash
  git clone https://github.com/Jomaries777/ph-statement-import.git
  ```
  ```bash
  cd ph-statement-import
  ```
- **Without git:** on the GitHub page, click **Code → Download ZIP** and unzip it. Then open Terminal (or PowerShell) in the unzipped folder, `ph-statement-import-main`. For example, type `cd ` (with a space) and drag the folder onto the window.

Run every command below from this folder.

## Step 2: Install (once)

This creates a private Python environment in a `.venv` folder inside the project, so nothing is installed system-wide.

**macOS and Linux:**
```bash
python3 -m venv .venv
```
```bash
source .venv/bin/activate
```
```bash
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
py -3.13 -m venv .venv
```
```powershell
.venv\Scripts\activate
```
```powershell
pip install -r requirements.txt
```

When the environment is active, your prompt starts with `(.venv)`.

## Step 3: Create a YNAB token (once)

1. In YNAB, open **Account Settings → Developer Settings**.
2. Click **New Token** and copy the token.
3. YNAB shows it only once. Keep it somewhere safe, such as your password manager, until step 5.

The token gives full access to your YNAB account. Never share it or post it anywhere. If it leaks, revoke it in the same screen and create a new one.

## Step 4: Start the app

**macOS and Linux:**
```bash
python -m statement_etl.web
```

**Windows:**
```powershell
python -m statement_etl.web
```

The terminal shows `Open http://localhost:5050`. **Leave this window open** while you use the app; closing it stops the app.

You'll also see a red `WARNING: This is a development server`. That's expected: it's meant for hosting the app for other people, and running it on your own computer is fine.

## Step 5: Import a statement

Open **http://localhost:5050** in your browser. The page has four steps:

1. **Statement:** pick the source (e.g. GCash or GoTyme), choose the PDF, type its password, and click **Parse**. You'll see a preview of the transactions and a check that the statement adds up.
2. **YNAB:** paste your token from step 3 and click **Connect**.
   - Leave **Remember this token on this computer** ticked to save it in your computer's secure store (macOS Keychain, Windows Credential Manager or Linux Secret Service). Next time, this step connects by itself.
   - On macOS, Keychain may ask whether `python` can use the item. Click **Always Allow**.
3. **Plan & Account:** pick your YNAB plan and the account for this wallet. The page compares the statement's starting balance with YNAB's.
4. **Upload:** click **Upload to YNAB**. The page lists the transactions it created and checks the ending balance.

The transactions arrive in YNAB **unapproved**, so you can review and categorize them there. Uploading the same statement again doesn't create duplicates.

## Step 6: Stop the app

Go back to the terminal window and press **Ctrl+C**.

## Next time

You only need to start the app again. Open a terminal in the project folder, then:

**macOS and Linux:**
```bash
source .venv/bin/activate
```
```bash
python -m statement_etl.web
```

**Windows:**
```powershell
.venv\Scripts\activate
```
```powershell
python -m statement_etl.web
```

Then open http://localhost:5050.

## Upload a receipt

This works in the app on your computer and on the hosted site, without Google sign-in. It takes **Grab** (food and rides) and **Green GSM** receipt emails.

1. **Save the email as a PDF.** In Gmail on a computer, open the email, click the **⋮** menu on that email, then **Print**, and choose **Save as PDF**. Don't use **Print all**: Gmail groups emails with the same subject, and a PDF with more than one receipt is refused.
2. **Read it.** In the app, open **Receipts** (on the hosted site, then **Manual upload**), choose the PDF and click **Read**. Check the payee, date, amount and how it was paid.
3. **Choose where it goes.** Connect to YNAB, then choose the plan and the account that paid. If you're signed in with Google on the hosted site, the account from **Settings** is already chosen.
4. **Click Add to YNAB.** It arrives unapproved with a blank memo, like a receipt from Gmail.

**If it may already be in YNAB**, the page shows the entry it found, and the button says **Add anyway**. It looks in the chosen account for the same payee, date and amount, and for a statement row with the same amount within 10 days. Add it only if it's another purchase.

An uploaded receipt isn't listed under **Imported receipts**, which lists emails. A screenshot or a scan can't be read, because it has no text.

## Receipts from Gmail (hosted auto-import)

This part is for the hosted site's **Receipts → Auto-import** page, not the app on your computer. Besides statements, it can import your **Grab** e-receipts, your **Green GSM** ride receipts (the emails come from 2C2P) your **Apple** receipts (subscriptions, iCloud+, App Store) and your **Maya** receipts (shops paid through Maya, by card or QR Ph), one YNAB transaction per receipt.

**What to map.** In **Settings**, under **Payment methods**, choose a YNAB account for each way you pay: **GCash**, **GrabPay Wallet**, and each card (click **+ Add a card** and enter its last 4 digits). For Maya receipts, also click **+ Add a QR Ph account** for each wallet or bank you scan QR codes with, and enter the last 4 digits of its account number (for a mobile wallet, often your mobile number). A card is added once, whoever the receipt is from. Leave a row on "Don't import" to skip that payment method. Each receipt goes to the account that paid for it. A receipt paid some other way, or with a card or account you haven't added, shows in **Receipts** as "No account", and nothing is sent to YNAB. That receipt isn't tried again once you map it: do that for future receipts, and enter that one in YNAB yourself.

**Turning it on.** In **Receipts**, click **Turn on Grab**, **Turn on Green GSM**, **Turn on Apple** or **Turn on Maya**; each has its own button. Receipts from before that aren't imported, except ones from about the last hour, because each search starts a little before the last one. Turning a sender off keeps your payment methods.

**Imported receipts.** The same page lists your newest receipts (up to 50, among your last 200 imports) with their status and **Open email**, which shows the email's text in the app: what you paid for, the total and the reference number, without pictures and ads. It's read from your Gmail when you tap it, so it needs the email to still be there. Payee, date and amount are read from YNAB when you open the page, so they show what's there now, also after you edit or move one. "Not in YNAB any more" means it was deleted there. Receipts imported before December 29, 2026 show only their status, account and link. **Clear** on Recent imports doesn't empty this list.

**Already in YNAB.** If you uploaded a Grab or Green GSM receipt as a PDF, or typed it in yourself, and its email arrives later, the email is listed as "Already in YNAB" and isn't added again. That's when the account has an entry with the same payee, date and amount that no other email made. If it was really a second purchase, enter it in YNAB yourself.

**Apple receipts.** One email is one transaction, for the total, even when it lists several subscriptions. The date is the one Apple prints, often a day before the email arrives. GCash and cards are read. A receipt paid another way, or partly with your Apple Account balance, shows an error in **Receipts** and nothing is sent to YNAB. If you turned off renewal receipts in your Apple account, there is no email to import. Refunds come in with your statement.

**Maya receipts.** The payee is the shop's name as Maya prints it. For a QR Ph payment, Maya shows only the number of the account that paid, not which wallet or bank it is. If you're not sure which one it is, tap **Open email** and look at the number under "Payment Method". Maya sometimes sends the same receipt twice. The second one shows as "Repeat email" and isn't added again. Emails about failed or voided payments aren't read, so if a payment is voided after its receipt was imported, delete that entry in YNAB.

**How it meets your statement.** A GCash, card or QR Ph receipt arrives in YNAB first, **uncleared**. When your GCash or bank statement is imported later, YNAB sees the same charge (same account, same amount, a date within 10 days) and merges it with the receipt, so you keep one transaction, not two. GrabPay Wallet receipts are **cleared** right away, because no statement will ever confirm them. So map GrabPay Wallet to an account of its own: in an account that also gets statements, no statement row matches a GrabPay receipt, and that statement shows a balance warning.

**What it looks like in YNAB.** The payee is **GrabFood**, **Grab** (rides), **Green GSM**, **Apple** or, for Maya, the shop, and the memo is blank. It stays blank after the statement is matched, because YNAB keeps the receipt's memo. The email says what you bought. Receipts imported by older versions keep the memo they have.

**Uncleared entries and the balance check.** Entries that no statement has confirmed yet are left out of a statement's balance check, so a charge your bank posts in the next cycle doesn't make this statement's balance look wrong. That goes for receipts and for uncleared entries you typed in yourself, which look the same. The result says how many were left out: if one stays uncleared after its statement is imported, check its amount. In a new YNAB account that has only uncleared entries, the first statement still sets the Starting Balance.

**Known limits.**
- **The receipt has to be in YNAB before the statement row.** Receipts arrive within minutes, so this only bites if you import a statement by hand in the middle of the month. If a statement row is already in YNAB when its receipt arrives, YNAB keeps both, and you delete one.
- **The amounts have to match.** If GCash or your bank charged a different amount than the receipt total (for example a fee), YNAB can't match them, and you delete one by hand.
- **YNAB matches on account, amount and date, not on the payee.** Any charge of the same amount in the same account within 10 days of a receipt can be merged with it, even one from another shop. Check the merged transaction if two charges of the same amount are close together.
- **For Apple and Maya, the run log is the only guard against a receipt imported twice.** Receipts go to YNAB without an import ID (that's what lets YNAB merge them), so YNAB can't spot a repeat. If the upload works but recording the run fails, the next check imports that receipt again, and you delete one. For Grab and Green GSM, the next check finds the entry and shows "Already in YNAB".

## Updating to a new version

- **With git:** run `git pull`, then `pip install -r requirements.txt` with the environment active.
- **From a ZIP:** download and unzip the new version, then repeat step 2 in the new folder. If you made a `.env` file, copy it over.

A token you saved with **Remember this token** stays on your computer, so you won't need to enter it again.

## Optional settings (`.env`)

The web app works without any settings file. Create one only if you want to:
- **use a different port** than 5050: set `APP_PORT`
- **use the command line instead of the page:** see [Command line](../README.md#command-line) in the README

To create it:
```bash
cp .env.example .env
```
This works in PowerShell too.

Open `.env` in any text editor and fill in what you need; each line is explained in the file. Leave the rest empty. `FLASK_SECRET_KEY` isn't needed on your own computer; the app makes a new one each run.

Never share or commit `.env`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `python3: command not found`, or `py` isn't recognized | Python isn't installed or isn't on PATH. Install it (see [What you need](#what-you-need)). On Windows, rerun the installer and tick **Add python.exe to PATH**. |
| `ModuleNotFoundError: No module named 'flask'` | The environment isn't active. Run the activate command from [Next time](#next-time), then try again. |
| Windows: "running scripts is disabled on this system" when activating | Skip activating, and run the app with the environment's Python directly: `.venv\Scripts\python -m statement_etl.web` |
| macOS: the terminal stops before printing `Open http://localhost:5050` | The app is reading your saved token, and macOS is asking for permission in a Keychain dialog, which may be behind other windows. Click **Always Allow**. This happens again after you update or recreate `.venv`. |
| `Address already in use`, or the page doesn't load | Another program uses port 5050. Set `APP_PORT=5051` in `.env` (see above) and open http://localhost:5051. |
| "Wrong password" after **Parse** | Check the PDF password. For GCash it's your registered last name in lowercase plus the last 4 digits of your mobile number, e.g. `delacruz1234`. For GoTyme it's your date of birth as `MMDDYYYY`, e.g. `01311990`. |
| The starting or ending balance doesn't match YNAB | It's a warning, not an error, and the upload is still allowed. Usually the YNAB account has transactions from before the statement period, or some transactions were entered by hand. Compare them in YNAB. |
| YNAB says the token is invalid | It may have been revoked. Create a new one (step 3). If you ticked **Remember**, the app removes the old one and asks again. |

Still stuck? [Open an issue](https://github.com/Jomaries777/ph-statement-import/issues). Remove names, account numbers and amounts first, and never attach a statement.

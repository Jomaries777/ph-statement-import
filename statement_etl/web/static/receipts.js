// The /receipts page's script (templates/receipts.html): turning a sender
// on and off, and each receipt's payee, date and amount, read from YNAB.
// Uses the helpers of ynab_connect.js.

async function switchSender(event) {
  const btn = event.currentTarget;
  btn.disabled = true;
  message("senders-msg", "");
  try {
    await postJson("/api/receipts/senders", { [btn.dataset.sender]: btn.dataset.turnOn === "true" });
    window.location.reload();
  } catch (err) {
    message("senders-msg", err.message);
    btn.disabled = false;
  }
}

// What YNAB has for one receipt; null when it was deleted there
function showDetails(row, details) {
  if (!details) {
    const badge = row.querySelector(".badge");
    badge.className = "badge muted-badge";
    badge.textContent = "Not in YNAB any more";
    return;
  }
  row.querySelector(".receipt-payee").textContent = details.payee || "No payee";
  row.querySelector(".receipt-amount").textContent = details.amount;
  row.querySelector(".receipt-date").textContent = details.date;
  // The account it's in now, if it was moved
  const account = row.querySelector(".receipt-account");
  if (account) account.textContent = details.account;
}

// The rows already show what's saved, so without YNAB they stay as they are
async function loadDetails() {
  const rows = Array.from(document.querySelectorAll("#receipt-list li[data-in-ynab]"));
  if (!rows.length) return;
  let problem = "";
  try {
    const { connected, reason } = await ynabConnection(true);
    if (connected) {
      const { receipts } = await api("/api/receipts/details");
      rows.forEach((row) => {
        if (row.dataset.msgId in receipts) showDetails(row, receipts[row.dataset.msgId]);
      });
    } else {
      problem = reason || "Connect to YNAB again.";
    }
  } catch (err) {
    problem = err.message;
  }
  if (problem) {
    $("details-text").textContent = `Payee, date and amount couldn't be read from YNAB. ${problem}`;
    show($("details-msg"));
  }
}

document.querySelectorAll("button[data-sender]").forEach((btn) => {
  btn.addEventListener("click", switchSender);
});
loadDetails();

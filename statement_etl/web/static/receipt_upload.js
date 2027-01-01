// The /receipts/upload page's script (templates/receipt_upload.html): read a
// receipt PDF, choose where it goes, and add it. Talks to receipt_upload.py;
// connecting to YNAB and the plan and account selects are in connect_step.js.
const mainEl = $("receipt-main");
const state = {
  connected: false,
  plans: [],
  savedPlanId: mainEl.dataset.planId, // the plan in Settings, when signed in with Google
  receipt: JSON.parse(mainEl.dataset.receipt), // read and not added yet, or null
  found: null, // entries that may be the same purchase; null until checked
  checkId: 0, // the newest check: an older answer is dropped
  busy: false,
};

function postJson(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function target() {
  return { plan_id: $("plan").value, account_id: $("account").value };
}

// ---- step state ------------------------------------------------------------

function refreshSteps() {
  const accountId = $("account").value;
  $("card-receipt").classList.toggle("complete", !!state.receipt);
  $("card-ynab").classList.toggle("complete", state.connected);
  $("card-target").classList.toggle("disabled", !state.connected);
  $("card-target").classList.toggle("complete", state.connected && !!accountId);

  const ready = !!state.receipt && state.connected && !!accountId;
  const added = $("card-upload").classList.contains("complete");
  $("card-upload").classList.toggle("disabled", !ready && !added);
  // Only once it's known whether YNAB may already have it
  $("upload-btn").disabled = !ready || state.busy || state.found === null;
  if (!state.busy) {
    $("upload-btn").textContent = state.found && state.found.length ? "Add anyway" : "Add to YNAB";
  }
  $("upload-summary").textContent = ready
    ? `${state.receipt.payee} ${state.receipt.amount} → ` +
      `${$("plan").selectedOptions[0].text} / ${$("account").selectedOptions[0].text}`
    : added ? "" : "Read a receipt, connect to YNAB and choose an account.";

  const pill = $("status-pill");
  pill.textContent = state.connected ? "● Connected" : "○ Not connected";
  pill.classList.toggle("on", state.connected);
  show($("ynab-on"), state.connected);
  show($("ynab-off"), !state.connected);
}

// ---- ① Receipt -------------------------------------------------------------

// "2026-12-05" -> "Dec 5, 2026"
function formatDate(day) {
  return new Date(`${day}T00:00:00`).toLocaleDateString("en-US",
    { month: "short", day: "numeric", year: "numeric" });
}

function showReceipt(receipt) {
  state.receipt = receipt;
  show($("receipt"), !!receipt);
  if (receipt) {
    $("receipt-payee").textContent = receipt.payee;
    $("receipt-amount").textContent = receipt.amount;
    $("receipt-date").textContent = formatDate(receipt.date);
    $("receipt-paid-with").textContent = receipt.paid_with;
  }
  chooseMappedAccount();
}

$("receipt-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("read-btn").disabled = true;
  $("read-btn").textContent = "Reading…";
  message("receipt-msg", "");
  message("upload-msg", "");
  show($("added"), false);
  $("card-upload").classList.remove("complete");
  let receipt = null;
  try {
    receipt = await api("/api/receipt/parse", { method: "POST", body: new FormData(e.target) });
  } catch (err) {
    message("receipt-msg", err.message);
  }
  $("read-btn").disabled = false;
  $("read-btn").textContent = "Read";
  showReceipt(receipt);
  await checkYnab();
});

// ---- ③ Plan & Account ------------------------------------------------------

// The account this payment method goes to in Settings. It's in the plan saved
// there; for a method with none, the user picks.
function chooseMappedAccount() {
  const { receipt } = state;
  const inSavedPlan = !!state.savedPlanId && $("plan").value === state.savedPlanId;
  show($("account-note"), false);
  if (!receipt || !inSavedPlan) return;
  const select = $("account");
  select.value = receipt.account_id;
  if (receipt.account_id && select.value === receipt.account_id) return;
  select.value = "";
  $("account-note").textContent =
    `${receipt.paid_with} has no account in Settings, so choose one here.`;
  show($("account-note"));
}

// connect_step.js: the Account select has another plan's accounts
function accountsLoaded() {
  chooseMappedAccount();
  checkYnab();
}

$("plan").addEventListener("change", () => { checkYnab(); loadAccounts(); });
$("account").addEventListener("change", () => { show($("account-note"), false); checkYnab(); });

// ---- ④ Add to YNAB ---------------------------------------------------------

function showFound(found) {
  state.found = found;
  const box = $("found");
  box.replaceChildren();
  show(box, !!found && found.length > 0);
  if (!found || !found.length) return;
  const title = document.createElement("strong");
  title.textContent = found.some((f) => f.kind === "entry")
    ? "⚠ This receipt may already be in YNAB"
    : "⚠ This may already be in YNAB from your statement";
  const list = document.createElement("ul");
  found.forEach((f) => {
    const li = document.createElement("li");
    li.textContent = `${f.payee || "No payee"} · ${formatDate(f.date)} · ${f.amount}`;
    list.append(li);
  });
  const note = document.createElement("div");
  note.textContent = "Add it only if this is another purchase.";
  box.append(title, list, note);
}

// May the chosen account already have this purchase?
async function checkYnab() {
  const id = ++state.checkId;
  showFound(null);
  refreshSteps();
  if (!state.receipt || !state.connected || !$("account").value) return;
  message("upload-msg", "Checking whether it's already in YNAB…", "info");
  try {
    const { found } = await postJson("/api/receipt/check", target());
    if (id !== state.checkId) return;
    message("upload-msg", "");
    showFound(found);
    refreshSteps();
  } catch (err) {
    if (id !== state.checkId) return;
    message("upload-msg", "");
    handleYnabError(err, "upload-msg");
  }
}

$("upload-btn").addEventListener("click", async () => {
  state.busy = true;
  $("upload-btn").textContent = "Adding…";
  message("upload-msg", "");
  refreshSteps();
  try {
    const seen = state.found.map((f) => f.id);
    const { ynab_url: ynabUrl } = await postJson("/api/receipt/upload", { ...target(), seen });
    message("upload-msg", `${state.receipt.payee} ${state.receipt.amount} was added to YNAB (unapproved).`, "ok");
    $("ynab-link").href = ynabUrl;
    show($("added"));
    $("card-upload").classList.add("complete");
    $("receipt-form").reset();
    showFound(null);
    showReceipt(null);
  } catch (err) {
    // An entry added since the check: show it, and let the user decide again
    if (err.body && err.body.found) showFound(err.body.found);
    else handleYnabError(err, "upload-msg");
  } finally {
    state.busy = false;
    refreshSteps();
  }
});

// ---- start: restore state (e.g. after the YNAB login) ----------------------

(async function init() {
  showLoginError();
  showReceipt(state.receipt);
  try {
    let status = await api("/api/status");
    showConnectOptions(status);
    // Auto-import's saved YNAB connection, so there's no need to log in again
    if (!status.connected && mainEl.dataset.hasSavedYnab === "true") {
      const { connected } = await api("/api/auto-import/ynab-session", { method: "POST" });
      if (connected) status = { ...status, connected, connect_error: null, token_kind: "oauth" };
    }
    if (status.token_kind) setTokenKind(status.token_kind);
    setConnected(status.connected, status.connect_error);
    if (status.connected) await loadPlans();
  } catch (err) {
    message("ynab-msg", err.message);
  }
  refreshSteps();
})();

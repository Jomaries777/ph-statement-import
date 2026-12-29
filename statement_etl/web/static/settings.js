// The /settings page's script (templates/settings.html): the YNAB connection
// and plan, payment methods, saving, and "Turn off and delete".
// Uses the helpers of ynab_connect.js.
const mainEl = $("settings-main");
const state = {
  gmailConnected: mainEl.dataset.gmailConnected === "true",
  hasSavedYnab: mainEl.dataset.hasSavedYnab === "true",
  ynabConnected: false,
  accountsLoaded: false,  // the plan's accounts are in the selects: safe to save
  saving: false,
};

// ---- payment methods: one row per way of paying (gcash, grabpay, each card and QR Ph account) ----

function paymentRows() {
  return Array.from(document.querySelectorAll("#payment-table tbody tr[data-payment]"));
}

// The rows added by their last 4 digits: payment is "card" or "qrph"
function last4Rows(payment) {
  return paymentRows().filter((row) => row.dataset.payment === payment);
}

function rowLast4(row) {
  return row.querySelector("input[data-last4]").value.trim();
}

function paymentMethods() {
  const withLast4 = (row) => ({ last4: rowLast4(row), ...readAccount(row) });
  const byPayment = (payment) => readAccount(paymentRows().find((r) => r.dataset.payment === payment));
  return {
    gcash: byPayment("gcash"),
    grabpay: byPayment("grabpay"),
    cards: last4Rows("card").map(withLast4),
    qrph: last4Rows("qrph").map(withLast4),
  };
}

// The same checks as the server's (_validate_payment_methods in settings.py)
function last4Message() {
  for (const [payment, noun] of [["card", "card"], ["qrph", "QR Ph account"]]) {
    const digits = last4Rows(payment).map(rowLast4);
    if (digits.some((d) => !/^\d{4}$/.test(d))) {
      return `${noun[0].toUpperCase()}${noun.slice(1)} last 4 must be 4 digits.`;
    }
    if (new Set(digits).size < digits.length) return `Two ${noun}s have the same last 4 digits.`;
  }
  return "";
}

function wirePaymentRow(row) {
  const last4 = row.querySelector("input[data-last4]");
  if (last4) last4.addEventListener("input", refreshState);
  const remove = row.querySelector(".remove-last4-btn");
  if (remove) {
    remove.addEventListener("click", () => {
      row.remove();
      refreshState();
    });
  }
}

// A blank card or QR Ph row from the page's template, with this plan's accounts in its select
function addLast4Row(payment) {
  const row = $(`${payment}-template`).content.firstElementChild.cloneNode(true);
  fillAccountSelect(row.querySelector(".account-select"));
  $("payment-table").querySelector(".add-wallet-row").before(row);
  wirePaymentRow(row);
  row.querySelector("input[data-last4]").focus();
  refreshState();
}

// ---- page state --------------------------------------------------------------

function refreshState() {
  const planId = $("plan").value;
  show($("ynab-on"), state.ynabConnected);
  show($("ynab-off"), !state.ynabConnected);
  $("plan").disabled = !state.ynabConnected;
  $("card-ynab").classList.toggle("complete", state.ynabConnected && !!planId);
  accountSelects().forEach((select) => { select.disabled = !state.accountsLoaded; });
  const { maxCard, maxQrph } = $("payment-table").dataset;
  $("add-card-btn").disabled = !state.accountsLoaded || last4Rows("card").length >= Number(maxCard);
  $("add-qrph-btn").disabled = !state.accountsLoaded || last4Rows("qrph").length >= Number(maxQrph);

  const problem = last4Message();
  if (problem) {
    message("save-msg", problem);
    state.shownProblem = problem;
  } else if (state.shownProblem) {
    message("save-msg", "");
    state.shownProblem = "";
  }
  $("save-btn").disabled =
    !state.gmailConnected || !state.accountsLoaded || !planId || !!problem || state.saving;
}

function setYnabConnected(on, reason) {
  state.ynabConnected = on;
  if (!on) state.accountsLoaded = false;
  if (reason) message("ynab-msg", reason);
  refreshState();
}

function ynabFailed(err) {
  if (err.body && err.body.reconnect) setYnabConnected(false, err.message);
  else message("ynab-msg", err.message);
  refreshState();
}

// ---- YNAB, its plans and their accounts ----------------------------------------

function startYnabLogin() {
  window.location.href = "/oauth/login?next=/settings";
}

async function connectYnab() {
  try {
    const { connected, reason } = await ynabConnection(state.hasSavedYnab);
    setYnabConnected(connected, reason);
    if (connected) await loadPlans();
  } catch (err) {
    ynabFailed(err);
  }
}

async function loadPlans() {
  const plans = await api("/api/plans");
  const select = $("plan");
  const savedPlanId = select.dataset.savedPlanId;
  select.replaceChildren(new Option("Choose a plan…", ""));
  plans.forEach((p) => select.add(new Option(p.name, p.id)));
  if (plans.some((p) => p.id === savedPlanId)) select.value = savedPlanId;
  else if (plans.length === 1) select.value = plans[0].id;
  await choosePlan();
}

async function choosePlan() {
  const planId = $("plan").value;
  state.accountsLoaded = false;
  refreshState();
  try {
    if (!(await loadAccounts(planId))) return;  // another plan was chosen meanwhile
    state.accountsLoaded = !!planId;
    message("ynab-msg", "");
  } catch (err) {
    ynabFailed(err);
  }
  refreshState();
}

// ---- save & delete -----------------------------------------------------------

async function saveSettings() {
  const plan = $("plan");
  const body = {
    plan_id: plan.value,
    plan_name: plan.selectedOptions[0].text,
    payment_methods: paymentMethods(),
    // only on the page when the server can categorize
    categorize: !!($("categorize") && $("categorize").checked),
  };
  state.saving = true;
  $("save-btn").textContent = "Saving…";
  message("save-msg", "");
  refreshState();
  try {
    try {
      await postJson("/api/settings", body);
    } catch (err) {
      // Another plan clears the wallets' accounts: only after a yes
      if (!err.body || !err.body.plan_change) throw err;
      if (window.confirm(`${err.message}\n\nChange the plan?`)) {
        await postJson("/api/settings", { ...body, confirm_plan_change: true });
      } else {
        return;
      }
    }
    window.location.href = "/settings?saved=1";
  } catch (err) {
    if (err.body && err.body.reconnect) setYnabConnected(false, err.message);
    message("save-msg", err.message);
  } finally {
    state.saving = false;
    $("save-btn").textContent = "Save";
    refreshState();
  }
}

async function deleteAllData() {
  $("delete-btn").disabled = true;
  $("delete-btn").textContent = "Deleting…";
  message("delete-msg", "");
  try {
    const res = await api("/api/auto-import/delete", { method: "POST" });
    show($("settings-form"), false);
    show($("card-delete"), false);
    if (res.warning) message("page-msg", "⚠ " + res.warning, "warn");
    else message("page-msg", "✓ Auto-import turned off and your stored data was deleted.", "ok");
  } catch (err) {
    message("delete-msg", err.message);
    $("delete-btn").disabled = false;
    $("delete-btn").textContent = "Turn off and delete my data";
  }
}

// ---- wire up events & initialize ---------------------------------------------

$("connect-btn").addEventListener("click", startYnabLogin);
$("reconnect-ynab-btn").addEventListener("click", startYnabLogin);
$("plan").addEventListener("change", choosePlan);
$("add-card-btn").addEventListener("click", () => addLast4Row("card"));
$("add-qrph-btn").addEventListener("click", () => addLast4Row("qrph"));
$("save-btn").addEventListener("click", saveSettings);
if ($("delete-btn")) $("delete-btn").addEventListener("click", deleteAllData);
paymentRows().forEach(wirePaymentRow);

(async function init() {
  const params = new URLSearchParams(location.search);
  if (params.size) history.replaceState(null, "", "/settings");  // a reload doesn't repeat it
  refreshState();
  if (state.gmailConnected) await connectYnab();
  const oauthError = params.get("oauth_error");
  if (oauthError) message("ynab-msg", `Could not connect to YNAB (${oauthError}). Try again.`);
})();

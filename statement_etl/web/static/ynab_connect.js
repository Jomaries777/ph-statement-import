// Shared by /settings and /auto-import, loaded before each page's own script:
// small page helpers, this browser's YNAB connection, and the YNAB account
// selects (every ".account-select" on the page).
const $ = (id) => document.getElementById(id);

// The chosen plan's YNAB accounts, once loadAccounts() has them
let ynabAccounts = [];

function show(el, on = true) {
  if (el) el.classList.toggle("hidden", !on);
}

function message(id, text, kind = "err") {
  const el = $(id);
  if (!el) return;
  el.className = "msg " + kind;
  el.textContent = text || "";
  show(el, !!text);
}

// An error keeps what the server sent with it, e.g. err.body.reconnect
async function api(path, options = {}) {
  const resp = await fetch(path, options);
  let body = null;
  try { body = await resp.json(); } catch (_) { /* non-JSON error page */ }
  if (!resp.ok) {
    const err = new Error((body && body.error) || `Request failed (${resp.status})`);
    err.body = body || {};
    throw err;
  }
  return body;
}

function postJson(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// This browser's own YNAB session, or else auto-import's saved YNAB
// connection (the browser's session ends after 30 minutes idle), so the page
// doesn't ask to log in to YNAB again while auto-import is still connected.
// -> {connected: true} or {connected: false, reason: "..." or null}
async function ynabConnection(hasSavedYnab) {
  const status = await api("/api/status");
  if (status.connected) return { connected: true };
  if (!hasSavedYnab) return { connected: false, reason: status.connect_error };
  const { connected } = await api("/api/auto-import/ynab-session", { method: "POST" });
  return {
    connected,
    reason: connected ? null : "Your saved YNAB connection has ended. Reconnect to YNAB.",
  };
}

// ---- YNAB account selects ---------------------------------------------------

function accountSelects() {
  return Array.from(document.querySelectorAll(".account-select"));
}

// The plan's accounts as a select's options, keeping the account it was saved with
function fillAccountSelect(select) {
  const savedAccountId = select.dataset.savedAccountId || "";
  select.replaceChildren(new Option("Don't import", ""));
  ynabAccounts.forEach((a) => {
    const opt = new Option(`${a.name} (${a.type}) – ${a.balance}`, a.id);
    opt.dataset.accountName = a.name;
    select.add(opt);
  });
  if (savedAccountId && ynabAccounts.some((a) => a.id === savedAccountId)) {
    select.value = savedAccountId;
  }
}

let accountsRequest = 0;  // the newest loadAccounts(): an older answer is dropped

// List a plan's accounts in every select -> true, or false when another plan
// was asked for meanwhile. Throws when YNAB can't be read; the selects then
// have no accounts, so the page must not save from them.
async function loadAccounts(planId) {
  const request = ++accountsRequest;
  ynabAccounts = [];
  accountSelects().forEach((s) => s.replaceChildren(new Option(planId ? "Loading…" : "Don't import", "")));
  let accounts = [];
  try {
    if (planId) accounts = await api(`/api/plans/${encodeURIComponent(planId)}/accounts`);
  } finally {
    if (request === accountsRequest) {
      ynabAccounts = accounts;
      accountSelects().forEach(fillAccountSelect);
    }
  }
  return request === accountsRequest;
}

// A row's YNAB account as the save takes it; no account means "Don't import"
function readAccount(row) {
  const select = row.querySelector(".account-select");
  const opt = select.selectedOptions[0];
  const enabled = !!select.value;
  return {
    enabled,
    account_id: enabled ? select.value : "",
    account_name: enabled ? (opt.dataset.accountName || opt.text) : "",
  };
}

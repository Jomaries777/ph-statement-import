// The /auto-import page's script (templates/auto_import.html): mapping wallets
// to YNAB accounts, password testing, and Recent imports. Gmail, YNAB and the
// plan are set up on /settings. Uses the helpers of ynab_connect.js.
const mainEl = $("auto-import-main");
const state = {
  enabled: mainEl.dataset.enabled === "true",
  accountsLoaded: false,  // the plan's accounts are in the selects: safe to save
  saving: false,
};

// One row per wallet: an account at a source ("gcash", "gcash-2", ...)
function walletRows() {
  return Array.from(document.querySelectorAll("#mapping-table tbody tr[data-wallet]"));
}

// The digits that tell several accounts at one source apart ("" if the row has none)
function rowAccount(row) {
  const input = row.querySelector("input[data-account-input]");
  return input ? input.value.trim() : "";
}

// "GCash" or "GCash · 0917123", as the server names wallets (sources.py wallet_name)
function walletName(row) {
  const account = rowAccount(row);
  const name = row.dataset.sourceName || row.dataset.source;
  return account ? `${name} · ${account}` : name;
}

// A source's rows: {"gcash": [row, row], "gotyme_goalsave": [row], ...}, in page order
function rowsBySource() {
  const bySource = new Map();
  walletRows().forEach((row) => {
    if (!bySource.has(row.dataset.source)) bySource.set(row.dataset.source, []);
    bySource.get(row.dataset.source).push(row);
  });
  return bySource;
}

function isMapped(row) {
  return !!row.querySelector(".account-select").value;
}

// Problems with the accounts' digits, the same checks as the server's
// (_clean_wallet_accounts in auto_import.py): each matches its pattern; with
// several rows, or on a mapped row that needs them (GoalSave), they're entered;
// and they're all different
function walletsMessage() {
  for (const rows of rowsBySource().values()) {
    const field = rows[0].querySelector("input[data-account-input]");
    if (!field) continue;
    const name = rows[0].dataset.sourceName;
    const label = field.getAttribute("aria-label");
    const pattern = new RegExp(field.dataset.pattern);
    const accounts = rows.map(rowAccount);
    if (accounts.some((a) => a && !pattern.test(a))) return field.dataset.patternError;
    if (field.dataset.required && rows.some((row) => isMapped(row) && !rowAccount(row))) {
      return `Enter the ${label} for each ${name} account.`;
    }
    if (rows.length > 1 && accounts.some((a) => !a)) {
      return `With more than one ${name} account, enter the ${label.toLowerCase()} for each.`;
    }
    if (new Set(accounts).size < accounts.length) {
      return `Two ${name} accounts have the same ${label.toLowerCase()}.`;
    }
  }
  return "";
}

// The row that holds a wallet's password inputs: its own, or with
// data-shared-password (one PDF for every account) its source's first row
function passwordRow(row) {
  if (!row.dataset.sharedPassword) return row;
  return walletRows().find((r) => r.dataset.source === row.dataset.source);
}

function readRowInputs(row) {
  const inputs = {};
  let complete = true;
  row.querySelectorAll("input[data-input]").forEach((input) => {
    const value = input.value.trim();
    inputs[input.dataset.input] = value;
    if (!value) complete = false;
  });
  return { inputs, complete };
}

// ---- step state & validation -----------------------------------------------

function refreshState() {
  let mappedCount = 0;
  let allInputsFilled = true;
  let problem = walletsMessage();
  const seenAccounts = new Map();

  accountSelects().forEach((select) => { select.disabled = !state.accountsLoaded; });

  walletRows().forEach((row) => {
    const accountId = row.querySelector(".account-select").value;
    if (!accountId) return;
    mappedCount += 1;

    const sourceName = walletName(row);
    if (seenAccounts.has(accountId) && !problem) {
      problem =
        `${seenAccounts.get(accountId)} and ${sourceName} cannot use the same YNAB account, ` +
        "because their balance checks would conflict.";
    }
    seenAccounts.set(accountId, sourceName);

    const { complete } = readRowInputs(passwordRow(row));
    if (!complete) allInputsFilled = false;
  });

  if (problem) {
    message("save-msg", problem, "err");
    state.shownRowsMessage = problem;
  } else if (state.shownRowsMessage && $("save-msg").textContent === state.shownRowsMessage) {
    message("save-msg", "");
    state.shownRowsMessage = "";
  }

  // With it on, "Don't import" everywhere can be saved: that turns statements off
  const ready =
    state.accountsLoaded && allInputsFilled && !problem && (mappedCount > 0 || state.enabled);
  $("card-mappings").classList.toggle("complete", ready && mappedCount > 0);
  $("save-btn").disabled = !ready || state.saving;
}

// ---- YNAB accounts ---------------------------------------------------------

// Connect with the YNAB connection saved in Settings and list the plan's accounts
async function connectYnab() {
  try {
    const { connected, reason } = await ynabConnection(true);
    if (connected) {
      await loadAccounts(mainEl.dataset.planId);
      state.accountsLoaded = true;
    } else {
      ynabProblem(reason);
    }
  } catch (err) {
    ynabProblem(err.message);
  }
  refreshState();
}

// Why the accounts can't be chosen, with a link to Settings; "" hides it
function ynabProblem(text) {
  $("ynab-msg").textContent = text || "";
  show($("ynab-off"), !!text);
  if (text) state.accountsLoaded = false;
}

// ---- test & save -------------------------------------------------------------

async function testSource(row) {
  const sourceKey = row.dataset.source;
  const btn = row.querySelector(".test-btn");
  const msgId = `test-msg-${row.dataset.wallet}`;
  const { inputs, complete } = readRowInputs(row);
  if (!complete) {
    message(msgId, "Fill in every password field before testing.", "err");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Testing…";
  message(msgId, "Checking your newest statement email in Gmail…", "info");
  try {
    // With the account's digits, the newest email for that account is tried
    const res = await postJson("/api/auto-import/test", {
      source: sourceKey, inputs, account: rowAccount(row) || null,
    });
    message(msgId, (res.ok ? "✓ " : "✗ ") + res.message, res.ok ? "ok" : "err");
  } catch (err) {
    message(msgId, err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Test";
  }
}

async function saveSettings() {
  const mappings = {};
  const passwordInputs = {};

  walletRows().forEach((row) => {
    const walletId = row.dataset.wallet;
    const account = readAccount(row);
    mappings[walletId] = { source: row.dataset.source, ...account };
    // A shared password goes with the source's first row, mapped or not
    const sharedFirst =
      row.dataset.sharedPassword &&
      passwordRow(row) === row &&
      rowsBySource().get(row.dataset.source).some(isMapped);
    const inputs = account.enabled || sharedFirst ? readRowInputs(row).inputs : {};
    const accountInput = row.querySelector("input[data-account-input]");
    if (accountInput && rowAccount(row)) inputs[accountInput.dataset.accountInput] = rowAccount(row);
    if (Object.keys(inputs).length) passwordInputs[walletId] = inputs;
  });

  state.saving = true;
  const label = state.enabled ? "Save changes" : "Turn on";
  $("save-btn").disabled = true;
  $("save-btn").textContent = "Saving…";
  message("save-msg", "");
  try {
    await postJson("/api/auto-import", {
      plan_id: mainEl.dataset.planId,  // the plan these accounts are from
      mappings,
      password_inputs: passwordInputs,
    });
    window.location.href = "/auto-import";
  } catch (err) {
    if (err.body && err.body.reconnect) ynabProblem(err.message);
    else message("save-msg", err.message, "err");
    state.saving = false;
    $("save-btn").textContent = label;
    refreshState();
  }
}

// ---- several accounts at one source (GCash) ----------------------------------

function wireWalletRow(row) {
  row.querySelector(".account-select").addEventListener("change", refreshState);
  row.querySelectorAll("input[data-input], input[data-account-input]").forEach((input) => {
    input.addEventListener("input", refreshState);
  });
  row.querySelector(".test-btn").addEventListener("click", () => testSource(row));
  row.querySelector(".remove-wallet-btn").addEventListener("click", () => {
    row.remove();
    refreshState();
  });
}

// "+ Add another GCash account": a copy of the source's first row, emptied,
// as wallet "gcash-2", "gcash-3", ... (the next number not in use)
function addWallet(sourceKey) {
  const rows = walletRows().filter((r) => r.dataset.source === sourceKey);
  const numbers = rows.map((r) => Number(r.dataset.wallet.split("-")[1] || 1));
  const walletId = `${sourceKey}-${Math.max(...numbers) + 1}`;

  // A copy keeps what was typed: each field goes back to what Google gave
  // (the last name; not the first account's saved value), the account's
  // digits to empty
  const row = rows[0].cloneNode(true);
  row.dataset.wallet = walletId;
  const select = row.querySelector(".account-select");
  select.dataset.savedAccountId = "";
  select.value = "";
  row.querySelectorAll("input[data-input]").forEach((input) => { input.value = input.dataset.prefill || ""; });
  row.querySelector("input[data-account-input]").value = "";
  if (row.dataset.sharedPassword) {
    // The first row's password inputs open every account's PDF (GoalSave)
    const labels = Array.from(rows[0].querySelectorAll("input[data-input]"), (i) => i.getAttribute("aria-label"));
    const note = document.createElement("span");
    note.className = "muted shared-note";
    note.textContent = `Uses the ${labels.join(", ").toLowerCase()} above`;
    const cell = row.querySelector(".inputs-cell");
    cell.querySelectorAll(".input-group, .small-note").forEach((el) => el.remove());
    cell.prepend(note);
    show(row.querySelector(".test-btn"), false);
  }
  const testMsg = row.querySelector('[id^="test-msg-"]');  // message() replaces its classes
  testMsg.id = `test-msg-${walletId}`;
  testMsg.textContent = "";
  show(testMsg, false);
  show(row.querySelector(".remove-wallet-btn"));

  rows[rows.length - 1].after(row);
  wireWalletRow(row);
  row.querySelector("input[data-account-input]").focus();
  refreshState();
}

async function clearRuns() {
  const ok = window.confirm(
    "Hide these imports from the list? Emails already imported won't be imported again.",
  );
  if (!ok) return;
  $("clear-runs-btn").disabled = true;
  try {
    await api("/api/auto-import/runs/clear", { method: "POST" });
    window.location.href = "/auto-import";
  } catch (err) {
    message("runs-msg", err.message, "err");
    $("clear-runs-btn").disabled = false;
  }
}

// ---- Recent imports: refreshed while an import runs -------------------------

// Every 3 s while an import runs (the card's data-running), every 30 s
// otherwise, and only while the page is on screen.
const RUNS_REFRESH_MS = { running: 3000, idle: 30000 };

function scheduleRunsRefresh() {
  const card = $("card-runs");
  if (!card) return;
  const wait = card.dataset.running === "true" ? RUNS_REFRESH_MS.running : RUNS_REFRESH_MS.idle;
  window.setTimeout(refreshRuns, wait);
}

async function refreshRuns() {
  const onScreen =
    document.visibilityState === "visible" && !$("auto-on-view").classList.contains("hidden");
  if (onScreen) {
    try {
      const resp = await fetch("/auto-import/runs");
      if (resp.ok) $("card-runs").outerHTML = await resp.text();
    } catch (_) {
      /* offline for a moment: the next refresh tries again */
    }
  }
  scheduleRunsRefresh();
}

// ---- wire up events & initialize -------------------------------------------

if ($("auto-setup-view")) {
  $("save-btn").addEventListener("click", saveSettings);

  if ($("edit-btn")) {
    $("edit-btn").addEventListener("click", async () => {
      // Check YNAB first, so the setup view opens already connected
      const editBtn = $("edit-btn");
      editBtn.disabled = true;
      editBtn.textContent = "Checking YNAB…";
      await connectYnab();
      editBtn.disabled = false;
      editBtn.textContent = "Edit mappings";
      show($("auto-on-view"), false);
      show($("auto-setup-view"), true);
      refreshState();
    });
  }
  if ($("cancel-edit-btn")) {
    $("cancel-edit-btn").addEventListener("click", () => {
      show($("auto-setup-view"), false);
      show($("auto-on-view"), true);
    });
  }
  // The Recent imports card is replaced on each refresh, so its button's
  // clicks are caught here rather than on the button itself
  document.addEventListener("click", (e) => {
    if (e.target.id === "clear-runs-btn") clearRuns();
  });
  if ($("card-runs")) scheduleRunsRefresh();

  walletRows().forEach(wireWalletRow);
  document.querySelectorAll(".add-wallet-btn").forEach((btn) => {
    btn.addEventListener("click", () => addWallet(btn.dataset.source));
  });

  (async function init() {
    // With auto-import on, the setup view waits for "Edit mappings", so a
    // visit that only reads the run log doesn't refresh the saved YNAB token
    refreshState();
    if (!state.enabled) await connectYnab();
  })();
}

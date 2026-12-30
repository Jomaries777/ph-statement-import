// Step ② "YNAB" (templates/connect_step.html) and the Plan and Account selects,
// for both upload pages. Loaded before the page's own script (app.js,
// receipt_upload.js), which has:
//   state            - at least {connected, plans}; savedPlanId is chosen first
//   refreshSteps()   - shows which steps are done, after any change
//   accountsLoaded() - the Account select has the chosen plan's accounts
const $ = (id) => document.getElementById(id);

// ---- small helpers ---------------------------------------------------------

function show(el, on = true) { el.classList.toggle("hidden", !on); }

function message(id, text, kind = "err") {
  const el = $(id);
  el.className = "msg " + kind;
  el.textContent = text || "";
  show(el, !!text);
}

async function api(path, options = {}) {
  const resp = await fetch(path, options);
  let body = null;
  try { body = await resp.json(); } catch (_) { /* non-JSON error page */ }
  if (!resp.ok) {
    const err = new Error((body && body.error) || `Request failed (${resp.status})`);
    err.reconnect = !!(body && body.reconnect);
    err.body = body || {};  // e.g. err.body.found
    throw err;
  }
  return body;
}

// ---- connection ------------------------------------------------------------

function setConnected(on, reason) {
  state.connected = on;
  if (!on) {
    state.plans = [];
    $("plan").replaceChildren(new Option("— connect to YNAB first —", ""));
    $("account").replaceChildren(new Option("—", ""));
  }
  if (reason) message("ynab-msg", reason);
  refreshSteps();
}

// What /api/status says this server can connect with
function showConnectOptions(status) {
  show($("connect-btn"), status.oauth_configured);
  // Hosted mode (token_allowed false) has no token field: YNAB login only
  if (status.token_allowed) {
    // "Remember" only when this computer has a secure store (Keychain, ...)
    show($("remember-row"), status.remember_available);
    if (status.remember_available) {
      $("token-note").textContent = `Ticked, it is saved in your ${status.store_name}, ` +
        "never in this folder or the browser.";
    }
  }
}

// YNAB's login page sent the browser back without connecting
function showLoginError() {
  const oauthError = new URLSearchParams(location.search).get("oauth_error");
  if (oauthError) {
    message("ynab-msg", `Could not connect to YNAB (${oauthError}). Try again.`);
    history.replaceState(null, "", location.pathname);
  }
}

// ---- ② YNAB ----------------------------------------------------------------

// Personal access token typed on the page (local mode only): the server checks
// it with YNAB first
$("ynab-off").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("token-btn").disabled = true;
  $("token-btn").textContent = "Connecting…";
  message("ynab-msg", "");
  try {
    const res = await api("/api/token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: $("ynab-token").value, remember: $("remember-token").checked }),
    });
    $("ynab-token").value = "";
    setTokenKind(res.token_kind);
    setConnected(true);
    if (res.save_error) message("ynab-msg", res.save_error, "info");
    await loadPlans();
  } catch (err) {
    message("ynab-msg", err.message);
  } finally {
    $("token-btn").disabled = false;
    $("token-btn").textContent = "Connect";
  }
});

// Optional: YNAB OAuth login (only shown when YNAB_CLIENT_ID / SECRET are in .env)
$("connect-btn").addEventListener("click", () => {
  // The login comes back to "/" unless it's told another page
  const next = location.pathname === "/" ? "" : `?next=${encodeURIComponent(location.pathname)}`;
  window.location.href = `/oauth/login${next}`;
});

// kind: "saved" (from the OS secure store), "personal" (this session only) or "oauth"
function setTokenKind(kind) {
  $("ynab-on-label").textContent =
    kind === "oauth" ? "● Connected to YNAB (YNAB login)"
    : kind === "saved" ? "● Connected with your saved token 🔒"
    : "● Connected with your personal access token";
  show($("forget-btn"), kind === "saved");
}

// Disconnect: this session only; a saved token stays for the next run
$("disconnect-btn").addEventListener("click", async () => {
  await api("/oauth/logout", { method: "POST" }).catch(() => {});
  message("ynab-msg", "");
  setConnected(false);
});

// Forget saved token: also remove it from the OS secure store
$("forget-btn").addEventListener("click", async () => {
  try {
    await api("/oauth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ forget: true }),
    });
    message("ynab-msg", "Saved token removed from this computer.", "info");
  } catch (err) {
    message("ynab-msg", err.message);
  }
  setConnected(false);
});

// ---- ③ Plan & Account ------------------------------------------------------

async function loadPlans() {
  try {
    state.plans = await api("/api/plans");
    const select = $("plan");
    select.replaceChildren(new Option("Choose a plan…", ""));
    state.plans.forEach((p) => select.add(new Option(p.name, p.id)));
    if (state.plans.some((p) => p.id === state.savedPlanId)) select.value = state.savedPlanId;
    else if (state.plans.length === 1) select.value = state.plans[0].id;
    if (select.value) await loadAccounts();
    message("target-msg", "");
  } catch (err) {
    handleYnabError(err, "target-msg");
  }
  refreshSteps();
}

async function loadAccounts() {
  const planId = $("plan").value;
  const select = $("account");
  select.replaceChildren(new Option(planId ? "Loading…" : "—", ""));
  refreshSteps();
  if (!planId) return;
  try {
    const accounts = await api(`/api/plans/${encodeURIComponent(planId)}/accounts`);
    select.replaceChildren(new Option(accounts.length ? "Choose an account…" : "No open accounts", ""));
    accounts.forEach((a) => select.add(new Option(`${a.name} (${a.type}) – ${a.balance}`, a.id)));
    accountsLoaded();
    message("target-msg", "");
  } catch (err) {
    select.replaceChildren(new Option("—", ""));
    handleYnabError(err, "target-msg");
  }
  refreshSteps();
}

function handleYnabError(err, msgId) {
  if (err.reconnect) setConnected(false, err.message);
  else message(msgId, err.message);
}

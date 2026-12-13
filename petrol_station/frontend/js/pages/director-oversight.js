/* DIRECTOR OVERSIGHT — what managers did at every location (station records are never changed here).
   Things to check: items sent to the director straight away (own expenses or closed cash/fuel warnings
   from the check amount), self-approved expenses, warnings resolved by hand, sensitive changes.
   Warnings: open and resolved, with who resolved them. Audit log: every recorded action, and a check
   that nobody changed the log behind the system's back. */
App.run(async () => {
  await App.init({ role: "DIRECTOR", title: "Oversight" });
  const page = App.$("#page");
  const params = new URLSearchParams(location.search);
  const TABS = { checks: "Things to check", warnings: "Warnings", audit: "Audit log" };
  let tab = TABS[params.get("tab")] ? params.get("tab") : "checks";
  let station = "all";
  let days = 30;
  let resolved = "0";

  page.innerHTML = `
    <div class="page-head"><div><h1>Oversight</h1>
      <p>What managers did at your locations, so a cash or fuel loss cannot be hidden. Nothing here changes any record.</p></div>
      <div class="row">
        <label class="field" style="min-width:220px"><span class="small muted">Location</span>
          <select class="input" id="location"><option value="all">All locations</option></select></label>
        <label class="field"><span class="small muted">Period</span>
          <select class="input" id="days">${[[7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"], [365, "Last year"]]
            .map(([v, l]) => `<option value="${v}" ${v === days ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      </div></div>
    <div class="tabs" id="tabs">${Object.entries(TABS).map(([k, l]) =>
      `<button type="button" class="tab ${k === tab ? "active" : ""}" data-tab="${k}">${l}</button>`).join("")}</div>
    <div id="body"></div>`;

  const change = (old, now) => {
    if (!old && !now) return "";
    const keys = [...new Set([...Object.keys(old || {}), ...Object.keys(now || {})])];
    return `<div class="small muted">${keys.map((k) => `${App.esc(App.label(k))}: ${App.esc(fmt((old || {})[k]))} → ${App.esc(fmt((now || {})[k]))}`).join("<br>")}</div>`;
  };
  const fmt = (v) => (v === null || v === undefined || v === "" ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));

  async function loadChecks() {
    const d = await App.get(`/api/director/checks${App.qs({ station, days })}`);
    fillLocations(d.locations);
    const box = App.$("#body");
    box.innerHTML = `
      <div class="card"><div class="card__head"><h2>To check now</h2>${d.to_check.length ? App.badge("CRITICAL", `${d.to_check.length} open`) : ""}</div>
        <p class="small muted">Sent to you straight away when a manager approves their own expenses of
          ${App.money(d.check_amount)} or more in one day, or closes a cash or fuel warning worth that much.
          Managers do not see these or the amount.</p>
        <div class="alert-list">${d.to_check.map((a) => `
          <div class="alert-item alert-item--CRITICAL"><div class="alert-item__icon">🔎</div>
            <div class="alert-item__body"><div class="alert-item__title">${App.esc(a.title)}</div>
              <div class="alert-item__msg">${App.esc(a.message)}</div>
              <div class="alert-item__meta">${App.esc(a.station || "")} · ${App.datetime(a.created_at)}</div></div>
            <div><button type="button" class="btn btn--sm" data-checked="${a.id}">Mark as checked</button></div>
          </div>`).join("") || '<div class="empty">✅ Nothing waiting for you.</div>'}</div>
        <form class="filters" id="amount-form"><div class="field"><label for="check-amount">Tell me straight away from (every location)</label>
          <input class="input" id="check-amount" type="number" min="0" step="1000" required value="${App.esc(Number(d.check_amount))}"></div>
          <button class="btn" type="submit">Save amount</button></form></div>
      <section class="kpis">
        <div class="kpi ${d.self_approved_expenses.length ? "kpi--loss" : ""}"><div class="kpi__label">Expenses a manager recorded and approved alone</div>
          <div class="kpi__value">${d.self_approved_expenses.length}</div><div class="kpi__sub">${App.money(d.self_approved_total)} approved</div></div>
        <div class="kpi ${d.warnings_resolved_by_hand.length ? "kpi--loss" : ""}"><div class="kpi__label">Money / fuel warnings resolved by hand</div>
          <div class="kpi__value">${d.warnings_resolved_by_hand.length}</div><div class="kpi__sub">check each note</div></div>
        <div class="kpi"><div class="kpi__label">Sensitive changes</div><div class="kpi__value">${d.sensitive_changes.length}</div>
          <div class="kpi__sub">prices, corrections, voids, settings</div></div>
      </section>
      <div class="card"><h2>Money or fuel warnings resolved by hand</h2>
        <p class="small muted">Cash short, stock not matching, refills not in the tank… closed by a manager with a note. Check the note makes sense.</p>
        ${App.table({ rows: d.warnings_resolved_by_hand, empty: "None in this period.", columns: [
          { key: "station", label: "Location", render: (a) => App.esc(a.station || "—") },
          { key: "title", label: "Warning", render: (a) => `<strong>${App.esc(a.title)}</strong><div class="small muted">${App.esc(a.message)}</div>` },
          { key: "resolved_at", label: "Resolved", render: (a) => `${App.datetime(a.resolved_at)}<div class="small muted">by ${App.esc(a.resolved_by_name || "—")}</div>` },
          { key: "resolution_note", label: "Note", render: (a) => App.esc(a.resolution_note || "—") },
        ] })}</div>
      <div class="card"><h2>Expenses a manager recorded and approved alone</h2>
        <p class="small muted">Nobody else checked these. Large or unusual ones are worth asking about.</p>
        ${App.table({ rows: d.self_approved_expenses, empty: "None in this period.", columns: [
          { key: "station", label: "Location", render: (e) => App.esc(e.station || "—") },
          { key: "date", label: "Date", render: (e) => App.date(e.date) },
          { key: "description", label: "Expense", render: (e) => `<strong>${App.esc(e.description)}</strong><div class="small muted">${App.esc(e.category || "")}</div>` },
          { key: "amount", label: "Amount", cls: "num", render: (e) => App.money(e.amount) },
          { key: "manager", label: "Manager", render: (e) => App.esc(e.manager) },
          { key: "status", label: "Status", render: (e) => App.badge(e.status) },
        ] })}</div>
      <div class="card"><h2>Sensitive changes</h2>
        <p class="small muted">Changes that move money or could hide a loss, with the old and new values and the reason given.</p>
        ${App.table({ rows: d.sensitive_changes, empty: "None in this period.", columns: [
          { key: "created_at", label: "When", render: (r) => App.datetime(r.created_at) },
          { key: "station", label: "Location", render: (r) => App.esc(r.station || "—") },
          { key: "what", label: "What", render: (r) => `<strong>${App.esc(r.what)}</strong>${change(r.old_values, r.new_values)}` },
          { key: "user", label: "Who", render: (r) => App.esc(r.user) },
          { key: "reason", label: "Reason", render: (r) => App.esc(r.reason || "—") },
        ] })}</div>`;
  }

  async function loadWarnings() {
    const d = await App.get(`/api/director/alerts${App.qs({ station, resolved })}`);
    App.$("#body").innerHTML = `
      <div class="tabs" id="w-tabs"><button type="button" class="tab ${resolved === "0" ? "active" : ""}" data-r="0">Open</button>
        <button type="button" class="tab ${resolved === "1" ? "active" : ""}" data-r="1">Resolved</button></div>
      <div class="alert-list">${d.alerts.map((a) => `
        <div class="alert-item alert-item--${App.esc(a.severity)}"><div class="alert-item__icon">⚠️</div>
          <div class="alert-item__body"><div class="alert-item__title">${App.esc(a.title)}</div>
            <div class="alert-item__msg">${App.esc(a.message)}</div>
            <div class="alert-item__meta">${App.urgencyBadge(a.severity)} ${App.esc(a.station || "")} · ${App.label(a.alert_type)} · ${App.datetime(a.created_at)}
              ${a.is_resolved ? ` · Resolved ${App.datetime(a.resolved_at)} by ${App.esc(a.resolved_by_name || "the system")}: ${App.esc(a.resolution_note || "")}` : ""}</div></div>
        </div>`).join("") || `<div class="empty">${resolved === "0" ? "✅ No open warnings." : "No resolved warnings."}</div>`}</div>`;
  }

  async function loadAudit() {
    const search = (App.$("#a-search") || {}).value || "";
    const d = await App.get(`/api/director/audit${App.qs({ station, days, search })}`);
    App.$("#body").innerHTML = `<div class="card"><div class="card__head"><h2>Has the log been changed?</h2>
        <button type="button" class="btn btn--sm" id="chain-check">Check the audit log</button></div>
        <p class="small muted">Every entry gets a fingerprint linked to the one before it. An entry changed or
          deleted directly in the database (not through the system) no longer matches.</p><div id="chain-result"></div></div>
      <div class="card">
      <form class="filters" id="a-filter"><div class="field"><label for="a-search">Action contains</label>
        <input class="input" id="a-search" maxlength="80" placeholder="e.g. EXPENSE, PRICE, REFILL"></div>
        <button class="btn" type="submit">Show</button></form>
      ${App.table({ rows: d.logs, empty: "Nothing recorded in this period.", columns: [
        { key: "created_at", label: "When", render: (r) => App.datetime(r.created_at) },
        { key: "station", label: "Location", render: (r) => App.esc(r.station || "—") },
        { key: "user", label: "Who", render: (r) => `${App.esc(r.user)}${r.role ? `<div class="small muted">${App.esc(App.label(r.role))}</div>` : ""}` },
        { key: "action", label: "Action", render: (r) => `<strong>${App.esc(r.action)}</strong>${change(r.old_values, r.new_values)}` },
        { key: "reason", label: "Reason", render: (r) => App.esc(r.reason || "—") },
      ] })}</div>`;
    App.$("#a-search").value = search;
  }

  let locationsFilled = false;
  function fillLocations(list) {
    if (locationsFilled || !list) return;
    App.$("#location").innerHTML = `<option value="all">All locations (${list.length})</option>` + App.options(list, "id", "name", station);
    locationsFilled = true;
  }

  const load = () => ({ checks: loadChecks, warnings: loadWarnings, audit: loadAudit })[tab]();

  App.on(App.$("#tabs"), "click", "[data-tab]", (e, t) => App.run(async () => {
    tab = t.dataset.tab;
    App.$$("#tabs .tab").forEach((x) => x.classList.toggle("active", x === t));
    history.replaceState(null, "", tab === "checks" ? location.pathname : `?tab=${tab}`);
    await load();
  }));
  App.on(App.$("#body"), "click", "[data-r]", (e, t) => App.run(async () => { resolved = t.dataset.r; await loadWarnings(); }));
  App.on(App.$("#body"), "submit", "#a-filter", (e) => { e.preventDefault(); App.run(loadAudit); });
  App.on(App.$("#body"), "click", "[data-checked]", (e, t) => App.run(async () => {
    const note = await App.ask({ title: "Mark as checked", message: "What did you find? (optional)",
      confirmLabel: "Mark as checked", input: { label: "Note", required: false } });
    if (note === false) return;
    await App.post(`/api/director/alerts/${t.dataset.checked}/checked`, { note });
    App.toast("Marked as checked", "ok");
    await loadChecks();
    App.refreshCheckCount();
  }));
  App.on(App.$("#body"), "submit", "#amount-form", (e) => {
    e.preventDefault();
    App.run(async () => {
      const r = await App.put("/api/director/check-amount", { amount: App.$("#check-amount").value });
      App.toast(`You will be told straight away from ${App.money(r.check_amount)}`, "ok");
      await loadChecks();
    });
  });
  App.on(App.$("#body"), "click", "#chain-check", (e, t) => App.run(async () => {
    t.disabled = true;
    try {
      const r = await App.get("/api/director/audit-check");
      const last = r.last_sealed ? `Last entry checked: #${App.esc(r.last_sealed.id)} (fingerprinted ${App.datetime(r.last_sealed.at)}).` : "";
      const ids = (label, list) => (list.length ? `<li>${label}: ${list.map((i) => "#" + App.esc(i)).join(", ")}</li>` : "");
      App.$("#chain-result").innerHTML = r.ok
        ? `<div class="banner banner--ok"><div class="banner__icon">✅</div><div class="banner__body">
            <strong>No changes found.</strong> ${App.esc(r.checked)} entries match their fingerprints. ${last}
            ${r.waiting ? `${App.esc(r.waiting)} newest entries get theirs within a few minutes.` : ""}</div></div>`
        : `<div class="banner banner--danger"><div class="banner__icon">⚠️</div><div class="banner__body">
            <strong>The audit log has been changed outside the system (${App.esc(r.problems)} problems).</strong>
            <ul>${ids("Entries changed", r.changed)}${ids("Entries deleted", r.deleted)}${ids("Chain broken at", r.chain_broken)}
            ${r.unsealed_older ? `<li>${App.esc(r.unsealed_older)} entries added among older ones</li>` : ""}</ul>
            Keep a copy of the database as it is now and ask who has access to it. ${last}</div></div>`;
    } finally { t.disabled = false; }
  }));
  App.$("#location").addEventListener("change", (e) => App.run(async () => { station = e.target.value; await load(); }));
  App.$("#days").addEventListener("change", (e) => App.run(async () => { days = Number(e.target.value); await load(); }));

  // The list of locations is asked for together with the tab's own data (one request).
  const locations = tab !== "checks" ? App.get(`/api/director/checks${App.qs({ days: 1 })}`) : null;
  await Promise.all([locations && locations.then((d) => fillLocations(d.locations)), load()]);
});

/* WARNINGS — open and resolved alerts */
App.run(async () => {
  await App.init({ role: "MANAGER", title: "Warnings" });
  const page = App.$("#page");
  const ICONS = { LOW_STOCK: "🛢️", STOCK_MISMATCH: "⚖️", METER_ERROR: "🔢", MISSING_SHIFT: "🕒", DEPOSIT_DIFFERENCE: "💵",
    REFILL_NOT_RECONCILED: "🚚", MISSING_STOCK_UPDATE: "🚚", FUEL_PRICE_UPDATE_REQUIRED: "⛽", MONTHLY_REVIEW_REQUIRED: "📊",
    GOVERNMENT_PAYMENT_DUE: "🏛️", GOVERNMENT_PAYMENT_DEADLINE: "🏛️" };
  const LINKS = { LOW_STOCK: "/manager/stock.html", STOCK_MISMATCH: "/manager/shifts.html?shift=", METER_ERROR: "/manager/shifts.html?shift=",
    MISSING_SHIFT: "/manager/shifts.html?shift=", DEPOSIT_DIFFERENCE: "/manager/shifts.html?shift=", REFILL_NOT_RECONCILED: "/manager/shifts.html?shift=",
    MISSING_STOCK_UPDATE: "/manager/shifts.html?shift=", FUEL_PRICE_UPDATE_REQUIRED: "/manager/prices.html", MONTHLY_REVIEW_REQUIRED: "/dashboard.html",
    GOVERNMENT_PAYMENT_DUE: "/manager/government.html", GOVERNMENT_PAYMENT_DEADLINE: "/manager/government.html" };
  // Cleared only by doing the job: the price review, or marking the government payment paid.
  const NOT_DISMISSIBLE = ["FUEL_PRICE_UPDATE_REQUIRED", "GOVERNMENT_PAYMENT_DUE", "GOVERNMENT_PAYMENT_DEADLINE"];

  page.innerHTML = `
    <div class="page-head"><div><h1>Warnings</h1><p>Condition warnings (low stock, unreconciled refills) clear automatically once fixed.</p></div>
      <button class="btn hidden" id="read-all" type="button">✓ Mark all read</button></div>
    <div class="tabs" id="tabs"><button class="tab active" data-r="0">Open</button><button class="tab" data-r="1">Resolved</button></div>
    <div id="list" class="alert-list"></div>`;
  let resolved = "0";

  async function load() {
    const res = await App.get(`/api/alerts?resolved=${resolved}`);
    // "Mark all read" only stops warnings counting as new: they stay open until fixed or resolved.
    App.$("#read-all").classList.toggle("hidden", !res.new_count);
    App.$("#read-all").textContent = `✓ Mark all read (${res.new_count})`;
    App.$("#list").innerHTML = res.alerts.map((a) => {
      const link = LINKS[a.alert_type] ? LINKS[a.alert_type] + (LINKS[a.alert_type].endsWith("=") ? (a.shift_id || "") : "") : null;
      return `<div class="alert-item alert-item--${a.severity} ${a.is_new ? "is-new" : ""}">
        <div class="alert-item__icon">${ICONS[a.alert_type] || "⚠️"}</div>
        <div class="alert-item__body">
          <div class="alert-item__title">${a.is_new ? '<span class="new-dot" aria-hidden="true"></span><span class="sr-only">New: </span>' : ""}⚠️ ${App.esc(a.title)}</div>
          <div class="alert-item__msg">${App.esc(a.message)}</div>
          <div class="alert-item__meta">${App.urgencyBadge(a.severity)} ${App.label(a.alert_type)} · ${App.datetime(a.created_at)}
            ${a.is_resolved ? ` · Resolved ${App.datetime(a.resolved_at)} by ${App.esc(a.resolved_by_name || "system")}: ${App.esc(a.resolution_note || "")}` : ""}</div>
          <div class="row" style="margin-top:.4rem">
            ${link && !(link.endsWith("=")) ? `<a class="btn btn--sm" href="${link}">Go to issue</a>` : ""}
            ${!a.is_resolved && !NOT_DISMISSIBLE.includes(a.alert_type) ? `<button class="btn btn--sm btn--primary" data-resolve="${a.id}">Mark resolved</button>` : ""}
          </div>
        </div></div>`;
    }).join("") || `<div class="empty">${resolved === "0" ? "✅ No open warnings." : "No resolved warnings yet."}</div>`;
  }

  App.on(App.$("#tabs"), "click", ".tab", (e, t) => {
    App.$$("#tabs .tab").forEach((x) => x.classList.toggle("active", x === t));
    resolved = t.dataset.r;
    App.run(load);
  });
  App.$("#read-all").addEventListener("click", () => App.run(async () => {
    await App.post("/api/alerts/read-all");
    App.toast("All warnings marked as read. Open ones stay open until they are fixed or resolved.", "ok");
    await load(); App.refreshCounts();
  }));
  App.on(page, "click", "[data-resolve]", (e, b) => App.run(async () => {
    const note = await App.ask({ title: "Resolve warning", message: "Describe what was checked or done.", confirmLabel: "Resolve", input: { label: "Resolution note", required: true } });
    if (!note) return;
    await App.post(`/api/alerts/${b.dataset.resolve}/resolve`, { note });
    App.toast("Warning resolved.", "ok");
    load(); App.refreshAlertCount();
  }));
  await load();
});

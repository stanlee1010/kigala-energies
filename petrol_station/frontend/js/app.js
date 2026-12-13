/* ==========================================================================
   Kigala Energies — shared frontend core
   API client, formatting, page shell (sidebar/topbar), server-synced clock,
   toasts, modals, tables and the first-Wednesday price review prompt.
   Business date/time always comes from the server; the browser clock is
   only used to tick the display between syncs.
   ========================================================================== */
(function () {
  "use strict";

  const App = (window.App = {});
  App.user = null;
  App.station = null;
  App.settings = { currency: "TZS", timezone: "Africa/Dar_es_Salaam" };

  /* ------------------------------------------------------------ DOM utils */

  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  App.esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
  App.$ = (sel, root = document) => root.querySelector(sel);
  App.$$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  App.h = (html) => {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  };
  App.on = (root, event, selector, handler) => {
    root.addEventListener(event, (e) => {
      const target = e.target.closest(selector);
      if (target && root.contains(target)) handler(e, target);
    });
  };

  /* ------------------------------------------------------------------ API */

  App.api = async function (method, url, data, opts = {}) {
    // Saves that can wait for the internet (see "offline" below): kept on this device and sent later.
    const canQueue = method === "PUT" && !opts.noQueue && QUEUEABLE.some((r) => r.test(url));
    // Each such save gets a unique key that it keeps if it has to be sent again: the server
    // applies a key only once, so a save whose reply was lost is never applied twice.
    const key = opts.key || (canQueue ? newKey() : null);
    const savedAt = canQueue ? App.serverUtcNow().toISOString() : null;   // when Save was pressed (server time)
    if (canQueue && (!navigator.onLine || readBox().length)) {
      queue(method, url, data, key, savedAt);      // keeps the order when older saves are still waiting
      App.flushOutbox();
      return { queued: true };
    }
    // X-Requested-With proves the request comes from this site's own pages (anti-CSRF, checked by the server).
    const init = { method, headers: { Accept: "application/json", "X-Requested-With": "fetch" }, credentials: "same-origin" };
    if (key) init.headers["Idempotency-Key"] = key;
    if (opts.savedAt) init.headers["X-Saved-At"] = opts.savedAt;   // sent later: when it was typed
    if (data instanceof FormData) init.body = data;
    else if (data !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(data);
    }
    let res;
    try {
      // A very slow connection is treated like no connection for saves that can wait.
      const ctrl = canQueue ? new AbortController() : null;
      if (ctrl) { init.signal = ctrl.signal; setTimeout(() => ctrl.abort(), 20000); }
      res = method === "GET" && !ON_ITS_OWN.test(url) ? await together(url, init) : await fetch(url, init);
    } catch (e) {
      if (canQueue) { queue(method, url, data, key, savedAt); return { queued: true }; }
      const err = new Error("No internet connection — this was not saved. Please try again when the connection is back.");
      err.offline = true;
      throw err;
    }
    // The service worker answered with a saved copy because there is no connection.
    const copyAt = res.headers.get("X-Offline-Copy");
    if (copyAt !== null) { App.offlineCopyAt = copyAt; renderOfflineBar(); }
    let payload = null;
    try { payload = await res.json(); } catch (e) { /* non-JSON */ }
    if (res.status === 403 && payload && (payload.must_change_password || payload.must_set_up_two_step)
        && !location.pathname.endsWith("/change-password.html")) {
      location.href = "/change-password.html";      // a temporary password: the server allows nothing else
      throw new Error("Please log in");
    }
    if (res.status === 401 && !opts.allow401) {
      App.forgetBoot();
      const idle = payload && payload.idle ? "idle=1&" : "";        // logged out after time without use
      location.href = "/login.html?" + idle + "next=" + encodeURIComponent(location.pathname + location.search);
      throw new Error("Please log in");
    }
    if (!res.ok) {
      const err = new Error((payload && payload.error) || `Request failed (${res.status})`);
      err.title = payload && payload.title;
      err.details = payload && payload.details;
      err.status = res.status;
      err.retryAfter = payload && payload.retry_after;
      throw err;
    }
    return payload;
  };

  /* One request for the data asked for at the same moment (GET /api/batch, backend/routes/batch.py):
     every trip to the server takes time and it answers only a few at once, so separate requests
     waited in line. Each part comes back as its own reply, so App.api above handles it as if it had
     been asked for on its own (log in again, errors, offline copies). Files, and the training
     addresses that work without logging in (a batch needs a login), are asked for alone. */
  const ON_ITS_OWN = /^\/api\/(attachments|batch|demo)(\/|\?|$)/;
  const BUNDLE_MAX = 12;     // as backend/routes/batch.py MAX_PARTS
  let asked = [];
  const nextTask = (() => {
    // Runs once everything started now has asked (a task, not a timer: timers can wait up to a
    // second in pages built ahead of time and in background tabs).
    if (typeof MessageChannel === "undefined") return (fn) => setTimeout(fn, 0);
    const channel = new MessageChannel(), waiting = [];
    channel.port1.onmessage = () => waiting.shift()();
    return (fn) => { waiting.push(fn); channel.port2.postMessage(0); };
  })();
  function together(url, init) {
    return new Promise((resolve, reject) => {
      asked.push({ url, init, resolve, reject });
      if (asked.length === 1) nextTask(sendAsked);
    });
  }
  function sendAsked() {
    const all = asked;
    asked = [];
    for (let i = 0; i < all.length; i += BUNDLE_MAX) sendGroup(all.slice(i, i + BUNDLE_MAX));
  }
  async function sendGroup(group) {
    if (group.length === 1) { fetch(group[0].url, group[0].init).then(group[0].resolve, group[0].reject); return; }
    let res, payload;
    try {
      res = await fetch("/api/batch?" + group.map((g) => "p=" + encodeURIComponent(g.url)).join("&"), group[0].init);
      payload = await res.json().catch(() => null);
    } catch (e) {
      group.forEach((g) => g.reject(e));
      return;
    }
    const results = payload && Array.isArray(payload.results) && payload.results.length === group.length ? payload.results : null;
    const reply = (body, status, offlineAt) => {
      const headers = { "Content-Type": "application/json" };
      if (offlineAt != null) headers["X-Offline-Copy"] = offlineAt;   // a copy saved on this device
      return new Response(JSON.stringify(body), { status, headers });
    };
    group.forEach((g, i) => g.resolve(results
      ? reply(results[i].body, results[i].status, results[i].offline)
      // Refused as a whole (e.g. too many requests): every part gets that answer.
      : reply(payload || { error: `Request failed (${res.status})` }, res.ok ? 502 : res.status)));
  }
  /* ----------------------------------------------- offline: save now, send later */
  // Meter readings, online money and expense sheets saved without internet stay on this device,
  // in order, and are sent automatically when the connection is back. Every save carries its own
  // Idempotency-Key, which the server applies only once: sending it again (reply lost, two tabs)
  // can never count money twice. A save the server refuses (e.g. the shift was submitted
  // meanwhile) is kept in a "could not be sent" list until the person has seen it.
  const QUEUEABLE = [/^\/api\/shifts\/\d+\/readings\/\d+$/, /^\/api\/shifts\/\d+\/online$/,
                     /^\/api\/shifts\/\d+\/expenses$/, /^\/api\/staff\/expenses$/];
  const boxKey = () => `kigala.outbox.${App.user ? App.user.id : "anon"}`;
  const failedKey = () => `kigala.outbox-failed.${App.user ? App.user.id : "anon"}`;
  function readList(name) {
    try { return JSON.parse(localStorage.getItem(name) || "[]"); } catch (e) { return []; }
  }
  const readBox = () => readList(boxKey());
  const readFailed = () => readList(failedKey());
  function writeList(name, items) {
    try { localStorage.setItem(name, JSON.stringify(items)); } finally { renderOfflineBar(); }
  }
  const writeBox = (items) => writeList(boxKey(), items);
  function newKey() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));   // plain http (station Wi-Fi): no randomUUID
    return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  }
  function queue(method, url, data, key, savedAt) {
    const items = readBox().filter((i) => !(i.method === method && i.url === url));   // newest replaces older
    items.push({ method, url, data, key: key || newKey(), savedAt: savedAt || App.serverUtcNow().toISOString(),
                 at: new Date().toISOString() });
    try { writeBox(items); } catch (e) {
      throw new Error("No internet, and this phone could not keep the change (storage is full or blocked). Nothing was saved.");
    }
  }
  /** Saves still waiting to be sent whose address starts with `prefix`. */
  App.pending = (prefix) => readBox().filter((i) => i.url.startsWith(prefix));

  let flushing = false;
  App.flushOutbox = async function () {
    if (flushing || !App.user || !navigator.onLine) return;
    // Several open tabs share one outbox: only one sends at a time.
    if (navigator.locks) return navigator.locks.request("kigala-outbox", { ifAvailable: true }, (lock) => lock && sendOutbox());
    return sendOutbox();
  };

  async function sendOutbox() {
    flushing = true;
    renderOfflineBar();
    let sent = 0;
    try {
      for (let item = readBox()[0]; item; item = readBox()[0]) {
        try {
          await App.api(item.method, item.url, item.data, { noQueue: true, allow401: true, key: item.key, savedAt: item.savedAt });
          sent += 1;
        } catch (err) {
          // No connection, server busy or logged out: keep it and try again later.
          if (err.offline || !err.status || err.status >= 500 || err.status === 429 || err.status === 401) break;
          // Refused (e.g. the shift was submitted meanwhile): keep it where the person will see it.
          writeList(failedKey(), readFailed().concat([{ ...item, error: err.message, failedAt: new Date().toISOString() }]));
          App.toast(`A change saved without internet could not be sent: ${err.message}`, "error", 12000);
        }
        writeBox(readBox().filter((i) => !(i.url === item.url && i.at === item.at)));
      }
    } finally {
      flushing = false;
      renderOfflineBar();
    }
    if (sent) {
      App.toast(`${sent} change${sent > 1 ? "s" : ""} saved without internet ${sent > 1 ? "have" : "has"} now been sent.`, "ok");
      document.dispatchEvent(new CustomEvent("outbox:sent"));
    }
  };

  const WHAT = [[/\/readings\/\d+$/, "Meter reading"], [/\/online$/, "Online money"], [/expenses$/, "Expense sheet"]];
  const describe = (item) => (WHAT.find(([r]) => r.test(item.url)) || [null, "Change"])[1];

  function showFailed() {
    const rows = readFailed().map((f) => `<li><strong>${App.esc(describe(f))}</strong>
      <span class="small muted">saved ${App.datetime(f.at)}</span><br>
      ${App.esc(f.error)}${f.data && f.data.lines ? `<br><span class="small">${f.data.lines.map((l) =>
        `${App.esc(l.name)}: ${App.money(l.amount)}`).join(" · ")}</span>` : ""}
      ${f.data && (f.data.opening_meter !== undefined || f.data.closing_meter !== undefined) ? `<br><span class="small">Opening ${App.esc(f.data.opening_meter ?? "—")}, closing ${App.esc(f.data.closing_meter ?? "—")}</span>` : ""}
      ${f.data && f.data.online_expression ? `<br><span class="small">${App.esc(f.data.online_expression)}</span>` : ""}</li>`).join("");
    App.modal({ title: "Changes that could not be sent", body: `<p>These were saved on this device without internet,
      but the system refused them when they were sent. Tell the manager so the figures can be entered.</p><ul class="stack">${rows}</ul>`,
      actions: [{ label: "Keep for now" }, { label: "I have told the manager — remove", cls: "btn--primary",
        onClick: () => writeList(failedKey(), []) }] });
  }

  function renderOfflineBar() {
    if (!document.body) return;
    let bar = document.getElementById("offline-bar");
    const waiting = App.user ? readBox().length : 0;
    const failed = App.user ? readFailed().length : 0;
    if (navigator.onLine) App.offlineCopyAt = null;
    if (navigator.onLine && !waiting && !failed) { if (bar) bar.remove(); return; }
    if (!bar) {
      bar = App.h('<div id="offline-bar" class="offline-bar" role="status" aria-live="polite"></div>');
      document.body.appendChild(bar);
      App.on(bar, "click", "[data-send-now]", () => App.flushOutbox());
      App.on(bar, "click", "[data-show-failed]", showFailed);
    }
    const saved = waiting ? `${waiting} change${waiting > 1 ? "s" : ""} saved on this device` : "";
    const oldest = waiting ? Math.min(...readBox().map((i) => Date.parse(i.at))) : Date.now();
    const tooOld = Date.now() - oldest > 12 * 3600 * 1000
      ? " ⚠️ <strong>Waiting for more than 12 hours — connect to the internet soon.</strong> Phones can delete data that waits too long, and after 3 days it can no longer be sent." : "";
    const copy = App.offlineCopyAt === null || App.offlineCopyAt === undefined ? ""
      : App.offlineCopyAt && !isNaN(new Date(App.offlineCopyAt))
        ? ` Showing information saved at ${App.datetime(App.offlineCopyAt)} — it may be out of date.`
        : " Showing information saved earlier — it may be out of date.";
    const problems = failed ? ` <button type="button" class="btn btn--sm btn--danger" data-show-failed>⚠️ ${failed} could not be sent</button>` : "";
    bar.innerHTML = (!navigator.onLine
      ? `📴 <strong>No internet.</strong> ${saved ? `${saved} — sent automatically when the internet is back.` : "Readings, online money and expenses you save are kept on this device."}${tooOld}${copy}`
      : waiting ? `📤 ${flushing ? "Sending" : "Waiting to send"}: ${saved}.${tooOld} ${flushing ? "" : '<button type="button" class="btn btn--sm" data-send-now>Send now</button>'}`
        : "") + problems;
  }
  /** The message pages show after a save that is waiting for the internet. */
  App.savedOffline = () => App.toast("Saved on this device. It will be sent automatically when the internet is back.", "warn", 6000);

  window.addEventListener("online", () => { renderOfflineBar(); App.flushOutbox(); });
  window.addEventListener("offline", renderOfflineBar);

  App.get = (url) => App.api("GET", url);
  App.post = (url, data = {}) => App.api("POST", url, data);
  App.put = (url, data = {}) => App.api("PUT", url, data);
  App.del = (url) => App.api("DELETE", url);

  App.qs = (params) => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== "") q.set(k, v); });
    const s = q.toString();
    return s ? "?" + s : "";
  };

  /* ----------------------------------------------------------- formatting */

  const nf = (min, max) => new Intl.NumberFormat("en-US", { minimumFractionDigits: min, maximumFractionDigits: max });
  const NF0 = nf(0, 0), NF2 = nf(0, 2), NF3 = nf(0, 3);

  App.num = (v, digits = 2) => (v === null || v === undefined || v === "" ? "—" : (digits === 0 ? NF0 : digits === 3 ? NF3 : NF2).format(Number(v)));
  App.money = (v, withCurrency = true) => {
    if (v === null || v === undefined || v === "") return "—";
    // Whole shillings for large amounts keeps figures readable; small amounts (prices) keep cents.
    const n = Number(v);
    const s = (Math.abs(n) >= 1000 ? NF0 : NF2).format(n);
    return withCurrency ? `${App.esc(App.settings.currency)} ${s}` : s;
  };
  App.litres = (v) => (v === null || v === undefined || v === "" ? "—" : `${NF2.format(Number(v))} L`);
  App.date = (v) => {
    if (!v) return "—";
    const [y, m, d] = String(v).slice(0, 10).split("-");
    return App.esc(`${d}/${m}/${y}`);
  };
  /** Station-local naive ISO string, e.g. 2026-09-28T06:00:00 */
  App.localDateTime = (v) => (v ? `${App.date(v)} ${String(v).slice(11, 16)}` : "—");
  /** UTC ISO string from the server -> station wall-clock time */
  App.datetime = (v) => {
    if (!v) return "—";
    const d = new Date(v.endsWith("Z") ? v : v + "Z");
    return new Intl.DateTimeFormat("en-GB", {
      timeZone: (App.settings || {}).timezone, day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
    }).format(d).replace(",", "");
  };
  // Codes like OPEN or NIGHT_SHIFT -> "Night shift". Characters that could form HTML are dropped.
  App.label = (s) => String(s || "").replace(/[<>&"'`]/g, "").replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase());
  /** A warning's urgency in words (CRITICAL = urgent). */
  App.urgencyBadge = (severity) => App.badge(severity, severity === "CRITICAL" ? "Urgent" : "Not urgent");
  App.badge = (status, text) => `<span class="badge badge--${App.esc(status)}">${App.esc(text || App.label(status))}</span>`;
  App.fuelDot = (color) => `<span class="fuel-dot" style="background:${App.esc(color || "#64748b")}"></span>`;
  App.signed = (v, fmt = App.num) => (Number(v) > 0 ? "+" : "") + fmt(v);

  /* ------------------------------------------------------- toast & modal */

  App.toast = function (message, type = "info", ms = 4500) {
    let box = App.$(".toasts");
    if (!box) { box = App.h('<div class="toasts" role="status" aria-live="polite"></div>'); document.body.appendChild(box); }
    const el = App.h(`<div class="toast toast--${type}">${App.esc(message)}</div>`);
    box.appendChild(el);
    setTimeout(() => el.remove(), ms);
  };
  App.error = (err) => {
    // Business warnings with a title (e.g. TANK CAPACITY EXCEEDED) get a clear pop-up, others a toast.
    if (err && err.title) {
      App.modal({ title: `⚠️ ${App.esc(err.title)}`, body: `<p>${App.esc(err.message)}</p>`,
                  actions: [{ label: "OK", cls: "btn--primary" }] });
    } else {
      App.toast(err && err.message ? err.message : String(err), "error", 7000);
    }
  };

  /**
   * App.modal({ title, body, wide, dismissible, actions: [{ label, cls, onClick(close, modalEl) }] })
   * onClick may return false (or a Promise resolving to false) to keep the modal open.
   */
  App.modal = function ({ title, body, wide = false, dismissible = true, actions = [] }) {
    const layer = App.h(`
      <div class="modal-layer" role="dialog" aria-modal="true">
        <div class="modal ${wide ? "modal--wide" : ""}">
          <div class="modal__head"><h2>${title}</h2>${dismissible ? '<button class="modal__close" aria-label="Close">&times;</button>' : ""}</div>
          <div class="modal__body"></div>
          ${actions.length ? '<div class="modal__foot"></div>' : ""}
        </div>
      </div>`);
    const bodyEl = App.$(".modal__body", layer);
    if (typeof body === "string") bodyEl.innerHTML = body; else if (body) bodyEl.appendChild(body);
    const close = () => { layer.remove(); document.removeEventListener("keydown", onKey); };
    const onKey = (e) => { if (e.key === "Escape" && dismissible) close(); };
    document.addEventListener("keydown", onKey);
    if (dismissible) {
      App.$(".modal__close", layer).addEventListener("click", close);
      layer.addEventListener("mousedown", (e) => { if (e.target === layer) close(); });
    }
    const foot = App.$(".modal__foot", layer);
    actions.forEach((a) => {
      const btn = App.h(`<button type="button" class="btn ${a.cls || ""}">${a.label}</button>`);
      btn.addEventListener("click", async () => {
        if (!a.onClick) return close();
        btn.disabled = true;
        try {
          const keep = await a.onClick(close, layer);
          if (keep !== false) close();
        } catch (err) { App.error(err); } finally { btn.disabled = false; }
      });
      foot.appendChild(btn);
    });
    document.body.appendChild(layer);
    const first = App.$("input, select, textarea", bodyEl);
    if (first) setTimeout(() => first.focus(), 30);
    return { close, el: layer };
  };

  /** Ask for confirmation, optionally with a required text input (e.g. reason). Resolves value/true or false. */
  App.ask = function ({ title, message = "", confirmLabel = "Confirm", danger = false, input = null }) {
    return new Promise((resolve) => {
      const body = `<p>${message}</p>${input ? `
        <div class="field"><label for="ask-input">${App.esc(input.label)}</label>
        ${input.type === "password"
          ? `<input id="ask-input" class="input" type="password" autocomplete="current-password" ${input.required ? "required" : ""}>`
          : `<textarea id="ask-input" class="input" ${input.required ? "required" : ""}>${App.esc(input.value || "")}</textarea>`}</div>` : ""}`;
      let done = false;
      const m = App.modal({
        title, body,
        actions: [
          { label: "Cancel", onClick: () => { done = true; resolve(false); } },
          {
            label: confirmLabel, cls: danger ? "btn--danger" : "btn--primary",
            onClick: (close, el) => {
              const raw = input ? App.$("#ask-input", el).value : "";
              const val = input ? (input.type === "password" ? raw : raw.trim()) : true;   // passwords exactly as typed
              if (input && input.required && !val) { App.toast(`${input.label} is required`, "error"); return false; }
              done = true; resolve(val);
            },
          },
        ],
      });
      const obs = new MutationObserver(() => { if (!document.body.contains(m.el)) { obs.disconnect(); if (!done) resolve(false); } });
      obs.observe(document.body, { childList: true });
    });
  };

  /** One tank's movement in a shift: Opening + Refills − (each pump = total sold) = expected balance. */
  App.tankCard = (t) => `
    <div class="reading-card" style="border-left-color:${App.esc(t.color)}">
      <strong>${App.fuelDot(t.color)}${App.esc(t.tank)}</strong>
      <span class="small muted"> · capacity ${App.litres(t.capacity)}</span>
      <table class="pl-table">
        <tr><td>Opening stock</td><td>${App.litres(t.opening)}</td></tr>
        <tr><td>+ Refilled into the tank</td><td>${App.litres(t.refilled)}</td></tr>
        ${t.pumps.map((p) => `<tr class="small"><td>&nbsp;&nbsp;${App.esc(p.pump)} dispensed</td><td>${App.litres(p.sold)}</td></tr>`).join("")}
        <tr><td>− Total sold (all pumps on this tank)</td><td>${App.litres(t.sold)}</td></tr>
        ${Number(t.adjustments) ? `<tr><td>± Adjustments</td><td>${App.signed(t.adjustments, App.litres)}</td></tr>` : ""}
        <tr class="total ${t.over_capacity || t.below_zero ? "text-danger" : ""}"><td>= Expected tank balance</td><td>${App.litres(t.closing)}</td></tr>
      </table>
      ${t.over_capacity ? '<p class="small text-danger"><strong>⚠️ More than the tank can hold — check the refills and readings.</strong></p>' : ""}
      ${t.below_zero ? '<p class="small text-danger"><strong>⚠️ Below zero — record the tank’s opening balance or check for a missing refill.</strong></p>' : ""}
    </div>`;

  /**
   * MANAGER: money for a day — Morning (opening shift) first, any added shift, then Night.
   * Each shift's cash uses only its OWN online money; the last row is the total for all shifts.
   */
  App.dayMoneyHtml = (d) => `
    ${App.table({
      columns: [
        { key: "name", label: "Shift", render: (s) => `${App.esc(s.name)} <span class="small muted">${App.label(s.status)}</span>` },
        { key: "total", label: "Total (sales)", cls: "num", render: (s) => App.money(s.total) },
        { key: "online", label: "− Its online (as typed)", cls: "num", render: (s) => App.money(s.online) +
            (s.online_expression ? `<div class="small muted">${App.esc(s.online_expression.split("+").join(" + "))}</div>` : "") },
        { key: "total_cash", label: "= Total cash", cls: "num", render: (s) => `<strong>${App.money(s.total_cash)}</strong>` },
      ],
      rows: d.shifts, cards: false, empty: "No shifts for this day yet.",
      footer: [{ html: "All shifts" }, { cls: "num", html: App.money(d.total) }, { cls: "num", html: App.money(d.online_total) },
               { cls: "num", html: App.money(d.total_cash) }],
    })}
    <table class="pl-table" style="margin-top:.5rem">
      <tr><td>Total money obtained (all shifts)</td><td>${App.money(d.total)}</td></tr>
      <tr><td>Total money online per day</td><td>${App.money(d.online_total)}</td></tr>
      <tr><td>Total cash of the day</td><td>${App.money(d.total_cash)}</td></tr>
      <tr><td>− Expenses of the day</td><td>${App.money(d.expenses)}</td></tr>
      <tr class="total ${Number(d.balance) < 0 ? "text-danger" : "text-ok"}"><td>= Balance of the day</td><td>${App.money(d.balance)}</td></tr>
    </table>
    <p class="small muted">The Morning shift opens the day. Each shift's cash = its own sales − its own online money.</p>`;

  /**
   * Expense form. The category is typed in the person's own words, with the existing
   * categories suggested as they type (a new word becomes a new category).
   * options: { date: true to show a date field, max: latest allowed date, reason: true to ask why }
   */
  let expenseFormSeq = 0;
  App.expenseForm = function (e, categories, options = {}) {
    const id = `cat-list-${++expenseFormSeq}`;
    const form = App.h(`<form novalidate><div class="form-grid">
      <div class="field"><label>Category</label>
        <input class="input" name="category_name" list="${id}" autocomplete="off" required
               placeholder="Type or pick, e.g. Cleaning" value="${App.esc(e ? e.category : "")}">
        <datalist id="${id}">${categories.filter((c) => c.is_active).map((c) => `<option value="${App.esc(c.name)}">`).join("")}</datalist>
        <span class="hint">Pick a suggestion or write your own words.</span></div>
      <div class="field"><label>Amount</label><input class="input input--big" type="number" inputmode="decimal" min="0" step="0.01" name="amount" value="${e ? Number(e.amount) : ""}" data-positive required></div>
      ${options.date ? `<div class="field"><label>Date</label><input class="input" type="date" name="expense_date" value="${e ? e.expense_date : App.serverToday()}" max="${options.max || App.serverToday()}" required></div>` : ""}
      <div class="field"><label>Reference</label><input class="input" name="reference" value="${App.esc(e ? e.reference || "" : "")}"></div>
      <div class="field span-all"><label>What was it for? (your own words)</label><input class="input" name="description" value="${App.esc(e ? e.description : "")}" required></div>
      <div class="field span-all"><label>Receipt photo (optional)</label><input class="input" type="file" name="receipt" accept="image/*,application/pdf" capture="environment"></div>
      ${options.reason ? '<div class="field span-all"><label>Reason for change</label><input class="input" name="reason" required></div>' : ""}
    </div></form>`);
    return form;
  };

  /** "Matumizi" expense sheet: one line per expense (own words + amount), ➕ / − lines, running total.
   *  items: expenses to show; lines the person may still change are editable, the rest are fixed.
   *  save(lines) sends [{id, name, amount}] and resolves when saved (the caller then redraws). */
  /** Expense items with any sheet saved offline (not sent yet) shown in place of the person's pending lines. */
  window.withPendingLines = function (items, url) {
    const waiting = App.pending(url)[0];
    if (!waiting) return items;
    const decided = items.filter((e) => e.locked || !(e.status === "PENDING" && e.entered_by === App.user.id));
    return decided.concat(waiting.data.lines.map((l) => ({ id: l.id, category: l.name, description: l.name, was: l.was,  // (not sent yet)
      amount: l.amount, status: "PENDING", entered_by: App.user.id })));
  };
  let expenseSheetSeq = 0;
  App.expenseSheet = function (box, { items, editable, categories, save, title = "Matumizi — expenses" }) {
    const listId = `exp-words-${++expenseSheetSeq}`;
    const canEdit = (e) => editable && !e.locked && e.status === "PENDING" && e.entered_by === App.user.id;
    // Saved lines remember their values when the sheet was opened, so the server can refuse a save
    // that would overwrite a correction the manager made meanwhile.
    const was = (e) => (e && e.id ? e.was || { name: e.category, amount: e.amount } : null);
    const line = (e) => `<tr data-line data-id="${e ? e.id : ""}" ${was(e) ? `data-was-name="${App.esc(was(e).name)}" data-was-amount="${App.esc(was(e).amount)}"` : ""}>
      <td><input class="input" name="exp-name" list="${listId}" autocomplete="off" maxlength="60"
                 placeholder="e.g. Umeme" aria-label="Expense in your own words" value="${App.esc(e ? e.category : "")}"></td>
      <td><input class="input num" name="exp-amount" type="number" inputmode="decimal" min="0" step="0.01"
                 placeholder="0" aria-label="Amount" value="${e ? Number(e.amount) : ""}"></td>
      <td><button type="button" class="btn btn--sm btn--danger exp-sheet__btn" data-exp-remove title="Remove this line" aria-label="Remove this line">−</button></td>
    </tr>`;
    const fixed = items.filter((e) => !canEdit(e)).map((e) => `<tr data-fixed="${Number(e.amount)}">
      <td>${App.esc(e.category)}${e.description && e.description !== e.category ? `<div class="small muted">${App.esc(e.description)}</div>` : ""}</td>
      <td class="num">${App.money(e.amount)}</td><td>${App.badge(e.status)}</td></tr>`).join("");
    const mine = items.filter(canEdit);
    box.innerHTML = `<h3>${App.esc(title)}</h3>
      <datalist id="${listId}">${categories.filter((c) => c.is_active).map((c) => `<option value="${App.esc(c.name)}">`).join("")}</datalist>
      <div class="table-wrap"><table class="table exp-sheet">
        <thead><tr><th>Expense</th><th class="num">Amount</th><th></th></tr></thead>
        <tbody>${fixed}${editable ? (mine.length ? mine.map(line).join("") : line(null)) : ""}</tbody>
        <tfoot><tr><td><strong>TOTAL</strong></td><td class="num"><strong data-exp-total></strong></td><td></td></tr></tfoot>
      </table></div>
      ${!editable && !items.length ? '<p class="empty">No expenses.</p>' : ""}
      ${editable ? `<div class="form-actions">
        <button type="button" class="btn btn--lg" data-exp-add>➕ Add line</button>
        <button type="button" class="btn btn--primary btn--lg" data-exp-save>Save expenses</button></div>` : ""}`;
    const body = App.$("tbody", box);
    const total = () => {
      let sum = 0;
      App.$$("[data-fixed]", body).forEach((r) => { sum += Number(r.dataset.fixed) || 0; });
      App.$$('[name="exp-amount"]', body).forEach((i) => { sum += Number(i.value) || 0; });
      App.$("[data-exp-total]", box).textContent = App.money(sum);
    };
    total();
    if (!editable) return;
    body.addEventListener("input", total);
    App.on(body, "click", "[data-exp-remove]", (e, b) => { b.closest("tr").remove(); total(); });
    App.$("[data-exp-add]", box).addEventListener("click", () => {
      body.insertAdjacentHTML("beforeend", line(null));
      App.$$('[name="exp-name"]', body).pop().focus();
    });
    App.$("[data-exp-save]", box).addEventListener("click", () => App.run(async () => {
      const lines = [];
      for (const row of App.$$("[data-line]", body)) {
        const name = App.$('[name="exp-name"]', row), amount = App.$('[name="exp-amount"]', row);
        Validation.setError(name, null); Validation.setError(amount, null);
        if (!name.value.trim() && !amount.value.trim()) continue;          // empty line: ignored
        if (!name.value.trim()) { Validation.setError(name, "Write what it was for"); name.focus(); return; }
        if (!(Number(amount.value) > 0)) { Validation.setError(amount, "Enter the amount"); amount.focus(); return; }
        lines.push({ id: row.dataset.id ? Number(row.dataset.id) : null, name: name.value.trim(), amount: amount.value,
                     was: row.dataset.id ? { name: row.dataset.wasName, amount: row.dataset.wasAmount } : undefined });
      }
      const res = await save(lines);
      if (res.queued) App.savedOffline();
      else App.toast(`Expenses saved (${res.added} added, ${res.changed} changed, ${res.removed} removed).`, "ok");
    }));
  };

  /** Read an expense form, uploading the receipt first if one was chosen. */
  App.expenseData = async function (form) {
    const data = App.formData(form);
    delete data.receipt;
    const file = App.$('[name="receipt"]', form).files[0];
    if (file) {
      const fd = new FormData();
      fd.append("file", file);
      data.receipt_attachment_id = (await App.api("POST", "/api/attachments", fd)).attachment.id;
    }
    return data;
  };

  /** Collect named form fields into a plain object. */
  App.formData = function (form) {
    const data = {};
    App.$$("[name]", form).forEach((el) => {
      if (el.type === "checkbox") data[el.name] = el.checked;
      else if (el.type === "radio") { if (el.checked) data[el.name] = el.value; }
      else if (el.multiple) data[el.name] = Array.from(el.selectedOptions).map((o) => o.value);
      else data[el.name] = el.value.trim();
    });
    return data;
  };

  /** Render a table. columns: [{ key, label, cls, render(row) }] */
  App.table = function ({ columns, rows, empty = "No records found.", footer = null, cards = true }) {
    if (!rows || !rows.length) return `<div class="empty">${App.esc(empty)}</div>`;
    const head = columns.map((c) => `<th class="${c.cls || ""}">${App.esc(c.label)}</th>`).join("");
    const body = rows.map((row) => `<tr>${columns.map((c) => {
      const val = c.render ? c.render(row) : App.esc(row[c.key] ?? "—");
      return `<td class="${c.cls || ""}" data-label="${App.esc(c.label)}">${val}</td>`;
    }).join("")}</tr>`).join("");
    const foot = footer ? `<tfoot><tr>${footer.map((f) => `<td class="${f.cls || ""}"${f.label ? ` data-label="${App.esc(f.label)}"` : ""}>${f.html ?? ""}</td>`).join("")}</tr></tfoot>` : "";
    return `<div class="table-wrap"><table class="table ${cards ? "table--cards" : ""}"><thead><tr>${head}</tr></thead><tbody>${body}</tbody>${foot}</table></div>`;
  };

  App.options = (items, valueKey, labelKey, selected, placeholder) =>
    (placeholder ? `<option value="">${App.esc(placeholder)}</option>` : "") +
    items.map((i) => `<option value="${App.esc(i[valueKey])}" ${String(i[valueKey]) === String(selected) ? "selected" : ""}>${App.esc(typeof labelKey === "function" ? labelKey(i) : i[labelKey])}</option>`).join("");

  App.download = function (url) {
    const a = document.createElement("a");
    a.href = url;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  /* ---------------------------------------------------------- page shell */

  const NAV = {
    MANAGER: [
      ["/dashboard.html", "📊", "Dashboard"],
      ["/manager/alerts.html", "⚠️", "Warnings", "alerts"],
      ["/messages.html", "💬", "Messages", "messages"],
      ["/manager/shifts.html", "🕒", "Shifts"],
      ["/manager/staff.html", "👥", "Staff"],
      ["/manager/pumps.html", "⛽", "Pumps"],
      ["/manager/prices.html", "🏷️", "Fuel Prices"],
      ["/manager/capital.html", "💰", "Capital"],
      ["/manager/stock.html", "🛢️", "Tanks & Stock"],
      ["/manager/refills.html", "🚚", "Refills"],
      ["/manager/expenses.html", "🧾", "Expenses"],
      ["/manager/salaries.html", "💵", "Salaries"],
      ["/manager/government.html", "🏛️", "Government Payments"],
      ["/manager/reports.html", "📑", "Reports"],
      ["/manager/audit.html", "🔍", "Audit Log"],
      ["/manager/settings.html", "⚙️", "Settings"],
    ],
    DIRECTOR: [
      ["/director/index.html", "📊", "Sales & Profit"],
      ["/director/managers.html", "🧑‍💼", "Managers"],
      ["/director/stations.html", "📍", "Stations"],
      ["/director/oversight.html", "🔎", "Oversight", "checks"],
      ["/messages.html", "💬", "Messages", "messages"],
    ],
    STAFF: [
      ["/staff/index.html", "🕒", "My Shift"],
      ["/staff/refill.html", "🚚", "Fuel Refill"],
      ["/staff/records.html?tab=expenses", "💸", "Expenses"],
      ["/staff/records.html", "🧾", "My Records"],
      ["/staff/salary.html", "💵", "My Salary"],
      ["/messages.html", "💬", "Messages", "messages"],
    ],
  };

  App.home = (user) => (!user ? "/login.html"
    : user.role === "DIRECTOR" ? "/director/index.html"
    : user.role === "MANAGER" ? "/dashboard.html" : "/staff/index.html");

  /** A menu counter as last seen on this tab (updated from the server right after). */
  function counterHtml(name) {
    let last = { n: 0, urgent: true };
    try { last = Object.assign(last, JSON.parse(sessionStorage.getItem(`kigala.${name}`) || "{}")); } catch (e) { /* ignore */ }
    return `<span class="nav__count ${last.n ? "" : "hidden"} ${last.urgent ? "" : "nav__count--calm"}" data-counter="${App.esc(name)}">${last.n || ""}</span>`;
  }

  /* The menu stays scrolled where it was when another page opens (as in the hotel system, where the
     menu is never redrawn): its position is kept for this tab and set again before the page is shown. */
  const MENU_SCROLL = "kigala.menu-scroll";
  function keepMenuScroll(nav) {
    if (!nav) return;
    const restore = () => {
      let top = 0;
      try { top = Number(sessionStorage.getItem(MENU_SCROLL) || 0); } catch (e) { /* ignore */ }
      if (top > 0) nav.scrollTop = top;
    };
    restore();
    const save = () => {
      try { sessionStorage.setItem(MENU_SCROLL, String(Math.round(nav.scrollTop))); } catch (e) { /* ignore */ }
    };
    let queued = false;
    nav.addEventListener("scroll", () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; save(); });
    }, { passive: true });
    nav.addEventListener("click", save);        // the item pressed: the next page opens with the menu here
    window.addEventListener("pagehide", save);
    // A page built ahead of time (speculation-rules.json) or kept by Back/Forward: the menu may have
    // been scrolled on another page since.
    if (document.prerendering) document.addEventListener("prerenderingchange", restore, { once: true });
    window.addEventListener("pageshow", (e) => { if (e.persisted) restore(); });
  }

  function renderShell(title) {
    const shell = App.$("#shell");
    const main = App.$(".main", shell);
    const path = location.pathname.replace(/\/$/, "/index.html");
    const items = NAV[App.user.role] || [];
    // Managers who run several locations choose the station they are working on.
    const stations = App.user.stations || [];
    const switcher = App.user.role === "MANAGER" && stations.length > 1
      ? `<label class="station-switch">📍 <select id="station-switch" class="input input--sm" aria-label="Station">
           ${App.options(stations, "id", "name", App.user.station_id)}</select></label>` : "";
    const isHere = (href) => path + location.search === href || (path === href && !location.search);
    const nav = items.map(([href, icon, label, counter]) => `
      <li><a href="${href}" class="${isHere(href) ? "active" : ""}" ${isHere(href) ? 'aria-current="page"' : ""}>
        <span class="nav__icon" aria-hidden="true">${icon}</span>${label}${counter ? counterHtml(counter) : ""}
      </a></li>`).join("");
    // Breadcrumbs: Home › this page (the first menu item is each role's home).
    const [homeHref, , homeLabel] = items[0] || [App.home(App.user), "", "Home"];
    const current = items.find(([href]) => isHere(href));
    const crumbs = current && current[0] === homeHref
      ? `<span aria-current="page">${App.esc(homeLabel)}</span>`
      : `<a href="${homeHref}">${App.esc(homeLabel)}</a> <span aria-hidden="true">›</span> <span aria-current="page">${App.esc(current ? current[2] : title)}</span>`;
    shell.insertBefore(App.h(`
      <aside class="sidebar" aria-label="Main navigation">
        <div class="sidebar__brand"><img class="sidebar__wordmark" src="/img/login-bg.png" alt="Kigala Energy — oil and gas" width="150" height="138"></div>
        <ul class="nav">${nav}
          <li><a href="/change-password.html"><span class="nav__icon" aria-hidden="true">🔑</span>Change password</a></li>
          ${App.user.role === "STAFF" ? '<li><a href="/training.html" target="_blank" rel="noopener"><span class="nav__icon" aria-hidden="true">📘</span>Training guide</a></li>' : ""}
          <li><a href="/privacy.html"><span class="nav__icon" aria-hidden="true">🔒</span>Privacy policy</a></li>
        </ul>
        <div class="sidebar__user"><strong>${App.esc(App.user.full_name)}</strong>
          ${App.esc(App.user.username)} · ${App.label(App.user.role)}
          <div class="sidebar__actions"><button class="btn btn--sm btn--ghost" id="logout-btn">Log out</button></div>
        </div>
      </aside>`), main);
    keepMenuScroll(App.$(".sidebar .nav", shell));
    shell.insertBefore(App.h('<div class="backdrop"></div>'), main);
    main.insertBefore(App.h(`
      <header class="topbar">
        <button class="menu-toggle" aria-label="Open menu">☰</button>
        <div class="topbar__title">${App.esc(title)}</div>
        ${switcher}
        <div class="topbar__clock"><strong id="clock-time">--:--:--</strong><span id="clock-date"></span></div>
      </header>`), main.firstChild);
    document.title = `${title} · ${App.user.role === "DIRECTOR" ? "Director" : App.station.name}`;
    // Placed just above the content area, because pages re-draw their content area when they load.
    const content = App.$(".content", main);
    if (content) content.before(App.h(`<nav class="breadcrumbs breadcrumbs--shell" aria-label="Breadcrumb">${crumbs}</nav>`));
    const pick = App.$("#station-switch");
    if (pick) pick.addEventListener("change", () => App.run(async () => {
      await App.post("/api/auth/station", { station_id: Number(pick.value) });
      App.forgetBoot();
      location.reload();   // everything on the page now belongs to the chosen station
    }));

    App.$(".menu-toggle").addEventListener("click", () => shell.classList.add("nav-open"));
    App.$(".backdrop").addEventListener("click", () => shell.classList.remove("nav-open"));
    App.$("#logout-btn").addEventListener("click", () => App.run(async () => {
      const waiting = readBox().length;
      if (waiting && !(await App.ask({ title: "Changes not sent yet", confirmLabel: "Log out anyway", danger: true,
        message: `${waiting} change(s) saved without internet are still on this device. They will be sent the next time you log in here. Log out anyway?` }))) return;
      await App.post("/api/auth/logout").catch(() => null);
      App.forgetBoot();
      if (navigator.serviceWorker && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage("clear-data");
      location.href = "/login.html";
    }));
  }

  /* ------------------------------------------------ training portal banner */

  function renderTrainingBanner() {
    const banner = App.h(`
      <div class="training-banner" role="note">
        <strong>🎓 TRAINING PORTAL</strong>
        <span>Practice data only — nothing you do here affects the real station. The clock is paused so your practice shift never runs out.</span>
        <span class="spacer"></span>
        <a class="btn btn--sm" href="/training.html" target="_blank" rel="noopener">📘 Training guide</a>
        <button class="btn btn--sm" data-demo="reset">↺ Reset training data</button>
      </div>`);
    const topbar = App.$(".topbar");
    topbar.parentNode.insertBefore(banner, topbar.nextSibling);
    App.on(banner, "click", "[data-demo]", () => App.run(async () => {
      if (!(await App.ask({ title: "Reset training data?", confirmLabel: "Reset",
        message: "All practice changes are wiped and fresh practice data is created. Everyone on the training portal will need to log in again." }))) return;
      await App.post("/api/demo/reset");
      App.forgetBoot();
      location.href = "/login.html";
    }));
  }

  /* ----------------------------------------------- install on the phone (keeps offline saves safe) */
  // Phones (iPhones especially) can delete a website's stored data when it is not opened for some
  // days; an app added to the home screen keeps it. Staff are invited once (dismiss = 14 days).
  let installPrompt = null;
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installPrompt = e; showInstallTip(); });
  window.addEventListener("appinstalled", () => App.$$("[data-download-app]").forEach((b) => b.remove()));
  const installed = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  /** Saved copies of the pages (open fast, work offline); also what lets the browser install the app. */
  App.registerServiceWorker = () => {
    if ("serviceWorker" in navigator && window.isSecureContext && !App.demo) {
      navigator.serviceWorker.register("/sw.js").catch((e) => console.warn("Offline copy not available:", e));
    }
  };

  /** A "Download app" button: the browser's install box, or the steps where there is none (iPhone). */
  App.downloadButton = function (cls = "btn btn--sm") {
    if (installed() || App.demo) return null;
    const btn = App.h(`<button type="button" class="${cls}" data-download-app title="Put the station app on this phone's home screen">⬇ Download app</button>`);
    btn.addEventListener("click", async () => {
      if (installPrompt) {
        installPrompt.prompt();
        const choice = await installPrompt.userChoice.catch(() => null);
        installPrompt = null;
        if (choice && choice.outcome === "accepted") App.$$("[data-download-app]").forEach((b) => b.remove());
        return;
      }
      const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      const steps = !window.isSecureContext
        ? `<p>The app can only be installed from the secure address. Open <strong>https://kigala-energies.vercel.app</strong> and tap <strong>Download app</strong> there.</p>`
        : ios
          ? `<ol><li>Tap <strong>Share</strong> <span aria-hidden="true">(the square with an arrow ⬆)</span> at the bottom of Safari.</li>
               <li>Choose <strong>Add to Home Screen</strong>, then <strong>Add</strong>.</li></ol>
             <p class="small muted">On iPhone this only works in Safari.</p>`
          : `<ol><li>Open the browser menu <span aria-hidden="true">(⋮ at the top right)</span>.</li>
               <li>Choose <strong>Install app</strong> or <strong>Add to Home screen</strong>.</li></ol>
             <p class="small muted">If you do not see it, open this site in Chrome or Edge.</p>`;
      App.modal({ title: "📲 Download the station app", body: App.h(`<div class="stack">
        <p>The app opens straight from your home screen, opens pages faster and keeps saves made without internet safe.</p>${steps}</div>`),
        actions: [{ label: "OK", cls: "btn--primary" }] });
    });
    return btn;
  };

  function offerInstall() {
    if (!window.isSecureContext || installed() || App.demo) return;
    let until = 0;
    try { until = Number(localStorage.getItem("kigala.install-dismissed") || 0); } catch (e) { /* ignore */ }
    if (Date.now() < until) return;
    App.wantsInstallTip = true;
    showInstallTip();
  }

  function showInstallTip() {
    if (!App.wantsInstallTip || document.getElementById("install-tip")) return;
    const content = App.$(".content");
    if (!content) return;
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
    const how = installPrompt ? "" : ios
      ? "Tap <strong>Share</strong> (the square with an arrow) and then <strong>Add to Home Screen</strong>."
      : "Open the browser menu (⋮) and choose <strong>Install app</strong> or <strong>Add to Home screen</strong>.";
    const tip = App.h(`<div id="install-tip" class="install-tip" role="note">
      <span>📲 <strong>Install the station app on this phone</strong> so readings and expenses saved without internet are kept safely. ${how}</span>
      <span class="install-tip__actions">${installPrompt ? '<button type="button" class="btn btn--sm btn--primary" data-install>Install</button>' : ""}
      <button type="button" class="btn btn--sm" data-install-later>Not now</button></span></div>`);
    content.before(tip);
    App.on(tip, "click", "[data-install]", async () => {
      installPrompt.prompt();
      await installPrompt.userChoice.catch(() => null);
      installPrompt = null;
      tip.remove();
    });
    App.on(tip, "click", "[data-install-later]", () => {
      try { localStorage.setItem("kigala.install-dismissed", String(Date.now() + 14 * 86400 * 1000)); } catch (e) { /* ignore */ }
      tip.remove();
    });
  }

  /* ----------------------------------------------- server-synchronised clock */

  // The last offsets measured against the server are kept on the device, so a page opened without
  // internet still shows (and stamps offline saves with) server time, not the phone's own clock.
  const savedClock = (() => { try { return JSON.parse(localStorage.getItem("kigala.clock") || "{}"); } catch (e) { return {}; } })();
  let clockOffset = savedClock.station || 0;  // server wall clock (as UTC ms) minus browser ms
  let utcOffset = savedClock.utc || 0;        // server UTC minus browser ms
  let pausedAt = null;  // training portal: the business clock does not move
  App.serverNow = () => new Date(pausedAt ?? Date.now() + clockOffset); // read with timeZone "UTC"
  App.serverToday = () => App.serverNow().toISOString().slice(0, 10);
  /** The server's UTC time now (for "typed at" on saves made offline). */
  App.serverUtcNow = () => new Date(Date.now() + utcOffset);

  function setClock(t) {
    clockOffset = Date.parse(t.now + "Z") - Date.now();
    if (t.utc) utcOffset = Date.parse(t.utc + "Z") - Date.now();
    try { localStorage.setItem("kigala.clock", JSON.stringify({ station: clockOffset, utc: utcOffset, at: Date.now(), shift: t.current_shift })); } catch (e) { /* ignore */ }
    pausedAt = t.paused ? Date.parse(t.now + "Z") : null;
    App.currentShiftLabel = t.current_shift;
    const el = App.$("#clock-date");
    if (el) el.dataset.shift = t.current_shift;
  }
  async function syncClock() {
    try { setClock(await App.get("/api/time")); } catch (e) { /* keep ticking with the previous offset */ }
  }

  function tick() {
    const now = App.serverNow();
    const t = App.$("#clock-time"), d = App.$("#clock-date");
    if (!t) return;
    t.textContent = pausedAt !== null ? `⏸ ${now.toISOString().slice(11, 16)} training time` : now.toISOString().slice(11, 19);
    const day = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "2-digit", month: "short", year: "numeric" }).format(now);
    d.textContent = `${day}${d.dataset.shift ? " · " + d.dataset.shift : ""}`;
  }

  /* ------------------------------------------------------- menu counters */

  function setCounter(name, n, urgent) {
    const el = App.$(`[data-counter="${name}"]`);
    if (el) {
      el.textContent = n || "";
      el.classList.toggle("hidden", !n);
      el.classList.toggle("nav__count--calm", !urgent);
    }
    try { sessionStorage.setItem(`kigala.${name}`, JSON.stringify({ n, urgent })); } catch (e) { /* ignore */ }
  }

  /** Unread messages (everyone) and a manager's NEW warnings (red while a new one is urgent; "Mark all
      read" on the Warnings page clears it), in one small request the server does not count as use. */
  App.refreshCounts = async function () {
    if (!App.user) return;
    try {
      const res = await App.get("/api/counts");
      setCounter("messages", res.messages, true);
      if (res.warnings) setCounter("alerts", res.warnings.new, res.warnings.urgent);
    } catch (e) { /* ignore */ }
  };
  App.refreshAlertCount = App.refreshCounts;

  /** The director's menu counter: things a manager did that the director should check (Oversight). */
  App.refreshCheckCount = async function () {
    if (!App.user || App.user.role !== "DIRECTOR") return;
    try {
      const res = await App.get("/api/director/to-check");
      const el = App.$('[data-counter="checks"]');
      if (el) {
        el.textContent = res.count;
        el.classList.toggle("hidden", !res.count);
      }
      try { sessionStorage.setItem("kigala.checks", JSON.stringify({ n: res.count, urgent: true })); } catch (e) { /* ignore */ }
    } catch (e) { /* ignore */ }
  };

  /* Station checks (warnings, upcoming shifts, tidying up) run on the server after the page is shown,
     so opening a page never waits for them, and every 5 minutes while a page stays open. The server
     runs them at most once a minute for everyone, and this tab asks at most once a minute. New
     warnings then show in the menu counter. */
  let pageShown = false, pageOpened = false;
  function stationChecks() {
    let last = 0;
    try { last = Number(sessionStorage.getItem("kigala.checks-run") || 0); } catch (e) { /* ignore */ }
    if (Date.now() - last < 60000) return;
    try { sessionStorage.setItem("kigala.checks-run", String(Date.now())); } catch (e) { /* ignore */ }
    fetch("/api/checks", { method: "POST", credentials: "same-origin",
      headers: { Accept: "application/json", "X-Requested-With": "fetch" } })
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => { if (res && res.ran) { App.refreshAlertCount(); App.refreshCheckCount(); } })
      .catch(() => null);
  }
  /* The page's own data goes first. The server answers only a few requests at a time, so the menu
     counters, the manager's prompts, the once-a-minute login check, the clock and the station checks
     are only asked for once the page is open and its own data has arrived (or after 6 s at most). */
  const afterPageData = [];
  App.afterPageData = (fn) => {
    if (pageShown && pageOpened) fn();
    else afterPageData.push(fn);
  };
  const afterShown = () => {
    if (!(pageShown && pageOpened && App.user)) return;
    afterPageData.splice(0).forEach((fn) => { try { fn(); } catch (e) { /* ignore */ } });
    // A temporary password or 2-step login still to turn on: the server refuses everything else.
    if (App.user.must_change_password || App.user.two_step_required) return;
    setTimeout(stationChecks, 300);
    setInterval(stationChecks, 5 * 60 * 1000);
  };

  /* Managers and the director are logged out after 30 minutes without use (server: IDLE_MINUTES).
     Typing, clicking or scrolling counts as use even when nothing is sent, so filling in a long form
     never ends the session: while the page is being used, the server is told every few minutes. */
  function watchUse() {
    if (App.demo) return;
    let used = false;
    const mark = () => { used = true; };
    ["keydown", "pointerdown", "input", "scroll", "touchstart"].forEach((name) =>
      document.addEventListener(name, mark, { passive: true, capture: true }));
    setInterval(() => {
      if (!used || document.hidden) return;
      used = false;
      App.get("/api/auth/me").catch(() => null);
    }, 4 * 60 * 1000);
  }

  /* ------------------------------------------ first-Wednesday price review */

  App.showPriceReview = function (status, onDone) {
    const rows = status.current_prices.map((p) => `
      <div class="card" data-fuel="${p.fuel_type_id}">
        <div class="card__head"><h3>${App.fuelDot(p.color)}CURRENT ${App.esc(p.fuel.toUpperCase())} PRICE</h3>
          <strong>${p.price_per_litre ? App.money(p.price_per_litre) + " / L" : "Not set"}</strong></div>
        <div class="row">
          <label class="checkbox"><input type="radio" name="d-${p.fuel_type_id}" value="KEEP" ${p.price_per_litre ? "" : "disabled"}> KEEP CURRENT PRICE</label>
          <label class="checkbox"><input type="radio" name="d-${p.fuel_type_id}" value="UPDATE" ${p.price_per_litre ? "" : "checked"}> UPDATE PRICE</label>
        </div>
        <div class="field mt hidden" data-new><label>New ${App.esc(p.fuel)} price per litre (${App.esc(App.settings.currency)})</label>
          <input class="input input--big" type="number" inputmode="decimal" min="0" step="0.01" data-price></div>
      </div>`).join("");
    const body = App.h(`<div class="stack">
      <div class="banner banner--warn"><div class="banner__icon">⛽</div><div class="banner__body">
        <h2>FUEL PRICE UPDATE REQUIRED</h2>
        <p>${status.is_first_wednesday ? "Today is the first Wednesday of the new reporting period." : "A new reporting period has started."}
        Please review and update the current fuel selling prices before continuing.</p></div></div>
      ${rows}</div>`);
    const sync = () => App.$$("[data-fuel]", body).forEach((card) => {
      const choice = App.$("input[type=radio]:checked", card);
      App.$("[data-new]", card).classList.toggle("hidden", !choice || choice.value !== "UPDATE");
    });
    body.addEventListener("change", sync);
    sync();
    App.modal({
      title: "⛽ Fuel price review", body, dismissible: false,
      actions: [{
        label: "Confirm prices", cls: "btn--primary btn--lg",
        onClick: async () => {
          const decisions = [];
          for (const card of App.$$("[data-fuel]", body)) {
            const choice = App.$("input[type=radio]:checked", card);
            if (!choice) { App.toast("Choose Keep or Update for every fuel", "error"); return false; }
            const d = { fuel_type_id: Number(card.dataset.fuel), action: choice.value };
            if (choice.value === "UPDATE") {
              d.price_per_litre = App.$("[data-price]", card).value;
              if (!(Number(d.price_per_litre) > 0)) { App.toast("Enter a valid new price", "error"); return false; }
            }
            decisions.push(d);
          }
          await App.post("/api/prices/review", { decisions });
          App.toast("Fuel prices confirmed and recorded.", "ok");
          if (onDone) onDone();
        },
      }],
    });
  };

  async function managerPrompts() {
    try {
      const status = await App.get("/api/periods/status");
      App.periodStatus = status;
      if (status.price_review_required) App.showPriceReview(status, () => location.reload());
    } catch (e) { /* non-fatal */ }
  }

  /* ---------------------------------------------------------------- init */

  /**
   * Every protected page calls App.init({ role, title }).
   * role: "MANAGER" | "STAFF" | null (any logged-in user)
   */
  App.init = async function ({ role = null, title = "" } = {}) {
    // Opening another page in the same tab: draw it at once with what the last page learned, and check
    // with the server in the background (reload if anything that matters changed, e.g. role or station).
    // Checked at most once a minute, after the page's own data: the server checks every request anyway.
    const known = readBoot();
    // Asked together (each trip to the server takes time); settings are only used once logged in.
    const ask = () => Promise.all([App.get("/api/auth/me"), App.get("/api/settings")]);
    let me, s, clock = null;
    if (known) {
      ({ me, s } = known);
      if (!(Date.now() - known.at < 60000)) App.afterPageData(() => ask().then(([m, st]) => {
        saveBoot(m, st);
        if (bootKey(m, st) !== bootKey(me, s)) location.reload();
      }).catch(() => null));
    } else {
      // Nothing known on this tab yet: the clock is asked for in the same request.
      const fresh = ask();
      clock = syncClock();
      [me, s] = await fresh;
      saveBoot(me, s);
    }
    App.user = me.user;
    const onPasswordPage = location.pathname.endsWith("/change-password.html");
    // A temporary password, or 2-step login required but not on yet: only the Change password page works.
    if ((App.user.must_change_password || App.user.two_step_required) && !onPasswordPage) {
      location.href = "/change-password.html";
      return new Promise(() => {});
    }
    if (role && App.user.role !== role) {
      location.href = App.home(App.user);
      return new Promise(() => {});
    }
    App.station = s.station;
    App.settings = s.settings;
    App.demo = !!s.demo;
    renderShell(title);
    if (App.demo) renderTrainingBanner();
    const download = App.downloadButton("btn btn--sm sidebar__download");
    if (download) App.$(".sidebar__actions").append(download);
    // Offline support: saved copies of pages/data (needs HTTPS or localhost) and the outbox.
    App.registerServiceWorker();
    // Ask the browser not to delete this site's saved data (granted more readily to installed apps).
    if (navigator.storage && navigator.storage.persist) {
      navigator.storage.persisted().then((yes) => yes || navigator.storage.persist()).catch(() => null);
    }
    // A known clock offset is good enough to show the page now; it is re-measured every 5 minutes.
    // Training: the clock is paused, so it is always asked for.
    const clockAge = Date.now() - (savedClock.at || 0);
    if (clock) await clock;      // already on its way, with who is logged in
    else if (App.demo || savedClock.station === undefined) await syncClock();
    else if (!(clockAge >= 0 && clockAge < 5 * 60 * 1000)) App.afterPageData(() => syncClock().then(tick));
    else if (savedClock.shift) {
      App.currentShiftLabel = savedClock.shift;
      const el = App.$("#clock-date");
      if (el) el.dataset.shift = savedClock.shift;
    }
    tick();
    setInterval(tick, 1000);
    setInterval(syncClock, 5 * 60 * 1000);
    // A page the browser built ahead of time (see speculation-rules.json) loads its data now, but sends
    // offline saves and shows prompts only once it is actually opened.
    const whenOpened = () => {
      pageOpened = true;
      afterShown();
      if (App.user.role === "STAFF") offerInstall();
      renderOfflineBar();
      App.flushOutbox();
      setInterval(() => { if (readBox().length) App.flushOutbox(); }, 30000);
      if (App.user.role === "MANAGER" || App.user.role === "DIRECTOR") watchUse();
      if (App.user.role === "DIRECTOR" && !onPasswordPage) App.afterPageData(App.refreshCheckCount);
      if (App.user.role === "MANAGER" && !onPasswordPage) App.afterPageData(managerPrompts);
      if (!onPasswordPage) {
        App.afterPageData(App.refreshCounts);       // meanwhile the menu shows the last known numbers
        // New messages show while a page stays open (only while it is on screen).
        setInterval(() => { if (document.visibilityState === "visible") App.refreshCounts(); }, 2 * 60 * 1000);
      }
    };
    if (document.prerendering) document.addEventListener("prerenderingchange", whenOpened, { once: true });
    else whenOpened();
    return App.user;
  };

  /* Who is logged in and the station settings, kept for this browser tab only (sessionStorage). */
  const BOOT = "kigala.boot";
  function readBoot() {
    try { const v = JSON.parse(sessionStorage.getItem(BOOT) || "null"); return v && v.me && v.s ? v : null; } catch (e) { return null; }
  }
  function saveBoot(me, s) {
    try { sessionStorage.setItem(BOOT, JSON.stringify({ me, s, at: Date.now() })); } catch (e) { /* ignore */ }
  }
  /** Opening the site or just signed in: who is logged in, the settings and the clock in one request,
      kept for the page about to open, which then draws at once and asks only for its own data.
      Rejects (status 401) when nobody is logged in. */
  App.fetchStart = async () => {
    const get = (url) => App.api("GET", url, undefined, { allow401: true });
    const [me, s, t] = await Promise.all([get("/api/auth/me"), get("/api/settings"), get("/api/time")]);
    saveBoot(me, s);
    setClock(t);
    return me;
  };
  /** Forget it when the person or station changes (log in, log out, the login ends, switch station). */
  App.forgetBoot = () => {
    try { [BOOT, "kigala.alerts", "kigala.messages", "kigala.checks"].forEach((k) => sessionStorage.removeItem(k)); } catch (e) { /* ignore */ }
  };
  // Only what the page is drawn from (not times like "last login", which change on their own).
  const bootKey = (me, s) => JSON.stringify([
    ["id", "role", "full_name", "username", "station_id", "must_change_password", "is_active", "stations"].map((k) => me.user[k]),
    s.station && [s.station.id, s.station.name], s.settings, !!s.demo]);

  /* ------------------------------------------------------- pages open at once */
  /* As in the hotel system: each page draws its menu and top bar before the browser shows its first
     frame (#page-drawn at the end of every page), with the menu scrolled where it was, so they stay
     still. The page's content shows at once, without fading; parts still waiting for their
     data say "Loading…", and a thin bar shows under the header until the page's first App.run - its
     main code - has finished (never longer than 6 s). Then the counters and checks are asked for. */
  let pageStarted = false;
  App.ready = () => {
    const shell = document.getElementById("shell");
    if (shell) shell.classList.add("is-ready");
    if (!pageShown) { pageShown = true; afterShown(); }
  };
  setTimeout(App.ready, 6000);

  // Pages are no longer copied into the tab's storage to show while they load (they show at once
  // instead): drop copies an older version of the site left in this tab.
  try {
    Object.keys(sessionStorage).filter((k) => /^kigala\.cop(y:|ies$)/.test(k)).forEach((k) => sessionStorage.removeItem(k));
  } catch (e) { /* ignore */ }

  /* Every press answers at once: a pressed button dims and cannot be pressed again until its work is
     done (a thin bar under the header shows when that takes a moment); a pressed menu item is
     highlighted at once and the bar shows while the next page opens. */
  let pressed = null;
  document.addEventListener("click", (e) => {
    pressed = e.target instanceof Element ? e.target.closest("button, .btn, .tab, [role=button]") : null;
    if (pressed) setTimeout(() => { pressed = null; }, 0);       // only the work started by this press
  }, true);
  document.addEventListener("touchstart", () => {}, { passive: true });   // iPhone: show the press

  let working = 0;
  function startWork() {
    const button = pressed;
    pressed = null;
    if (!button || !button.isConnected) return null;           // the page's own refreshes show nothing
    const shell = document.getElementById("shell");
    working += 1;
    if (shell) shell.classList.add("is-working");
    button.classList.add("is-busy");
    button.setAttribute("aria-busy", "true");
    return () => {
      button.classList.remove("is-busy");
      button.removeAttribute("aria-busy");
      working = Math.max(0, working - 1);
      if (!working && shell) shell.classList.remove("is-working");
    };
  }

  let leaveTimer = null;
  function stopLeaving(cameBack) {
    const shell = document.getElementById("shell");
    if (!shell) return;
    shell.classList.remove("is-leaving");
    App.$$(".nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("aria-current") === "page"));
    if (!cameBack) return;
    // Back to this page as it was left: a button that was busy opening another page is free again.
    shell.classList.remove("nav-open", "is-working");
    working = 0;
    App.$$(".is-busy").forEach((b) => { b.classList.remove("is-busy"); b.removeAttribute("aria-busy"); });
  }
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const link = e.target instanceof Element ? e.target.closest("a[href]") : null;
    const shell = document.getElementById("shell");
    if (!link || !shell || (link.target && link.target !== "_self") || link.hasAttribute("download")) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin || !/(\.html|\/)$/.test(url.pathname)) return;   // pages, not files
    if (url.hash && url.pathname === location.pathname && url.search === location.search) return;
    if (link.closest(".nav")) {
      App.$$(".nav a.active").forEach((a) => a.classList.remove("active"));
      link.classList.add("active");
    }
    shell.classList.add("is-leaving");
    clearTimeout(leaveTimer);
    leaveTimer = setTimeout(() => stopLeaving(false), 10000);   // the page did not change after all
  });
  window.addEventListener("pageshow", (e) => { if (e.persisted) stopLeaving(true); });   // back to this page

  /** Wrap async page code so failures are shown instead of silently breaking. */
  App.run = (fn) => {
    const first = !pageStarted;
    pageStarted = true;
    const done = first ? null : startWork();
    const run = fn().catch((err) => {
      if (err && err.message === "Please log in") return;
      console.error(err);
      App.error(err);
    });
    if (done) run.finally(done);
    if (first) run.finally(App.ready);
    return run;
  };
})();

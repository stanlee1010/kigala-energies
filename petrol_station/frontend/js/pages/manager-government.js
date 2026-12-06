/* GOVERNMENT PAYMENTS — taxes, levies, licences and fees the station owes, with their deadlines.
   Before each deadline the manager gets a first reminder (prepare the money) and a final reminder (pay now);
   after it, an overdue warning. They show under ⚠️ Warnings, on the dashboard and in the menu counter until
   the payment is marked paid. A repeating payment gets its next deadline when it is paid. */
App.run(async () => {
  await App.init({ role: "MANAGER", title: "Government Payments" });
  const page = App.$("#page");
  const params = new URLSearchParams(location.search);
  const STATUSES = ["DUE", "PAID", "CANCELLED"];
  let status = STATUSES.includes((params.get("status") || "").toUpperCase()) ? params.get("status").toUpperCase() : "DUE";
  let rows = [];
  const REPEAT = { NONE: "Does not repeat", MONTHLY: "Every month", QUARTERLY: "Every 3 months", YEARLY: "Every year" };
  // Suggestions only: any name can be typed.
  const NAMES = ["VAT return", "PAYE and SDL", "EWURA levy", "Business licence", "Fire safety certificate",
    "Service levy", "Property tax", "Weights and Measures fee", "Withholding tax", "Income tax instalment"];
  const AUTHORITIES = ["TRA", "EWURA", "Municipal council", "Fire and Rescue", "WMA", "OSHA", "NEMC"];

  const when = (days) => days === 0 ? "today" : days === 1 ? "tomorrow" : days === -1 ? "1 day ago"
    : days < 0 ? `${-days} days ago` : `in ${days} days`;
  const minusDays = (iso, days) => new Date(Date.parse(`${iso}T00:00:00Z`) - days * 86400000).toISOString().slice(0, 10);
  const weekday = (iso) => new Intl.DateTimeFormat("en-GB", { weekday: "short", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));

  function deadlineHtml(p) {
    const date = `<strong>${weekday(p.due_date)} ${App.date(p.due_date)}</strong>`;
    if (p.status !== "DUE") return date;
    const badge = {
      OVERDUE: App.badge("CRITICAL", `Overdue — ${-p.days_left} day${p.days_left === -1 ? "" : "s"}`),
      DEADLINE: App.badge("CRITICAL", `Final reminder — ${when(p.days_left)}`),
      SOON: App.badge("WARNING", `Coming up — ${when(p.days_left)}`),
    }[p.stage];
    return `${date}<div class="small">${badge || `<span class="muted">${when(p.days_left)}</span>`}</div>`;
  }
  const paymentHtml = (p) => `<strong>${App.esc(p.name)}</strong>
    ${p.authority ? `<div class="small muted">Paid to ${App.esc(p.authority)}</div>` : ""}
    ${p.reference ? `<div class="small muted">Ref. ${App.esc(p.reference)}</div>` : ""}
    ${p.note ? `<div class="small muted">${App.esc(p.note)}</div>` : ""}`;
  const amountHtml = (v) => (v === null || v === undefined ? '<span class="muted">not entered</span>' : App.money(v));

  page.innerHTML = `
    <div class="page-head"><div><h1>Government payments</h1>
      <p>Taxes, levies, licences and fees the station must pay. Before each deadline you get a <strong>first reminder</strong>
        (the payment is coming up — prepare the money) and a <strong>final reminder</strong> (the deadline is close — pay now).
        After the deadline it shows as <strong>overdue</strong>. Reminders appear under ⚠️ Warnings and on the dashboard
        until you mark the payment as paid.</p></div>
      <div class="row"><button class="btn btn--primary" id="add-btn" type="button">+ Add payment</button></div></div>
    <section class="kpis" id="summary"></section>
    <div class="tabs" id="tabs">${STATUSES.map((s) => `<button type="button" class="tab ${s === status ? "active" : ""}" data-status="${s}">
      ${{ DUE: "To pay", PAID: "Paid", CANCELLED: "Cancelled" }[s]}</button>`).join("")}</div>
    <div class="card"><div id="list"></div></div>`;

  function renderSummary(s) {
    const next = s.next;
    App.$("#summary").innerHTML = `
      <div class="kpi ${s.overdue ? "kpi--loss" : ""}"><div class="kpi__label">Overdue</div><div class="kpi__value">${s.overdue}</div>
        <div class="kpi__sub">${s.overdue ? App.money(s.overdue_amount) : "nothing late"}</div></div>
      <div class="kpi"><div class="kpi__label">Reminders now</div><div class="kpi__value ${s.reminded ? "text-warn" : ""}">${s.reminded}</div>
        <div class="kpi__sub">deadline coming up</div></div>
      <div class="kpi"><div class="kpi__label">Next deadline</div>
        <div class="kpi__value">${next ? App.date(next.due_date) : "—"}</div>
        <div class="kpi__sub">${next ? `${App.esc(next.name)} · ${when(next.days_left)}` : "nothing to pay"}</div></div>
      <div class="kpi"><div class="kpi__label">To pay</div><div class="kpi__value">${s.due_count}</div><div class="kpi__sub">payments not yet paid</div></div>`;
  }

  function render() {
    const columns = {
      DUE: [
        { key: "name", label: "Payment", render: paymentHtml },
        { key: "amount", label: "Amount", cls: "num", render: (p) => amountHtml(p.amount) },
        { key: "due_date", label: "Deadline", render: deadlineHtml },
        { key: "reminders", label: "Reminders", render: (p) => `<div class="small">First: ${App.date(p.first_reminder_on)}</div>
            <div class="small">Final: ${App.date(p.final_reminder_on)}</div>
            <div class="small muted">${p.first_reminder_days} and ${p.final_reminder_days} days before</div>` },
        { key: "repeat_every", label: "Repeats", render: (p) => App.esc(REPEAT[p.repeat_every] || p.repeat_every) },
        { key: "a", label: "", cls: "actions", render: (p) => `<div class="row">
            <button type="button" class="btn btn--sm btn--primary" data-pay="${p.id}">Mark paid</button>
            <button type="button" class="btn btn--sm" data-edit="${p.id}">Edit</button>
            <button type="button" class="btn btn--sm btn--danger" data-cancel="${p.id}">Cancel</button></div>` },
      ],
      PAID: [
        { key: "name", label: "Payment", render: paymentHtml },
        { key: "due_date", label: "Deadline", render: deadlineHtml },
        { key: "paid_on", label: "Paid on", render: (p) => `${App.date(p.paid_on)}${p.paid_on > p.due_date
            ? `<div class="small">${App.badge("WARNING", "Paid late")}</div>` : ""}` },
        { key: "paid_amount", label: "Amount paid", cls: "num", render: (p) => App.money(p.paid_amount) },
        { key: "payment_reference", label: "Receipt / reference", render: (p) => App.esc(p.payment_reference || "—") },
        { key: "paid_by_name", label: "Recorded by", render: (p) => App.esc(p.paid_by_name || "—") },
      ],
      CANCELLED: [
        { key: "name", label: "Payment", render: paymentHtml },
        { key: "due_date", label: "Deadline", render: deadlineHtml },
        { key: "amount", label: "Amount", cls: "num", render: (p) => amountHtml(p.amount) },
        { key: "cancelled_at", label: "Cancelled", render: (p) => `${App.datetime(p.cancelled_at)}
            <div class="small muted">by ${App.esc(p.cancelled_by_name || "—")}</div>` },
        { key: "cancel_reason", label: "Reason", render: (p) => App.esc(p.cancel_reason || "—") },
      ],
    }[status];
    App.$("#list").innerHTML = App.table({
      rows, columns,
      empty: { DUE: "Nothing to pay. Add a tax, levy, licence or fee with its deadline to be reminded before it is due.",
        PAID: "No payments marked as paid yet.", CANCELLED: "No cancelled payments." }[status],
    });
  }

  async function load() {
    const res = await App.get(`/api/government-payments${App.qs({ status })}`);
    rows = res.payments;
    renderSummary(res.summary);
    render();
  }
  const rowOf = (id) => rows.find((p) => p.id === Number(id));
  const refresh = async () => { await load(); App.refreshAlertCount(); };

  /* Add / edit: name, who is paid, amount, deadline, repeat and when to be reminded. */
  function openForm(p) {
    const form = App.h(`<form novalidate class="stack">
      <div class="form-grid">
        <div class="field"><label>Payment name</label>
          <input class="input" name="name" maxlength="100" required list="gov-names" placeholder="e.g. VAT return" value="${App.esc(p ? p.name : "")}"></div>
        <div class="field"><label>Paid to (optional)</label>
          <input class="input" name="authority" maxlength="120" list="gov-authorities" placeholder="e.g. TRA" value="${App.esc(p ? p.authority || "" : "")}"></div>
        <div class="field"><label>Amount (${App.esc(App.settings.currency)})</label>
          <input class="input" type="number" inputmode="decimal" min="0" step="any" name="amount" value="${p && p.amount !== null ? p.amount : ""}">
          <span class="hint">Leave empty if it is not known yet.</span></div>
        <div class="field"><label>Deadline</label>
          <input class="input" type="date" name="due_date" required value="${p ? p.due_date : ""}"></div>
        <div class="field"><label>Repeats</label>
          <select class="input" name="repeat_every">${App.options(Object.entries(REPEAT).map(([v, l]) => ({ v, l })), "v", "l", p ? p.repeat_every : "NONE")}</select>
          <span class="hint">When it is paid, the next one is added by itself.</span></div>
        <div class="field"><label>Control number / reference (optional)</label>
          <input class="input" name="reference" maxlength="80" value="${App.esc(p ? p.reference || "" : "")}"></div>
        <div class="field"><label>First reminder (days before the deadline)</label>
          <input class="input" type="number" inputmode="numeric" min="1" max="365" step="1" name="first_reminder_days" required value="${p ? p.first_reminder_days : 7}">
          <span class="hint">The payment is coming up: prepare the money.</span></div>
        <div class="field"><label>Final reminder (days before the deadline)</label>
          <input class="input" type="number" inputmode="numeric" min="0" max="364" step="1" name="final_reminder_days" required value="${p ? p.final_reminder_days : 2}">
          <span class="hint">The deadline is close: pay now. 0 = on the day.</span></div>
        <div class="field span-all"><label>Note (optional)</label>
          <input class="input" name="note" maxlength="255" value="${App.esc(p ? p.note || "" : "")}"></div>
      </div>
      <p class="small" data-preview></p>
      <datalist id="gov-names">${NAMES.map((n) => `<option value="${App.esc(n)}">`).join("")}</datalist>
      <datalist id="gov-authorities">${AUTHORITIES.map((n) => `<option value="${App.esc(n)}">`).join("")}</datalist>
    </form>`);
    const field = (name) => App.$(`[name="${name}"]`, form);
    const preview = () => {
      const due = field("due_date").value, first = parseInt(field("first_reminder_days").value, 10),
        final = parseInt(field("final_reminder_days").value, 10);
      const box = App.$("[data-preview]", form);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(due) || !(first >= 1) || !(final >= 0)) { box.innerHTML = ""; return; }
      if (final >= first) { box.innerHTML = '<span class="text-danger">The final reminder must be fewer days before the deadline than the first one.</span>'; return; }
      box.innerHTML = `You will be reminded on <strong>${weekday(minusDays(due, first))} ${App.date(minusDays(due, first))}</strong>
        and again on <strong>${weekday(minusDays(due, final))} ${App.date(minusDays(due, final))}</strong>.`;
    };
    form.addEventListener("input", preview);
    preview();
    App.modal({ title: p ? "Edit government payment" : "Add government payment", body: form, actions: [{ label: "Cancel" }, {
      label: "Save", cls: "btn--primary",
      onClick: async () => {
        if (!Validation.validate(form)) return false;
        const d = App.formData(form);
        if (Number(d.final_reminder_days) >= Number(d.first_reminder_days)) {
          App.toast("The final reminder must be fewer days before the deadline than the first one.", "error");
          return false;
        }
        if (p) await App.put(`/api/government-payments/${p.id}`, d); else await App.post("/api/government-payments", d);
        App.toast(p ? "Payment saved." : "Payment added. You will be reminded before the deadline.", "ok");
        if (!p && status !== "DUE") setStatus("DUE");
        await refresh();
      },
    }] });
  }

  /* Mark paid: the reminders stop; a repeating payment gets its next deadline. */
  function openPay(p) {
    const today = App.serverToday();
    const form = App.h(`<form novalidate class="stack">
      <p><strong>${App.esc(p.name)}</strong>${p.authority ? ` to ${App.esc(p.authority)}` : ""} — deadline ${App.date(p.due_date)}.</p>
      <div class="form-grid">
        <div class="field"><label>Amount paid (${App.esc(App.settings.currency)})</label>
          <input class="input input--big" type="number" inputmode="decimal" min="0" step="any" name="paid_amount" required data-positive
            value="${p.amount !== null && Number(p.amount) > 0 ? p.amount : ""}"></div>
        <div class="field"><label>Date paid</label><input class="input" type="date" name="paid_on" value="${today}" max="${today}" required></div>
        <div class="field span-all"><label>Receipt / reference number (optional)</label><input class="input" name="payment_reference" maxlength="80"></div>
      </div>
      ${p.repeat_every !== "NONE" ? `<p class="small muted">This payment repeats (${App.esc(REPEAT[p.repeat_every].toLowerCase())}):
        the next one is added by itself with its own reminders.</p>` : ""}
    </form>`);
    App.modal({ title: "Mark as paid", body: form, actions: [{ label: "Cancel" }, {
      label: "Mark paid", cls: "btn--primary",
      onClick: async () => {
        if (!Validation.validate(form)) return false;
        const d = App.formData(form);
        if (d.paid_on > today) { App.toast("The date paid cannot be in the future.", "error"); return false; }
        const res = await App.post(`/api/government-payments/${p.id}/pay`, d);
        App.toast(res.next ? `Marked as paid. Next deadline: ${App.date(res.next.due_date)}.` : "Marked as paid. Its reminders have stopped.", "ok");
        await refresh();
      },
    }] });
  }

  App.$("#add-btn").addEventListener("click", () => openForm(null));
  App.on(App.$("#list"), "click", "[data-edit]", (e, b) => openForm(rowOf(b.dataset.edit)));
  App.on(App.$("#list"), "click", "[data-pay]", (e, b) => openPay(rowOf(b.dataset.pay)));
  App.on(App.$("#list"), "click", "[data-cancel]", (e, b) => App.run(async () => {
    const p = rowOf(b.dataset.cancel);
    const reason = await App.ask({ title: `Cancel "${App.esc(p.name)}"?`, confirmLabel: "Cancel payment", danger: true,
      message: "Use this when the payment is not owed (for example it was entered by mistake). Its reminders stop and it stays in the Cancelled list."
        + (p.repeat_every !== "NONE" ? " No next payment is added." : ""),
      input: { label: "Reason", required: true } });
    if (!reason) return;
    await App.post(`/api/government-payments/${p.id}/cancel`, { reason });
    App.toast("Payment cancelled.", "ok");
    await refresh();
  }));

  function setStatus(s) {
    status = s;
    App.$$("#tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.status === s));
    history.replaceState(null, "", s === "DUE" ? location.pathname : `?status=${s}`);
  }
  App.on(App.$("#tabs"), "click", "[data-status]", (e, t) => App.run(async () => { setStatus(t.dataset.status); await load(); }));

  await load();
});

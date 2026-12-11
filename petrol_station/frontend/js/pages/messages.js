/* MESSAGES — inbox and sent; write to one person or a whole station (who may write to whom:
   backend/services/messages.py). Opening the inbox marks its messages read; new ones stay marked
   on screen until the page is opened again. */
App.run(async () => {
  await App.init({ title: "Messages" });
  const page = App.$("#page");

  page.innerHTML = `
    <div class="page-head"><div><h1>Messages</h1>
      <p>Private: only the sender and the people a message is for can read it.</p></div>
      <button class="btn btn--primary" id="write" type="button">✏️ New message</button></div>
    <div class="tabs" id="tabs"><button class="tab active" data-box="inbox">Inbox</button><button class="tab" data-box="sent">Sent</button></div>
    <div id="list" class="msg-list"></div>`;
  let box = "inbox", contacts = null;

  const who = (p) => p.role === "DIRECTOR" ? "Director"
    : `${p.role === "MANAGER" ? "Manager" : "Staff"}${p.station_name ? " · " + p.station_name : ""}`;
  const newMark = '<span class="new-dot" aria-hidden="true"></span><span class="sr-only">New: </span>';

  async function load() {
    const res = await App.get(`/api/messages?box=${box}`);
    App.$("#list").innerHTML = res.messages.map((m) => `
      <article class="msg ${m.is_new ? "is-new" : ""}">
        <div class="msg__head">
          <span class="msg__who">${m.is_new ? newMark : ""}${box === "inbox" ? App.esc(m.sender_name) : "To " + App.esc(m.to)}</span>
          <span class="msg__meta">${box === "inbox" ? `to ${App.esc(m.to)} · ` : ""}${App.esc(App.datetime(m.created_at))}${
            box === "sent" ? ` · read by ${m.read_by} of ${m.recipients}` : ""}</span>
        </div>
        <p class="msg__body">${App.esc(m.body)}</p>
        ${m.can_reply ? `<div class="msg__actions"><button class="btn btn--sm" data-reply="${m.sender_id}">↩ Reply</button></div>` : ""}
      </article>`).join("")
      || `<div class="empty">${box === "inbox" ? "No messages yet." : "You have not sent any messages yet."}</div>`;
    if (box === "inbox" && res.unread) {
      await App.post("/api/messages/read-all");
      App.refreshCounts();
    }
  }

  async function compose(replyTo = null) {
    contacts = contacts || await App.get("/api/messages/contacts");
    const choices = [
      ...contacts.groups.map((g) => `<option value="group:${App.esc(g.key)}">👥 ${App.esc(g.name)}</option>`),
      ...contacts.people.map((p) => `<option value="person:${p.id}" ${replyTo === p.id ? "selected" : ""}>${App.esc(p.full_name)} (${App.esc(who(p))})</option>`),
    ].join("");
    if (!choices) { App.toast("There is nobody you can write to yet.", "info"); return; }
    const form = App.h(`<form class="msg-compose" novalidate>
      <div class="field"><label for="msg-to">To</label>
        <select class="input" id="msg-to" name="to" required><option value="">Choose who…</option>${choices}</select></div>
      <div class="field"><label for="msg-body">Message</label>
        <textarea class="input" id="msg-body" name="body" maxlength="2000" required></textarea>
        <span class="hint">Up to 2,000 characters.</span></div></form>`);
    App.modal({
      title: replyTo ? "Reply" : "New message", body: form,
      actions: [{ label: "Cancel" }, {
        label: "Send", cls: "btn--primary",
        onClick: async () => {
          if (!Validation.validate(form)) return false;
          const { to, body } = App.formData(form);
          const cut = to.indexOf(":");
          const [kind, value] = [to.slice(0, cut), to.slice(cut + 1)];
          await App.post("/api/messages", kind === "group" ? { body, group: value } : { body, to: [Number(value)] });
          App.toast("Message sent.", "ok");
          if (box === "sent") await load();
        },
      }],
    });
    if (replyTo) setTimeout(() => App.$("#msg-body").focus(), 40);
  }

  App.$("#write").addEventListener("click", () => App.run(() => compose()));
  App.on(page, "click", "[data-reply]", (e, b) => App.run(() => compose(Number(b.dataset.reply))));
  App.on(App.$("#tabs"), "click", ".tab", (e, t) => {
    App.$$("#tabs .tab").forEach((x) => x.classList.toggle("active", x === t));
    box = t.dataset.box;
    App.run(load);
  });
  await load();
});

/* Vendor dashboard: live orders board with accept / reject / status buttons. */
Dash.register("vendor", { id: "orders", label: "Orders", icon: "bi-receipt", async render(el) {
  let view = "active", timer = null, lastCount = -1;
  const NEXT = { PAID: [["CONFIRMED", "Accept", "btn-success"]], PLACED: [["CONFIRMED", "Confirm order", "btn-success"]], CONFIRMED: [["PREPARING", "Start preparing", "btn-dark"]], PREPARING: [["READY_FOR_PICKUP", "Mark ready", "btn-dark"]] };
  const payPill = (o) => o.payment_mode === "COD"
    ? (o.cod_collected_at ? '<span class="status-pill">COD — collected</span>' : '<span class="status-pill warn">COD — cash</span>')
    : '<span class="status-pill">Paid online</span>';
  const moneyLine = (o) => {
    const m = o.vendor_money; if (!m) return "";
    const done = !!o.cod_collected_at;
    if (o.payment_mode === "COD" && o.fulfillment_type === "PICKUP")
      return `<div class="small mt-1"><i class="bi bi-cash"></i> <strong>COD pickup${done ? " (cash collected)" : ""}:</strong> the customer ${done ? "paid" : "pays"} <strong>${App.money(m.cod_collected)}</strong> cash ${done ? "at handover" : "when collecting"}. You keep <strong>${App.money(m.earn)}</strong>; <strong>${App.money(m.cod_owed)}</strong> ${done ? "was" : "is"} deducted from your wallet earnings automatically.</div>`;
    if (o.payment_mode === "COD")
      return `<div class="small mt-1"><i class="bi bi-cash"></i> <strong>COD delivery${done ? " (cash collected)" : ""}:</strong> the rider ${done ? "collected" : "collects"} <strong>${App.money(o.total)}</strong> cash from the customer. Your food earnings of <strong>${App.money(m.earn)}</strong> ${done ? "went" : "go"} to your wallet ${done ? "" : "as usual"}.</div>`;
    return `<div class="small meta mt-1">Paid online — you earn <strong>${App.money(m.earn)}</strong> after commission.</div>`;
  };
  async function load(quiet) {
    const list = await App.call(`/vendor/orders`, { params: { view } }); if (!list) return; el._orders = list;
    if (view === "active" && lastCount >= 0 && list.filter((o) => o.status === "PAID" || o.status === "PLACED").length > lastCount && quiet) UI.toast("New order received!");
    lastCount = list.filter((o) => o.status === "PAID" || o.status === "PLACED").length;
    el.innerHTML = `<div class="d-flex gap-2 mb-3"><button class="pill-btn ${view === "active" ? "active" : ""}" data-view="active">Active</button><button class="pill-btn ${view === "history" ? "active" : ""}" data-view="history">History</button></div>` +
      (list.length ? list.map((o) => { const locked = !!(o.scheduled_for && !o.released_at); return `<div class="panel mb-2"><div class="d-flex justify-content-between flex-wrap gap-1"><strong>${App.esc(o.code)}</strong><span>${locked ? '<span class="status-pill warn">Scheduled</span> ' : ""}${App.fulfilPill(o)} ${payPill(o)} ${App.statusPill(o.status)}</span></div>
        <div class="meta">${App.fmtDate(o.created_at)}${o.scheduled_for ? ` &middot; <strong>Scheduled for ${App.fmtDate(o.scheduled_for)}</strong>` : ""}</div>
        <ul class="my-2 ps-3">${o.items.map((i) => `<li><strong>${i.quantity}x</strong> ${App.esc(i.name)}${i.special_instructions ? ` <em class="meta">(${App.esc(i.special_instructions)})</em>` : ""}</li>`).join("")}</ul>
        ${o.notes ? `<div class="meta">Note: ${App.esc(o.notes)}</div>` : ""}
        <div class="meta"><i class="bi bi-telephone"></i> ${App.esc(o.customer_phone)}${o.fulfillment_type === "PICKUP" ? " &middot; <strong>Customer collects from you</strong>" : " &middot; " + App.esc(o.delivery_address)}</div>
        ${o.rider ? `<div class="meta"><i class="bi bi-bicycle"></i> Rider: ${App.esc(o.rider.name)} ${App.esc(o.rider.phone || "")}</div>` : ""}
        ${o.status === "RETURNED" ? `<div class="meta mt-1 text-warning"><i class="bi bi-arrow-counterclockwise"></i> <strong>The rider is bringing this order back.</strong> Accept the return so they can set off; the food will not go back on sale.</div>` : ""}
        ${o.status === "ACCEPTED_RETURN" ? `<div class="meta mt-1"><i class="bi bi-arrow-counterclockwise"></i> Return accepted — waiting for the rider to bring the food back. Confirm receipt once you have it; it will not go back on sale.</div>` : ""}
        ${moneyLine(o)}
        <div class="d-flex justify-content-between align-items-center mt-2"><strong>${App.money(o.total)}</strong>
          <div class="d-flex gap-2">${locked ? `<span class="meta align-self-center"><i class="bi bi-clock"></i> Opens for you closer to the scheduled time</span>` : `${(NEXT[o.status] || []).map(([s, l, c]) => `<button class="btn btn-sm ${c}" data-id="${o.id}" data-s="${s}">${l}</button>`).join("")}
          ${o.status === "RETURNED" ? `<button class="btn btn-sm btn-success" data-ret="accept" data-id="${o.id}">Accept return</button><button class="btn btn-sm btn-outline-danger" data-ret="decline" data-id="${o.id}">Decline</button>` : ""}
          ${o.status === "ACCEPTED_RETURN" ? `<button class="btn btn-sm btn-success" data-ret="confirm" data-id="${o.id}">Confirm receipt</button>` : ""}
          ${o.fulfillment_type === "PICKUP" && o.status === "READY_FOR_PICKUP" ? `<button class="btn btn-sm btn-success" data-id="${o.id}" data-collect="1">Hand over (enter code)</button>` : ""}
          ${["PAID", "PLACED", "CONFIRMED"].includes(o.status) ? `<button class="btn btn-sm btn-outline-danger" data-id="${o.id}" data-reject="1">Reject</button>` : ""}`}</div></div></div>`; }).join("")
        : App.empty("bi-receipt", view === "active" ? "No active orders" : "No past orders", "New orders appear here automatically."));
  }
  el.addEventListener("click", async (e) => {
    const t = e.target.closest("button"); if (!t) return;
    if (t.dataset.view) { view = t.dataset.view; return load(); }
    if (t.dataset.collect) {
      const o = (el._orders || []).find((x) => x.id === Number(t.dataset.id));
      const code = await Scanner.promptCode({ orderCode: o ? o.code : "this order" });
      if (code && (await App.call(`/vendor/orders/${t.dataset.id}/collect`, { method: "POST", body: { code } }))) { UI.toast("Order handed over."); load(); }
    } else if (t.dataset.reject) {
      const f = await Dash.formModal({ title: "Reject order", submitLabel: "Reject order", fields: [{ name: "note", label: "Reason (shown to the customer)", type: "textarea", required: true }] });
      if (f && (await App.call(`/vendor/orders/${t.dataset.id}/status`, { method: "POST", body: { status: "CANCELLED", note: f.note } }))) { UI.toast("Order rejected."); load(); }
    } else if (t.dataset.ret === "accept") {
      if (await App.call(`/vendor/orders/${t.dataset.id}/return/accept`, { method: "POST" })) { UI.toast("Return accepted. The rider can bring the food back."); load(); }
    } else if (t.dataset.ret === "decline") {
      const f = await Dash.formModal({ title: "Decline return", submitLabel: "Decline return", fields: [{ name: "note", label: "Why can't you take the food back?", type: "textarea", required: true, maxlength: 300 }] });
      if (f && (await App.call(`/vendor/orders/${t.dataset.id}/return/decline`, { method: "POST", body: { note: f.note } }))) { UI.toast("Return declined."); load(); }
    } else if (t.dataset.ret === "confirm") {
      if (!confirm("Confirm you have received the returned food? This closes the order — the food will not go back on sale.")) return;
      if (await App.call(`/vendor/orders/${t.dataset.id}/return/confirm`, { method: "POST" })) { UI.toast("Return confirmed."); load(); }
    } else if (t.dataset.s && (await App.call(`/vendor/orders/${t.dataset.id}/status`, { method: "POST", body: { status: t.dataset.s } }))) { UI.toast("Order updated."); load(); }
  });
  await load();
  timer = setInterval(() => load(true), 15000);
  this.teardown = () => clearInterval(timer);   // dash.js calls this when you leave the section
} });

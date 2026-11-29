/* Admin: Customer debts — money customers owe KORA EATS for orders that were never
   delivered (COD no-shows / refused payments). Shows the running total owed, every
   debt with its repayment history, and lets an admin correct or write off a debt. */
Dash.register("admin", { id: "debts", label: "Customer debts", icon: "bi-person-exclamation", async render(el) {
  const KIND_LABEL = { COD_REFUSED: "Refused to pay", NO_SHOW: "No show", PREPAID_NO_SHOW: "Prepaid no-show", ADJUSTMENT: "Adjustment" };
  let rows = [], detail = null;

  const paint = async () => {
    const d = await App.call("/admin/finance/customer-debts");
    if (!d) return;
    rows = d.debts || [];
    const sel = detail ? rows.find((r) => r.id === detail) : null;
    if (detail && !sel) detail = null;

    const body = rows.map((r) => {
      const open = r.outstanding > 0.005;
      return `<tr class="${detail === r.id ? "table-active" : ""} clickable" data-open="${r.id}">
        <td class="small">${App.esc(r.name || r.email || "?")}<div class="meta">${App.esc(r.phone || "")} ${r.email ? `&middot; ${App.esc(r.email)}` : ""}</div></td>
        <td class="small">${App.esc(r.order_code || "—")}</td>
        <td class="small">${KIND_LABEL[r.kind] || r.kind}${r.reason ? `<div class="meta">${App.esc(r.reason)}</div>` : ""}</td>
        <td class="text-end">${App.money(r.amount)}<div class="meta small">food ${App.money(r.food_amount)} + delivery ${App.money(r.delivery_amount)}</div></td>
        <td class="text-end fw-semibold ${open ? "text-danger" : ""}">${App.money(r.outstanding)}</td>
        <td><span class="status-pill ${open ? "warn" : ""}">${open ? "Open" : "Cleared"}</span></td>
        <td class="small text-nowrap">${App.fmtDate(r.created_at)}</td></tr>`;
    });

    const dPanel = sel ? `<div class="chart-box mb-3" id="debt-detail"><h2 class="h6">Debt #${sel.id} — order ${App.esc(sel.order_code || "—")}</h2>
      <div class="row g-2 small">
        <div class="col-md-6">
          <div><span class="meta">Customer:</span> ${App.esc(sel.name || "?")} &middot; ${App.esc(sel.phone || "—")} &middot; ${App.esc(sel.email || "")}</div>
          <div><span class="meta">Kind:</span> ${KIND_LABEL[sel.kind] || sel.kind} (${App.esc(sel.reason || "—")}) · <span class="meta">Raised:</span> ${App.fmtDate(sel.created_at)}</div>
          <div><span class="meta">Original:</span> ${App.money(sel.amount)} (food ${App.money(sel.food_amount)} + delivery ${App.money(sel.delivery_amount)}) · <span class="meta">Still owed:</span> <strong class="${sel.outstanding > 0 ? "text-danger" : ""}">${App.money(sel.outstanding)}</strong></div>
          ${sel.note ? `<div class="meta">Note: ${App.esc(sel.note)}</div>` : ""}
        </div>
        <div class="col-md-6">
          <div class="meta mb-1">Repayments (${sel.repayments.length}):</div>
          ${sel.repayments.length ? `<table class="table table-sm mb-2"><tbody>${sel.repayments.map((p) => `<tr>
            <td class="small text-nowrap">${App.fmtDate(p.created_at)}</td>
            <td class="small">${App.money(p.amount)}${p.reference ? ` <span class="meta">${App.esc(p.reference)}</span>` : ""}</td>
            <td class="small meta">${p.reversed > 0 ? `reversed ${App.money(p.reversed)}` : "applied"}</td></tr>`).join("")}</tbody></table>`
            : `<div class="meta mb-2">No repayments yet.</div>`}
          ${sel.outstanding > 0 ? `<button class="btn btn-sm btn-outline-dark" id="debt-adjust">Adjust / write off</button>` : ""}
        </div>
      </div></div>` : "";

    el.innerHTML = `
      <div class="stat-grid">
        ${Dash.stat(App.money(d.total_outstanding), "Customers owe KORA EATS")}
        ${Dash.stat(App.money(d.total_repaid), "Debts cleared (repaid)")}
        ${Dash.stat(d.customers_owing, "Customers with open debt")}
        ${Dash.stat(rows.length, "Total debts on record")}
      </div>
      <p class="meta mb-2">These are COD orders that were never delivered — the vendor and rider were already paid, so the customer owes the platform. They settle it with their next online payment (added to the order total) or a standalone debt payment; COD stays blocked until then.</p>
      ${dPanel}
      <div class="chart-box"><h2 class="h6">Debts</h2>
        ${rows.length ? Dash.table(["Customer", "Order", "Reason", "Original", "Still owed", "Status", "Raised"], body)
          : App.empty("bi-person-exclamation", "No customer debts", "Orders that can't be delivered will appear here.")}</div>`;

    el.querySelectorAll("tr[data-open]").forEach((tr) => tr.addEventListener("click", (e) => {
      if (e.target.closest("button,a")) return;
      detail = Number(tr.dataset.open); paint();
    }));
    document.getElementById("debt-adjust")?.addEventListener("click", async () => {
      const vals = await Dash.formModal({ title: `Adjust debt #${sel.id} (order ${sel.order_code})`, submitLabel: "Save", fields: [
        { name: "new_amount", label: `New total owed (GH₵) — currently ${Number(sel.amount).toFixed(2)}; can't go below what's already been paid`, type: "number", required: true, step: "0.01", min: 0, max: 100000, value: Number(sel.amount).toFixed(2) },
        { name: "note", label: "Reason (audit log)", type: "textarea", required: true, maxlength: 200, placeholder: "e.g. customer paid cash to the rider, write-off approved" }] });
      if (!vals) return;
      const r = await App.call(`/admin/finance/customer-debts/${sel.id}/adjust`, { method: "POST", body: { new_amount: Number(vals.new_amount), note: vals.note } });
      if (r) { UI.toast("Debt updated."); paint(); }
    });
  };
  await paint();
} });

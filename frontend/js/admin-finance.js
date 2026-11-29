/* Admin: the Payout Wallet — money that actually arrived (settlements), what is owed,
   COD cash in circulation, the unified transaction feed, CSV reports and cash remittances.
   Built for the Paystack Starter account: Paystack auto-settles to the owner's external
   account; this screen reconciles what arrived and what may be paid out by hand. */
Dash.register("admin", { id: "finance", label: "Money & payouts", icon: "bi-bank", async render(el) {
  let days = 30, kind = "";
  const STATUS_LABEL = { PENDING: "Pending", SETTLED: "Settled", PARTIALLY_SETTLED: "Partially settled",
                         RECONCILIATION_REQUIRED: "Check difference", DISPUTED: "Disputed",
                         UNSETTLED: "Awaiting settlement", OFFLINE: "Cash (offline)",
                         PENDING_ADMIN_REVIEW: "With our team", APPROVED: "Approved", PROCESSING: "Sending",
                         SUCCESS: "Paid out", SUCCESSFUL: "Paid", FAILED: "Failed", REJECTED: "Declined",
                         CANCELLED: "Cancelled", RECORDED: "Recorded" };
  const stClass = (s) => (s === "SETTLED" ? "" : s === "PENDING" ? "warn" : "bad");
  const KIND_LABEL = { PAYMENT: "Customer payment", SETTLEMENT: "Paystack payout", WITHDRAWAL: "Payout sent", REFUND: "Refund", CASH_REMITTANCE: "Cash handed in" };

  const paint = async () => {
    const [ov, txns, sts, exp, debts, remits] = await Promise.all([
      App.call("/admin/finance/overview"), App.call("/admin/finance/transactions", { params: { days, kind: kind || undefined, limit: 60 } }),
      App.call("/admin/finance/settlements"), App.call("/admin/finance/expected-settlement"),
      App.call("/admin/finance/debts"), App.call("/admin/finance/cash-remittances", { params: { limit: 30 } })]);
    if (!ov) return;
    const c = ov.commission_breakdown || {};

    const txnRows = (txns || []).map((t) => `<tr><td class="small text-nowrap">${App.fmtDate(t.at)}</td><td>${KIND_LABEL[t.type] || t.type}</td>
      <td class="small text-break">${App.esc(t.reference || "")}</td><td class="small">${t.order_id ? `#${t.order_id}` : "—"}</td>
      <td class="small text-break">${App.esc(t.user || "")}</td><td class="small">${App.esc(t.actor || "—")}</td>
      <td class="small text-break">${App.esc(t.order_code || t.description || "")}</td>
      <td class="text-end ${t.amount < 0 ? "text-danger" : ""}">${App.money(t.amount)}</td><td><span class="status-pill ${stClass(t.status)}">${App.esc(STATUS_LABEL[t.status] || t.status)}</span></td></tr>`);
    const stRows = (sts || []).map((s) => `<tr><td class="small text-break">${App.esc(s.reference)}</td><td class="small">${App.fmtDate(s.settlement_date)}</td>
      <td class="text-end">${App.money(s.expected_amount)}</td><td class="text-end">${App.money(s.actual_amount)}</td>
      <td class="text-end ${s.difference < 0 ? "text-danger" : s.difference > 0 ? "text-warning" : ""}">${App.money(s.difference)}</td>
      <td class="small">${s.transaction_count}</td><td><span class="status-pill ${stClass(s.status)}">${STATUS_LABEL[s.status]}</span></td>
      <td>${["PENDING", "PARTIALLY_SETTLED", "RECONCILIATION_REQUIRED"].includes(s.status) ? `<button class="btn btn-sm btn-outline-dark" data-st-dispute="${s.id}">Dispute</button>` : ""}</td></tr>`);
    const remitRows = (remits || []).map((r) => `<tr><td class="small text-nowrap">${App.fmtDate(r.created_at)}</td><td>${App.esc(r.rider_name)}</td>
      <td class="text-end">${App.money(r.amount)}</td><td class="small text-break">${App.esc(r.reference)}</td>
      <td class="small">${r.method === "SELF" ? '<span class="status-pill">Rider recorded</span>' : '<span class="status-pill warn">Recorded by admin</span>'}</td>
      <td class="small">${App.esc(r.note || "")}</td></tr>`);
    const debtVendor = (debts?.commission_debts?.vendors || []).map((d) => `<tr><td>${App.esc(d.name)}</td><td class="text-end">${App.money(d.amount)}</td></tr>`).join("");
    const debtRider = (debts?.commission_debts?.riders || []).map((d) => `<tr><td>${App.esc(d.name)}</td><td class="text-end">${App.money(d.amount)}</td></tr>`).join("");
    const cashRows = (debts?.rider_cash || []).map((d) => `<tr class="clickable" data-cash="${d.rider_id}">
      <td>${App.esc(d.name)}</td><td class="text-end">${App.money(d.collected ?? d.cash_in_hand)}</td>
      <td class="text-end">${App.money(d.food_collected || 0)}</td><td class="text-end">${App.money(d.delivery_fees || 0)}</td>
      <td class="text-end">${App.money(d.rider_net_kept || 0)}</td><td class="text-end fw-semibold">${App.money(d.to_remit ?? d.cash_in_hand)}</td>
      <td class="text-end fw-semibold ${d.cash_in_hand > 0 ? "text-danger" : ""}">${App.money(d.cash_in_hand)}</td></tr>`).join("");

    el.innerHTML = `
      <div class="stat-grid">
        ${Dash.stat(App.money(ov.settlements_received), "Money from Paystack received")}
        ${Dash.stat(App.money(ov.available_for_payouts), "Safe to pay out")}
        ${Dash.stat(App.money(ov.vendor_withdrawals_awaiting?.amount || 0), "Vendor payouts waiting for you")}
        ${Dash.stat(App.money(ov.rider_withdrawals_awaiting?.amount || 0), "Rider payouts waiting for you")}
        ${Dash.stat(App.money(ov.refunds_awaiting_payment || 0), "Refunds you still need to send")}
        ${Dash.stat(App.money(ov.vendor_withdrawals_paid?.amount || 0), "Vendor payouts sent")}
        ${Dash.stat(App.money(ov.rider_withdrawals_paid?.amount || 0), "Rider payouts sent")}
        ${Dash.stat(App.money(ov.refunds_completed_total || 0), "Refunds sent")}
        ${Dash.stat(App.money(ov.platform_commission_earned), "KORA EATS commission earned")}
        ${Dash.stat(App.money(ov.paystack_fees_recorded || 0), "Paystack fees")}
        ${Dash.stat(App.money(ov.vendor_commission_debt || 0), "Vendors owe us (commission)")}
        ${Dash.stat(App.money(ov.rider_cash_outstanding || 0), "Cash riders are holding")}
        ${Dash.stat(App.money(ov.pending_financial_obligations || 0), "Money we still owe")}
        ${Dash.stat(App.money(ov.unreconciled_difference || 0), "Payments not yet matched")}
        ${Dash.stat(App.money(ov.cash_in_circulation || 0), "Delivery cash riders are repaying")}
      </div>
      <p class="meta mb-3">How the money flows: customers pay → Paystack collects it → Paystack sends it to your bank/MoMo → you record each arrival as a <strong>settlement</strong> → you pay vendors, riders and refunds by hand from that money.
        Cash-on-delivery orders skip Paystack completely: the rider or vendor keeps the cash and the system deducts what they owe you from their wallet earnings automatically — it clears as future online orders come in.
        ${ov.payout_mode === "manual" ? "Payouts and manual refunds can only be confirmed up to the money you have actually received." : ""}
        ${ov.expected_unsettled_payments ? ` Next Paystack payout should bring about <strong>${App.money(ov.expected_unsettled_payments.amount)}</strong> from ${ov.expected_unsettled_payments.count} payment(s).` : ""}</p>

      <div class="row g-3">
        <div class="col-lg-7"><div class="chart-box"><h2 class="h6">Money from Paystack</h2>
          <div class="small meta mb-2">Each time Paystack sends money to your bank/MoMo, record it here with the bank/MoMo reference. "Should arrive" is what we expected from customer payments; "Arrived" is what actually landed.</div>
          <div class="d-flex gap-2 flex-wrap mb-2">
            <button class="btn btn-sm btn-dark" id="st-new"><i class="bi bi-plus-lg"></i> Record money received</button>
            <a class="btn btn-sm btn-outline-dark" href="/api/admin/finance/reports/settlements.csv"><i class="bi bi-download"></i> CSV</a>
          </div>
          ${stRows.length ? Dash.table(["Reference", "Date", "Should arrive", "Arrived", "Difference", "# payments", "Status", ""], stRows)
            : App.empty("bi-bank", "No Paystack payouts recorded yet", "When Paystack sends money to your account, record it here so you can pay vendors and riders from it.")}</div></div>
        <div class="col-lg-5"><div class="chart-box"><h2 class="h6">What we owe &amp; who owes us</h2>
          <div class="small mb-2">KORA EATS earned: <strong>${App.money(ov.platform_commission_earned)}</strong>
            <span class="meta">(commission on sales ${App.money(c.vendor_commission || 0)} · delivery fees ${App.money(c.rider_commission || 0)} · discounts funded ${App.money(-(c.platform_discounts || 0))} · adjustments ${App.money(c.adjustments || 0)})</span></div>
          <div class="small mb-1"><strong>Commission vendors owe us</strong> — cash they collected on pickup orders that includes our cut:</div>
          ${debtVendor || debtRider ? `<div class="row g-2"><div class="col-6"><div class="table-wrap"><table class="table table-sm mb-0"><tbody>${debtVendor}</tbody></table></div></div>
            <div class="col-6"><div class="table-wrap"><table class="table table-sm mb-0"><tbody>${debtRider}</tbody></table></div></div></div>`
            : `<div class="meta mb-2">None.</div>`}
          <div class="small mb-1 mt-2"><strong>Cash riders collected on deliveries</strong> — they keep the cash; it's deducted from their wallet earnings automatically:</div>
          ${cashRows ? `<div class="table-wrap"><table class="table table-sm align-middle mb-2"><thead><tr><th>Rider</th><th class="text-end">Total collected</th><th class="text-end">Food money</th><th class="text-end">Delivery fees</th><th class="text-end">Rider keeps</th><th class="text-end">Owes you</th><th class="text-end">Still being deducted</th></tr></thead><tbody>${cashRows}</tbody></table></div>` : `<div class="meta mb-2">None.</div>`}
          <div class="small meta">No cash changes hands for deliveries — the debt clears itself as the rider's future online earnings come in. Cash is always kept separate from Paystack money.</div>
          <div class="small mt-2"><strong>Downloadable reports</strong> (verified records only):</div>
          <div class="d-flex gap-2 flex-wrap mt-1">
            ${[["summary", "Summary"], ["revenue", "Revenue"], ["earnings", "Earnings"], ["cod", "COD reconciliation"],
               ["debts", "Debts"], ["transactions", "Transactions"], ["settlements", "Settlements"],
               ["refunds", "Refunds"], ["withdrawals", "Payouts"]]
              .map(([k, l]) => `<span class="d-inline-flex align-items-center gap-1 border rounded px-2 py-1">
                <span class="small">${l}</span>
                <a class="small" href="/api/admin/finance/reports/${k}.csv?days=${days}">CSV</a>
                <a class="small" href="/api/admin/finance/reports/${k}.xlsx?days=${days}">XLSX</a></span>`).join("")}
          </div></div></div>
      </div>

      <div class="chart-box mt-3"><div class="d-flex align-items-center gap-2 flex-wrap mb-2">
        <h2 class="h6 mb-0">Every money movement</h2>
        <span class="ms-auto d-flex gap-1 flex-wrap">
          <button class="btn btn-sm ${!kind ? "btn-dark" : "btn-outline-dark"}" data-kind="">All</button>
          ${Object.entries(KIND_LABEL).map(([k, l]) => `<button class="btn btn-sm ${kind === k ? "btn-dark" : "btn-outline-dark"}" data-kind="${k}">${l}</button>`).join("")}
          ${[7, 30, 90].map((d) => `<button class="btn btn-sm ${d === days ? "btn-dark" : "btn-outline-dark"}" data-days="${d}">${d}d</button>`).join("")}
        </span></div>
        ${txnRows.length ? Dash.table(["When", "What happened", "Reference", "Order", "Who", "Done by", "Detail", "Amount", "Status"], txnRows)
          : App.empty("bi-journal-text", "No money movements yet", "Customer payments, Paystack payouts, payouts to vendors/riders, refunds and cash handed in will appear here.")}</div>

      <div class="chart-box mt-3"><h2 class="h6">Cash hand-ins recorded</h2>
        <p class="small meta mb-2">Old records only — riders no longer hand cash in; COD cash is now deducted from their earnings automatically.</p>
        ${remitRows.length ? Dash.table(["When", "Rider", "Amount", "Reference", "How", "Note"], remitRows)
          : App.empty("bi-cash", "No cash hand-ins recorded", "COD cash is recovered through wallet deductions now, so nothing needs to be recorded here.")}</div>`;

    el.querySelectorAll("[data-kind]").forEach((b) => b.addEventListener("click", () => { kind = b.dataset.kind; paint(); }));
    el.querySelectorAll("[data-days]").forEach((b) => b.addEventListener("click", () => { days = Number(b.dataset.days); paint(); }));
    el.querySelectorAll("[data-st-dispute]").forEach((b) => b.addEventListener("click", async () => {
      const vals = await Dash.formModal({ title: "Report a problem with this payout", submitLabel: "Flag it", fields: [
        { name: "note", label: "What looks wrong? (e.g. less money arrived than expected)", type: "textarea", required: true, maxlength: 300 }] });
      if (!vals) return;
      const r2 = await App.call(`/admin/finance/settlements/${b.dataset.stDispute}/status`, { method: "POST", body: { status: "DISPUTED", note: vals.note } });
      if (r2) { UI.toast("Payout flagged for checking."); paint(); }
    }));
    document.getElementById("st-new")?.addEventListener("click", async () => {
      const vals = await Dash.formModal({ title: "Record money Paystack sent you", submitLabel: "Record", fields: [
        { name: "reference", label: "Bank / MoMo reference", type: "text", required: true, maxlength: 60, hint: "The reference on the deposit in your bank or MoMo statement" },
        { name: "settlement_date", label: "Date the money arrived", type: "date", required: true },
        { name: "actual_amount", label: "Amount that arrived (GH₵)", type: "number", required: true, step: "0.01", min: 0 },
        { name: "fees", label: "Paystack fees for this batch (GH₵, optional)", type: "number", step: "0.01", min: 0 },
        { name: "notes", label: "Notes (optional)", type: "text", maxlength: 300 }] });
      if (!vals) return;
      const r2 = await App.call("/admin/finance/settlements", { method: "POST", body: {
        reference: vals.reference, settlement_date: vals.settlement_date, actual_amount: Number(vals.actual_amount),
        fees: Number(vals.fees || 0), notes: vals.notes || null } });
      if (r2) { UI.toast(r2.status === "SETTLED" ? "Recorded — the amount matches what we expected." : `Recorded (${r2.status.toLowerCase().replace(/_/g, " ")}) — check the difference shown.`); paint(); }
    });
    el.querySelectorAll("[data-cash]").forEach((tr) => tr.addEventListener("click", async (e) => {
      if (e.target.closest("button,a")) return;
      const d = await App.call(`/admin/finance/rider-cash/${tr.dataset.cash}`); if (!d) return;
      const t = d.totals || {};
      const wrap = document.createElement("div");
      wrap.innerHTML = `<div class="modal fade" tabindex="-1" aria-modal="true"><div class="modal-dialog modal-dialog-centered modal-dialog-scrollable modal-lg"><div class="modal-content">
        <div class="modal-header"><h2 class="modal-title h5">COD cash — ${App.esc(d.name)}</h2><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>
        <div class="modal-body">
          <div class="row g-2 small text-center mb-2">
            ${[["Total collected", t.collected], ["Food money", t.food], ["Delivery fees", t.delivery_fees], ["Vendor earnings", t.vendor_earnings],
               ["Rider earns (gross)", t.rider_gross], ["Platform cut", t.rider_commission], ["Rider keeps", t.rider_net],
               ["Owes you", t.to_remit], ["Still being deducted", t.outstanding]]
              .map(([l, v]) => `<div class="col"><div class="meta">${l}</div><div class="fw-semibold ${l === "Still being deducted" && v > 0 ? "text-danger" : ""}">${App.money(v)}</div></div>`).join("")}
          </div>
          <h3 class="h6">Cash orders</h3>
          ${d.orders.length ? `<div class="table-wrap"><table class="table table-sm"><thead><tr><th>Order</th><th>Status</th><th class="text-end">Collected</th><th class="text-end">Food</th><th class="text-end">Delivery fee</th><th class="text-end">Vendor earns</th><th class="text-end">Rider earns</th><th class="text-end">Platform cut</th><th class="text-end">Rider keeps</th><th class="text-end">Owes you</th></tr></thead>
            <tbody>${d.orders.map((o) => `<tr><td class="small">${App.esc(o.code)}</td><td class="small">${App.esc((o.status || "").toLowerCase().replace(/_/g, " "))}</td>
              <td class="text-end">${App.money(o.collected)}</td><td class="text-end">${App.money(o.food)}</td><td class="text-end">${App.money(o.delivery_fee)}</td>
              <td class="text-end">${App.money(o.vendor_earnings)}</td><td class="text-end">${App.money(o.rider_gross)}</td><td class="text-end">${App.money(o.rider_commission)}</td>
              <td class="text-end">${App.money(o.rider_net)}</td><td class="text-end fw-semibold">${App.money(o.to_remit)}</td></tr>`).join("")}</tbody></table></div>`
            : `<div class="meta mb-2">No completed cash orders.</div>`}
          <h3 class="h6 mt-3">Past cash hand-ins</h3>
          ${d.remittances.length ? `<div class="table-wrap"><table class="table table-sm"><thead><tr><th>When</th><th class="text-end">Amount</th><th>Reference</th><th>Note</th></tr></thead>
            <tbody>${d.remittances.map((r) => `<tr><td class="small">${App.fmtDate(r.created_at)}</td><td class="text-end">${App.money(r.amount)}</td>
              <td class="small text-break">${App.esc(r.reference)}</td><td class="small">${App.esc(r.note || "")}</td></tr>`).join("")}</tbody></table></div>`
            : `<div class="meta">None recorded.</div>`}
        </div></div></div></div>`;
      document.body.append(wrap);
      const modalEl = wrap.querySelector(".modal"); let modal;
      try { modal = new bootstrap.Modal(modalEl); } catch (_) { wrap.remove(); UI.toast("Couldn't open details — please reload.", "error"); return; }
      modalEl.addEventListener("hidden.bs.modal", () => wrap.remove());
      modal.show();
    }));
  };
  await paint();
} });

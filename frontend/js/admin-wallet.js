/* Admin: where the platform's money is - revenue, what vendors/riders are owed,
   cash held by riders, and a Paystack reconciliation. Withdrawal requests live in
   the dedicated "Withdrawal mgmt" tab. */
Dash.register("admin", { id: "wallets", label: "Money overview", icon: "bi-wallet2", async render(el) {
  let days = 30;
  const WD_LABEL = { PENDING_ADMIN_REVIEW: "Needs review", APPROVED: "Approved — send it", PROCESSING: "Sending", SUCCESS: "Paid out",
                     FAILED: "Failed", REVERSED: "Returned", REJECTED: "Declined", CANCELLED: "Cancelled", PENDING_APPROVAL: "Awaiting approval" };

  const paint = async () => {
    const ov = await App.call(`/admin/wallets/overview?days=${days}`);
    if (!ov) return;
    const r = ov.revenue, owed = ov.owed, recon = ov.reconciliation;
    const owedRows = Object.entries(owed).map(([k, o]) => `<tr><td class="text-capitalize">${k}</td><td>${o.accounts}</td><td>${App.money(o.available)}</td><td>${App.money(o.pending)}</td><td>${App.money(o.owed_to_platform)}</td></tr>`).join("");
    const revRows = [["Commission from vendors", r.vendor_commission], ["Cut from delivery fees", r.rider_deduction], ["Withdrawal fees", r.withdrawal_fees],
      ["Coupons we paid for", -Math.abs(r.coupons_funded_by_platform)], ["COD customers who didn't pay", -Math.abs(r.cash_refusal_losses)], ["Money taken back for refunds", -Math.abs(r.refund_clawbacks)],
      ["Manual corrections", r.adjustments]].map(([l, v]) => `<tr><td>${l}</td><td class="text-end ${v < 0 ? "text-danger" : ""}">${App.money(v)}</td></tr>`).join("");
    const cashRows = (ov.cash_with_riders.riders || []).map((c) => `<tr><td>${App.esc(c.name)}</td><td class="text-end">${App.money(c.cash_in_hand)}</td></tr>`).join("");
    const recentRows = (ov.recent_orders || []).map((o) => `<tr><td>${App.esc(o.code)}</td><td>#${o.order_id}</td><td class="text-end">${App.money(o.platform_net)}</td></tr>`);
    const wdCounts = Object.entries(ov.withdrawals).map(([k, v]) => `${v.count} ${WD_LABEL[k] || k.toLowerCase()} (${App.money(v.amount)})`).join(" &middot; ");

    el.innerHTML = `
      <div class="d-flex align-items-center gap-2 mb-3 flex-wrap">
        <span class="meta">Period:</span>
        ${[7, 30, 90].map((d) => `<button class="btn btn-sm ${d === days ? "btn-dark" : "btn-outline-dark"}" data-days="${d}">${d} days</button>`).join("")}
        <a class="btn btn-sm btn-outline-dark ms-auto" href="#withdrawals">Manage withdrawals &rarr;</a>
      </div>
      <div class="stat-grid">
        ${Dash.stat(App.money(r.net_revenue), `KORA EATS earnings (${days} days)`)}
        ${Dash.stat(App.money(owed.vendors?.available || 0), "Vendors can withdraw now")}
        ${Dash.stat(App.money(owed.riders?.available || 0), "Riders can withdraw now")}
        ${Dash.stat(App.money(ov.cash_with_riders.total), "Cash riders haven't handed in")}
        ${Dash.stat(App.money(recon.expected_paystack_balance), "Paystack money not yet counted")}
      </div>
      ${wdCounts ? `<p class="meta mb-0">Payout requests: ${wdCounts}</p>` : ""}
      <div class="row g-3">
        <div class="col-lg-6"><div class="chart-box"><h2 class="h6">Where our earnings came from (${days} days)</h2>
          <div class="table-wrap"><table class="table table-sm align-middle mb-0"><tbody>${revRows}<tr class="fw-bold"><td>Our earnings</td><td class="text-end">${App.money(r.net_revenue)}</td></tr></tbody></table></div></div></div>
        <div class="col-lg-6"><div class="chart-box"><h2 class="h6">Money vendors &amp; riders can take out</h2>
          <div class="table-wrap"><table class="table table-sm align-middle mb-0"><thead><tr><th>Who</th><th>Wallets</th><th>Can withdraw now</th><th>Still held</th><th>Owes us</th></tr></thead><tbody>${owedRows}</tbody></table></div></div></div>
      </div>
      <div class="chart-box mt-3"><h2 class="h6">Does the money add up?</h2>
        <p class="small mb-1">Recorded in wallets: <strong>${App.money(recon.ledger_balance)}</strong> &middot; Orders paid but not finished yet: <strong>${App.money(recon.paid_orders_in_progress)}</strong>${recon.debt_payments_received ? ` &middot; Customer debt payments in: <strong>${App.money(recon.debt_payments_received)}</strong>` : ""} &middot; Paystack should be holding: <strong>${App.money(recon.expected_paystack_balance)}</strong></p>
        <p class="meta mb-0">${App.esc(recon.note)}</p></div>
      ${cashRows ? `<div class="chart-box mt-3"><h2 class="h6">Cash riders collected but haven't handed in</h2>
        <div class="table-wrap"><table class="table table-sm align-middle mb-0"><thead><tr><th>Rider</th><th class="text-end">Cash in hand</th></tr></thead><tbody>${cashRows}</tbody></table></div></div>` : ""}
      <div class="chart-box mt-3"><h2 class="h6">Recent orders — our cut</h2>
        ${recentRows.length ? Dash.table(["Order", "ID", "Our earnings"], recentRows) : App.empty("bi-receipt", "No earnings yet", "")}</div>`;

    el.querySelectorAll("[data-days]").forEach((b) => b.addEventListener("click", () => { days = Number(b.dataset.days); paint(); }));
  };
  await paint();
} });

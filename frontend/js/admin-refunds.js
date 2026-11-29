/* Admin: the refund desk. Customers ask for money back on their orders; here an admin
   reviews each request, approves a full or partial amount, and either lets Paystack
   return it (online orders) or sends it by hand and records the reference (cash orders,
   or when Paystack can't complete it). */
Dash.register("admin", { id: "refunds", label: "Refunds", icon: "bi-arrow-counterclockwise", async render(el) {
  const STATUS_LABEL = { PENDING_ADMIN_REVIEW: "Needs review", APPROVED: "Approved", REJECTED: "Rejected", PROCESSING: "Processing",
                         NEEDS_ATTENTION: "Needs attention", SUCCESSFUL: "Paid", FAILED: "Failed", CANCELLED: "Cancelled" };
  const stClass = (s) => (s === "SUCCESSFUL" ? "" : s === "FAILED" || s === "REJECTED" ? "bad" : s === "PENDING_ADMIN_REVIEW" || s === "NEEDS_ATTENTION" ? "warn" : "");
  let status = "", reason = "", detail = null;

  const actionsFor = (r) => {
    const out = [];
    const btn = (label, cls, act, extra = "") => `<button class="btn btn-sm ${cls}" data-act="${act}" ${extra}>${label}</button>`;
    if (r.status === "PENDING_ADMIN_REVIEW") {
      out.push(btn("Approve", "btn-dark", "approve"), btn("Reject", "btn-outline-danger", "reject"));
    }
    if (r.route === "MANUAL" && ["PROCESSING", "NEEDS_ATTENTION", "APPROVED"].includes(r.status)) {
      out.push(btn("Mark paid", "btn-dark", "paid"), btn("Mark failed", "btn-outline-danger", "fail"));
    }
    if (r.route === "PAYSTACK" && ["PROCESSING", "NEEDS_ATTENTION", "FAILED", "APPROVED"].includes(r.status)) {
      out.push(btn("Pay by hand instead", "btn-outline-dark", "switch"), btn("Mark failed", "btn-outline-danger", "fail"));
    }
    return out.join(" ");
  };

  const paint = async () => {
    const [list, reasons] = await Promise.all([
      App.call("/admin/refunds", { params: { status: status || undefined, reason: reason || undefined, days: 30 } }),
      App.call("/refunds/reasons")]);
    if (!list) return;
    const d = detail ? await App.call(`/admin/refunds/${detail}`) : null;
    if (detail && !d) detail = null;

    const rows = (list || []).map((r) => `<tr class="${detail === r.id ? "table-active" : ""}">
      <td class="small text-break">${App.esc(r.reference)}</td><td class="small text-nowrap">${App.fmtDate(r.created_at)}</td>
      <td>${App.esc(r.customer_name || "")}<div class="meta small">${App.esc(r.order_code || "")}</div></td>
      <td class="small">${App.esc((r.reason_label || r.reason || "").toLowerCase())}</td>
      <td class="text-end">${App.money(r.approved_amount ?? r.requested_amount)}</td>
      <td class="small">${r.route ? App.esc(r.route.toLowerCase()) : '<span class="meta">—</span>'}</td>
      <td><span class="status-pill ${stClass(r.status)}">${STATUS_LABEL[r.status] || r.status}</span></td>
      <td class="text-nowrap"><button class="btn btn-sm btn-outline-dark" data-open="${r.id}">Review</button></td></tr>`);

    el.innerHTML = `
      <div class="d-flex gap-2 flex-wrap mb-3 align-items-center">
        <select class="form-select form-select-sm" style="max-width:220px" id="rf-status">
          <option value="">All statuses</option>${Object.entries(STATUS_LABEL).map(([k, l]) => `<option value="${k}" ${status === k ? "selected" : ""}>${l}</option>`).join("")}</select>
        <select class="form-select form-select-sm" style="max-width:220px" id="rf-reason">
          <option value="">All reasons</option>${(reasons || []).map((x) => `<option value="${x.id}" ${reason === x.id ? "selected" : ""}>${App.esc(x.label)}</option>`).join("")}</select>
        <a class="btn btn-sm btn-outline-dark ms-auto" href="/api/admin/finance/reports/refunds.csv"><i class="bi bi-download"></i> CSV</a>
      </div>
      ${d ? `<div class="chart-box mb-3" id="rf-detail"><h2 class="h6">Refund ${App.esc(d.reference)} — ${STATUS_LABEL[d.status] || d.status}</h2>
        <div class="row g-2 small">
          <div class="col-md-6"><div><span class="meta">Customer:</span> ${App.esc(d.customer_name)} ${d.customer_email ? `&lt;${App.esc(d.customer_email)}&gt;` : ""}${d.customer_phone ? ` · ${App.esc(d.customer_phone)}` : ""}</div>
            <div><span class="meta">Order:</span> ${App.esc(d.order_code || "—")} (${App.esc((d.order_status || "").toLowerCase().replace(/_/g, " "))}) · paid ${d.payment_mode === "COD" ? "cash on delivery" : App.money(d.payment_amount || 0) + " online"}</div>
            <div><span class="meta">Reason:</span> ${App.esc(d.reason_label)}${d.explanation ? ` — ${App.esc(d.explanation)}` : ""}</div></div>
          <div class="col-md-6"><div><span class="meta">Requested:</span> ${App.money(d.requested_amount)} · <span class="meta">Approved:</span> ${d.approved_amount != null ? App.money(d.approved_amount) : "—"}</div>
            <div><span class="meta">Already refunded on order:</span> ${App.money(d.already_refunded)} · <span class="meta">Still refundable:</span> ${App.money(d.refundable_remaining)}</div>
            ${d.funds_available != null ? `<div><span class="meta">Reconciled funds available:</span> <strong>${App.money(d.funds_available)}</strong>${(d.approved_amount ?? d.requested_amount) > d.funds_available
              ? ` <span class="text-danger">— a manual payout would be blocked until more money is reconciled</span>` : ""}</div>` : ""}
            ${d.route ? `<div><span class="meta">Route:</span> ${App.esc(d.route.toLowerCase())}${d.provider_refund_id ? ` · provider ref ${App.esc(d.provider_refund_id)}` : ""}${d.provider_status ? ` (${App.esc(d.provider_status)})` : ""}</div>` : ""}
            ${d.external_reference ? `<div><span class="meta">Sent ref:</span> ${App.esc(d.external_reference)}</div>` : ""}
            ${d.paystack_failure_reason ? `<div class="text-danger small">${App.esc(d.paystack_failure_reason)}</div>` : ""}
            ${d.admin_note ? `<div class="meta">Admin note: ${App.esc(d.admin_note)}</div>` : ""}
            ${d.evidence_name ? `<div><a href="/api/admin/refunds/${d.id}/evidence" target="_blank" rel="noopener">Customer evidence</a></div>` : ""}
            ${d.payout ? `<div class="meta">Refund to: ${App.esc(d.payout.provider_name || d.payout.provider_code || "")} ${App.esc(d.payout.account_number || "")} (${App.esc(d.payout.account_name || "")})</div>` : ""}</div>
        </div>
        <div class="d-flex gap-2 flex-wrap mt-2" id="rf-actions">${actionsFor(d)}</div></div>` : ""}
      <div class="chart-box"><h2 class="h6">Refund requests</h2>
        ${rows.length ? Dash.table(["Reference", "When", "Customer", "Reason", "Amount", "Route", "Status", ""], rows)
          : App.empty("bi-arrow-counterclockwise", "No refund requests", "Customer refund requests will appear here.")}</div>`;

    document.getElementById("rf-status")?.addEventListener("change", (e) => { status = e.target.value; paint(); });
    document.getElementById("rf-reason")?.addEventListener("change", (e) => { reason = e.target.value; paint(); });
    el.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => { detail = Number(b.dataset.open); paint(); }));
    const act = async (a, body) => { const r2 = await App.call(`/admin/refunds/${detail}/${a}`, { method: "POST", body: body || {} }); if (r2) { UI.toast("Done."); paint(); } };
    el.querySelectorAll("#rf-detail [data-act]").forEach((b) => b.addEventListener("click", async () => {
      const a = b.dataset.act, row = list.find((x) => x.id === detail) || (detail ? await App.call(`/admin/refunds/${detail}`) : null);
      if (a === "approve") {
        const vals = await Dash.formModal({ title: "Approve refund", submitLabel: "Approve", fields: [
          { name: "amount", label: `Amount to approve (GH₵, up to ${row ? row.requested_amount : ""}) — blank = full`, type: "number", step: "0.01", min: 0.01 }] });
        if (vals) act("approve", { amount: vals.amount ? Number(vals.amount) : null });
      } else if (a === "reject") {
        const vals = await Dash.formModal({ title: "Reject refund", submitLabel: "Reject", fields: [
          { name: "reason", label: "Reason (sent to the customer)", type: "textarea", required: true, maxlength: 300 }] });
        if (vals) act("reject", { reason: vals.reason });
      } else if (a === "paid") {
        const vals = await Dash.formModal({ title: "Confirm refund sent", submitLabel: "Confirm paid", fields: [
          { name: "external_reference", label: "Bank / MoMo transaction reference", type: "text", required: true, maxlength: 80 },
          { name: "proof_url", label: "Receipt link or note (optional)", type: "text", maxlength: 500 }] });
        if (vals) act("manual-paid", { external_reference: vals.external_reference, proof_url: vals.proof_url || null });
      } else if (a === "fail") {
        const vals = await Dash.formModal({ title: "Mark refund failed", submitLabel: "Mark failed", fields: [
          { name: "reason", label: "What happened?", type: "textarea", maxlength: 300 }] });
        if (vals) act("fail", { reason: vals.reason || "" });
      } else if (a === "switch") {
        const vals = await Dash.formModal({ title: "Pay this refund by hand", submitLabel: "Switch to manual", fields: [
          { name: "reason", label: "Why Paystack can't do it (kept on the record)", type: "textarea", required: true, maxlength: 300 }] });
        if (vals) act("switch-manual", { reason: vals.reason });
      }
    }));
  };
  await paint();
} });

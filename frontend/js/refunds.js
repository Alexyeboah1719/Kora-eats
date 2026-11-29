/* Customer refunds: ask for money back on an online-paid order, and track every request.
   Cash orders are never refunded (the money went straight to the restaurant/rider);
   undelivered COD orders become an account balance instead. */
const Refunds = (() => {
  const STATUS_LABEL = { PENDING_ADMIN_REVIEW: "Being reviewed", APPROVED: "Approved", REJECTED: "Declined",
                         PROCESSING: "Being sent", NEEDS_ATTENTION: "Being arranged", SUCCESSFUL: "Paid",
                         FAILED: "Failed", CANCELLED: "Cancelled" };
  const cls = (s) => (s === "SUCCESSFUL" ? "" : s === "FAILED" || s === "REJECTED" ? "bad" : s === "PENDING_ADMIN_REVIEW" || s === "NEEDS_ATTENTION" ? "warn" : "");
  const OPEN = ["PENDING_ADMIN_REVIEW", "APPROVED", "PROCESSING", "NEEDS_ATTENTION"];
  const label = (r) => STATUS_LABEL[r.status] || r.status;

  const card = (r) => `<div class="panel mb-2">
      <div class="d-flex justify-content-between flex-wrap gap-1"><div><strong>Order ${App.esc(r.order_id ? "#" + r.order_id : "")}</strong>
        <span class="meta"> · ${App.esc(r.reason_label || r.reason)}</span></div>
        <span class="status-pill ${cls(r.status)}">${label(r)}</span></div>
      <div class="meta mt-1">${App.fmtDate(r.created_at)} · ${App.money(r.approved_amount ?? r.requested_amount)}${r.route === "MANUAL" ? " · paid by hand" : ""}</div>
      ${r.admin_note ? `<div class="meta">${App.esc(r.admin_note)}</div>` : ""}
      ${r.status === "PENDING_ADMIN_REVIEW" ? `<button class="btn btn-sm btn-outline-danger mt-2" data-rf-cancel="${r.id}">Cancel request</button>` : ""}
    </div>`;

  async function listInto(el) {
    const rows = await App.call("/refunds"); if (!rows) return;
    el.innerHTML = rows.length ? rows.map(card).join("")
      : App.empty("bi-arrow-counterclockwise", "No refund requests", "If something goes wrong with an order, you can ask for a refund from the order page.");
    el.querySelectorAll("[data-rf-cancel]").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm("Cancel this refund request?")) return;
      const r = await App.call(`/refunds/${b.dataset.rfCancel}/cancel`, { method: "POST", body: {} });
      if (r) { UI.toast("Refund request cancelled."); listInto(el); }
    }));
  }

  /** Opens the refund-request form for an order (or shows the existing request's status). */
  async function openForOrder(order) {
    const existing = (await App.call("/refunds") || []).find((r) => r.order_id === order.id);
    if (existing && OPEN.includes(existing.status)) {
      UI.toast(`A refund request for this order is already ${label(existing).toLowerCase()}.`, "error");
      return;
    }
    if (order.payment_mode === "COD") {
      UI.toast("Cash orders can't be refunded — if your order never arrived it becomes an account balance instead. Contact support for anything else.", "error");
      return;
    }
    const reasons = await App.call("/refunds/reasons"); if (!reasons) return;
    const wrap = document.createElement("div");
    wrap.innerHTML = `<div class="modal fade" tabindex="-1" aria-modal="true"><div class="modal-dialog modal-dialog-centered modal-dialog-scrollable"><form class="modal-content" novalidate>
      <div class="modal-header"><h2 class="modal-title h5">Request a refund</h2><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div>
      <div class="modal-body">
        <p class="meta">Order ${App.esc(order.code)} · paid ${App.money(order.total)}. Our team reviews every request before money moves.</p>
        <div class="mb-3"><label class="form-label" for="rf-reason">What went wrong?</label>
          <select class="form-select" id="rf-reason" required>${reasons.map((x) => `<option value="${x.id}">${App.esc(x.label)}</option>`).join("")}</select></div>
        <div class="mb-3"><label class="form-label" for="rf-amount">Amount (GH₵, optional — blank = full refund)</label>
          <input class="form-control" id="rf-amount" type="number" min="0.01" step="0.01" placeholder="${Number(order.total).toFixed(2)}"></div>
        <div class="mb-3"><label class="form-label" for="rf-explain">Details (optional)</label>
          <textarea class="form-control" id="rf-explain" rows="3" maxlength="500" placeholder="Tell us what happened"></textarea></div>
        <div class="mb-3"><label class="form-label" for="rf-evidence">Photo or document (optional)</label>
          <input class="form-control" id="rf-evidence" type="file" accept="image/jpeg,image/png,image/webp,application/pdf"></div>
        <details class="mb-3"><summary class="meta">Alternative payout details (optional)</summary>
          <p class="meta mt-1">Only used if your original payment method can't be refunded automatically — refunds normally return to the payment method you used.</p>
          <div class="row g-2 mt-1">
            <div class="col-6"><select class="form-select" id="rf-momo">
              <option value="MTN">MTN Mobile Money</option><option value="VOD">Telecel Cash</option><option value="ATL">AirtelTigo Money</option></select></div>
            <div class="col-6"><input class="form-control" id="rf-accnum" maxlength="15" placeholder="MoMo number e.g. 024 123 4567" inputmode="tel"></div>
            <div class="col-12"><input class="form-control" id="rf-accname" maxlength="100" placeholder="Account holder name"></div>
          </div></details>
        <p class="meta">The refund goes back to the payment method you used.</p>
        <div class="alert alert-danger d-none" role="alert"></div></div>
      <div class="modal-footer"><button type="button" class="btn btn-light" data-bs-dismiss="modal">Cancel</button><button class="btn btn-dark" type="submit">Send request</button></div>
      </form></div></div>`;
    document.body.append(wrap);
    const el = wrap.querySelector(".modal");
    let modal;
    try { modal = new bootstrap.Modal(el); } catch (_) { wrap.remove(); UI.toast("Couldn't open the form — please reload.", "error"); return; }
    wrap.querySelector("form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const alert = wrap.querySelector(".alert"); alert.classList.add("d-none");
      const fd = new FormData();
      fd.append("order_id", String(order.id));
      fd.append("reason", wrap.querySelector("#rf-reason").value);
      const ex = wrap.querySelector("#rf-explain").value.trim(); if (ex) fd.append("explanation", ex);
      const amt = wrap.querySelector("#rf-amount").value.trim(); if (amt) fd.append("amount", amt);
      const f = wrap.querySelector("#rf-evidence").files[0]; if (f) fd.append("evidence", f);
      const accnum = wrap.querySelector("#rf-accnum").value.trim();
      if (accnum) {
        fd.append("payout_type", "MOBILE_MONEY");
        fd.append("provider_code", wrap.querySelector("#rf-momo").value);
        fd.append("account_number", accnum);
        fd.append("account_name", wrap.querySelector("#rf-accname").value.trim() || "Customer");
      }
      const r = await App.api("/refunds", { method: "POST", form: fd });
      if (!r.ok) { alert.textContent = App.errorMessage(r); return alert.classList.remove("d-none"); }
      modal.hide();
      UI.toast("Refund request sent — we'll review it shortly.");
    });
    el.addEventListener("hidden.bs.modal", () => wrap.remove());
    modal.show();
  }

  return { listInto, openForOrder, STATUS_LABEL };
})();

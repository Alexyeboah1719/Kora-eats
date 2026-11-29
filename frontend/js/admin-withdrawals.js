/* Admin: Withdrawal Management — every vendor and rider payout request in one place.
   Manual payouts only (Paystack Starter account): the admin sends the money by hand from
   the account Paystack settles into, attaches the receipt, records the external reference,
   and only then marks it paid. Nothing is "successful" on approval alone. */
Dash.register("admin", { id: "withdrawals", label: "Payout requests", icon: "bi-send", async render(el) {
  const STATUS_LABEL = { PENDING_ADMIN_REVIEW: "Waiting for you", PENDING_APPROVAL: "Waiting for approval", APPROVED: "Approved",
                         PROCESSING: "Sending", SUCCESS: "Paid", FAILED: "Failed", REVERSED: "Returned",
                         REJECTED: "Declined", CANCELLED: "Cancelled" };
  const stClass = (s) => (s === "SUCCESS" ? "" : s === "FAILED" || s === "REVERSED" || s === "REJECTED" ? "bad"
                        : s === "PENDING_ADMIN_REVIEW" || s === "PENDING_APPROVAL" ? "warn" : "");
  const f = { owner_type: "", status: "", date_from: "", date_to: "", min_amount: "", max_amount: "" };
  let detail = null, list = [];

  const ownerBadge = (t) => `<span class="badge ${t === "VENDOR" ? "text-bg-primary" : "text-bg-success"}">${t === "VENDOR" ? "Vendor" : "Rider"}</span>`;

  const actionsFor = (w) => {
    const out = [];
    const btn = (label, cls, act) => `<button class="btn btn-sm ${cls}" data-act="${act}">${label}</button>`;
    if (w.status === "PENDING_ADMIN_REVIEW" || w.status === "PENDING_APPROVAL")
      out.push(btn("Approve", "btn-dark", "approve"), btn("Reject", "btn-outline-danger", "reject"));
    if (w.status === "APPROVED")
      out.push(btn("Mark processing", "btn-outline-dark", "processing"), btn("It failed", "btn-outline-danger", "fail"));
    if (w.status === "PROCESSING")
      out.push(btn("Confirm paid", "btn-dark", "paid"), btn("It failed", "btn-outline-danger", "fail"));
    return out.join(" ");
  };

  const paint = async () => {
    const params = {};
    for (const k of ["owner_type", "status", "date_from", "date_to", "min_amount", "max_amount"])
      if (f[k]) params[k] = f[k];
    list = await App.call("/admin/wallets/withdrawals", { params }) || [];
    const d = detail ? await App.call(`/admin/wallets/withdrawals/${detail}`) : null;
    if (detail && !d) detail = null;

    const rows = list.map((w) => `<tr class="${detail === w.id ? "table-active" : ""} clickable" data-open="${w.id}">
      <td class="small text-break">${App.esc(w.reference)}</td>
      <td class="small">${App.esc(w.owner)}<div class="meta">${ownerBadge(w.owner_type)} ${App.esc(w.phone || "")}</div></td>
      <td class="text-end">${App.money(w.amount)}<div class="meta small">fee ${App.money(w.fee)} · gets ${App.money(w.you_receive)}</div></td>
      <td class="small text-break">${App.esc(w.payout_provider || "")} ${App.esc(w.payout_account_masked || "")}<div class="meta">${App.esc(w.payout_account_name || "")}</div></td>
      <td class="small text-nowrap">${App.fmtDate(w.requested_at)}</td>
      <td><span class="status-pill ${stClass(w.status)}">${STATUS_LABEL[w.status] || w.status}</span>
        ${w.external_reference ? `<div class="meta small">ref ${App.esc(w.external_reference)}</div>` : ""}</td>
      <td class="small text-end">${w.balance_before != null ? App.money(w.balance_before) : "—"}</td>
      <td class="small text-end">${App.money(w.owed_to_platform || 0)}${w.cash_in_hand ? ` +${App.money(w.cash_in_hand)} cash held` : ""}</td>
      <td>${actionsFor(w)}</td></tr>`);

    const dPanel = d ? `<div class="chart-box mb-3" id="wd-detail"><h2 class="h6">Payout ${App.esc(d.reference)}</h2>
      <div class="row g-2 small">
        <div class="col-md-6">
          <div><span class="meta">Who gets paid:</span> ${App.esc(d.owner)} ${ownerBadge(d.owner_type)} · ${App.esc(d.phone || "—")} ${d.email ? `&lt;${App.esc(d.email)}&gt;` : ""}</div>
          <div><span class="meta">Send money to:</span> ${App.esc(d.payout.provider_name || d.payout.provider_code)} — <strong>${App.esc(d.payout.account_number)}</strong> (${App.esc(d.payout.account_name)}) · ${d.payout.type === "MOBILE_MONEY" ? "Mobile Money" : "Bank"}</div>
          <div><span class="meta">They asked for:</span> ${App.money(d.amount)} (fee ${App.money(d.fee)}, they get ${App.money(d.you_receive)}) on ${App.fmtDate(d.requested_at)}</div>
          <div><span class="meta">Wallet balance before:</span> ${d.balance_before != null ? App.money(d.balance_before) : "—"} · <span class="meta">Owes us:</span> ${App.money(d.owed_to_platform)}${d.cash_in_hand ? ` · <span class="meta">Cash they collected:</span> ${App.money(d.cash_in_hand)}` : ""}</div>
          ${d.funds_available != null ? `<div><span class="meta">Money you've received that can cover this:</span> <strong>${App.money(d.funds_available)}</strong>${d.amount > d.funds_available
            ? ` <span class="text-danger">— not enough yet; record the Paystack payout or cash receipt first</span>` : ""}</div>` : ""}
          ${d.approved_by ? `<div class="meta">Approved by ${App.esc(d.approved_by)}</div>` : ""}
          ${d.paid_by ? `<div class="meta">Paid by ${App.esc(d.paid_by)}</div>` : ""}
        </div>
        <div class="col-md-6">
          ${d.external_reference ? `<div><span class="meta">External reference:</span> ${App.esc(d.external_reference)}</div>` : ""}
          ${d.proof_url ? `<div><span class="meta">Receipt:</span> ${d.proof_url.startsWith("upload:")
            ? `<a href="/api/admin/wallets/withdrawals/${d.id}/proof-file" target="_blank" rel="noopener">View uploaded receipt</a>`
            : App.esc(d.proof_url)}</div>` : ""}
          ${d.failure_reason ? `<div class="text-danger small">${App.esc(d.failure_reason)}</div>` : ""}
          ${d.admin_note ? `<div class="meta">Admin note: ${App.esc(d.admin_note)}</div>` : ""}
          ${["PROCESSING", "APPROVED"].includes(d.status) ? `<button class="btn btn-sm btn-outline-secondary mt-2" id="wd-proof">Attach receipt</button>` : ""}
        </div>
      </div>
      <div class="d-flex gap-2 flex-wrap mt-2">${actionsFor(d)}</div></div>` : "";

    el.innerHTML = `
      <div class="d-flex gap-2 flex-wrap mb-3 align-items-end">
        <div><label class="form-label small mb-1">Who</label>
          <select class="form-select form-select-sm" id="f-owner" style="width:130px">
            <option value="">All</option><option value="VENDOR" ${f.owner_type === "VENDOR" ? "selected" : ""}>Vendors</option>
            <option value="RIDER" ${f.owner_type === "RIDER" ? "selected" : ""}>Riders</option></select></div>
        <div><label class="form-label small mb-1">Status</label>
          <select class="form-select form-select-sm" id="f-status" style="width:170px">
            <option value="">All statuses</option>${Object.entries(STATUS_LABEL).map(([k, l]) => `<option value="${k}" ${f.status === k ? "selected" : ""}>${l}</option>`).join("")}</select></div>
        <div><label class="form-label small mb-1">From</label><input class="form-control form-control-sm" type="date" id="f-from" value="${f.date_from}" style="width:150px"></div>
        <div><label class="form-label small mb-1">To</label><input class="form-control form-control-sm" type="date" id="f-to" value="${f.date_to}" style="width:150px"></div>
        <div><label class="form-label small mb-1">Min GH₵</label><input class="form-control form-control-sm" type="number" id="f-min" value="${f.min_amount}" step="0.01" min="0" style="width:110px"></div>
        <div><label class="form-label small mb-1">Max GH₵</label><input class="form-control form-control-sm" type="number" id="f-max" value="${f.max_amount}" step="0.01" min="0" style="width:110px"></div>
        <button class="btn btn-sm btn-outline-dark" id="f-go">Filter</button>
      </div>
      ${dPanel}
      <div class="chart-box"><h2 class="h6">Payout requests</h2>
        ${rows.length ? Dash.table(["Reference", "Who", "Amount", "Send money to", "Requested", "Status", "Wallet balance", "Owes us / cash held", ""], rows)
          : App.empty("bi-send", "No payout requests", "When a vendor or rider asks to withdraw, it shows up here for you to approve and pay.")}</div>`;

    document.getElementById("f-go")?.addEventListener("click", () => {
      f.owner_type = document.getElementById("f-owner").value; f.status = document.getElementById("f-status").value;
      f.date_from = document.getElementById("f-from").value; f.date_to = document.getElementById("f-to").value;
      f.min_amount = document.getElementById("f-min").value; f.max_amount = document.getElementById("f-max").value;
      paint();
    });
    el.querySelectorAll("tr[data-open]").forEach((tr) => tr.addEventListener("click", (e) => {
      if (e.target.closest("[data-act],a,button")) return;
      detail = Number(tr.dataset.open); paint();
    }));

    const post = (path, body) => App.call(`/admin/wallets/withdrawals/${detail}/${path}`, { method: "POST", body: body || {} });
    const uploadProof = () => {
      const input = document.createElement("input"); input.type = "file"; input.accept = "image/*,application/pdf";
      input.onchange = async () => {
        if (!input.files[0]) return;
        const fd = new FormData(); fd.append("file", input.files[0]);
        const r = await App.api(`/admin/wallets/withdrawals/${detail}/proof`, { method: "POST", form: fd });
        if (r.ok) { UI.toast("Receipt attached."); paint(); } else UI.toast(App.errorMessage(r), "error");
      };
      input.click();
    };
    document.getElementById("wd-proof")?.addEventListener("click", uploadProof);

    el.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", async () => {
      const a = b.dataset.act;
      const tr = b.closest("tr[data-open]");
      if (tr) detail = Number(tr.dataset.open);            // actions can fire straight from a table row
      const w = list.find((x) => x.id === detail);
      if (a === "approve") {
        if (!(await Dash.confirmBox(`Approve ${App.money(w ? w.amount : 0)} to ${w ? w.owner : "?"}? You still have to send the money yourself and confirm it.`))) return;
        const r = await post("approve"); if (r) { UI.toast("Approved — send the money, then confirm it."); paint(); }
      } else if (a === "reject") {
        const vals = await Dash.formModal({ title: "Reject withdrawal", submitLabel: "Reject", fields: [
          { name: "reason", label: "Reason (shown to the owner; the money returns to their wallet)", type: "textarea", required: true, maxlength: 300 }] });
        if (vals) { const r = await post("reject", { reason: vals.reason }); if (r) { UI.toast("Rejected; funds returned."); paint(); } }
      } else if (a === "processing") {
        if (!(await Dash.confirmBox("Mark as sending? Only once you've actually submitted the MoMo / bank payout."))) return;
        const r = await post("processing"); if (r) { UI.toast("Marked as sending."); paint(); }
      } else if (a === "paid") {
        const vals = await Dash.formModal({ title: "Confirm money sent", submitLabel: "Confirm paid", fields: [
          { name: "external_reference", label: "Bank / MoMo transaction reference", type: "text", required: true, maxlength: 80 },
          { name: "proof_url", label: "Receipt link or note (optional)", type: "text", maxlength: 500 }] });
        if (!vals) return;
        const r = await post("paid", { external_reference: vals.external_reference, proof_url: vals.proof_url || null });
        if (r) { UI.toast("Withdrawal confirmed as paid."); paint(); }
      } else if (a === "fail") {
        const vals = await Dash.formModal({ title: "Payout failed", submitLabel: "Mark failed", fields: [
          { name: "reason", label: "What happened? (the money returns to their wallet)", type: "textarea", required: true, maxlength: 300 }] });
        if (vals) { const r = await post("fail", { reason: vals.reason }); if (r) { UI.toast("Marked failed; funds returned."); paint(); } }
      }
    }));
  };
  await paint();
} });

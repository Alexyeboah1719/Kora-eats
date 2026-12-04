Dash.register("admin", { id: "reports", label: "Reports & audit", icon: "bi-file-earmark-bar-graph", async render(el) {
  let q = "";
  async function load() {
    const audit = await App.call("/admin/audit", { params: { limit: 200, q } }); if (!audit) return;
    const ACCESS = { login: "Login successful", login_failed: "Failed login", login_google: "Google sign-in",
      register: "Account created", email_verified: "Email verified", password_reset: "Password reset",
      password_reset_requested: "Password reset requested" };
    const access = audit.filter((a) => ACCESS[a.action]);
    const who = (a) => a.user || a.detail || "";
    el.querySelector("#rows").innerHTML =
      `<h2 class="h6">Login &amp; registration activity</h2>` +
      (access.length ? Dash.table(["When", "Event", "User", "Device", "Location", "IP"], access.map((a) =>
        `<tr><td class="small text-nowrap">${App.fmtDate(a.at)}</td><td>${ACCESS[a.action]}</td><td>${App.esc(who(a))}</td><td class="small">${App.esc(a.device || "")}</td><td class="small">${App.esc(a.location || "")}</td><td class="small">${App.esc(a.ip || "")}</td></tr>`))
        : App.empty("bi-shield-check", "No login activity found")) +
      `<h2 class="h6 mt-4">Recent admin activity</h2>` +
      Dash.table(["When", "Action", "User", "Device / location", "IP", "Detail"], audit.map((a) =>
        `<tr><td class="small text-nowrap">${App.fmtDate(a.at)}</td><td>${App.esc(a.action)}</td><td>${App.esc(a.user || "")}</td><td class="small">${App.esc(a.device || "—")}<div class="meta">${App.esc(a.location || "")}</div></td><td class="small">${App.esc(a.ip || "")}</td><td class="small">${App.esc(a.detail || "")}</td></tr>`));
  }
  el.innerHTML = `<h2 class="h6">Download reports (CSV)</h2><div class="d-flex gap-2 flex-wrap mb-4">
      <a class="btn btn-outline-dark" href="/api/admin/reports/sales.csv"><i class="bi bi-download"></i> Sales</a><a class="btn btn-outline-dark" href="/api/admin/reports/payments.csv"><i class="bi bi-download"></i> Payments</a><a class="btn btn-outline-dark" href="/api/admin/reports/vendors.csv"><i class="bi bi-download"></i> Vendors</a></div>
    <div class="d-flex gap-2 flex-wrap mb-3"><input class="form-control w-auto" id="q" placeholder="Filter by user email" aria-label="Filter audit log by user"></div>
    <div id="rows"></div>`;
  el.querySelector("#q").addEventListener("input", (e) => { clearTimeout(el._t); el._t = setTimeout(() => { q = e.target.value.trim(); load(); }, 300); });
  load();
} });

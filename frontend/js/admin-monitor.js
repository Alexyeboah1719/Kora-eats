Dash.register("admin", { id: "monitoring", label: "Monitoring", icon: "bi-activity", async render(el) {
  let chart = null, offset = 0;
  const pill = (s) => `<span class="status-pill ${s >= 500 ? "bad" : s >= 400 ? "warn" : ""}">${s}</span>`;

  async function fetchq(path, params, quiet) {
    const r = await App.api(path, { params });
    if (!r.ok) { if (!quiet) UI.toast(App.errorMessage(r), "error"); return null; }
    return r.data;
  }

  async function loadLogs(quiet = false) {
    const q = el.querySelector("#q")?.value.trim() || "";
    const d = await fetchq("/admin/request-logs", { limit: 50, offset, q }, quiet);
    if (!d) return;
    el.querySelector("#log-rows").innerHTML = d.rows.length ? Dash.table(["When", "User", "Role", "Request", "Status", "ms", "IP"], d.rows.map((r) =>
      `<tr><td class="small text-nowrap">${App.fmtDate(r.at)}</td><td>${App.esc(r.user || "—")}</td><td class="small">${App.esc(r.role || "")}</td>
       <td class="small"><strong>${App.esc(r.method)}</strong> ${App.esc(r.path)}</td><td>${pill(r.status)}</td><td class="small">${r.ms}</td><td class="small">${App.esc(r.ip || "")}</td></tr>`))
      : App.empty("bi-activity", "No requests recorded yet");
    el.querySelector("#log-total").textContent = `${d.total.toLocaleString()} requests`;
  }

  async function load(quiet = false) {
    const d = await fetchq("/admin/performance", { hours: 24 }, quiet); if (!d) return;
    const t = d.totals, s = d.system || {};
    const card = (label, val, sub = "") => `<div class="col-6 col-md-4 col-xl-2"><div class="panel text-center py-3 mb-0"><div class="fs-4 fw-bold">${val}</div><div class="meta">${label}</div>${sub ? `<div class="meta">${sub}</div>` : ""}</div></div>`;
    el.querySelector("#stats").innerHTML =
      card("Requests (24h)", t.requests.toLocaleString()) +
      card("Avg response", t.avg_ms + " ms") +
      card("p95 response", t.p95_ms + " ms") +
      card("5xx errors", t.errors_5xx, t.requests ? ((t.errors_5xx / t.requests) * 100).toFixed(1) + "% of traffic" : "") +
      card("Slow (>2s)", t.slow_requests) +
      card("Anonymous", t.anonymous);

    const sys = s.cpu_percent !== undefined ?
      `<div class="row g-2 small">
        <div class="col-6 col-md-3"><span class="meta">CPU</span> <strong>${s.cpu_percent}%</strong></div>
        <div class="col-6 col-md-3"><span class="meta">Memory</span> <strong>${s.memory_percent}%</strong> <span class="meta">(${s.memory_used_mb}/${s.memory_total_mb} MB)</span></div>
        <div class="col-6 col-md-3"><span class="meta">Disk</span> <strong>${s.disk_percent}%</strong></div>
        <div class="col-6 col-md-3"><span class="meta">App memory</span> <strong>${s.app_rss_mb} MB</strong>${s.load_avg ? ` · load ${s.load_avg.join(" / ")}` : ""}</div></div>` :
      `<p class="meta mb-0">Host metrics unavailable (psutil not installed).</p>`;
    el.querySelector("#system").innerHTML = sys;

    el.querySelector("#top-paths").innerHTML = d.top_paths.length ? Dash.table(["Endpoint", "Calls", "Avg ms", "5xx"], d.top_paths.map((p) =>
      `<tr><td class="small"><strong>${App.esc(p.method)}</strong> ${App.esc(p.path)}</td><td>${p.count.toLocaleString()}</td><td class="small">${p.avg_ms}</td><td>${p.errors || ""}</td></tr>`)) : App.empty("bi-graph-up", "No traffic yet");
    el.querySelector("#top-users").innerHTML = d.top_users.length ? Dash.table(["User", "Calls", "5xx"], d.top_users.map((u) =>
      `<tr><td>${App.esc(u.email)}</td><td>${u.count.toLocaleString()}</td><td>${u.errors || ""}</td></tr>`)) : App.empty("bi-people", "No signed-in traffic yet");

    if (typeof Chart !== "undefined" && d.series.length) {
      if (chart) chart.destroy();
      const labels = d.series.map((x) => new Date(x.minute).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
      chart = new Chart(el.querySelector("#ch-req"), { type: "bar",
        data: { labels, datasets: [
          { label: "Requests", data: d.series.map((x) => x.count), backgroundColor: "#0F2E22", borderRadius: 3 },
          { label: "5xx errors", data: d.series.map((x) => x.errors), backgroundColor: "#c0392b", borderRadius: 3 }] },
        options: { maintainAspectRatio: false, plugins: { legend: { position: "bottom" } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } } });
    }
  }

  el.innerHTML = `<div class="d-flex justify-content-between align-items-center mb-3">
      <p class="meta mb-0">Live request tracking and app performance — refreshes itself every few seconds. Every API call is recorded with the user, endpoint, status and duration. <span id="live-dot" class="text-success">●</span> <span id="last-updated" class="meta"></span></p>
      <button class="btn btn-sm btn-outline-dark" id="refresh" type="button"><i class="bi bi-arrow-clockwise"></i> Refresh</button></div>
    <div class="row g-3 mb-3" id="stats"></div>
    <div class="row g-3 mb-3">
      <div class="col-lg-8"><div class="chart-box"><h2 class="h6">Requests per minute (last 60 min)</h2><div style="height:220px"><canvas id="ch-req" role="img" aria-label="Requests per minute"></canvas></div></div></div>
      <div class="col-lg-4"><div class="panel h-100"><h2 class="h6">System</h2><div id="system"></div></div></div>
    </div>
    <div class="row g-3 mb-3">
      <div class="col-lg-6"><h2 class="h6">Top endpoints (24h)</h2><div id="top-paths"></div></div>
      <div class="col-lg-6"><h2 class="h6">Top users (24h)</h2><div id="top-users"></div></div>
    </div>
    <h2 class="h6">Every request</h2>
    <div class="d-flex gap-2 flex-wrap mb-2 align-items-center">
      <input class="form-control w-auto" id="q" placeholder="Search user email or endpoint" aria-label="Search request logs">
      <span class="meta" id="log-total"></span></div>
    <div id="log-rows"></div>`;

  let timer = null, loading = false;
  const stamp = () => { const el2 = el.querySelector("#last-updated"); if (el2) el2.textContent = "updated " + new Date().toLocaleTimeString(); };
  const tick = async () => {
    if (loading || document.hidden) return;          // never poll a hidden tab; no overlapping requests
    loading = true;
    try { await load(true); await loadLogs(true); stamp(); }
    finally { loading = false; }
  };
  const reload = () => { offset = 0; load(); loadLogs(); stamp(); };
  el.querySelector("#refresh").addEventListener("click", reload);
  el.querySelector("#q").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => { offset = 0; loadLogs(); }, 300); });
  reload();
  const poll = setInterval(tick, 5000);              // live monitor: re-fetch stats, charts and logs by itself
  const onVisible = () => { if (!document.hidden) tick(); };
  document.addEventListener("visibilitychange", onVisible);
  this.teardown = () => { clearInterval(poll); document.removeEventListener("visibilitychange", onVisible); };
} });

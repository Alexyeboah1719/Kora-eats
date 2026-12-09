/* Admin: AI intelligence. Every number comes from /admin/ai/* — real aggregates and real model metrics only. */
Dash.register("admin", { id: "ai", label: "AI intelligence", icon: "bi-cpu", async render(el) {
  let tab = "overview", days = 30;
  const pct = (v) => (v === null || v === undefined ? '<span class="meta">no data</span>' : v + "%");
  const num = (v, d = 1) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
  const money = (v) => "GH₵" + num(v);
  const LABEL = { feed: "For you feed", afford: "What can I afford?", craving: "Craving", assistant: "Assistant", group: "Group AI" };
  const TABS = [["overview", "Overview"], ["models", "Models"], ["intelligence", "Customer intelligence"],
                ["predictions", "Predictions"], ["activity", "Activity"], ["chats", "Chats"]];

  el.innerHTML = `<div class="d-flex gap-2 flex-wrap mb-3">${TABS.map(([k, l]) =>
    `<button class="btn btn-sm" data-tab="${k}">${l}</button>`).join("")}</div><div id="ai-body"><p class="meta">Loading…</p></div>`;
  const body = () => el.querySelector("#ai-body");
  function paintTabs() {
    el.querySelectorAll("[data-tab]").forEach((b) => {
      b.className = "btn btn-sm " + (b.dataset.tab === tab ? "btn-dark" : "btn-outline-secondary");
    });
  }

  async function loadOverview() {
    const d = await App.call("/admin/ai/overview", { params: { days } }); if (!d) return;
    const c = d.customer_controls, f = d.forecast_coverage, p = d.dispatch;
    body().innerHTML = `<div class="d-flex gap-2 align-items-center mb-3"><label class="meta mb-0" for="ai-days">Period</label><select class="form-select form-select-sm w-auto" id="ai-days">${[7, 30, 90].map((n) => `<option value="${n}" ${n === days ? "selected" : ""}>Last ${n} days</option>`).join("")}</select></div>
      <div class="stat-grid">${Dash.stat(d.totals.impressions, "Recommendations shown")}${Dash.stat(d.totals.orders_from_recommendations, "Orders from recommendations")}${Dash.stat(d.totals.conversion_rate === null ? "-" : d.totals.conversion_rate + "%", "Conversion")}</div>
      <h2 class="h6 mt-3">By feature</h2>${Dash.table(["Feature", "Shown", "Clicked", "Added to cart", "Ordered", "Click rate", "Conversion"], d.surfaces.map((s) => `<tr><td>${LABEL[s.surface] || s.surface}</td><td>${s.impressions}</td><td>${s.clicks}</td><td>${s.add_to_cart}</td><td>${s.orders}</td><td>${pct(s.click_rate)}</td><td>${pct(s.conversion_rate)}</td></tr>`))}
      <div class="row g-3 mt-1"><div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Most recommended dishes</h2>${d.top_dishes.length ? `<ol class="small ps-3 mb-0">${d.top_dishes.map((t) => `<li><strong>${App.esc(t.dish)}</strong> <span class="meta">${App.esc(t.vendor)}: shown ${t.impressions}, ordered ${t.orders}</span></li>`).join("")}</ol>` : '<p class="meta mb-0">Nothing recorded yet.</p>'}</div></div>
        <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Customer controls in use</h2><ul class="small ps-3 mb-0"><li>${c.customers_with_a_food_profile} food profiles saved</li><li>${c.with_dietary_needs} with dietary needs, ${c.avoiding_allergens} avoiding allergens</li><li>${c.personalisation_switched_off} switched personalisation off</li><li>${c.who_forgot_their_history} erased their history</li></ul></div></div>
        <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Vendor forecast coverage</h2><p class="small mb-1">${f.approved_vendors} approved vendors</p><ul class="small ps-3 mb-0"><li>${f.high} solid &middot; ${f.medium} reasonable &middot; ${f.low} early estimate</li><li>${f.insufficient} don't have enough history yet</li></ul></div></div>
        <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Dispatch right now</h2><ul class="small ps-3 mb-0"><li>${p.orders_waiting_for_a_rider} order(s) waiting, ${p.urgent} urgent, average wait ${p.average_wait_minutes} min</li><li>${p.riders_online} of ${p.riders_approved} riders online (${p.riders_online_with_location} sharing location)</li></ul></div></div></div>
      <h2 class="h6 mt-3">Ranking weights</h2><p class="meta">How much each factor matters when KORA EATS ranks food. Change them under <strong>Settings</strong>.</p>
      <div class="d-flex flex-wrap gap-2">${Object.entries(d.ranking_weights).map(([k, v]) => `<span class="chip-mini">${k.replace(/_/g, " ")}: ${v}</span>`).join("")}</div><p class="meta mt-3">${App.esc(d.note)}</p>`;
    const sel = body().querySelector("#ai-days");
    if (sel) sel.onchange = () => { days = Number(sel.value); load(); };
  }

  const MSTATUS = { ACTIVE: "success", CHALLENGER: "warning", DRAFT: "secondary", RETIRED: "dark" };
  const RUNSTYLE = { SUCCEEDED: "success", FAILED: "danger", RUNNING: "primary", SKIPPED: "warning" };
  function metricCell(m, key) {
    const v = m && m.metrics ? m.metrics[key] : null;
    if (v === null || v === undefined) return "–";
    return key === "mae" ? num(v, 3) : num(v * 100, 1) + "%";
  }
  function fmtMetric(v, mk) {
    if (v === null || v === undefined) return "–";
    return mk === "mae" ? num(v, 3) : num(v * 100, 1) + "%";
  }
  function modelCard(mo) {
    const act = mo.active;
    const mk = mo.kind === "regressor" ? "mae" : "f1";
    return `<div class="panel mb-3"><div class="d-flex justify-content-between align-items-start flex-wrap gap-2">
        <div><h2 class="h6 mb-1">${App.esc(mo.name)}</h2><div class="meta">${mo.kind} model &middot; key <code>${mo.key}</code></div></div>
        <div class="d-flex gap-2 align-items-center">
          <span class="badge text-bg-${act ? "success" : "secondary"}">${act ? `v${act.version} active` : "no active model"}</span>
          <button class="btn btn-sm btn-outline-primary" data-train="${mo.key}">Train now</button>
          ${act ? `<button class="btn btn-sm btn-outline-secondary" data-rollback="${mo.key}">Rollback</button>` : ""}
        </div></div>
      ${act ? `<p class="small mt-2 mb-1"><strong>${mk === "mae" ? "MAE" : "F1"} (holdout):</strong> ${metricCell(act, mk)} &middot; ${act.sample_count} samples &middot; ${act.trained_at ? App.timeAgo(act.trained_at) : ""}${act.notes ? ` &middot; <span class="meta">${App.esc(act.notes)}</span>` : ""}</p>` : '<p class="meta mt-2 mb-1">No active model yet — a version activates automatically only when it beats the baseline and any active model on held-out data.</p>'}
      ${mo.versions.length ? Dash.table(["v", "Status", "Samples", mk.toUpperCase(), "vs baseline", "Trained", ""],
        mo.versions.map((v) => `<tr><td>v${v.version}</td><td><span class="badge text-bg-${MSTATUS[v.status] || "secondary"}">${v.status}</span></td><td>${v.sample_count}</td><td>${metricCell(v, mk)}</td><td>${v.metrics && v.metrics.beats_baseline ? "yes" : "no"}</td><td>${v.trained_at ? App.timeAgo(v.trained_at) : "–"}</td><td>${v.status !== "ACTIVE" && v.artifact_id ? `<button class="btn btn-sm btn-link p-0" data-activate="${mo.key}:${v.version}">activate</button>` : ""}</td></tr>`)) : '<p class="meta">Never trained.</p>'}
      ${mo.last_run ? `<p class="meta mb-0">Last run: <span class="badge text-bg-${RUNSTYLE[mo.last_run.status] || "secondary"}">${mo.last_run.status}</span> ${App.esc(mo.last_run.triggered_by)} &middot; ${mo.last_run.started_at ? App.timeAgo(mo.last_run.started_at) : ""}${mo.last_run.error ? ` &middot; ${App.esc(mo.last_run.error)}` : ""}</p>` : ""}</div>`;
  }

  async function loadModels() {
    const d = await App.call("/admin/ai/engine/overview"); if (!d) return;
    body().innerHTML = `<p class="meta mb-3">${App.esc(d.note)}</p>
      <div class="stat-grid">${Dash.stat(d.models.filter((m) => m.active).length, "Active models")}${Dash.stat(d.data.resolved_orders, "Resolved orders (training pool)")}${Dash.stat(d.recent_runs.filter((r) => r.status === "SUCCEEDED").length, "Successful runs (recent)")}</div>
      ${d.models.map(modelCard).join("")}
      <h2 class="h6 mt-3">Training history</h2>
      ${d.recent_runs.length ? Dash.table(["Model", "Status", "Trigger", "Metric", "Started", "Finished"],
        d.recent_runs.map((r) => { const spec = d.models.find((m) => m.key === r.model_key); const mk = spec && spec.kind === "regressor" ? "mae" : "f1";
          const mv = r.metrics ? r.metrics[mk] : null;
          const reason = r.metrics && r.metrics.reason;
          return `<tr><td>${App.esc(r.model_key)}</td><td><span class="badge text-bg-${RUNSTYLE[r.status] || "secondary"}">${r.status}</span></td><td>${App.esc(r.triggered_by)}</td><td>${reason ? App.esc(reason) : fmtMetric(mv, mk)}</td><td>${r.started_at ? App.timeAgo(r.started_at) : "–"}</td><td>${r.finished_at ? App.timeAgo(r.finished_at) : "running…"}</td></tr>`; }))
        : '<p class="meta">No training runs yet.</p>'}`;
  }

  async function loadIntelligence() {
    const d = await App.call("/admin/ai/intelligence", { params: { days: 90 } }); if (!d) return;
    const maxH = Math.max(...d.orders_by_hour.map((h) => h.orders), 1);
    body().innerHTML = `<div class="stat-grid">${Dash.stat(d.customers.active, "Active customers (" + d.days + "d)")}${Dash.stat(d.customers.repeat_rate === null ? "-" : d.customers.repeat_rate + "%", "Repeat order rate")}${Dash.stat(num(d.customers.avg_orders_per_customer), "Avg orders / customer")}${Dash.stat(money(d.customers.avg_spend_per_customer), "Avg spend / customer")}</div>
      <div class="row g-3 mt-1"><div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Top dishes (${d.days}d)</h2>${d.top_dishes.length ? Dash.table(["Dish", "Category", "Orders", "Revenue"], d.top_dishes.map((t) => `<tr><td>${App.esc(t.dish)}</td><td>${App.esc(t.category || "–")}</td><td>${t.orders}</td><td>${money(t.revenue)}</td></tr>`)) : '<p class="meta mb-0">No orders in this period.</p>'}</div></div>
      <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">When customers order</h2><div class="d-flex align-items-end gap-1" style="height:120px">${d.orders_by_hour.map((h) => `<div class="flex-fill rounded-top" title="${String(h.hour).padStart(2, "0")}:00 — ${h.orders} orders" style="height:${Math.max(4, (h.orders / maxH) * 100)}%;background:var(--gold);opacity:.85"></div>`).join("")}</div><div class="d-flex justify-content-between meta mt-1"><span>12am</span><span>6am</span><span>12pm</span><span>6pm</span><span>11pm</span></div></div></div>
      ${d.dietary_profile_sizes.length ? `<div class="col-12"><div class="panel"><h2 class="h6">Dietary needs on file</h2>${Dash.table(["Needs declared", "Customers"], d.dietary_profile_sizes.map((x) => `<tr><td>${x.needs}</td><td>${x.customers}</td></tr>`))}</div></div>` : ""}</div>`;
  }

  async function loadPredictions() {
    const d = await App.call("/admin/ai/predictions", { params: { days: 30 } }); if (!d) return;
    const o = d.order_outcomes, del = d.delivery_times, bp = d.busy_periods;
    const maxH = Math.max(...bp.hourly.map((h) => h.orders), 1);
    const risks = d.cancellation_model, fcst = d.demand_forecast;
    body().innerHTML = `<div class="row g-3">
      <div class="col-lg-4"><div class="panel h-100"><h2 class="h6">Order outcomes (${d.days}d, measured)</h2><ul class="small ps-3 mb-0"><li>${o.completed} completed</li><li>${o.failed_or_cancelled} failed/cancelled (${o.failure_rate === null ? "–" : o.failure_rate + "%"})</li></ul></div></div>
      <div class="col-lg-4"><div class="panel h-100"><h2 class="h6">Delivery times (${d.days}d, measured)</h2><ul class="small ps-3 mb-0"><li>${del.samples} completed deliveries</li><li>Average ${del.avg_minutes === null ? "–" : num(del.avg_minutes) + " min"}</li><li>90th percentile ${del.p90_minutes === null ? "–" : num(del.p90_minutes) + " min"}</li></ul></div></div>
      <div class="col-lg-4"><div class="panel h-100"><h2 class="h6">Busy periods (${d.days}d, measured)</h2><p class="small mb-1">Busiest hour: <strong>${bp.busiest_hour === null ? "–" : String(bp.busiest_hour).padStart(2, "0") + ":00"}</strong> (${bp.orders_that_hour} orders)</p><div class="d-flex align-items-end gap-1" style="height:80px">${bp.hourly.map((h) => `<div class="flex-fill rounded-top" title="${String(h.hour).padStart(2, "0")}:00 — ${h.orders}" style="height:${Math.max(4, (h.orders / maxH) * 100)}%;background:var(--gold);opacity:.7"></div>`).join("")}</div><p class="meta mt-2 mb-0">${App.esc(bp.note)}</p></div></div>
      <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Open orders at risk <span class="meta fw-normal">(ML model)</span></h2>
        ${risks.available ? (risks.orders.length ? Dash.table(["Order", "Status", "Total", "Risk"], risks.orders.map((r) => `<tr><td><code>${App.esc(r.code)}</code></td><td>${App.esc(r.status)}</td><td>${money(r.total)}</td><td>${Math.round(r.risk * 100)}%</td></tr>`)) + `<p class="meta mt-2 mb-0">${risks.open_orders} open orders scored.</p>` : '<p class="meta mb-0">No open orders to score.</p>')
        : '<p class="meta mb-0">No active cancellation model yet — train one under Models.</p>'}</div></div>
      <div class="col-lg-6"><div class="panel h-100"><h2 class="h6">Demand forecast <span class="meta fw-normal">(ML model)</span></h2>
        ${fcst.available ? (fcst.vendors.length ? Dash.table(["Vendor", "Next " + fcst.days + "d orders", "Daily breakdown"], fcst.vendors.slice(0, 10).map((v) => `<tr><td>${App.esc(v.name)}</td><td><strong>${num(v.total_predicted, 0)}</strong></td><td class="meta">${v.days.map((d2) => `${d2.date.slice(5)}: ${num(d2.predicted_orders)}`).join(" · ")}</td></tr>`)) : '<p class="meta mb-0">No vendors with enough history.</p>')
        : '<p class="meta mb-0">No active demand model yet — train one under Models.</p>'}</div></div>
      </div><p class="meta mt-3">Predictions come from scikit-learn models trained on your real order history; sections marked "measured" are plain aggregates. Models only go live after beating a naive baseline on held-out data.</p>`;
  }

  async function loadActivity() {
    const d = await App.call("/admin/ai/activity", { params: { limit: 30 } }); if (!d) return;
    const day = d.last_24h, week = d.last_7d;
    body().innerHTML = `<div class="stat-grid">${Dash.stat(day.total, "AI events (24h)")}${Dash.stat(day.recommendation_events.impression || 0, "Recommendations shown (24h)")}${Dash.stat(week.assistant_messages, "Assistant replies (7d)")}${Dash.stat(week.conversations_started, "AI conversations (7d)")}</div>
      <h2 class="h6 mt-3">Training runs</h2>
      ${d.training_runs.length ? Dash.table(["Model", "Status", "Trigger", "Started", "Finished", "Error"],
        d.training_runs.map((r) => `<tr><td>${App.esc(r.model_key)}</td><td><span class="badge text-bg-${RUNSTYLE[r.status] || "secondary"}">${r.status}</span></td><td>${App.esc(r.triggered_by)}</td><td>${r.started_at ? App.timeAgo(r.started_at) : "–"}</td><td>${r.finished_at ? App.timeAgo(r.finished_at) : "–"}</td><td class="meta">${r.error ? App.esc(r.error) : ""}</td></tr>`))
        : '<p class="meta">No training runs recorded yet.</p>'}
      <p class="meta mt-3">Recommendation decisions (impressions/clicks/orders) are the engine's logged outcomes — see Overview for the funnel. Assistant replies and conversations are counted from stored chat history.</p>`;
  }

  async function loadChats() {
    const [s, c, a] = await Promise.all([
      App.call("/admin/ai/chat/stats", { params: { days } }),
      App.call("/admin/ai/chat/conversations", { params: { days, limit: 50 } }),
      App.call("/admin/ai/chat/aliases", { params: { limit: 50 } })]);
    if (!s || !c || !a) return;
    const corr = s.corrections || {};
    const CSTATUS = { ACTIVE: "primary", MINIMISED: "warning", CLOSED: "secondary", EXPIRED: "dark" };
    body().innerHTML = `<div class="d-flex gap-2 align-items-center mb-3"><label class="meta mb-0" for="ai-days">Period</label><select class="form-select form-select-sm w-auto" id="ai-days">${[7, 30, 90].map((n) => `<option value="${n}" ${n === days ? "selected" : ""}>Last ${n} days</option>`).join("")}</select></div>
      <div class="stat-grid">${Dash.stat(s.conversations, "Conversations (" + s.days + "d)")}${Dash.stat(s.messages, "Messages (" + s.days + "d)")}${Dash.stat(corr.shown || 0, "Corrections shown")}${Dash.stat((corr.confirm_rate ?? "–") + (corr.confirm_rate != null ? "%" : ""), "Correction accept rate")}${Dash.stat(corr.learned_aliases || 0, "Learned aliases")}</div>
      <div class="row g-3 mt-1"><div class="col-lg-7"><div class="panel h-100"><h2 class="h6">Recent conversations</h2>
        ${c.conversations.length ? Dash.table(["Started", "Title", "Who", "Msgs", "Status", "Last active"],
          c.conversations.map((v) => `<tr data-conv="${v.id}" style="cursor:pointer"><td class="meta">${v.created_at ? App.timeAgo(v.created_at) : "–"}</td><td>${App.esc(v.title || "(untitled)")}</td><td>${App.esc(v.user)}</td><td>${v.messages}</td><td><span class="badge text-bg-${CSTATUS[v.status] || "secondary"}">${v.status}</span></td><td class="meta">${v.last_activity_at ? App.timeAgo(v.last_activity_at) : "–"}</td></tr>`))
          : '<p class="meta mb-0">No conversations in this period.</p>'}
        <div id="chat-detail" class="mt-3"></div></div></div>
      <div class="col-lg-5"><div class="panel h-100"><h2 class="h6">Learned corrections</h2>
        <p class="meta">When the assistant says "I read X as Y", the user's next reply decides: confirmed corrections become aliases the parser applies automatically; rejected ones are never guessed again.</p>
        ${a.aliases.length ? Dash.table(["Typed", "Read as", "Kind", "Shown", "✓", "✗", "Status"],
          a.aliases.map((r) => `<tr><td><code>${App.esc(r.typed)}</code></td><td>${App.esc(r.meant)}</td><td>${r.kind}</td><td>${r.shown}</td><td>${r.confirmations}</td><td>${r.rejections}</td><td>${r.active ? '<span class="badge text-bg-success">active</span>' : '<span class="badge text-bg-secondary">watching</span>'}</td></tr>`))
          : '<p class="meta mb-0">No corrections yet — they appear once the assistant guesses a misspelled word.</p>'}</div></div></div>`;
    const sel = body().querySelector("#ai-days");
    if (sel) sel.onchange = () => { days = Number(sel.value); load(); };
  }

  async function loadChatDetail(cid) {
    const box = el.querySelector("#chat-detail");
    if (!box) return;
    box.innerHTML = '<p class="meta">Loading conversation…</p>';
    const d = await App.call("/admin/ai/chat/conversations/" + cid);
    if (!d || !box.isConnected) return;
    const c = d.conversation;
    box.innerHTML = `<div class="panel" style="background:var(--cream,#faf7f2)"><h2 class="h6">${App.esc(c.title || "Conversation #" + c.id)} <span class="meta fw-normal">— ${App.esc(c.user)} &middot; ${c.messages} msgs</span></h2>
      <div style="max-height:420px;overflow-y:auto" class="d-flex flex-column gap-2">${d.messages.map((m) => `
        <div class="small p-2 rounded ${m.role === "user" ? "align-self-end" : "align-self-start"}" style="max-width:92%;background:${m.role === "user" ? "var(--gold,#d4af37)" : "#fff"};${m.role === "user" ? "color:#1a1a1a" : ""}">
          <div class="fw-semibold mb-1" style="font-size:.72rem;opacity:.7">${m.role === "user" ? "Customer" : "Assistant"} · ${m.at ? App.timeAgo(m.at) : ""}</div>
          <div style="white-space:pre-wrap">${App.esc(m.content)}</div>
          ${(m.filters || []).length ? `<div class="mt-1">${m.filters.map((f) => `<span class="status-pill me-1" style="font-size:.7rem">${App.esc(f)}</span>`).join("")}</div>` : ""}
        </div>`).join("")}</div></div>`;
  }

  async function load() {
    body().innerHTML = '<p class="meta">Loading…</p>';
    if (tab === "overview") await loadOverview();
    else if (tab === "models") await loadModels();
    else if (tab === "intelligence") await loadIntelligence();
    else if (tab === "predictions") await loadPredictions();
    else if (tab === "chats") await loadChats();
    else await loadActivity();
  }

  el.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-tab]");
    if (t) { tab = t.dataset.tab; paintTabs(); await load(); return; }
    const tr = e.target.closest("[data-train]");
    if (tr) { const r = await App.call("/admin/ai/engine/models/" + tr.dataset.train + "/train", { method: "POST" });
      if (r) { if (typeof UI !== "undefined" && UI.toast) UI.toast("Training started — refresh in a few seconds"); setTimeout(load, 4000); } return; }
    const rb = e.target.closest("[data-rollback]");
    if (rb) { const r = await App.call("/admin/ai/engine/models/" + rb.dataset.rollback + "/rollback", { method: "POST" }); if (r) load(); return; }
    const ac = e.target.closest("[data-activate]");
    if (ac) { const [key, ver] = ac.dataset.activate.split(":"); const r = await App.call(`/admin/ai/engine/models/${key}/versions/${ver}/activate`, { method: "POST" }); if (r) load(); return; }
    const cv = e.target.closest("[data-conv]");
    if (cv) { loadChatDetail(cv.dataset.conv); return; }
  });
  paintTabs();
  await load();
} });

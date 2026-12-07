(async () => {
  if (!(await App.mountShell({ requireLogin: true }))) return;
  const root = document.getElementById("page");
  const ICON = { order_created: "bi-receipt", payment_success: "bi-check-circle", payment_failed: "bi-x-circle", order_accepted: "bi-hand-thumbs-up", food_preparing: "bi-fire", food_ready: "bi-bag-check", rider_assigned: "bi-bicycle", order_picked_up: "bi-box-seam", out_for_delivery: "bi-truck", rider_nearby: "bi-geo-alt", rider_arrived: "bi-pin-map", order_delivered: "bi-emoji-smile", order_cancelled: "bi-slash-circle", order_refunded: "bi-arrow-counterclockwise", new_order: "bi-bell", delivery_available: "bi-bicycle", review_reminder: "bi-star", promotion: "bi-megaphone", vendor_approved: "bi-patch-check", rider_approved: "bi-patch-check" };
  const PREF_LABELS = { orders: "Order updates", delivery: "Delivery & rider updates", payments: "Payments, wallet & refunds",
    account: "Account & support", promotions: "Promotions & offers", recommendations: "Recommendations & reminders" };
  root.innerHTML = `<div class="d-flex justify-content-between align-items-center mb-3 flex-wrap gap-2">
      <h1 class="h4 mb-0">Notifications</h1>
      <span><button class="btn btn-sm btn-outline-dark" id="read-all">Mark all as read</button>
      <button class="btn btn-sm btn-outline-danger" id="clear-all">Clear all</button></span></div>
    <div id="push-card"></div><div class="panel mb-3" id="prefs-card"><h2 class="h6">What should I notify you about?</h2><div id="prefs" class="meta">Loading…</div>
      <div class="meta mt-2"><i class="bi bi-shield-lock"></i> Security alerts are always on.</div></div>
    <div id="list">${App.skeletons(3)}</div>`;

  async function renderPush() {
    const st = await Notifs.pushState(), el = document.getElementById("push-card");
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) && !window.matchMedia("(display-mode: standalone)").matches && navigator.standalone !== true;
    const msg = { off: ["Get alerts even when the app is closed", "Enable push notifications", "enable"], on: ["Push notifications are on for this device", "Turn off", "disable"],
      denied: ["Notifications are blocked in your browser settings.", null], unsupported: [ios ? "On iPhone, notifications only work in the installed app — add KORA EATS to your home screen first." : "This browser doesn't support push notifications.", null],
      unconfigured: ["Push notifications aren't set up on this server yet.", null] }[st];
    el.innerHTML = `<div class="panel mb-3 d-flex justify-content-between align-items-center flex-wrap gap-2"><span><i class="bi bi-bell"></i> ${msg[0]}</span>${msg[1] ? `<button class="btn btn-sm btn-dark" data-push="${msg[2]}">${msg[1]}</button>` : ""}</div>`;
  }

  async function renderPrefs() {
    const r = await App.api("/notifications/preferences");
    const box = document.getElementById("prefs");
    if (!r.ok) { box.textContent = "Couldn't load preferences."; return; }
    const p = r.data.preferences || {};
    box.innerHTML = Object.keys(PREF_LABELS).map((k) =>
      `<div class="form-check"><input class="form-check-input" type="checkbox" id="pref-${k}" ${p[k] !== false ? "checked" : ""}>
       <label class="form-check-label" for="pref-${k}">${PREF_LABELS[k]}</label></div>`).join("");
  }

  async function savePref(key, on) {
    await App.api("/notifications/preferences", { method: "PUT", body: { [key]: on } });
  }

  async function load() {
    const list = await App.call("/notifications"); if (!list) return;
    document.getElementById("list").innerHTML = list.length ? list.map((n) => `<div class="panel d-flex gap-3 mb-2" style="${n.is_read ? "" : "border-color:var(--gold);background:#fffaf0"}">
      <a class="d-flex gap-3 text-decoration-none text-reset flex-grow-1" href="${App.esc(n.url || "#")}" data-n="${n.id}">
        <i class="bi ${ICON[n.type] || "bi-bell"} fs-4" style="color:var(--ok)"></i>
        <div class="flex-grow-1"><strong>${App.esc(n.title)}</strong><div class="meta">${App.esc(n.body)}</div><div class="meta">${App.timeAgo(n.created_at)}</div></div></a>
      <button class="btn btn-sm btn-link text-danger align-self-start" data-del="${n.id}" title="Delete" aria-label="Delete notification"><i class="bi bi-trash"></i></button></div>`).join("")
      : App.empty("bi-bell", "You're all caught up", "Order updates and offers show up here.");
  }

  root.addEventListener("click", async (e) => {
    const p = e.target.closest("[data-push]"); if (p) { p.dataset.push === "enable" ? await Notifs.enablePush() : await Notifs.disablePush(); return renderPush(); }
    const del = e.target.closest("[data-del]");
    if (del) { await App.api(`/notifications/${del.dataset.del}`, { method: "DELETE" }); load(); Notifs.refreshBadge(); return; }
    if (e.target.id === "read-all") { await App.call("/notifications/read-all", { method: "POST" }); load(); Notifs.refreshBadge(); return; }
    if (e.target.id === "clear-all") {
      if (!confirm("Delete all notifications? This can't be undone.")) return;
      const r = await App.api("/notifications", { method: "DELETE" });
      if (r.ok) { load(); Notifs.refreshBadge(); }
      return;
    }
    const n = e.target.closest("[data-n]"); if (n) App.api(`/notifications/${n.dataset.n}/read`, { method: "POST" });
  });
  root.addEventListener("change", (e) => {
    const cb = e.target.closest("[id^='pref-']");
    if (cb) savePref(cb.id.slice(5), cb.checked);
  });
  renderPush(); renderPrefs(); load();
})();

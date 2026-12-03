/* Admin: view and edit the Terms & Conditions users must accept to register. */
Dash.register("admin", { id: "terms", label: "Terms & conditions", icon: "bi-file-earmark-text", async render(el) {
  const t = await App.call("/admin/legal/terms"); if (!t) return;
  el.innerHTML = `
    <div class="panel mb-3"><h2 class="h6">Current version — v${t.version}${t.updated_at ? ` &middot; last updated ${App.fmtDate(t.updated_at)}` : " &middot; built-in default"}</h2>
      <div class="border rounded p-3" style="max-height:340px;overflow-y:auto;white-space:pre-wrap;font-size:.9rem"><strong>${App.esc(t.title)}</strong>\n\n${App.esc(t.body)}</div></div>
    <form class="panel" id="tf" style="max-width:780px">
      <h2 class="h6">Edit terms &amp; conditions</h2>
      <p class="meta">This is what new users read and must accept when creating an account. Saving bumps the version — existing accounts keep the version they accepted.</p>
      <div class="mb-3"><label class="form-label" for="t-title">Title</label><input class="form-control" id="t-title" value="${App.esc(t.title)}" maxlength="160" required></div>
      <div class="mb-3"><label class="form-label" for="t-body">Terms text</label><textarea class="form-control font-monospace" id="t-body" rows="18" required>${App.esc(t.body)}</textarea>
        <div class="hint">Plain text — separate paragraphs with a blank line. 100–50,000 characters.</div></div>
      <button class="btn btn-dark">Save terms</button></form>`;
  el.querySelector("#tf").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await App.call("/admin/legal/terms", { method: "PUT", body: { title: el.querySelector("#t-title").value, body: el.querySelector("#t-body").value } });
    if (r) UI.toast(r.message || "Terms saved.");
  });
} });

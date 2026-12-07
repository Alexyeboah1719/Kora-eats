/* Floating food assistant. Answers come from the server, which only ever returns real menu data.
   Conversations are server-side: the backend owns the conversation ID, its status
   (ACTIVE/MINIMISED/CLOSED/EXPIRED) and the context that powers follow-up questions. */
const AIWidget = (() => {
  let panel = null, convId = null, busy = false, restored = false;
  const SUGGEST = ["I have GH₵40 and want something filling", "Spicy food near me", "Chicken and rice under GH₵50", "Something quick and cheap"];
  const WELCOME = "Hi! Tell me what you feel like eating. I can use your budget, spice level, distance and more.";
  const LS_GUEST = "kora_ai_guest";

  function guestToken() {
    let t = localStorage.getItem(LS_GUEST);
    if (!t) { t = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)); localStorage.setItem(LS_GUEST, t); }
    return t;
  }
  function convBody(extra = {}) { return { guest_token: guestToken(), ...extra }; }

  function build() {
    const fab = document.createElement("button");
    fab.className = "ai-fab"; fab.type = "button"; fab.setAttribute("aria-label", "Open food assistant");
    fab.innerHTML = '<i class="bi bi-stars"></i><span class="d-none d-sm-inline"> Ask AI</span>';
    fab.addEventListener("click", open);
    document.body.append(fab);

    panel = document.createElement("section");
    panel.className = "ai-panel d-none"; panel.setAttribute("role", "dialog"); panel.setAttribute("aria-label", "Food assistant");
    panel.innerHTML = `<header><strong><i class="bi bi-stars"></i> Food assistant</strong><span class="ai-head-btns">
        <button type="button" class="ai-head-btn" id="ai-min" title="Minimise — keep the conversation" aria-label="Minimise chat"><i class="bi bi-dash-lg"></i></button>
        <button type="button" class="ai-head-btn" id="ai-close" title="Close conversation" aria-label="Close conversation"><i class="bi bi-x-lg"></i></button></span></header>
      <div class="ai-msgs" id="ai-msgs" aria-live="polite"></div>
      <div class="ai-sugg" id="ai-sugg">${SUGGEST.map((s) => `<button type="button" class="pill-btn" data-s="${App.esc(s)}">${App.esc(s)}</button>`).join("")}</div>
      <form id="ai-form" class="ai-form"><input id="ai-input" maxlength="300" autocomplete="off" placeholder="What are you craving?" aria-label="Message the food assistant"><button class="btn-add" aria-label="Send"><i class="bi bi-send"></i></button></form>
      <div class="ai-note">Answers use live vendor menus. Prices and availability are real.</div>`;
    document.body.append(panel);
    App.wireCards(panel);
    panel.querySelector("#ai-min").addEventListener("click", minimise);
    panel.querySelector("#ai-close").addEventListener("click", closeConversation);
    panel.querySelector("#ai-sugg").addEventListener("click", (e) => { const b = e.target.closest("[data-s]"); if (b) send(b.dataset.s); });
    panel.querySelector("#ai-form").addEventListener("submit", (e) => { e.preventDefault(); const i = panel.querySelector("#ai-input"); const t = i.value.trim(); if (t) { i.value = ""; send(t); } });
  }

  function add(who, html) {
    const box = panel.querySelector("#ai-msgs");
    const d = document.createElement("div"); d.className = "ai-msg " + who; d.innerHTML = html; box.append(d); box.scrollTop = box.scrollHeight; return d;
  }
  function clearMsgs() { panel.querySelector("#ai-msgs").innerHTML = ""; }
  function welcome() { clearMsgs(); add("bot", App.esc(WELCOME)); }

  /* Restore the open conversation (page refresh / reopen). Guests restore via their token. */
  async function restore() {
    if (restored) return;
    restored = true;
    try {
      const r = await App.api("/ai/conversation?" + new URLSearchParams(convBody()));
      if (r.ok && r.data && r.data.conversation_id) {
        convId = r.data.conversation_id;
        const msgs = r.data.messages || [];
        if (msgs.length) {
          clearMsgs();
          for (const m of msgs.slice(-30)) {
            if (m.role === "user") add("me", App.esc(m.content));
            else {
              const chips = (m.filters || []).length ? `<div class="mb-2">${m.filters.map((f) => `<span class="status-pill me-1">${App.esc(f)}</span>`).join("")}</div>` : "";
              add("bot", chips + `<div>${App.esc(m.content)}</div>`);
            }
          }
          return;
        }
      }
    } catch (_) { /* offline or guest without stored conv — start fresh */ }
    welcome();
  }

  async function send(text) {
    if (busy) return; busy = true;
    panel.querySelector("#ai-sugg")?.remove();
    add("me", App.esc(text));
    const typing = add("bot", '<span class="spinner-border spinner-border-sm"></span> Looking at live menus...');
    const body = { message: text, conversation_id: convId, ...App.locParams(), ...convBody() };
    const r = await App.api("/ai/chat", { method: "POST", body });
    typing.remove();
    busy = false;
    if (!r.ok) {
      const msg = App.errorMessage(r);
      add("bot", App.esc(msg));
      if (r.data && r.data.detail && r.data.detail.code === "conversation_closed") resetChat();
      return;
    }
    convId = r.data.conversation_id || convId;
    const chips = (r.data.filters || []).length ? `<div class="mb-2">${r.data.filters.map((f) => `<span class="status-pill me-1">${App.esc(f)}</span>`).join("")}</div>` : "";
    const el = add("bot", chips + `<div>${App.esc(r.data.reply)}</div>` + (r.data.items && r.data.items.length ? `<div class="ai-items">${r.data.items.map((i) => App.itemCard(i)).join("")}</div>` : ""));
    el.scrollIntoView({ block: "nearest" });
  }

  /* Minimise: hide the window only — the conversation stays ACTIVE on the server. */
  function minimise() {
    panel.classList.add("d-none");
    if (convId) App.api("/ai/conversation/minimize", { method: "POST", body: convBody({ conversation_id: convId }) }).catch(() => {});
  }

  /* Close: confirm, tell the backend (status -> CLOSED), wipe local state, back to welcome. */
  async function closeConversation() {
    if (convId && !confirm("End this conversation? The chat history is kept, but you'll start fresh next time.")) return;
    if (convId) {
      try { await App.api("/ai/conversation/close", { method: "POST", body: convBody({ conversation_id: convId }) }); } catch (_) {}
    }
    resetChat();
    panel.classList.add("d-none");
  }

  function resetChat() { convId = null; restored = false; welcome(); }

  async function open() {
    if (!panel) build();
    panel.classList.remove("d-none");
    panel.querySelector("#ai-input").focus();
    await restore();
    if (convId) App.api("/ai/conversation/resume", { method: "POST", body: convBody({ conversation_id: convId }) }).catch(() => {});
  }
  function close() { minimise(); }   // the X in older builds / any other caller = minimise semantics
  document.addEventListener("DOMContentLoaded", () => { if (document.getElementById("page") && !panel) { build(); } });
  if (document.readyState !== "loading" && document.getElementById("page") && !panel) build();
  return { open, close };
})();

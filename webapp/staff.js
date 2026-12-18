/* GREEN HOUSE team screens, inside the same Mini App:
     owner / admin  order board (accept, reject, receipts, riders), sold-out dishes, shop open/closed, team
     kitchen        tickets to cook with a timer, and a big READY button
     rider          open delivery jobs (first tap wins) and my deliveries: call, map, picked up, delivered
   Uses the helpers app.js shares as window.GH. */
(() => {
  "use strict";
  const G = window.GH;
  const { $, esc, api, money, haptic, toast, clock, tg } = G;

  let role = null;
  let tab = "orders";        // managers: orders | menu | team
  let filter = "new";        // managers' order filter
  let B = null;              // the last board from the server
  let team = null;
  let invite = null;         // { role, link } just created
  let menuQuery = "";
  let timer = null;
  let lastSig = "";
  let lastNew = -1;
  let busy = false;

  const MANAGER = () => role === "owner" || role === "admin";
  const ROLE_LABEL = { owner: "Owner", admin: "Admin", kitchen: "Kitchen", rider: "Rider" };
  const FILTERS = [
    { id: "new", label: "New", st: ["new"] },
    { id: "cooking", label: "Cooking", st: ["accepted"] },
    { id: "ready", label: "Ready", st: ["ready"] },
    { id: "out", label: "On the way", st: ["out_for_delivery"] },
    { id: "done", label: "Done", st: ["delivered", "rejected"] },
  ];

  // ---------------- helpers ----------------
  function ago(t) {
    const m = Math.max(0, Math.round((B.now - t) / 60));
    return m < 1 ? "now" : m < 60 ? m + " min" : Math.floor(m / 60) + " h " + (m % 60) + " min";
  }
  function mapLink(address) {
    const m = /https:\/\/maps\.google\.com\/\?q=[-\d.,]+/.exec(address || "");
    return m ? m[0] : "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent((address || "") + ", Jimma");
  }
  function cleanAddress(a) { return (a || "").replace(/📍\s*https:\/\/maps\.google\.com\/\?q=[-\d.,]+/, "📍 Pinned location"); }
  function phoneLink(p, label) { return p ? '<a class="call" href="tel:' + esc(p.replace(/\s/g, "")) + '">' + (label || "📞 " + esc(p)) + "</a>" : ""; }
  function payLine(o) {
    if (o.payment === "cash") return '<span class="pay-tag cash">💵 Cash · collect ' + money(o.total) + "</span>";
    if ((o.payment || "").startsWith("transfer")) {
      const name = o.payment.split(":")[1] || "Transfer";
      return '<span class="pay-tag ' + (o.paid ? "ok" : "warn") + '">📱 ' + esc(name) + " · " + money(o.total) + (o.paid ? " ✓" : " · check receipt") + "</span>" +
        (o.has_receipt ? '<button class="mini" data-receipt="' + o.id + '">🧾 View receipt</button>' : "");
    }
    return '<span class="pay-tag ok">💳 Paid · ' + money(o.total) + "</span>";
  }
  function itemsHtml(o, big) {
    return '<div class="oc-items' + (big ? " big" : "") + '">' + o.lines.map((l) => "<div><b>" + l.qty + "×</b> " + esc(l.name) + "</div>").join("") + "</div>" +
      (o.notes ? '<div class="oc-notes">⚠ ' + esc(o.notes.toUpperCase()) + "</div>" : "");
  }
  function statusPill(o) {
    const map = { new: ["NEW", "new"], accepted: ["COOKING", "cook"], ready: ["READY", "ready"], out_for_delivery: ["ON THE WAY", "out"], delivered: [o.fulfillment === "pickup" ? "PICKED UP" : "DELIVERED", "done"], rejected: ["REJECTED", "rej"] };
    const [t, c] = map[o.status] || [o.status, ""];
    return '<span class="st st-' + c + '">' + t + "</span>";
  }
  function kind(o) { return o.fulfillment === "delivery" ? '<span class="kind">🛵 Delivery</span>' : '<span class="kind">🏃 Pickup</span>'; }
  function timerHtml(o) {
    if (!o.accepted || !o.eta) return "";
    const left = Math.round((o.accepted + o.eta * 60 - B.now) / 60);
    return '<span class="timer' + (left < 0 ? " late" : left <= 5 ? " soon" : "") + '">⏱ ' + (left < 0 ? -left + " min late" : left + " min left") + "</span>";
  }
  function confirmThen(msg, fn) {
    if (tg && tg.showConfirm && tg.isVersionAtLeast && tg.isVersionAtLeast("6.2")) tg.showConfirm(msg, (ok) => ok && fn());
    else if (window.confirm(msg)) fn();
  }

  // ---------------- server ----------------
  async function refresh(force) {
    if (busy && !force) return;
    try {
      B = await api("/api/staff/board", {});
    } catch (e) {
      $("#staff-body") && ($("#staff-body").innerHTML = '<div class="empty">' + esc(e.message) + "</div>");
      return;
    }
    const newCount = B.orders.filter((o) => o.status === "new").length;
    if (MANAGER() && lastNew >= 0 && newCount > lastNew) { haptic("ok"); toast("🔔 New order!"); }
    lastNew = newCount;
    const sig = JSON.stringify(B.orders) + B.shop_open + JSON.stringify(B.stats) + Math.floor(B.now / 60);
    if (force || sig !== lastSig) { lastSig = sig; paint(!force); }
  }
  async function act(id, action, extra) {
    busy = true;
    try {
      const r = await api("/api/staff/action", Object.assign({ id, action }, extra || {}));
      B = r.board; haptic("ok");
    } catch (e) {
      haptic("heavy"); toast(e.message);
      await refresh(true);
    } finally { busy = false; }
    lastSig = ""; paint();
  }

  // ---------------- frame ----------------
  function paint(fromPoll) {
    if (G._view !== "staff") return;
    const active = document.activeElement;
    if (fromPoll && active && (active.tagName === "SELECT" || (active.tagName === "INPUT" && active.closest("#staff-body")))) return; // don't yank it while someone types or picks
    const tabs = MANAGER() ? [["orders", "Orders"], ["menu", "Menu"], ["team", "Team"]] : [];
    $("#app").innerHTML =
      '<div class="top staff-top"><div class="brand"><img src="/assets/logo.png" alt="">STAFF</div><div class="top-r">' +
      '<span class="role-pill">' + esc(ROLE_LABEL[role] || role) + "</span>" +
      (B && MANAGER() ? '<button class="shop-switch' + (B.shop_open ? " on" : "") + '" data-shop="' + (B.shop_open ? 0 : 1) + '"><i></i>' + (B.shop_open ? "OPEN" : "CLOSED") + "</button>" : "") +
      '<button class="cart-pill" data-go="menu" title="Customer menu">🍔</button></div></div>' +
      (tabs.length ? '<div class="seg staff-tabs">' + tabs.map(([id, t]) => '<button data-tab="' + id + '" class="' + (tab === id ? "on" : "") + '">' + t + "</button>").join("") + "</div>" : "") +
      '<div id="staff-body">' + (B ? body() : '<div class="empty">Loading…</div>') + "</div>";
  }
  function body() {
    if (role === "kitchen") return kitchen();
    if (role === "rider") return rider();
    if (tab === "menu") return menuTab();
    if (tab === "team") return teamTab();
    return board();
  }

  // ---------------- managers: board ----------------
  function board() {
    const s = B.stats || {};
    const counts = Object.fromEntries(FILTERS.map((f) => [f.id, B.orders.filter((o) => f.st.includes(o.status)).length]));
    const f = FILTERS.find((x) => x.id === filter) || FILTERS[0];
    const list = B.orders.filter((o) => f.st.includes(o.status));
    if (f.id !== "done") list.sort((a, b) => a.created - b.created);
    return '<div class="stats"><div><small>ORDERS</small><b>' + (s.orders || 0) + "</b></div><div><small>SALES</small><b>" + money(s.sales || 0) +
      "</b></div><div><small>TO COLLECT</small><b>" + money(s.cash_open || 0) + "</b></div></div>" +
      (B.shop_open ? "" : '<div class="closed">😴 The shop is CLOSED: customers can\'t order. Tap CLOSED above to open.</div>') +
      '<nav class="chips staff-chips">' + FILTERS.map((x) => '<button class="chip' + (x.id === filter ? " on" : "") + '" data-filter="' + x.id + '">' + x.label +
        (counts[x.id] ? '<b class="cnt' + (x.id === "new" ? " hot" : "") + '">' + counts[x.id] + "</b>" : "") + "</button>").join("") + "</nav>" +
      (list.length ? list.map(managerCard).join("") : '<div class="empty">' + (f.id === "new" ? "No new orders. New ones pop up here (and in your Telegram chat)." : "Nothing here right now.") + "</div>") +
      '<div style="height:40px"></div>';
  }
  function riderPicker(o) {
    if (o.fulfillment !== "delivery" || !["new", "accepted", "ready"].includes(o.status)) {
      return o.rider_name ? '<div class="oc-rider">🛵 ' + esc(o.rider_name) + "</div>" : "";
    }
    if (!B.riders || !B.riders.length) return '<div class="oc-rider muted">🛵 No riders yet: invite one in Team</div>';
    return '<label class="oc-rider pick">🛵 <select data-assign="' + o.id + '"><option value="">' + (o.rider_id ? "— remove rider —" : "Choose a rider…") + "</option>" +
      B.riders.map((r) => '<option value="' + r.id + '"' + (r.id === o.rider_id ? " selected" : "") + ">" + esc(r.name) + (r.busy ? " · " + r.busy + " active" : " · free") + "</option>").join("") +
      "</select></label>";
  }
  function managerCard(o) {
    let actions = "";
    if (o.status === "new") {
      const times = G.menu().restaurant.prep_times || [15, 25, 40];
      actions = '<div class="oc-eta"><small>ACCEPT · READY IN</small><div class="eta-row">' + times.map((m) => '<button class="eta" data-act="accept" data-id="' + o.id + '" data-eta="' + m + '">' + m + "<small>min</small></button>").join("") +
        '</div></div><button class="ghost danger" data-act="reject" data-id="' + o.id + '">Reject</button>';
    } else if (o.status === "accepted") {
      actions = '<button class="btn block sm" data-act="ready" data-id="' + o.id + '">MARK READY <i>✓</i></button>';
    } else if (o.status === "ready") {
      actions = o.fulfillment === "delivery" ? '<button class="btn block sm" data-act="out" data-id="' + o.id + '">OUT FOR DELIVERY <i>→</i></button>' :
        '<button class="btn block sm" data-act="done" data-id="' + o.id + '">PICKED UP <i>✓</i></button>';
    } else if (o.status === "out_for_delivery") {
      actions = '<button class="btn block sm" data-act="done" data-id="' + o.id + '">DELIVERED <i>✓</i></button>';
    }
    return '<div class="oc">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + kind(o) + '<span class="ago">' + ago(o.created) + "</span></div>" +
      itemsHtml(o) +
      '<div class="oc-meta"><div>👤 ' + esc(o.customer || "Customer") + " " + phoneLink(o.phone) + "</div>" +
      (o.fulfillment === "delivery" ? '<div>📍 ' + esc(cleanAddress(o.address)) + ' <a class="mini" href="' + esc(mapLink(o.address)) + '" data-open>Map</a></div>' : "") +
      "<div>" + payLine(o) + "</div>" + (o.status === "accepted" ? "<div>" + timerHtml(o) + "</div>" : "") + "</div>" +
      riderPicker(o) +
      (actions ? '<div class="oc-act">' + actions + "</div>" : "") +
      (o.rating ? '<div class="oc-meta">' + "⭐".repeat(o.rating) + "</div>" : "") +
      "</div>";
  }

  // ---------------- kitchen ----------------
  function kitchen() {
    const cooking = B.orders.filter((o) => o.status === "accepted").sort((a, b) => (a.accepted + a.eta * 60) - (b.accepted + b.eta * 60));
    const done = B.orders.filter((o) => o.status !== "accepted");
    return '<div class="stats"><div><small>TO COOK</small><b>' + cooking.length + "</b></div><div><small>READY · LAST HOUR</small><b>" + done.length + "</b></div></div>" +
      (cooking.length ? cooking.map((o) => '<div class="oc ticket">' +
        '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + kind(o) + timerHtml(o) + "</div>" + itemsHtml(o, true) +
        '<div class="oc-act"><button class="btn block" data-act="ready" data-id="' + o.id + '">READY <i>✓</i></button></div></div>').join("") :
        '<div class="empty big-empty"><span class="em">🍳</span>Nothing to cook right now.<br><small>Accepted orders appear here, and you get a message.</small></div>') +
      (done.length ? '<div class="sub-h">DONE</div>' + done.map((o) => '<div class="oc faded"><div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + kind(o) + "</div>" +
        '<div class="oc-items">' + o.lines.map((l) => l.qty + "× " + esc(l.name)).join(", ") + "</div></div>").join("") : "") + '<div style="height:40px"></div>';
  }

  // ---------------- rider ----------------
  function rider() {
    const mine = B.orders.filter((o) => o.rider_id && o.status !== "delivered");  // the server only sends me mine
    const open = B.orders.filter((o) => !o.rider_id);
    const doneToday = B.stats || {};
    return '<div class="stats"><div><small>DELIVERED TODAY</small><b>' + (doneToday.delivered || 0) + "</b></div><div><small>CASH COLLECTED</small><b>" + money(doneToday.cash || 0) + "</b></div></div>" +
      (B.phone ? "" : '<div class="card"><h3>Your phone number</h3><p class="hint" style="margin:0 0 8px">Customers see it when you\'re on the way.</p><input class="field" id="my-phone" inputmode="tel" placeholder="09…"><button class="btn block sm" style="margin-top:10px" data-savephone>SAVE <i>✓</i></button></div>') +
      '<div class="sub-h">MY DELIVERIES</div>' +
      (mine.length ? mine.map((o) => riderCard(o, true)).join("") : '<div class="empty">No deliveries yet. Take one below.</div>') +
      '<div class="sub-h">OPEN JOBS</div>' +
      (open.length ? open.map((o) => riderCard(o, false)).join("") : '<div class="empty">No open jobs. You\'ll get a message when there is one.</div>') + '<div style="height:40px"></div>';
  }
  function riderCard(o, mine) {
    let action = "";
    if (!mine) action = '<button class="btn block sm" data-act="take" data-id="' + o.id + '">TAKE THIS JOB <i>→</i></button>';
    else if (o.status === "accepted") action = '<button class="btn block sm" disabled>COOKING · ' + (o.accepted && o.eta ? "READY ~" + clock(o.accepted + o.eta * 60) : "WAIT") + "</button>";
    else if (o.status === "ready") action = '<button class="btn block sm" data-act="out" data-id="' + o.id + '">PICKED UP · GO <i>→</i></button>';
    else if (o.status === "out_for_delivery") action = '<button class="btn block sm" data-act="done" data-id="' + o.id + '" data-confirm="Delivered ' + esc(o.code) + '?' + (o.payment === "cash" ? " Collected " + money(o.total) + " cash?" : "") + '">DELIVERED <i>✓</i></button>';
    return '<div class="oc rider-job' + (mine ? " mine" : "") + '">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + '<span class="ago">' + ago(o.created) + "</span></div>" +
      '<div class="addr-big">📍 ' + esc(cleanAddress(o.address)) + "</div>" +
      '<div class="rj-btns"><a class="mini" href="' + esc(mapLink(o.address)) + '" data-open>🗺 Map</a>' + phoneLink(o.phone, "📞 Call " + esc((o.customer || "customer").split(" ")[0])) + "</div>" +
      '<div class="oc-meta"><div>' + (o.payment === "cash" ? '<span class="pay-tag cash">💵 Collect ' + money(o.total) + "</span>" : '<span class="pay-tag ok">Paid ✓ nothing to collect</span>') + "</div></div>" +
      '<div class="oc-items small">' + o.lines.map((l) => l.qty + "× " + esc(l.name)).join(", ") + "</div>" +
      (o.notes ? '<div class="oc-notes">⚠ ' + esc(o.notes.toUpperCase()) + "</div>" : "") +
      '<div class="oc-act">' + action + "</div></div>";
  }

  // ---------------- managers: menu (sold out, open/closed) ----------------
  function menuTab() {
    const M = G.menu();
    const out = new Set(B.sold_out || []);
    const q = menuQuery.trim().toLowerCase();
    return '<div class="card"><div class="row-between"><div><b>Taking orders</b><div class="hint">' + (B.shop_open ? "Customers can order now." : "Closed: customers can look but not order.") + '</div></div>' +
      '<button class="toggle' + (B.shop_open ? " on" : "") + '" data-shop="' + (B.shop_open ? 0 : 1) + '"><i></i></button></div></div>' +
      '<label class="search">🔎<input id="menu-q" placeholder="Find a dish…" value="' + esc(menuQuery) + '" autocomplete="off"></label>' +
      '<div class="hint" style="margin:10px 18px 0">Switch off what ran out today. It comes back on when you switch it on.</div>' +
      M.categories.map((c) => {
        const its = M.items.filter((i) => i.category === c.id && (!q || i.name.toLowerCase().includes(q)));
        if (!its.length) return "";
        return '<div class="sub-h">' + esc(c.emoji) + " " + esc(c.name.toUpperCase()) + "</div><div class=\"card list\">" + its.map((i) =>
          '<div class="li"><span class="' + (out.has(i.id) ? "struck" : "") + '">' + esc(i.name) + "</span>" +
          '<button class="toggle' + (out.has(i.id) ? "" : " on") + '" data-soldout="' + esc(i.id) + '" data-val="' + (out.has(i.id) ? 0 : 1) + '"><i></i></button></div>').join("") + "</div>";
      }).join("") + '<div style="height:40px"></div>';
  }

  // ---------------- managers: team ----------------
  function teamTab() {
    if (!team) { loadTeam(); return '<div class="empty">Loading…</div>'; }
    const labels = { admin: "🧾 Admin / cashier", kitchen: "🍳 Kitchen", rider: "🛵 Rider" };
    return '<div class="card"><h3>Invite someone</h3><p class="hint" style="margin:0 0 10px">Each link works once, for one person, for 7 days. They open it, tap Start, and they\'re in.</p>' +
      '<div class="inv-row">' + team.can_invite.map((r) => '<button class="chip" data-invite="' + r + '">+ ' + labels[r] + "</button>").join("") + "</div>" +
      (invite ? '<div class="inv-link"><small>' + esc(labels[invite.role]) + ' invite</small><code>' + esc(invite.link) + '</code><div class="rj-btns"><button class="mini" data-share="' + esc(invite.link) +
        '">📤 Send in Telegram</button><button class="mini" data-copy="' + esc(invite.link) + '">⧉ Copy</button></div></div>' : "") + "</div>" +
      '<div class="sub-h">THE TEAM · ' + team.members.length + "</div>" +
      '<div class="card list">' + team.members.map((m) => '<div class="li"><span><b>' + esc(m.name || "Owner") + "</b>" + (m.username ? ' <small class="muted">@' + esc(m.username) + "</small>" : "") +
        "<br><small class=\"muted\">" + esc(ROLE_LABEL[m.role] || m.role) + (m.phone ? " · " + esc(m.phone) : "") + "</small></span>" +
        (m.fixed || (m.role === "admin" && role !== "owner") ? "" : '<button class="mini danger" data-remove="' + m.id + '" data-name="' + esc(m.name) + '">Remove</button>') + "</div>").join("") + "</div>" +
      '<p class="hint" style="margin:14px 18px">Owners are set once in the hosting settings (OWNER_IDS). Anyone can send /myid to the bot to see their number.</p><div style="height:40px"></div>';
  }
  async function loadTeam() {
    try { team = await api("/api/staff/team", {}); } catch (e) { toast(e.message); team = { members: [], can_invite: [] }; }
    lastSig = ""; paint();
  }

  // ---------------- clicks ----------------
  document.addEventListener("click", async (e) => {
    if (G._view !== "staff") return;
    const t = e.target.closest("button, a");
    if (!t) return;
    const d = t.dataset;
    if (t.hasAttribute("data-open")) { e.preventDefault(); if (tg && tg.openLink) tg.openLink(t.href); else window.open(t.href); return; }
    if (d.tab) { tab = d.tab; invite = null; if (tab === "team") team = null; lastSig = ""; paint(); window.scrollTo(0, 0); G.syncBack(); return; }
    if (d.filter) { filter = d.filter; lastSig = ""; paint(); haptic("light"); return; }
    if (d.act) {
      const go = () => act(Number(d.id), d.act, d.eta ? { eta: Number(d.eta) } : null);
      if (d.act === "reject") return confirmThen("Reject this order? The customer will be told.", go);
      if (d.confirm) return confirmThen(d.confirm, go);
      t.disabled = true;
      return go();
    }
    if (d.shop !== undefined) {
      const open = d.shop === "1";
      const fn = async () => { try { await api("/api/staff/menu", { open }); toast(open ? "Open for orders ✅" : "Closed for orders"); } catch (err) { toast(err.message); } refresh(true); };
      return open ? fn() : confirmThen("Close the shop? Customers won't be able to order.", fn);
    }
    if (d.soldout) {
      try { const r = await api("/api/staff/menu", { item: d.soldout, sold_out: d.val === "0" ? false : true }); B.sold_out = r.sold_out; haptic("light"); } catch (err) { toast(err.message); }
      G.refreshMenu().catch(() => {});
      lastSig = ""; paint(); return;
    }
    if (d.invite) {
      try { invite = await api("/api/staff/invite", { role: d.invite }); haptic("ok"); } catch (err) { toast(err.message); }
      lastSig = ""; paint(); return;
    }
    if (d.share) {
      const url = "https://t.me/share/url?url=" + encodeURIComponent(d.share) + "&text=" + encodeURIComponent("Join the GREEN HOUSE team 💚 Open this link and tap Start.");
      if (tg && tg.openTelegramLink) tg.openTelegramLink(url); else window.open(url);
      return;
    }
    if (d.remove) {
      return confirmThen("Remove " + (d.name || "this person") + " from the team?", async () => {
        try { team = await api("/api/staff/remove", { id: Number(d.remove) }); toast("Removed"); } catch (err) { toast(err.message); }
        lastSig = ""; paint();
      });
    }
    if (d.receipt) return showReceipt(Number(d.receipt));
    if (t.hasAttribute("data-savephone")) {
      const v = ($("#my-phone") || {}).value || "";
      try { await api("/api/staff/profile", { phone: v }); toast("Saved ✅"); } catch (err) { toast(err.message); return; }
      $("#my-phone").blur(); refresh(true);
    }
  });
  document.addEventListener("change", (e) => {
    if (G._view !== "staff") return;
    const sel = e.target.closest("select[data-assign]");
    if (!sel) return;
    sel.blur();
    act(Number(sel.dataset.assign), "assign", { rider: sel.value });
  });
  document.addEventListener("input", (e) => {
    if (G._view !== "staff" || e.target.id !== "menu-q") return;
    menuQuery = e.target.value;
    const pos = e.target.selectionStart;
    $("#staff-body").innerHTML = body();
    const n = $("#menu-q"); n.focus(); n.setSelectionRange(pos, pos);
  });

  async function showReceipt(id) {
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">Receipt</h3><div class="empty">Loading…</div>');
    try {
      const res = await fetch("/api/staff/receipt", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ initData: G.initData, id }) });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "Couldn't load it.");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const o = B.orders.find((x) => x.id === id);
      G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">Receipt · ' + esc(o ? o.code : "") + "</h3>" +
        (blob.type === "application/pdf" ? '<a class="btn" href="' + url + '" target="_blank">OPEN PDF</a>' : '<img class="receipt-img" src="' + url + '" alt="">') +
        (o ? '<p class="hint">Check it shows <b>' + money(o.total) + "</b> sent to the right account before accepting.</p>" : ""));
    } catch (err) {
      G.setSheet('<div class="grab"></div><div class="empty">' + esc(err.message) + "</div>");
    }
  }

  // ---------------- open / close ----------------
  window.GHStaff = {
    open(r) {
      role = r; G._view = "staff"; G.setView("staff");
      window.onscroll = null;
      lastSig = ""; lastNew = -1;
      paint(); refresh(true);
      clearInterval(timer);
      timer = setInterval(() => { if (!document.hidden) refresh(false); }, 8000);
      window.scrollTo(0, 0);
    },
    stop() { clearInterval(timer); timer = null; G._view = null; },
    canGoBack() { return MANAGER() && tab !== "orders"; },
    back() { if (MANAGER() && tab !== "orders") { tab = "orders"; lastSig = ""; paint(); return true; } return false; },
  };
})();

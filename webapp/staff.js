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
  // rider GPS while the app is open
  let watchId = null, pollId = null, lastSent = 0, lastFix = null, gpsError = "";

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
  // turn-by-turn in the Google Maps app (a plain link: free, no key needed)
  function navLink(o) {
    return o.lat != null ? "https://www.google.com/maps/dir/?api=1&destination=" + o.lat + "," + o.lon + "&travelmode=driving" : mapLink(o.address);
  }
  function cleanAddress(a) {
    const t = (a || "").replace(/\s*(·\s*)?📍\s*https:\/\/maps\.google\.com\/\?q=[-\d.,]+/, "").trim();
    return t && t !== "Pinned on the map" ? t : "Pinned on the map";
  }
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
    const tabs = MANAGER() ? [["orders", "Orders"], ["map", "Map"], ["menu", "Menu"], ["team", "Team"]] : [];
    $("#app").innerHTML =
      '<div class="top staff-top"><div class="brand"><img src="/assets/logo.png" alt="">STAFF</div><div class="top-r">' +
      '<span class="role-pill">' + esc(ROLE_LABEL[role] || role) + "</span>" +
      (B && MANAGER() ? '<button class="shop-switch' + (B.shop_open ? " on" : "") + '" data-shop="' + (B.shop_open ? 0 : 1) + '"><i></i>' + (B.shop_open ? "OPEN" : "CLOSED") + "</button>" : "") +
      '<button class="cart-pill" data-go="menu" title="Customer menu">🍔</button></div></div>' +
      (tabs.length ? '<div class="seg staff-tabs">' + tabs.map(([id, t]) => '<button data-tab="' + id + '" class="' + (tab === id ? "on" : "") + '">' + t + "</button>").join("") + "</div>" : "") +
      '<div id="staff-body">' + (B ? body() : '<div class="empty">Loading…</div>') + "</div>";
    if (B) afterPaint();
  }
  function afterPaint() {
    if (MANAGER() && tab === "map") drawFleet().catch(() => {});
    if (role === "rider" && document.getElementById("rider-slot")) drawRider().catch(() => {});
  }
  function body() {
    if (role === "kitchen") return kitchen();
    if (role === "rider") return rider();
    if (tab === "map") return mapTab();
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
      (o.fulfillment === "delivery" ? '<div>📍 ' + esc(cleanAddress(o.address)) + (o.km_from_shop != null ? ' <span class="muted">· ' + o.km_from_shop + " km</span>" : "") +
        ' <a class="mini" href="' + esc(navLink(o)) + '" data-open>' + (o.lat != null ? "Pin" : "Map") + "</a></div>" : "") +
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
    const onRoad = mine.some((o) => o.status === "out_for_delivery");
    if (onRoad && !sharing() && !gpsError) startGps();                // heading out: share automatically
    if (!mine.length && sharing() && !localStorage.getItem("gh_gps_keep")) stopGps();  // nothing left to deliver
    const pinned = mine.filter((o) => o.lat != null);
    return gpsCard(mine.length > 0) +
      (pinned.length ? '<div class="card map-card"><div id="rider-slot" class="map-slot"></div></div>' : "") +
      '<div class="stats"><div><small>DELIVERED TODAY</small><b>' + (doneToday.delivered || 0) + "</b></div><div><small>CASH COLLECTED</small><b>" + money(doneToday.cash || 0) + "</b></div></div>" +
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
      (o.km_from_me != null ? '<div class="hint">' + G.kmText(o.km_from_me) + " from you</div>" : "") +
      '<div class="rj-btns"><a class="mini nav" href="' + esc(navLink(o)) + '" data-open>🧭 ' + (o.lat != null ? "Navigate" : "Find on map") + "</a>" + phoneLink(o.phone, "📞 Call " + esc((o.customer || "customer").split(" ")[0])) + "</div>" +
      '<div class="oc-meta"><div>' + (o.payment === "cash" ? '<span class="pay-tag cash">💵 Collect ' + money(o.total) + "</span>" : '<span class="pay-tag ok">Paid ✓ nothing to collect</span>') + "</div></div>" +
      '<div class="oc-items small">' + o.lines.map((l) => l.qty + "× " + esc(l.name)).join(", ") + "</div>" +
      (o.notes ? '<div class="oc-notes">⚠ ' + esc(o.notes.toUpperCase()) + "</div>" : "") +
      '<div class="oc-act">' + action + "</div></div>";
  }

  // ---------------- managers: live map ----------------
  function seen(t) { const s = Math.round(B.now - t); return s < 60 ? s + "s ago" : s < 3600 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago"; }
  function mapTab() {
    const riders = B.riders || [];
    const jobs = B.orders.filter((o) => o.fulfillment === "delivery" && ["accepted", "ready", "out_for_delivery"].includes(o.status));
    const unpinned = jobs.filter((o) => o.lat == null).length;
    return '<div class="card map-card"><div id="fleet-slot" class="map-slot tall"></div>' +
      '<div class="legend"><span><i class="lg rider"></i>Rider</span><span><i class="lg out"></i>On the way</span><span><i class="lg wait"></i>Cooking / ready</span><span><i class="lg shop"></i>Shop</span></div></div>' +
      (B.shop ? "" : '<div class="closed">📍 Set the shop\'s location so distances and the customer map start from it.</div>') +
      '<div class="card"><h3>Shop location</h3><div class="rj-btns" style="margin-top:0"><button class="mini" data-setshop="me">📍 I\'m at the shop: use my location</button><button class="mini" data-setshop="center">⌖ Use the map centre</button></div></div>' +
      '<div class="sub-h">RIDERS · ' + riders.length + "</div>" +
      (riders.length ? '<div class="card list">' + riders.map((r) => '<div class="li"><span><b>' + esc(r.name) + '</b><br><small class="muted">' +
        (r.busy ? r.busy + " active job" + (r.busy > 1 ? "s" : "") : "free") + " · " + (r.pos ? "📍 " + seen(r.pos.at) : "location off") + "</small></span>" +
        (r.pos ? '<button class="mini" data-focus="' + r.id + '">Show</button>' : "") + phoneLink(r.phone, "📞") + "</div>").join("") + "</div>" :
        '<div class="empty">No riders yet. Invite one in Team.</div>') +
      (unpinned ? '<p class="hint" style="margin:12px 18px">' + unpinned + " active deliver" + (unpinned > 1 ? "ies have" : "y has") + " no map pin (the customer typed the address).</p>" : "") +
      '<div style="height:40px"></div>';
  }
  async function drawFleet() {
    const m = await G.mountMap("fleet-slot", "fleet", B.shop ? [B.shop.lat, B.shop.lon] : G.JIMMA, 14);
    if (!m) return;
    const pts = [];
    if (B.shop) { G.mark(m, "shop", [B.shop.lat, B.shop.lon], "shop", '<img src="/assets/logo.png" alt="">'); pts.push([B.shop.lat, B.shop.lon]); }
    for (const o of B.orders) {
      if (o.fulfillment !== "delivery" || o.lat == null || !["accepted", "ready", "out_for_delivery"].includes(o.status)) continue;
      G.mark(m, "o" + o.id, [o.lat, o.lon], o.status === "out_for_delivery" ? "dest-out" : "dest", "🏠", o.code.replace(/^#\w+-/, "#"));
      pts.push([o.lat, o.lon]);
    }
    for (const r of B.riders || []) {
      if (!r.pos) continue;
      const stale = B.now - r.pos.at > 15 * 60;
      G.mark(m, "r" + r.id, [r.pos.lat, r.pos.lon], stale ? "rider stale" : "rider", "🛵", r.name.split(" ")[0]);
      pts.push([r.pos.lat, r.pos.lon]);
    }
    G.sweep(m);
    G.fit(m, pts);
  }

  // ---------------- rider: GPS ----------------
  function sendFix(p) {
    lastFix = p; gpsError = "";
    const now = Date.now();
    if (now - lastSent < 8000) return;
    lastSent = now;
    api("/api/staff/location", { lat: p.lat, lon: p.lon, accuracy: p.accuracy, heading: p.heading }).catch(() => {});
    const el = document.getElementById("gps-state"); if (el) el.textContent = "Live · sent just now";
  }
  function startGps() {
    if (watchId != null || pollId != null) return;
    gpsError = "";
    if (navigator.geolocation && navigator.geolocation.watchPosition) {
      watchId = navigator.geolocation.watchPosition(
        (p) => sendFix({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, heading: p.coords.heading }),
        (e) => {
          if (e.code === 1) { stopGps(); gpsError = "Location is blocked. Allow it for Telegram in your phone settings."; lastSig = ""; paint(); }
        }, { enableHighAccuracy: true, maximumAge: 5000, timeout: 20000 });
    } else {
      const tick = () => G.locate().then(sendFix).catch((e) => { gpsError = e.message; });
      tick(); pollId = setInterval(tick, 10000);
    }
    localStorage.setItem("gh_gps", "1");
  }
  function stopGps() {
    if (watchId != null && navigator.geolocation) navigator.geolocation.clearWatch(watchId);
    clearInterval(pollId); watchId = null; pollId = null;
    localStorage.removeItem("gh_gps");
  }
  const sharing = () => watchId != null || pollId != null;
  function gpsCard(active) {
    const fresh = B.me && B.now - B.me.at < 120;
    return '<div class="card gps' + (sharing() || fresh ? " on" : "") + '"><div class="row-between"><div><b>' + (sharing() ? "📡 Sharing my location" : fresh ? "📡 Location received" : "📍 Location is off") + "</b>" +
      '<div class="hint" id="gps-state">' + esc(gpsError || (sharing() ? (lastFix ? "Live · ±" + Math.round(lastFix.accuracy || 0) + " m" : "Finding you…") : fresh ? "From Telegram live location · " + seen(B.me.at) :
        active ? "Customers can't see you yet" : "Turn it on when you head out")) + "</div></div>" +
      (sharing() ? '<button class="mini" data-gps="off">Stop</button>' : '<button class="btn sm" data-gps="on">SHARE <i>📍</i></button>') + "</div>" +
      '<p class="hint" style="margin:8px 0 0">This works while the app is open. To keep sharing with the phone in your pocket, also send a <b>Live Location</b> in the bot chat (📎 → Location).</p></div>';
  }
  async function drawRider() {
    const mine = B.orders.filter((o) => o.rider_id && o.status !== "delivered" && o.lat != null);
    const m = await G.mountMap("rider-slot", "rider", B.me ? [B.me.lat, B.me.lon] : B.shop ? [B.shop.lat, B.shop.lon] : G.JIMMA, 14);
    if (!m) return;
    const pts = [];
    if (B.shop) { G.mark(m, "shop", [B.shop.lat, B.shop.lon], "shop", '<img src="/assets/logo.png" alt="">'); pts.push([B.shop.lat, B.shop.lon]); }
    for (const o of mine) { G.mark(m, "o" + o.id, [o.lat, o.lon], o.status === "out_for_delivery" ? "dest-out" : "dest", "🏠", (o.customer || "").split(" ")[0]); pts.push([o.lat, o.lon]); }
    const me = lastFix || B.me;
    if (me) { G.mark(m, "me", [me.lat, me.lon], "rider", "🛵", "Me"); pts.push([me.lat, me.lon]); }
    G.sweep(m);
    G.fit(m, pts);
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
    if (d.gps) { if (d.gps === "on") { startGps(); localStorage.setItem("gh_gps_keep", "1"); } else { stopGps(); localStorage.removeItem("gh_gps_keep"); } lastSig = ""; paint(); return; }
    if (d.focus) {
      const r = (B.riders || []).find((x) => String(x.id) === d.focus);
      const m = G.maps().fleet;
      if (r && r.pos && m) { m.moved = true; m.map.setView([r.pos.lat, r.pos.lon], 17); window.scrollTo({ top: 0, behavior: "smooth" }); }
      return;
    }
    if (d.setshop) {
      let p = null;
      try {
        if (d.setshop === "me") p = await G.locate();
        else { const fm = G.maps().fleet; p = fm ? { lat: fm.map.getCenter().lat, lon: fm.map.getCenter().lng } : null; }
      } catch (err) { toast(err.message); return; }
      if (!p) return;
      return confirmThen("Save this as the shop's location?", async () => {
        try { await api("/api/staff/menu", { shop_location: [p.lat, p.lon] }); toast("Shop location saved 📍"); G.refreshMenu().catch(() => {}); } catch (err) { toast(err.message); }
        refresh(true);
      });
    }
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
    stop() { clearInterval(timer); timer = null; G._view = null; stopGps(); },
    canGoBack() { return MANAGER() && tab !== "orders"; },
    back() { if (MANAGER() && tab !== "orders") { tab = "orders"; lastSig = ""; paint(); return true; } return false; },
  };
})();

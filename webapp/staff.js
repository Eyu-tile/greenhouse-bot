/* GREEN HOUSE team screens, inside the same Mini App:
     owner          everything: the order board and the Map, Menu, Team, Stats and Shop tabs
     cashier        the order board only (stored as the "admin" role): accept, reject, receipts, riders, riders' cash, shop open/closed
     kitchen        a kitchen display: coming in, cooking (timer, big READY button), ready; sound on new tickets
     rider          open delivery jobs (first tap wins) and my deliveries: call, map, picked up, delivered
   Uses the helpers app.js shares as window.GH. */
(() => {
  "use strict";
  const G = window.GH;
  const { $, esc, api, money, haptic, toast, clock, tg } = G;

  let role = null;
  let viewAs = null;         // the owner looking at another job's screen (look only)
  let tab = "orders";        // managers: orders | map | menu | team | reports | shop
  let B = null;              // the last board from the server
  let team = null;
  let invite = null;         // { role, link } just created
  let menuQuery = "";
  let edits = null;          // menu edits (prices, hidden, extra dishes)
  let reportDays = 1, report = null;
  let sheet = null, sheetBack = 0;
  let cfgSeen = null, formDirty = false;   // the team/menu/settings version last shown; typed into a form since the last paint    // the day sheet (cashier's Sales, a rider's History): which day, and its data
  let shopRules = null, promoList = null;
  let annData = null, annDraft = null;
  let dmData = null, dmDraft = null;     // the daily message: what the server has, and the form   // the app pop-up: what the server has, and the form being written
  const photos = {};         // rider applicants' photos (object URLs)
  let timer = null;
  let lastSig = "";
  let lastNew = -1;
  let busy = false;          // an action is on its way: polls wait
  let reqSeq = 0, inFlight = false, actGen = 0;   // polls: one at a time, answers older than the last action are dropped
  let boardV = null, boardCtl = null;              // the server's version of the orders; the request waiting on it
  let offline = false;       // the last poll failed: keep the old board and say so
  const receipts = new Map();  // order id -> {url, type}: the last receipts opened, so a second look is instant
  const store = G.store;
  // rider GPS while the app is open
  let watchId = null, pollId = null, lastSent = 0, lastFix = null, gpsError = "";

  const MANAGER = () => role === "owner" || role === "admin";   // both run the order board
  const OWNER = () => role === "owner";                          // only the owner sees the other tabs (team, shop, menu, map, stats)
  const ROLE_LABEL = { owner: "Owner", admin: "Cashier", operator: "Operator", waiter: "Waiter", kitchen: "Kitchen", rider: "Rider" };   // "admin" is the cashier's stored role

  // ---------------- words: English here, Amharic and Afaan Oromo in staff_i18n.js ----------------
  // S("Waiting for {who}", {who}) looks the English up in the chosen language (English if missing) and fills
  // in the {names}. The owner's settings tabs stay in English; the order screens speak all three.
  const LNG = () => (G.lang ? G.lang() : "en");
  function S(en, v) {
    const d = LNG() !== "en" && window.GH_STAFF_I18N && window.GH_STAFF_I18N[LNG()];
    let out = (d && d[en]) || en;
    if (v) out = out.replace(/\{(\w+)\}/g, (m, k) => (v[k] != null ? v[k] : m));
    return out;
  }
  // the server's answers (in English) that the riders and the cashier see most, in their language
  function SE(msg) {
    const d = LNG() !== "en" && window.GH_STAFF_I18N && window.GH_STAFF_I18N[LNG()];
    if (!d || !msg) return msg;
    if (d[msg]) return d[msg];
    for (const [re, key] of SERVER_SAYS) {
      const m = re.exec(msg);
      if (m && d[key]) return d[key].replace(/\{(\d)\}/g, (x, i) => { const p = m[+i] || ""; const w = p.replace(/^\W+\s*/u, "").toUpperCase(); return d[STATE_WORD[w]] ? p.replace(/[A-Za-z].*$/, "") + d[STATE_WORD[w]] : p; });
    }
    return msg;
  }
  // the status words inside "Order #GH-12 is already 👨‍🍳 cooking."
  const STATE_WORD = { NEW: "NEW", COOKING: "COOKING", READY: "READY", "OUT FOR DELIVERY": "ON THE WAY", DONE: "DELIVERED", REJECTED: "REJECTED", "CANCELLED BY CUSTOMER": "CANCELLED" };
  const SERVER_SAYS = [
    [/^Too late, (.+) took (#?[\w-]+)\.$/, "Too late, {1} took {2}."],
    [/^Order (#?[\w-]+) is already (.+)\.$/, "Order {1} is already {2}."],
    [/^Only the rider marks (#?[\w-]+) delivered/, "Only the rider marks {1} delivered, with the customer's code."],
  ];

  // ---------------- helpers ----------------
  const birr = (c) => (c == null ? "" : String(Math.round(c) / 100));
  const cents = (v) => Math.round(parseFloat(String(v).replace(/,/g, "")) * 100);
  // in the shop's time zone, like the customer app
  function whenText(t) {
    const tz = ((G.menu() && G.menu().tz) != null ? G.menu().tz : 3) * 3600;
    const days = Math.floor((t + tz) / 86400) - Math.floor((Date.now() / 1000 + tz) / 86400);
    const wd = S(["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][new Date((t + tz) * 1000).getUTCDay()]);
    return (days === 0 ? S("today") + " " : days === 1 ? S("tomorrow") + " " : wd + " ") + clock(t);
  }
  function schedTag(o) { return o.scheduled_for ? '<span class="sched">🗓 ' + S("For {when}", { when: esc(whenText(o.scheduled_for)) }) + "</span>" : ""; }
  function ago(t) {
    const m = Math.max(0, Math.round((B.now - t) / 60));
    return m < 1 ? S("now") : m < 60 ? S("{n} min", { n: m }) : S("{h} h {m} min", { h: Math.floor(m / 60), m: m % 60 });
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
    return t && t !== "Pinned on the map" ? t : S("Pinned on the map");
  }
  function phoneLink(p, label) { return p ? '<a class="call" href="tel:' + esc(p.replace(/\s/g, "")) + '">' + (label || "📞 " + esc(p)) + "</a>" : ""; }
  function payLine(o, brief) {
    // the total includes the pizza boxes and foil: say so, so a receipt for that amount adds up
    const pk = (o.pack || []).map((x) => (x.kind === "box" ? "📦 " + S(x.qty > 1 ? "{n} boxes" : "{n} box", { n: x.qty }) : "🧻 " + S("{n} foil", { n: x.qty })) + " " + money(x.total)).join(" · ");
    const off = (o.discount ? ' <span class="muted">(' + S("{x} off", { x: money(o.discount) }) + (o.promo ? " · " + esc(o.promo === "LOYALTY" ? "🎁 " + S("loyalty") : o.promo) : "") + ")</span>" : "") +
      (pk ? ' <span class="muted">(' + S("incl. {x}", { x: pk }) + ")</span>" : "");
    if (o.payment === "cash" && o.status === "delivered") return '<span class="pay-tag cash">💵 ' + S(o.fulfillment === "delivery" ? "Cash · {x} with the rider until handed in" : "Cash · {x} taken", { x: money(o.total) }) + "</span>" + off;
    if (o.payment === "cash") return '<span class="pay-tag cash">💵 ' + S(o.fulfillment === "dinein" ? "Cash · collect {x} at the counter" : "Cash · collect {x}", { x: money(o.total) }) + "</span>" + off;
    if (o.payment === "chapa") return '<span class="pay-tag ok">✅ ' + S("Paid online · {x}", { x: money(o.total) }) + "</span>" + off;
    if ((o.payment || "").startsWith("transfer")) {
      const name = o.payment.split(":")[1] || S("Transfer");
      // checked already (by the operator): the cashier needs no receipt, note or button, just "paid"
      if (brief && o.paid) return '<span class="pay-tag ok">📱 ' + esc(name) + " · " + money(o.total) + " ✓ " + S("paid") + "</span>" + off;
      return '<span class="pay-tag ' + (o.paid ? "ok" : "warn") + '">📱 ' + esc(name) + " · " + money(o.total) + (o.paid ? " ✓" : o.has_receipt ? " · " + S("check receipt") : " · " + S("no receipt yet")) + "</span>" + off +
        (o.paid && o.receipt_ok_by ? '<span class="rc-note">✓ ' + S("Receipt checked by {who}", { who: esc(o.receipt_ok_by) }) + "</span>" : "") +
        (o.has_receipt ? '<button class="mini" data-receipt="' + o.id + '">🧾 ' + S("View receipt") + "</button>" : "") +
        (o.receipt_note ? '<span class="rc-note' + (o.receipt_note.includes("⚠️") ? " warn" : "") + '">' + esc(o.receipt_note) + "</span>" : "");
    }
    return '<span class="pay-tag ok">💳 ' + S("Paid · {x}", { x: money(o.total) }) + "</span>";
  }
  function itemsHtml(o, big) {
    return '<div class="oc-items' + (big ? " big" : "") + '">' + o.lines.map((l) => "<div><b>" + l.qty + "×</b> " + esc(l.name) + "</div>").join("") + "</div>" +
      (o.notes ? '<div class="oc-notes">⚠ ' + esc(o.notes.toUpperCase()) + "</div>" : "");
  }
  function statusPill(o) {
    const map = { new: ["NEW", "new"], accepted: ["COOKING", "cook"], ready: ["READY", "ready"], out_for_delivery: ["ON THE WAY", "out"], delivered: [o.fulfillment === "pickup" ? "PICKED UP" : o.fulfillment === "dinein" ? "SERVED" : "DELIVERED", "done"], rejected: ["REJECTED", "rej"], cancelled: ["CANCELLED", "rej"] };
    const [t, c] = map[o.status] || [o.status, ""];
    return '<span class="st st-' + c + '">' + S(t) + "</span>";
  }
  function kind(o) {
    return o.fulfillment === "delivery" ? '<span class="kind">🛵 ' + S("Delivery") + "</span>" : o.fulfillment === "dinein" ? '<span class="kind">🍽 ' + S("Table {n}", { n: esc(o.table || "") }) + "</span>" : '<span class="kind">🏃 ' + S("Pickup") + "</span>";
  }
  // where the order came from: the customer online, the operator on the phone, a waiter at a table
  function sourceTag(o) {
    if (o.source === "operator") return '<div class="src src-op">📞 ' + S("From the operator") + (o.taken_by_name ? " · " + esc(o.taken_by_name) : "") + "</div>";
    if (o.source === "waiter") return '<div class="src src-wt">🍽 ' + S("From the waiter") + (o.taken_by_name ? " · " + esc(o.taken_by_name) : "") + " · " + S("table {n}", { n: esc(o.table || "") }) + "</div>";
    return '<div class="src src-on">📱 ' + S("Online order") + "</div>";
  }
  function timerHtml(o) {
    if (!o.accepted || !o.eta) return "";
    const left = Math.round((o.accepted + o.eta * 60 - B.now) / 60);
    return '<span class="timer' + (left < 0 ? " late" : left <= 5 ? " soon" : "") + '">⏱ ' + (left < 0 ? S("{n} min late", { n: -left }) : S("{n} min left", { n: left })) + "</span>";
  }
  function confirmThen(msg, fn) {
    if (tg && tg.showConfirm && tg.isVersionAtLeast && tg.isVersionAtLeast("6.2")) tg.showConfirm(msg, (ok) => ok && fn());
    else if (window.confirm(msg)) fn();
  }

  // ---------------- server ----------------
  // `wait` (seconds): the server holds the request until an order changes, so a new order or a status
  // change shows at once; the rest (map, riders, shop) still refreshes every `wait` seconds.
  async function refresh(force, wait) {
    if ((busy || inFlight) && !force) return "skip";
    if (boardCtl) boardCtl.abort();   // a forced look replaces the waiting one
    const ctl = window.AbortController ? new AbortController() : null;
    boardCtl = ctl;
    const seq = ++reqSeq, gen = actGen;
    inFlight = true;
    let nb;
    try {
      nb = await api("/api/staff/board", Object.assign(wait && boardV != null ? { since: boardV, wait } : {}, viewAs ? { as: viewAs } : {}), wait ? (wait + 15) * 1000 : 15000, ctl && ctl.signal);
    } catch (e) {
      if (boardCtl === ctl) boardCtl = null;
      if (seq === reqSeq) inFlight = false;
      if (seq !== reqSeq || gen !== actGen) return "old";
      if (e.status === 429) return "skip";   // asked too often in a rush: not offline, just look again in a second
      if (e.status === 403 && B) { left(); return "err"; }   // taken off the team meanwhile
      // keep the last board on screen, say we're offline, and repaint fully once it works again
      lastSig = "";
      if (!B) { const sb = $("#staff-body"); if (sb) sb.innerHTML = '<div class="empty">' + esc(e.message) + "</div>"; }
      offline = true; showOffline();
      return "err";
    }
    if (boardCtl === ctl) boardCtl = null;
    if (seq === reqSeq) inFlight = false;
    if (seq !== reqSeq || gen !== actGen) return "old";   // an action changed things after this left
    if (nb.v != null) boardV = nb.v;
    // an owner changed this person's job (or took it away) while the app was open: follow at once
    const moved = !viewAs && nb.role && role && nb.role !== role;
    if (moved) { role = nb.role; tab = "orders"; lastSig = ""; toast("Your job here is now: " + (ROLE_LABEL[role] || role)); }
    B = nb;
    if (nb.cfg != null) { const was = cfgSeen; cfgSeen = nb.cfg; if (was != null && was !== nb.cfg && !moved) configChanged(); }
    if (offline) { offline = false; showOffline(); }
    const newCount = B.orders.filter((o) => o.status === "new" && !o.with_operator).length;
    if (MANAGER() && lastNew >= 0 && newCount > lastNew && !(tab === "orders" && G._view === "staff")) { haptic("ok"); toast("🔔 New order!"); }
    lastNew = newCount;
    const sig = JSON.stringify(B.orders) + B.shop_open + JSON.stringify(B.stats) + JSON.stringify(B.riders || "") + B.on_duty + JSON.stringify(B.cash || "") + B.applications + Math.floor(B.now / 60);
    if (force || sig !== lastSig) { lastSig = sig; paint(!force); }
    return "ok";
  }
  // Another owner (or a Telegram button) changed the team, the menu or a shop setting: show it now, on every
  // tab. A form someone is typing into is left alone; a strip offers the fresh copy instead.
  function configChanged() {
    const a = document.activeElement;
    const typing = formDirty || !!(a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) && a.closest("#staff-body"));
    const busy = typing && MANAGER() && ["menu", "team", "shop"].includes(tab) ? tab : null;
    // the tab on screen keeps showing its copy until the fresh one is here (no "Loading…" flash)
    dropLoaded(busy || (tab === "team" || tab === "menu" ? tab : null));
    G.refreshMenu().catch(() => {}).finally(async () => {
      if (G._view !== "staff") return;
      if (busy && busy === tab) { cfgStrip(true); return; }
      if (tab === "team") return loadTeam();   // it repaints
      if (tab === "menu") { try { edits = await api("/api/staff/menu-edit", {}); } catch (e) { edits = null; } }
      lastSig = ""; paint();
    });
  }
  function dropLoaded(keep) {
    if (keep !== "team") team = null;
    if (keep !== "menu") edits = null;
    if (keep !== "shop") { shopRules = null; promoList = null; annData = null; annDraft = null; dmData = null; dmDraft = null; bData = null; payData = null; }
  }
  function cfgStrip(on) {
    const el = $("#staff-cfg");
    if (!on) { if (el) el.remove(); return; }
    if (!el) { const top = $(".staff-top"); if (top) top.insertAdjacentHTML("afterend", '<div class="offline-strip cfg-strip" id="staff-cfg" role="status">' + S("Someone else just changed this.") + ' <button class="mini" data-cfgreload>' + S("Show it") + '</button></div>'); }
  }
  // taken off the team while the app was open: back to the customer menu
  function left() {
    window.GHStaff.stop();
    G.toast(S("You're no longer on the GREEN HOUSE team."));
    G.go("menu");
  }
  function showOffline() {
    const el = $("#staff-offline");
    if (!offline) { if (el) el.remove(); return; }
    if (!el) { const top = $(".staff-top"); if (top) top.insertAdjacentHTML("afterend", '<div class="offline-strip" id="staff-offline" role="status">' + S("Offline · retrying") + '</div>'); }
  }
  // the poll: one waiting request after another, nothing while the app is hidden
  let loop = 0;
  function schedule(delay) {
    clearTimeout(timer);
    const my = ++loop;
    timer = setTimeout(async () => {
      if (G._view !== "staff" || my !== loop) return;
      if (document.hidden) return schedule(5000);
      const t0 = Date.now(), had = boardV;
      const res = await refresh(false, role === "kitchen" ? 5 : 8);
      // answered at once with nothing new: the server is too busy to hold the request, so ease off
      const brushed = res === "ok" && Date.now() - t0 < 1000 && had != null && boardV === had;
      if (G._view === "staff" && my === loop) schedule(res === "err" ? 5000 : res === "skip" ? 1000 : brushed ? 2000 : 250);
    }, delay == null ? 250 : delay);
  }
  // lock every button of one order card while its request runs (no double taps)
  function lockCard(el) {
    const card = el && el.closest(".oc");
    const ctl = card ? [...card.querySelectorAll("button, select")] : el ? [el] : [];
    ctl.forEach((b) => { b.disabled = true; });
    return () => ctl.forEach((b) => { b.disabled = false; });
  }
  async function act(id, action, extra, el) {
    busy = true; actGen++;
    const unlock = lockCard(el);
    try {
      const r = await api("/api/staff/action", Object.assign({ id, action }, extra || {}));
      actGen++; B = r.board; haptic("ok");
      if (r.v != null) boardV = r.v;           // this board already has the change: wait for the next one
      if (boardCtl) boardCtl.abort();          // the poll in flight would only bring this same board again
    } catch (e) {
      haptic("heavy"); toast(SE(e.message)); unlock();
      busy = false;
      await refresh(true);
    } finally { busy = false; }
    lastSig = ""; paint();
  }

  // ---------------- frame ----------------
  const FORM_TABS = ["menu", "team", "shop", "reports"];   // they repaint when opened or after a save, not on every poll
  function paint(fromPoll) {
    if (G._view !== "staff") return;
    if (fromPoll && MANAGER() && FORM_TABS.includes(tab)) return;
    if (fromPoll && (tab === "sales" || tab === "history")) return;   // a past day doesn't change; ↻ reloads
    const active = document.activeElement;
    if (fromPoll && active && (active.tagName === "SELECT" || active.tagName === "TEXTAREA" || (active.tagName === "INPUT" && active.closest("#staff-body")))) return; // don't yank it while someone types or picks
    const mine = role === "rider" ? ["orders", "history"] : role === "admin" ? ["orders", "sales"] : ["orders"];
    if (!OWNER() && !mine.includes(tab)) tab = "orders";
    document.documentElement.dataset.tab = tab;
    document.documentElement.dataset.role = role;
    const tabs = viewAs ? [] : OWNER() ? [["orders", "Orders"], ["sales", "Sales"], ["map", "Map"], ["menu", "Menu"], ["team", "Team" + (B && B.applications ? " •" : "")], ["reports", "Stats"], ["shop", "Shop"]] :
      role === "rider" ? [["orders", S("My jobs")], ["history", S("History")]] : role === "admin" ? [["orders", S("Orders")], ["sales", S("Sales")]] : [];
    $("#app").innerHTML =
      '<div class="top staff-top"><div class="brand"><img src="/assets/logo-192.webp" alt="">' + S("STAFF") + '</div><div class="top-r">' +
      '<button class="lang-pill" data-langs="1" aria-label="' + esc(G.langLabel ? G.langLabel() : "Language") + '">' + esc(G.langShort ? G.langShort() : "EN") + "</button>" +
      '<span class="role-pill">' + esc(S(ROLE_LABEL[role] || role)) + "</span>" +
      (B && MANAGER() ? '<button class="shop-switch' + (B.shop_open ? " on" : "") + '" data-shop="' + (B.shop_open ? 0 : 1) + '" aria-pressed="' + !!B.shop_open + '"><i></i>' + S(B.shop_open ? "OPEN" : "CLOSED") + "</button>" : "") +
      '<button class="cart-pill" data-go="menu" title="' + S("Customer menu") + '" aria-label="' + S("Customer menu") + '">🍔</button></div></div>' +
      (tabs.length ? '<div class="seg staff-tabs">' + tabs.map(([id, t]) => '<button data-tab="' + id + '" class="' + (tab === id ? "on" : "") + '">' + t + "</button>").join("") + "</div>" : "") +
      (viewAs ? '<div class="viewas"><div>👁 Looking at the <b>' + esc(ROLE_LABEL[viewAs] || viewAs) + "</b> screen · look only</div>" + screenChips() +
        '<button class="btn block sm" data-viewas="owner">← BACK TO OWNER</button></div>' : "") +
      '<div id="staff-body">' + (B ? body() : '<div class="empty">' + S("Loading…") + "</div>") + "</div>";
    showOffline();
    formDirty = false;   // whatever was typed is in the new screen now (or was saved)
    if (B) afterPaint();
  }
  function afterPaint() {
    if (OWNER() && tab === "menu") filterStaffMenu();
    if (OWNER() && tab === "map") drawFleet().catch(() => {});
    if (role === "rider" && document.getElementById("rider-slot")) drawRider().catch(() => {});
    if (role === "kitchen" || (role === "admin" && tab === "orders")) keepAwake();
  }
  function body() {
    if (tab === "history" && role === "rider") return historyTab();
    if (tab === "sales" && MANAGER()) return salesTab();
    if (role === "kitchen") return kitchen();
    if (role === "rider") return rider();
    if (role === "operator") return operatorView();
    if (role === "waiter") return waiterView();
    if (!OWNER()) return board();
    if (tab === "map") return mapTab();
    if (tab === "menu") return menuTab();
    if (tab === "team") return teamTab();
    if (tab === "reports") return reportsTab();
    if (tab === "shop") return shopTab();
    return board();
  }

  // ---------------- managers: the cashier's screen ----------------
  // Like the kitchen's: one lane per step, the oldest first, one big button for the next step on every card.
  // TO ACCEPT (approved, or paid in cash or online) → COOKING → READY (a rider, or the customer) → ON THE WAY.
  // A transfer the operator is still checking waits, dim and without buttons, above the lanes.
  // Side by side on a tablet or a computer, one under the other on a phone; a sound when one comes in.
  const isNew = (o) => o.status === "new" && !o.with_operator;
  function board() {
    cashierAlerts();
    const s = B.stats || {};
    const by = (st) => B.orders.filter((o) => o.status === st);
    const old = (a, b) => a.created - b.created;
    const due = (o) => (o.accepted || o.created) + (o.eta || 0) * 60;
    const checking = B.orders.filter((o) => o.with_operator).sort(old);
    const fresh = B.orders.filter(isNew).sort(old);
    const cooking = by("accepted").sort((a, b) => due(a) - due(b));
    const ready = by("ready").sort((a, b) => (a.ready || 0) - (b.ready || 0));
    const out = by("out_for_delivery").sort((a, b) => (a.out || 0) - (b.out || 0));
    const newest = (a, b) => (b.done || b.created) - (a.done || a.created);
    const toConfirm = (o) => o.fulfillment === "delivery" && !o.confirmed_by;
    // delivered by the rider and not confirmed yet come first, with their big button
    const finished = by("delivered").sort((a, b) => (toConfirm(b) - toConfirm(a)) || newest(a, b));
    const done = B.orders.filter((o) => ["rejected", "cancelled"].includes(o.status)).sort(newest);
    const col = (cls, title, list, empty) => '<section class="kcol ' + cls + '"><div class="kcol-h"><b>' + title + "</b><span>" + list.length + "</span></div>" +
      (list.length ? list.map(managerCard).join("") : '<div class="kempty">' + empty + "</div>") + "</section>";
    return '<div class="kbar"><div class="kstats">' +
        "<span><small>" + S("ORDERS") + "</small><b>" + (s.orders || 0) + "</b></span><span><small>" + S("SALES") + "</small><b>" + money(s.sales || 0) + "</b></span>" +
        (s.cash_open ? "<span><small>" + S("TO COLLECT") + "</small><b>" + money(s.cash_open) + "</b></span>" : "") + "</div>" +
        '<div class="kbtns"><button class="mini' + (kSoundOn() ? " on" : "") + '" data-ksound>' + (kSoundOn() ? (kAudioReady() ? "🔔 " + S("Sound on") : "🔔 " + S("Tap to allow sound")) : "🔕 " + S("Sound off")) + "</button>" +
        (canFull() ? '<button class="mini" data-kfull>⛶ ' + S("Full screen") + "</button>" : "") + "</div></div>" +
      (B.shop_open ? (B.open_info && !B.open_info.open ? '<div class="closed">🕒 ' + (B.open_info.opens_at ? S("Closed by the opening hours: opens {at}. Customers can still order for later.", { at: esc(B.open_info.opens_at) }) : S("Closed by the opening hours. Customers can still order for later.")) + "</div>" : "") :
        '<div class="closed">😴 ' + S("The shop is CLOSED: customers can't order. Tap CLOSED above to open.") + "</div>") +
      (B.applications && OWNER() ? '<button class="banner-btn" data-tab="team">🛵 ' + B.applications + " rider application" + (B.applications > 1 ? "s" : "") + " waiting <b>Review →</b></button>" : "") +
      cashCard() +
      (OWNER() ? '<div class="take-wrap take-row"><button class="mini" data-take="phone">📞 ' + S("Take a phone order") + '</button><button class="mini" data-take="table">🍽 ' + S("Take a table order") + "</button></div>" : "") +
      (checking.length ? '<div class="sub-h">🧾 ' + S("THE OPERATOR IS CHECKING") + " · " + checking.length + "</div>" +
        '<div class="opcheck">' + checking.map(checkingCard).join("") + "</div>" :
        "") +
      '<div class="kds cashier">' +
        col("k-coming", S("TO ACCEPT"), fresh, S("No new orders.") + "<br><small>" + S("Approved and cash orders come here, with a sound.") + "</small>") +
        col("k-cook", S("COOKING"), cooking, '<span class="em">🍳</span>' + S("Nothing cooking.")) +
        col("k-ready", S("READY"), ready, S("Nothing waiting.")) +
        col("k-out", S("ON THE WAY"), out, S("No rider out.")) +
        '<section class="kcol k-done"><div class="kcol-h"><b>' + S("DELIVERED") + "</b><span>" + finished.length + "</span></div>" +
          (finished.length ? finished.map(doneCard).join("") : '<div class="kempty">' + S("Nothing finished yet today.") + "</div>") + "</section>" +
      "</div>" +
      (done.length ? '<button class="kdone-h" data-showdone aria-expanded="' + showDone + '">' + S("REJECTED · CANCELLED TODAY") + " · " + done.length + (showDone ? " ▴" : " ▾") + "</button>" + (showDone ? done.map(managerCard).join("") : "") : "") +
      '<div style="height:40px"></div>';
  }
  let showDone = false;
  // a finished order in the DELIVERED lane: who did it, the money, when; tap for the whole card
  const openDone = {};
  function doneCard(o) {
    if (o.fulfillment === "delivery" && !o.confirmed_by) return managerCard(o);   // the rider delivered: confirm it
    if (openDone[o.id]) return '<div class="done-open">' + managerCard(o) + '<button class="mini" data-donecard="' + o.id + '">' + S("Close") + " ▴</button></div>";
    const who = o.fulfillment === "delivery" ? "🛵 " + esc(o.rider_name || S("Rider")) : o.fulfillment === "dinein" ? "🍽 " + S("Table {n}", { n: esc(o.table || "") }) + " · " + S("served") : "🏃 " + S("Picked up");
    const paid = o.payment === "cash" ? "💵 " + S("Cash") : o.payment === "chapa" || o.payment === "card" ? "✅ " + S("Online") : "📱 " + esc((o.payment || "").split(":")[1] || S("Transfer"));
    return '<button class="oc done-card' + (kFresh["d" + o.id] && B.now - kFresh["d" + o.id] < 25 ? " fresh" : "") + '" data-donecard="' + o.id + '">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + '</b><span class="st st-done">✓</span><span class="ago">' + ago(o.done || o.created) + "</span></div>" +
      '<div class="dline">' + who + '</div><div class="dline"><b>' + money(o.total) + "</b> · " + paid + "</div>" +
      (o.confirmed_by && o.fulfillment === "delivery" ? '<div class="dline muted">✓ ' + S("confirmed by {who}", { who: esc(o.confirmed_by) }) + "</div>" : "") + "</button>";
  }
  // a transfer whose receipt the operator hasn't approved yet: the cashier sees it coming, nothing to press
  function checkingCard(o) {
    return '<div class="oc ticket faded-soft"><div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + kind(o) + '<span class="ago">' + ago(o.created) + "</span></div>" +
      sourceTag(o) + schedTag(o) + itemsHtml(o) +
      '<div class="oc-meta"><div>' + payLine(o) + "</div></div>" +
      '<div class="kwait">' + (o.to_pass ? "📞 " + S("The operator is checking this cash order") : o.has_receipt ? "🧾 " + S("Waiting for the operator to approve the payment") : "⏳ " + S("Waiting for the customer's receipt")) + "</div>" +
      '<div class="oc-act"><button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Reject") + "</button></div></div>";
  }
  // an order reaching TO ACCEPT (new, or just approved by the operator): sound, buzz, flash. Quiet on the first look.
  let cSeen = null, cDone = null;
  function cashierAlerts() {
    const now = B.now, ids = new Set(B.orders.filter(isNew).map((o) => o.id));
    const fin = new Set(B.orders.filter((o) => o.status === "delivered").map((o) => o.id));
    if (cDone) {
      const just = B.orders.filter((o) => o.status === "delivered" && !cDone.has(o.id));
      just.forEach((o) => { kFresh["d" + o.id] = now; });
      if (just.length) { beep([660, 990], 0.12); toast("✅ " + just.map((o) => o.fulfillment === "delivery" ? S("{code} delivered by {who}: confirm it", { code: o.code, who: o.rider_name || S("the rider") }) : S(o.fulfillment === "dinein" ? "{code} served" : "{code} picked up", { code: o.code })).join(", ")); }
    }
    cDone = fin;
    if (cSeen) {
      const came = B.orders.filter((o) => isNew(o) && !cSeen.has(o.id));
      came.forEach((o) => { kFresh[o.id] = now; });
      if (came.length) { beep([880, 660, 880], 0.18); haptic("ok"); if (navigator.vibrate) navigator.vibrate([200, 100, 200]); toast("🔔 " + S("New order to accept: {codes}", { codes: came.map((o) => o.code).join(", ") })); }
    }
    cSeen = ids;
  }
  // riders holding customers' cash: the cashier (or owner) takes it and confirms here
  function cashCard() {
    const due = (B.riders || []).filter((r) => r.cash && r.cash.amount);
    if (!due.length) return "";
    return '<div class="sub-h">💵 ' + S("CASH FROM RIDERS") + '</div><div class="card list">' + due.map((r) => '<div class="li wrap"><span><b>' + esc(r.name) + '</b><br><small class="muted">' + S("holds {x}", { x: '<b class="cash-due">' + money(r.cash.amount) + "</b>" }) +
      (r.cash.orders ? " · " + S(r.cash.orders > 1 ? "{n} orders" : "{n} order", { n: r.cash.orders }) : "") + '</small></span><span class="li-btns">' + phoneLink(r.phone, "📞") +
      '<button class="mini" data-cash="' + r.id + '" data-amount="' + money(r.cash.amount) + '" data-name="' + esc(r.name) + '">' + S("Received") + " ✓</button></span></div>").join("") + "</div>";
  }
  function riderPicker(o) {
    // riders pick a delivery once it's sent out; only then can the cashier give it to one by name
    if (o.fulfillment !== "delivery" || o.status !== "out_for_delivery") {
      return o.rider_name ? '<div class="oc-rider">🛵 ' + esc(o.rider_name) + "</div>" : "";
    }
    if (!B.riders || !B.riders.length) return '<div class="oc-rider muted">🛵 ' + S(OWNER() ? "No riders yet: invite one in Team" : "No riders yet: ask the owner to add one") + "</div>";
    return '<label class="oc-rider pick">🛵 <select data-assign="' + o.id + '"><option value="">' + S(o.rider_id ? "— any rider on duty —" : "Any rider on duty picks it") + "</option>" +
      B.riders.map((r) => '<option value="' + r.id + '"' + (r.id === o.rider_id ? " selected" : "") + ">" + (r.on_duty ? "🟢 " : "⚪️ ") + esc(r.name) + (r.busy ? " · " + S("{n} active", { n: r.busy }) : r.on_duty ? " · " + S("free") : " · " + S("off duty")) + "</option>").join("") +
      "</select></label>";
  }
  function managerCard(o) {
    let actions = "";
    if (o.status === "new") {
      const times = G.menu().restaurant.prep_times || [15, 25, 40];
      const unchecked = (o.payment || "").startsWith("transfer") && !o.paid && o.has_receipt;
      const noReceipt = (o.payment || "").startsWith("transfer") && !o.paid && !o.has_receipt;
      actions = noReceipt ? (o.source === "operator" ? '<button class="btn block sm" data-attach="' + o.id + '">📎 ' + S("ADD THE CALLER'S RECEIPT") + "</button>" :
          '<div class="kwait">' + S("Waiting for the receipt") + "</div>") + '<button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Reject") + "</button>" :
        '<div class="oc-eta"><small>' + S("ACCEPT · READY IN") + '</small><div class="eta-row">' + times.map((m) => '<button class="eta" data-act="accept" data-id="' + o.id + '" data-eta="' + m + '">' + m + "<small>" + S("min") + "</small></button>").join("") +
        '</div></div>' + (unchecked ? '<button class="ghost" data-act="receipt_ok" data-id="' + o.id + '">🧾 ' + S("Receipt OK") + "</button>" : "") +
        '<button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Reject") + "</button>";
    } else if (o.status === "accepted") {
      actions = '<button class="btn block sm" data-act="ready" data-id="' + o.id + '">' + S("MARK READY") + " <i>✓</i></button>";
    } else if (o.status === "ready") {
      // a delivery goes out from here: riders see it then, and one picks it up
      actions = o.fulfillment === "delivery" ? '<button class="btn block sm" data-act="out" data-id="' + o.id + '">' + S("OUT FOR DELIVERY") + " <i>→</i></button>" :
        '<button class="btn block sm" data-act="done" data-id="' + o.id + '">' + S(o.fulfillment === "dinein" ? "SERVED" : "PICKED UP") + " <i>✓</i></button>";
    } else if (o.status === "out_for_delivery") {
      // only the rider marks it delivered (the customer's code); the cashier confirms it after
      actions = '<div class="kwait">🛵 ' + (o.rider_id ? S("{who} is delivering it. They mark it delivered with the customer's code.", { who: esc(o.rider_name || S("The rider")) }) :
        S("Waiting for a rider to pick it up…")) + "</div>" +
        (o.may_finish ? '<button class="ghost" data-act="done" data-id="' + o.id + '" data-confirm="' + esc(S("Mark {code} delivered yourself? Only if the rider can't.", { code: o.code })) + '">' + S("Mark delivered myself") + "</button>" : "");
    } else if (o.status === "delivered" && o.fulfillment === "delivery" && !o.confirmed_by) {
      actions = '<div class="rider-done">✅ ' + S("{who} delivered it", { who: esc(o.rider_name || S("The rider")) }) + (o.done ? " · " + clock(o.done) : "") + "</div>" +
        '<button class="btn block sm" data-act="confirm" data-id="' + o.id + '">' + S("CONFIRM DELIVERED") + " <i>✓</i></button>";
    }
    const live = !["delivered", "rejected", "cancelled"].includes(o.status);
    return '<div class="oc' + (kFresh[o.id] && B.now - kFresh[o.id] < 25 ? " fresh" : "") + '">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + kind(o) + '<span class="ago">' + ago(o.created) + "</span></div>" +
      sourceTag(o) + schedTag(o) + itemsHtml(o) +
      '<div class="oc-meta"><div>👤 ' + esc(o.customer || S("Customer")) + " " + phoneLink(o.phone) + "</div>" +
      (o.fulfillment === "delivery" ? '<div>📍 ' + esc(cleanAddress(o.address)) + (o.km_from_shop != null ? ' <span class="muted">· ' + o.km_from_shop + " km</span>" : "") +
        ' <a class="mini" href="' + esc(navLink(o)) + '" data-open>' + S(o.lat != null ? "Pin" : "Map") + "</a></div>" : "") +
      "<div>" + payLine(o, true) + "</div>" + (o.status === "accepted" ? "<div>" + timerHtml(o) + "</div>" : "") + "</div>" +
      riderPicker(o) +
      (actions ? '<div class="oc-act">' + actions + "</div>" : "") +
      (o.rating || o.rider_rating ? '<div class="oc-meta">' + (o.rating ? S("Food") + " " + "⭐".repeat(o.rating) : "") + (o.rider_rating ? " · " + S("Rider") + " " + "⭐".repeat(o.rider_rating) : "") + "</div>" : "") +
      (o.feedback ? '<div class="oc-feedback">💬 “' + esc(o.feedback) + "”</div>" : "") +
      (o.status === "rejected" && o.reject_reason ? '<div class="oc-feedback">❌ ' + esc(o.reject_reason) + "</div>" : "") +
      '<div class="oc-foot">' + (o.drop_code && live && o.fulfillment === "delivery" ? '<span class="muted">🔐 ' + S("Code {c}", { c: esc(o.drop_code) }) + "</span>" : "<span></span>") +
      (!o.user_id ? "" : o.blocked ? '<span class="pay-tag warn">🚫 ' + S("Blocked") + "</span>" : '<button class="mini danger" data-block="' + o.user_id + '" data-name="' + esc(o.customer || "") + '">🚫 ' + S("Block") + "</button>") + "</div>" +
      "</div>";
  }

  // ---------------- operator: phone orders and every receipt ----------------
  function takerCard(o, checking) {
    let actions = "";
    if (checking && o.to_pass) {   // a customer's cash order: is it real? (call them if it looks wrong)
      actions = '<button class="btn block sm" data-act="pass" data-id="' + o.id + '">' + S("PASS ON") + " <i>→</i></button>" +
        '<button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Problem") + "</button>";
    } else if (checking && o.has_receipt && role === "operator") {
      // the operator opens the receipt and taps VERIFIED inside it; only then does APPROVE send it to the cashier
      actions = (o.verified ? '<div class="rc-verified">✓ ' + S("Receipt verified") + "</div>" :
        '<button class="btn block sm" data-receipt="' + o.id + '">🧾 ' + S("OPEN THE RECEIPT") + "</button>") +
        '<button class="' + (o.verified ? "btn block sm" : "ghost dim") + '" data-act="receipt_ok" data-id="' + o.id + '">' + S("APPROVE") + " <i>✓</i></button>" +
        '<button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Problem") + "</button>";
    } else if (checking && o.has_receipt) {
      actions = '<button class="btn block sm" data-act="receipt_ok" data-id="' + o.id + '">' + S("RECEIPT OK") + " <i>✓</i></button>" +
        '<button class="ghost danger" data-act="reject" data-id="' + o.id + '">' + S("Problem") + "</button>";
    } else if (checking && o.source === "operator" && role === "operator") {
      actions = '<button class="btn block sm" data-attach="' + o.id + '">📎 ' + S("ADD THE RECEIPT") + "</button>";
    } else if (checking) {
      actions = '<div class="kwait">' + S("Waiting for the customer to send the receipt") + "</div>";
    }
    if (role === "waiter" && o.status === "ready" && o.fulfillment === "dinein") actions = '<button class="btn block sm" data-act="done" data-id="' + o.id + '">' + S("SERVED") + " <i>✓</i></button>";
    // the caller changed their mind: the operator cancels a phone order until the cashier sends it to the kitchen
    if (role === "operator" && o.source === "operator" && o.status === "new")
      actions += '<button class="ghost danger" data-act="cancel" data-id="' + o.id + '" data-confirm="' + esc(S("Cancel {code}? Only if the caller asked.", { code: o.code })) + '">✕ ' + S("Cancel order") + "</button>";
    const rider = o.rider_name ? "<div>🛵 " + esc(o.rider_name) + "</div>" : "";
    const who = o.fulfillment !== "dinein" || (o.customer && !/^Table /.test(o.customer)) ? "<div>👤 " + esc(o.customer || S("Customer")) + " " + phoneLink(o.phone) + "</div>" : "";
    const tracked = !checking && role === "operator";   // the operator's own phone orders: where each one is
    return '<div class="oc' + (o.status === "ready" && role === "waiter" ? " ready-glow" : "") + (tracked ? " by-status s-" + o.status : "") + '"><div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + kind(o) + '<span class="ago">' + ago(o.created) + "</span></div>" +
      (tracked ? '<div class="status-say">' + esc(statusWords(o)) + "</div>" : sourceTag(o)) + itemsHtml(o) +
      '<div class="oc-meta">' + who + (o.fulfillment === "delivery" && o.address ? "<div>📍 " + esc(cleanAddress(o.address)) + "</div>" : "") + "<div>" + payLine(o) + "</div>" + rider +
      (o.status === "rejected" && o.reject_reason ? '<div class="oc-feedback">❌ ' + esc(o.reject_reason) + "</div>" : "") + "</div>" +
      (actions ? '<div class="oc-act">' + actions + "</div>" : "") + "</div>";
  }
  // in plain words, for the operator to read out to a caller who asks how their order is going
  function statusWords(o) {
    const at = (t) => (t ? " · " + clock(t) : "");
    switch (o.status) {
      case "new": return o.with_operator || o.to_pass || ((o.payment || "").startsWith("transfer") && !o.paid) ? "🧾 " + S("Payment being checked") : "⏳ " + S("Waiting for the cashier to accept");
      case "accepted": return "🍳 " + S("Being cooked") + (o.accepted && o.eta ? " · " + S("ready about {t}", { t: clock(o.accepted + o.eta * 60) }) : "");
      case "ready": return o.fulfillment === "delivery" ? "✅ " + S("Ready · going out for delivery soon") : o.fulfillment === "dinein" ? "✅ " + S("Ready to serve") : "✅ " + S("Ready: the caller can come pick it up") + at(o.ready);
      case "out_for_delivery": return o.rider_name ? "🛵 " + S("On the way with {who}", { who: o.rider_name }) + at(o.out) : "🛵 " + S("Sent out · a rider is picking it up");
      case "delivered": return "🎉 " + (o.fulfillment === "delivery" ? (o.rider_name ? S("Delivered by {who}", { who: o.rider_name }) : S("Delivered")) : S(o.fulfillment === "dinein" ? "Served" : "Picked up")) + at(o.done);
      case "rejected": return "❌ " + S("Rejected") + (o.reject_reason ? ": " + o.reject_reason : "");
      case "cancelled": return "🚫 " + S("Cancelled");
    }
    return o.status;
  }
  let opFind = "";
  function opMatches(o) {
    const q = opFind.trim().toLowerCase(); if (!q) return true;
    const digits = q.replace(/\D/g, "");
    return (o.code || "").toLowerCase().includes(q) || (o.customer || "").toLowerCase().includes(q) ||
      (digits.length >= 3 && (o.phone || "").replace(/\D/g, "").includes(digits));
  }
  function phoneOrderCards(list) {
    const shown = list.filter(opMatches);
    return shown.length ? shown.map((o) => takerCard(o, false)).join("") : '<div class="empty">' + (opFind ? S("No phone order matches “{q}”.", { q: esc(opFind) }) : S("The orders you take on the phone show here, with where they are.")) + "</div>";
  }
  function opCheck() { return B.orders.filter((o) => o.status === "new" && (o.to_pass || ((o.payment || "").startsWith("transfer") && !o.paid))).sort((a, b) => a.created - b.created); }
  function opPhoneOrders(check) { return B.orders.filter((o) => o.source === "operator" && !check.includes(o)).sort((a, b) => b.created - a.created); }
  function operatorView() {
    const s = B.stats || {};
    const check = opCheck();
    const mine = opPhoneOrders(check);
    return '<div class="stats"><div><small>' + S("TAKEN TODAY") + "</small><b>" + (s.taken || 0) + "</b></div><div><small>" + S("SALES") + "</small><b>" + money(s.sales || 0) +
      "</b></div><div><small>" + S("TO CHECK") + "</small><b>" + (s.to_check || 0) + "</b></div></div>" +
      (B.shop_open ? "" : '<div class="closed">😴 ' + S("The shop is CLOSED: no orders can go in.") + "</div>") +
      '<div class="take-wrap"><button class="btn block take-btn" data-take="phone">📞 ' + S("NEW PHONE ORDER") + " <i>→</i></button></div>" +
      '<div class="sub-h">🧾 ' + S("ORDERS TO CHECK") + " · " + check.length + "</div>" +
      (check.length ? check.map((o) => takerCard(o, true)).join("") : '<div class="empty">' + S("Nothing waiting. New receipts and cash orders come here and to your Telegram chat.") + "</div>") +
      '<div class="sub-h">📞 ' + S("PHONE ORDERS TODAY") + " · " + mine.length + "</div>" +
      (mine.length > 2 || opFind ? '<input class="field op-find" id="op-find" type="search" placeholder="🔎 ' + esc(S("Caller's name, phone or order code")) + '" value="' + esc(opFind) + '">' : "") +
      '<div id="op-list">' + phoneOrderCards(mine) + "</div>" +
      '<div style="height:40px"></div>';
  }
  // ---------------- waiter: table orders ----------------
  function waiterView() {
    const s = B.stats || {};
    const open = B.orders.filter((o) => !["delivered", "rejected", "cancelled"].includes(o.status));
    const ready = open.filter((o) => o.status === "ready"), rest = open.filter((o) => o.status !== "ready").sort((a, b) => a.created - b.created);
    const done = B.orders.filter((o) => !open.includes(o)).sort((a, b) => b.created - a.created).slice(0, 15);
    return '<div class="stats"><div><small>' + S("TAKEN TODAY") + "</small><b>" + (s.taken || 0) + "</b></div><div><small>" + S("SALES") + "</small><b>" + money(s.sales || 0) +
      "</b></div><div><small>" + S("TO SERVE") + "</small><b>" + ready.length + "</b></div></div>" +
      (B.shop_open ? "" : '<div class="closed">😴 ' + S("The shop is CLOSED: no orders can go in.") + "</div>") +
      '<div class="take-wrap"><button class="btn block take-btn" data-take="table">🍽 ' + S("NEW TABLE ORDER") + " <i>→</i></button></div>" +
      (ready.length ? '<div class="sub-h">✅ ' + S("READY TO SERVE") + " · " + ready.length + "</div>" + ready.map((o) => takerCard(o, false)).join("") : "") +
      '<div class="sub-h">🍳 ' + S("IN THE KITCHEN") + " · " + rest.length + "</div>" +
      (rest.length ? rest.map((o) => takerCard(o, false)).join("") : '<div class="empty">' + S("Orders you send show here until they're served.") + "</div>") +
      (done.length ? '<div class="sub-h">' + S("EARLIER TODAY") + "</div>" + done.map((o) => takerCard(o, false)).join("") : "") +
      '<div style="height:40px"></div>';
  }

  // ---------------- kitchen ----------------
  // A kitchen display: COMING IN (the cashier hasn't accepted yet: a heads-up, no button) → COOKING
  // (with the timer and a big READY button) → READY (waiting for the rider or the customer).
  // Three columns on a tablet or TV, one list on a phone. A sound and a flash when a ticket arrives.
  function kitchen() {
    kitchenAlerts();
    const due = (o) => (o.accepted || o.created) + (o.eta || 0) * 60;
    const coming = B.orders.filter((o) => o.status === "new").sort((a, b) => a.created - b.created);
    const cooking = B.orders.filter((o) => o.status === "accepted").sort((a, b) => due(a) - due(b));
    const ready = B.orders.filter((o) => o.status === "ready").sort((a, b) => (a.ready || 0) - (b.ready || 0));
    const gone = B.orders.filter((o) => o.status === "out_for_delivery" || o.status === "delivered");
    const s = B.stats || {};
    const col = (cls, title, n, inner, empty) => '<section class="kcol ' + cls + '"><div class="kcol-h"><b>' + title + "</b><span>" + n + "</span></div>" +
      (inner || '<div class="kempty">' + empty + "</div>") + "</section>";
    const tick = (o, extra, act) => '<div class="oc ticket' + extra + (kFresh[o.id] && B.now - kFresh[o.id] < 25 ? " fresh" : "") + '">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + kind(o) + (o.status === "accepted" ? timerHtml(o) : '<span class="ago">' + ago(o.created) + "</span>") + "</div>" +
      schedTag(o) + itemsHtml(o, o.status === "accepted") + act + "</div>";
    return '<div class="kbar"><div class="kstats">' +
        "<span><small>COOKED TODAY</small><b>" + (s.cooked || 0) + "</b></span>" +
        (s.typical_minutes != null ? "<span><small>TYPICAL</small><b>" + s.typical_minutes + " min</b></span>" : "") +
        (s.later ? "<span><small>FOR LATER</small><b>" + s.later + "</b></span>" : "") + "</div>" +
        '<div class="kbtns"><button class="mini' + (kSoundOn() ? " on" : "") + '" data-ksound>' + (kSoundOn() ? (kAudioReady() ? "🔔 Sound on" : "🔔 Tap to allow sound") : "🔕 Sound off") + "</button>" +
        (canFull() ? '<button class="mini" data-kfull>⛶ Full screen</button>' : "") + "</div></div>" +
      '<div class="kds">' +
        col("k-coming", "COMING IN", coming.length, coming.map((o) => tick(o, " faded-soft", '<div class="kwait">Waiting for the cashier to accept</div>')).join(""), "No new orders") +
        col("k-cook", "COOKING", cooking.length, cooking.map((o) => tick(o, "", '<div class="oc-act"><button class="btn block" data-act="ready" data-id="' + o.id + '">READY <i>✓</i></button></div>')).join(""),
          '<span class="em">🍳</span>Nothing to cook right now.<br><small>Orders appear here once the cashier accepts them.</small>') +
        col("k-ready", "READY", ready.length, ready.map((o) => tick(o, "", '<div class="kwait">' + (o.fulfillment === "delivery" ? (o.rider_name ? "🛵 " + esc(o.rider_name) + " is coming" : "🛵 Waiting for a rider") : o.fulfillment === "dinein" ? "🍽 The waiter serves table " + esc(o.table || "") : "🏃 Waiting for the customer") + "</div>")).join("") +
          (gone.length ? '<div class="kgone">Sent out in the last hour: ' + gone.map((o) => esc(o.code)).join(", ") + "</div>" : ""), "Nothing waiting") +
      "</div>";
  }
  // new tickets: sound + vibration + a flash (not on the first look, so opening the screen is quiet)
  const kFresh = {};
  let kSeen = null;
  function kitchenAlerts() {
    const now = B.now, cook = B.orders.filter((o) => o.status === "accepted"), coming = B.orders.filter((o) => o.status === "new");
    const ids = new Set(B.orders.map((o) => o.status + ":" + o.id));
    if (kSeen) {
      const newCook = cook.filter((o) => !kSeen.has("accepted:" + o.id)), newComing = coming.filter((o) => !kSeen.has("new:" + o.id));
      newCook.concat(newComing).forEach((o) => { kFresh[o.id] = now; });
      if (newCook.length) { beep([880, 660, 880], 0.18); haptic("ok"); if (navigator.vibrate) navigator.vibrate([200, 100, 200]); toast("🔔 New ticket: " + newCook.map((o) => o.code).join(", ")); }
      else if (newComing.length) beep([660], 0.12);
    }
    kSeen = ids;
  }
  let kAudio = null;
  const kSoundOn = () => store.get("gh_ksound") !== "0";
  const kAudioReady = () => !!kAudio && kAudio.state === "running";
  function unlockAudio() {   // browsers only allow sound after a tap
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!kAudio) kAudio = new AC();
      if (kAudio.state !== "running") kAudio.resume().then(() => { lastSig = ""; paint(); }).catch(() => {});
    } catch (e) { /* no sound on this device */ }
  }
  function beep(notes, len) {
    if (!kSoundOn() || !kAudioReady()) return;
    notes.forEach((f, i) => {
      const t0 = kAudio.currentTime + i * (len + 0.06), osc = kAudio.createOscillator(), g = kAudio.createGain();
      osc.type = "sine"; osc.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(0.6, t0 + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t0 + len);
      osc.connect(g); g.connect(kAudio.destination); osc.start(t0); osc.stop(t0 + len + 0.02);
    });
  }
  // keep a kitchen tablet's screen on while the board is open
  let kLock = null;
  async function keepAwake() {
    if ((role !== "kitchen" && role !== "admin") || G._view !== "staff" || document.hidden || kLock) return;
    try { kLock = await navigator.wakeLock.request("screen"); kLock.addEventListener("release", () => { kLock = null; }); } catch (e) { kLock = null; }
  }
  const canFull = () => !!(tg && tg.requestFullscreen && tg.isVersionAtLeast && tg.isVersionAtLeast("8.0") && !tg.isFullscreen);

  // ---------------- rider ----------------
  function rider() {
    // the server sends only deliveries the cashier has sent out: mine, and open ones (on duty) to pick up
    const mine = B.orders.filter((o) => o.rider_id && o.status === "out_for_delivery");
    const open = B.orders.filter((o) => !o.rider_id);
    const doneToday = B.stats || {};
    const onRoad = mine.some((o) => o.status === "out_for_delivery");
    if (onRoad && !sharing() && !gpsError) startGps();                // heading out: share automatically
    if (!mine.length && sharing() && !store.get("gh_gps_keep")) stopGps();  // nothing left to deliver
    const pinned = mine.filter((o) => o.lat != null);
    const cash = B.cash || { amount: 0, orders: 0 };
    return '<div class="card duty' + (B.on_duty ? " on" : "") + '"><div class="row-between"><div><b>' + (B.on_duty ? "🟢 " + S("On duty") : "⚪️ " + S("Off duty")) + '</b><div class="hint">' +
        S(B.on_duty ? "Orders the cashier sends out come to you: pick one up." : "You won't get new jobs. Switch on when you're ready.") + "</div></div>" +
        '<button class="toggle' + (B.on_duty ? " on" : "") + '" data-duty="' + (B.on_duty ? 0 : 1) + '" aria-pressed="' + !!B.on_duty + '" aria-label="' + S("On duty") + '"><i></i></button></div></div>' +
      gpsCard(mine.length > 0) +
      (pinned.length ? '<div class="card map-card"><div id="rider-slot" class="map-slot"></div></div>' : "") +
      '<div class="stats"><div><small>' + S("DELIVERED TODAY") + "</small><b>" + (doneToday.delivered || 0) + "</b></div><div><small>" + S("CASH IN HAND") + "</small><b>" + money(cash.amount) + "</b></div></div>" +
      (cash.amount ? '<p class="hint" style="margin:-4px 18px 10px">' + S(cash.orders > 1 ? "{n} cash orders not handed over yet. Give it to the cashier; they confirm it in their app." : "{n} cash order not handed over yet. Give it to the cashier; they confirm it in their app.", { n: cash.orders }) + "</p>" : "") +
      (B.phone ? "" : '<div class="card"><h3>' + S("Your phone number") + '</h3><p class="hint" style="margin:0 0 8px">' + S("Customers see it once you take their order, so they can call you.") + '</p><input class="field" id="my-phone" inputmode="tel" placeholder="09…"><button class="btn block sm" style="margin-top:10px" data-savephone>' + S("SAVE") + " <i>✓</i></button></div>") +
      '<div class="sub-h">' + S("MY DELIVERIES") + "</div>" +
      (mine.length ? mine.map((o) => riderCard(o, true)).join("") : '<div class="empty">' + S("Nothing to deliver right now. Pick one up below.") + "</div>") +
      '<div class="sub-h">' + S("OUT FOR DELIVERY · PICK ONE UP") + "</div>" +
      (open.length ? open.map((o) => riderCard(o, false)).join("") : '<div class="empty">' + S(B.on_duty ? "Nothing waiting. When the cashier sends an order out, it shows here and in your Telegram." : "Switch On duty to see orders going out.") + "</div>") + '<div style="height:40px"></div>';
  }
  function riderCard(o, mine) {
    let action = "";
    if (!mine) action = '<button class="btn block sm" data-act="take" data-id="' + o.id + '">' + S("I'LL TAKE IT · PICK UP") + " <i>→</i></button>";
    else if (o.status === "out_for_delivery") action = '<button class="btn block sm" data-deliver="' + o.id + '">' + S(o.needs_code === false ? "DELIVERED" : "DELIVERED · ENTER CODE") + " <i>✓</i></button>";
    return '<div class="oc rider-job' + (mine ? " mine" : "") + '">' +
      '<div class="oc-h"><b class="code">' + esc(o.code) + "</b>" + statusPill(o) + '<span class="ago">' + ago(o.created) + "</span></div>" + schedTag(o) +
      '<div class="addr-big">📍 ' + esc(cleanAddress(o.address)) + "</div>" +
      (o.km_from_me != null ? '<div class="hint">' + S("{km} from you", { km: G.kmText(o.km_from_me) }) + "</div>" : "") +
      '<div class="rj-btns"><a class="mini nav" href="' + esc(navLink(o)) + '" data-open>🧭 ' + S(o.lat != null ? "Navigate" : "Find on map") + "</a>" + phoneLink(o.phone, "📞 " + S("Call {name}", { name: esc((o.customer || S("customer")).split(" ")[0]) })) + "</div>" +
      '<div class="oc-meta"><div>' + (o.payment === "cash" ? '<span class="pay-tag cash">💵 ' + S("Collect {x}", { x: money(o.total) }) + "</span>" : '<span class="pay-tag ok">' + S("Paid ✓ nothing to collect") + "</span>") + "</div></div>" +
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
      (riders.length ? '<div class="card list">' + riders.map((r) => '<div class="li wrap"><span><b>' + (r.on_duty ? "🟢 " : "⚪️ ") + esc(r.name) + '</b><br><small class="muted">' +
        (r.on_duty ? (r.busy ? r.busy + " active job" + (r.busy > 1 ? "s" : "") : "free") : "off duty") + " · " + (r.pos ? "📍 " + seen(r.pos.at) : "location off") +
        (r.cash && r.cash.amount ? ' · <b class="cash-due">💵 holds ' + money(r.cash.amount) + "</b>" : "") + "</small></span>" +
        '<span class="li-btns">' + (r.pos ? '<button class="mini" data-focus="' + r.id + '">Show</button>' : "") + phoneLink(r.phone, "📞") +
        (r.cash && r.cash.amount ? '<button class="mini" data-cash="' + r.id + '" data-amount="' + money(r.cash.amount) + '" data-name="' + esc(r.name) + '">Received ✓</button>' : "") + "</span></div>").join("") + "</div>" :
        '<div class="empty">No riders yet. Invite one in Team.</div>') +
      (unpinned ? '<p class="hint" style="margin:12px 18px">' + unpinned + " active deliver" + (unpinned > 1 ? "ies have" : "y has") + " no map pin (the customer typed the address).</p>" : "") +
      '<div style="height:40px"></div>';
  }
  async function drawFleet() {
    const m = await G.mountMap("fleet-slot", "fleet", B.shop ? [B.shop.lat, B.shop.lon] : G.JIMMA, 14);
    if (!m) return;
    const pts = [];
    if (B.shop) { G.mark(m, "shop", [B.shop.lat, B.shop.lon], "shop", '<img src="/assets/logo-192.webp" alt="">'); pts.push([B.shop.lat, B.shop.lon]); }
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
  function gpsState(text) { const el = document.getElementById("gps-state"); if (el) el.textContent = text; }
  function sendFix(p) {
    lastFix = p; gpsError = "";
    const now = Date.now();
    if (now - lastSent < 8000) return;
    lastSent = now;
    // say "sent" only once the server has it
    api("/api/staff/location", { lat: p.lat, lon: p.lon, accuracy: p.accuracy, heading: p.heading })
      .then(() => gpsState(S("Live · sent just now")))
      .catch((e) => { lastSent = 0; gpsState(S("Not sent: {why}", { why: e.message })); });
  }
  function startGps() {
    if (watchId != null || pollId != null) return;
    gpsError = "";
    if (navigator.geolocation && navigator.geolocation.watchPosition) {
      watchId = navigator.geolocation.watchPosition(
        (p) => sendFix({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, heading: p.coords.heading }),
        (e) => {
          if (e.code === 1) { stopGps(); gpsError = S("Location is blocked. Allow it for Telegram in your phone settings."); lastSig = ""; paint(); }
          else { gpsError = S(e.code === 3 ? "No GPS fix yet. Still trying… (go outside or near a window)" : "Can't get your location right now. Still trying…"); gpsState(gpsError); }
        }, { enableHighAccuracy: true, maximumAge: 15000, timeout: 20000 });
    } else {
      const tick = () => G.locate().then(sendFix).catch((e) => { gpsError = e.message; });
      tick(); pollId = setInterval(tick, 10000);
    }
    store.set("gh_gps", "1");
  }
  function stopGps() {
    if (watchId != null && navigator.geolocation) navigator.geolocation.clearWatch(watchId);
    clearInterval(pollId); watchId = null; pollId = null;
    store.remove("gh_gps");
  }
  const sharing = () => watchId != null || pollId != null;
  // Where am I for the customer? The app's GPS works while this screen is open; a Telegram live location
  // (shared once in the bot chat, for the whole shift) keeps going with the phone in a pocket.
  let guideOpen = false;
  const liveOn = () => !!(B.live_until && B.live_until > B.now);
  function gpsCard(active) {
    const fresh = B.me && B.now - B.me.at < 120;
    const live = liveOn(), on = live || sharing() || fresh;
    const head = live ? "✅ " + S("Customers can follow you") : sharing() ? "📡 " + S("Customers see you while this app is open") : on ? "📡 " + S("Location received") : active ? "⚠️ " + S("Customers can't see you") : "📍 " + S("Location is off");
    const appLine = sharing() ? (lastFix ? S("On") + " · ±" + Math.round(lastFix.accuracy || 0) + " m" : S("Finding you…")) : gpsError ? S("Blocked") : S("Off");
    const rows = '<div class="gps-rows">' +
      "<div><span>✈️ " + S("Telegram live location") + '</span><b class="' + (live ? "ok" : "") + '">' + (live ? S("On · until {t}", { t: clock(B.live_until) }) : S("Off")) + "</b></div>" +
      "<div><span>📱 " + S("This app's GPS") + '</span><b class="' + (sharing() ? "ok" : "") + '">' + esc(appLine) + "</b>" +
        (sharing() ? '<button class="mini" data-gps="off">' + S("Stop") + "</button>" : '<button class="mini" data-gps="on">' + S("Turn on") + "</button>") + "</div></div>" +
      // what the GPS is doing right now (sent, still searching, blocked…); not needed while Telegram shares
      '<p class="hint gps-note" id="gps-state">' + (live ? "" : esc(gpsError)) + "</p>";
    const steps = '<ol class="gps-steps">' +
      "<li>" + S("Tap <b>Open bot chat</b> below.") + "</li>" +
      "<li>" + S("Tap <b>📎</b> (the paper clip) → <b>Location</b>.") + "</li>" +
      "<li>" + S("Tap <b>Share My Live Location</b> → choose <b>8 hours</b> (your whole shift).") + "</li>" +
      "<li>" + S("Come back here: it shows <b>On</b>. Your phone can go in your pocket.") + "</li></ol>" +
      '<button class="btn block sm" data-openbot>💬 ' + S("OPEN BOT CHAT") + " <i>→</i></button>" +
      '<p class="hint" style="margin:8px 0 0">' + S("Only the customers you're delivering to and the managers see where you are.") + "</p>";
    const guide = live ? '<p class="hint" style="margin:8px 0 0">' + S("All set for this shift. When you finish, open the bot chat and tap <b>Stop sharing</b> on your location.") + "</p>"
      : (active || guideOpen) ? '<div class="gps-guide">' + steps + "</div>"
      : '<button class="linkish" data-guide>' + S("How do customers follow me?") + " →</button>";
    return '<div class="card gps' + (on ? " on" : "") + (!live && (active || guideOpen) ? " nudge" : "") + '" id="gps-card"><b>' + head + "</b>" + rows + guide + "</div>";
  }
  async function drawRider() {
    const mine = B.orders.filter((o) => o.rider_id && !["delivered", "rejected", "cancelled"].includes(o.status) && o.lat != null);
    const m = await G.mountMap("rider-slot", "rider", B.me ? [B.me.lat, B.me.lon] : B.shop ? [B.shop.lat, B.shop.lon] : G.JIMMA, 14);
    if (!m) return;
    const pts = [];
    if (B.shop) { G.mark(m, "shop", [B.shop.lat, B.shop.lon], "shop", '<img src="/assets/logo-192.webp" alt="">'); pts.push([B.shop.lat, B.shop.lon]); }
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
    if (!edits) { api("/api/staff/menu-edit", {}).then((r) => { edits = r; lastSig = ""; paint(); }).catch((e) => toast(e.message)); }
    const ed = Object.fromEntries(((edits && edits.items) || []).map((x) => [x.id, x]));
    const hidden = ((edits && edits.items) || []).filter((x) => x.hidden);
    const tag = (i) => { const e = ed[i.id]; if (!e) return ""; const changed = e.new_price || (e.variants || []).some((v) => v.new_price); return (e.custom ? ' <small class="tag-new">EXTRA</small>' : "") + (changed ? ' <small class="tag-new">PRICE ' + money(i.price || (i.variants[0] || {}).price) + "</small>" : ""); };
    const html = '<div class="card"><div class="row-between"><div><b>Taking orders</b><div class="hint">' + (B.shop_open ? "Customers can order now." : "Closed: customers can look but not order.") + '</div></div>' +
      '<button class="toggle' + (B.shop_open ? " on" : "") + '" data-shop="' + (B.shop_open ? 0 : 1) + '" aria-pressed="' + !!B.shop_open + '" aria-label="Taking orders"><i></i></button></div></div>' +
      '<div class="rj-btns" style="margin:0 16px"><button class="mini" data-adddish>＋ Add a dish</button></div>' +
      '<label class="search">🔎<input id="menu-q" placeholder="Find a dish…" aria-label="Find a dish" value="' + esc(menuQuery) + '" autocomplete="off"></label>' +
      '<div class="hint" style="margin:10px 18px 0">Switch off what ran out today. ✏️ changes the price or hides a dish (the website menu stays as it is).</div>' +
      M.categories.map((c) => {
        const its = M.items.filter((i) => i.category === c.id);
        if (!its.length) return "";
        return '<div class="mgroup"><div class="sub-h">' + esc(c.emoji) + " " + esc(c.name.toUpperCase()) + "</div><div class=\"card list\">" + its.map((i) =>
          '<div class="li" data-name="' + esc(i.name.toLowerCase()) + '"><span class="' + (out.has(i.id) ? "struck" : "") + '">' + esc(i.name) + tag(i) + '<br><small class="muted">' + money(i.price != null ? i.price : (i.variants[0] || {}).price) + "</small></span>" +
          '<span class="li-btns"><button class="mini" data-editdish="' + esc(i.id) + '" aria-label="Edit ' + esc(i.name) + '">✏️</button><button class="toggle' + (out.has(i.id) ? "" : " on") + '" data-soldout="' + esc(i.id) + '" data-val="' + (out.has(i.id) ? 0 : 1) + '" aria-pressed="' + !out.has(i.id) + '" aria-label="' + esc(i.name) + ' available today"><i></i></button></span></div>').join("") + "</div></div>";
      }).join("") +
      (hidden.length ? '<div class="mgroup"><div class="sub-h">HIDDEN FROM THE MENU</div><div class="card list">' + hidden.map((x) => '<div class="li" data-name="' + esc(x.name.toLowerCase()) + '"><span class="struck">' + esc(x.name) + '</span><button class="mini" data-unhide="' + esc(x.id) + '">Show again</button></div>').join("") + "</div></div>" : "") +
      '<div class="empty" id="menu-none" hidden>No dish matches.</div><div style="height:40px"></div>';
    return html;
  }
  // the dish search shows / hides rows in place: the input is never rebuilt
  function filterStaffMenu() {
    const q = menuQuery.trim().toLowerCase();
    let any = false;
    document.querySelectorAll("#staff-body .mgroup").forEach((g) => {
      let n = 0;
      g.querySelectorAll(".li").forEach((li) => { const ok = !q || (li.dataset.name || "").includes(q); li.hidden = !ok; if (ok) n++; });
      g.hidden = !n; if (n) any = true;
    });
    const none = $("#menu-none"); if (none) none.hidden = any || !q;
  }

  // ---------------- managers: team ----------------
  // the owner can look at every job's screen, as that person sees it now
  const SCREENS = [["admin", "🧾 Cashier"], ["operator", "📞 Operator"], ["kitchen", "🍳 Kitchen"], ["rider", "🛵 Rider"], ["waiter", "🍽 Waiter"]];
  function screenChips() {
    return '<div class="inv-row">' + SCREENS.map(([r, label]) => '<button class="chip' + (viewAs === r ? " on" : "") + '" data-viewas="' + r + '">' + label + "</button>").join("") + "</div>";
  }
  function teamTab() {
    if (!team) { loadTeam(); return '<div class="empty">Loading…</div>'; }
    const labels = { admin: "🧾 Cashier", operator: "📞 Operator", waiter: "🍽 Waiter", kitchen: "🍳 Kitchen", rider: "🛵 Rider" };
    const bot = G.menu().bot_username;
    const apps = team.applications || [];
    for (const a of apps) if (a.photo && !photos[a.id]) loadPhoto(a.id);
    return (apps.length ? '<div class="sub-h">RIDER APPLICATIONS · ' + apps.length + "</div>" + apps.map((a) => '<div class="oc app-card">' +
        '<div class="app-row">' + (a.photo ? '<img class="app-photo" ' + (photos[a.id] ? 'src="' + photos[a.id] + '"' : "") + ' alt="">' : '<div class="app-photo none">🛵</div>') +
        "<div><b>" + esc(a.name) + "</b>" + (a.username ? ' <small class="muted">@' + esc(a.username) + "</small>" : "") + "<br>" + phoneLink(a.phone) + ' <small class="pay-tag ok">✓ own number</small><br><small>' + esc(a.vehicle) + (a.plate ? " · " + esc(a.plate) : "") + " · applied " + ago(a.at) + " ago</small></div></div>" +
        '<div class="oc-act"><button class="btn block sm" data-app="' + a.id + '" data-ok="1">APPROVE <i>✓</i></button><button class="ghost danger" data-app="' + a.id + '" data-ok="0">Reject</button></div></div>').join("") : "") +
      (bot ? '<div class="card"><h3>Find riders</h3><p class="hint" style="margin:0 0 10px">Share this link in your channel. Riders sign up with their own Telegram phone number, and you approve them here.</p><code class="inv-code">https://t.me/' + esc(bot) + '?startapp=rider</code><div class="rj-btns"><button class="mini" data-share="https://t.me/' + esc(bot) + '?startapp=rider" data-text="Ride with GREEN HOUSE 🛵 Sign up here:">📤 Share</button><button class="mini" data-copy="https://t.me/' + esc(bot) + '?startapp=rider">⧉ Copy</button></div></div>' : "") +
      '<div class="card"><h3>Invite someone</h3><p class="hint" style="margin:0 0 10px">Each link works once, for one person, for 7 days. They open it, tap Start, and they\'re in.</p>' +
      '<div class="inv-row">' + team.can_invite.map((r) => '<button class="chip" data-invite="' + r + '">+ ' + labels[r] + "</button>").join("") + "</div>" +
      (invite ? '<div class="inv-link"><small>' + esc(labels[invite.role]) + ' invite</small><code>' + esc(invite.link) + '</code><div class="rj-btns"><button class="mini" data-share="' + esc(invite.link) +
        '">📤 Send in Telegram</button><button class="mini" data-copy="' + esc(invite.link) + '">⧉ Copy</button></div></div>' : "") + "</div>" +
      '<div class="card"><h3>See their screens</h3><p class="hint" style="margin:0 0 10px">What each job sees right now, live. Look only: nothing you tap there changes an order.</p>' + screenChips() + "</div>" +
      '<div class="sub-h">THE TEAM · ' + team.members.length + "</div>" +
      '<div class="card list">' + team.members.map((m) => '<div class="li"><span><b>' + esc(m.name || "Owner") + "</b>" + (m.username ? ' <small class="muted">@' + esc(m.username) + "</small>" : "") +
        "<br><small class=\"muted\">" + esc(ROLE_LABEL[m.role] || m.role) + (m.role === "rider" ? (m.on_duty ? " · 🟢 on duty" : " · ⚪️ off duty") : "") + (m.phone ? " · " + esc(m.phone) : "") + (m.plate ? " · " + esc(m.plate) : "") + "</small></span>" +
        (m.fixed ? "" : '<button class="mini danger" data-remove="' + m.id + '" data-name="' + esc(m.name) + '">Remove</button>') + "</div>").join("") + "</div>" +
      ((team.blocked || []).length ? '<div class="sub-h">BLOCKED CUSTOMERS</div><div class="card list">' + team.blocked.map((b) => '<div class="li"><span><b>' + esc(b.name || "Customer") + '</b><br><small class="muted">id ' + b.id + "</small></span>" +
        '<button class="mini" data-unblock="' + b.id + '">Unblock</button></div>').join("") + "</div>" : "") +
      '<p class="hint" style="margin:14px 18px">Owners are set once in the hosting settings (OWNER_IDS). Anyone can send /myid to the bot to see their number.</p><div style="height:40px"></div>';
  }
  async function loadPhoto(id) {
    photos[id] = "";
    try {
      const blob = await G.fetchBlob("/api/staff/photo", { id });
      photos[id] = URL.createObjectURL(blob); lastSig = ""; paint();
    } catch (e) { /* no photo */ }
  }
  // free the applicants' photos when the team page closes
  function dropPhotos() { for (const k of Object.keys(photos)) { if (photos[k]) URL.revokeObjectURL(photos[k]); delete photos[k]; } }

  // ---------------- managers: reports ----------------
  function reportsTab() {
    if (!report || report.days !== reportDays) { loadReport(); }
    const r = report && report.days === reportDays ? report : null;
    const seg = '<div class="seg staff-tabs" style="margin-top:12px">' + [[1, "Today"], [7, "7 days"], [30, "30 days"]].map(([d, t]) => '<button data-days="' + d + '" class="' + (reportDays === d ? "on" : "") + '">' + t + "</button>").join("") + "</div>";
    if (!r) return seg + '<div class="empty">Loading…</div>';
    const max = Math.max(1, ...r.per_day.map((d) => d.sales));
    return seg +
      '<div class="stats"><div><small>ORDERS</small><b>' + r.orders + "</b></div><div><small>SALES</small><b>" + money(r.sales) + "</b></div><div><small>AVG ORDER</small><b>" + money(r.avg_order) + "</b></div></div>" +
      '<div class="stats"><div><small>TO DOOR</small><b>' + (r.avg_delivery_min != null ? r.avg_delivery_min + " min" : "–") + "</b></div><div><small>RATING</small><b>" + (r.rating != null ? r.rating + " ⭐" : "–") + "</b></div><div><small>REJ · CANC</small><b>" + r.rejected + " · " + r.cancelled + "</b></div></div>" +
      (r.per_day.length > 1 ? '<div class="card"><h3>Sales by day</h3><div class="bars">' + r.per_day.map((d) => '<div class="bar" title="' + esc(d.day) + '"><i style="height:' + Math.max(3, Math.round(d.sales / max * 100)) + '%"></i><small>' + esc(d.day.slice(8)) + "</small></div>").join("") + "</div></div>" : "") +
      '<div class="sub-h">TOP DISHES</div><div class="card list">' + (r.top.length ? r.top.map((t, n) => '<div class="li"><span>' + (n + 1) + ". " + esc(t.name) + '</span><span class="muted">' + t.qty + " · " + money(t.sales) + "</span></div>").join("") : '<div class="li"><span class="muted">No orders yet</span></div>') + "</div>" +
      '<div class="sub-h">RIDERS</div><div class="card list">' + (r.riders.length ? r.riders.map((x) => '<div class="li"><span><b>' + esc(x.name) + '</b><br><small class="muted">' + x.deliveries + " deliveries" + (x.avg_min != null ? " · " + x.avg_min + " min door to door" : "") + (x.rating != null ? " · " + x.rating + "⭐" : "") + '</small></span><span class="muted">💵 ' + money(x.cash) + "</span></div>").join("") : '<div class="li"><span class="muted">No deliveries yet</span></div>') + "</div>" +
      (r.payments.length ? '<div class="sub-h">PAID WITH</div><div class="card list">' + r.payments.map((x) => '<div class="li"><span>' + esc({ cash: "💵 Cash", chapa: "✅ Online (Chapa)", card: "💳 Card" }[x.method] || "📱 " + x.method) + '</span><span class="muted">' + money(x.total) + "</span></div>").join("") + "</div>" : "") +
      ((r.handovers || []).length ? '<div class="sub-h">CASH HANDED OVER</div><div class="card list">' + r.handovers.map((h) => '<div class="li"><span>' + esc(riderName(h.rider_id)) + '<br><small class="muted">' + esc(whenText(h.at)) + '</small></span><span class="muted">' + money(h.amount) + "</span></div>").join("") + "</div>" : "") +
      (r.discounts ? '<p class="hint" style="margin:10px 18px">Promo codes and loyalty rewards gave ' + money(r.discounts) + " off.</p>" : "") +
      '<div class="rj-btns" style="margin:14px 16px"><button class="btn block sm" data-csv>📄 SEND ME THE ORDERS (CSV) <i>→</i></button></div>' +
      '<p class="hint" style="margin:0 18px">The file comes to your Telegram chat. It opens in Excel or Google Sheets. Owners also get a summary in the chat every night after closing.</p><div style="height:40px"></div>';
  }
  // ---------------- one day, order by order ----------------
  async function loadSheet() {
    const b = sheetBack;
    try { const r = await api("/api/staff/day", { back: b }); if (b === sheetBack) { sheet = r; lastSig = ""; paint(); } } catch (e) { toast(e.message); }
  }
  function sheetReady() {
    if (sheet && sheet.back === sheetBack) return sheet;
    if (!sheet || !sheet.loading) { sheet = { loading: true, back: -1 }; loadSheet(); }
    return null;
  }
  function dayPicker(s) {
    const loc = { en: "en-GB", am: "am-ET", om: "om-ET" }[LNG()] || "en-GB";
    let label = "…";
    if (sheetBack === 0) label = S("Today");
    else if (sheetBack === 1) label = S("Yesterday");
    else if (s) { try { label = new Date(s.day + "T12:00:00Z").toLocaleDateString(loc, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }); } catch (e) { label = s.day; } }
    return '<div class="daypick"><button class="mini" data-dayback="1" aria-label="' + S("Day before") + '">‹</button><b>' + esc(label) + (s && sheetBack <= 1 ? ' <small class="muted">' + esc(s.day.slice(8)) + "/" + esc(s.day.slice(5, 7)) + "</small>" : "") + "</b>" +
      '<button class="mini" data-dayback="-1" aria-label="' + S("Day after") + '"' + (sheetBack === 0 ? " disabled" : "") + '>›</button><button class="mini" data-dayreload aria-label="' + S("Reload") + '">↻</button></div>';
  }
  const PAY = (p) => p === "cash" ? "💵 " + S("Cash") : p === "chapa" || p === "card" ? "✅ " + S("Online") : "📱 " + ((p || "").split(":")[1] || S("Transfer"));
  const STATUS = { new: "Waiting", accepted: "Cooking", ready: "Ready", out_for_delivery: "On the way", rejected: "Rejected", cancelled: "Cancelled" };
  function doneWord(kind) { return S(kind === "pickup" ? "Picked up" : kind === "dinein" ? "Served" : "Delivered"); }
  // the cashier and the owner: the day's money, a line per rider, and every order with who did what
  function salesTab() {
    const s = sheetReady();
    if (!s) return dayPicker(null) + '<div class="empty">' + S("Loading…") + "</div>";
    const riders = s.riders.length ? s.riders.map((r) => {
      const left = r.cash - r.handed;
      return '<div class="li wrap"><span><b>🛵 ' + esc(r.name) + '</b><br><small class="muted">' + S(r.deliveries === 1 ? "{n} delivery" : "{n} deliveries", { n: r.deliveries }) + " · " + money(r.sales) + "</small></span>" +
        '<span class="right"><small class="muted">' + S("cash") + "</small> <b>" + money(r.cash) + '</b><br><small class="' + (left ? "cash-due" : "muted") + '">' + (r.cash ? (left ? S("{x} still with the rider", { x: money(left) }) : "✓ " + S("all handed in")) : S("no cash")) + "</small></span></div>";
    }).join("") : '<div class="li"><span class="muted">' + S("No deliveries finished this day.") + "</span></div>";
    const rows = s.orders.length ? s.orders.map((o) => {
      const fin = o.status === "delivered";
      const who = o.kind === "delivery" ? (o.rider ? "🛵 " + esc(o.rider) : "🛵 " + S("no rider yet")) : o.kind === "dinein" ? "🍽 " + S("Table {n}", { n: esc(o.table || "") }) : "🏃 " + S("Pickup");
      const by = [o.source === "operator" ? "📞 " + (o.taken_by ? S("phone order by {who}", { who: esc(o.taken_by) }) : S("phone order")) : o.source === "waiter" ? "🍽 " + S("taken by {who}", { who: esc(o.taken_by || S("the waiter")) }) : "📱 " + S("online"),
        o.checked_by ? "🧾 " + S("checked by {who}", { who: esc(o.checked_by) }) : "", o.handed === false ? '<span class="cash-due">' + S("cash not handed in yet") + "</span>" : o.handed ? "💵 " + S("handed in") : ""].filter(Boolean).join(" · ");
      return '<div class="sale' + (o.counted ? "" : " off") + '"><div class="sale-h"><b class="code">' + esc(o.code) + '</b><span class="muted">' + esc(clock(o.at)) + "</span>" +
        '<span class="st ' + (fin ? "st-done" : o.counted ? "st-cook" : "st-rej") + '">' + esc(fin ? doneWord(o.kind) + (o.done ? " " + clock(o.done) : "") : STATUS[o.status] ? S(STATUS[o.status]) : o.status) + "</span></div>" +
        '<div class="sale-items">' + esc(o.items) + "</div>" +
        '<div class="sale-m"><span>' + who + " · " + esc(o.customer || "") + "</span><span><b>" + money(o.total) + "</b> " + PAY(o.payment) + "</span></div>" +
        '<div class="sale-by">' + by + "</div></div>";
    }).join("") : '<div class="empty">' + S("No orders this day.") + "</div>";
    return dayPicker(s) +
      '<div class="stats"><div><small>' + S("ORDERS") + "</small><b>" + s.orders_count + "</b></div><div><small>" + S("SALES") + "</small><b>" + money(s.sales) + "</b></div><div><small>" + S("FINISHED") + "</small><b>" + s.delivered + (s.open ? '<small class="muted"> · ' + S("{n} open", { n: s.open }) + "</small>" : "") + "</b></div></div>" +
      '<div class="stats"><div><small>' + S("CASH") + "</small><b>" + money(s.cash) + "</b></div><div><small>" + S("ONLINE") + "</small><b>" + money(s.online) + "</b></div><div><small>" + S("DELIVERIES") + "</small><b>" + s.deliveries + "</b></div></div>" +
      (s.pickups || s.dinein ? '<p class="hint" style="margin:6px 18px 0">' + S("Also {p} pickup(s) and {t} table order(s). Online = paid by transfer or online.", { p: s.pickups, t: s.dinein }) + "</p>" : "") +
      '<div class="sub-h">' + S("WHO DELIVERED") + '</div><div class="card list">' + riders + "</div>" +
      '<div class="sub-h">' + S("EVERY ORDER") + " · " + s.orders.length + (s.rejected || s.cancelled ? ' <small class="muted">(' + S("{r} rejected, {c} cancelled: not in the sales", { r: s.rejected, c: s.cancelled }) + ")</small>" : "") + "</div>" + rows +
      '<div style="height:40px"></div>';
  }
  // a rider: their deliveries that day and the cash they collected
  function historyTab() {
    const s = sheetReady();
    if (!s) return dayPicker(null) + '<div class="empty">' + S("Loading…") + "</div>";
    const left = s.cash - s.handed;
    const rows = s.orders.length ? s.orders.map((o) =>
      '<div class="sale"><div class="sale-h"><b class="code">' + esc(o.code) + '</b><span class="muted">' + esc(clock(o.done)) + (o.out ? " · " + S("{n} min on the road", { n: Math.max(1, Math.round((o.done - o.out) / 60)) }) : "") + "</span>" +
        (o.rating ? '<span class="muted">' + "⭐".repeat(o.rating) + "</span>" : "") + "</div>" +
      '<div class="sale-items">' + esc(o.items) + "</div>" +
      '<div class="sale-m"><span>👤 ' + esc(o.customer || "") + " · 📍 " + esc(cleanAddress(o.address)) + "</span><span><b>" + money(o.total) + "</b></span></div>" +
      '<div class="sale-by">' + (o.cash ? (o.handed ? "💵 " + S("cash collected · ✓ handed in") : '<span class="cash-due">💵 ' + S("cash collected · hand it in") + "</span>") : "✅ " + S("paid already: no cash")) + "</div></div>").join("") :
      '<div class="empty">' + S("No deliveries this day.") + "</div>";
    return dayPicker(s) +
      '<div class="stats"><div><small>' + S("DELIVERED") + "</small><b>" + s.deliveries + "</b></div><div><small>" + S("CASH") + "</small><b>" + money(s.cash) + "</b></div><div><small>" + S(left ? "TO HAND IN" : "HANDED IN") + "</small><b" + (left ? ' class="cash-due"' : "") + ">" + money(left || s.handed) + "</b></div></div>" +
      (s.avg_min ? '<p class="hint" style="margin:6px 18px 0">' + S("About {n} min on the road per delivery.", { n: s.avg_min }) + "</p>" : "") +
      '<div class="sub-h">' + S("MY DELIVERIES") + " · " + s.deliveries + "</div>" + rows + '<div style="height:40px"></div>';
  }
  function riderName(id) { const r = (B.riders || []).find((x) => x.id === id); return r ? r.name : "Rider"; }
  async function loadReport() {
    const d = reportDays;
    try { const r = await api("/api/staff/report", { days: d }); if (d === reportDays) { report = r; lastSig = ""; paint(); } } catch (e) { toast(e.message); }
  }

  // ---------------- managers: shop rules ----------------
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  function shopTab() {
    if (!shopRules) { loadRules(); return annCard() + dailyCard() + '<div class="empty">Loading…</div>'; }
    const R = shopRules.rules, owner = role === "owner";
    const dis = owner ? "" : " disabled";
    const num = (id, v, unit, step) => '<label class="num"><input class="field" id="' + id + '" inputmode="decimal" value="' + esc(v == null ? "" : String(v)) + '"' + dis + (step ? ' step="' + step + '"' : "") + "><small>" + unit + "</small></label>";
    const tog = (id, on) => '<button class="toggle' + (on ? " on" : "") + '" data-rtoggle="' + id + '" aria-pressed="' + !!on + '" aria-label="' + esc(id) + '"' + dis + "><i></i></button>";
    const d = R.delivery, h = R.hours;
    return annCard() + saleCard(owner) + dailyCard() + '<div class="sub-h">SHOP RULES</div>' + (owner ? "" : '<div class="closed">Only the owner can change these. You can see them.</div>') +
      '<div class="card"><div class="row-between"><div><h3 style="margin:0">Opening hours</h3><div class="hint">' + (h.enabled ? "The shop opens and closes by itself." : "Off: only the OPEN / CLOSED switch decides.") + "</div></div>" + tog("hours.enabled", h.enabled) + "</div>" +
        '<div class="grid2"><label>Opens<input class="field" type="time" id="hours.open" value="' + esc(h.open) + '"' + dis + "></label><label>Closes<input class=\"field\" type=\"time\" id=\"hours.close\" value=\"" + esc(h.close) + '"' + dis + "></label></div>" +
        '<div class="hint" style="margin-top:10px">Closed on</div><div class="inv-row">' + DAYS.map((n, i) => '<button class="chip' + (h.closed_days.includes(i) ? " on" : "") + '" data-day="' + i + '"' + dis + ">" + n + "</button>").join("") + "</div></div>" +
      '<div class="card"><h3>Delivery fee and zone</h3><p class="hint" style="margin:0 0 8px">Needs the shop location (Map tab). Orders without a map pin pay the base fee.</p>' +
        '<div class="grid2"><label>Base fee' + num("delivery.base_fee", d.base_fee == null ? birr(shopRules.restaurant_fee) : birr(d.base_fee), "birr") + "</label><label>Per extra km" + num("delivery.per_km", birr(d.per_km), "birr") + "</label>" +
        "<label>First km free" + num("delivery.free_km", d.free_km, "km") + "</label><label>Furthest we go" + num("delivery.max_km", d.max_km || "", "km") + "</label></div>" +
        '<p class="hint" style="margin:8px 0 0">Example: 3 km away = ' + money(exampleFee(d, 3)) + ". Leave “furthest” empty for no limit.</p></div>" +
      packCard(R.packaging, num, dis) +
      '<div class="card"><h3>Cash</h3><div class="row-between"><div><b>Customers can pay cash</b><div class="hint">' + (R.limits.cash_online ? "On: customers ordering in the app or chat can choose cash." : "Off: customers pay by telebirr or bank transfer. Phone orders can still be cash.") + "</div></div>" + tog("limits.cash_online", R.limits.cash_online) + "</div>" +
      '<div class="row-between" style="margin-top:12px"><div><b>Verify the phone first</b><div class="hint">A customer\'s first cash order needs their Telegram phone number (one tap).</div></div>' + tog("limits.verify_cash", R.limits.verify_cash) + "</div></div>" +
      '<div class="card"><h3>Alarms</h3><div class="grid2"><label>Remind the cashier after' + num("alarms.new_min", R.alarms.new_min, "min") + "</label><label>Apologise to the customer after" + num("alarms.customer_min", R.alarms.customer_min, "min") + "</label>" +
        "<label>Ready, not sent out / no rider after" + num("alarms.norider_min", R.alarms.norider_min, "min") + "</label><label>Remind the operator after" + num("alarms.operator_min", R.alarms.operator_min, "min") + "</label></div></div>" +
      '<div class="card"><div class="row-between"><div><h3 style="margin:0">Order for later</h3><div class="hint">Customers pick a time; the kitchen gets a reminder.</div></div>' + tog("schedule.enabled", R.schedule.enabled) + "</div>" +
        '<div class="grid2" style="margin-top:10px"><label>At least ahead' + num("schedule.min_ahead", R.schedule.min_ahead, "min") + "</label><label>Up to" + num("schedule.max_days", R.schedule.max_days, "days") + "</label></div></div>" +
      '<div class="card"><div class="row-between"><div><h3 style="margin:0">Loyalty reward</h3><div class="hint">After every N delivered orders, the next one is cheaper.</div></div>' + tog("loyalty.enabled", R.loyalty.enabled) + "</div>" +
        '<div class="grid2" style="margin-top:10px"><label>Every' + num("loyalty.every", R.loyalty.every, "orders") + "</label><label>Reward" + num("loyalty.reward", birr(R.loyalty.reward), "birr off") + "</label></div></div>" +
      (owner ? '<div style="margin:0 16px"><button class="btn block" data-saverules>SAVE SHOP RULES <i>✓</i></button></div>' : "") +
      promosCard(owner) + builderCard() + paymentsCard() + '<div style="height:40px"></div>';
  }
  // the owner: what each take-away item is packed in, and what the customer pays for it
  const PACK_LABEL = { box: "📦 Box", foil: "🧻 Foil", none: "— None" };
  function packCard(P, num, dis) {
    const secs = shopRules.sections || [];
    return '<div class="card"><h3>Pizza box and foil</h3><p class="hint" style="margin:0 0 8px">Added to the bill for every item: 2 pizzas = 2 boxes. ' +
      "Set a price to 0 to stop charging it.</p>" +
      '<div class="grid2">' + ["box", "foil"].map((k) => {
        const l = (shopRules.pack_linked || {})[k], label = k === "box" ? "Pizza box" : "Foil";
        // sold on the menu too: one price, the menu's (changed in Menu ✏️)
        // the price is the menu's; here only whether it's charged (the hidden field keeps the on/off for Save)
        return l ? "<label>" + label + '<input type="hidden" id="packaging.' + k + '" value="' + (l.on ? birr(l.price) : "0") + '"><div class="pack-linked">' +
          (l.on ? money(l.price) + " <small>= " + esc(l.name) + " on the menu</small>" : "<small>Not charged</small>") +
          '<button class="mini" style="margin-top:6px" data-packon="' + k + '"' + dis + ">" + (l.on ? "Stop charging" : "Charge " + money(l.price)) + "</button></div></label>" :
          "<label>" + label + num("packaging." + k, birr(P[k]), "birr each") + "</label>";
      }).join("") + "</div>" +
      (secs.length ? '<div class="hint" style="margin-top:12px">Each menu section goes in</div><div class="list">' + secs.map((c) =>
        '<div class="li wrap"><span><b>' + esc(c.name) + '</b></span><span class="inv-row pack">' + ["box", "foil", "none"].map((k) =>
          '<button class="chip' + (c.kind === k ? " on" : "") + '" data-packkind="' + esc(c.id) + '" data-kind="' + k + '"' + dis + ">" + PACK_LABEL[k] + "</button>").join("") + "</span></div>").join("") + "</div>" : "") +
      '<p class="hint" style="margin:8px 0 0">Example: 2 pizzas and 1 burger = ' + money(2 * packPrice("box", P) + packPrice("foil", P)) + " packing." +
      (Object.keys(shopRules.pack_linked || {}).length ? " A box or foil sold on the menu costs the same on the bill: change its price in Menu." : "") + "</p></div>";
  }
  function packPrice(k, P) { const l = (shopRules.pack_linked || {})[k]; return l ? (l.on ? l.price : 0) : P[k]; }
  // ---------------- managers: the pop-up in the customer app ----------------
  const ANN_LOOKS = [["holiday", "🎉", "Holiday"], ["hot", "🔥", "Offer"], ["new", "🍔", "New dish"], ["info", "📢", "News"]];
  // Sending the live pop-up to customers as a Telegram message (once a day at most)
  let annPoll = null;
  function annSend(live) {
    const b = annData.broadcast;
    if (b && b.ann_id === live.id) {
      if (!b.done) {
        clearTimeout(annPoll);
        annPoll = setTimeout(() => { if (tab === "shop") api("/api/staff/announcement", {}).then((r) => { annData = r; lastSig = ""; paint(); }).catch(() => {}); }, 4000);
        return '<div class="ann-send">📨 Sending… ' + b.sent + " of " + b.total + "</div>";
      }
      return '<div class="ann-send">✅ Sent in Telegram to ' + b.sent + " customer" + (b.sent === 1 ? "" : "s") + " · " + esc(new Date(b.at * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })) +
        (b.failed ? '<small>' + b.failed + " couldn't get it (they blocked the bot)</small>" : "") + (b.stopped ? "<small>Stopped early: the pop-up was turned off or changed.</small>" : "") + "</div>";
    }
    if (annData.can_send) return '<div class="ann-send"><small>📨 ' + esc(annData.can_send) + "</small></div>";
    if (!annData.reach) return "";
    return '<div class="ann-send"><button class="btn sm block" data-annsend>📨 ALSO SEND TO ' + annData.reach + " CUSTOMER" + (annData.reach === 1 ? "" : "S") + " IN TELEGRAM</button>" +
      "<small>They get it as a message from the bot, with a button to open the app and one to stop offers. Once a day at most.</small></div>";
  }
  // a day in the shop's clock as YYYY-MM-DD, `plus` days from today (the date boxes' format)
  function dayStr(plus) {
    const tz = saleData && saleData.tz != null ? saleData.tz : 3;   // the shop's clock (Ethiopia)
    return new Date(Date.now() + (tz * 3600 + plus * 86400) * 1000).toISOString().slice(0, 10);
  }
  function niceDay(s) { return new Date(s + "T12:00:00Z").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }); }

  // ---------------- the owner: a discount on the menu, from one day to another ----------------
  let saleData = null, saleDraft = null;
  function saleCard(owner) {
    if (!saleData) { api("/api/staff/sale", {}).then((r) => { saleData = r; lastSig = ""; paint(); }).catch(() => {}); return ""; }
    const s = saleData.sale;
    if (!saleDraft) saleDraft = s ? { kind: s.kind, value: s.kind === "percent" ? String(s.value) : String(s.value / 100), scope: s.scope, cats: s.cats.slice(), items: s.items.slice(), from: s.from, to: s.to, title: s.title || "", pack: s.pack !== false, fee: s.fee !== false } :
      { kind: "percent", value: "", scope: "all", cats: [], items: [], from: dayStr(0), to: dayStr(6), title: "", pack: true, fee: true };
    const D = saleDraft;
    const off = (x) => (x.kind === "percent" ? x.value + "%" : money(x.value)) + " off";
    const where = (x) => x.scope === "all" ? "the whole menu" : x.scope === "cats" ? x.cats.map((c) => { const k = saleData.categories.find((y) => y.id === c); return k ? k.name : c; }).join(", ") : x.items.length + " dish" + (x.items.length > 1 ? "es" : "");
    const now = s ? (s.live ? '<div class="ann-live"><b>🟢 On now:</b> ' + esc(off(s)) + " on " + esc(where(s)) + " · " + esc(niceDay(s.from)) + " – " + esc(niceDay(s.to)) + "</div>" :
        '<div class="ann-live"><b>🕒 Starts ' + esc(niceDay(s.from)) + ":</b> " + esc(off(s)) + " on " + esc(where(s)) + " until " + esc(niceDay(s.to)) + "</div>") : '<div class="ann-live off">⚪️ No discount on the menu.</div>';
    if (!owner) return '<div class="sub-h">MENU DISCOUNT</div><div class="card">' + now + "</div>";
    const chk = (kind, id, label, on) => '<label class="chk"><input type="checkbox" data-salepick="' + kind + '" value="' + esc(id) + '"' + (on ? " checked" : "") + "> " + esc(label) + "</label>";
    return '<div class="sub-h">MENU DISCOUNT</div><div class="card sale-edit">' + now +
      '<p class="hint" style="margin:10px 0">Customers see the old price struck through and the new one on every dish it covers, from the first day to the last. Every total uses the new price. It ends by itself.</p>' +
      '<div class="grid2"><label>Type<select class="field" id="sl-kind"><option value="percent"' + (D.kind === "percent" ? " selected" : "") + '>% off</option><option value="amount"' + (D.kind === "amount" ? " selected" : "") + ">birr off each dish</option></select></label>" +
      '<label>How much<input class="field" id="sl-value" inputmode="decimal" placeholder="' + (D.kind === "percent" ? "20" : "30") + '" value="' + esc(D.value) + '"></label>' +
      '<label>From<input class="field" type="date" id="sl-from" min="' + dayStr(0) + '" value="' + esc(D.from) + '"></label>' +
      '<label>To (last day)<input class="field" type="date" id="sl-to" min="' + dayStr(0) + '" value="' + esc(D.to) + '"></label></div>' +
      '<label class="lbl">Name (optional)<input class="field" id="sl-title" maxlength="40" placeholder="Holiday week" value="' + esc(D.title) + '"></label>' +
      '<div class="hint" style="margin-top:10px">On which dishes</div><div class="inv-row">' +
        [["all", "Whole menu"], ["cats", "Some sections"], ["items", "Some dishes"]].map(([k, l]) => '<button class="chip' + (D.scope === k ? " on" : "") + '" data-salescope="' + k + '">' + l + "</button>").join("") + "</div>" +
      (D.scope === "cats" ? '<div class="chk-list">' + saleData.categories.map((c) => chk("cats", c.id, c.emoji + " " + c.name, D.cats.includes(c.id))).join("") + "</div>" : "") +
      (D.scope === "items" ? '<div class="chk-list">' + saleData.categories.map((c) => '<div class="chk-h">' + esc(c.emoji + " " + c.name) + "</div>" +
        saleData.items.filter((i) => i.category === c.id).map((i) => chk("items", i.id, i.name, D.items.includes(i.id))).join("")).join("") + "</div>" : "") +
      '<div class="hint" style="margin-top:12px">Also off, by the same amount</div><div class="chk-list">' +
        '<label class="chk"><input type="checkbox" id="sl-pack"' + (D.pack ? " checked" : "") + "> 📦 Take-away box and 🧻 foil</label>" +
        '<label class="chk"><input type="checkbox" id="sl-fee"' + (D.fee ? " checked" : "") + "> 🛵 Delivery fee</label></div>" +
      '<div class="row-gap" style="margin-top:14px">' + (s ? '<button class="ghost" style="flex:1" data-saleoff>End it now</button>' : "") +
        '<button class="btn sm" style="flex:1.6" data-salesave>' + (s ? "SAVE CHANGES" : "PUT IT ON") + " <i>✓</i></button></div></div>";
  }
  function saleCollect() {
    const v = (id) => { const el = document.getElementById(id); return el ? el.value : null; };
    if (!saleDraft || v("sl-kind") === null) return saleDraft;
    const on = (id) => { const el = document.getElementById(id); return el ? el.checked : true; };
    Object.assign(saleDraft, { kind: v("sl-kind"), value: v("sl-value"), from: v("sl-from"), to: v("sl-to"), title: v("sl-title"), pack: on("sl-pack"), fee: on("sl-fee") });
    return saleDraft;
  }

  function annCard() {
    if (!annData) { api("/api/staff/announcement", {}).then((r) => { annData = r; lastSig = ""; paint(); }).catch((e) => toast(e.message)); return '<div class="card"><h3>📣 Pop-up in the app</h3><div class="hint">Loading…</div></div>'; }
    const a = annData.announcement || {}, live = annData.live;
    if (!annDraft) annDraft = { theme: a.theme || "holiday", emoji: a.emoji || "", title: a.title || "", text: a.text || "", code: a.code || "",
      action: a.action || "menu", days: 7, image: a.image ? "keep" : "", preview: a.image ? "/app/banner.jpg?v=" + a.id : "" };
    const D = annDraft;
    const opt = (v, label, cur) => '<option value="' + esc(v) + '"' + (v === cur ? " selected" : "") + ">" + esc(label) + "</option>";
    return '<div class="card ann-edit"><h3>📣 Pop-up in the app</h3>' +
      '<p class="hint" style="margin:0 0 10px">Customers see it in the middle of the screen every time they open the app. Great for holiday offers, a new dish or news.</p>' +
      '<div class="ann-note">💡 A pop-up is only a message: it doesn\'t change any price. To make dishes cheaper (old price crossed out on the menu), use <b>Menu discount</b> just below.</div>' +
      (live ? '<div class="ann-live"><b>🟢 Showing now:</b> ' + esc(live.emoji + " " + live.title) + (live.until ? " · until " + esc(new Date(live.until * 1000).toLocaleDateString()) : "") +
        '<div class="row-gap"><button class="mini" data-annpreview="live">👁 See it</button><button class="mini danger" data-annoff>Turn off</button></div>' + annSend(live) + "</div>" : a.on && a.starts && a.starts * 1000 > Date.now() ? '<div class="ann-live"><b>🕒 Starts ' + esc(new Date(a.starts * 1000).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" })) + ":</b> " + esc((a.emoji || "") + " " + a.title) +
        (a.until ? " · until " + esc(new Date((a.until - 1) * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })) : "") + '<div class="row-gap"><button class="mini danger" data-annoff>Cancel it</button></div></div>' :
        '<div class="ann-live off">⚪️ Nothing showing right now.</div>') +
      '<div class="hint" style="margin-top:12px">Look</div><div class="inv-row">' + ANN_LOOKS.map(([k, e, n]) => '<button class="chip' + (D.theme === k ? " on" : "") + '" data-anntheme="' + k + '">' + e + " " + n + "</button>").join("") + "</div>" +
      '<div class="grid2" style="margin-top:10px"><label>Emoji<input class="field" id="ann-emoji" maxlength="8" value="' + esc(D.emoji) + '" placeholder="' + (ANN_LOOKS.find((l) => l[0] === D.theme) || ["", "🎉"])[1] + '"></label>' +
      '<label>Show for<select class="field" id="ann-days">' + [[1, "1 day"], [3, "3 days"], [7, "1 week"], [14, "2 weeks"], [30, "1 month"], [-1, "📅 From… to… (dates)"], [0, "Until I turn it off"]].map(([v, l]) => opt(String(v), l, String(D.days))).join("") + "</select></label></div>" +
      (D.days === -1 ? '<div class="grid2" style="margin-top:8px"><label>From<input class="field" type="date" id="ann-from" min="' + dayStr(0) + '" value="' + esc(D.from || dayStr(0)) + '"></label>' +
        '<label>To (last day)<input class="field" type="date" id="ann-to" min="' + dayStr(0) + '" value="' + esc(D.to || dayStr(6)) + '"></label></div>' : "") +
      '<label class="lbl">Title<input class="field" id="ann-title" maxlength="60" value="' + esc(D.title) + '" placeholder="Holiday special!"></label>' +
      '<label class="lbl">Message<textarea class="field" id="ann-text" maxlength="240" rows="3" placeholder="20% off all pizzas until Sunday 🍕">' + esc(D.text) + "</textarea></label>" +
      '<div class="hint" style="margin-top:10px">Photo (optional)</div>' +
      (D.preview ? '<div class="ann-thumb"><img src="' + esc(D.preview) + '" alt=""><button class="mini danger" data-annnophoto>Remove</button></div>' : "") +
      '<button class="mini ann-file" data-annphoto>📷 ' + (D.preview ? "Change photo" : "Add a photo") + "</button>" +
      '<div class="grid2" style="margin-top:10px"><label>Promo code<select class="field" id="ann-code">' + opt("", "None", D.code) + annData.codes.map((c) => opt(c, c, D.code)).join("") + "</select></label>" +
      '<label>Button<select class="field" id="ann-action">' + opt("menu", "Order now (menu)", D.action) + opt("code", "Use the code", D.action) +
        annData.categories.map((c) => opt("cat:" + c.id, "Open " + c.emoji + " " + c.name, D.action)).join("") + "</select></label></div>" +
      (annData.codes.length ? "" : '<p class="hint" style="margin:6px 0 0">To show a discount code, the owner makes it first in Promo codes below.</p>') +
      '<div class="row-gap" style="margin-top:14px"><button class="btn sm" style="flex:1" data-annpreview="draft">👁 PREVIEW</button><button class="btn sm" style="flex:1.4" data-annpost>📣 POST IT <i>→</i></button></div></div>';
  }
  // ---------------- managers: the daily message in Telegram ----------------
  let dmPoll = null;
  // times in the shop's clock (Ethiopia), whatever the phone's own setting
  const dmTz = () => (dmData && dmData.tz != null ? dmData.tz : 3);
  const dmWhen = (ts) => new Date((ts + dmTz() * 3600) * 1000).toLocaleString([], { timeZone: "UTC", weekday: "short", hour: "2-digit", minute: "2-digit" });
  function dmDays(days) {   // [0,1,2,3,4,5] → "Mon–Sat"
    if (days.length === 7) return "Every day";
    const runs = [];
    days.forEach((d) => { const r = runs[runs.length - 1]; if (r && d === r[1] + 1) r[1] = d; else runs.push([d, d]); });
    return runs.map(([a, b]) => (a === b ? DAYS[a] : b === a + 1 ? DAYS[a] + ", " + DAYS[b] : DAYS[a] + "–" + DAYS[b])).join(", ");
  }
  function dailyStatus() {
    const r = dmData.run, today = new Date(Date.now() + dmTz() * 3600 * 1000).toISOString().slice(0, 10);   // the shop's date
    if (r && r.date === today) {
      if (r.skipped) return '<div class="ann-send"><small>⏭ Not sent today: an offer message already went out. One message a day is plenty.</small></div>';
      if (!r.done) {
        clearTimeout(dmPoll);
        dmPoll = setTimeout(() => { if (tab === "shop") api("/api/staff/daily", {}).then((x) => { dmData = x; lastSig = ""; paint(); }).catch(() => {}); }, 4000);
        return '<div class="ann-send">📨 Sending today\'s message… ' + r.sent + " of " + r.total + "</div>";
      }
      return '<div class="ann-send">✅ Today: sent to ' + r.sent + " customer" + (r.sent === 1 ? "" : "s") + (r.dish_name ? " · " + esc(r.dish_name) : "") + " · " + esc(dmWhen(r.at)) +
        (r.failed ? "<small>" + r.failed + " couldn't get it (they blocked the bot)</small>" : "") + (r.stopped ? "<small>Stopped early: it was turned off.</small>" : "") + "</div>";
    }
    return "";
  }
  function dailyCard() {
    if (!dmData) { api("/api/staff/daily", {}).then((r) => { dmData = r; lastSig = ""; paint(); }).catch((e) => toast(e.message)); return '<div class="card"><h3>⏰ Daily message</h3><div class="hint">Loading…</div></div>'; }
    const cfg = dmData.daily;
    if (!dmDraft) dmDraft = { on: cfg.on, time: cfg.time, days: cfg.days.slice(), text: cfg.text, dish: cfg.dish };
    const D = dmDraft;
    const opt = (v, label, cur) => '<option value="' + esc(v) + '"' + (v === cur ? " selected" : "") + ">" + esc(label) + "</option>";
    const everyDay = dmDays(cfg.days);
    return '<div class="card ann-edit"><div class="row-between"><div><h3 style="margin:0">⏰ Daily message</h3><div class="hint">A reminder in Telegram at the same time each day, with a photo of today\'s dish and an Order button.</div></div>' +
        '<button class="toggle' + (D.on ? " on" : "") + '" data-dmon aria-pressed="' + !!D.on + '" aria-label="Daily message on or off"><i></i></button></div>' +
      (cfg.on ? '<div class="ann-live"><b>🟢 On:</b> ' + esc(everyDay) + " at " + esc(cfg.time) + " to " + dmData.reach + " customer" + (dmData.reach === 1 ? "" : "s") +
          (dmData.next ? '<div class="hint">Next: ' + esc(dmWhen(dmData.next)) + (dmData.today && cfg.dish !== "" ? " · " + esc(dmData.today) : "") + "</div>" : "") + dailyStatus() + "</div>"
        : '<div class="ann-live off">⚪️ Off. Turn it on, pick a time, and save.' + dailyStatus() + "</div>") +
      '<div class="grid2" style="margin-top:12px"><label>Send at<input class="field" type="time" id="dm-time" value="' + esc(D.time) + '"></label>' +
        '<label>Dish<select class="field" id="dm-dish">' + opt("auto", "🔄 New dish daily", D.dish) + opt("", "No dish", D.dish) +
          dmData.dishes.filter((x) => x.card || x.id === D.dish).map((x) => opt(x.id, x.name, D.dish)).join("") + "</select></label></div>" +
      '<div class="hint" style="margin-top:10px">Days</div><div class="inv-row">' + DAYS.map((n, i) => '<button class="chip' + (D.days.includes(i) ? " on" : "") + '" data-dmday="' + i + '">' + n + "</button>").join("") + "</div>" +
      '<label class="lbl">Message (optional)<textarea class="field" id="dm-text" maxlength="300" rows="3" placeholder="Made fresh today. Order in a tap and we\'ll bring it to you 🛵">' + esc(D.text) + "</textarea></label>" +
      '<p class="hint" style="margin:6px 0 0">Leave it empty and each customer gets our ready text in their language (English, Amharic or Afaan Oromo). What you write is sent to everyone as you wrote it. It only goes out while the shop is open, and not on a day you already sent an offer. Customers can stop it with one tap.</p>' +
      '<div class="row-gap" style="margin-top:14px"><button class="btn sm" style="flex:1" data-dmtest>📲 SEND ME A TEST</button><button class="btn sm" style="flex:1.2" data-dmsave>💾 SAVE <i>✓</i></button></div></div>';
  }
  function dmCollect() {
    const v = (id) => { const el = document.getElementById(id); return el ? el.value : null; };
    if (!dmDraft || v("dm-time") === null) return dmDraft;
    Object.assign(dmDraft, { time: v("dm-time"), dish: v("dm-dish"), text: v("dm-text") });
    return dmDraft;
  }
  function annCollect() {
    const v = (id) => { const el = document.getElementById(id); return el ? el.value : ""; };
    if (!annDraft || !document.getElementById("ann-title")) return annDraft;
    Object.assign(annDraft, { emoji: v("ann-emoji").trim(), title: v("ann-title"), text: v("ann-text"), code: v("ann-code"), action: v("ann-action"), days: Number(v("ann-days")) });
    if (document.getElementById("ann-from")) Object.assign(annDraft, { from: v("ann-from"), to: v("ann-to") });
    return annDraft;
  }
  function annPayload(D) {
    const range = D.days === -1 ? { from: D.from || dayStr(0), to: D.to || dayStr(6) } : {};
    return Object.assign({ on: true, theme: D.theme, emoji: D.emoji, title: D.title, text: D.text, code: D.code, action: D.action, days: Math.max(0, D.days), image: D.image }, range);
  }
  async function annPhoto(file) {
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url; });
      const k = Math.min(1, 1000 / Math.max(img.naturalWidth, img.naturalHeight, 1));
      const c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
      const g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
      annCollect(); annDraft.image = annDraft.preview = c.toDataURL("image/jpeg", 0.82);
      lastSig = ""; paint();
    } catch (e) { toast("That photo didn't work. Try another one."); } finally { URL.revokeObjectURL(url); }
  }

  function exampleFee(d, km) {
    const base = d.base_fee == null ? shopRules.restaurant_fee : d.base_fee;
    return Math.round((base + Math.ceil(Math.max(0, km - (d.free_km || 0))) * (d.per_km || 0)) / 100) * 100;
  }
  function promosCard(owner) {
    if (!promoList) { api("/api/staff/promos", {}).then((r) => { promoList = r.promos; lastSig = ""; paint(); }).catch(() => {}); return ""; }
    return '<div class="sub-h">PROMO CODES</div><div class="card list">' + (promoList.length ? promoList.map((p) => '<div class="li"><span><b>' + esc(p.code) + "</b> " +
        (p.kind === "percent" ? p.value + "% off" : money(p.value) + " off") + '<br><small class="muted">used ' + p.used + (p.max_uses ? " / " + p.max_uses : "") + (p.min_total ? " · min " + money(p.min_total) : "") + (p.once_per_customer ? " · once per customer" : "") +
        (p.until ? " · until " + esc(new Date(p.until * 1000).toLocaleDateString()) : "") + (p.active ? "" : " · paused") + "</small></span>" +
        (owner ? '<button class="mini danger" data-delpromo="' + esc(p.code) + '">Delete</button>' : "") + "</div>").join("") : '<div class="li"><span class="muted">No codes yet</span></div>') + "</div>" +
      (owner ? '<div class="card"><h3>New code</h3><div class="grid2"><label>Code<input class="field" id="pr-code" placeholder="LUNCH10" autocapitalize="characters"></label>' +
        '<label>Type<select class="field" id="pr-kind"><option value="percent">% off</option><option value="amount">birr off</option></select></label>' +
        '<label>Value<input class="field" id="pr-value" inputmode="decimal" placeholder="10"></label><label>Min order (birr)<input class="field" id="pr-min" inputmode="decimal" placeholder="0"></label>' +
        '<label>Max uses (all)<input class="field" id="pr-max" inputmode="numeric" placeholder="no limit"></label><label>Valid for (days)<input class="field" id="pr-days" inputmode="numeric" placeholder="no end"></label></div>' +
        '<button class="btn block sm" style="margin-top:12px" data-addpromo>ADD CODE <i>＋</i></button></div>' : "");
  }
  // ---------------- the owner: "build your burger" pieces and prices ----------------
  let bData = null;
  const B_GROUPS = [["bun", "Buns", "bun"], ["patty", "Patties", "patty"], ["cheese", "Cheese", "cheese"], ["topping", "Toppings", "topping"], ["sauce", "Sauces", "sauce"]];
  const LOOK_NAMES = { "bun-sesame": "Sesame bun", "bun-brioche": "Brioche bun", "bun-wheat": "Whole wheat bun", "patty-beef": "Beef patty",
    "patty-chicken": "Crispy chicken", "patty-veg": "Veggie patty", "cheese-yellow": "Yellow cheese", "cheese-white": "White cheese",
    lettuce: "Lettuce", tomato: "Tomato", onion: "Red onion", pickles: "Pickles", egg: "Fried egg", avocado: "Avocado", bacon: "Bacon",
    jalapeno: "Jalapeño", mushroom: "Mushrooms", "onion-rings": "Onion rings", "sauce-red": "Red sauce", "sauce-yellow": "Yellow sauce",
    "sauce-white": "White sauce", "sauce-brown": "Brown sauce", "sauce-hot": "Hot sauce" };
  const bPic = (p) => "/app/static/build/" + p.look + (p.group === "bun" ? "-top" : "") + ".webp?v=" + G.ver;
  function builderCard() {
    if (!bData) { api("/api/staff/builder", {}).then((r) => { bData = r; lastSig = ""; paint(); }).catch(() => {}); return ""; }
    const birrOf = (c) => (c / 100).toString();
    const groups = B_GROUPS.map(([g, label, one]) => {
      const lim = bData.groups[g], cap = bData.limits[g];
      const rows = bData.pieces.map((p, i) => p.group !== g ? "" :
        '<div class="bed-row' + (p.on ? "" : " off") + '"><img alt="" src="' + bPic(p) + '">' +
        '<input class="field" id="bp-name-' + i + '" maxlength="30" value="' + esc(p.name) + '" aria-label="Name">' +
        '<label class="bed-price"><input class="field" id="bp-birr-' + i + '" inputmode="decimal" value="' + esc(p.birr != null ? p.birr : birrOf(p.price)) + '" aria-label="Price for ' + esc(p.name) + '"><small>birr</small></label>' +
        '<select class="field" id="bp-look-' + i + '" aria-label="Picture">' + bData.looks[g].map((l) => '<option value="' + l + '"' + (l === p.look ? " selected" : "") + ">" + esc(LOOK_NAMES[l] || l) + "</option>").join("") + "</select>" +
        '<span class="bed-acts"><button class="toggle' + (p.on ? " on" : "") + '" data-bptog="' + i + '" aria-pressed="' + p.on + '" aria-label="Show ' + esc(p.name) + '"><i></i></button>' +
        '<button class="mini danger" data-bpdel="' + i + '" aria-label="Remove ' + esc(p.name) + '">✕</button></span></div>').join("");
      return '<div class="card"><div class="row-between"><h3 style="margin:0">' + label + "</h3>" +
        (g === "bun" ? '<small class="muted">each burger has one</small>' :
          '<span class="bed-lim"><label>least<input class="field" id="bg-min-' + g + '" type="number" min="' + cap[0] + '" max="' + cap[1] + '" value="' + lim.min + '"></label>' +
          '<label>most<input class="field" id="bg-max-' + g + '" type="number" min="1" max="' + cap[1] + '" value="' + lim.max + '"></label></span>') + "</div>" +
        (rows || '<div class="muted" style="margin-top:8px">None yet.</div>') +
        '<button class="ghost" style="width:100%;margin-top:10px" data-bpadd="' + g + '">＋ Add a ' + one + "</button></div>";
    }).join("");
    return '<div class="sub-h">BUILD YOUR BURGER</div>' +
      '<div class="card"><div class="row-between"><div><h3 style="margin:0">Customers build their own burger</h3><div class="hint">They stack the pieces on a plate; the price is the base plus each piece. ' +
        "It's ordered, paid and cooked like any dish.</div></div>" + '<button class="toggle' + (bData.on ? " on" : "") + '" data-bon aria-pressed="' + bData.on + '" aria-label="Build your burger"><i></i></button></div>' +
        '<div class="grid2" style="margin-top:10px"><label>Base price<input class="field" id="b-base" inputmode="decimal" value="' + esc(bData.base_birr != null ? bData.base_birr : birrOf(bData.base)) + '"><small class="muted">birr, added to every built burger</small></label></div></div>' +
      groups + '<div style="margin:0 16px"><button class="btn block sm" data-bsave>SAVE BURGER BUILDER <i>✓</i></button></div>';
  }
  // read what was typed into bData before a repaint or a save
  function bCollect() {
    if (!bData) return;
    const v = (id) => { const el = document.getElementById(id); return el ? el.value : null; };
    bData.pieces.forEach((p, i) => {
      if (v("bp-name-" + i) === null) return;
      p.name = v("bp-name-" + i); p.look = v("bp-look-" + i); p.birr = v("bp-birr-" + i);
    });
    if (v("b-base") !== null) bData.base_birr = v("b-base");
    B_GROUPS.forEach(([g]) => { if (v("bg-min-" + g) !== null) bData.groups[g] = { min: Number(v("bg-min-" + g)), max: Number(v("bg-max-" + g)) }; });
  }
  const bRepaint = () => { lastSig = ""; paint(); };
  async function bClick(t, d) {
    if (t.hasAttribute("data-bon")) { bCollect(); bData.on = !bData.on; bRepaint(); return true; }
    if (d.bptog != null) { bCollect(); const p = bData.pieces[+d.bptog]; if (p) p.on = !p.on; bRepaint(); return true; }
    if (d.bpadd) { bCollect(); bData.pieces.push({ id: "", group: d.bpadd, name: "", birr: "", price: 0, look: bData.looks[d.bpadd][0], on: true }); bRepaint(); return true; }
    if (d.bpdel != null) {
      bCollect();
      const p = bData.pieces[+d.bpdel];
      if (!p) return true;
      confirmThen("Remove " + (p.name || "this piece") + "? Press SAVE BURGER BUILDER afterwards.", () => { bData.pieces.splice(+d.bpdel, 1); bRepaint(); });
      return true;
    }
    if (t.hasAttribute("data-bsave")) {
      bCollect();
      const save = { on: bData.on, base_birr: bData.base_birr != null ? bData.base_birr : bData.base / 100, groups: bData.groups,
        pieces: bData.pieces.map((p) => ({ id: p.id, group: p.group, name: p.name, look: p.look, on: p.on, birr: p.birr != null ? p.birr : p.price / 100 })) };
      try { bData = await api("/api/staff/builder", { save }); haptic("ok"); toast(bData.on ? "Saved ✅ customers can build burgers" : "Saved ✅ (switched off: customers don't see it)"); G.refreshMenu().catch(() => {}); }
      catch (err) { haptic("heavy"); toast(SE(err.message)); }
      bRepaint(); return true;
    }
    return false;
  }
  // ---------------- owner: how customers pay (cash and the accounts they transfer to) ----------------
  let payData = null;
  // a change waiting for the owner's Confirm in Telegram: show what they typed, not the live accounts
  const payFrom = (r) => (r.waiting ? Object.assign({}, r, { cash: r.waiting.cash, accounts: r.waiting.accounts }) : r);
  function paymentsCard() {
    if (!payData) { api("/api/staff/payments", {}).then((r) => { payData = payFrom(r); lastSig = ""; paint(); }).catch(() => {}); return ""; }
    const own = payData.can_edit, dis = own ? "" : " disabled";
    const tog = (attr, on, label) => '<button class="toggle' + (on ? " on" : "") + '" ' + attr + ' aria-pressed="' + !!on + '" aria-label="' + esc(label) + '"' + dis + "><i></i></button>";
    const rows = payData.accounts.map((a, i) => '<div class="card pay-acc">' +
      '<div class="row-between"><b>' + esc(a.name || "New account") + (a.kind === "other" && a.name ? ' <small class="muted">· receipts checked by eye</small>' : "") + "</b>" +
        '<span class="row-between" style="gap:8px"><small class="muted">' + (a.on ? "Shown" : "Hidden") + "</small>" + tog('data-paytog="' + i + '"', a.on, "Show " + (a.name || "account")) + "</span></div>" +
      '<div class="grid2" style="margin-top:10px"><label>Name<input class="field" id="pa-name-' + i + '" maxlength="30" placeholder="Awash Bank" value="' + esc(a.name) + '"' + dis + "></label>" +
        '<label>Account holder<input class="field" id="pa-hold-' + i + '" maxlength="60" placeholder="optional" value="' + esc(a.holder || "") + '"' + dis + "></label>" +
        '<label style="grid-column:1/-1">Account number<input class="field" id="pa-acc-' + i + '" inputmode="tel" maxlength="34" placeholder="0912345678" value="' + esc(a.account) + '"' + dis + "></label></div>" +
      (own ? '<div style="margin-top:10px;text-align:right"><button class="mini danger" data-paydel="' + i + '">Remove</button></div>' : "") + "</div>").join("");
    return '<div class="sub-h">PAYMENT ACCOUNTS</div>' + (own ? "" : '<div class="closed">Only the owner can change these. You can see them.</div>') +
      (payData.waiting ? '<div class="card" style="border:2px solid #E0A100"><b>🔐 Waiting for your OK in Telegram</b><div class="hint" style="margin:6px 0 10px">' +
        "Open your chat with the GREEN HOUSE bot and tap <b>Confirm</b> (within 10 minutes). Customers keep seeing the old accounts until you do. " +
        'If you didn\'t make this change, tap Cancel there.</div><button class="mini" data-payreload>↻ I confirmed it</button></div>' : "") +
      '<div class="card"><div class="row-between"><div><h3 style="margin:0">Cash</h3><div class="hint">Cash on delivery, or at pickup.</div></div>' + tog("data-paycash", payData.cash, "Cash") + "</div></div>" +
      '<p class="hint" style="margin:0 16px 8px">Customers see every account that is shown, with its number, and send a receipt after paying. telebirr and CBE screenshots are checked automatically; for other banks and wallets the cashier checks the receipt by eye.</p>' +
      (rows || '<div class="card"><span class="muted">No accounts yet: customers can only pay cash.</span></div>') +
      (own ? '<div style="margin:0 16px">' + (payData.accounts.length < payData.max ? '<button class="ghost" style="width:100%;margin-bottom:12px" data-payadd>＋ Add another account (bank, wallet…)</button>' : "") +
        '<button class="btn block sm" data-paysave>SAVE ACCOUNTS <i>✓</i></button></div>' : "");
  }
  function payCollect() {
    if (!payData) return;
    payData.accounts.forEach((a, i) => {
      const v = (id) => { const el = document.getElementById(id + i); return el ? el.value : null; };
      if (v("pa-name-") !== null) { a.name = v("pa-name-"); a.account = v("pa-acc-"); a.holder = v("pa-hold-"); }
    });
  }
  async function loadRules() {
    try { shopRules = await api("/api/staff/rules", {}); } catch (e) { toast(e.message); return; }
    lastSig = ""; paint();
  }
  function readRules() {
    const R = JSON.parse(JSON.stringify(shopRules.rules));
    const val = (id) => (document.getElementById(id) || {}).value;
    const n = (id) => { const v = val(id); return v === "" || v == null ? null : Number(v); };
    R.hours.open = val("hours.open") || R.hours.open; R.hours.close = val("hours.close") || R.hours.close;
    R.delivery.base_fee = val("delivery.base_fee") === "" ? null : cents(val("delivery.base_fee"));
    R.delivery.per_km = cents(val("delivery.per_km") || 0); R.delivery.free_km = n("delivery.free_km") || 0; R.delivery.max_km = n("delivery.max_km") || 0;
    for (const k of ["new_min", "customer_min", "norider_min", "operator_min"]) R.alarms[k] = n("alarms." + k) || R.alarms[k];
    R.schedule.min_ahead = n("schedule.min_ahead") || 30; R.schedule.max_days = n("schedule.max_days") || 2;
    R.loyalty.every = n("loyalty.every") || 10; R.loyalty.reward = cents(val("loyalty.reward") || 0);
    for (const k of ["box", "foil"]) if (document.getElementById("packaging." + k)) R.packaging[k] = cents(val("packaging." + k) || 0);   // (a menu-linked one has no box here)
    R.packaging.kinds = Object.fromEntries((shopRules.sections || []).map((c) => [c.id, c.kind]));
    return R;
  }

  // ---------------- sheets: reject reason, delivery code, dish editor ----------------
  // presets are translated for the customer on the server; own words reach them as typed
  const REJECT_REASONS = [["pay_none", "Payment not found"], ["pay_amount", "Wrong amount paid"], ["receipt_bad", "Receipt not valid / unclear"],
    ["sold_out", "Something is sold out"], ["too_far", "Can't deliver there"], ["busy", "Too busy right now"], ["closing", "Closing soon"]];
  let rejectPick = "";
  function rejectSheet(o) {
    rejectPick = "";
    const transfer = (o.payment || "").startsWith("transfer") && !o.paid;
    const list = role === "operator" ? REJECT_REASONS.filter(([k]) => k.startsWith("pay_") || k === "receipt_bad") :
      transfer ? REJECT_REASONS : REJECT_REASONS.filter(([k]) => !k.startsWith("pay_") && k !== "receipt_bad");
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 6px;font-size:18px">' + S("Reject {code}?", { code: esc(o.code) }) + "</h3>" +
      '<p class="hint" style="margin:0 0 12px">' + S("Tell the customer why. They see it in the app and in their message.") + "</p>" +
      '<div class="rr-list">' + list.map(([k, label]) => '<button class="rr" data-rreason="' + k + '" aria-pressed="false">' + esc(S(label)) + "</button>").join("") + "</div>" +
      '<textarea class="field" id="rr-text" rows="2" maxlength="200" placeholder="' + esc(S("…or write your own reason")) + '"></textarea>' +
      '<button class="btn block danger-btn" style="margin-top:14px" data-confirmreject="' + o.id + '">' + S("REJECT ORDER") + " <i>✕</i></button>");
  }
  function deliverSheet(o) {
    const pay = o.payment === "cash" ? S("Collect <b>{x}</b> cash.", { x: money(o.total) }) : S("It's paid: nothing to collect.");
    if (o.needs_code === false) {   // a phone order: no customer app with a code, the rider just confirms
      return G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 6px;font-size:18px">' + S("Delivered {code}?", { code: esc(o.code) }) + "</h3>" +
        '<p class="hint" style="margin:0 0 12px">' + S("A phone order: no code needed.") + " " + pay + "</p>" +
        '<button class="btn block" style="margin-top:6px" data-confirmdrop="' + o.id + '" data-nocode="1">' + S("CONFIRM DELIVERED") + " <i>✓</i></button>");
    }
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 6px;font-size:18px">' + S("Delivered {code}?", { code: esc(o.code) }) + "</h3>" +
      '<p class="hint" style="margin:0 0 12px">' + S("Ask the customer for the <b>4-digit code</b> in their app or chat.") + " " + (o.payment === "cash" ? S("Collect <b>{x}</b> cash.", { x: money(o.total) }) : S("It's paid: nothing to collect.")) + "</p>" +
      '<input class="field code-in" id="drop-code" inputmode="numeric" maxlength="4" placeholder="• • • •" autocomplete="one-time-code">' +
      '<button class="btn block" style="margin-top:14px" data-confirmdrop="' + o.id + '">' + S("CONFIRM DELIVERED") + " <i>✓</i></button>" +
      '<p class="hint">' + S("No code? Call the cashier.") + "</p>");
    setTimeout(() => { const i = $("#drop-code"); if (i) i.focus(); }, 250);
  }
  function dishSheet(id) {
    const x = ((edits && edits.items) || []).find((i) => i.id === id);
    if (!x) return toast("Loading the menu… try again in a second.");
    const prices = x.variants.length ? x.variants.map((v) => '<label>' + esc(v.name) + (v.added ? " (new size: empty = not sold)" : " (website " + money(v.price) + ")") + '<input class="field" data-vprice="' + esc(v.id) + '" inputmode="decimal" placeholder="' + (v.added ? "—" : birr(v.price)) + '" value="' + birr(v.new_price) + '"></label>').join("") :
      '<label>' + (x.custom ? "Price" : "New price (website " + money(x.price) + ")") + '<input class="field" id="dish-price" inputmode="decimal" placeholder="' + birr(x.price) + '" value="' + birr(x.custom ? x.price : x.new_price) + '"></label>';
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">' + esc(x.name) + "</h3>" + '<div class="grid2">' + prices + "</div>" +
      '<p class="hint">Leave empty to use the website price.</p>' +
      '<button class="btn block" data-savedish="' + esc(id) + '">SAVE PRICE <i>✓</i></button>' +
      '<div class="nd-photo-row">' + (x.photo ? '<img class="nd-thumb" src="' + esc(x.photo) + '" alt="">' : '<div class="nd-thumb none">📷</div>') +
        '<button class="mini" data-dishphoto="' + esc(id) + '">📷 ' + (x.photo ? "Change the photo" : "Add a photo") + "</button>" +
        (x.own_photo ? '<button class="mini" data-dishphotoreset="' + esc(id) + '">↩ Website photo</button>' : "") + "</div>" +
      '<div class="rj-btns"><button class="mini" data-hidedish="' + esc(id) + '">🙈 Hide from the menu</button>' + (x.custom ? '<button class="mini danger" data-deldish="' + esc(id) + '">Delete this dish</button>' : "") + "</div>");
  }
  function addDishSheet() {
    const cats = (edits && edits.categories) || G.menu().categories;
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">Add a dish</h3>' +
      '<input class="field" id="nd-name" placeholder="Name, e.g. Avocado Toast"><div class="grid2" style="margin-top:8px"><label>Price (birr)<input class="field" id="nd-price" inputmode="decimal"></label>' +
      '<label>Category<select class="field" id="nd-cat">' + cats.map((c) => '<option value="' + esc(c.id) + '">' + esc(c.name) + "</option>").join("") + "</select></label></div>" +
      '<textarea class="field" id="nd-desc" rows="2" placeholder="Description (optional)"></textarea>' +
      '<div class="nd-photo-row"><div class="nd-thumb none" id="nd-thumb">📷</div><button class="mini" data-ndphoto>📷 Photo from your phone</button></div><input type="hidden" id="nd-photo">' +
      '<button class="btn block" style="margin-top:12px" data-savenew>ADD TO THE MENU <i>＋</i></button><p class="hint">It shows in the app and the bot right away, on top of the website menu.</p>');
  }
  // a photo from the phone: shrunk here, made a plain JPEG and kept by the server, which gives back its link
  function dishPhoto(then) {
    G.pickFile("image/*", false, async (file) => {
      let f;
      try { f = await G.prepFile(file, 1200, false); } catch (err) { toast(SE(err.message)); return; }
      toast("Uploading the photo…");
      try { const r = await api("/api/staff/dish-photo", { file: f.data }, 60000); haptic("ok"); then(r.url); }
      catch (err) { haptic("heavy"); toast(SE(err.message)); }
    });
  }
  async function editDish(body, msg) {
    try { edits = await api("/api/staff/menu-edit", body); toast(msg); G.closeSheet(); await G.refreshMenu(); } catch (err) { toast(SE(err.message)); }
    lastSig = ""; paint();
  }
  async function loadTeam() {
    try { team = await api("/api/staff/team", {}); } catch (e) { toast(e.message); team = { members: [], can_invite: [] }; }
    lastSig = ""; paint();
  }

  // ---------------- clicks ----------------
  document.addEventListener("click", async (e) => {
    if (G._view !== "staff") return;
    if ((role === "kitchen" || MANAGER()) && kSoundOn()) unlockAudio();
    const t = e.target.closest("button, a");
    if (!t) return;
    const d = t.dataset;
    if (t.hasAttribute("data-ksound")) {
      if (kSoundOn() && kAudioReady()) store.set("gh_ksound", "0"); else { store.remove("gh_ksound"); unlockAudio(); beep([880], 0.15); }
      lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-kfull")) { try { tg.requestFullscreen(); } catch (err) { /* not offered here */ } setTimeout(() => { lastSig = ""; paint(); }, 600); return; }
    if (t.hasAttribute("data-open")) { e.preventDefault(); if (tg && tg.openLink) tg.openLink(t.href); else window.open(t.href); return; }
    if (d.viewas) {
      const back = d.viewas === "owner";
      viewAs = back ? null : d.viewas; role = back ? "owner" : d.viewas; tab = back ? "team" : "orders";
      B = null; boardV = null; lastSig = ""; if (back) team = null; stopGps();
      paint(); window.scrollTo(0, 0); haptic("light"); refresh(true).finally(() => schedule());
      return;
    }
    if (viewAs && (d.act || d.deliver || d.attach || d.verify || d.duty !== undefined || d.take || d.shop !== undefined || d.gps || d.confirmdrop || d.confirmreject || t.hasAttribute("data-savephone"))) {
      haptic("heavy"); toast("👁 Look only. Tap BACK TO OWNER to work on orders."); return;
    }
    if (d.tab) { if (tab === "team" && d.tab !== "team") dropPhotos(); tab = d.tab; invite = null; if (tab === "team") team = null; if (tab === "reports") report = null; if (tab === "sales" || tab === "history") { sheet = null; sheetBack = 0; } if (tab === "shop") { shopRules = null; promoList = null; annData = null; annDraft = null; dmData = null; dmDraft = null; } if (tab === "menu") edits = null; lastSig = ""; paint(); window.scrollTo(0, 0); G.syncBack(); return; }
    if (t.hasAttribute("data-cfgreload")) { cfgStrip(false); dropLoaded(null); lastSig = ""; paint(); haptic("light"); return; }
    if (d.dayback) { sheetBack = Math.max(0, Math.min(60, sheetBack + Number(d.dayback))); sheet = null; lastSig = ""; paint(); haptic("light"); return; }
    if (t.hasAttribute("data-dayreload")) { sheet = null; lastSig = ""; paint(); haptic("light"); return; }
    if (d.donecard) { openDone[d.donecard] = !openDone[d.donecard]; lastSig = ""; paint(); haptic("light"); return; }
    if (t.hasAttribute("data-showdone")) { showDone = !showDone; lastSig = ""; paint(); haptic("light"); return; }
    if (t.hasAttribute("data-dmon")) { dmCollect(); dmDraft.on = !dmDraft.on; lastSig = ""; paint(); haptic("light"); return; }
    if (d.dmday != null) { dmCollect(); const i = Number(d.dmday); dmDraft.days = dmDraft.days.includes(i) ? dmDraft.days.filter((x) => x !== i) : dmDraft.days.concat(i).sort(); lastSig = ""; paint(); haptic("light"); return; }
    if (t.hasAttribute("data-dmsave")) {
      const D = dmCollect();
      try { dmData = await api("/api/staff/daily", { save: D }); dmDraft = null; toast(D.on ? "⏰ Saved. It goes out at " + D.time + "." : "Saved. The daily message is off."); haptic("ok"); } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-dmtest")) {
      dmCollect();
      try { dmData = await api("/api/staff/daily", { test: true, draft: { text: dmDraft.text, dish: dmDraft.dish } }); toast("📲 Sent to you in the bot chat. This is what customers get."); haptic("ok"); } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.anntheme) { annCollect(); annDraft.theme = d.anntheme; annDraft.emoji = ""; lastSig = ""; paint(); haptic("light"); return; }
    if (t.hasAttribute("data-annphoto")) { annCollect(); G.pickFile("image/*", "", annPhoto); return; }
    if (t.hasAttribute("data-annnophoto")) { annCollect(); annDraft.image = ""; annDraft.preview = ""; lastSig = ""; paint(); return; }
    if (d.annpreview) {
      if (d.annpreview === "live") return G.showAnnouncement(annData.live, "preview");
      const D = annCollect();
      if (!D.title.trim()) return toast("Write a title first.");
      const look = ANN_LOOKS.find((l) => l[0] === D.theme) || ANN_LOOKS[0];
      return G.showAnnouncement({ id: 0, theme: D.theme, emoji: D.emoji || look[1], title: D.title.trim(), text: D.text.trim(), code: D.code, offer: "",
        action: D.action, until: D.days ? Date.now() / 1000 + D.days * 86400 : null, image: D.preview }, "preview");
    }
    if (t.hasAttribute("data-annpost")) {
      const D = annCollect();
      if (!D.title.trim()) return toast("Write a title first.");
      t.disabled = true;
      try { annData = await api("/api/staff/announcement", { save: annPayload(D) }); annDraft = null; toast("📣 Posted! Customers see it when they open the app."); haptic("ok"); }
      catch (err) { toast(SE(err.message)); }
      t.disabled = false; lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-annsend")) {
      return confirmThen("Send this offer to " + annData.reach + " customers as a Telegram message? You can send one a day.", async () => {
        try { annData = await api("/api/staff/announcement", { broadcast: true }); toast("📨 Sending… you'll get a message when it's done."); haptic("ok"); } catch (err) { toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (t.hasAttribute("data-annoff")) {
      return confirmThen("Stop showing this pop-up?", async () => {
        try { annData = await api("/api/staff/announcement", { save: { on: false } }); toast("Turned off"); } catch (err) { toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (d.take) return G.startTake(d.take);
    if (d.attach) {
      return G.pickFile("image/*,application/pdf", false, async (file) => {
        let f;
        try { f = await G.prepFile(file, 1600, true); } catch (err) { toast(SE(err.message)); return; }
        toast(S("Sending…"));
        try {
          const r = await api("/api/staff/attach", { id: Number(d.attach), file: f.data }, 60000);
          actGen++; B = r.board; if (r.v != null) boardV = r.v; haptic("ok"); toast("🧾 " + S("Receipt added"));
        } catch (err) { haptic("heavy"); toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (d.act) {
      if (busy) return;
      const go = () => act(Number(d.id), d.act, d.eta ? { eta: Number(d.eta) } : null, t).then(() => {
        const o = d.act === "take" && role === "rider" && B.orders.find((x) => String(x.id) === String(d.id));
        if (!o || o.status !== "out_for_delivery" || liveOn()) return;   // (not if the tap failed)
        // on the road without a live location: show how, right where they look
        guideOpen = true; lastSig = ""; paint(); haptic("heavy");
        toast("📍 " + S("Share your live location so the customer can follow you"));
        const c = document.getElementById("gps-card"); if (c) c.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      if (d.act === "reject") { const o = B.orders.find((x) => String(x.id) === String(d.id)); if (o) rejectSheet(o); return; }
      if (d.act === "receipt_ok" && role === "operator") {
        const o = B.orders.find((x) => String(x.id) === String(d.id));
        if (o && !o.verified) { haptic("heavy"); toast("🧾 " + S("Verify the receipt first: open it and tap VERIFIED.")); return showReceipt(o.id); }
      }
      if (d.confirm) return confirmThen(d.confirm, go);
      return go();
    }
    if (d.shop !== undefined) {
      const open = d.shop === "1";
      const fn = async () => { try { await api("/api/staff/menu", { open }); toast(open ? S("Open for orders") + " ✅" : S("Closed for orders")); } catch (err) { toast(SE(err.message)); } refresh(true); };
      return open ? fn() : confirmThen(S("Close the shop? Customers won't be able to order."), fn);
    }
    if (d.soldout) {
      t.disabled = true;
      try { const r = await api("/api/staff/menu", { item: d.soldout, sold_out: d.val === "0" ? false : true }); B.sold_out = r.sold_out; haptic("light"); } catch (err) { toast(SE(err.message)); }
      G.refreshMenu().catch(() => {});
      lastSig = ""; paint(); return;
    }
    if (d.invite) {
      try { invite = await api("/api/staff/invite", { role: d.invite }); haptic("ok"); } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.share) {
      const url = "https://t.me/share/url?url=" + encodeURIComponent(d.share) + "&text=" + encodeURIComponent(d.text || "Join the GREEN HOUSE team 💚 Open this link and tap Start.");
      if (tg && tg.openTelegramLink) tg.openTelegramLink(url); else window.open(url);
      return;
    }
    if (d.remove) {
      return confirmThen("Remove " + (d.name || "this person") + " from the team?", async () => {
        try { team = await api("/api/staff/remove", { id: Number(d.remove) }); toast("Removed"); } catch (err) { toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (d.receipt) return showReceipt(Number(d.receipt));
    if (d.verify) {   // inside the receipt viewer: the operator says the receipt is right
      if (busy) return;
      const id = Number(d.verify);
      t.disabled = true; busy = true; actGen++;
      try {
        const r = await api("/api/staff/action", { id, action: "verify" });
        actGen++; B = r.board; if (r.v != null) boardV = r.v; haptic("ok"); G.closeSheet();
        toast("✓ " + S("Verified. Now tap APPROVE to send it to the cashier."));
      } catch (err) { haptic("heavy"); toast(SE(err.message)); t.disabled = false; }
      busy = false; lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-guide")) { guideOpen = true; lastSig = ""; paint(); return; }
    if (t.hasAttribute("data-openbot")) {
      const u = "https://t.me/" + ((G.menu() || {}).bot_username || "");
      if (tg && tg.openTelegramLink) tg.openTelegramLink(u); else window.open(u, "_blank");
      return;
    }
    if (d.duty !== undefined) {
      t.disabled = true; actGen++;
      try {
        B = await api("/api/staff/duty", { on: d.duty === "1" }); actGen++; haptic("ok");
        toast(B.on_duty ? "🟢 " + S("You're on duty") : liveOn() ? "⚪️ " + S("Off duty. Stop your live location in the bot chat too.") : "⚪️ " + S("Off duty"));
      } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.deliver) { const o = B.orders.find((x) => String(x.id) === d.deliver); if (o) deliverSheet(o); return; }
    if (d.rreason) {
      rejectPick = rejectPick === d.rreason ? "" : d.rreason;
      document.querySelectorAll("[data-rreason]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.rreason === rejectPick)));
      if (rejectPick) { const x = $("#rr-text"); if (x) x.value = ""; }
      haptic("light"); return;
    }
    if (d.confirmreject) {
      const own = (($("#rr-text") || {}).value || "").trim();
      const reason = own || (rejectPick ? "rr:" + rejectPick : "");
      if (!reason) { haptic("heavy"); toast(S("Pick a reason or write one")); return; }
      t.disabled = true;
      busy = true; actGen++;
      try { const r = await api("/api/staff/action", { id: Number(d.confirmreject), action: "reject", reason }); actGen++; B = r.board; haptic("ok"); G.closeSheet(); toast(S("Rejected. The customer was told why.")); }
      catch (err) { haptic("heavy"); toast(SE(err.message)); t.disabled = false; }
      finally { busy = false; }
      lastSig = ""; paint(); return;
    }
    if (d.confirmdrop) {
      const code = d.nocode ? "" : (($("#drop-code") || {}).value || "").trim();
      if (!d.nocode && !/^\d{4}$/.test(code)) { haptic("heavy"); toast(S("Type the 4 digits")); return; }
      t.disabled = true;
      busy = true; actGen++;
      try { const r = await api("/api/staff/action", { id: Number(d.confirmdrop), action: "done", code }); actGen++; B = r.board; haptic("ok"); G.closeSheet(); toast(S("Delivered") + " ✅"); }
      catch (err) { haptic("heavy"); toast(SE(err.message)); t.disabled = false; }
      finally { busy = false; }
      lastSig = ""; paint(); return;
    }
    if (d.cash) {
      return confirmThen(S("Got {x} cash from {who}?", { x: d.amount, who: d.name }), async () => {
        t.disabled = true; actGen++;
        try { const r = await api("/api/staff/cash", { rider: Number(d.cash) }); actGen++; B = r.board; toast(S("Cash received") + " ✅"); } catch (err) { t.disabled = false; toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (d.block) {
      return confirmThen(S("Block {who}? They won't be able to order. (Undo in Team.)", { who: d.name || S("this customer") }), async () => {
        const unlock = lockCard(t);
        try { team = Object.assign(team || {}, await api("/api/staff/block", { id: Number(d.block), block: true, name: d.name })); toast(S("Blocked")); } catch (err) { unlock(); toast(SE(err.message)); }
        refresh(true);
      });
    }
    if (d.unblock) {
      try { team = Object.assign(team || {}, await api("/api/staff/block", { id: Number(d.unblock), block: false })); toast("Unblocked"); } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.app) {
      const ok = d.ok === "1";
      const go = async () => {
        lockCard(t);
        try { const r = await api("/api/staff/application", { id: Number(d.app), approve: ok }); team.applications = r.applications; toast(ok ? "Approved: they got a message 🛵" : "Rejected"); team = null; } catch (err) { toast(SE(err.message)); }
        refresh(true); lastSig = ""; paint();
      };
      return ok ? go() : confirmThen("Reject this rider?", go);
    }
    if (d.days) { reportDays = Number(d.days); lastSig = ""; paint(); return; }
    if (t.hasAttribute("data-csv")) { try { await api("/api/staff/csv", { days: reportDays }); toast("Sent to your Telegram chat 📄"); } catch (err) { toast(SE(err.message)); } return; }
    if (d.rtoggle) {
      const [g, k] = d.rtoggle.split(".");
      const R = readRules(); R[g][k] = !R[g][k]; shopRules.rules = R;
      lastSig = ""; paint(); return;
    }
    if (d.packon) {   // a box / foil the menu sells: switch charging it on or off (Save keeps it)
      const l = (shopRules.pack_linked || {})[d.packon]; if (!l) return;
      const R = readRules(); l.on = !l.on; R.packaging[d.packon] = l.on ? l.price : 0;
      shopRules.rules = R; lastSig = ""; paint(); haptic("light"); return;
    }
    if (d.packkind) {
      const R = readRules(); const c = (shopRules.sections || []).find((x) => x.id === d.packkind);
      if (c) { c.kind = d.kind; R.packaging.kinds[c.id] = d.kind; }
      shopRules.rules = R; lastSig = ""; paint(); haptic("light"); return;
    }
    if (d.day !== undefined) {
      const R = readRules(); const i = Number(d.day);
      R.hours.closed_days = R.hours.closed_days.includes(i) ? R.hours.closed_days.filter((x) => x !== i) : R.hours.closed_days.concat([i]);
      shopRules.rules = R; lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-saverules")) {
      try { shopRules = await api("/api/staff/rules", { rules: readRules() }); haptic("ok"); toast("Saved ✅"); G.refreshMenu().catch(() => {}); } catch (err) { haptic("heavy"); toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (await bClick(t, d)) return;
    if (t.hasAttribute("data-payadd")) { payCollect(); payData.accounts.push({ name: "", account: "", holder: "", on: true, kind: "other" }); lastSig = ""; paint(); return; }
    if (d.paytog != null) { payCollect(); const a = payData.accounts[+d.paytog]; if (a) a.on = !a.on; lastSig = ""; paint(); return; }
    if (t.hasAttribute("data-paycash")) { payCollect(); payData.cash = !payData.cash; lastSig = ""; paint(); return; }
    if (d.paydel != null) {
      payCollect();
      const a = payData.accounts[+d.paydel];
      if (!a) return;
      if (!a.name && !a.account) { payData.accounts.splice(+d.paydel, 1); lastSig = ""; paint(); return; }
      return confirmThen("Remove " + (a.name || "this account") + "? Press SAVE ACCOUNTS afterwards.", () => { payData.accounts.splice(+d.paydel, 1); lastSig = ""; paint(); });
    }
    if (t.hasAttribute("data-payreload")) { payData = null; lastSig = ""; paint(); G.refreshMenu().catch(() => {}); return; }
    if (t.hasAttribute("data-paysave")) {
      payCollect();
      try {
        const r = await api("/api/staff/payments", { save: { cash: payData.cash, accounts: payData.accounts } });
        payData = payFrom(r); haptic("ok");
        toast(r.live ? "Saved ✅ customers see it now" : "🔐 Almost: tap Confirm in your Telegram chat with the bot");
        if (r.live) G.refreshMenu().catch(() => {});
      }
      catch (err) { haptic("heavy"); toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.salescope) { saleCollect(); saleDraft.scope = d.salescope; lastSig = ""; paint(); return; }
    if (t.hasAttribute("data-salesave")) {
      const D = saleCollect();
      const sale = { kind: D.kind, value: Number(String(D.value).replace(",", ".")), scope: D.scope, cats: D.cats, items: D.items, from: D.from, to: D.to, title: D.title, pack: D.pack, fee: D.fee };
      t.disabled = true;
      try { saleData = await api("/api/staff/sale", { sale }); saleDraft = null; toast(saleData.sale && saleData.sale.live ? "🔥 Discount on: customers see the new prices now" : "✅ Saved: it starts " + niceDay(sale.from)); haptic("ok"); }
      catch (err) { toast(SE(err.message)); t.disabled = false; return; }
      G.refreshMenu && G.refreshMenu(true);
      lastSig = ""; paint(); return;
    }
    if (t.hasAttribute("data-saleoff")) {
      return confirmThen("End the discount now? Prices go back to normal.", async () => {
        try { saleData = await api("/api/staff/sale", { off: true }); saleDraft = null; toast("Discount ended"); } catch (err) { toast(SE(err.message)); }
        G.refreshMenu && G.refreshMenu(true);
        lastSig = ""; paint();
      });
    }
    if (t.hasAttribute("data-addpromo")) {
      const v = (id) => ($("#" + id) || {}).value || "";
      const kindV = v("pr-kind"), days = Number(v("pr-days") || 0);
      const promo = { kind: kindV, value: kindV === "percent" ? Number(v("pr-value")) : cents(v("pr-value") || 0), min_total: cents(v("pr-min") || 0),
        max_uses: Number(v("pr-max") || 0), once_per_customer: true, active: true, until: days ? Date.now() / 1000 + days * 86400 : 0 };
      try { promoList = (await api("/api/staff/promos", { code: v("pr-code"), promo })).promos; toast("Code added ✅"); annCollect(); annData = null; } catch (err) { toast(SE(err.message)); }
      lastSig = ""; paint(); return;
    }
    if (d.delpromo) {
      return confirmThen("Delete code " + d.delpromo + "?", async () => {
        try { promoList = (await api("/api/staff/promos", { code: d.delpromo, delete: true })).promos; annCollect(); annData = null; } catch (err) { toast(SE(err.message)); }
        lastSig = ""; paint();
      });
    }
    if (d.editdish) return dishSheet(d.editdish);
    if (t.hasAttribute("data-adddish")) return addDishSheet();
    if (d.savedish) {
      const vs = document.querySelectorAll("[data-vprice]");
      if (vs.length) { for (const i of vs) { try { edits = await api("/api/staff/menu-edit", { item: d.savedish, variant: i.dataset.vprice, price: i.value }); } catch (err) { toast(SE(err.message)); return; } } return editDish({ item: d.savedish }, "Saved ✅"); }
      return editDish({ item: d.savedish, price: ($("#dish-price") || {}).value || "" }, "Saved ✅");
    }
    if (d.hidedish) return confirmThen("Hide this dish from the menu?", () => editDish({ item: d.hidedish, hidden: true }, "Hidden"));
    if (d.unhide) return editDish({ item: d.unhide, hidden: false }, "Back on the menu ✅");
    if (d.deldish) return confirmThen("Delete this dish?", () => editDish({ item: d.deldish, delete: true }, "Deleted"));
    if (t.hasAttribute("data-ndphoto")) return dishPhoto((url) => {
      const i = $("#nd-photo"), th = $("#nd-thumb"); if (i) i.value = url;
      if (th) { th.outerHTML = '<img class="nd-thumb" id="nd-thumb" src="' + esc(url) + '" alt="">'; }
      toast("📷 Photo ready");
    });
    if (d.dishphoto) return dishPhoto((url) => editDish({ item: d.dishphoto, photo: url }, "📷 Photo saved ✅"));
    if (d.dishphotoreset) return editDish({ item: d.dishphotoreset, photo: "" }, "Back to the website photo");
    if (t.hasAttribute("data-savenew")) {
      const v = (id) => ($("#" + id) || {}).value || "";
      return editDish({ add: { name: v("nd-name"), price: v("nd-price"), category: v("nd-cat"), desc: v("nd-desc"), photo: v("nd-photo") } }, "Added ✅");
    }
    if (d.gps) { if (d.gps === "on") { startGps(); store.set("gh_gps_keep", "1"); } else { stopGps(); store.remove("gh_gps_keep"); } lastSig = ""; paint(); return; }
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
      } catch (err) { toast(SE(err.message)); return; }
      if (!p) return;
      return confirmThen("Save this as the shop's location?", async () => {
        try { await api("/api/staff/menu", { shop_location: [p.lat, p.lon] }); toast("Shop location saved 📍"); G.refreshMenu().catch(() => {}); } catch (err) { toast(SE(err.message)); }
        refresh(true);
      });
    }
    if (t.hasAttribute("data-savephone")) {
      const v = ($("#my-phone") || {}).value || "";
      try { await api("/api/staff/profile", { phone: v }); toast(S("Saved") + " ✅"); } catch (err) { toast(SE(err.message)); return; }
      $("#my-phone").blur(); refresh(true);
    }
  });
  document.addEventListener("change", (e) => {
    if (G._view !== "staff") return;
    if (e.target.matches && e.target.matches("input[data-salepick]") && saleDraft) {
      const list = saleDraft[e.target.dataset.salepick], id = e.target.value;
      const at = list.indexOf(id);
      if (e.target.checked && at < 0) list.push(id); else if (!e.target.checked && at >= 0) list.splice(at, 1);
      return;
    }
    if (e.target.id === "sl-kind") { saleCollect(); lastSig = ""; paint(); return; }
    if (e.target.id === "ann-days") { annCollect(); lastSig = ""; paint(); return; }
    const sel = e.target.closest("select[data-assign]");
    if (!sel) return;
    sel.blur();
    act(Number(sel.dataset.assign), "assign", { rider: sel.value }, sel);
  });
  let menuDeb = null;
  const onMenuSearch = (e) => {
    if (G._view !== "staff" || e.target.id !== "menu-q" || e.isComposing) return;
    clearTimeout(menuDeb);
    const el = e.target;
    menuDeb = setTimeout(() => { menuQuery = el.value; filterStaffMenu(); }, 150);
  };
  document.addEventListener("input", onMenuSearch);
  document.addEventListener("input", (e) => {
    if (e.target.id !== "rr-text" || !e.target.value.trim() || !rejectPick) return;
    rejectPick = ""; document.querySelectorAll("[data-rreason]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  });
  document.addEventListener("compositionend", onMenuSearch);
  // the operator's search over their phone orders: only the list changes, the box keeps its focus
  document.addEventListener("input", (e) => {
    if (e.target.id !== "op-find" || !B) return;
    opFind = e.target.value;
    const box = $("#op-list"); if (!box) return;
    box.innerHTML = phoneOrderCards(opPhoneOrders(opCheck()));
  });

  async function showReceipt(id) {
    G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">' + S("Receipt") + '</h3><div class="empty">' + S("Loading…") + "</div>");
    try {
      // the operator's copy always comes from the server: opening it there is what lets them tap VERIFIED
      let got = role === "operator" ? null : receipts.get(id);
      if (!got) {
        const blob = await G.fetchBlob("/api/staff/receipt", { id });
        got = { url: URL.createObjectURL(blob), type: blob.type };
        receipts.set(id, got);
        if (receipts.size > 10) {   // keep the newest ten
          const [old, r] = receipts.entries().next().value;
          URL.revokeObjectURL(r.url); receipts.delete(old);
        }
      }
      const url = got.url;
      const o = B.orders.find((x) => x.id === id);
      const toVerify = role === "operator" && o && o.status === "new" && (o.payment || "").startsWith("transfer") && !o.paid;
      G.setSheet('<div class="grab"></div><h3 class="display" style="margin:4px 0 12px;font-size:18px">' + S("Receipt") + " · " + esc(o ? o.code : "") + "</h3>" +
        (o ? '<p class="hint" style="margin:0 0 8px">' + S("Check it shows {amount} sent to the right account before accepting.", { amount: "<b>" + money(o.total) + "</b>" }) + "</p>" : "") +
        (o && o.receipt_note ? '<p class="rc-note" style="margin:0 0 8px">' + esc(o.receipt_note) + "</p>" : "") +
        (got.type === "application/pdf" ? '<a class="btn" href="' + url + '" target="_blank">' + S("OPEN PDF") + "</a>" : '<img class="receipt-img" src="' + url + '" alt="">') +
        // pinned to the bottom of the sheet: in reach without scrolling past a long screenshot
        (toVerify ? '<div class="rc-actions">' + (o.verified ? '<div class="rc-verified">✓ ' + S("Receipt verified") + "</div>" :
          '<button class="btn block" data-verify="' + o.id + '">' + S("VERIFIED") + " <i>✓</i></button>") +
          '<button class="ghost danger block" data-act="reject" data-id="' + o.id + '">' + S("Problem with the receipt") + "</button></div>" : ""));
    } catch (err) {
      G.setSheet('<div class="grab"></div><div class="empty">' + esc(err.message) + "</div>");
    }
  }

  document.addEventListener("input", (e) => { if (G._view === "staff" && e.target.closest && e.target.closest("#staff-body")) formDirty = true; }, true);
  // back from the background: one fresh look right away
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || G._view !== "staff") return;
    keepAwake();
    refresh(!(MANAGER() && FORM_TABS.includes(tab))).finally(() => schedule());
  });

  // ---------------- open / close ----------------
  window.GHStaff = {
    open(r) {
      role = r; viewAs = null; G._view = "staff"; G.setView("staff");
      window.onscroll = null;
      lastSig = ""; lastNew = -1; kSeen = null;
      paint(); refresh(true).finally(() => schedule());
      window.scrollTo(0, 0);
    },
    stop() { clearTimeout(timer); timer = null; loop++; if (boardCtl) boardCtl.abort(); G._view = null; stopGps(); dropPhotos(); if (kLock) { kLock.release().catch(() => {}); kLock = null; } },
    canGoBack() { return !!viewAs || (MANAGER() && tab !== "orders"); },
    back() {
      if (viewAs) { viewAs = null; role = "owner"; tab = "team"; team = null; B = null; boardV = null; lastSig = ""; paint(); refresh(true); return true; }
      if (MANAGER() && tab !== "orders") { tab = "orders"; lastSig = ""; paint(); return true; } return false;
    },
  };
})();

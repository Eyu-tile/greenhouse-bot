/* GREEN HOUSE Mini App: browse the menu, build a cart, check out, follow the order live.
   The team's screens (admin, kitchen, rider) are in staff.js; the words in three languages are in i18n.js.
   Plain JS, no build step. */
(() => {
  "use strict";
  const tg = window.Telegram && window.Telegram.WebApp;
  const initData = (tg && tg.initData) || "";
  const $ = (sel, el = document) => el.querySelector(sel);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const haptic = (kind) => { try { tg && tg.HapticFeedback && (kind === "ok" ? tg.HapticFeedback.notificationOccurred("success") : tg.HapticFeedback.impactOccurred(kind || "light")); } catch (e) {} };
  const ICON_BAG = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 8.5h15l-1.3 10.4a2.3 2.3 0 0 1-2.3 2H8.1a2.3 2.3 0 0 1-2.3-2L4.5 8.5z"/><path d="M8.5 11V7.5a3.5 3.5 0 0 1 7 0V11"/></svg>';
  const ICON_SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';
  const ICON_CLOCK = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2.1" stroke-linecap="round"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>';

  const VER = ((document.currentScript && document.currentScript.src) || "").split("v=")[1] || "";
  const I = window.GHT;
  let lang = I.pick(localStorage.getItem("gh_lang") || (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.language_code));
  const t = (k, v) => I.t(lang, k, v);
  const T = (k, v) => esc(t(k, v));

  let M = null;                 // menu payload from /api/menu
  let items = {};               // id -> item
  let cart = load("gh_cart", {});
  let form = Object.assign({ fulfillment: "delivery", address: "", phone: "", notes: "", payment: "cash", lat: null, lon: null, promo: "", when: null }, load("gh_form", {}));
  let view = "menu";
  let query = "";
  let sheetItem = null;
  let placing = false;
  let me = { role: null, open: true, places: {}, loyalty: null, verified: false };   // from /api/me
  let live = [];                          // the customer's recent orders
  let hist = null;                        // past orders, loaded when that page opens
  let quote = null, quoteKey = "", quoteSeq = 0;
  let trackTimer = null, payTimer = null;

  function load(k, d) { try { return JSON.parse(localStorage.getItem(k)) || d; } catch (e) { return d; } }
  function save() { localStorage.setItem("gh_cart", JSON.stringify(cart)); localStorage.setItem("gh_form", JSON.stringify(form)); }

  // ---------------- money + cart math ----------------
  function money(c) {
    const cur = (M && M.restaurant.currency) || "ETB";
    const v = c % 100 === 0 ? (c / 100).toLocaleString("en-US") : (c / 100).toLocaleString("en-US", { minimumFractionDigits: 2 });
    return cur + " " + v;
  }
  function resolve(key) {
    const [id, vid] = key.split(":");
    const it = items[id];
    if (!it) return null;
    if (it.variants.length) {
      const v = it.variants.find((x) => x.id === vid);
      return v ? { item: it, name: it.name + " (" + v.name + ")", price: v.price } : null;
    }
    return vid ? null : { item: it, name: it.name, price: it.price };
  }
  function lines() {
    return Object.entries(cart).map(([k, q]) => ({ key: k, qty: q, r: resolve(k) })).filter((l) => l.r && l.qty > 0);
  }
  function count() { return lines().reduce((a, l) => a + l.qty, 0); }
  function subtotal() { return lines().reduce((a, l) => a + l.qty * l.r.price, 0); }
  function baseFee() { return M.delivery ? M.delivery.base_fee : M.restaurant.delivery_fee; }
  // the server's price for exactly this cart, address and code (null while it's on its way)
  function fresh() { return quote && quoteKey === JSON.stringify(quoteBody()) ? quote : null; }
  function fee() { const q = fresh(); return form.fulfillment === "delivery" ? (q ? q.fee : baseFee()) : 0; }
  function discount() { const q = fresh(); return q ? q.discount : 0; }
  function total() { const q = fresh(); return q ? q.total : subtotal() + fee(); }
  function itemQty(id) { return lines().filter((l) => l.r.item.id === id).reduce((a, l) => a + l.qty, 0); }
  function add(key, n) {
    cart[key] = Math.max(0, Math.min(99, (cart[key] || 0) + n));
    if (!cart[key]) delete cart[key];
    save();
    haptic(n > 0 ? "light" : "soft");
  }
  function showsDrinks() {
    const cats = new Set(lines().map((l) => l.r.item.category));
    const up = M.upsell;
    return up.items.length && up.trigger.some((c) => cats.has(c)) && !up.skip.some((c) => cats.has(c));
  }

  // ---------------- shop clock (the shop's time zone, not the phone's) ----------------
  const TZ = () => (M && M.tz != null ? M.tz : 3);
  function shopDate(ts) { return new Date((ts + TZ() * 3600) * 1000); }
  function wday(ts) { return (shopDate(ts).getUTCDay() + 6) % 7; }   // Monday = 0, like the server
  function hm(s) { const [h, m] = String(s).split(":").map(Number); return h * 60 + (m || 0); }
  function withinHours(h, ts) {
    if (!h) return true;
    const d = shopDate(ts), now = d.getUTCHours() * 60 + d.getUTCMinutes(), w = wday(ts);
    const start = hm(h.open), end = hm(h.close), closed = h.closed_days || [];
    if (start === end) return !closed.includes(w);
    if (start < end) return !closed.includes(w) && start <= now && now < end;
    if (now >= start) return !closed.includes(w);
    return now < end && !closed.includes((w + 6) % 7);
  }
  function shopClock(ts) {
    const d = shopDate(ts); let h = d.getUTCHours(); const m = d.getUTCMinutes();
    const ap = h < 12 ? "AM" : "PM"; h = h % 12 || 12;
    return h + ":" + String(m).padStart(2, "0") + " " + ap;
  }
  function whenText(ts) {
    const day = Math.floor((ts + TZ() * 3600) / 86400) - Math.floor((Date.now() / 1000 + TZ() * 3600) / 86400);
    return (day === 0 ? t("today") : day === 1 ? t("tomorrow") : t("days")[wday(ts)]) + " " + shopClock(ts);
  }
  // times a customer can order for: the first on a quarter hour, then every half hour, inside opening hours
  function slots() {
    const s = M.schedule;
    if (!s) return [];
    const now = Date.now() / 1000, end = now + s.max_days * 86400, out = [];
    let ts = Math.ceil((now + s.min_ahead * 60) / 900) * 900;
    while (ts <= end && out.length < 96) {
      if (withinHours(M.hours, ts)) out.push(ts);
      ts = Math.floor(ts / 1800) * 1800 + 1800;
    }
    return out;
  }
  function laterOnly() { return !me.open && !!M.schedule && !!M.open_info && M.open_info.manual !== false; }

  // ---------------- images ----------------
  function img(it, cls = "") {
    if (!it.image) return '<span style="font-size:40px">' + esc(catOf(it).emoji || "🍽") + "</span>";
    return '<img loading="lazy" class="' + (it.cutout ? "" : "photo ") + cls + '" src="' + esc(it.image) + '" alt="">';
  }
  function catOf(it) { return M.categories.find((c) => c.id === it.category) || {}; }
  function fromPrice(it) { return it.variants.length ? Math.min(...it.variants.map((v) => v.price)) : it.price; }

  // ---------------- maps (Leaflet + OpenStreetMap: free, no key) ----------------
  const JIMMA = [7.6735, 36.8344];
  let leaflet = null;
  const maps = {};   // key -> { el, map, marks: {}, moved }
  function loadLeaflet() {
    if (window.L) return Promise.resolve(window.L);
    if (leaflet) return leaflet;
    leaflet = new Promise((ok, fail) => {
      const css = document.createElement("link"); css.rel = "stylesheet"; css.href = "/app/static/vendor/leaflet.css?v=" + VER; document.head.appendChild(css);
      const js = document.createElement("script"); js.src = "/app/static/vendor/leaflet.js?v=" + VER;
      js.onload = () => ok(window.L); js.onerror = () => { leaflet = null; fail(new Error("The map couldn't load.")); };
      document.head.appendChild(js);
    });
    return leaflet;
  }
  // Put the map called `key` where #slotId is. The same map (and its tiles) is reused when the page re-renders.
  async function mountMap(slotId, key, center, zoom) {
    const L = await loadLeaflet();
    const slot = document.getElementById(slotId);
    if (!slot) return null;
    let m = maps[key];
    if (!m) {
      const el = document.createElement("div"); el.className = "map";
      slot.replaceWith(el);
      m = maps[key] = { el, marks: {}, moved: false };
      m.map = L.map(el, { zoomControl: false }).setView(center || JIMMA, zoom || 14);
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(m.map);
      L.control.zoom({ position: "bottomright" }).addTo(m.map);
      m.map.on("dragstart zoomstart", (e) => { if (e.originalEvent || e.type === "dragstart") m.moved = true; });
    } else {
      slot.replaceWith(m.el);
      m.map.invalidateSize();
    }
    setTimeout(() => m.map.invalidateSize(), 60);
    return m;
  }
  function mark(m, id, ll, kind, html, label) {
    const L = window.L;
    const key = kind + ":" + html + ":" + (label || "");
    const icon = () => L.divIcon({ className: "mk mk-" + kind, html: '<span class="mk-dot">' + html + "</span>" + (label ? '<span class="mk-label">' + esc(label) + "</span>" : ""), iconSize: [40, 40], iconAnchor: [20, 20] });
    let x = m.marks[id];
    if (!x) { x = m.marks[id] = L.marker(ll, { icon: icon(), keyboard: false }).addTo(m.map); x._k = key; }
    else { x.setLatLng(ll); if (x._k !== key) { x.setIcon(icon()); x._k = key; } }
    x._seen = true;
    return x;
  }
  function sweep(m) { for (const id of Object.keys(m.marks)) { if (!m.marks[id]._seen) { m.marks[id].remove(); delete m.marks[id]; } else m.marks[id]._seen = false; } }
  function fit(m, points, force) {
    if ((m.moved && !force) || !points.length) return;
    if (points.length === 1) m.map.setView(points[0], 16);
    else m.map.fitBounds(points, { padding: [46, 46], maxZoom: 17 });
  }
  function kmText(km) { return km < 1 ? Math.round(km * 1000 / 10) * 10 + " m" : km.toFixed(1) + " km"; }
  function distKm(a, b) {
    const r = (x) => x * Math.PI / 180, dLat = r(b[0] - a[0]), dLon = r(b[1] - a[1]);
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(r(a[0])) * Math.cos(r(b[0])) * Math.sin(dLon / 2) ** 2;
    return 6371 * 2 * Math.asin(Math.sqrt(h));
  }
  // Where is this phone? Telegram's own location access first (Bot API 8), then the browser's.
  function locate() {
    return new Promise((ok, fail) => {
      const lm = tg && tg.LocationManager;
      const viaBrowser = () => {
        if (!navigator.geolocation) return fail(new Error("Location isn't available on this phone."));
        navigator.geolocation.getCurrentPosition((p) => ok({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, heading: p.coords.heading }),
          (e) => fail(new Error(e.code === 1 ? "Please allow location access for Telegram." : "Couldn't find your location. Try again outside.")), { enableHighAccuracy: true, timeout: 15000, maximumAge: 10000 });
      };
      if (!lm || !tg.isVersionAtLeast || !tg.isVersionAtLeast("8.0")) return viaBrowser();
      const ask = () => {
        if (!lm.isLocationAvailable) return viaBrowser();
        lm.getLocation((d) => {
          if (d) return ok({ lat: d.latitude, lon: d.longitude, accuracy: d.horizontal_accuracy, heading: d.course });
          if (lm.isAccessRequested && !lm.isAccessGranted) {
            fail(new Error("Location is off for this app. Turn it on in the settings that just opened, then try again."));
            try { lm.openSettings(); } catch (e) {}
          } else viaBrowser();
        });
      };
      if (lm.isInited) ask(); else lm.init(ask);
    });
  }
  const shopPoint = () => (M && M.restaurant.location ? [M.restaurant.location.lat, M.restaurant.location.lon] : null);

  // ---------------- API ----------------
  async function api(path, body) {
    const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(Object.assign({ initData }, body)) } : {});
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { const e = new Error(data.error || "Something went wrong. Please try again."); e.data = data; throw e; }
    return data;
  }

  // ---------------- price from the server: delivery by distance, promo, loyalty ----------------
  function quoteBody() {
    const d = form.fulfillment === "delivery";
    return { cart, fulfillment: form.fulfillment, lat: d ? form.lat : null, lon: d ? form.lon : null, promo: form.promo };
  }
  async function refreshQuote() {
    if (!initData || !count()) { quote = null; return; }
    const body = quoteBody(), key = JSON.stringify(body);
    if (key === quoteKey && quote) return;
    const seq = ++quoteSeq;
    try {
      const q = await api("/api/quote", body);
      if (seq !== quoteSeq) return;
      quote = q; quoteKey = key;
    } catch (e) { return; }
    if (view === "cart") cartBits();
  }

  // ---------------- render: menu ----------------
  function topBar() {
    const r = M.restaurant;
    return '<div class="top"><div class="brand"><img src="/assets/logo.png" alt="">' + esc(r.name) + '</div>' +
      '<div class="top-r"><button class="lang-pill" data-langs="1">' + esc(I.SHORT[lang]) + "</button>" +
      (me.role ? '<button class="staff-pill" data-go="staff">' + (me.role === "rider" ? "🛵" : me.role === "kitchen" ? "🍳" : "📋") + " " + T("staff") + "</button>" : "") +
      (initData ? '<button class="cart-pill hist-pill" data-go="history" aria-label="' + T("history") + '">' + ICON_CLOCK + "</button>" : "") +
      '<button class="cart-pill" data-go="cart">' + ICON_BAG + (count() ? "<b>" + count() + "</b>" : "") + "</button></div></div>";
  }
  function closedBanner() {
    if (me.open) return "";
    const info = M.open_info || {};
    const msg = info.opens_at ? t("closed_until", { when: info.opens_at }) : t("closed");
    return '<div class="closed">' + esc(msg) + (laterOnly() ? "<br><small>" + T("order_later_hint") + "</small>" : "") + "</div>";
  }
  function loyaltyCard() {
    const l = me.loyalty;
    if (!l) return "";
    const stamps = Array.from({ length: l.every }, (_, n) => "<i" + (n < l.stamps ? ' class="on"' : "") + "></i>").join("");
    return '<div class="loyal' + (l.ready ? " ready" : "") + '"><div class="stamps">' + stamps + "</div><small>" +
      esc(l.ready ? t("loyalty_ready", { reward: money(l.reward) }) : t("loyalty_card", { n: l.stamps, every: l.every, reward: money(l.reward) })) + "</small></div>";
  }
  function renderMenu() {
    // showcase: best sellers first, then one highlight from each category
    const best = M.items.filter((i) => (i.best_seller || i.chef_special) && i.cutout && !i.sold_out);
    for (const c of M.categories) {
      if (best.length >= 6) break;
      const pick = M.items.find((i) => i.category === c.id && i.cutout && !i.sold_out && !best.includes(i));
      if (pick && !best.some((b) => b.category === c.id)) best.push(pick);
    }
    const q = query.trim().toLowerCase();
    const match = (i) => !q || (i.name + " " + i.desc).toLowerCase().includes(q);
    const sections = M.categories.map((c, n) => {
      const its = M.items.filter((i) => i.category === c.id && match(i));
      if (!its.length) return "";
      return '<section class="section" id="sec-' + esc(c.id) + '"><div class="section-head"><h2 class="display">' + esc(c.name) +
        '</h2><span>' + String(n + 1).padStart(2, "0") + " / " + String(M.categories.length).padStart(2, "0") + "</span></div>" +
        '<div class="grid">' + its.map(tile).join("") + "</div></section>";
    }).join("");
    const r = M.restaurant;
    $("#app").innerHTML = topBar() + closedBanner() + liveStrip() + loyaltyCard() +
      (q ? "" : hero(best)) +
      '<label class="search">' + ICON_SEARCH + '<input id="q" placeholder="' + T("search_ph") + '" value="' + esc(query) + '" autocomplete="off"></label>' +
      '<nav class="chips" id="chips">' + M.categories.map((c) => '<button class="chip" data-cat="' + esc(c.id) + '">' + esc(c.emoji) + " " + esc(c.name) + "</button>").join("") + "</nav>" +
      (sections || '<div class="empty">' + T("nothing_matches", { q: query }) + "</div>") +
      '<div class="foot"><b>' + esc(r.name) + "</b>" + esc(r.subtitle || "") + (r.address ? " · " + esc(r.address) : "") +
      (M.bot_username ? '<br><button class="linkbtn rider-join" data-rider="1">' + T("rider_join") + "</button>" : "") + "</div>" +
      cartBar();
    bindMenu();
  }

  function hero(best) {
    if (!best.length) return "";
    const slides = best.map((i, n) =>
      '<div class="slide" data-item="' + esc(i.id) + '"><div class="kicker">' + (i.best_seller ? T("best_seller") : i.chef_special ? T("chef_special") : esc(catOf(i).name)) +
      " · " + String(n + 1).padStart(2, "0") + '</div><div class="name display">' + esc(i.name) + '</div><div class="from">' +
      (i.variants.length ? T("from") : T("price")) + '</div><div class="price">' + money(fromPrice(i)) + '</div><div class="glow"></div>' +
      '<img class="dish" src="' + esc(i.image) + '" alt=""><button class="btn add" data-item="' + esc(i.id) + '">' + T("order_btn") + " <i>→</i></button></div>").join("");
    const dots = best.length > 1 ? best.map((_, n) => "<i" + (n ? "" : ' class="on"') + "></i>").join("") : "";
    const f = baseFee();
    return '<div class="hero"><div class="hero-track" id="hero">' + slides + '</div><div class="dots" id="dots">' + dots + "</div>" +
      '<div class="ring"><span>' + T("delivery") + "<b>" + (f ? money(f) : T("free")) + "</b></span></div></div>";
  }

  function tile(i) {
    const q = itemQty(i.id);
    const badge = i.sold_out ? '<span class="badge out">' + T("sold_out") + "</span>" : i.best_seller ? '<span class="badge">' + T("best") + "</span>" : i.chef_special ? '<span class="badge chef">' + T("chef") + "</span>" : "";
    return '<div class="tile' + (i.sold_out ? " soldout" : "") + '" data-item="' + esc(i.id) + '">' + badge + (q ? '<span class="qtyb">' + q + "</span>" : "") +
      '<div class="pic"><div class="g"></div>' + img(i) + '</div><div class="nm">' + esc(i.name) + '</div><div class="row"><div>' +
      (i.variants.length ? "<small>" + T("from") + "</small>" : "") + '<div class="price">' + money(fromPrice(i)) + '</div></div><button class="plus" data-quick="' +
      esc(i.id) + '" aria-label="Add">+</button></div></div>';
  }

  // ---------------- live order (tracker) ----------------
  const CLOSED = ["delivered", "rejected", "cancelled"];
  function liveStrip() {
    const o = live.find((x) => !CLOSED.includes(x.status));
    if (!o) return "";
    return '<button class="live" data-go="track"><span class="pulse"></span><span class="t"><b>' + esc(o.code) + " · " + esc(stepLabel(o)) +
      "</b><small>" + esc(liveHint(o)) + '</small></span><span class="arr">' + T("track") + "</span></button>";
  }
  function stepLabel(o) {
    if (o.status === "ready") return o.fulfillment === "pickup" ? t("s_ready_pickup") : t("s_ready");
    if (o.status === "delivered") return o.fulfillment === "pickup" ? t("s_picked_up") : t("s_delivered");
    if (o.status === "rejected" || o.status === "cancelled") return t("s_cancelled");
    if (o.status === "new" && o.scheduled_for) return t("s_scheduled");
    return t({ new: "s_new", accepted: "s_accepted", out_for_delivery: "s_out" }[o.status] || o.status);
  }
  function clock(ts) { return new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
  function liveHint(o) {
    if (o.scheduled_for && (o.status === "new" || (o.status === "accepted" && !o.eta))) return t("hint_sched", { when: whenText(o.scheduled_for) });
    if (o.status === "new") return t("hint_new");
    if (o.status === "accepted" && o.eta && o.accepted) return t("hint_ready_around", { t: clock(o.accepted + o.eta * 60) });
    if (o.status === "ready") return o.fulfillment === "pickup" ? t("hint_come") : t("hint_wait_rider");
    if (o.status === "out_for_delivery") return t("hint_rider_way", { name: o.rider_name || t("your_rider_n") });
    return "";
  }
  async function loadLive() {
    if (!initData) return;
    try { live = (await api("/api/my-orders", {})).orders || []; } catch (e) { return; }
    if (view === "track") renderTrack();
    else if (view === "menu") {
      const old = $(".live"), fresh_ = liveStrip();
      if (old) old.outerHTML = fresh_ || "";
      else if (fresh_) { const top = $(".closed") || $(".top"); top && top.insertAdjacentHTML("afterend", fresh_); }
    }
  }
  function stars(kind, id, value) {
    return '<div class="stars">' + [1, 2, 3, 4, 5].map((n) => '<button data-rate="' + kind + '" data-id="' + id + '" data-n="' + n + '" class="' + (value && n <= value ? "on" : "") + '"' + (value ? " disabled" : "") + ">★</button>").join("") + "</div>";
  }
  function renderTrack() {
    view = "track"; syncBack();
    const o = live[0];
    if (!o) { $("#app").innerHTML = pageHead(t("your_order")) + '<div class="empty" style="padding-top:80px">' + T("no_orders") + "</div></div>"; return; }
    const steps = o.fulfillment === "pickup" ? ["new", "accepted", "ready", "delivered"] : ["new", "accepted", "ready", "out_for_delivery", "delivered"];
    const at = steps.indexOf(o.status);
    const names = { new: t("s_placed_long"), accepted: t("s_accepted"), ready: o.fulfillment === "pickup" ? t("s_ready_pickup") : t("s_packed"), out_for_delivery: t("s_out"), delivered: o.fulfillment === "pickup" ? t("s_picked_up") : t("s_delivered") };
    const times = { new: o.created, accepted: o.accepted, ready: o.ready, out_for_delivery: o.out, delivered: o.done };
    const stopped = o.status === "rejected" || o.status === "cancelled";
    const refund = o.paid || (o.payment || "").startsWith("transfer");
    const stepper = stopped ? '<div class="card"><p style="margin:0">' + (o.status === "cancelled" ? T("cancelled_msg") : T("rejected_msg")) + " " + (refund ? T("refund") + " " : "") + (o.status === "rejected" ? T("call_us") : "") + "</p></div>" :
      '<div class="card steps">' + steps.map((st, n) => '<div class="step' + (n < at ? " past" : n === at ? " now" : "") + '"><i></i><div><b>' + esc(names[st]) + "</b>" +
        (times[st] && n <= at ? "<small>" + clock(times[st]) + "</small>" : n === at + 1 && st === "ready" && o.eta && o.accepted ? "<small>" + T("around", { t: clock(o.accepted + o.eta * 60) }) + "</small>" : "") + "</div></div>").join("") + "</div>";
    const out = o.status === "out_for_delivery";
    const showMap = !stopped && o.fulfillment === "delivery" && (out || o.status === "ready") && (o.lat != null || o.rider_pos);
    const trip = o.trip && o.trip.km != null ? '<div class="trip">' + T("away", { km: kmText(o.trip.km), min: o.trip.min }) + "</div>" :
      out ? '<div class="trip muted">' + T("wait_loc") + "</div>" : "";
    const mapCard = showMap ? '<div class="card map-card"><div id="track-slot" class="map-slot tall"></div>' + trip + "</div>" : "";
    const rider = out && o.rider_name ? '<div class="card rider-card"><div class="av">🛵</div><div class="t"><small>' + T("rider_label") + "</small><b>" + esc(o.rider_name) + "</b></div>" +
      (o.rider_phone ? '<a class="call" href="tel:' + esc(o.rider_phone) + '">' + T("call") + "</a>" : "") + "</div>" : "";
    const code = o.drop_code && o.fulfillment === "delivery" && !stopped ? '<div class="card code-card"><small>' + T("drop_code_h") + '</small><div class="drop">' + esc(o.drop_code) + "</div><p>" + T("drop_code_s") + "</p></div>" : "";
    let rate = "";
    if (o.status === "delivered") {
      rate = '<div class="card rate-card"><h3>' + T("rate_food") + "</h3>" + stars("food", o.id, o.rating) +
        (o.fulfillment === "delivery" && o.rider_name ? "<h3>" + T("rate_rider", { name: o.rider_name.split(" ")[0] }) + "</h3>" + stars("rider", o.id, o.rider_rating) : "") + "</div>";
    }
    const cancel = o.can_cancel ? '<button class="linkbtn danger" data-cancel="' + o.id + '">' + T("cancel_order") + "</button>" : "";
    const disc = o.discount ? '<div class="sum disc"><span>' + T("discount") + "</span><span>−" + money(o.discount) + "</span></div>" : "";
    const feeLine = o.fulfillment === "delivery" && o.delivery_fee ? '<div class="sum"><span>' + T("delivery_l") + "</span><span>" + money(o.delivery_fee) + "</span></div>" : "";
    $("#app").innerHTML = pageHead(t("order_n", { code: o.code })) +
      '<div class="track-hero"><div class="kicker">' + esc(stepLabel(o)) + '</div><h1 class="display">' + esc(liveHint(o) || (o.status === "delivered" ? t("enjoy") : "")) + "</h1></div>" +
      code + rider + mapCard + stepper + rate +
      '<div class="card receipt"><h3>' + (o.fulfillment === "pickup" ? T("pickup_order") : T("delivery_order")) + "</h3>" + o.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.name) +
        "</span><span>" + money(l.total) + "</span></div>").join("") + feeLine + disc + '<div class="sum total"><span>' + T("total") + "</span><b>" + money(o.total) + "</b></div>" + cancel + "</div></div>";
    if (showMap) drawTrack(o).catch(() => {});
  }
  async function drawTrack(o) {
    const m = await mountMap("track-slot", "track:" + o.id);
    if (!m) return;
    const pts = [];
    const shop = o.shop ? [o.shop.lat, o.shop.lon] : null;
    if (shop) { mark(m, "shop", shop, "shop", '<img src="/assets/logo.png" alt="">'); pts.push(shop); }
    if (o.lat != null) { mark(m, "home", [o.lat, o.lon], "home", "🏠", "You"); pts.push([o.lat, o.lon]); }
    if (o.rider_pos) { mark(m, "rider", [o.rider_pos.lat, o.rider_pos.lon], "rider", "🛵", (o.rider_name || "Rider").split(" ")[0]); pts.push([o.rider_pos.lat, o.rider_pos.lon]); }
    sweep(m);
    fit(m, o.rider_pos ? pts.filter((p) => p !== shop) : pts);
  }

  // ---------------- past orders ----------------
  async function renderHistory() {
    view = "history"; syncBack();
    let body;
    if (hist === null) body = '<div class="empty" style="padding-top:60px">…</div>';
    else if (!hist.length) body = '<div class="empty" style="padding-top:60px">' + T("no_history") + "</div>";
    else body = hist.map((o) => {
      const can = o.lines.some((l) => l.available);
      const d = new Date(o.created * 1000).toLocaleDateString([], { day: "numeric", month: "short" });
      return '<div class="card hist"><div class="hist-top"><b>' + esc(o.code) + "</b><span>" + esc(d) + " · " + esc(stepLabel(o)) + "</span></div>" +
        '<div class="hist-lines">' + o.lines.map((l) => '<span class="' + (l.available ? "" : "gone") + '">' + l.qty + " × " + esc(l.name) + "</span>").join("") + "</div>" +
        '<div class="hist-foot"><span class="price">' + money(o.total) + "</span>" + (o.rating ? '<span class="mini-stars">' + "★".repeat(o.rating) + "</span>" : "<span></span>") +
        (can ? '<button class="btn sm" data-again="' + o.id + '">' + T("order_again") + "</button>" : "") + "</div></div>";
    }).join("");
    $("#app").innerHTML = pageHead(t("history")) + body + "</div>";
    if (hist === null) {
      try { hist = (await api("/api/history", {})).orders || []; } catch (e) { hist = []; }
      if (view === "history") renderHistory();
    }
  }
  function orderAgain(id) {
    const o = (hist || []).find((x) => x.id === Number(id));
    if (!o) return;
    let missing = o.missing > 0;
    for (const l of o.lines) {
      if (l.available && resolve(l.key)) add(l.key, l.qty); else missing = true;
    }
    if (missing) toast(t("reorder_missing"));
    haptic("ok");
    go("cart");
  }

  function cartBar() {
    const n = count();
    return '<div class="bar' + (n ? " show" : "") + '" id="bar"><div class="l"><small>' + (n === 1 ? T("item") : T("items", { n })) +
      "</small><b>" + money(subtotal()) + '</b></div><button class="go" data-go="cart">' + T("view_cart") + "</button></div>";
  }

  function refreshMenuBits() {
    // cheap update after add/remove, without rebuilding the page (keeps scroll position)
    document.querySelectorAll(".tile").forEach((el) => {
      const q = itemQty(el.dataset.item);
      let b = $(".qtyb", el);
      if (q && !b) { b = document.createElement("span"); b.className = "qtyb"; el.prepend(b); }
      if (b) { if (q) b.textContent = q; else b.remove(); }
    });
    const pill = $('.cart-pill[data-go="cart"]');
    if (pill) pill.innerHTML = ICON_BAG + (count() ? "<b>" + count() + "</b>" : "");
    const bar = $("#bar");
    if (bar) bar.outerHTML = cartBar();
  }

  function bindMenu() {
    const qi = $("#q");
    qi.addEventListener("input", () => { query = qi.value; const pos = qi.selectionStart; renderMenu(); const n = $("#q"); n.focus(); n.setSelectionRange(pos, pos); });
    const heroEl = $("#hero");
    if (heroEl) heroEl.addEventListener("scroll", () => {
      const n = Math.round(heroEl.scrollLeft / heroEl.clientWidth);
      document.querySelectorAll("#dots i").forEach((d, k) => d.classList.toggle("on", k === n));
    }, { passive: true });
    // highlight the chip of the section on screen
    const chips = $("#chips");
    const secs = [...document.querySelectorAll(".section")];
    const onScroll = () => {
      let cur = secs[0];
      for (const s of secs) if (s.getBoundingClientRect().top < 140) cur = s;
      if (!cur) return;
      const id = cur.id.slice(4);
      chips.querySelectorAll(".chip").forEach((c) => {
        const on = c.dataset.cat === id;
        if (on && !c.classList.contains("on")) c.scrollIntoView({ inline: "center", block: "nearest", behavior: "smooth" });
        c.classList.toggle("on", on);
      });
    };
    window.onscroll = onScroll;
    onScroll();
  }

  // ---------------- sheets ----------------
  function openSheetHtml(html, state) {
    $("#sheet").innerHTML = '<div class="grab"></div>' + html;
    $("#sheet").hidden = false; $("#sheet-backdrop").hidden = false;
    sheetItem = state || { other: true };
    syncBack();
  }
  function openSheet(id, variant) {
    const it = items[id];
    if (!it) return;
    sheetItem = { it, variant: variant || (it.variants[0] && it.variants[0].id) || "", qty: 1 };
    renderSheet();
    $("#sheet").hidden = false;
    $("#sheet-backdrop").hidden = false;
    syncBack();
    haptic("light");
  }
  function closeSheet() { $("#sheet").hidden = true; $("#sheet-backdrop").hidden = true; sheetItem = null; syncBack(); }
  function renderSheet() {
    const { it, variant, qty } = sheetItem;
    const price = it.variants.length ? it.variants.find((v) => v.id === variant).price : it.price;
    const c = catOf(it);
    const same = M.items.filter((i) => i.category === it.category);
    const tags = [it.best_seller && t("best_seller").toUpperCase(), it.chef_special && t("chef_special").toUpperCase(), (c.name || "").toUpperCase()].filter(Boolean);
    $("#sheet").innerHTML = '<div class="grab"></div><div class="stage"><div class="g"></div>' + img(it) +
      '<div class="idx">[ ' + String(same.indexOf(it) + 1).padStart(2, "0") + " / " + String(same.length).padStart(2, "0") + ' ]</div></div>' +
      '<div class="tags">' + tags.map((x) => "<span>" + esc(x) + "</span>").join("") + "</div>" +
      '<h1 class="display">' + esc(it.name) + "</h1>" + (it.desc ? '<p class="desc">' + esc(it.desc) + "</p>" : "") +
      (it.variants.length ? '<div class="seg">' + it.variants.map((v) => '<button data-variant="' + v.id + '" class="' + (v.id === variant ? "on" : "") + '">' + esc(v.name) + "<small>" + money(v.price) + "</small></button>").join("") + "</div>" : "") +
      '<div class="buy"><div class="stepper"><button data-sq="-1">−</button><span>' + qty + '</span><button data-sq="1">+</button></div>' +
      (it.sold_out ? '<button class="btn" disabled>' + T("sold_today") + "</button></div>" : '<button class="btn" id="sheet-add">' + T("add_btn") + " · " + money(price * qty) + " <i>+</i></button></div>");
  }
  function langSheet() {
    openSheetHtml('<h3 class="display picker-h">' + T("language") + '</h3><div class="opts">' + I.LANGS.map((l) =>
      '<button class="pay' + (l === lang ? " on" : "") + '" data-setlang="' + l + '"><span class="t"><b>' + esc(I.NAMES[l]) + '</b></span><span class="dot"></span></button>').join("") + "</div>");
  }
  function setLang(l) {
    lang = I.pick(l);
    localStorage.setItem("gh_lang", lang);
    document.documentElement.lang = lang;
    if (initData) api("/api/lang", { lang }).catch(() => {});
    closeSheet();
    go(["cart", "track", "history", "chapa"].includes(view) ? view : "menu");
  }

  // ---------------- render: cart / checkout ----------------
  function payments() {
    const pays = [];
    const restricted = form.when || discount();
    if (M.payments.cash) pays.push({ id: "cash", ic: "💵", t: t("cash"), s: form.fulfillment === "delivery" ? t("cash_rider") : t("cash_pickup") });
    if (M.payments.chapa) pays.push({ id: "chapa", ic: "⚡", t: t("chapa"), s: t("chapa_s") });
    M.payments.transfers.forEach((a) => pays.push({ id: "tr:" + a.index, ic: a.name.toLowerCase().includes("tele") ? "📱" : "🏦", t: a.name, s: t("transfer_to", { acc: a.account }) }));
    if (M.payments.card && !restricted) pays.push({ id: "card", ic: "💳", t: t("card"), s: t("card_s") });
    return pays;
  }
  function placesRow() {
    const ps = me.places || {};
    const keys = ["home", "work", "other"].filter((k) => ps[k]);
    const on = (p) => (p.lat != null ? p.lat === form.lat && p.lon === form.lon : !!p.address && p.address === form.address);
    const canSave = initData && (form.lat != null || form.address.trim());
    const showSave = canSave && !keys.some((k) => on(ps[k]));
    if (!keys.length && !showSave) return "";
    return '<div class="places">' + keys.map((k) => '<button class="place-chip' + (on(ps[k]) ? " on" : "") + '" data-place="' + k + '">' + T(k) + "</button>").join("") +
      (showSave ? '<button class="place-chip add" data-saveplace="1">' + T("save_place") + "</button>" : "") + "</div>";
  }
  function whenCard() {
    if (!M.schedule) return "";
    const ss = slots();
    if (form.when && !ss.includes(form.when)) form.when = null;
    const forced = laterOnly();
    if (forced && !form.when && ss.length) form.when = ss[0];
    const later = !!form.when;
    return '<div class="card"><h3>' + T("when_h") + '</h3><div class="seg" style="margin-top:0">' +
      '<button data-when="now" class="' + (later ? "" : "on") + '"' + (forced ? " disabled" : "") + ">⚡ " + T("asap") + "</button>" +
      '<button data-when="later" class="' + (later ? "on" : "") + '"' + (ss.length ? "" : " disabled") + ">🕒 " + T("later") + "</button></div>" +
      (later ? '<select class="field" id="when" style="margin-top:8px" aria-label="' + T("pick_time") + '">' + ss.map((s) => '<option value="' + s + '"' + (s === form.when ? " selected" : "") + ">" + esc(whenText(s)) + "</option>").join("") + "</select>" : "") + "</div>";
  }
  function promoNote() {
    const q = fresh();
    if (!q) return "";
    if (q.promo_error) return '<div class="promo-note bad">' + esc(q.promo_error) + "</div>";
    if (q.promo === "LOYALTY") return '<div class="promo-note ok">' + T("loyalty_used", { amt: money(q.discount) }) + "</div>";
    if (q.promo && q.discount) return '<div class="promo-note ok">' + T("promo_ok", { code: q.promo, amt: money(q.discount) }) + "</div>";
    return "";
  }
  function promoCard() {
    if (!initData) return "";
    return '<div class="card"><h3>' + T("promo_h") + '</h3><div class="promo-row"><input class="field" id="promo" autocapitalize="characters" autocomplete="off" placeholder="' + T("promo_ph") + '" value="' + esc(form.promo) + '"' + (form.promo ? " readonly" : "") + ">" +
      (form.promo ? '<button class="chip" data-promo="clear">' + T("remove") + "</button>" : '<button class="chip" data-promo="apply">' + T("apply") + "</button>") + "</div>" +
      '<div id="promo-note">' + promoNote() + "</div></div>";
  }
  function sumCard() {
    const q = fresh();
    const km = q && q.km != null && form.fulfillment === "delivery" ? ' <small class="muted">· ' + esc(kmText(q.km)) + "</small>" : "";
    return '<div class="sum"><span>' + T("subtotal") + "</span><span>" + money(subtotal()) + '</span></div><div class="sum"><span>' + (form.fulfillment === "delivery" ? T("delivery_l") : T("pickup_l")) + km + "</span>" +
      (fee() ? "<span>" + money(fee()) + "</span>" : '<span class="free">' + T("free") + "</span>") + "</div>" +
      (discount() ? '<div class="sum disc"><span>' + T("discount") + "</span><span>−" + money(discount()) + "</span></div>" : "") +
      (form.when ? '<div class="sum"><span>🕒 ' + T("sched_line", { when: whenText(form.when) }) + "</span><span></span></div>" : "") +
      '<div class="sum total"><span>' + T("total") + "</span><b>" + money(total()) + "</b></div>";
  }
  function problem() {
    const gone = lines().filter((l) => l.r.item.sold_out);
    const q = fresh();
    if (!me.open && !form.when) return t("not_taking");
    if (gone.length) return t("sold_out_list", { list: gone.map((l) => l.r.name).join(", ") });
    if (q && form.fulfillment === "delivery" && q.error) return q.error;
    if (q && q.promo_error) return q.promo_error;
    return "";
  }
  // the parts of the checkout that change with the price, updated in place (keeps the keyboard where it is)
  function cartBits() {
    const s = $("#sum-card"); if (s) s.innerHTML = sumCard();
    const pn = $("#promo-note"); if (pn) pn.innerHTML = promoNote();
    const err = $("#err"), p = problem();
    if (err && !placing) { err.textContent = p; err.hidden = !p; }
    const b = $("#place");
    if (b) {
      b.disabled = placing || !!p;
      b.innerHTML = placing ? T("placing") : esc(t(form.when ? "place_later" : "place_order", { total: money(total()) })) + " <i>→</i>";
    }
    const dl = $('[data-ful="delivery"] small');
    if (dl && fresh() && form.fulfillment === "delivery") dl.textContent = fee() ? money(fee()) : t("free");
  }
  function renderCart() {
    view = "cart";
    const ls = lines();
    if (!ls.length) {
      $("#app").innerHTML = pageHead(t("your_order")) + '<div class="empty" style="padding-top:80px">' + T("cart_empty") + '<br><br><button class="btn" data-go="menu">' + T("see_menu") + " <i>→</i></button></div></div>";
      return;
    }
    const drinks = showsDrinks() ? M.upsell.items.map((id) => items[id]).filter((d) => d && !cart[d.id] && !d.sold_out) : [];
    const f = form.fulfillment;
    const canContact = tg && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9") && tg.requestContact;
    const when = whenCard();   // may pick a time when we're closed now, which changes the ways to pay
    const pays = payments();
    if (!pays.some((p) => p.id === form.payment)) form.payment = pays[0] ? pays[0].id : "";
    const delFee = f === "delivery" ? fee() : baseFee();
    $("#app").innerHTML = pageHead(t("your_order")) +
      '<div class="card"><h3>' + (count() === 1 ? T("item") : T("items", { n: count() })) + "</h3>" + ls.map((l) =>
        '<div class="line' + (l.r.item.sold_out ? " gone" : "") + '"><div class="th">' + img(l.r.item) + '</div><div class="t"><b>' + esc(l.r.name) + "</b>" + (l.r.item.sold_out ? '<span class="out">' + T("sold_out_remove") + "</span>" : '<span class="price">' + money(l.r.price * l.qty) + "</span>") +
        '</div><div class="stepper"><button data-line="' + esc(l.key) + '" data-n="-1">−</button><span>' + l.qty + '</span><button data-line="' + esc(l.key) + '" data-n="1">+</button></div></div>').join("") + "</div>" +
      (drinks.length ? '<div class="card"><h3>' + esc(M.upsell.title || t("drink_q")) + '</h3><div class="drinks">' + drinks.map((d) =>
        '<div class="drink">' + img(d) + "<b>" + esc(d.name) + '</b><span class="price">' + money(d.price) + '</span><button class="plus" data-drink="' + esc(d.id) + '">+</button></div>').join("") + "</div></div>" : "") +
      '<div class="card"><h3>' + T("notes_h") + '</h3><textarea class="field" id="notes" rows="2" placeholder="' + T("notes_ph") + '">' + esc(form.notes) + "</textarea></div>" +
      '<div class="card"><h3>' + T("how_h") + '</h3><div class="seg" style="margin-top:0"><button data-ful="delivery" class="' + (f === "delivery" ? "on" : "") + '">' + T("delivery_opt") + "<small>" +
      (delFee ? money(delFee) : T("free")) + '</small></button><button data-ful="pickup" class="' + (f === "pickup" ? "on" : "") + '">' + T("pickup_opt") + "<small>" + esc(M.restaurant.address || t("at_shop")) + "</small></button></div>" +
      (f === "delivery" ? placesRow() + pinCard() + '<textarea class="field" id="address" rows="2" style="margin-top:8px" placeholder="' + (form.lat != null ? T("landmarks_ph") : T("where_ph")) + '">' + esc(form.address) + "</textarea>" : "") +
      '<input class="field" id="phone" inputmode="tel" style="margin-top:8px" placeholder="' + (f === "delivery" ? T("phone_ph_rider") : T("phone_ph_opt")) + '" value="' + esc(form.phone) + '">' +
      (canContact ? '<button class="linkbtn" id="share-phone">' + T("use_tg_phone") + "</button>" : "") + "</div>" +
      when + promoCard() +
      '<div class="card"><h3>' + T("payment_h") + "</h3>" + pays.map((p) => '<button class="pay' + (p.id === form.payment ? " on" : "") + '" data-pay="' + p.id + '"><span class="ic">' + p.ic +
        '</span><span class="t"><b>' + esc(p.t) + "</b><small>" + esc(p.s) + '</small></span><span class="dot"></span></button>').join("") + "</div>" +
      '<div class="card" id="sum-card"></div>' +
      '<div class="err" id="err" hidden></div>' +
      '<div class="dock"><button class="btn block" id="place"></button></div></div>';
    ["notes", "address", "phone"].forEach((k) => { const el = $("#" + k); if (el) el.addEventListener("input", () => { form[k] = el.value; save(); }); });
    const w = $("#when"); if (w) w.addEventListener("change", () => { form.when = Number(w.value); save(); cartBits(); });
    const pi = $("#promo"); if (pi) pi.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); applyPromo(); } });
    save();
    cartBits();
    refreshQuote();
  }
  function applyPromo() {
    const v = ($("#promo") || {}).value || "";
    form.promo = v.trim().toUpperCase().replace(/\s+/g, ""); save();
    haptic("light");
    renderCart();
  }

  function pinCard() {
    const on = form.lat != null;
    const shop = shopPoint();
    const km = on && shop ? distKm(shop, [form.lat, form.lon]) : null;
    return '<button class="pin-card' + (on ? " on" : "") + '" id="pin-open"><span class="pin-ic">📍</span><span class="t"><b>' + (on ? T("pinned") : T("pin_door")) + "</b><small>" +
      (on ? (km != null ? T("from_us", { km: kmText(km) }) : "") + T("tap_change") : T("rider_straight")) + '</small></span><span class="arr">' + (on ? T("edit") : T("pin")) + "</span></button>";
  }
  async function openPicker() {
    const start = form.lat != null ? [form.lat, form.lon] : shopPoint() || JIMMA;
    openSheetHtml('<h3 class="display picker-h">' + T("where_deliver") + '</h3><p class="hint" style="margin:2px 0 10px">' + T("move_map") + "</p>" +
      '<div class="picker"><div id="picker-slot" class="map-slot"></div><div class="center-pin"><span>📍</span></div><button class="locate" id="pin-me">' + T("my_loc") + "</button></div>" +
      '<div class="err" id="pin-err" hidden></div><button class="btn block" id="pin-ok" style="margin-top:14px">' + T("confirm_spot") + " <i>✓</i></button>", { picker: true });
    try {
      const m = await mountMap("picker-slot", "picker", start, form.lat != null ? 17 : 15);
      if (m) m.map.setView(start, form.lat != null ? 17 : 15);
      if (form.lat == null) findMe(false);
    } catch (e) { const er = $("#pin-err"); er.textContent = e.message; er.hidden = false; }
  }
  async function findMe(loud) {
    const btn = $("#pin-me"); if (btn) btn.textContent = t("finding");
    try {
      const p = await locate();
      const m = maps.picker;
      if (m && $("#pin-ok")) m.map.setView([p.lat, p.lon], 17);
      haptic("light");
    } catch (e) { if (loud) toast(e.message); }
    const b2 = $("#pin-me"); if (b2) b2.textContent = t("my_loc");
  }
  function savePlaceSheet() {
    openSheetHtml('<h3 class="display picker-h">' + T("save_as") + '</h3><div class="opts">' + ["home", "work", "other"].map((k) =>
      '<button class="pay" data-saveas="' + k + '"><span class="t"><b>' + T(k) + "</b>" + (me.places && me.places[k] ? "<small>" + esc(me.places[k].address || "📍") + "</small>" : "") + "</span></button>").join("") + "</div>");
  }
  async function savePlace(key) {
    try {
      const r = await api("/api/places", { key, place: { address: form.address, lat: form.lat, lon: form.lon } });
      me.places = r.places; closeSheet(); toast(t("saved")); haptic("ok"); renderCart();
    } catch (e) { toast(e.message); }
  }
  function usePlace(key) {
    const p = (me.places || {})[key];
    if (!p) return;
    form.lat = p.lat; form.lon = p.lon; form.address = p.address || ""; save();
    haptic("light"); renderCart();
  }

  function pageHead(title) {
    return '<div class="page"><div class="page-head"><button class="back" data-go="menu">←</button><h1 class="display">' + esc(title) + "</h1></div>";
  }

  // ---------------- placing an order ----------------
  async function placeOrder() {
    if (placing) return;
    const err = $("#err");
    const fail = (m) => { err.textContent = m; err.hidden = false; err.scrollIntoView({ behavior: "smooth", block: "center" }); haptic("heavy"); };
    if (!initData) return fail(t("open_from_bot"));
    if (form.fulfillment === "delivery" && !form.address.trim() && form.lat == null) return fail(t("need_address"));
    if (form.fulfillment === "delivery" && form.phone.replace(/\D/g, "").length < 9) return fail(t("need_phone"));
    placing = true; cartBits();
    const placedLines = lines(), ful = form.fulfillment, when = form.when, q = fresh();
    try {
      const res = await api("/api/order", { cart, fulfillment: ful, address: form.address, phone: form.phone, notes: form.notes, payment: form.payment,
        lat: form.lat, lon: form.lon, promo: form.promo, scheduled_for: when, expect_total: q ? q.total : null });
      if (res.next === "invoice" && tg && tg.openInvoice) {
        tg.openInvoice(res.invoice_url, (status) => {
          placing = false;
          if (status === "paid") { clearCart(); renderDone({ next: "paid", total: res.total, lines: placedLines, fulfillment: ful }); }
          else renderCart();
        });
        return;
      }
      placing = false;
      if (res.next === "chapa") {
        localStorage.setItem("gh_chapa", JSON.stringify({ tx_ref: res.tx_ref, url: res.checkout_url, total: res.total, test: res.test, at: Date.now() }));
        openPayPage(res.checkout_url);
        return go("chapa");
      }
      Object.assign(res, { lines: placedLines, fulfillment: ful, when });
      clearCart();
      renderDone(res);
    } catch (e) {
      placing = false;
      quoteKey = "";   // the price may have moved: ask again
      renderCart();
      if (e.data && e.data.need === "phone") return verifySheet();
      const el = $("#err"); el.textContent = e.message; el.hidden = false; haptic("heavy");
    }
  }
  function clearCart() {
    cart = {}; form.notes = ""; form.promo = ""; form.when = null; quote = null; quoteKey = ""; hist = null; save();
  }

  // first cash order: the customer shares their Telegram number with one tap
  function verifySheet() {
    openSheetHtml('<h3 class="display picker-h">' + T("verify_h") + '</h3><p class="hint">' + T("verify_text") + '</p><div class="err" id="v-err" hidden></div>' +
      '<button class="btn block" id="verify-go" style="margin-top:14px">' + T("share_phone") + " <i>📱</i></button>");
  }
  function verifyPhone() {
    const fail = () => { const e = $("#v-err"); if (e) { e.textContent = t("verify_fail"); e.hidden = false; } haptic("heavy"); };
    if (!(tg && tg.requestContact && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9"))) return fail();
    tg.requestContact(async (ok, res) => {
      if (!ok) return fail();
      try {
        if (res && res.response) {
          const r = await api("/api/verify-phone", { response: res.response });
          me.verified = true; if (r.phone) form.phone = r.phone;
        } else {
          // older Telegram apps: the number arrives in the chat instead, and the bot marks it there
          for (let n = 0; n < 6 && !me.verified; n++) {
            await new Promise((ok_) => setTimeout(ok_, 1000));
            const r = await api("/api/me", {});
            if (r.verified) { me.verified = true; if (r.phone) form.phone = r.phone; }
          }
          if (!me.verified) return fail();
        }
      } catch (e) { return fail(); }
      save(); closeSheet(); haptic("ok"); renderCart(); placeOrder();
    });
  }

  // ---------------- Chapa: pay online, then the order is made ----------------
  function openPayPage(url) {
    try { if (tg && tg.openLink) tg.openLink(url); else window.open(url, "_blank"); } catch (e) { window.open(url, "_blank"); }
  }
  function pendingPay() {
    const p = load("gh_chapa", null);
    if (p && Date.now() - p.at > 3 * 3600 * 1000) { localStorage.removeItem("gh_chapa"); return null; }
    return p;
  }
  function renderChapa() {
    view = "chapa"; syncBack();
    const p = pendingPay();
    if (!p) return go("menu");
    $("#app").innerHTML = '<div class="done"><div class="check wait"><span>⏳</span></div><div class="kicker">' + T("chapa_wait") + '</div><h1 class="display">' + money(p.total) + "</h1><p>" + T("chapa_text") + "</p>" +
      (p.test ? '<p class="muted">' + T("chapa_test") + "</p>" : "") + '<div class="err" id="pay-note" hidden></div>' +
      '<button class="linkbtn" id="pay-open" style="margin-top:14px">' + T("chapa_open") + "</button></div>" +
      '<div class="dock"><button class="btn block" id="pay-check">' + T("chapa_check") + " <i>✓</i></button></div>";
    clearInterval(payTimer);
    payTimer = setInterval(() => { if (!document.hidden) checkPay(false); }, 4000);
  }
  async function checkPay(loud) {
    const p = pendingPay();
    if (!p) { clearInterval(payTimer); return; }
    let r;
    try { r = await api("/api/pay-status", { tx_ref: p.tx_ref }); } catch (e) { if (loud) toast(e.message); return; }
    if (r.status === "paid") {
      clearInterval(payTimer); localStorage.removeItem("gh_chapa");
      const placedLines = lines(), ful = form.fulfillment;
      clearCart();
      renderDone({ next: "paid", code: r.code, total: p.total, lines: placedLines, fulfillment: ful });
    } else if (r.status === "failed" || r.status === "unknown") {
      clearInterval(payTimer); localStorage.removeItem("gh_chapa");
      if (view === "chapa") { go("cart"); const el = $("#err"); if (el) { el.textContent = t("chapa_failed"); el.hidden = false; } }
    } else if (loud && view === "chapa") { const n = $("#pay-note"); if (n) { n.textContent = t("chapa_pending"); n.hidden = false; } }
  }

  // ---------------- render: done ----------------
  function renderDone(res) {
    view = "done"; syncBack();
    haptic("ok");
    let body;
    if (res.next === "receipt") {
      const a = res.account;
      body = '<div class="kicker">' + T("almost") + '</div><h1 class="display">' + T("send_amt", { total: money(res.total) }) + "</h1><p>" + T("transfer_text") + "</p>" +
        '<div class="acct"><small>' + esc(a.name) + (a.holder ? " · " + esc(a.holder) : "") + '</small><div class="num">' + esc(a.account) + '</div><button class="linkbtn" data-copy="' + esc(a.account) + '">' + T("copy_num") + "</button></div>";
    } else if (res.next === "paid") {
      body = '<div class="kicker">' + T("paid") + (res.code ? " · " + esc(res.code) : "") + '</div><h1 class="display">' + T("thanks") + "</h1><p>" + T("paid_text") + "</p>";
    } else {
      body = '<div class="kicker">' + T("placed") + '</div><h1 class="display">' + esc(res.code || "") + "</h1><p>" + T("placed_text") + "</p>";
    }
    if (res.when) body += '<p class="sched-note">🕒 ' + T("sched_line", { when: whenText(res.when) }) + "</p>";
    if (res.drop_code && res.fulfillment === "delivery") body += '<div class="card code-card"><small>' + T("drop_code_h") + '</small><div class="drop">' + esc(res.drop_code) + "</div><p>" + T("drop_code_s") + "</p></div>";
    const receipt = res.lines && res.lines.length ? '<div class="card receipt"><h3>' + (res.fulfillment === "pickup" ? T("pickup_order") : T("delivery_order")) + "</h3>" +
      res.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.r.name) + "</span><span>" + money(l.qty * l.r.price) + "</span></div>").join("") +
      '<div class="sum total"><span>' + T("total") + "</span><b>" + money(res.total) + "</b></div></div>" : "";
    $("#app").innerHTML = '<div class="done"><div class="check"><span>✓</span></div>' + body + receipt +
      (res.next === "receipt" ? "" : '<button class="linkbtn" id="to-chat" style="margin-top:18px">' + T("back_chat") + "</button>") +
      '</div><div class="dock">' + (res.next === "receipt" ? '<button class="btn block" id="to-chat">' + T("send_receipt") + " <i>→</i></button>" :
        '<button class="btn block" data-go="track">' + T("track_my") + " <i>→</i></button>") + "</div>";
    loadLive();
    refreshMe();
  }

  // ---------------- navigation ----------------
  function go(v) {
    view = v;
    window.onscroll = null;
    clearInterval(trackTimer); trackTimer = null;
    if (v !== "chapa") { clearInterval(payTimer); payTimer = null; }
    if (window.GHStaff) window.GHStaff.stop();
    if (v === "staff" && window.GHStaff) { window.GHStaff.open(me.role); syncBack(); return; }
    if (v === "track") { renderTrack(); loadLive(); trackTimer = setInterval(loadLive, 5000); }
    else if (v === "cart") renderCart();
    else if (v === "history") renderHistory();
    else if (v === "chapa") renderChapa();
    else { view = "menu"; renderMenu(); }
    window.scrollTo(0, 0);
    syncBack();
  }
  function syncBack() {
    if (!tg || !tg.BackButton) return;
    if (sheetItem || ["cart", "track", "history", "chapa"].includes(view) || (view === "staff" && window.GHStaff && window.GHStaff.canGoBack())) tg.BackButton.show(); else tg.BackButton.hide();
  }
  function toast(msg) {
    const el = $("#toast"); el.textContent = msg; el.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => (el.hidden = true), 2200);
  }
  function confirmBox(text) {
    return new Promise((ok) => {
      if (tg && tg.showConfirm && tg.isVersionAtLeast && tg.isVersionAtLeast("6.2")) tg.showConfirm(text, ok);
      else ok(window.confirm(text));
    });
  }

  document.addEventListener("click", async (e) => {
    const el = e.target.closest("button, .tile, .slide");
    if (!el || el.disabled) return;
    const d = el.dataset;
    if (d.quick) {
      e.stopPropagation();
      const it = items[d.quick];
      if (it.sold_out) { toast(t("sold_out_toast", { name: it.name })); return; }
      if (it.variants.length) return openSheet(it.id);
      add(it.id, 1); refreshMenuBits(); toast(t("added", { name: it.name }));
      return;
    }
    if (d.go) return go(d.go);
    if (d.langs) return langSheet();
    if (d.setlang) return setLang(d.setlang);
    if (d.rider) { const u = "https://t.me/" + M.bot_username + "?start=rider"; if (tg && tg.openTelegramLink) tg.openTelegramLink(u); else window.open(u, "_blank"); return; }
    if (d.cat) { const s = $("#sec-" + CSS.escape(d.cat)); if (s) window.scrollTo({ top: s.offsetTop - 104, behavior: "smooth" }); return; }
    if (d.item && view === "menu") return openSheet(d.item);
    if (d.variant && sheetItem) { sheetItem.variant = d.variant; renderSheet(); haptic("light"); return; }
    if (d.sq && sheetItem) { sheetItem.qty = Math.max(1, Math.min(99, sheetItem.qty + Number(d.sq))); renderSheet(); haptic("light"); return; }
    if (el.id === "sheet-add" && sheetItem) {
      const { it, variant, qty } = sheetItem;
      add(it.variants.length ? it.id + ":" + variant : it.id, qty);
      closeSheet(); refreshMenuBits(); toast(t("added_n", { n: qty, name: it.name }));
      return;
    }
    if (d.line) { add(d.line, Number(d.n)); return renderCart(); }
    if (d.drink) { add(d.drink, 1); toast(t("added", { name: items[d.drink].name })); return renderCart(); }
    if (d.ful) { form.fulfillment = d.ful; save(); haptic("light"); return renderCart(); }
    if (d.pay) { form.payment = d.pay; save(); haptic("light"); return renderCart(); }
    if (d.when) { form.when = d.when === "later" ? (slots()[0] || null) : null; save(); haptic("light"); return renderCart(); }
    if (d.promo === "apply") return applyPromo();
    if (d.promo === "clear") { form.promo = ""; save(); return renderCart(); }
    if (d.place) return usePlace(d.place);
    if (d.saveplace) return savePlaceSheet();
    if (d.saveas) return savePlace(d.saveas);
    if (d.again) return orderAgain(d.again);
    if (d.cancel) {
      if (!(await confirmBox(t("cancel_confirm")))) return;
      try { live = (await api("/api/cancel", { id: Number(d.cancel) })).orders || []; toast(t("cancelled_toast")); haptic("ok"); renderTrack(); }
      catch (err) { toast(err.message); loadLive(); }
      return;
    }
    if (d.rate) {
      const body = { id: Number(d.id) }; body[d.rate] = Number(d.n);
      try {
        const r = await api("/api/rate", body);
        const o = live.find((x) => x.id === Number(d.id));
        if (o) { o.rating = r.rating; o.rider_rating = r.rider_rating; }
        toast(t("thanks_rating")); haptic("ok"); renderTrack();
      } catch (err) { toast(err.message); }
      return;
    }
    if (d.copy) { try { await navigator.clipboard.writeText(d.copy); } catch (err) {} toast(t("copied", { x: d.copy })); return; }
    if (el.id === "place") return placeOrder();
    if (el.id === "verify-go") return verifyPhone();
    if (el.id === "pay-open") { const p = pendingPay(); if (p) openPayPage(p.url); return; }
    if (el.id === "pay-check") return checkPay(true);
    if (el.id === "pin-open") return openPicker();
    if (el.id === "pin-me") return findMe(true);
    if (el.id === "pin-ok" && maps.picker) {
      const c = maps.picker.map.getCenter();
      form.lat = Math.round(c.lat * 1e6) / 1e6; form.lon = Math.round(c.lng * 1e6) / 1e6; save();
      closeSheet(); haptic("ok"); renderCart(); return;
    }
    if (el.id === "to-chat") { if (tg) tg.close(); else go("menu"); return; }
    if (el.id === "share-phone") {
      tg.requestContact((ok, res) => {
        const p = ok && res && res.responseUnsafe && res.responseUnsafe.contact && res.responseUnsafe.contact.phone_number;
        if (ok && res && res.response) api("/api/verify-phone", { response: res.response }).then(() => { me.verified = true; }).catch(() => {});
        if (p) { form.phone = p.startsWith("+") ? p : "+" + p; save(); renderCart(); }
        else if (ok) setTimeout(() => api("/api/me", {}).then((r) => { if (r.phone) { form.phone = r.phone; me.verified = !!r.verified; save(); renderCart(); } }).catch(() => {}), 1200);
      });
    }
  });
  $("#sheet-backdrop").addEventListener("click", closeSheet);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && view === "chapa") checkPay(false); });

  // ---------------- start ----------------
  async function refreshMe() {
    if (!initData) return;
    try {
      const r = await api("/api/me", {});
      me = { role: r.role, open: r.open !== false, places: r.places || {}, loyalty: r.loyalty, verified: !!r.verified };
      if (!localStorage.getItem("gh_lang") && r.lang) { lang = I.pick(r.lang); document.documentElement.lang = lang; }
      if (!form.phone && r.phone) form.phone = r.phone;
      if (!form.address && r.address) form.address = r.address;
      if (form.lat == null && r.pin) { form.lat = r.pin.lat; form.lon = r.pin.lon; }
      save();
    } catch (e) {}
  }
  async function start() {
    document.documentElement.lang = lang;
    if (tg) {
      tg.ready(); tg.expand();
      try { tg.setHeaderColor("#F4F6F2"); tg.setBackgroundColor("#F4F6F2"); tg.disableVerticalSwipes && tg.disableVerticalSwipes(); } catch (e) {}
      tg.BackButton && tg.BackButton.onClick(() => {
        if (sheetItem) closeSheet();
        else if (view === "staff" && window.GHStaff && window.GHStaff.back()) syncBack();
        else go("menu");
      });
    }
    try {
      M = await api("/api/menu");
    } catch (e) {
      $("#app").innerHTML = '<div class="empty" style="padding-top:120px">Couldn\'t load the menu.<br>Please close and open again.</div>';
      return;
    }
    items = Object.fromEntries(M.items.map((i) => [i.id, i]));
    for (const k of Object.keys(cart)) if (!resolve(k)) delete cart[k];   // dishes that left the menu
    save();
    me.open = M.open !== false;
    const wantStaff = location.hash === "#staff";
    if (!wantStaff) renderMenu();
    if (!initData) { if (wantStaff) renderMenu(); return; }
    await refreshMe();
    if (wantStaff && me.role) return go("staff");
    if (pendingPay()) go("chapa");   // back from the payment page
    else if (view === "menu") renderMenu();
    loadLive();
    setInterval(() => { if (view === "menu" && !document.hidden) loadLive(); }, 30000);
  }
  // shared with staff.js
  window.GH = { tg, initData, $, esc, api, money, haptic, toast, clock, items: () => items, menu: () => M, go, syncBack,
    mountMap, mark, sweep, fit, locate, kmText, distKm, JIMMA, maps: () => maps,
    setView: (v) => { view = v; }, setSheet: (html) => { $("#sheet").innerHTML = html; $("#sheet").hidden = false; $("#sheet-backdrop").hidden = false; },
    closeSheet: () => { $("#sheet").hidden = true; $("#sheet-backdrop").hidden = true; },
    refreshMenu: async () => { M = await api("/api/menu"); items = Object.fromEntries(M.items.map((i) => [i.id, i])); me.open = M.open !== false; } };
  start();
})();

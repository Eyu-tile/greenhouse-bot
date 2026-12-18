/* GREEN HOUSE Mini App: browse the menu, build a cart, check out, follow the order live.
   The team's screens (admin, kitchen, rider) are in staff.js. Plain JS, no build step. */
(() => {
  "use strict";
  const tg = window.Telegram && window.Telegram.WebApp;
  const initData = (tg && tg.initData) || "";
  const $ = (sel, el = document) => el.querySelector(sel);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const haptic = (kind) => { try { tg && tg.HapticFeedback && (kind === "ok" ? tg.HapticFeedback.notificationOccurred("success") : tg.HapticFeedback.impactOccurred(kind || "light")); } catch (e) {} };
  const ICON_BAG = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 8.5h15l-1.3 10.4a2.3 2.3 0 0 1-2.3 2H8.1a2.3 2.3 0 0 1-2.3-2L4.5 8.5z"/><path d="M8.5 11V7.5a3.5 3.5 0 0 1 7 0V11"/></svg>';
  const ICON_SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';

  const VER = ((document.currentScript && document.currentScript.src) || "").split("v=")[1] || "";
  let M = null;                 // menu payload from /api/menu
  let items = {};               // id -> item
  let cart = load("gh_cart", {});
  let form = Object.assign({ fulfillment: "delivery", address: "", phone: "", notes: "", payment: "cash", lat: null, lon: null }, load("gh_form", {}));
  let view = "menu";
  let query = "";
  let sheetItem = null;
  let placing = false;
  let me = { role: null, open: true };   // from /api/me
  let live = [];                          // the customer's orders in progress
  let trackTimer = null;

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
  function fee() { return form.fulfillment === "delivery" ? M.restaurant.delivery_fee : 0; }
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
    if (!res.ok) throw new Error(data.error || "Something went wrong. Please try again.");
    return data;
  }

  // ---------------- render: menu ----------------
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
    $("#app").innerHTML =
      '<div class="top"><div class="brand"><img src="/assets/logo.png" alt="">' + esc(r.name) + '</div>' +
      '<div class="top-r">' + (me.role ? '<button class="staff-pill" data-go="staff">' + (me.role === "rider" ? "🛵" : me.role === "kitchen" ? "🍳" : "📋") + " STAFF</button>" : "") +
      '<button class="cart-pill" data-go="cart">' + ICON_BAG + (count() ? "<b>" + count() + "</b>" : "") + "</button></div></div>" +
      (me.open ? "" : '<div class="closed">😴 We\'re not taking orders right now. You can still look around!</div>') +
      liveStrip() +
      (q ? "" : hero(best)) +
      '<label class="search">' + ICON_SEARCH + '<input id="q" placeholder="Search burgers, juice, pizza…" value="' + esc(query) + '" autocomplete="off"></label>' +
      '<nav class="chips" id="chips">' + M.categories.map((c) => '<button class="chip" data-cat="' + esc(c.id) + '">' + esc(c.emoji) + " " + esc(c.name) + "</button>").join("") + "</nav>" +
      (sections || '<div class="empty">Nothing matches “' + esc(query) + '”.</div>') +
      '<div class="foot"><b>' + esc(r.name) + "</b>" + esc(r.subtitle || "") + (r.address ? " · " + esc(r.address) : "") + "</div>" +
      cartBar();
    bindMenu();
  }

  function hero(best) {
    if (!best.length) return "";
    const slides = best.map((i, n) =>
      '<div class="slide" data-item="' + esc(i.id) + '"><div class="kicker">' + (i.best_seller ? "Best seller" : i.chef_special ? "Chef special" : esc(catOf(i).name)) +
      " · " + String(n + 1).padStart(2, "0") + '</div><div class="name display">' + esc(i.name) + '</div><div class="from">' +
      (i.variants.length ? "FROM" : "PRICE") + '</div><div class="price">' + money(fromPrice(i)) + '</div><div class="glow"></div>' +
      '<img class="dish" src="' + esc(i.image) + '" alt=""><button class="btn add" data-item="' + esc(i.id) + '">ORDER <i>→</i></button></div>').join("");
    const dots = best.length > 1 ? best.map((_, n) => "<i" + (n ? "" : ' class="on"') + "></i>").join("") : "";
    return '<div class="hero"><div class="hero-track" id="hero">' + slides + '</div><div class="dots" id="dots">' + dots + "</div>" +
      '<div class="ring"><span>' + (M.restaurant.delivery_fee ? "DELIVERY<b>" + money(M.restaurant.delivery_fee) + "</b>" : "DELIVERY<b>FREE</b>") + "</span></div></div>";
  }

  function tile(i) {
    const q = itemQty(i.id);
    const badge = i.sold_out ? '<span class="badge out">SOLD OUT</span>' : i.best_seller ? '<span class="badge">BEST</span>' : i.chef_special ? '<span class="badge chef">CHEF</span>' : "";
    return '<div class="tile' + (i.sold_out ? " soldout" : "") + '" data-item="' + esc(i.id) + '">' + badge + (q ? '<span class="qtyb">' + q + "</span>" : "") +
      '<div class="pic"><div class="g"></div>' + img(i) + '</div><div class="nm">' + esc(i.name) + '</div><div class="row"><div>' +
      (i.variants.length ? "<small>FROM</small>" : "") + '<div class="price">' + money(fromPrice(i)) + '</div></div><button class="plus" data-quick="' +
      esc(i.id) + '" aria-label="Add">+</button></div></div>';
  }

  // ---------------- live order (tracker) ----------------
  const STEP_NAMES = { new: "Placed", accepted: "Cooking", ready: "Ready", out_for_delivery: "On the way", delivered: "Delivered", rejected: "Cancelled" };
  function liveStrip() {
    const o = live.find((x) => x.status !== "delivered" && x.status !== "rejected");
    if (!o) return "";
    return '<button class="live" data-go="track"><span class="pulse"></span><span class="t"><b>' + esc(o.code) + " · " + esc(stepLabel(o)) +
      "</b><small>" + esc(liveHint(o)) + '</small></span><span class="arr">TRACK →</span></button>';
  }
  function stepLabel(o) {
    if (o.status === "ready") return o.fulfillment === "pickup" ? "Ready for pickup" : "Ready";
    if (o.status === "delivered") return o.fulfillment === "pickup" ? "Picked up" : "Delivered";
    return STEP_NAMES[o.status] || o.status;
  }
  function clock(t) { return new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
  function liveHint(o) {
    if (o.status === "new") return "Waiting for the restaurant to accept";
    if (o.status === "accepted" && o.eta && o.accepted) return "Ready around " + clock(o.accepted + o.eta * 60);
    if (o.status === "ready") return o.fulfillment === "pickup" ? "Come and get it!" : "Waiting for the rider";
    if (o.status === "out_for_delivery") return (o.rider_name || "Your rider") + " is on the way";
    return "";
  }
  async function loadLive() {
    if (!initData) return;
    try { live = (await api("/api/my-orders", {})).orders || []; } catch (e) { return; }
    if (view === "track") renderTrack();
    else if (view === "menu") { const old = $(".live"); const fresh = liveStrip(); if (old) old.outerHTML = fresh || ""; else if (fresh) { const top = $(".top"); top && top.insertAdjacentHTML("afterend", fresh); } }
  }
  function renderTrack() {
    view = "track"; syncBack();
    const o = live[0];
    if (!o) { $("#app").innerHTML = pageHead("Your order") + '<div class="empty" style="padding-top:80px">No orders yet.</div>'; return; }
    const steps = o.fulfillment === "pickup" ? ["new", "accepted", "ready", "delivered"] : ["new", "accepted", "ready", "out_for_delivery", "delivered"];
    const at = steps.indexOf(o.status);
    const names = { new: "Order placed", accepted: "Cooking", ready: o.fulfillment === "pickup" ? "Ready for pickup" : "Packed & ready", out_for_delivery: "On the way", delivered: o.fulfillment === "pickup" ? "Picked up" : "Delivered" };
    const times = { new: o.created, accepted: o.accepted, ready: o.ready, out_for_delivery: o.out, delivered: o.done };
    const rejected = o.status === "rejected";
    const stepper = rejected ? '<div class="card"><p style="margin:0">😔 Sorry, the restaurant couldn\'t take this order. ' + (o.paid || (o.payment || "").startsWith("transfer") ? "Your payment will be refunded. " : "") + "Please call us.</p></div>" :
      '<div class="card steps">' + steps.map((st, n) => '<div class="step' + (n < at ? " past" : n === at ? " now" : "") + '"><i></i><div><b>' + esc(names[st]) + "</b>" +
        (times[st] && n <= at ? "<small>" + clock(times[st]) + "</small>" : n === at + 1 && st === "ready" && o.eta && o.accepted ? "<small>around " + clock(o.accepted + o.eta * 60) + "</small>" : "") + "</div></div>").join("") + "</div>";
    const out = o.status === "out_for_delivery";
    const showMap = !rejected && o.fulfillment === "delivery" && (out || o.status === "ready") && (o.lat != null || o.rider_pos);
    const trip = o.trip && o.trip.km != null ? '<div class="trip"><b>' + kmText(o.trip.km) + "</b> away · about <b>" + o.trip.min + " min</b></div>" :
      out ? '<div class="trip muted">Waiting for the rider\'s location…</div>' : "";
    const mapCard = showMap ? '<div class="card map-card"><div id="track-slot" class="map-slot tall"></div>' + trip + "</div>" : "";
    const rider = o.status === "out_for_delivery" && o.rider_name ? '<div class="card rider-card"><div class="av">🛵</div><div class="t"><small>YOUR RIDER</small><b>' + esc(o.rider_name) + "</b></div>" +
      (o.rider_phone ? '<a class="call" href="tel:' + esc(o.rider_phone) + '">📞 CALL</a>' : "") + "</div>" : "";
    $("#app").innerHTML = pageHead("Order " + o.code) +
      '<div class="track-hero"><div class="kicker">' + esc(rejected ? "Cancelled" : stepLabel(o)) + '</div><h1 class="display">' + esc(liveHint(o) || (o.status === "delivered" ? "Enjoy your meal!" : "")) + "</h1></div>" +
      rider + mapCard + stepper +
      '<div class="card receipt"><h3>' + (o.fulfillment === "pickup" ? "Pickup" : "Delivery") + " order</h3>" + o.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.name) +
        "</span><span>" + money(l.total) + "</span></div>").join("") + '<div class="sum total"><span>Total</span><b>' + money(o.total) + "</b></div></div></div>";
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

  function cartBar() {
    const n = count();
    return '<div class="bar' + (n ? " show" : "") + '" id="bar"><div class="l"><small>' + n + " item" + (n === 1 ? "" : "s") +
      "</small><b>" + money(subtotal()) + '</b></div><button class="go" data-go="cart">VIEW CART →</button></div>';
  }

  function refreshMenuBits() {
    // cheap update after add/remove, without rebuilding the page (keeps scroll position)
    document.querySelectorAll(".tile").forEach((el) => {
      const q = itemQty(el.dataset.item);
      let b = $(".qtyb", el);
      if (q && !b) { b = document.createElement("span"); b.className = "qtyb"; el.prepend(b); }
      if (b) { if (q) b.textContent = q; else b.remove(); }
    });
    const pill = $(".cart-pill");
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

  // ---------------- dish sheet ----------------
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
    const pos = M.items.filter((i) => i.category === it.category).indexOf(it) + 1;
    const total = M.items.filter((i) => i.category === it.category).length;
    const tags = [it.best_seller && "BEST SELLER", it.chef_special && "CHEF SPECIAL", (c.name || "").toUpperCase()].filter(Boolean);
    $("#sheet").innerHTML = '<div class="grab"></div><div class="stage"><div class="g"></div>' + img(it) +
      '<div class="idx">[ ' + String(pos).padStart(2, "0") + " / " + String(total).padStart(2, "0") + ' ]</div></div>' +
      '<div class="tags">' + tags.map((t) => "<span>" + esc(t) + "</span>").join("") + "</div>" +
      '<h1 class="display">' + esc(it.name) + "</h1>" + (it.desc ? '<p class="desc">' + esc(it.desc) + "</p>" : "") +
      (it.variants.length ? '<div class="seg">' + it.variants.map((v) => '<button data-variant="' + v.id + '" class="' + (v.id === variant ? "on" : "") + '">' + esc(v.name) + "<small>" + money(v.price) + "</small></button>").join("") + "</div>" : "") +
      '<div class="buy"><div class="stepper"><button data-sq="-1">−</button><span>' + qty + '</span><button data-sq="1">+</button></div>' +
      (it.sold_out ? '<button class="btn" disabled>SOLD OUT TODAY</button></div>' : '<button class="btn" id="sheet-add">ADD · ' + money(price * qty) + " <i>+</i></button></div>");
  }

  // ---------------- render: cart / checkout ----------------
  function renderCart() {
    const ls = lines();
    if (!ls.length) {
      $("#app").innerHTML = pageHead("Your order") + '<div class="empty" style="padding-top:80px">Your cart is empty.<br><br><button class="btn" data-go="menu">SEE THE MENU <i>→</i></button></div>';
      return;
    }
    const pays = [];
    if (M.payments.cash) pays.push({ id: "cash", ic: "💵", t: "Cash", s: form.fulfillment === "delivery" ? "Pay the rider when it arrives" : "Pay when you pick up" });
    M.payments.transfers.forEach((a) => pays.push({ id: "tr:" + a.index, ic: a.name.toLowerCase().includes("tele") ? "📱" : "🏦", t: a.name, s: "Transfer to " + a.account }));
    if (M.payments.card) pays.push({ id: "card", ic: "💳", t: "Card", s: "Pay securely in Telegram" });
    if (!pays.some((p) => p.id === form.payment)) form.payment = pays[0] ? pays[0].id : "";
    const drinks = showsDrinks() ? M.upsell.items.map((id) => items[id]).filter((d) => d && !cart[d.id] && !d.sold_out) : [];
    const gone = ls.filter((l) => l.r.item.sold_out);
    const f = form.fulfillment;
    const canContact = tg && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9") && tg.requestContact;
    $("#app").innerHTML = pageHead("Your order") +
      '<div class="card"><h3>' + count() + " item" + (count() === 1 ? "" : "s") + "</h3>" + ls.map((l) =>
        '<div class="line' + (l.r.item.sold_out ? " gone" : "") + '"><div class="th">' + img(l.r.item) + '</div><div class="t"><b>' + esc(l.r.name) + "</b>" + (l.r.item.sold_out ? '<span class="out">SOLD OUT · remove it</span>' : '<span class="price">' + money(l.r.price * l.qty) + "</span>") +
        '</span></div><div class="stepper"><button data-line="' + esc(l.key) + '" data-n="-1">−</button><span>' + l.qty + '</span><button data-line="' + esc(l.key) + '" data-n="1">+</button></div></div>').join("") + "</div>" +
      (drinks.length ? '<div class="card"><h3>' + esc(M.upsell.title || "Something to drink?") + '</h3><div class="drinks">' + drinks.map((d) =>
        '<div class="drink">' + img(d) + "<b>" + esc(d.name) + '</b><span class="price">' + money(d.price) + '</span><button class="plus" data-drink="' + esc(d.id) + '">+</button></div>').join("") + "</div></div>" : "") +
      '<div class="card"><h3>Notes for the kitchen</h3><textarea class="field" id="notes" rows="2" placeholder="e.g. no onions, extra spicy">' + esc(form.notes) + "</textarea></div>" +
      '<div class="card"><h3>How do you want it?</h3><div class="seg" style="margin-top:0"><button data-ful="delivery" class="' + (f === "delivery" ? "on" : "") + '">🛵 Delivery<small>' +
      (M.restaurant.delivery_fee ? money(M.restaurant.delivery_fee) : "FREE") + '</small></button><button data-ful="pickup" class="' + (f === "pickup" ? "on" : "") + '">🏠 Pickup<small>' + esc(M.restaurant.address || "AT THE SHOP") + "</small></button></div>" +
      (f === "delivery" ? pinCard() + '<textarea class="field" id="address" rows="2" style="margin-top:8px" placeholder="' + (form.lat != null ? "Landmarks for the rider: gate colour, building, floor" : "Where should we deliver? (area, street, landmark)") + '">' + esc(form.address) + "</textarea>" : "") +
      '<input class="field" id="phone" inputmode="tel" style="margin-top:8px" placeholder="Phone number' + (f === "delivery" ? " for the rider" : " (optional)") + '" value="' + esc(form.phone) + '">' +
      (canContact ? '<button class="linkbtn" id="share-phone">📱 Use my Telegram number</button>' : "") + "</div>" +
      '<div class="card"><h3>Payment</h3>' + pays.map((p) => '<button class="pay' + (p.id === form.payment ? " on" : "") + '" data-pay="' + p.id + '"><span class="ic">' + p.ic +
        '</span><span class="t"><b>' + esc(p.t) + "</b><small>" + esc(p.s) + '</small></span><span class="dot"></span></button>').join("") + "</div>" +
      '<div class="card"><div class="sum"><span>Subtotal</span><span>' + money(subtotal()) + '</span></div><div class="sum"><span>' + (f === "delivery" ? "Delivery" : "Pickup") + "</span>" +
      (fee() ? "<span>" + money(fee()) + "</span>" : '<span class="free">FREE</span>') + '</div><div class="sum total"><span>Total</span><b>' + money(subtotal() + fee()) + "</b></div></div>" +
      '<div class="err" id="err"' + (gone.length || !me.open ? "" : " hidden") + ">" + (!me.open ? "We're not taking orders right now. Please try again a bit later." : gone.length ? "Sold out today: " + esc(gone.map((l) => l.r.name).join(", ")) + ". Please remove it to continue." : "") + "</div>" +
      '<div class="dock"><button class="btn block" id="place"' + (placing || gone.length || !me.open ? " disabled" : "") + ">" + (placing ? "PLACING…" : "PLACE ORDER · " + money(subtotal() + fee())) + " <i>→</i></button></div>";
    ["notes", "address", "phone"].forEach((k) => { const el = $("#" + k); if (el) el.addEventListener("input", () => { form[k] = el.value; save(); }); });
  }

  function pinCard() {
    const on = form.lat != null;
    const shop = shopPoint();
    const km = on && shop ? distKm(shop, [form.lat, form.lon]) : null;
    return '<button class="pin-card' + (on ? " on" : "") + '" id="pin-open"><span class="pin-ic">📍</span><span class="t"><b>' + (on ? "Pinned on the map ✓" : "Pin your door on the map") + "</b><small>" +
      (on ? (km != null ? kmText(km) + " from us · " : "") + "tap to change" : "The rider comes straight to you, no calls needed") + '</small></span><span class="arr">' + (on ? "EDIT" : "PIN") + "</span></button>";
  }
  async function openPicker() {
    const start = form.lat != null ? [form.lat, form.lon] : shopPoint() || JIMMA;
    $("#sheet").innerHTML = '<div class="grab"></div><h3 class="display picker-h">Where should we deliver?</h3><p class="hint" style="margin:2px 0 10px">Move the map so the pin sits on your door.</p>' +
      '<div class="picker"><div id="picker-slot" class="map-slot"></div><div class="center-pin"><span>📍</span></div><button class="locate" id="pin-me">◎ My location</button></div>' +
      '<div class="err" id="pin-err" hidden></div><button class="btn block" id="pin-ok" style="margin-top:14px">CONFIRM THIS SPOT <i>✓</i></button>';
    $("#sheet").hidden = false; $("#sheet-backdrop").hidden = false; sheetItem = { picker: true }; syncBack();
    try {
      const m = await mountMap("picker-slot", "picker", start, form.lat != null ? 17 : 15);
      if (m) m.map.setView(start, form.lat != null ? 17 : 15);
      if (form.lat == null) findMe(false);
    } catch (e) { const er = $("#pin-err"); er.textContent = e.message; er.hidden = false; }
  }
  async function findMe(loud) {
    const btn = $("#pin-me"); if (btn) btn.textContent = "◎ Finding you…";
    try {
      const p = await locate();
      const m = maps.picker;
      if (m && $("#pin-ok")) m.map.setView([p.lat, p.lon], 17);
      haptic("light");
    } catch (e) { if (loud) toast(e.message); }
    const b2 = $("#pin-me"); if (b2) b2.textContent = "◎ My location";
  }

  function pageHead(title) {
    return '<div class="page"><div class="page-head"><button class="back" data-go="menu">←</button><h1 class="display">' + esc(title) + "</h1></div>";
  }

  async function placeOrder() {
    if (placing) return;
    const err = $("#err");
    const fail = (m) => { err.textContent = m; err.hidden = false; err.scrollIntoView({ behavior: "smooth", block: "center" }); haptic("heavy"); };
    if (!initData) return fail("Open this from the GREEN HOUSE bot in Telegram to place an order.");
    if (form.fulfillment === "delivery" && !form.address.trim() && form.lat == null) return fail("Please pin your door on the map, or tell us where to deliver.");
    if (form.fulfillment === "delivery" && form.phone.replace(/\D/g, "").length < 9) return fail("Please add a phone number the rider can call.");
    placing = true; renderCart();
    try {
      const res = await api("/api/order", { cart, fulfillment: form.fulfillment, address: form.address, phone: form.phone, notes: form.notes, payment: form.payment, lat: form.lat, lon: form.lon });
      if (res.next === "invoice" && tg && tg.openInvoice) {
        tg.openInvoice(res.invoice_url, (status) => {
          placing = false;
          if (status === "paid") { cart = {}; form.notes = ""; save(); renderDone({ next: "paid", total: res.total }); }
          else renderCart();
        });
        return;
      }
      res.lines = lines(); res.fulfillment = form.fulfillment;
      cart = {}; form.notes = ""; save();
      placing = false;
      renderDone(res);
    } catch (e) {
      placing = false; renderCart(); const el = $("#err"); el.textContent = e.message; el.hidden = false; haptic("heavy");
    }
  }

  // ---------------- render: done ----------------
  function renderDone(res) {
    view = "done"; syncBack();
    haptic("ok");
    let body;
    if (res.next === "receipt") {
      const a = res.account;
      body = '<div class="kicker">Almost done</div><h1 class="display">Send ' + money(res.total) + "</h1><p>Transfer to the account below, then send a screenshot of the receipt in the chat. We start cooking once it arrives.</p>" +
        '<div class="acct"><small>' + esc(a.name) + (a.holder ? " · " + esc(a.holder) : "") + '</small><div class="num">' + esc(a.account) + '</div><button class="linkbtn" data-copy="' + esc(a.account) + '">⧉ Copy number</button></div>';
    } else if (res.next === "paid") {
      body = '<div class="kicker">Paid</div><h1 class="display">Thank you!</h1><p>Your payment went through and the order is on its way to the kitchen. Updates come in the chat.</p>';
    } else {
      body = '<div class="kicker">Order placed</div><h1 class="display">' + esc(res.code || "") + "</h1><p>It's with the kitchen now. We'll send every update in the chat: accepted, ready, on the way.</p>";
    }
    const receipt = res.lines && res.lines.length ? '<div class="card receipt"><h3>' + (res.fulfillment === "pickup" ? "Pickup" : "Delivery") + " order</h3>" +
      res.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.r.name) + "</span><span>" + money(l.qty * l.r.price) + "</span></div>").join("") +
      '<div class="sum total"><span>Total</span><b>' + money(res.total) + "</b></div></div>" : "";
    $("#app").innerHTML = '<div class="done"><div class="check"><span>✓</span></div>' + body + receipt +
      (res.next === "receipt" ? "" : '<button class="linkbtn" id="to-chat" style="margin-top:18px">Back to the chat</button>') +
      '</div><div class="dock">' + (res.next === "receipt" ? '<button class="btn block" id="to-chat">SEND RECEIPT IN CHAT <i>→</i></button>' :
        '<button class="btn block" data-go="track">TRACK MY ORDER <i>→</i></button>') + "</div>";
    loadLive();
  }

  // ---------------- navigation ----------------
  function go(v) {
    view = v;
    window.onscroll = null;
    clearInterval(trackTimer); trackTimer = null;
    if (window.GHStaff) window.GHStaff.stop();
    if (v === "staff" && window.GHStaff) { window.GHStaff.open(me.role); syncBack(); return; }
    if (v === "track") { renderTrack(); loadLive(); trackTimer = setInterval(loadLive, 5000); }
    else if (v === "cart") renderCart(); else { view = "menu"; renderMenu(); }
    window.scrollTo(0, 0);
    syncBack();
  }
  function syncBack() {
    if (!tg || !tg.BackButton) return;
    if (sheetItem || view === "cart" || view === "track" || (view === "staff" && window.GHStaff && window.GHStaff.canGoBack())) tg.BackButton.show(); else tg.BackButton.hide();
  }
  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.hidden = false;
    clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), 1800);
  }

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("button, .tile, .slide");
    if (!t) return;
    const d = t.dataset;
    if (d.quick) {
      e.stopPropagation();
      const it = items[d.quick];
      if (it.sold_out) { toast("Sorry, " + it.name + " is sold out today"); return; }
      if (it.variants.length) return openSheet(it.id);
      add(it.id, 1); refreshMenuBits(); toast("Added " + it.name);
      return;
    }
    if (d.go) return go(d.go);
    if (d.cat) { const s = $("#sec-" + CSS.escape(d.cat)); if (s) window.scrollTo({ top: s.offsetTop - 104, behavior: "smooth" }); return; }
    if (d.item && view === "menu") return openSheet(d.item);
    if (d.variant && sheetItem) { sheetItem.variant = d.variant; renderSheet(); haptic("light"); return; }
    if (d.sq && sheetItem) { sheetItem.qty = Math.max(1, Math.min(99, sheetItem.qty + Number(d.sq))); renderSheet(); haptic("light"); return; }
    if (t.id === "sheet-add" && sheetItem) {
      const { it, variant, qty } = sheetItem;
      add(it.variants.length ? it.id + ":" + variant : it.id, qty);
      closeSheet(); refreshMenuBits(); toast("Added " + qty + " × " + it.name);
      return;
    }
    if (d.line) { add(d.line, Number(d.n)); return renderCart(); }
    if (d.drink) { add(d.drink, 1); toast("Added " + items[d.drink].name); return renderCart(); }
    if (d.ful) { form.fulfillment = d.ful; save(); haptic("light"); return renderCart(); }
    if (d.pay) { form.payment = d.pay; save(); haptic("light"); return renderCart(); }
    if (d.copy) { try { await navigator.clipboard.writeText(d.copy); } catch (err) {} toast("Copied " + d.copy); return; }
    if (t.id === "place") return placeOrder();
    if (t.id === "pin-open") return openPicker();
    if (t.id === "pin-me") return findMe(true);
    if (t.id === "pin-ok" && maps.picker) {
      const c = maps.picker.map.getCenter();
      form.lat = Math.round(c.lat * 1e6) / 1e6; form.lon = Math.round(c.lng * 1e6) / 1e6; save();
      closeSheet(); haptic("ok"); renderCart(); return;
    }
    if (t.id === "to-chat") { if (tg) tg.close(); else go("menu"); return; }
    if (t.id === "share-phone") {
      tg.requestContact((ok, res) => {
        const p = ok && res && res.responseUnsafe && res.responseUnsafe.contact && res.responseUnsafe.contact.phone_number;
        if (p) { form.phone = p.startsWith("+") ? p : "+" + p; save(); renderCart(); }
        else if (ok) setTimeout(() => api("/api/me", {}).then((me) => { if (me.phone) { form.phone = me.phone; save(); renderCart(); } }).catch(() => {}), 1200);
      });
    }
  });
  $("#sheet-backdrop").addEventListener("click", closeSheet);

  // ---------------- start ----------------
  async function start() {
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
    try {
      const r = await api("/api/me", {});
      me = { role: r.role, open: r.open !== false };
      if (!form.phone && r.phone) form.phone = r.phone;
      if (!form.address && r.address) form.address = r.address;
      if (form.lat == null && r.pin) { form.lat = r.pin.lat; form.lon = r.pin.lon; }
      save();
    } catch (e) {}
    if (wantStaff && me.role) return go("staff");
    if (view === "menu") renderMenu();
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

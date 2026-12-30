/* GREEN HOUSE Mini App: browse the menu, build a cart, check out, follow the order live.
   The team's screens (admin, kitchen, rider) are in staff.js; the words in three languages are in i18n.js.
   Plain JS, no build step. */
(() => {
  "use strict";
  // this copy's version (app.js?v=…): when the server has a newer one, reload at the next quiet moment
  const APPV = ((document.currentScript && /[?&]v=([^&]+)/.exec(document.currentScript.src)) || [])[1] || "";
  let stale = false;
  const tg = window.Telegram && window.Telegram.WebApp;
  // if telegram-web-app.js didn't load, Telegram still puts the signed data in the address (#tgWebAppData=…)
  const hashInit = () => { try { return new URLSearchParams(location.hash.slice(1)).get("tgWebAppData") || ""; } catch (e) { return ""; } };
  const initData = (tg && tg.initData) || hashInit();
  const $ = (sel, el = document) => el.querySelector(sel);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const haptic = (kind) => { try { tg && tg.HapticFeedback && (kind === "ok" ? tg.HapticFeedback.notificationOccurred("success") : tg.HapticFeedback.impactOccurred(kind || "light")); } catch (e) {} };
  const ICON_BAG = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 8.5h15l-1.3 10.4a2.3 2.3 0 0 1-2.3 2H8.1a2.3 2.3 0 0 1-2.3-2L4.5 8.5z"/><path d="M8.5 11V7.5a3.5 3.5 0 0 1 7 0V11"/></svg>';
  const ICON_SEARCH = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';
  const ICON_CLOCK = '<svg viewBox="0 0 24 24" fill="none" stroke="#0F2A1F" stroke-width="2.1" stroke-linecap="round"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>';

  // localStorage can throw (private mode, storage full, disabled): fall back to memory for this visit
  const store = (() => {
    const mem = {};
    return {
      get(k) { if (k in mem) return mem[k]; try { return localStorage.getItem(k); } catch (e) { return null; } },
      set(k, v) { mem[k] = String(v); try { localStorage.setItem(k, String(v)); } catch (e) {} },
      remove(k) { delete mem[k]; try { localStorage.removeItem(k); } catch (e) {} },
    };
  })();

  const VER = ((document.currentScript && document.currentScript.src) || "").split("v=")[1] || "";
  const I = window.GHT;
  let lang = I.pick(store.get("gh_lang") || (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.language_code) || navigator.language);
  const t = (k, v) => I.t(lang, k, v);
  const T = (k, v) => esc(t(k, v));

  let M = null;                 // menu payload from /api/menu
  let items = {};               // id -> item
  // "phone" or "table": an operator or waiter is putting an order in for a customer. They use the same
  // menu and cart, with their own cart and form kept apart from their personal ones.
  let take = "";
  const BLANK_FORM = { fulfillment: "delivery", address: "", phone: "", notes: "", payment: "cash", lat: null, lon: null, promo: "", when: null, order_key: "" };
  let cart = load("gh_cart", {});
  let form = Object.assign({}, BLANK_FORM, load("gh_form", {}));
  let view = "menu";
  let query = "";
  let sheetItem = null;
  let placing = false;
  let me = { role: null, open: true, places: {}, loyalty: null, verified: false };   // from /api/me
  let live = [];                          // the customer's recent orders
  let hist = null;                        // past orders, loaded when that page opens
  let quote = null, quoteKey = "", quoteSeq = 0;
  let payTimer = null;
  let liveTimer = null, liveSeq = 0, liveGen = 0, liveAt = 0, liveSig = "", trackSig = "";
  let cfgV = null;   // the shop's settings version: when it moves, fetch the menu (and the person's role) again
  let liveV = null, liveCtl = null, liveLoop = 0;   // the server's version of our orders; the waiting request
  let histErr = false;
  let orderErr = null;                    // { msg, sig }: shown until the order details change
  let offline = false;                    // showing the cached menu
  let hiddenAt = 0, menuAt = 0;

  function load(k, d) { try { return JSON.parse(store.get(k)) || d; } catch (e) { return d; } }
  function save() { store.set(take ? "gh_take_cart" : "gh_cart", JSON.stringify(cart)); store.set(take ? "gh_take_form" : "gh_form", JSON.stringify(form)); }
  function startTake(kind) {
    if (kind !== "phone" && kind !== "table") return;
    take = kind;
    cart = load("gh_take_cart", {});
    form = Object.assign({}, BLANK_FORM, { name: "", table: "" }, load("gh_take_form", {}), { when: null, promo: "" });
    if (form.take_kind !== kind) form.order_key = "";   // a phone order's key is never a table order's
    form.take_kind = kind;
    if (kind === "table") { form.fulfillment = "dinein"; form.payment = "cash"; }
    else if (form.fulfillment === "dinein") form.fulfillment = "delivery";
    if (form.payment !== "cash" && !/^tr:/.test(form.payment)) form.payment = "cash";
    quote = null; quoteKey = ""; orderErr = null; query = "";
    save(); go("menu");
  }
  function endTake(toStaff) {
    take = "";
    cart = load("gh_cart", {});
    form = Object.assign({}, BLANK_FORM, load("gh_form", {}));
    quote = null; quoteKey = ""; orderErr = null;
    if (toStaff) go("staff");
  }

  // ---------------- money + cart math ----------------
  function money(c) {
    const cur = (M && M.restaurant.currency) || "ETB";
    const v = c % 100 === 0 ? (c / 100).toLocaleString("en-US") : (c / 100).toLocaleString("en-US", { minimumFractionDigits: 2 });
    return cur + " " + v;
  }
  function resolve(key) {
    if (key.indexOf("build:") === 0) return window.GHBuild ? window.GHBuild.resolve(key) : null;   // a burger the customer built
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
  // take-away packing: a box for each pizza, foil for each other dish (the owner sets the prices; 0 = none)
  function packLines() {
    const q = fresh();
    if (q && q.pack) return q.pack;
    if (form.fulfillment === "dinein") return [];   // eaten here: no box, no foil
    const P = M.packaging || {};
    const n = { box: 0, foil: 0 };
    lines().forEach((l) => {
      const kind = (P.kinds || {})[l.r.item.category] || (l.r.item.build ? "foil" : "none");
      if (kind in n) n[kind] += l.qty;
    });
    return ["box", "foil"].filter((k) => P[k] > 0 && n[k]).map((k) => ({ kind: k, qty: n[k], unit: P[k], total: P[k] * n[k] }));
  }
  function packTotal() { return packLines().reduce((a, x) => a + x.total, 0); }
  function total() { const q = fresh(); return q ? q.total : subtotal() + fee() + packTotal(); }
  function packRows(pack) {
    return (pack || []).map((x) => '<div class="sum"><span>' + (x.kind === "box" ? "📦 " : "🧻 ") + x.qty + " × " + T("pack_" + x.kind) +
      ' <small class="muted">· ' + (packWas(x) ? '<s class="was">' + money(packWas(x)) + "</s> " : "") + money(x.unit) + "</small></span><span>" + money(x.total) + "</span></div>").join("");
  }
  // the box / foil price before the discount (shown struck through while it's on)
  function packWas(x) {
    const w = M && M.packaging && M.packaging.was;
    return w && w[x.kind] > x.unit ? w[x.kind] : 0;
  }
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
  const clock = shopClock;   // every time on screen is the shop's time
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
  // size: "thumb" (menu tiles, cart lines: the light 320 px file) or "full" (the dish sheet)
  function img(it, cls = "", size = "thumb") {
    if (it.build) return window.GHBuild.thumb(it.id);
    if (!it.image) return '<span style="font-size:40px">' + esc(catOf(it).emoji || "🍽") + "</span>";
    const src = size === "full" ? it.image : (it.thumb || it.image);
    // menu pictures load just before they scroll into view (phones on mobile data pay for every byte)
    const at = size === "full" || !lazyIO ? ' loading="lazy" src="' : ' data-src="';
    return '<img decoding="async" class="' + (it.cutout ? "" : "photo ") + cls + '"' + at + esc(src) + '" alt="">';
  }
  const lazyIO = "IntersectionObserver" in window ? new IntersectionObserver((seen) => seen.forEach((e) => {
    if (!e.isIntersecting) return;
    lazyIO.unobserve(e.target);
    e.target.src = e.target.getAttribute("data-src");
  }), { rootMargin: "400px 0px" }) : null;
  let lazyQueued = false;
  function lazyScan() {
    lazyQueued = false;
    document.querySelectorAll("img[data-src]:not([src]):not([data-watch])").forEach((im) => { im.setAttribute("data-watch", ""); lazyIO.observe(im); });
  }
  if (lazyIO) new MutationObserver(() => { if (!lazyQueued) { lazyQueued = true; requestAnimationFrame(lazyScan); } })
    .observe(document.body, { childList: true, subtree: true });
  function catOf(it) { return M.categories.find((c) => c.id === it.category) || {}; }
  function fromPrice(it) { return it.variants.length ? Math.min(...it.variants.map((v) => v.price)) : it.price; }
  // a menu discount is on: the old price struck through, then the new one (the server's prices are the new ones)
  function fromWas(it) {
    if (!it.variants.length) return it.was || 0;
    const v = it.variants.reduce((a, b) => (b.price < a.price ? b : a));
    return v.was || 0;
  }
  function priceHtml(it) {
    const was = fromWas(it), now = fromPrice(it);
    return (was && was > now ? '<s class="was">' + money(was) + "</s>" : "") + money(now);
  }
  function offTag(it) {
    const was = fromWas(it), now = fromPrice(it);
    if (!(was > now)) return "";
    return '<span class="badge sale">-' + (M.sale && M.sale.kind === "percent" ? M.sale.value + "%" : money(was - now)) + "</span>";
  }
  function saleBanner() {
    const s = M.sale;
    if (!s || !s.live) return "";
    const off = s.kind === "percent" ? s.value + "%" : money(s.value);
    const day = new Date((s.until - 1 + TZ() * 3600) * 1000).toLocaleDateString(lang === "en" ? "en-GB" : lang, { day: "numeric", month: "short", timeZone: "UTC" });
    return '<div class="sale-strip">🔥 <b>' + esc(s.title || T("sale_off", { off })) + "</b> " + (s.title ? esc(T("sale_off", { off })) + " " : "") +
      esc(s.scope === "all" ? T("sale_all") : T("sale_some")) + " · " + esc(T("sale_until", { day })) + "</div>";
  }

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
      js.onload = () => ok(window.L); js.onerror = () => { leaflet = null; fail(new Error(t("map_fail"))); };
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
  // forget the tracker maps of other orders (Leaflet keeps listeners and tiles alive otherwise)
  function dropMaps(keep) {
    for (const k of Object.keys(maps)) {
      if (k.startsWith("track:") && k !== keep) { try { maps[k].map.remove(); } catch (e) {} delete maps[k]; }
    }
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
        if (!navigator.geolocation) return fail(new Error(t("loc_none")));
        navigator.geolocation.getCurrentPosition((p) => ok({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy, heading: p.coords.heading }),
          (e) => fail(new Error(e.code === 1 ? t("loc_allow") : t("loc_fail"))), { enableHighAccuracy: true, timeout: 15000, maximumAge: 10000 });
      };
      if (!lm || !tg.isVersionAtLeast || !tg.isVersionAtLeast("8.0")) return viaBrowser();
      const ask = () => {
        if (!lm.isLocationAvailable) return viaBrowser();
        lm.getLocation((d) => {
          if (d) return ok({ lat: d.latitude, lon: d.longitude, accuracy: d.horizontal_accuracy, heading: d.course });
          if (lm.isAccessRequested && !lm.isAccessGranted) {
            fail(new Error(t("loc_off")));
            try { lm.openSettings(); } catch (e) {}
          } else viaBrowser();
        });
      };
      if (lm.isInited) ask(); else lm.init(ask);
    });
  }
  const shopPoint = () => (M && M.restaurant.location ? [M.restaurant.location.lat, M.restaurant.location.lon] : null);

  // ---------------- API ----------------
  // Every call has a time limit. A dropped or slow connection becomes one translated message
  // (e.net = true: we don't know whether the server got it), never a raw "Failed to fetch".
  async function api(path, body, ms, stop) {
    const ctl = window.AbortController ? new AbortController() : null;
    const timer = ctl && setTimeout(() => ctl.abort(), ms || (path === "/api/order" ? 30000 : 15000));
    if (ctl && stop) { if (stop.aborted) ctl.abort(); else stop.addEventListener("abort", () => ctl.abort()); }   // a newer look replaces this one
    let res, data;
    try {
      const opts = body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Init-Data": initData }, body: JSON.stringify(Object.assign({ initData }, body)) } : {};
      if (ctl) opts.signal = ctl.signal;
      res = await fetch(path, opts);
      data = await res.json().catch(() => null);
      if (data === null) { if (res.ok) throw new Error("cut off"); data = {}; }   // a 200 with a broken body: outcome unknown
    } catch (err) {
      const e = new Error(t("net_err")); e.net = true; e.data = {}; throw e;
    } finally { clearTimeout(timer); }
    if (!res.ok) { const e = new Error(data.error || t("err_generic")); e.data = data; e.status = res.status; throw e; }
    return data;
  }
  // fetch() that keeps the raw response (photos, receipts) but with the same time limit and message
  async function fetchBlob(path, body, ms) {
    const ctl = window.AbortController ? new AbortController() : null;
    const timer = ctl && setTimeout(() => ctl.abort(), ms || 20000);
    try {
      const opts = { method: "POST", headers: { "Content-Type": "application/json", "X-Init-Data": initData }, body: JSON.stringify(Object.assign({ initData }, body)) };
      if (ctl) opts.signal = ctl.signal;
      const res = await fetch(path, opts);
      if (!res.ok) throw Object.assign(new Error((await res.json().catch(() => ({}))).error || t("err_generic")), { status: res.status });
      return await res.blob();
    } catch (err) {
      if (err.status) throw err;
      throw Object.assign(new Error(t("net_err")), { net: true });
    } finally { clearTimeout(timer); }
  }

  // ---------------- price from the server: delivery by distance, promo, loyalty ----------------
  function quoteBody() {
    const d = form.fulfillment === "delivery";
    return { cart, fulfillment: form.fulfillment, lat: d ? form.lat : null, lon: d ? form.lon : null, promo: take ? "" : form.promo };
  }
  async function refreshQuote() {
    if (!initData || !count()) { quote = null; return; }
    const body = quoteBody(), key = JSON.stringify(body);
    if (key === quoteKey && quote) return;
    const seq = ++quoteSeq;
    try {
      const q = await api(take ? "/api/staff/quote" : "/api/quote", body);
      if (seq !== quoteSeq) return;
      quote = q; quoteKey = key;
    } catch (e) {
      if (!e.net && seq === quoteSeq) reloadMenu();   // a dish or size may have left the menu
      return;
    }
    if (view === "cart") cartBits();
  }

  // ---------------- the menu: load, cache, refresh when it may be stale ----------------
  function setMenu(m) {
    M = m; menuAt = Date.now();
    if (m.app_v && APPV && m.app_v !== APPV) stale = true;
    items = Object.fromEntries(M.items.map((i) => [i.id, i]));
    me.open = M.open !== false;
  }
  // drop cart lines whose dish or size is gone; returns their names (looked up in the menu they came from)
  function pruneCart(oldItems) {
    const gone = [];
    for (const k of Object.keys(cart)) {
      if (resolve(k)) continue;
      const [id, vid] = k.split(":"), it = oldItems[id];
      const v = it && vid ? it.variants.find((x) => x.id === vid) : null;
      if (it) gone.push(it.name + (v ? " (" + v.name + ")" : ""));
      delete cart[k];
    }
    save();
    return gone;
  }
  let menuLoading = null, menuTried = 0;
  // fetch /api/menu again (at most every 20 s), tidy the cart and repaint what's on screen
  function reloadMenu(force) {
    if (menuLoading) return menuLoading;
    if (!force && Date.now() - menuTried < 20000) return Promise.resolve(false);
    menuTried = Date.now();
    menuLoading = (async () => {
      let m;
      try { m = await api("/api/menu"); } catch (e) { return false; }
      const old = items;
      setMenu(m); offline = false; cacheMenu(m);
      const gone = pruneCart(old);
      if (gone.length) toast(t("menu_changed", { list: gone.join(", ") }));
      quoteKey = "";
      if (view === "menu" && !sheetItem) renderMenu();
      else if (view === "cart" && !placing && !sheetItem) renderCart();
      return true;
    })().finally(() => { menuLoading = null; });
    return menuLoading;
  }
  // the menu, prices, sold-out dishes, opening or the team changed: show it now, not at the next open
  function shopChanged() {
    setTimeout(() => { reloadMenu(true); api("/api/me", {}).then((r) => {
      const was = me.role;
      me.role = r.role; me.open = r.open !== false;
      if (was !== me.role && view === "menu" && !sheetItem) renderMenu();
    }).catch(() => {}); }, Math.random() * 4000);   // spread out: not every phone in the same second
  }
  function cacheMenu(m) { try { store.set("gh_menu_cache", JSON.stringify(m)); } catch (e) {} }

  // ---------------- render: menu ----------------
  function topBar() {
    const r = M.restaurant;
    if (take) return '<div class="top take-top"><div class="brand"><img src="/assets/logo-192.webp" alt="">' + (take === "table" ? "🍽 TABLE ORDER" : "📞 PHONE ORDER") + "</div>" +
      '<div class="top-r"><button class="cart-pill" data-go="cart" aria-label="' + T("cart_aria") + '">' + ICON_BAG + (count() ? "<b>" + count() + "</b>" : "") + "</button>" +
      '<button class="staff-pill" data-endtake="1">✕ Stop</button></div></div>' +
      '<div class="take-hint">' + (take === "table" ? "Tap the dishes the table asks for, then the bag to send it to the cashier." : "Tap the dishes the caller asks for, then the bag for their details.") + "</div>";
    return '<div class="top"><div class="brand"><img src="/assets/logo-192.webp" alt="">' + esc(r.name) + '</div>' +
      '<div class="top-r"><button class="lang-pill" data-langs="1" aria-label="' + T("language") + '">' + esc(I.SHORT[lang]) + "</button>" +
      (me.role ? '<button class="staff-pill" data-go="staff">' + ({ rider: "🛵", kitchen: "🍳", operator: "📞", waiter: "🍽" }[me.role] || "📋") + " " + T("staff") + "</button>" : "") +
      (initData ? '<button class="cart-pill hist-pill" data-go="history" aria-label="' + T("history") + '">' + ICON_CLOCK + "</button>" : "") +
      '<button class="cart-pill" data-go="cart" aria-label="' + T("cart_aria") + '">' + ICON_BAG + (count() ? "<b>" + count() + "</b>" : "") + "</button></div></div>";
  }
  function closedBanner() {
    // (the shop's pop-up comes up on every opening; once closed, no strip of it stays on the menu)
    const notes = (offline ? '<div class="closed">' + T("offline_note") + "</div>" : "") + (initData ? "" : '<div class="closed">' + T("open_from_bot") + (tgLink() ? ' <a href="' + esc(tgLink()) + '">' + T("open_in_telegram") + "</a>" : "") + "</div>");
    if (me.open) return notes;
    const info = M.open_info || {};
    const msg = info.opens_at ? t("closed_until", { when: info.opens_at }) : t("closed");
    return notes + '<div class="closed">' + esc(msg) + (laterOnly() ? "<br><small>" + T("order_later_hint") + "</small>" : "") + "</div>";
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
    const sections = M.categories.map((c, n) => {
      const its = M.items.filter((i) => i.category === c.id);
      if (!its.length) return "";
      return '<section class="section" id="sec-' + esc(c.id) + '"><div class="section-head"><h2 class="display">' + esc(c.name) +
        '</h2><span>' + String(n + 1).padStart(2, "0") + " / " + String(M.categories.length).padStart(2, "0") + "</span></div>" +
        '<div class="grid">' + its.map(tile).join("") + "</div></section>";
    }).join("");
    const r = M.restaurant;
    $("#app").innerHTML = topBar() + (take ? (me.open ? "" : '<div class="closed">The shop is closed: orders can\'t go in right now.</div>') : closedBanner() + liveStrip() + saleBanner() + loyaltyCard()) + hero(best) + buildCard() +
      '<label class="search">' + ICON_SEARCH + '<input id="q" placeholder="' + T("search_ph") + '" aria-label="' + T("search_ph") + '" value="' + esc(query) + '" autocomplete="off"></label>' +
      '<nav class="chips" id="chips">' + M.categories.map((c) => '<button class="chip" data-cat="' + esc(c.id) + '">' + esc(c.emoji) + " " + esc(c.name) + "</button>").join("") + "</nav>" +
      sections + '<div class="empty" id="no-match" hidden></div>' +
      '<div class="foot"><b>' + esc(r.name) + "</b>" + esc(r.subtitle || "") + (r.address ? " · " + esc(r.address) : "") +
      (M.bot_username ? '<br><button class="linkbtn rider-join" data-rider="1">' + T("rider_join") + "</button>" : "") + "</div>" +
      cartBar();
    filterMenu();
    bindMenu();
  }

  // "Build your own burger": shown while the owner has it switched on
  function buildCard() {
    if (!M.builder || !window.GHBuild) return "";
    return '<button class="bcard" data-go="build"><span class="bcard-t"><small>' + T("build_new") + "</small><b>" + T("build_card") + "</b><span>" + T("build_card_sub") +
      '</span></span><span class="bcard-img"><img alt="" src="/app/static/build/hero.webp?v=' + VER + '"></span></button>';
  }
  function hero(best) {
    if (!best.length) return "";
    const slides = best.map((i, n) =>
      '<div class="slide" data-item="' + esc(i.id) + '"><div class="kicker">' + (i.best_seller ? T("best_seller") : i.chef_special ? T("chef_special") : esc(catOf(i).name)) +
      " · " + String(n + 1).padStart(2, "0") + '</div><div class="name display">' + esc(i.name) + '</div><div class="from">' +
      (i.variants.length ? T("from") : T("price")) + '</div><div class="price">' + priceHtml(i) + '</div><div class="glow"></div>' +
      // the first two slides at once, the rest as the customer swipes toward them
      '<img class="dish"' + (n === 0 ? ' fetchpriority="high" src="' : n === 1 ? ' decoding="async" src="' : ' decoding="async" data-hero="') + esc(i.hero || i.image) + '" alt=""><button class="btn add" data-item="' + esc(i.id) + '">' + T("order_btn") + " <i>→</i></button></div>").join("");
    const dots = best.length > 1 ? best.map((_, n) => "<i" + (n ? "" : ' class="on"') + "></i>").join("") : "";
    const f = baseFee();
    return '<div class="hero"><div class="hero-track" id="hero">' + slides + '</div><div class="dots" id="dots">' + dots + "</div>" +
      '<div class="ring"><span>' + T("delivery") + "<b>" + (f ? money(f) : T("free")) + "</b></span></div></div>";
  }

  function tile(i) {
    const q = itemQty(i.id);
    const badge = i.sold_out ? '<span class="badge out">' + T("sold_out") + "</span>" : i.best_seller ? '<span class="badge">' + T("best") + "</span>" : i.chef_special ? '<span class="badge chef">' + T("chef") + "</span>" : "";
    return '<div class="tile' + (i.sold_out ? " soldout" : "") + '" data-item="' + esc(i.id) + '">' + (i.sold_out ? "" : offTag(i)) + badge + (q ? '<span class="qtyb">' + q + "</span>" : "") +
      '<div class="pic"><div class="g"></div>' + img(i) + '</div><div class="nm">' + esc(i.name) + '</div><div class="row"><div>' +
      (i.variants.length ? "<small>" + T("from") + "</small>" : "") + '<div class="price">' + priceHtml(i) + '</div></div><button class="plus" data-quick="' +
      esc(i.id) + '" aria-label="' + T("add_aria", { name: i.name }) + '">+</button></div></div>';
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
  function liveHint(o) {
    if (o.scheduled_for && (o.status === "new" || (o.status === "accepted" && !o.eta))) return t("hint_sched", { when: whenText(o.scheduled_for) });
    if (o.status === "new") return t("hint_new");
    if (o.status === "accepted" && o.eta && o.accepted) return t("hint_ready_around", { t: clock(o.accepted + o.eta * 60) });
    if (o.status === "ready") return o.fulfillment === "pickup" ? t("hint_come") : t("hint_wait_rider");
    if (o.status === "out_for_delivery") return t("hint_rider_way", { name: o.rider_name || t("your_rider_n") });
    return "";
  }
  // The tracker: the app asks "anything new since version v?" and the server answers the moment an order
  // changes (or after `wait` seconds). One request at a time: a newer look stops the waiting one.
  // An answer that left before the customer's last action (cancel, rating) is thrown away.
  async function loadLive(wait) {
    if (!initData) return "err";
    if (liveCtl) liveCtl.abort();
    const ctl = window.AbortController ? new AbortController() : null;
    liveCtl = ctl;
    const seq = ++liveSeq, gen = liveGen;
    let r = null;
    try { r = await api("/api/my-orders", wait && liveV != null ? { since: liveV, wait } : {}, wait ? (wait + 15) * 1000 : 15000, ctl && ctl.signal); } catch (e) { r = null; }
    if (liveCtl === ctl) liveCtl = null;
    if (seq !== liveSeq) return "old";   // a newer look took over
    if (!r && view === "track" && !trackSig) {   // offline: show what we have rather than "Loading…" forever
      if (live.length) renderTrack(true);
      else { const em = $(".page .empty"); if (em) em.textContent = t("net_err"); }
    }
    if (!r) return "err";
    if (gen !== liveGen) return "old";
    if (r.v != null) liveV = r.v;
    if (r.cfg != null) { const was = cfgV; cfgV = r.cfg; if (was != null && was !== r.cfg) shopChanged(); }
    if (r.same) return "same";   // nothing new: keep what's on screen
    setLive(r.orders || []);
    return "ok";
  }
  // the last orders, kept on the phone: the tracking strip shows the moment the app opens
  const LIVE_KEY = "gh_live_" + ((tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id) || "");
  function cacheLive() {
    try {
      const keep = live.filter((o) => !CLOSED.includes(o.status)).map((o) => ({ id: o.id, code: o.code, status: o.status, fulfillment: o.fulfillment,
        scheduled_for: o.scheduled_for, eta: o.eta, accepted: o.accepted, rider_name: o.rider_name }));
      if (keep.length) store.set(LIVE_KEY, JSON.stringify({ at: Date.now(), orders: keep })); else store.remove(LIVE_KEY);
    } catch (e) {}
  }
  function cachedLive() {
    try {
      const c = JSON.parse(store.get(LIVE_KEY) || "null");
      return c && Array.isArray(c.orders) && Date.now() - c.at < 6 * 3600000 ? c.orders : [];
    } catch (e) { return []; }
  }
  function setLive(orders) {
    live = orders; liveAt = Date.now(); cacheLive();
    const sig = JSON.stringify(live);
    const changed = sig !== liveSig; liveSig = sig;
    if (view === "track") { if (changed || trackSig !== sig) renderTrack(); }
    else if (view === "menu" && changed && !take) {
      const old = $(".live"), fresh_ = liveStrip();
      if (old) old.outerHTML = fresh_ || "";
      else if (fresh_) { const notes = document.querySelectorAll("#app > .closed"); const top = notes[notes.length - 1] || $(".top"); top && top.insertAdjacentHTML("afterend", fresh_); }
    }
  }
  // the loop: one waiting request after another while the tracker or the menu is on screen
  function schedLive(delay) {
    clearTimeout(liveTimer);
    if (!initData) return;
    const my = ++liveLoop;
    liveTimer = setTimeout(async () => {
      if (my !== liveLoop) return;
      if (document.hidden || (view !== "track" && view !== "menu")) return schedLive(5000);
      // the rider's dot on the map moves on its own: then a fresh look every 5 s at the latest
      const t0 = Date.now(), had = liveV;
      const res = await loadLive(view === "track" && live.some((o) => o.status === "out_for_delivery") ? 5 : 25);
      // answered at once with nothing new: the server is too busy to hold the request, so don't hammer it
      const brushed = res !== "err" && Date.now() - t0 < 1000 && had != null && liveV === had;
      if (my === liveLoop) schedLive(res === "err" ? 5000 : brushed ? 3000 + Math.random() * 2000 : 250);
    }, delay == null ? 250 : delay);
  }
  function kickLive() { liveLoop++; clearTimeout(liveTimer); loadLive().finally(() => schedLive()); }
  function stopLive() { liveLoop++; clearTimeout(liveTimer); if (liveCtl) liveCtl.abort(); }
  function stars(kind, id, value) {
    return '<div class="stars" role="group">' + [1, 2, 3, 4, 5].map((n) => '<button data-rate="' + kind + '" data-id="' + id + '" data-n="' + n + '" aria-label="' + T("star_n", { n }) + '" aria-pressed="' + (value && n <= value ? "true" : "false") + '" class="' + (value && n <= value ? "on" : "") + '"' + (value ? " disabled" : "") + ">★</button>").join("") + "</div>";
  }
  function renderTrack(stale) {
    view = "track"; syncBack();
    const o = live[0];
    if (!stale && Date.now() - liveAt > 15000) {   // what we have may be old: wait for the first fresh answer
      trackSig = "";
      $("#app").innerHTML = pageHead(t("your_order")) + '<div class="empty" style="padding-top:80px">' + T("loading") + "</div></div>";
      return;
    }
    trackSig = liveSig;
    dropMaps(o ? "track:" + o.id : "");
    if (!o) { $("#app").innerHTML = pageHead(t("your_order")) + '<div class="empty" style="padding-top:80px">' + T("no_orders") + "</div></div>"; return; }
    const steps = o.fulfillment === "pickup" ? ["new", "accepted", "ready", "delivered"] : ["new", "accepted", "ready", "out_for_delivery", "delivered"];
    const at = steps.indexOf(o.status);
    const names = { new: t("s_placed_long"), accepted: t("s_accepted"), ready: o.fulfillment === "pickup" ? t("s_ready_pickup") : t("s_packed"), out_for_delivery: t("s_out"), delivered: o.fulfillment === "pickup" ? t("s_picked_up") : t("s_delivered") };
    const times = { new: o.created, accepted: o.accepted, ready: o.ready, out_for_delivery: o.out, delivered: o.done };
    const stopped = o.status === "rejected" || o.status === "cancelled";
    const refund = o.paid || (o.payment || "").startsWith("transfer");
    const stepper = stopped ? '<div class="card"><p style="margin:0">' + (o.status === "cancelled" ? T("cancelled_msg") : T("rejected_msg")) + " " + (refund ? T("refund") + " " : "") + (o.status === "rejected" ? T("call_us") : "") + "</p>" +
      (o.status === "rejected" && o.reject_reason ? '<p class="reject-why"><b>📝 ' + T("reason_l") + ":</b> " + esc(o.reject_reason) + "</p>" : "") + "</div>" :
      '<div class="card steps">' + steps.map((st, n) => '<div class="step' + (n < at ? " past" : n === at ? " now" : "") + '"><i></i><div><b>' + esc(names[st]) + "</b>" +
        (times[st] && n <= at ? "<small>" + clock(times[st]) + "</small>" : n === at + 1 && st === "ready" && o.eta && o.accepted ? "<small>" + T("around", { t: clock(o.accepted + o.eta * 60) }) + "</small>" : "") + "</div></div>").join("") + "</div>";
    const out = o.status === "out_for_delivery";
    const showMap = !stopped && o.fulfillment === "delivery" && (out || o.status === "ready") && (o.lat != null || o.rider_pos);
    const trip = o.trip && o.trip.km != null ? '<div class="trip">' + T("away", { km: kmText(o.trip.km), min: o.trip.min }) + "</div>" :
      out ? '<div class="trip muted">' + T("wait_loc") + "</div>" : "";
    const mapCard = showMap ? '<div class="card map-card"><div id="track-slot" class="map-slot tall"></div>' + trip + "</div>" : "";
    // the rider bringing it, from the moment one takes the order: name, number, and a button to call
    const tel = (o.rider_phone || "").replace(/[^\d+]/g, "");
    const rider = !stopped && o.status !== "delivered" && o.fulfillment === "delivery" && o.rider_name ? '<div class="card rider-card"><div class="av">🛵</div><div class="t"><small>' + T("rider_label") + "</small><b>" + esc(o.rider_name) + "</b>" +
      (tel ? '<a class="rider-num" href="tel:' + esc(tel) + '">' + esc(o.rider_phone) + "</a>" : "") + "</div>" +
      (tel ? '<a class="call" href="tel:' + esc(tel) + '">' + T("call") + "</a>" : "") + "</div>" : "";
    const code = o.drop_code && o.fulfillment === "delivery" && !stopped ? '<div class="card code-card"><small>' + T("drop_code_h") + '</small><div class="drop">' + esc(o.drop_code) + "</div><p>" + T("drop_code_s") + "</p></div>" : "";
    let rate = "";
    if (o.status === "delivered") {
      rate = '<div class="card rate-card"><h3>' + T("rate_food") + "</h3>" + stars("food", o.id, o.rating) +
        (o.fulfillment === "delivery" && o.rider_name ? "<h3>" + T("rate_rider", { name: o.rider_name.split(" ")[0] }) + "</h3>" + stars("rider", o.id, o.rider_rating) : "") +
        (o.feedback ? '<p class="rs-said">“' + esc(o.feedback) + "”</p>" : '<button class="linkbtn" data-rsopen="1">' + T("rs_more") + "</button>") + "</div>";
    }
    const cancel = o.can_cancel ? '<button class="linkbtn danger" data-cancel="' + o.id + '">' + T("cancel_order") + "</button>" : "";
    const disc = o.discount ? '<div class="sum disc"><span>' + T("discount") + "</span><span>−" + money(o.discount) + "</span></div>" : "";
    const feeLine = o.fulfillment === "delivery" && o.delivery_fee ? '<div class="sum"><span>' + T("delivery_l") + "</span><span>" + money(o.delivery_fee) + "</span></div>" : "";
    $("#app").innerHTML = pageHead(t("order_n", { code: o.code })) +
      '<div class="track-hero"><div class="kicker">' + esc(stepLabel(o)) + '</div><h1 class="display">' + esc(liveHint(o) || (o.status === "delivered" ? t("enjoy") : "")) + "</h1></div>" +
      code + rider + mapCard + stepper + rate +
      '<div class="card receipt"><h3>' + (o.fulfillment === "pickup" ? T("pickup_order") : T("delivery_order")) + "</h3>" + o.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.name) +
        "</span><span>" + money(l.total) + "</span></div>").join("") + packRows(o.pack) + feeLine + disc + '<div class="sum total"><span>' + T("total") + "</span><b>" + money(o.total) + "</b></div>" + cancel + "</div></div>";
    if (showMap) drawTrack(o).catch(() => {});
  }
  async function drawTrack(o) {
    const m = await mountMap("track-slot", "track:" + o.id);
    if (!m) return;
    const pts = [];
    const shop = o.shop ? [o.shop.lat, o.shop.lon] : null;
    if (shop) { mark(m, "shop", shop, "shop", '<img src="/assets/logo-192.webp" alt="">'); pts.push(shop); }
    if (o.lat != null) { mark(m, "home", [o.lat, o.lon], "home", "🏠", t("you")); pts.push([o.lat, o.lon]); }
    if (o.rider_pos) { mark(m, "rider", [o.rider_pos.lat, o.rider_pos.lon], "rider", "🛵", (o.rider_name || t("rider_m")).split(" ")[0]); pts.push([o.rider_pos.lat, o.rider_pos.lon]); }
    sweep(m);
    fit(m, o.rider_pos ? pts.filter((p) => p !== shop) : pts);
  }

  // ---------------- past orders ----------------
  async function renderHistory() {
    view = "history"; syncBack();
    let body;
    if (hist === null) body = '<div class="empty" style="padding-top:60px">' + (histErr ? T("hist_fail") + '<br><br><button class="btn" data-histretry="1">' + T("retry") + " <i>↻</i></button>" : T("loading")) + "</div>";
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
    if (hist === null && !histErr && !renderHistory.busy) {
      renderHistory.busy = true;
      try { hist = (await api("/api/history", {})).orders || []; } catch (e) { histErr = true; }
      renderHistory.busy = false;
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
      if (q && !b) { b = document.createElement("span"); b.className = "qtyb"; el.append(b); }   // (after the discount tag: it sits under it)
      if (b) { if (q) b.textContent = q; else b.remove(); }
    });
    const pill = $('.cart-pill[data-go="cart"]');
    if (pill) pill.innerHTML = ICON_BAG + (count() ? "<b>" + count() + "</b>" : "");
    const bar = $("#bar");
    if (bar) bar.outerHTML = cartBar();
  }

  // search: show / hide what's already on the page (the input itself is never rebuilt)
  function filterMenu() {
    const q = query.trim().toLowerCase();
    let any = false;
    document.querySelectorAll("#app .section").forEach((sec) => {
      let n = 0;
      sec.querySelectorAll(".tile").forEach((el) => {
        const i = items[el.dataset.item];
        const ok = !q || (i && (i.name + " " + (i.desc || "")).toLowerCase().includes(q));
        el.hidden = !ok; if (ok) n++;
      });
      sec.hidden = !n; if (n) any = true;
      const chip = document.querySelector('.chip[data-cat="' + CSS.escape(sec.id.slice(4)) + '"]');
      if (chip) chip.hidden = !n;
    });
    const h = $(".hero"); if (h) h.hidden = !!q;
    const nm = $("#no-match");
    if (nm) { nm.hidden = any; nm.textContent = any ? "" : t("nothing_matches", { q: query }); }
  }
  function bindMenu() {
    const qi = $("#q");
    let deb = null;
    const onSearch = (e) => {
      if (e && e.isComposing) return;   // wait until the word is finished (Amharic keyboards compose)
      clearTimeout(deb);
      deb = setTimeout(() => { query = qi.value; filterMenu(); }, 150);
    };
    qi.addEventListener("input", onSearch);
    qi.addEventListener("compositionend", onSearch);
    const heroEl = $("#hero");
    if (heroEl) heroEl.addEventListener("scroll", () => {
      const n = Math.round(heroEl.scrollLeft / heroEl.clientWidth);
      document.querySelectorAll("#dots i").forEach((d, k) => d.classList.toggle("on", k === n));
      heroEl.querySelectorAll(".slide").forEach((sl, k) => {
        const im = k <= n + 2 && sl.querySelector("img[data-hero]");
        if (im) { im.src = im.getAttribute("data-hero"); im.removeAttribute("data-hero"); }
      });
    }, { passive: true });
    // highlight the chip of the section on screen
    const chips = $("#chips");
    const secs = [...document.querySelectorAll(".section")];
    const onScroll = () => {
      let cur = null;
      for (const s of secs) if (!s.hidden && (!cur || s.getBoundingClientRect().top < 140)) cur = s;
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

  // ---------------- "how was it?" pop-up ----------------
  // Comes up once they've likely finished eating (the server says when: `due`), or when they arrive from the
  // "Tell us more" button. Stars for the food and the rider, quick tags about the rider, a few words.
  const GOOD_TAGS = ["on_time", "friendly", "careful"], BAD_TAGS = ["late", "rude", "cold", "lost"];
  let rs = null;   // { o, food, rider, tags: Set, text, sent }
  function maybeAskRating(force) {
    const o = me.toRate;
    if (!o) { if (force) { const l = live[0]; if (l && l.status === "delivered") openRating(l); } return; }
    const unrated = !o.rating || (o.rider_name && !o.rider_rating);
    if (force || (o.due && unrated && !store.get("gh_rs_skip_" + o.id))) { setTimeout(() => { if (!sheetItem && (force || view === "menu")) openRating(o); }, force ? 300 : 1200); return true; }
    return false;
  }

  // ---------------- the shop's pop-up: holiday offers, new dishes, news ----------------
  // In the middle of the screen every time the app is opened.
  // mode: undefined = on opening the app, "again" = from the pill, "preview" = the staff checking it
  function showAnnouncement(a, mode) {
    a = a || (M && M.announcement);
    const preview = mode === "preview";
    if (!a || $("#ann")) return;
    if (!mode) {
      if (view !== "menu" || sheetItem) return;
    }
    const cat = a.action && a.action.indexOf("cat:") === 0 ? (M.categories || []).find((c) => c.id === a.action.slice(4)) : null;
    const cta = a.action === "code" && a.code ? T("ann_use") : cat ? T("ann_see", { name: esc(cat.emoji + " " + cat.name) }) : T("ann_order");
    const until = a.until ? '<small class="ann-until">' + T("ann_until", { d: esc(new Date(a.until * 1000).toLocaleDateString(lang === "en" ? "en-GB" : lang, { weekday: "short", day: "numeric", month: "short" })) }) + "</small>" : "";
    const bits = Array.from({ length: 10 }, (_, i) => '<i style="left:' + (5 + i * 9.5) + "%;animation-delay:" + (i * 0.37 % 2.2).toFixed(2) + "s;animation-duration:" + (3.2 + (i % 4) * 0.6).toFixed(1) + 's">' + esc(a.emoji) + "</i>").join("");
    const el = document.createElement("div");
    el.id = "ann"; el.className = "ann-wrap";
    el.innerHTML = '<div class="ann ann-' + esc(a.theme) + '" role="dialog" aria-modal="true" aria-label="' + esc(a.title) + '">' +
      '<div class="ann-fx" aria-hidden="true">' + bits + "</div>" +
      '<button class="ann-x" data-annclose="1" aria-label="' + T("close") + '">✕</button>' +
      (a.image ? '<div class="ann-img"><img src="' + esc(a.image) + '" alt=""></div>' : '<div class="ann-hero"><span>' + esc(a.emoji) + "</span></div>") +
      '<div class="ann-body"><h2>' + esc(a.title) + "</h2>" + (a.text ? "<p>" + esc(a.text) + "</p>" : "") +
      (a.code ? '<div class="ann-code"><small>' + T("promo_h") + "</small><b>" + esc(a.code) + "</b>" + (a.offer ? "<span>" + T("ann_off", { offer: esc(a.offer) }) + "</span>" : "") + "</div>" : "") +
      '<button class="btn block" data-anngo="' + esc(a.action || "menu") + '" data-code="' + esc(a.code || "") + '"' + (preview ? " data-preview=\"1\"" : "") + ">" + cta + " <i>→</i></button>" + until + "</div></div>";
    document.body.appendChild(el);
    el.addEventListener("click", (e) => { if (e.target === el) closeAnnouncement(); });
    haptic("light");
  }
  function closeAnnouncement() { const el = $("#ann"); if (el) { el.classList.add("out"); setTimeout(() => el.remove(), 180); } }
  function openRating(o) {
    rs = { o, food: o.rating || 0, rider: o.rider_rating || 0, tags: new Set(), text: "", sent: false };
    openSheetHtml(rateSheet(), { rating: true });
    haptic("light");
  }
  function rsStars(kind, value, locked) {
    return '<div class="stars rs-stars" role="group">' + [1, 2, 3, 4, 5].map((n) => '<button data-rs="' + kind + '" data-n="' + n + '" aria-label="' + T("star_n", { n }) +
      '" aria-pressed="' + (n <= value) + '" class="' + (n <= value ? "on" : "") + '"' + (locked ? " disabled" : "") + ">★</button>").join("") + "</div>";
  }
  function rateSheet() {
    const o = rs.o;
    if (rs.sent) return '<div class="rs"><div class="rs-done">💚</div><h2>' + T("rs_thanks") + '</h2><button class="btn block" data-rsclose="1">OK <i>✓</i></button></div>';
    const dishes = (o.lines || []).map((l) => l.qty + "× " + esc(l.name)).join(" · ");
    const riderName = o.rider_name ? o.rider_name.split(" ")[0] : "";
    const tagSet = rs.rider ? (rs.rider >= 4 ? GOOD_TAGS : BAD_TAGS) : [];
    return '<div class="rs"><div class="kicker">' + esc(o.code) + "</div><h2>" + T("rs_title") + "</h2>" +
      (dishes ? '<p class="rs-dishes">' + dishes + "</p>" : "") +
      "<h3>" + T("rate_food") + "</h3>" + rsStars("food", rs.food, !!o.rating) +
      (riderName ? "<h3>" + T("rate_rider", { name: esc(riderName) }) + "</h3>" + rsStars("rider", rs.rider, !!o.rider_rating) : "") +
      (tagSet.length ? '<div class="rs-tags">' + tagSet.map((k) => '<button class="chip' + (rs.tags.has(k) ? " on" : "") + '" data-rtag="' + k + '" aria-pressed="' + rs.tags.has(k) + '">' + T("tg_" + k) + "</button>").join("") + "</div>" : "") +
      '<textarea class="field rs-text" id="rs-text" rows="3" maxlength="500" placeholder="' + T("rs_ph") + '">' + esc(rs.text) + "</textarea>" +
      '<button class="btn block" data-rsend="1">' + T("rs_send") + ' <i>→</i></button><button class="linkbtn rs-skip" data-rsskip="1">' + T("rs_skip") + "</button></div>";
  }
  function repaintRating() { const ta = $("#rs-text"); if (ta) rs.text = ta.value; $("#sheet").innerHTML = '<div class="grab"></div>' + rateSheet(); }
  async function sendRating(btn) {
    const ta = $("#rs-text"); if (ta) rs.text = ta.value;
    const o = rs.o, body = { id: o.id };
    if (rs.food && !o.rating) body.food = rs.food;
    if (rs.rider && !o.rider_rating) body.rider = rs.rider;
    if (rs.text.trim()) body.feedback = rs.text.trim();
    if (rs.tags.size) body.tags = [...rs.tags];
    if (Object.keys(body).length === 1) { toast(t("rs_pick")); return; }
    btn.disabled = true;
    try {
      const r = await api("/api/rate", body);
      liveGen++;
      const l = live.find((x) => x.id === o.id);
      if (l) { l.rating = r.rating; l.rider_rating = r.rider_rating; l.feedback = r.feedback; }
      me.toRate = null; rs.sent = true; haptic("ok"); repaintRating();
      if (view === "track") renderTrack(true);
    } catch (err) { btn.disabled = false; toast(err.message); }
  }

  // ---------------- sheets ----------------
  // show the sheet as a dialog and move focus into it (a button, so no keyboard pops up)
  function showSheet() {
    const sh = $("#sheet");
    sh.hidden = false; $("#sheet-backdrop").hidden = false;
    const first = sh.querySelector("button:not([disabled]), [href], select");
    try { (first || sh).focus({ preventScroll: true }); } catch (e) {}
  }
  function openSheetHtml(html, state) {
    $("#sheet").innerHTML = '<div class="grab"></div>' + html;
    sheetItem = state || { other: true };
    showSheet();
    syncBack();
  }
  function openSheet(id, variant) {
    const it = items[id];
    if (!it) return;
    // the usual size is picked first (medium, when there's a small one too)
    sheetItem = { it, variant: variant || ((it.variants.find((v) => v.id === "m") || it.variants[0]) || {}).id || "", qty: 1 };
    renderSheet();
    showSheet();
    syncBack();
    haptic("light");
  }
  function closeSheet() {
    if (rs && !rs.sent && sheetItem && sheetItem.rating) store.set("gh_rs_skip_" + rs.o.id, "1");   // closed: don't pop up again
    if (sheetItem && sheetItem.rating) rs = null;
    $("#sheet").hidden = true; $("#sheet-backdrop").hidden = true; sheetItem = null; syncBack(); }
  function renderSheet() {
    const { it, variant, qty } = sheetItem;
    const price = it.variants.length ? it.variants.find((v) => v.id === variant).price : it.price;
    const c = catOf(it);
    const same = M.items.filter((i) => i.category === it.category);
    const tags = [it.best_seller && t("best_seller").toUpperCase(), it.chef_special && t("chef_special").toUpperCase(), (c.name || "").toUpperCase()].filter(Boolean);
    $("#sheet").innerHTML = '<div class="grab"></div><div class="stage"><div class="g"></div>' + img(it, "", "full") +
      '<div class="idx">[ ' + String(same.indexOf(it) + 1).padStart(2, "0") + " / " + String(same.length).padStart(2, "0") + ' ]</div></div>' +
      '<div class="tags">' + tags.map((x) => "<span>" + esc(x) + "</span>").join("") + "</div>" +
      '<h1 class="display">' + esc(it.name) + "</h1>" + (it.desc ? '<p class="desc">' + esc(it.desc) + "</p>" : "") +
      (it.variants.length ? '<div class="seg">' + it.variants.map((v) => '<button data-variant="' + v.id + '" class="' + (v.id === variant ? "on" : "") + '">' + esc(v.name) + "<small>" + (v.was && v.was > v.price ? '<s class="was">' + money(v.was) + "</s> " : "") + money(v.price) + "</small></button>").join("") + "</div>" : "") +
      '<div class="buy"><div class="stepper"><button data-sq="-1" aria-label="' + T("less") + '">−</button><span aria-live="polite">' + qty + '</span><button data-sq="1" aria-label="' + T("more") + '">+</button></div>' +
      (it.sold_out ? '<button class="btn" disabled>' + T("sold_today") + "</button></div>" : '<button class="btn" id="sheet-add">' + T("add_btn") + " · " + money(price * qty) + " <i>+</i></button></div>");
  }
  function langSheet() {
    openSheetHtml('<h3 class="display picker-h">' + T("language") + '</h3><div class="opts">' + I.LANGS.map((l) =>
      '<button class="pay' + (l === lang ? " on" : "") + '" data-setlang="' + l + '"><span class="t"><b>' + esc(I.NAMES[l]) + '</b></span><span class="dot"></span></button>').join("") + "</div>");
  }
  function setLang(l) {
    lang = I.pick(l);
    store.set("gh_lang", lang);
    document.documentElement.lang = lang;
    if (initData) api("/api/lang", { lang }).catch(() => {});
    closeSheet();
    if (view === "staff" && lang !== "en" && !window.GH_STAFF_I18N) {   // the team screens' words, then the screen again
      const w = document.createElement("script"); w.src = "/app/static/staff_i18n.js?v=" + VER;
      w.onload = () => { if (view === "staff") go("staff"); }; document.body.appendChild(w);
    }
    go(["cart", "track", "history", "chapa", "rider", "build", "staff"].includes(view) ? view : "menu");
  }

  // ---------------- render: cart / checkout ----------------
  function payments() {
    const pays = [];
    const q = fresh();
    const restricted = form.when || (discount() && !(q && q.promo === "LOYALTY"));   // the loyalty reward works with card too
    if (M.payments.cash) pays.push({ id: "cash", ic: "💵", t: t("cash"), s: form.fulfillment === "delivery" ? t("cash_rider") : t("cash_pickup") });
    if (take) {   // a phone order: cash, or a transfer the caller sends us a screenshot of
      M.payments.transfers.forEach((a) => pays.push({ id: "tr:" + a.index, ic: "📱", t: a.name, s: "The caller sends the screenshot: add it on the order" }));
      return pays;
    }
    if (M.payments.chapa) pays.push({ id: "chapa", ic: "⚡", t: t("chapa"), s: t("chapa_s") });
    M.payments.transfers.forEach((a) => pays.push({ id: "tr:" + a.index, ic: a.kind === "telebirr" || /birr|pesa|wallet|tele/i.test(a.name) ? "📱" : "🏦", t: a.name, s: t("transfer_to", { acc: a.account }) }));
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
    const shut = !!M.open_info && M.open_info.manual === false;   // switched closed by hand: no orders for later either
    if (shut || (form.when && !ss.includes(form.when))) form.when = null;
    const forced = laterOnly();
    if (forced && !form.when && ss.length) form.when = ss[0];
    const later = !!form.when;
    return '<div class="card"><h3>' + T("when_h") + '</h3><div class="seg" style="margin-top:0">' +
      '<button data-when="now" class="' + (later ? "" : "on") + '"' + (forced ? " disabled" : "") + ">⚡ " + T("asap") + "</button>" +
      '<button data-when="later" class="' + (later ? "on" : "") + '"' + (ss.length && !shut ? "" : " disabled") + ">🕒 " + T("later") + "</button></div>" +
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
  // the bill as data: what the customer is about to pay, line by line (kept for the receipt and done screens)
  function currentBill() {
    const q = fresh();
    const pay = payments().find((p) => p.id === form.payment);
    return { lines: lines().map((l) => ({ name: l.r.name, qty: l.qty, total: l.r.price * l.qty })), subtotal: subtotal(), pack: packLines(),
      delivery: form.fulfillment === "delivery", dinein: form.fulfillment === "dinein", fee: fee(), km: q && q.km != null ? q.km : null, discount: discount(), total: total(),
      fee_was: form.fulfillment !== "delivery" ? null : q ? q.fee_was : (M.delivery && M.delivery.was) || null,
      when: form.when || null, pay: pay ? pay.ic + " " + pay.t : "" };
  }
  // every dish, each box and foil, delivery, discount, the total, and how it's paid
  function billHTML(b) {
    const km = b.delivery && b.km != null ? ' <small class="muted">· ' + esc(kmText(b.km)) + "</small>" : "";
    const sub = b.subtotal != null ? b.subtotal : (b.lines || []).reduce((a, l) => a + l.total, 0);
    return "<h3>" + T("bill_h") + "</h3>" + (b.lines || []).map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.name) + "</span><span>" + money(l.total) + "</span></div>").join("") +
      '<div class="sum sub"><span>' + T("subtotal") + "</span><span>" + money(sub) + "</span></div>" + packRows(b.pack) +
      (b.dinein ? "" : '<div class="sum"><span>' + (b.delivery ? T("delivery_l") : T("pickup_l")) + km + "</span>" +
      (b.fee ? "<span>" + (b.fee_was && b.fee_was > b.fee ? '<s class="was">' + money(b.fee_was) + "</s> " : "") + money(b.fee) + "</span>" : '<span class="free">' + T("free") + "</span>") + "</div>") +
      (b.discount ? '<div class="sum disc"><span>' + T("discount") + "</span><span>−" + money(b.discount) + "</span></div>" : "") +
      (b.when ? '<div class="sum"><span>🕒 ' + T("sched_line", { when: whenText(b.when) }) + "</span><span></span></div>" : "") +
      '<div class="sum total"><span>' + T("total") + "</span><b>" + money(b.total) + "</b></div>" +
      (b.pay ? '<div class="sum paywith"><span>' + T("bill_pay") + "</span><span>" + esc(b.pay) + "</span></div>" : "");
  }
  function sumCard() { return billHTML(currentBill()); }
  function problem() {
    const gone = lines().filter((l) => l.r.item.sold_out);
    const q = fresh();
    if (!me.open && !form.when) return t("not_taking");
    if (gone.length) return t("sold_out_list", { list: gone.map((l) => l.r.name).join(", ") });
    if (q && form.fulfillment === "delivery" && q.error) return q.error;
    if (q && q.promo_error) return q.promo_error;
    return "";
  }
  // an error from placing the order stays on screen until the order itself changes
  function errSig() { return JSON.stringify([quoteBody(), form.payment, form.when, form.address, form.phone]); }
  function showOrderErr(msg) { orderErr = { msg, sig: errSig() }; cartBits(); }
  // the parts of the checkout that change with the price, updated in place (keeps the keyboard where it is)
  function cartBits() {
    const s = $("#sum-card"); if (s) s.innerHTML = sumCard();
    const pn = $("#promo-note"); if (pn) pn.innerHTML = promoNote();
    const err = $("#err"), p = problem();
    const shown = p || (orderErr && orderErr.sig === errSig() ? orderErr.msg : "");
    if (err && !placing) { err.textContent = shown; err.hidden = !shown; }
    const b = $("#place");
    if (b) {
      b.disabled = placing || !!p;
      b.innerHTML = placing ? T("placing") : esc(t(form.when ? "place_later" : "place_order", { total: money(total()) })) + " <i>→</i>";
    }
    const dl = $('[data-ful="delivery"] small');
    if (dl && fresh() && form.fulfillment === "delivery") dl.textContent = fee() ? money(fee()) : t("free");
  }
  function cartLinesHtml(ls) {
    return '<div class="card"><h3>' + (count() === 1 ? T("item") : T("items", { n: count() })) + "</h3>" + ls.map((l) =>
      '<div class="line' + (l.r.item.sold_out ? " gone" : "") + '"><div class="th">' + img(l.r.item) + '</div><div class="t"><b>' + esc(l.r.name) + "</b>" + (l.r.item.sold_out ? '<span class="out">' + T("sold_out_remove") + "</span>" : '<span class="price">' + money(l.r.price * l.qty) + "</span>") +
      '</div><div class="stepper"><button data-line="' + esc(l.key) + '" data-n="-1" aria-label="' + T("less") + '">−</button><span>' + l.qty + '</span><button data-line="' + esc(l.key) + '" data-n="1" aria-label="' + T("more") + '">+</button></div></div>').join("") + "</div>";
  }
  // the operator's or waiter's checkout: who it's for, not the team member's own details
  function renderTakeCart() {
    view = "cart";
    const ls = lines();
    const head = pageHead(take === "table" ? "Table order" : "Phone order");
    if (!ls.length) {
      $("#app").innerHTML = head + '<div class="empty" style="padding-top:80px">No dishes yet.<br><br><button class="btn" data-go="menu">' + T("see_menu") + " <i>→</i></button></div></div>";
      return;
    }
    const f = form.fulfillment;
    let who;
    if (take === "table") {
      who = '<div class="card"><h3>Table</h3><input class="field" id="t-table" inputmode="numeric" maxlength="12" placeholder="Table number" value="' + esc(form.table || "") + '">' +
        '<input class="field" id="t-name" style="margin-top:8px" maxlength="60" placeholder="Guest name (optional)" value="' + esc(form.name || "") + '">' +
        '<p class="hint" style="margin:8px 0 0">Eaten here: no box or foil. The guest pays at the counter.</p></div>';
    } else {
      const delFee = f === "delivery" ? fee() : baseFee();
      who = '<div class="card"><h3>The caller</h3><input class="field" id="t-name" maxlength="60" placeholder="Name" value="' + esc(form.name || "") + '">' +
        '<input class="field" id="phone" inputmode="tel" style="margin-top:8px" placeholder="Phone number (needed)" value="' + esc(form.phone) + '"></div>' +
        '<div class="card"><h3>' + T("how_h") + '</h3><div class="seg" style="margin-top:0"><button data-ful="delivery" class="' + (f === "delivery" ? "on" : "") + '">' + T("delivery_opt") + "<small>" +
        (delFee ? (M.delivery && M.delivery.was > delFee ? '<s class="was">' + money(M.delivery.was) + "</s> " : "") + money(delFee) : T("free")) + '</small></button><button data-ful="pickup" class="' + (f === "pickup" ? "on" : "") + '">' + T("pickup_opt") + "<small>" + esc(M.restaurant.address || t("at_shop")) + "</small></button></div>" +
        (f === "delivery" ? '<div class="take-where"><b>📍 Where it goes</b><small>Pin it on the map while the caller explains, and write the place as they tell it. The cashier and the rider see both.</small></div>' +
          pinCard() + '<textarea class="field" id="address" rows="3" style="margin-top:8px" placeholder="The place as the caller tells it (needed): area, street, landmarks, e.g. Ajip, behind the mosque, blue gate">' + esc(form.address) + "</textarea>" : "") + "</div>";
    }
    const pays = payments();
    if (!pays.some((p) => p.id === form.payment)) form.payment = pays[0] ? pays[0].id : "";
    $("#app").innerHTML = head + cartLinesHtml(ls) + who +
      '<div class="card"><h3>' + T("notes_h") + '</h3><textarea class="field" id="notes" rows="2" placeholder="' + T("notes_ph") + '">' + esc(form.notes) + "</textarea></div>" +
      (take === "phone" ? '<div class="card"><h3>' + T("payment_h") + "</h3>" + pays.map((p) => '<button class="pay' + (p.id === form.payment ? " on" : "") + '" data-pay="' + p.id + '"><span class="ic">' + p.ic +
        '</span><span class="t"><b>' + esc(p.t) + "</b><small>" + esc(p.s) + '</small></span><span class="dot"></span></button>').join("") + "</div>" : "") +
      '<div class="card" id="sum-card"></div><div class="err" id="err" hidden></div>' +
      '<div class="dock"><button class="btn block" id="place"></button></div></div>';
    [["notes", "notes"], ["address", "address"], ["phone", "phone"], ["t-name", "name"], ["t-table", "table"]].forEach(([id, k]) => {
      const el = $("#" + id); if (el) el.addEventListener("input", () => { form[k] = el.value; save(); });
    });
    save(); cartBits(); refreshQuote();
  }
  async function placeTake() {
    if (placing) return;
    orderErr = null;
    const fail = (m) => { showOrderErr(m); const err = $("#err"); if (err) err.scrollIntoView({ behavior: "smooth", block: "center" }); haptic("heavy"); };
    if (take === "table" && !String(form.table || "").trim()) return fail("Enter the table number.");
    if (take === "phone") {
      if (form.phone.replace(/\D/g, "").length < 9) return fail("Enter the caller's phone number.");
      if (form.fulfillment === "delivery" && !form.address.trim()) {   // the pin is a help; the words are a must
        const box = $("#address"); if (box) box.classList.add("need");
        return fail(form.lat == null ? "Write where it goes, and pin it on the map if you can." : "Write the place as the caller tells it (area, landmarks). The cashier and the rider need it with the pin.");
      }
    }
    placing = true; cartBits();
    const body = { kind: take, cart, fulfillment: form.fulfillment, name: form.name || "", phone: form.phone, address: form.address,
      lat: form.lat, lon: form.lon, notes: form.notes, payment: form.payment, table: form.table || "", order_key: orderKey(),
      expect_total: total() };
    const mode = take;
    let r;
    try { r = await api("/api/staff/order", body); }
    catch (e) {
      placing = false;
      if (take !== mode) return toast(e.message);   // stopped meanwhile: the take form is kept for another try
      if (!(e.net || e.status >= 500)) dropKey();   // refused: nothing was made, the next try is a new order
      quoteKey = "";
      renderCart(); fail(e.message);
      return;
    }
    placing = false;
    haptic("ok");
    toast("✅ " + r.order.code + " sent to the cashier");
    const kept = load("gh_take_form", {});
    const next = Object.assign({}, BLANK_FORM, { name: "", table: "" },
      { fulfillment: kept.fulfillment || form.fulfillment, payment: kept.payment || form.payment, take_kind: mode });
    store.set("gh_take_cart", "{}"); store.set("gh_take_form", JSON.stringify(next));   // only the take order's own copy
    if (take !== mode) { if (view === "cart" || view === "menu") go(view); return; }   // stopped meanwhile: own cart untouched
    cart = {}; form = next;
    quote = null; quoteKey = "";
    endTake(true);
  }
  function renderCart() {
    if (take) return renderTakeCart();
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
        '</div><div class="stepper"><button data-line="' + esc(l.key) + '" data-n="-1" aria-label="' + T("less") + '">−</button><span>' + l.qty + '</span><button data-line="' + esc(l.key) + '" data-n="1" aria-label="' + T("more") + '">+</button></div></div>').join("") + "</div>" +
      (drinks.length ? '<div class="card"><h3>' + esc(M.upsell.title || t("drink_q")) + '</h3><div class="drinks">' + drinks.map((d) =>
        '<div class="drink">' + img(d) + "<b>" + esc(d.name) + '</b><span class="price">' + money(d.price) + '</span><button class="plus" data-drink="' + esc(d.id) + '" aria-label="' + T("add_aria", { name: d.name }) + '">+</button></div>').join("") + "</div></div>" : "") +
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
    if (take && !on) return '<button class="pin-card" id="pin-open"><span class="pin-ic">📍</span><span class="t"><b>Pin the place on the map</b><small>Move the map to where the caller says</small></span><span class="arr">' + T("pin") + "</span></button>";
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
    return '<div class="page"><div class="page-head"><button class="back" data-go="menu" aria-label="' + T("back_aria") + '">←</button><h1 class="display">' + esc(title) + "</h1></div>";
  }

  // ---------------- placing an order ----------------
  function newKey() {
    try { if (window.crypto && crypto.randomUUID) return crypto.randomUUID(); } catch (e) {}
    const a = new Uint8Array(16);
    try { crypto.getRandomValues(a); } catch (e) { for (let n = 0; n < 16; n++) a[n] = Math.floor(Math.random() * 256); }
    return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  // One key per checkout: sending the same order twice (a retry after a timeout) can never make two orders.
  // A changed cart, another way to pay or a key older than 30 min gets a new one.
  function orderKey() {
    const sig = JSON.stringify([take, cart, form.fulfillment, form.payment, form.when, form.name, form.phone, form.address,
      form.lat, form.lon, form.notes, form.table, form.promo]);
    if (!form.order_key || form.order_key_sig !== sig || Date.now() - (form.order_key_at || 0) > 30 * 60000) {
      form.order_key = newKey(); form.order_key_sig = sig; form.order_key_at = Date.now();
    }
    save();
    return form.order_key;
  }
  function dropKey() { form.order_key = ""; form.order_key_sig = ""; save(); }
  // after a timeout: did the order arrive anyway? (newest order, made in the last 2 minutes, same size and total)
  async function findPlaced(qty, total) {
    let r;
    try { r = await api("/api/my-orders", {}); } catch (e) { return null; }
    const os = (r.orders || []).slice().sort((a, b) => b.created - a.created);
    const o = os[0];
    if (!o || Date.now() / 1000 - o.created > 120 || CLOSED.includes(o.status)) return null;
    if (o.lines.reduce((a, l) => a + l.qty, 0) !== qty || (total != null && o.total !== total)) return null;
    return o;
  }
  async function placeOrder() {
    if (take) return placeTake();
    if (placing) return;
    orderErr = null;
    const fail = (m) => { showOrderErr(m); const err = $("#err"); if (err) err.scrollIntoView({ behavior: "smooth", block: "center" }); haptic("heavy"); };
    if (!initData) return fail(t("open_from_bot"));
    if (form.fulfillment === "delivery" && !form.address.trim() && form.lat == null) return fail(t("need_address"));
    if (form.fulfillment === "delivery" && form.phone.replace(/\D/g, "").length < 9) return fail(t("need_phone"));
    placing = true; cartBits();
    const placedLines = lines(), ful = form.fulfillment, when = form.when, q = fresh(), qty = count(), placedBill = currentBill();
    const body = { cart, fulfillment: ful, address: form.address, phone: form.phone, notes: form.notes, payment: form.payment,
      lat: form.lat, lon: form.lon, promo: form.promo, scheduled_for: when, expect_total: q ? q.total : total(), order_key: orderKey() };
    let res = null;
    try {
      res = await api("/api/order", body);
    } catch (e) {
      const unknown = e.net || e.status >= 500;   // it may have gone through
      if (unknown && form.payment === "cash") {   // (a transfer order is only made when its receipt comes)
        const o = await findPlaced(qty, body.expect_total);
        if (o) {
          res = { next: "placed", code: o.code, total: o.total, drop_code: o.drop_code };
          if (form.payment.startsWith("tr:")) {
            const a = M.payments.transfers.find((x) => "tr:" + x.index === form.payment);
            if (a) { res.next = "receipt"; res.account = a; }
          }
        }
      }
      if (!res) {
        placing = false;
        if (!unknown) dropKey();   // the server said no, so nothing was made: the next try is a new order
        quoteKey = "";             // the price may have moved: ask again
        renderCart();
        if (e.data && e.data.need === "phone") return verifySheet();
        fail(e.message);
        if (!unknown) reloadMenu();   // maybe a dish or size changed
        return;
      }
    }
    if (res.next === "invoice" && tg && tg.openInvoice) {
      dropKey();
      tg.openInvoice(res.invoice_url, (status) => {
        placing = false;
        if (status === "paid") { clearCart(); renderDone({ next: "paid", total: res.total, lines: placedLines, fulfillment: ful, bill: placedBill }); }
        else renderCart();
      });
      return;
    }
    placing = false;
    if (res.next === "chapa") {
      dropKey();
      // what was paid for, kept with the payment: the cart may change before it's done
      store.set("gh_chapa", JSON.stringify({ tx_ref: res.tx_ref, url: res.checkout_url, total: res.total, test: res.test, at: Date.now(),
        cart: JSON.stringify(cart), ful, bill: Object.assign({}, res.bill || placedBill, { total: res.total })}));
      openPayPage(res.checkout_url);
      return go("chapa");
    }
    // the server's own copy of the bill for a transfer (what it will check the receipt against), else ours
    Object.assign(res, { lines: placedLines, fulfillment: ful, when, bill: Object.assign({}, placedBill, res.bill || {}, { pay: placedBill.pay, when }) });
    clearCart();
    renderDone(res);
  }
  function clearCart() {
    cart = {}; form.notes = ""; form.promo = ""; form.when = null; form.order_key = ""; form.order_key_sig = "";
    quote = null; quoteKey = ""; hist = null; histErr = false; orderErr = null; save();
  }

  // first cash order: the customer shares their Telegram number with one tap
  function verifySheet() {
    openSheetHtml('<h3 class="display picker-h">' + T("verify_h") + '</h3><p class="hint">' + T("verify_text") + '</p><div class="err" id="v-err" hidden></div>' +
      '<button class="btn block" id="verify-go" style="margin-top:14px">' + T("share_phone") + " <i>📱</i></button>");
  }
  async function verifyPhone() {
    if (!(await shareContact())) { const e = $("#v-err"); if (e) { e.textContent = t("verify_fail"); e.hidden = false; } haptic("heavy"); return; }
    closeSheet(); haptic("ok"); renderCart(); placeOrder();
  }
  // the customer's own Telegram number, signed by Telegram: true once the server has it
  function shareContact() {
    return new Promise((done) => {
    const fail = () => done(false);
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
      save(); done(true);
    });
    });
  }

  // ---------------- files: a receipt or a photo, made small on the phone before it's sent ----------------
  function readAs(file) {
    return new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(file); });
  }
  async function prepFile(file, side, pdfOk) {
    if (pdfOk && (file.type === "application/pdf" || /\.pdf$/i.test(file.name || ""))) {
      if (file.size > 3 * 1024 * 1024) throw new Error(t("bad_file"));
      return { data: await readAs(file), pdf: true };
    }
    const bad = () => new Error(t(pdfOk ? "bad_file" : "bad_photo"));
    if (file.type && !/^image\//.test(file.type)) throw bad();
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url; });
      const k = Math.min(1, side / Math.max(img.naturalWidth, img.naturalHeight, 1));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
      const g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
      return { data: c.toDataURL("image/jpeg", 0.85) };
    } catch (e) { throw bad(); } finally { URL.revokeObjectURL(url); }
  }
  // One file input for the whole app, kept outside the screens. Opening the phone's picker sends the app to the
  // background, and coming back can redraw the screen: an input inside it would be replaced before the photo
  // arrives, and the photo would be lost.
  let picker = null, onPick = null;
  function pickFile(accept, capture, cb) {
    if (!picker) {
      picker = document.createElement("input");
      picker.type = "file"; picker.hidden = true; picker.id = "file-picker";
      document.body.appendChild(picker);
      picker.addEventListener("change", () => {
        const f = picker.files && picker.files[0], then = onPick;
        picker.value = "";   // the same file can be picked again
        if (f && then) then(f);
      });
    }
    picker.accept = accept;
    if (capture) picker.setAttribute("capture", capture); else picker.removeAttribute("capture");
    onPick = cb;
    picker.click();
  }

  // ---------------- the transfer receipt, uploaded here instead of in the chat ----------------
  let rcBusy = false, doneRes = null;
  async function sendReceipt(file) {
    if (rcBusy) return;
    const err = (msg) => { const el = $("#rc-err"); if (el) { el.textContent = msg; el.hidden = false; } haptic("heavy"); };
    let f;
    try { f = await prepFile(file, 1600, true); } catch (e) { return err(e.message); }
    rcBusy = true;
    const btn = $("#rc-pick"), box = $("#rc-box");
    if (btn) { btn.disabled = true; btn.innerHTML = T("receipt_sending"); }
    if (box) box.innerHTML = (f.pdf ? '<div class="rc-pdf">📄 PDF</div>' : '<img src="' + f.data + '" alt="">') + '<div class="err" id="rc-err" hidden></div>';
    try {
      const r = await api("/api/receipt", { file: f.data }, 60000);
      rcBusy = false; me.awaiting = null;
      renderDone({ next: "placed", code: r.code, total: r.total, drop_code: r.drop_code, fulfillment: r.fulfillment || (doneRes && doneRes.fulfillment),
        lines: doneRes && doneRes.lines, when: doneRes && doneRes.when,
        // the server's saved bill for the order just made, with how it was paid from the screen before
        bill: r.bill ? Object.assign({ pay: doneRes && doneRes.bill && doneRes.bill.pay, when: doneRes && doneRes.when }, r.bill) : doneRes && doneRes.bill });
    } catch (e) {
      rcBusy = false;
      if (btn) { btn.disabled = false; btn.innerHTML = T("upload_receipt") + " <i>📎</i>"; }
      err(e.message);
      kickLive();   // it may have gone through before the connection dropped
    }
  }

  // ---------------- become a rider: one form instead of a chat back-and-forth ----------------
  const VEH = [["moto", "🏍"], ["bike", "🚲"], ["foot", "🚶"], ["car", "🚗"]];
  const rider = { vehicle: "", plate: "", photo: null, busy: false, err: "" };
  function renderRider() {
    view = "rider"; syncBack();
    const st = me.role ? "team" : me.riderApp;
    let body, dock = "";
    if (!initData) body = '<div class="empty" style="padding-top:60px">' + T("rider_open_tg") + "</div>";
    else if (st === "team") {
      body = '<div class="done" style="min-height:0;padding-top:24px"><div class="check"><span>🛵</span></div><h1 class="display">' + T("rider_team_h") + "</h1><p>" + T("rider_team_s") + "</p></div>";
      dock = '<div class="dock"><button class="btn block" data-go="staff">' + T("open_staff") + " <i>→</i></button></div>";
    } else if (st === "pending") {
      body = '<div class="done" style="min-height:0;padding-top:24px"><div class="check"><span>✓</span></div><h1 class="display">' + T("rider_pending_h") + "</h1><p>" + T("rider_pending_s") + "</p></div>";
      dock = '<div class="dock"><button class="btn block" data-go="menu">' + T("back_menu") + "</button></div>";
    } else {
      const plate = rider.vehicle === "moto" || rider.vehicle === "car";
      body = '<p class="hint" style="margin:4px 20px 0">' + T("rider_intro") + "</p>" +
        (st === "rejected" ? '<div class="card"><p class="hint" style="margin:0">' + T("rider_rejected") + "</p></div>" : "") +
        '<div class="card"><h3>' + T("rider_phone_h") + "</h3>" +
          (me.verified && form.phone ? '<div class="ok-line">✅ ' + esc(form.phone) + "</div>" : '<button class="btn block" id="rd-phone">' + T("use_tg_phone") + "</button>") +
          '<p class="hint">' + T("rider_phone_s") + "</p></div>" +
        '<div class="card"><h3>' + T("rider_how_h") + "</h3>" + VEH.map(([k, ic]) => '<button class="pay' + (rider.vehicle === k ? " on" : "") + '" data-veh="' + k + '"><span class="ic">' + ic +
          '</span><span class="t"><b>' + T("veh_" + k) + '</b></span><span class="dot"></span></button>').join("") + "</div>" +
        (plate ? '<div class="card"><h3>' + T("rider_plate_h") + '</h3><input class="field" id="rd-plate" autocapitalize="characters" autocomplete="off" maxlength="15" placeholder="3-A12345" value="' + esc(rider.plate) + '"></div>' : "") +
        '<div class="card rd-photo"><h3>' + T("rider_photo_h") + "</h3>" + (rider.photo ? '<img class="rd-ph" src="' + rider.photo + '" alt="">' : "") +
          '<p class="hint">' + T("rider_photo_s") + '</p>' +
          '<button class="' + (rider.photo ? "ghost" : "btn block") + '" id="rd-photo-pick">' + (rider.photo ? T("rider_photo_change") : T("rider_photo_btn")) + "</button></div>" +
        '<div class="err" id="rd-err"' + (rider.err ? "" : " hidden") + ' style="margin:12px 20px 0">' + esc(rider.err) + "</div>" +
        '<div style="height:110px"></div>';
      dock = '<div class="dock"><button class="btn block" id="rd-send"' + (rider.busy ? " disabled" : "") + ">" + (rider.busy ? T("receipt_sending") : T("rider_send") + " <i>→</i>") + "</button></div>";
    }
    $("#app").innerHTML = pageHead(t("rider_title")) + body + "</div>" + dock;
    const p = $("#rd-plate"); if (p) p.addEventListener("input", () => { rider.plate = p.value; });
  }
  async function riderPhone() {
    if (await shareContact()) { haptic("ok"); rider.err = ""; } else { rider.err = t("verify_fail"); haptic("heavy"); }
    if (view === "rider") renderRider();
  }
  async function riderPhoto(file) {
    try { rider.photo = (await prepFile(file, 1024, false)).data; rider.err = ""; } catch (e) { rider.err = e.message; }
    if (view === "rider") renderRider();
  }
  // a team member must hear from the bot (new jobs, approval): ask once for permission to message them
  function allowMessages() {
    return new Promise((done) => {
      try {
        if (!(tg && tg.requestWriteAccess && tg.isVersionAtLeast && tg.isVersionAtLeast("6.9"))) return done(false);
        tg.requestWriteAccess((ok) => done(!!ok));
      } catch (e) { done(false); }
    });
  }
  async function riderSend() {
    if (rider.busy) return;
    const fail = (msg) => { rider.err = msg; haptic("heavy"); renderRider(); };
    if (!(me.verified && form.phone)) return fail(t("rider_phone_first"));
    if (!rider.vehicle) return fail(t("rider_choose"));
    if ((rider.vehicle === "moto" || rider.vehicle === "car") && rider.plate.trim().length < 3) return fail(t("rider_plate_need"));
    rider.busy = true; rider.err = ""; renderRider();
    await allowMessages();   // so the bot can tell them when they're approved
    try {
      await api("/api/rider/apply", { vehicle: rider.vehicle, plate: rider.plate, photo: rider.photo }, 60000);
      rider.busy = false; me.riderApp = "pending"; rider.photo = null; haptic("ok"); renderRider();
    } catch (e) {
      rider.busy = false;
      if (e.data && e.data.need === "phone") me.verified = false;
      fail(e.message);
    }
  }

  // ---------------- Chapa: pay online, then the order is made ----------------
  function openPayPage(url) {
    try { if (tg && tg.openLink) tg.openLink(url); else window.open(url, "_blank"); } catch (e) { window.open(url, "_blank"); }
  }
  function pendingPay() {
    const p = load("gh_chapa", null);
    if (p && Date.now() - p.at > 3 * 3600 * 1000) { store.remove("gh_chapa"); return null; }
    return p;
  }
  function renderChapa() {
    view = "chapa"; syncBack();
    const p = pendingPay();
    if (!p) return go("menu");
    $("#app").innerHTML = '<div class="done"><div class="check wait"><span>⏳</span></div><div class="kicker">' + T("chapa_wait") + '</div><h1 class="display">' + money(p.total) + "</h1><p>" + T("chapa_text") + "</p>" +
      (p.test ? '<p class="muted">' + T("chapa_test") + "</p>" : "") + '<div class="err" id="pay-note" hidden></div>' +
      '<button class="linkbtn" id="pay-open" style="margin-top:14px">' + T("chapa_open") + "</button>" +
      '<button class="linkbtn" id="pay-other" style="margin-top:6px">' + T("pay_other") + "</button></div>" +
      '<div class="dock"><button class="btn block" id="pay-check">' + T("chapa_check") + " <i>✓</i></button></div>";
    clearInterval(payTimer);
    payTimer = setInterval(() => { if (!document.hidden) checkPay(false); }, 4000);
  }
  async function checkPay(loud) {
    const p = pendingPay();
    if (!p) { clearInterval(payTimer); return; }
    if (checkPay.busy) return;
    checkPay.busy = true;
    let r;
    try { r = await api("/api/pay-status", { tx_ref: p.tx_ref }); } catch (e) { if (loud) toast(e.message); return; } finally { checkPay.busy = false; }
    if (!pendingPay()) return;   // cancelled meanwhile
    if (r.status === "paid") {
      clearInterval(payTimer); store.remove("gh_chapa");
      const sameCart = !p.cart || p.cart === JSON.stringify(cart);
      const placedLines = sameCart ? lines() : [], ful = p.ful || form.fulfillment;
      const placedBill = p.bill || Object.assign(currentBill(), { total: p.total });
      if (sameCart) clearCart();   // dishes added after paying were never ordered: they stay in the cart
      renderDone({ next: "paid", code: r.code, total: p.total, lines: placedLines, fulfillment: ful, bill: placedBill });
    } else if (r.status === "failed" || r.status === "unknown" || r.status === "cancelled") {
      clearInterval(payTimer); store.remove("gh_chapa");
      if (view === "chapa") { go("cart"); if (r.status !== "cancelled") showOrderErr(t("chapa_failed")); }
    } else if (loud && view === "chapa") { const n = $("#pay-note"); if (n) { n.textContent = t("chapa_pending"); n.hidden = false; } }
  }

  // changed their mind: cancel the waiting online payment and go back to the cart to pick another way
  async function payOther(btn) {
    const p = pendingPay();
    if (!p) return go("cart");
    if (btn) btn.disabled = true;
    try { await api("/api/pay-cancel", { tx_ref: p.tx_ref }); }
    catch (e) {
      if (btn) btn.disabled = false;
      toast(e.message);
      if (!e.net) checkPay(false);   // maybe it was paid after all
      return;
    }
    clearInterval(payTimer); payTimer = null;
    store.remove("gh_chapa");
    if (form.payment === "chapa") { form.payment = ""; save(); }
    go("cart");
  }

  // ---------------- render: done ----------------
  function renderDone(res) {
    view = "done"; syncBack();
    haptic("ok");
    let body;
    if (res.next === "receipt") {
      const a = res.account;
      body = '<div class="kicker">' + T("almost") + '</div><h1 class="display">' + T("send_amt", { total: money(res.total) }) + "</h1><p>" + T("transfer_text") + "</p>" +
        '<div class="acct"><small>' + esc(a.name) + (a.holder ? " · " + esc(a.holder) : "") + '</small><div class="num">' + esc(a.account) + '</div><button class="linkbtn" data-copy="' + esc(a.account) + '">' + T("copy_num") + "</button></div>" +
        '<p class="hint" style="margin:8px 0 0">' + T("pay_only") + "</p>" +
        '<div class="rc-box" id="rc-box"><small>' + T("receipt_hint") + '</small><div class="err" id="rc-err" hidden></div></div>';
      doneRes = res;
    } else if (res.next === "paid") {
      body = '<div class="kicker">' + T("paid") + (res.code ? " · " + esc(res.code) : "") + '</div><h1 class="display">' + T("thanks") + "</h1><p>" + T("paid_text") + "</p>";
    } else {
      body = '<div class="kicker">' + T("placed") + '</div><h1 class="display">' + esc(res.code || "") + "</h1><p>" + T("placed_text") + "</p>";
    }
    if (res.when) body += '<p class="sched-note">🕒 ' + T("sched_line", { when: whenText(res.when) }) + "</p>";
    if (res.drop_code && res.fulfillment === "delivery") body += '<div class="card code-card"><small>' + T("drop_code_h") + '</small><div class="drop">' + esc(res.drop_code) + "</div><p>" + T("drop_code_s") + "</p></div>";
    const receipt = res.bill && res.bill.lines && res.bill.lines.length ? '<div class="card receipt">' + billHTML(res.bill) + "</div>" :
      res.lines && res.lines.length ? '<div class="card receipt"><h3>' + (res.fulfillment === "pickup" ? T("pickup_order") : T("delivery_order")) + "</h3>" +
      res.lines.map((l) => '<div class="sum"><span>' + l.qty + " × " + esc(l.r.name) + "</span><span>" + money(l.qty * l.r.price) + "</span></div>").join("") +
      '<div class="sum total"><span>' + T("total") + "</span><b>" + money(res.total) + "</b></div></div>" : "";
    $("#app").innerHTML = '<div class="done"><div class="check"><span>✓</span></div>' + body + receipt +
      (res.next === "receipt" ? '<button class="linkbtn" data-go="menu" style="margin-top:14px">' + T("back_menu") + "</button>" :
        '<button class="linkbtn" id="to-chat" style="margin-top:18px">' + T("back_chat") + "</button>") +
      '</div><div class="dock">' + (res.next === "receipt" ? '<button class="btn block" id="rc-pick">' + T("upload_receipt") + " <i>📎</i></button>" :
        '<button class="btn block" data-go="track">' + T("track_my") + " <i>→</i></button>") + "</div>";
    kickLive();
    refreshMe();
  }

  // ---------------- navigation ----------------
  // the staff screens' code is only downloaded by staff, the first time they open them
  let staffJs = null;
  function loadStaff() {
    if (window.GHStaff) return Promise.resolve();
    if (!staffJs) staffJs = new Promise((ok, fail) => {
      // the team screens' words in Amharic and Afaan Oromo come first (only when one of them is chosen)
      if (lang !== "en" && !window.GH_STAFF_I18N) { const w = document.createElement("script"); w.src = "/app/static/staff_i18n.js?v=" + VER; w.async = false; document.body.appendChild(w); }
      const js = document.createElement("script");
      js.async = false;
      js.src = "/app/static/staff.js?v=" + VER;
      js.onload = () => (window.GHStaff ? ok() : fail(new Error("staff")));
      js.onerror = () => { staffJs = null; fail(new Error("staff")); };
      document.body.appendChild(js);
    });
    return staffJs;
  }
  function go(v) {
    // a newer app is out: load it when moving to a screen with nothing typed in it (the cart is kept)
    if (stale && ["menu", "track", "history"].includes(v) && !placing && !take) { stale = false; location.reload(); return; }
    if (v === "staff" && !window.GHStaff) {
      $("#app").innerHTML = '<div class="empty" style="padding-top:120px">' + T("loading") + "</div>";
      view = "staff";
      return loadStaff().then(() => { if (view === "staff") go("staff"); }, () => { toast(t("menu_fail")); go("menu"); });
    }
    const was = view;
    view = v;
    window.onscroll = null;
    if (v !== "chapa") { clearInterval(payTimer); payTimer = null; }
    if (was === "track" && v !== "track") { dropMaps(""); trackSig = ""; }
    if (window.GHStaff) window.GHStaff.stop();
    if (v === "staff" && take) endTake(false);   // back to the dashboard: their own cart again
    if (v === "staff" && window.GHStaff) { stopLive(); document.documentElement.dataset.view = "staff"; window.GHStaff.open(me.role); syncBack(); return; }
    if (v === "track") { renderTrack(); kickLive(); }
    else if (v === "cart") renderCart();
    else if (v === "history") renderHistory();
    else if (v === "chapa") renderChapa();
    else if (v === "rider") renderRider();
    else if (v === "build" && window.GHBuild && M.builder) window.GHBuild.open();
    else { view = "menu"; renderMenu(); }
    if (v !== "track" && was === "staff") schedLive();   // back from the team screens: the customer poll resumes
    document.documentElement.dataset.view = view;   // (the layout for wide screens depends on the screen)
    window.scrollTo(0, 0);
    syncBack();
  }
  function syncBack() {
    if (!tg || !tg.BackButton) return;
    if (sheetItem || ["cart", "track", "history", "chapa", "rider", "build"].includes(view) || (view === "staff" && window.GHStaff && window.GHStaff.canGoBack())) tg.BackButton.show(); else tg.BackButton.hide();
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
      if (!it) { renderMenu(); return; }   // taken off the menu meanwhile: show the menu as it is now
      if (it.sold_out) { toast(t("sold_out_toast", { name: it.name })); return; }
      if (it.variants.length) return openSheet(it.id);
      add(it.id, 1); refreshMenuBits(); toast(t("added", { name: it.name }));
      return;
    }
    if (d.go) return go(d.go === "menu" && take && view === "menu" ? "staff" : d.go);
    if (d.endtake) return go("staff");
    if (d.annopen) return showAnnouncement(null, "again");
    if (d.annclose) return closeAnnouncement();
    if (d.anngo !== undefined) {
      closeAnnouncement();
      if (d.preview) return;
      if (d.anngo === "code" && d.code) { form.promo = d.code; save(); toast(t("ann_used", { code: d.code })); haptic("ok"); }
      if (view !== "menu") go("menu");
      if (d.anngo.indexOf("cat:") === 0) setTimeout(() => { const s = $("#sec-" + CSS.escape(d.anngo.slice(4))); if (s) window.scrollTo({ top: s.offsetTop - 104, behavior: "smooth" }); }, 250);
      return;
    }
    if (d.rsopen) { const l = live.find((x) => x.status === "delivered"); if (me.toRate || l) openRating(me.toRate && (!l || me.toRate.id === l.id) ? me.toRate : l); return; }
    if (rs && d.rs) { rs[d.rs] = Number(d.n); if (d.rs === "rider") rs.tags.clear(); haptic("light"); return repaintRating(); }
    if (rs && d.rtag) { if (rs.tags.has(d.rtag)) rs.tags.delete(d.rtag); else rs.tags.add(d.rtag); haptic("light"); return repaintRating(); }
    if (rs && d.rsend) return sendRating(el);
    if (rs && d.rsskip) { store.set("gh_rs_skip_" + rs.o.id, "1"); rs = null; return closeSheet(); }
    if (d.rsclose) { rs = null; return closeSheet(); }
    if (d.langs) return langSheet();
    if (d.setlang) return setLang(d.setlang);
    if (d.rider && initData) return go("rider");
    if (d.rider) { const u = "https://t.me/" + M.bot_username + "?startapp=rider"; if (tg && tg.openTelegramLink) tg.openTelegramLink(u); else window.open(u, "_blank"); return; }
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
    if (d.histretry) { histErr = false; return renderHistory(); }
    if (d.cancel) {
      if (!(await confirmBox(t("cancel_confirm")))) return;
      el.disabled = true;
      liveGen++;   // a tracker answer already on its way is older than this
      try { const r = await api("/api/cancel", { id: Number(d.cancel) }); liveGen++; setLive(r.orders || []); toast(t("cancelled_toast")); haptic("ok"); }
      catch (err) { el.disabled = false; toast(err.message); kickLive(); }
      return;
    }
    if (d.rate) {
      const group = el.closest(".stars"), btns = group ? [...group.querySelectorAll("button")] : [el];
      btns.forEach((b) => { b.disabled = true; });
      liveGen++;
      const body = { id: Number(d.id) }; body[d.rate] = Number(d.n);
      try {
        const r = await api("/api/rate", body);
        liveGen++;
        const o = live.find((x) => x.id === Number(d.id));
        if (o) { o.rating = r.rating; o.rider_rating = r.rider_rating; }
        toast(t("thanks_rating")); haptic("ok"); if (view === "track") renderTrack(true);
      } catch (err) { btns.forEach((b) => { b.disabled = false; }); toast(err.message); }
      return;
    }
    if (d.copy) {
      let ok = false;
      try { await navigator.clipboard.writeText(d.copy); ok = true; } catch (err) {
        try {   // older WebViews: the textarea trick
          const ta = document.createElement("textarea"); ta.value = d.copy; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
          document.body.appendChild(ta); ta.select(); ok = document.execCommand("copy"); ta.remove();
        } catch (e2) { ok = false; }
      }
      toast(ok ? t("copied", { x: d.copy }) : t("copy_fail"));
      if (ok) haptic("light");
      return;
    }
    if (el.id === "place") return placeOrder();
    if (el.id === "verify-go") return verifyPhone();
    if (el.id === "pay-open") { const p = pendingPay(); if (p) openPayPage(p.url); return; }
    if (el.id === "pay-check") return checkPay(true);
    if (el.id === "pay-other") return payOther(el);
    if (el.id === "pin-open") return openPicker();
    if (el.id === "pin-me") return findMe(true);
    if (el.id === "pin-ok" && maps.picker) {
      const c = maps.picker.map.getCenter();
      form.lat = Math.round(c.lat * 1e6) / 1e6; form.lon = Math.round(c.lng * 1e6) / 1e6; save();
      closeSheet(); haptic("ok"); renderCart(); return;
    }
    if (el.id === "to-chat") { if (tg) tg.close(); else go("menu"); return; }
    if (el.id === "rc-pick") { if (!rcBusy) pickFile("image/*,application/pdf", "", sendReceipt); return; }
    if (el.id === "rd-photo-pick") { pickFile("image/*", "user", riderPhoto); return; }
    if (el.id === "rd-phone") return riderPhone();
    if (el.id === "rd-send") return riderSend();
    if (d.veh) { rider.vehicle = d.veh; rider.err = ""; haptic("light"); return renderRider(); }
    if (el.id === "share-phone" && tg && tg.requestContact) {
      tg.requestContact((ok, res) => {
        const p = ok && res && res.responseUnsafe && res.responseUnsafe.contact && res.responseUnsafe.contact.phone_number;
        if (ok && res && res.response) api("/api/verify-phone", { response: res.response }).then(() => { me.verified = true; }).catch(() => {});
        if (p) { form.phone = p.startsWith("+") ? p : "+" + p; save(); renderCart(); }
        else if (ok) setTimeout(() => api("/api/me", {}).then((r) => { if (r.phone) { form.phone = r.phone; me.verified = !!r.verified; save(); renderCart(); } }).catch(() => {}), 1200);
      });
    }
  });
  $("#sheet-backdrop").addEventListener("click", closeSheet);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (!M) return;
    if (view === "chapa") checkPay(false);
    if (view === "track" || view === "menu") kickLive();   // one fresh look when the app comes back
    if (hiddenAt && Date.now() - hiddenAt > 10 * 60000) { reloadMenu(true); refreshMe(); }   // away a while: prices or sold-out may have changed
    hiddenAt = 0;
  });

  // ---------------- start ----------------
  async function refreshMe() {
    if (!initData) return;
    try {
      const r = await api("/api/me", {});
      me = { role: r.role, open: r.open !== false, places: r.places || {}, loyalty: r.loyalty, verified: !!r.verified,
        awaiting: r.awaiting_receipt || null, riderApp: r.rider_app || "", toRate: r.to_rate || null };
      if (!store.get("gh_lang") && r.lang) { lang = I.pick(r.lang); document.documentElement.lang = lang; }
      if (!take) {   // (taking an order for someone else: their details, never the team member's own)
        if (!form.phone && r.phone) form.phone = r.phone;
        if (!form.address && r.address) form.address = r.address;
        if (form.lat == null && r.pin) { form.lat = r.pin.lat; form.lon = r.pin.lon; }
        save();
      }
    } catch (e) {}
  }
  // the menu: from the server, or (no connection) the copy from the last visit
  async function loadMenu() {
    const inline = document.getElementById("menu-data");   // sent inside the page: no second request
    if (inline) {
      inline.remove();
      try { const m = JSON.parse(inline.textContent); if (m && m.items) { setMenu(m); offline = false; cacheMenu(m); return true; } } catch (e) {}
    }
    try {
      const m = await api("/api/menu");
      setMenu(m); offline = false; cacheMenu(m);
      return true;
    } catch (e) {
      let c = null;
      try { c = JSON.parse(store.get("gh_menu_cache")); } catch (e2) { c = null; }
      if (c && c.items) { setMenu(c); stale = false; offline = true; menuAt = 0; return true; }   // a saved copy says nothing about updates
      $("#app").innerHTML = '<div class="empty" style="padding-top:120px">' + T("menu_fail") + "<br>" + esc(e.message) +
        '<br><br><button class="btn" id="menu-retry">' + T("retry") + " <i>↻</i></button></div>";
      return false;
    }
  }
  function initTelegram() {
    if (!tg || initTelegram.done) return;
    initTelegram.done = true;
    try { tg.ready(); tg.expand(); } catch (e) {}
    try { tg.setHeaderColor("#F4F6F2"); tg.setBackgroundColor("#F4F6F2"); tg.disableVerticalSwipes && tg.disableVerticalSwipes(); } catch (e) {}
    tg.BackButton && tg.BackButton.onClick(() => {
      if (sheetItem) closeSheet();
      else if (view === "staff" && window.GHStaff && window.GHStaff.back()) syncBack();
      else go("menu");
    });
  }
  // offline: keep trying for the live menu every 20 s while the app is open
  function retryMenu() {
    setTimeout(async () => { if (!offline) return; if (document.hidden || !(await reloadMenu(true))) retryMenu(); }, 20000);
  }
  // t.me/<bot>?startapp opens the bot's main Mini App inside Telegram (set up in BotFather)
  function tgLink(route) {
    if (!M || !M.bot_username) return "";
    const r = /^[A-Za-z0-9_-]{1,64}$/.test(route || "") && route !== "menu" ? "=" + route : "";
    return "https://t.me/" + M.bot_username + "?startapp" + r;
  }
  async function start() {
    document.documentElement.lang = lang;
    initTelegram();
    const meNow = initData ? refreshMe() : null;   // asked for at once, alongside drawing the menu
    if (initData && !live.length) live = cachedLive();   // the tracking strip right away; the server corrects it
    const liveNow = initData ? loadLive() : null;       // and the fresh orders, at the same time
    if (!(await loadMenu())) return;
    const gone = pruneCart(items);   // dishes that left the menu
    if (gone.length) toast(t("menu_changed", { list: gone.join(", ") }));
    if (offline) retryMenu();
    // the team (owner, admins, kitchen, riders) open straight into their own dashboard; 🍔 still reaches
    // the menu. The role is remembered so the menu doesn't flash first.
    const crew = (r) => ["rider", "kitchen", "admin", "owner", "operator", "waiter"].includes(r);
    // which screen to open: the bot's buttons add #track, #rider…; Telegram adds its own data after it
    // (#track&tgWebAppData=…), and a t.me/<bot>?startapp=track link passes it as the start parameter
    const route = (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) || location.hash.slice(1).split("&")[0];
    // opened in an ordinary browser (a shared link, Instagram…): go to the same screen inside Telegram.
    // #web keeps the plain web page, for looking at the menu on a computer.
    if (!initData && route !== "web" && tgLink()) return location.replace(tgLink(route));
    // screens a team member opens as a customer: their own order, a rating, the menu itself
    const dish = /^dish-/.test(route || "") && items[route.slice(5)] ? route.slice(5) : "";   // from the daily message
    const asCustomer = ["menu", "track", "rate", "web", "build"].includes(route) || !!dish || pendingPay();
    const joining = /^join-[A-Za-z0-9]{6,40}$/.test(route || "") ? route.slice(5) : "";   // a team invite link
    const wantStaff = !!joining || route === "staff" || (crew(store.get("gh_role")) && !asCustomer);
    if (joining) $("#app").innerHTML = '<div class="empty" style="padding-top:120px">💚 Joining the GREEN HOUSE team…</div>';
    else if (!wantStaff) renderMenu();
    if (!initData) { if (wantStaff) renderMenu(); return; }
    await meNow;
    if (joining) {
      try {
        await allowMessages();   // new orders and jobs come to them from the bot
        const r = await api("/api/join", { code: joining });
        me.role = r.role; haptic("ok");
        if (!r.already) toast("💚 Welcome to the team!");
      } catch (e) { toast(e.message); }
    }
    if (route === "rider" && !me.role) return go("rider");
    if (crew(me.role)) store.set("gh_role", me.role); else store.remove("gh_role");
    if (me.role && !asCustomer) return go("staff");
    if (pendingPay()) go("chapa");   // back from the payment page
    else if (route === "track") go("track");
    else if (route === "build" && M.builder) go("build");
    else if (me.awaiting && view === "menu") renderDone({ next: "receipt", total: me.awaiting.total, account: me.awaiting.account,
      bill: me.awaiting.bill ? Object.assign({ pay: "📱 " + me.awaiting.account.name }, me.awaiting.bill) : null });
    else if (view === "menu") renderMenu();
    if (liveNow) liveNow.finally(() => schedLive()); else kickLive();
    if (dish && view === "menu") return openSheet(dish);   // straight to today's dish
    if (!maybeAskRating(route === "rate") && route !== "track") setTimeout(() => showAnnouncement(), 900);
  }
  document.addEventListener("click", (e) => {
    if (e.target.closest("#menu-retry")) { $("#app").innerHTML = '<div class="empty" style="padding-top:120px">' + T("loading") + "</div>"; start(); }
  });
  // shared with staff.js
  window.GH = { tg, initData, $, esc, api, fetchBlob, store, money, haptic, toast, clock, items: () => items, menu: () => M, go, syncBack, showAnnouncement, pickFile,
    lang: () => lang, langShort: () => I.SHORT[lang], langLabel: () => T("language"),
    mountMap, mark, sweep, fit, locate, kmText, distKm, JIMMA, maps: () => maps,
    setView: (v) => { view = v; },
    refreshMenu: (force) => reloadMenu(force),
    // staff sheets are dialogs too, and Telegram's back button closes them
    setSheet: (html) => { $("#sheet").innerHTML = html; sheetItem = sheetItem || { other: true, staff: true }; showSheet(); syncBack(); },
    closeSheet: () => { closeSheet(); },
    lang: () => lang, ver: VER, count, view: () => view, isOpen: () => me.open || laterOnly(), icons: { bag: ICON_BAG },
    addToCart: (key, n) => add(key, n),
    startTake, prepFile,
    refreshMenu: async () => { setMenu(await api("/api/menu")); cacheMenu(M); offline = false; } };
  start();
})();

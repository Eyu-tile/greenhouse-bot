/* "Build your burger": the customer stacks pieces on a plate and orders the burger they made.
   The owner and admins set the pieces and prices (staff app → Shop); the server prices every burger itself
   (builder.py), so the number shown here is only a preview of what the quote will say.
   Piece pictures: /app/static/build/<look>.webp (buns: <look>-top / <look>-bottom); their height ÷ width
   ratios are in looks.js (window.GHLooks), so the stack can be laid out before the pictures arrive. */
(() => {
  "use strict";
  // loaded before app.js (so a built burger in a saved cart is known from the first paint); app.js's helpers
  // (window.GH) are picked up on first use
  let G, $, esc, haptic, toast;
  const ready = () => { if (!G) { G = window.GH; ({ $, esc, haptic, toast } = G); } return G; };
  const I = window.GHT;
  const T = (k, v) => esc(I.t(G.lang(), k, v));
  const GROUPS = ["bun", "patty", "cheese", "topping", "sauce"];

  // how each piece sits in the stack (fractions of its own drawn height):
  //   w    width compared with the bun
  //   lift how much of it the next piece stands on top of (the rest is its top surface, hidden under the next one)
  //   sink how far it hangs below its slot (cheese drapes over the patty)
  const FIT = {
    "bun-top": { w: 1, lift: 0, sink: .3 }, "bun-bottom": { w: 1, lift: .62, sink: 0 },
    patty: { w: .97, lift: .6, sink: .12 }, cheese: { w: 1.04, lift: .14, sink: .55 },
    lettuce: { w: 1.08, lift: .3, sink: .35 }, tomato: { w: .96, lift: .45, sink: .25 }, onion: { w: .94, lift: .3, sink: .3 },
    pickles: { w: .9, lift: .35, sink: .3 }, egg: { w: 1, lift: .32, sink: .3 }, avocado: { w: .94, lift: .4, sink: .3 },
    bacon: { w: 1.02, lift: .35, sink: .3 }, jalapeno: { w: .9, lift: .3, sink: .3 }, mushroom: { w: .94, lift: .35, sink: .3 },
    "onion-rings": { w: 1.02, lift: .45, sink: .3 }, sauce: { w: .92, lift: .04, sink: .8 },
  };
  const fitOf = (file) => FIT[file] || FIT[file.replace(/-.*/, "")] || (file.indexOf("bun-") === 0 ? FIT[file.endsWith("-top") ? "bun-top" : "bun-bottom"] : { w: .95, lift: .35, sink: .3 });
  const ratio = (file) => (window.GHLooks && window.GHLooks[file]) || .3;
  const src = (file) => "/app/static/build/" + file + ".webp?v=" + G.ver;
  const files = (p, part) => p.group === "bun" ? p.look + "-" + part : p.look;

  let B = null, sel = {}, order = [], undo = [], tab = "bun", done = false, dropped = -1;

  const piece = (id) => B.pieces.find((p) => p.id === id);
  const inGroup = (g) => order.filter((id) => piece(id).group === g).length;
  const price = () => B.base + order.reduce((a, id) => a + piece(id).price, 0);
  function counts() { const c = {}; order.forEach((id) => (c[id] = (c[id] || 0) + 1)); return c; }
  // the cart key, written the server's way (group order, then the owner's piece order)
  function keyOf(list) {
    const c = {}; list.forEach((id) => (c[id] = (c[id] || 0) + 1));
    const ids = B.pieces.filter((p) => c[p.id]).sort((a, b) => GROUPS.indexOf(a.group) - GROUPS.indexOf(b.group));
    return "build:" + ids.map((p) => p.id + (c[p.id] > 1 ? "*" + c[p.id] : "")).join("-");
  }
  // what's missing before this burger can be ordered
  function missing() {
    const g = B.groups.find((x) => inGroup(x.id) < x.min);
    return g ? I.t(G.lang(), "build_need_" + g.id) : "";
  }

  // ---- the stack: bottom bun, then the rest by group (patties, cheese, toppings, sauce), each in the order picked ----
  function layers(withTop) {
    const bun = order.find((id) => piece(id).group === "bun");
    const out = [];
    if (bun) out.push(files(piece(bun), "bottom") + "#" + order.indexOf(bun));
    GROUPS.slice(1).forEach((g) => order.forEach((id, i) => { if (piece(id).group === g) out.push(piece(id).look + "#" + i); }));
    if (bun && withTop) out.push(files(piece(bun), "top"));
    return out;
  }
  // positions (px from the plate) for a list of layer files at a given bun width
  function place(list, W) {
    let y = 0;
    return list.map((f) => {
      const file = f.split("#")[0], fit = fitOf(file), w = W * fit.w, h = w * ratio(file);
      const at = { f, file, w, h, bottom: y - h * fit.sink };
      y = at.bottom + h * (fit.sink + fit.lift) + (fit.lift ? 0 : h);
      return at;
    });
  }
  // a small picture of a built burger (cart lines, order history)
  function thumb(key) {
    const parts = parse(key);
    if (!parts) return '<span style="font-size:40px">🍔</span>';
    const saved = { order };
    order = []; parts.forEach(([p, n]) => { for (let i = 0; i < n; i++) order.push(p.id); });
    const pos = place(layers(true), 46);
    order = saved.order;
    const top = pos.length ? Math.max(...pos.map((p) => p.bottom + p.h)) : 1, k = Math.min(1, 48 / top);
    return '<span class="bthumb" style="--k:' + k + '">' + pos.map((p) =>
      '<img alt="" src="' + src(p.file) + '" style="width:' + p.w.toFixed(1) + "px;bottom:" + p.bottom.toFixed(1) + "px;margin-left:" + (-p.w / 2).toFixed(1) + 'px">').join("") + "</span>";
  }

  // ---- reading a cart key (the same rules as builder.parse on the server) ----
  function parse(key) {
    if (!ready()) return null;
    const b = (G.menu() || {}).builder;
    if (!b || typeof key !== "string" || key.indexOf("build:") !== 0 || key.length > 240) return null;
    const seen = {}, per = {};
    const parts = [];
    for (const tok of key.slice(6).split("-")) {
      const [id, n0] = tok.split("*"), n = n0 === undefined ? 1 : Number(n0);
      const p = b.pieces.find((x) => x.id === id);
      if (!p || seen[id] || !(n >= 1 && n <= b.max_each) || (n0 !== undefined && n < 2)) return null;
      seen[id] = 1; per[p.group] = (per[p.group] || 0) + n; parts.push([p, n]);
    }
    for (const g of b.groups) if ((per[g.id] || 0) < g.min || (per[g.id] || 0) > g.max) return null;
    parts.sort((x, y) => GROUPS.indexOf(x[0].group) - GROUPS.indexOf(y[0].group) || b.pieces.indexOf(x[0]) - b.pieces.indexOf(y[0]));
    return parts;
  }
  function resolve(key) {
    const parts = parse(key);
    if (!parts) return null;
    const b = G.menu().builder;
    const name = I.t(G.lang(), "your_burger") + ": " + parts.map(([p, n]) => p.name + (n > 1 ? " ×" + n : "")).join(", ");
    const cat = (G.menu().categories.find((c) => c.id === "burger") || {}).id || "build";
    return { item: { id: key, name: I.t(G.lang(), "your_burger"), category: cat, image: "", variants: [], build: true },
      name, price: b.base + parts.reduce((a, [p, n]) => a + p.price * n, 0) };
  }

  // ---- the screen ----
  function open() {
    ready();
    B = (G.menu() || {}).builder;
    if (!B) { toast(I.t(G.lang(), "build_off")); return G.go("menu"); }
    if (!order.length || done) start();
    paint(true);
  }
  function start() {
    sel = {}; order = []; undo = []; done = false; tab = "bun"; dropped = -1;
    const bun = B.pieces.find((p) => p.group === "bun");
    if (bun) order.push(bun.id);
    const patty = B.pieces.find((p) => p.group === "patty");
    if (patty && (B.groups.find((g) => g.id === "patty") || {}).min) order.push(patty.id);
  }
  function stackHTML() {
    const list = layers(done), W = Math.min(300, window.innerWidth * .74);
    const pos = place(list, W);
    const top = pos.length ? Math.max(...pos.map((p) => p.bottom + p.h)) : 0;
    const room = Math.max(220, Math.min(380, window.innerHeight * .44)), k = Math.min(1, (room - 78) / Math.max(1, top));
    return '<div class="bstage" style="height:' + room + 'px"><div class="bplate"></div><div class="bstack" style="--k:' + k.toFixed(3) + '">' +
      pos.map((p, i) => {
        const fresh = (dropped >= 0 && p.f.endsWith("#" + dropped)) || (done && i === pos.length - 1);
        return '<img alt="" class="blayer' + (fresh ? " drop" : "") + '" src="' + src(p.file) + '" style="width:' + p.w.toFixed(1) + "px;bottom:" + p.bottom.toFixed(1) + "px;margin-left:" + (-p.w / 2).toFixed(1) + "px;z-index:" + (i + 1) + '">';
      }).join("") + "</div></div>";
  }
  function chipsHTML() {
    const c = counts();
    return B.pieces.filter((p) => p.group === tab).map((p) => {
      const n = c[p.id] || 0;
      const one = (B.groups.find((g) => g.id === p.group) || {}).max === 1;
      return '<div class="bchip' + (n ? " on" : "") + '"><button class="bpick" data-bpick="' + esc(p.id) + '"><span class="bimg"><img alt="" loading="lazy" src="' + src(files(p, "top")) + '"></span>' +
        (n ? '<b class="bcount">' + (one ? "✓" : "×" + n) + "</b>" : "") + '<span class="bname">' + esc(p.name) + '</span><small>+' + esc(G.money(p.price)) + "</small></button>" +
        (n && !one ? '<button class="bminus" data-bminus="' + esc(p.id) + '" aria-label="' + T("remove") + '">−</button>' : "") + "</div>";
    }).join("");
  }
  function paint(first) {
    const need = missing();
    const groups = B.groups.filter((g) => B.pieces.some((p) => p.group === g.id));
    if (!groups.some((g) => g.id === tab)) tab = groups[0].id;
    $("#app").innerHTML =
      '<div class="top"><div class="brand"><img src="/assets/logo-192.webp" alt="">' + esc(G.menu().restaurant.name) + '</div><div class="top-r">' +
      '<button class="cart-pill" data-bundo="1" aria-label="' + T("build_undo") + '"' + (undo.length && !done ? "" : " disabled") + '>↺</button>' +
      '<button class="cart-pill" data-go="cart" aria-label="' + T("cart_aria") + '">' + G.icons.bag + (G.count() ? "<b>" + G.count() + "</b>" : "") + "</button></div></div>" +
      '<h1 class="btitle">' + T("build_title_a") + " <em>" + T("build_title_b") + "</em></h1>" +
      '<div id="bstage">' + stackHTML() + "</div>" +
      (done ? '<div class="bdone">' + T("build_added") + '</div><div class="bacts"><button class="bbtn ghost" data-bagain="1">' + T("build_again") + '</button><button class="bbtn" data-go="cart">' + T("view_cart") + "</button></div>" :
        '<nav class="btabs">' + groups.map((g) => '<button class="chip' + (g.id === tab ? " on" : "") + '" data-btab="' + g.id + '">' + T("g_" + g.id) +
          (inGroup(g.id) ? ' <b class="bbadge">' + inGroup(g.id) + "</b>" : "") + "</button>").join("") + "</nav>" +
        '<div class="bchips" id="bchips">' + chipsHTML() + "</div>" +
        '<div class="bar show bbar"><div class="l"><small>' + (need ? esc(need) : T("your_burger")) + "</small><b>" + esc(G.money(price())) + '</b></div><button class="go" data-badd="1"' + (need || !G.isOpen() ? " disabled" : "") + ">" + T("build_add") + "</button></div>");
    if (first) window.scrollTo(0, 0);
    const fresh = document.querySelector(".blayer.drop");
    if (fresh) fresh.addEventListener("animationend", () => haptic(done ? "medium" : "light"), { once: true });
    dropped = -1;
  }
  function snapshot() { undo.push(order.slice()); if (undo.length > 40) undo.shift(); }
  function pick(id) {
    const p = piece(id), g = B.groups.find((x) => x.id === p.group);
    const c = counts();
    if (g.max === 1) {
      if (c[id]) return;
      snapshot();
      order = order.filter((x) => piece(x).group !== p.group);
      order.push(id);
      dropped = order.length - 1;
      return paint();
    }
    if ((c[id] || 0) >= B.max_each || inGroup(p.group) >= g.max) { haptic("heavy"); return toast(I.t(G.lang(), "build_limit")); }
    snapshot();
    order.push(id);
    dropped = order.length - 1;
    paint();
  }
  function minus(id) {
    const i = order.lastIndexOf(id);
    if (i < 0) return;
    snapshot();
    order.splice(i, 1);
    haptic("soft");
    paint();
  }
  function addToCart() {
    if (missing()) return;
    done = true;
    haptic("light");
    G.addToCart(keyOf(order), 1);
    paint();
  }

  document.addEventListener("click", (e) => {
    if (!ready() || G.view() !== "build") return;
    const el = e.target.closest("button");
    if (!el || el.disabled) return;
    const d = el.dataset;
    if (d.bpick) pick(d.bpick);
    else if (d.bminus) minus(d.bminus);
    else if (d.btab) { tab = d.btab; haptic("soft"); paint(); }
    else if (d.bundo) { if (undo.length) { order = undo.pop(); haptic("soft"); paint(); } }
    else if (d.badd) addToCart();
    else if (d.bagain) { start(); haptic("light"); paint(true); }
  });

  window.GHBuild = { open, resolve, thumb, parse };
})();

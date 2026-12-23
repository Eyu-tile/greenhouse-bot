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
    "bun-top": { w: 1, lift: 0, sink: .16 }, "bun-bottom": { w: 1, lift: .62, sink: 0 },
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

  // order: the burger from the plate up, as picked (order[0] is the bun: the bottom half, and the top half once
  // `capped`); every other pick lands on top of the last one
  let B = null, order = [], undo = [], tab = "bun", done = false, capped = false, preview = false, dropped = -1, dropTop = false;

  const piece = (id) => B.pieces.find((p) => p.id === id);
  const inGroup = (g) => order.filter((id) => piece(id).group === g).length;
  const price = () => B.base + order.reduce((a, id) => a + piece(id).price, 0);
  function counts() { const c = {}; order.forEach((id) => (c[id] = (c[id] || 0) + 1)); return c; }
  // the cart key, written the server's way: the pieces from the bottom up, the same piece twice in a row as id*2
  function keyOf(list) {
    const runs = [];
    list.forEach((id) => { const r = runs[runs.length - 1]; if (r && r[0] === id) r[1]++; else runs.push([id, 1]); });
    return "build:" + runs.map(([id, n]) => id + (n > 1 ? "*" + n : "")).join("-");
  }
  // what's missing before this burger can be ordered
  function missing() {
    const g = B.groups.find((x) => inGroup(x.id) < x.min);
    return g ? I.t(G.lang(), "build_need_" + g.id) : "";
  }

  // ---- the stack: the bottom bun, every piece in the order it was picked, then the top bun once it's on ----
  function layers(withTop) {
    if (!order.length) return [];
    const bun = piece(order[0]);
    const out = [files(bun, "bottom") + "#0"];
    order.slice(1).forEach((id, i) => out.push(piece(id).look + "#" + (i + 1)));
    if (withTop) out.push(files(bun, "top") + "#top");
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
    const total = {}, per = {};
    const parts = [];
    for (const tok of key.slice(6).split("-")) {
      const [id, n0] = tok.split("*"), n = n0 === undefined ? 1 : Number(n0);
      const p = b.pieces.find((x) => x.id === id);
      if (!p || !(n >= 1 && n <= b.max_each) || (n0 !== undefined && n < 2) || (parts.length && parts[parts.length - 1][0].id === id)) return null;
      total[id] = (total[id] || 0) + n;
      if (total[id] > b.max_each) return null;
      per[p.group] = (per[p.group] || 0) + n; parts.push([p, n]);
    }
    if (!parts.length || parts[0][0].group !== "bun") return null;
    for (const g of b.groups) if ((per[g.id] || 0) < g.min || (per[g.id] || 0) > g.max) return null;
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
    order = []; undo = []; done = false; capped = false; preview = false; tab = "bun"; dropped = -1; dropTop = false;
    const bun = B.pieces.find((p) => p.group === "bun");
    if (bun) order.push(bun.id);
    tab = B.pieces.some((p) => p.group === "patty") ? "patty" : "bun";   // the bun is on the plate: next, a patty
  }
  function stackHTML() {
    const list = done ? [] : layers(capped), W = Math.min(300, window.innerWidth * .74);   // added: the plate is empty
    const pos = place(list, W);
    const top = pos.length ? Math.max(...pos.map((p) => p.bottom + p.h)) : 0;
    const room = preview ? Math.max(260, Math.min(460, window.innerHeight * .5)) : Math.max(220, Math.min(380, window.innerHeight * .44)), k = Math.min(1, (room - 78) / Math.max(1, top));
    return '<div class="bstage" style="height:' + room + 'px"><div class="bplate"></div><div class="bstack" style="--k:' + k.toFixed(3) + '">' +
      pos.map((p, i) => {
        const fresh = (dropped >= 0 && p.f.endsWith("#" + dropped)) || (dropTop && p.f.endsWith("#top"));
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
        preview ? previewHTML() :
        '<nav class="btabs">' + groups.map((g) => '<button class="chip' + (g.id === tab ? " on" : "") + '" data-btab="' + g.id + '">' + T("g_" + g.id) +
          (inGroup(g.id) ? ' <b class="bbadge">' + inGroup(g.id) + "</b>" : "") + "</button>").join("") + "</nav>" +
        (tab === "bun" && order.length > 1 && !capped ? '<p class="bhint">' + T("build_cap_hint") + "</p>" : "") +
        '<div class="bchips" id="bchips">' + chipsHTML() + "</div>" +
        '<div class="bar show bbar"><div class="l"><small>' + (need ? esc(need) : T("your_burger")) + "</small><b>" + esc(G.money(price())) + "</b></div>" +
          // the customer closes the burger, sees it whole on the preview, and adds it from there
          (need ? '<button class="go" disabled>' + T("build_cap") + "</button>" :
            capped ? '<button class="go" data-bprev="1">' + T("build_preview") + "</button>" : '<button class="go" data-bcap="1">' + T("build_cap") + "</button>") + "</div>");
    if (first) window.scrollTo(0, 0);
    document.querySelectorAll(".blayer.drop").forEach((el) => el.addEventListener("animationend", () => haptic(el.src.indexOf("-top.") > 0 ? "medium" : "light"), { once: true }));
    dropped = -1; dropTop = false;
  }
  // the finished burger: every piece from the bun up with its price, the total, then add it or keep building
  function previewHTML() {
    const runs = [];
    order.forEach((id) => { const r = runs[runs.length - 1]; if (r && r[0] === id) r[1]++; else runs.push([id, 1]); });
    const rows = runs.map(([id, n], i) => {
      const p = piece(id);
      return '<div class="bprow"><span>' + esc(p.name) + (i === 0 ? ' <small class="muted">' + T("build_both_halves") + "</small>" : "") + (n > 1 ? " <b>×" + n + "</b>" : "") +
        "</span><span>" + esc(G.money(p.price * n)) + "</span></div>";
    }).reverse().join("");
    return '<div class="bprev"><div class="bprev-h">' + T("build_ready") + "</div>" + rows +
      (B.base ? '<div class="bprow"><span>' + T("build_base") + "</span><span>" + esc(G.money(B.base)) + "</span></div>" : "") +
      '<div class="bprow total"><span>' + T("total") + "</span><span>" + esc(G.money(price())) + "</span></div></div>" +
      '<div class="bacts"><button class="bbtn ghost" data-bedit="1">' + T("build_keep") + '</button><button class="bbtn" data-badd="1"' + (G.isOpen() ? "" : " disabled") + ">" +
      T("build_add") + " · " + esc(G.money(price())) + "</button></div>";
  }
  function snapshot() { undo.push({ order: order.slice(), capped, preview }); if (undo.length > 40) undo.shift(); }
  function pick(id) {
    const p = piece(id), g = B.groups.find((x) => x.id === p.group);
    if (p.group === "bun") {
      if (order.length <= 1) {          // nothing on it yet: change the bun on the plate
        if (order[0] === id) return;
        snapshot(); order = [id]; dropped = 0;
        return paint();
      }
      if (capped && order[0] === id) return;
      snapshot();                       // fillings on it: this bun closes the burger (both halves are this bun)
      order[0] = id; capped = true; dropTop = true; preview = true;
      return paint();
    }
    const c = counts();
    if ((c[id] || 0) >= B.max_each || inGroup(p.group) >= g.max) { haptic("heavy"); return toast(I.t(G.lang(), "build_limit")); }
    snapshot();
    order.push(id);                     // on top of the last piece (under the top bun, which lifts, if it's on)
    dropped = order.length - 1;
    paint();
  }
  function minus(id) {
    const i = order.lastIndexOf(id);
    if (i < 1) return;
    snapshot();
    order.splice(i, 1);
    haptic("soft");
    paint();
  }
  // only from the preview: the burger shrinks into the cart, the plate is left empty
  function addToCart() {
    if (missing() || !capped || !preview) return;
    const stack = document.querySelector(".bstack"), cart = document.querySelector('.cart-pill[data-go="cart"]');
    G.addToCart(keyOf(order), 1);
    done = true; preview = false;
    haptic("medium");
    const finish = () => { paint(); const c = document.querySelector('.cart-pill[data-go="cart"]'); if (c) c.classList.add("bump"); };
    if (!stack || !cart || !stack.animate) return finish();
    const a = stack.getBoundingClientRect(), b = cart.getBoundingClientRect();
    const fly = stack.cloneNode(true);
    fly.style.cssText = "position:fixed;left:" + a.left + "px;top:" + a.bottom + "px;bottom:auto;z-index:60;transform:scale(" + getComputedStyle(stack).getPropertyValue("--k") + ")";
    document.body.appendChild(fly);
    stack.style.visibility = "hidden";
    const k = parseFloat(getComputedStyle(stack).getPropertyValue("--k")) || 1;
    fly.animate([{ transform: "translate(0,0) scale(" + k + ")", opacity: 1 },
      { transform: "translate(" + (b.left + b.width / 2 - a.left) + "px," + (b.top + b.height / 2 - a.bottom) + "px) scale(.06)", opacity: .6 }],
      { duration: 650, easing: "cubic-bezier(.5,-.2,.7,1)" }).onfinish = () => { fly.remove(); finish(); };
  }

  document.addEventListener("click", (e) => {
    if (!ready() || G.view() !== "build") return;
    const el = e.target.closest("button");
    if (!el || el.disabled) return;
    const d = el.dataset;
    if (d.bpick) pick(d.bpick);
    else if (d.bminus) minus(d.bminus);
    else if (d.btab) { tab = d.btab; haptic("soft"); paint(); }
    else if (d.bundo) { if (undo.length) { const u = undo.pop(); order = u.order; capped = u.capped; preview = u.preview; haptic("soft"); paint(); } }
    else if (d.badd) addToCart();
    else if (d.bcap) { snapshot(); capped = true; dropTop = true; preview = true; paint(); }
    else if (d.bprev) { snapshot(); preview = true; haptic("soft"); paint(); }
    else if (d.bedit) { preview = false; haptic("soft"); paint(); }
    else if (d.bagain) { start(); haptic("light"); paint(true); }
  });

  window.GHBuild = { open, resolve, thumb, parse };
})();

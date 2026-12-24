"""Text, photos and buttons for every screen, in the GREEN HOUSE style. No Telegram calls here.

Each function returns a Screen(text, kb, photo). `photo` is a URL, a local file path, or "".

Callback data (max 64 bytes):
  home | menu | best | cat:<cat> | item:<item>:<variant>:<qty> | add:<item>:<variant>:<qty>
  cart | inc:<key> | dec:<key> | clear | checkout | up:add:<item> | up:no | ful:delivery | ful:pickup
  addr:last | pay:cash | pay:card | pay:demo | pay:tr:<n> | track | human | bot | noop | rate:<order>:<1-5>
  k:acc:<order>:<min> | k:rej:<order> | k:ready:<order> | k:out:<order> | k:done:<order>
  s:end:<chat_id>
"""
from __future__ import annotations

from html import escape
from typing import NamedTuple

from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Kb
from telegram import KeyboardButton, ReplyKeyboardMarkup, WebAppInfo

import db
from db import Order
from i18n import tr
from menu import Item, Menu

MAX_QTY = 20
LINK_LABELS = {"instagram": "📸 Instagram", "tiktok": "🎵 TikTok", "telegram": "📢 Channel"}


class Screen(NamedTuple):
    text: str
    kb: Kb | None = None
    photo: str = ""


def _brand(menu: Menu) -> str:
    r = menu.restaurant
    tag = f"\n<i>{escape(r.tagline)}</i>" if r.tagline else ""
    return f"<b>{escape(r.name)}</b>{tag}"


def _cart_button(menu: Menu, cart: dict[str, int]) -> list[Btn]:
    count = sum(q for _, _, q, _ in menu.cart_lines(cart))
    if not count:
        return []
    return [Btn(f"🛒 Cart ({count}) · {menu.money(menu.subtotal(cart))}", callback_data="cart")]


def _link_buttons(menu: Menu) -> list[Btn]:
    return [Btn(LINK_LABELS.get(k, k.title()), url=v) for k, v in menu.restaurant.links.items()]


def _price_label(menu: Menu, i: Item) -> str:
    if i.variants:
        return " / ".join(f"{v.id.upper()} {v.price // 100:,}" for v in i.variants)
    return menu.money(i.price)


# ---- customer ----------------------------------------------------------------
def welcome(menu: Menu, first_name: str = "", banner: str = "", app_url: str = "") -> Screen:
    r = menu.restaurant
    hello = f"Hi {escape(first_name)} 👋 " if first_name else ""
    facts = " · ".join(x for x in (f"📍 {escape(r.address)}" if r.address else "",
                                   f"🛵 {escape(r.delivery_note)}" if r.delivery_note else "") if x)
    if app_url.startswith("https://"):
        # the Mini App is where people order: everything leads there, ordering by chat stays as a fallback
        text = (f"{_brand(menu)}\n\n{hello}{escape(r.subtitle)}.\n{facts}\n\n"
                "Tap <b>🍔 Order now</b> to see the menu with photos and order in a few taps.")
        rows = [[Btn("🍔 Order now", web_app=WebAppInfo(app_url))],
                [Btn("📦 Track my order", web_app=WebAppInfo(app_url + "#track")),
                 Btn("💬 Talk to us", callback_data="human")],
                [Btn("Order here in the chat instead", callback_data="menu")]]
        links = _link_buttons(menu)
        if links:
            rows.append(links)
        return Screen(text, Kb(rows), banner)
    text = (f"{_brand(menu)}\n\n{hello}{escape(r.subtitle)}.\n{facts}\n\n"
            "What are you craving today?")
    rows = [[Btn("🍔 Order now", callback_data="menu")]]
    second = [Btn("📦 Track order", callback_data="track")]
    if menu.best_sellers:
        second.insert(0, Btn("⭐ Best sellers", callback_data="best"))
    rows.append(second)
    third = [Btn("💬 Talk to us", callback_data="human")]
    if r.website.startswith("https://"):
        third.insert(0, Btn("📖 Photo menu", web_app=WebAppInfo(r.website)))
    rows.append(third)
    links = _link_buttons(menu)
    if links:
        rows.append(links)
    return Screen(text, Kb(rows), banner)


def categories(menu: Menu, cart: dict[str, int], banner: str = "") -> Screen:
    text = (f"📋 <b>Menu</b> · {len(menu.categories)} categories\n"
            "Pick a category, or just type what you'd like 💬")
    buttons = [Btn(f"{c.emoji} {c.name} · {len(c.items)}", callback_data=f"cat:{c.id}") for c in menu.categories]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    if menu.best_sellers:
        rows.append([Btn("⭐ Best sellers & chef specials", callback_data="best")])
    rows.append(_cart_button(menu, cart) + [Btn("🏠 Home", callback_data="home")])
    return Screen(text, Kb(rows), banner)


def _item_rows(menu: Menu, items) -> list[list[Btn]]:
    rows = []
    for i in items:
        badge = f"{i.badge} " if i.badge else ""
        rows.append([Btn(f"{badge}{i.name} · {_price_label(menu, i)}", callback_data=f"item:{i.id}::1")])
    return rows


def category(menu: Menu, cat_id: str, cart: dict[str, int]) -> Screen:
    c = menu.category(cat_id)
    sizes = any(i.variants for i in c.items)
    legend = []
    if any(i.best_seller for i in c.items):
        legend.append("⭐ best seller")
    if any(i.chef_special for i in c.items):
        legend.append("👨‍🍳 chef special")
    if sizes:
        legend.append("M / L = medium / large")
    text = f"{c.emoji} <b>{escape(c.name)}</b> · {len(c.items)} selections"
    if legend:
        text += f"\n<i>{' · '.join(legend)}</i>"
    text += "\n\nTap a dish to see it 👇"
    rows = _item_rows(menu, c.items)
    rows.append([Btn("← Menu", callback_data="menu")] + _cart_button(menu, cart))
    return Screen(text, Kb(rows), c.photo)


def best_sellers(menu: Menu, cart: dict[str, int]) -> Screen:
    items = menu.best_sellers
    text = "⭐ <b>Best sellers & chef specials</b>\nOur guests' favourites 👇"
    rows = _item_rows(menu, items)
    rows.append([Btn("← Menu", callback_data="menu")] + _cart_button(menu, cart))
    photo = next((i.photo for i in items if i.photo), "")
    return Screen(text, Kb(rows), photo)


def item(menu: Menu, item_id: str, variant_id: str, qty: int) -> Screen:
    i = menu.item(item_id)
    qty = max(1, min(qty, MAX_QTY))
    badges = []
    if i.best_seller:
        badges.append("⭐ Best seller")
    if i.chef_special:
        badges.append("👨‍🍳 Chef special")
    head = f"<b>{escape(i.name)}</b>" + (f"\n{' · '.join(badges)}" if badges else "")
    desc = f"\n<i>{escape(i.desc)}</i>" if i.desc else ""
    rows: list[list[Btn]] = []
    if i.variants and not i.variant(variant_id):
        sizes = "\n".join(f"• {v.name} — {menu.money(v.price)}" for v in i.variants)
        text = f"{head}{desc}\n\n{sizes}\n\nWhich size?"
        rows.append([Btn(f"{v.name} · {menu.money(v.price)}", callback_data=f"item:{i.id}:{v.id}:1")
                     for v in i.variants])
    else:
        v = i.variant(variant_id) if i.variants else None
        unit = v.price if v else i.price
        size = f" · {v.name}" if v else ""
        text = f"{head}{desc}\n\n💰 {menu.money(unit)}{escape(size)}\n\nHow many?"
        rows.append([
            Btn("➖", callback_data=f"item:{i.id}:{variant_id}:{max(1, qty - 1)}"),
            Btn(str(qty), callback_data="noop"),
            Btn("➕", callback_data=f"item:{i.id}:{variant_id}:{min(MAX_QTY, qty + 1)}"),
        ])
        rows.append([Btn(f"🛒 Add to cart · {menu.money(unit * qty)}",
                         callback_data=f"add:{i.id}:{variant_id}:{qty}")])
    extra = menu.category("extra")
    back = [Btn("← Back", callback_data=f"cat:{i.category_id}")]
    if extra and i.category_id in ("burger", "pizza", "sandwiches", "breakfast"):
        back.append(Btn("➕ Extras", callback_data="cat:extra"))
    rows.append(back)
    return Screen(text, Kb(rows), i.photo)


def cart(menu: Menu, cart_: dict[str, int], notes: str = "") -> Screen:
    lines = menu.cart_lines(cart_)
    if not lines:
        return Screen("🛒 Your cart is empty.\nLet's fix that 😋", Kb([[Btn("🍔 Order now", callback_data="menu")]]))
    body = "\n".join(f"{q} × {escape(n)} — {menu.money(t)}" for _, n, q, t in lines)
    text = f"🛒 <b>Your cart</b>\n\n{body}\n\nSubtotal: <b>{menu.money(menu.subtotal(cart_))}</b>"
    if menu.restaurant.delivery_note:
        text += f"\n🛵 {escape(menu.restaurant.delivery_note)}"
    if notes:
        text += f"\n📝 {escape(notes)}"
    rows = []
    for key, name, qty, _ in lines[:8]:
        short = name if len(name) <= 22 else name[:21] + "…"
        ref = f":{key}" if len(key) <= 56 else f"#{list(cart_).index(key)}"   # button data holds 64 bytes
        rows.append([Btn("➖", callback_data=f"dec{ref}"), Btn(f"{qty} × {short}", callback_data="noop"),
                     Btn("➕", callback_data=f"inc{ref}")])
    rows.append([Btn("➕ Add more", callback_data="menu"), Btn("✅ Place order", callback_data="checkout")])
    rows.append([Btn("🗑 Clear cart", callback_data="clear")])
    return Screen(text, Kb(rows))


DRINK_EMOJI = {"juice": "🧃", "shake": "🥤", "beverage": "🥫"}


def upsell(menu: Menu, cart_: dict[str, int]) -> Screen:
    got = ", ".join(f"{q} × {escape(n)}" for _, n, q, _ in menu.cart_lines(cart_))
    offers = menu.upsell_offers()
    title = menu.restaurant.upsell_title or "Anything else?"
    text = (f"Got it: {got} 😋\n\n<b>{escape(title)}</b>\n"
            "<i>Tip: you can also type, e.g. “mango juice please, and no onions”.</i>")
    rows = [[Btn(f"{DRINK_EMOJI.get(i.category_id, '➕')} {i.name} · {menu.money(i.price)}",
                 callback_data=f"up:add:{i.id}")] for i in offers]
    rows.append([Btn("No thanks →", callback_data="up:no")])
    photo = next((i.photo for i in offers if i.photo), "")
    return Screen(text, Kb(rows), photo)


def fulfillment(menu: Menu, fee: int | None = None) -> Screen:
    """`fee`: the base delivery fee from the shop rules (None = the restaurant.json fee)."""
    fee = menu.restaurant.delivery_fee if fee is None else fee
    label = f"🛵 Delivery · +{menu.money(fee)}" if fee else "🛵 Delivery · Free"
    return Screen("How would you like it?", Kb([[Btn(label, callback_data="ful:delivery"),
                                                 Btn("🏃 Pickup", callback_data="ful:pickup")]]))


def ask_address(last_address: str = "", need_pin: bool = False) -> Screen:
    text = ("Where should we deliver? 🏠\n"
            "Type your address with a landmark (e.g. “Ferenj Arada, near …”), "
            + ("and share your location with 📎 → Location." if need_pin else
               "or share a location with 📎 → Location."))
    kb = None
    if last_address:
        short = last_address if len(last_address) <= 40 else last_address[:39] + "…"
        kb = Kb([[Btn(f"📍 Same as last time: {short}", callback_data="addr:last")]])
    return Screen(text, kb)


def ask_phone() -> tuple[str, ReplyKeyboardMarkup]:
    kb = ReplyKeyboardMarkup([[KeyboardButton("📱 Share my phone number", request_contact=True)]],
                             resize_keyboard=True, one_time_keyboard=True)
    return "📞 What number can the rider call? Tap the button below, or type it.", kb


def bill_lines(menu: Menu, lines, pack: list | None, delivery: bool, fee: int, discount: int, promo: str,
               total: int, km: float | None = None, lang: str = "en") -> str:
    """Everything the customer pays, line by line: the dishes, a box per pizza and foil per dish, delivery,
    any discount, the total."""
    rows = [f"{q} × {escape(n)} — {menu.money(t)}" for _, n, q, t in lines]
    for x in pack or []:
        icon = "📦" if x.get("kind") == "box" else "🧻"
        rows.append(f"{icon} {x['qty']} × {tr(lang, 'pack_' + x['kind'])} ({menu.money(x['unit'])}) — "
                    f"{menu.money(x['total'])}")
    if delivery:
        dist = f" ({km:g} km)" if km is not None else ""
        rows.append(f"🛵 {tr(lang, 'bill_delivery')}{dist} — {menu.money(fee) if fee else tr(lang, 'bill_free')}")
    if discount:
        label = "🎁 " + tr(lang, "bill_discount") if promo in ("", "LOYALTY") else f"🏷 {escape(promo)}"
        rows.append(f"{label} — −{menu.money(discount)}")
    rows.append(f"<b>{tr(lang, 'bill_total')} — {menu.money(total)}</b>")
    return "\n".join(rows)


def bill_text(menu: Menu, bill: dict, lang: str = "en") -> str:
    """A bill kept as data (bot.bill_of) as chat text."""
    lines = [("", str(x.get("name", "")), int(x.get("qty") or 0), int(x.get("total") or 0)) for x in bill.get("lines") or []]
    return bill_lines(menu, lines, bill.get("pack"), bool(bill.get("delivery")), int(bill.get("fee") or 0),
                      int(bill.get("discount") or 0), str(bill.get("promo") or ""), int(bill.get("total") or 0),
                      km=bill.get("km"), lang=lang)


def order_bill(menu: Menu, o: Order, lang: str = "en") -> str:
    """The bill of a placed order, from what was saved with it."""
    return bill_lines(menu, lines_of(menu, o), o.pack, o.is_delivery, o.delivery_fee, o.discount, o.promo,
                      o.total, lang=lang)


def order_lines(menu: Menu, cart_: dict[str, int], delivery: bool, quote: dict | None = None) -> str:
    fee = quote["fee"] if quote else menu.restaurant.delivery_fee
    total = quote["total"] if quote else menu.total(cart_, delivery)
    return bill_lines(menu, menu.cart_lines(cart_), (quote or {}).get("pack"), delivery, fee,
                      (quote or {}).get("discount", 0), (quote or {}).get("promo", ""), total,
                      km=(quote or {}).get("km"))


def summary(menu: Menu, cart_: dict[str, int], notes: str, fulfillment_: str, address: str, phone: str,
            card_available: bool, quote: dict | None = None) -> Screen:
    r = menu.restaurant
    delivery = fulfillment_ == "delivery"
    text = "🧾 <b>Order summary</b>\n\n" + order_lines(menu, cart_, delivery, quote)
    if notes:
        text += f"\n\n📝 {escape(notes)}"
    if delivery:
        text += f"\n🛵 Deliver to: {escape(address)}"
        if phone:
            text += f"\n📞 {escape(phone)}"
    else:
        text += f"\n🏃 Pickup at {escape(r.name)}, {escape(r.address)}"
    text += "\n\nHow would you like to pay?"
    rows = []
    if r.cash:
        rows.append([Btn("💵 Cash on delivery" if delivery else "💵 Cash at pickup", callback_data="pay:cash")])
    accounts = r.active_transfer_accounts
    if accounts:
        rows.append([Btn(f"📱 {a['name']}", callback_data=f"pay:tr:{n}") for n, a in enumerate(accounts)])
    if card_available:
        rows.append([Btn("💳 Card", callback_data="pay:card")])
    rows.append([Btn("✏️ Edit order", callback_data="cart")])
    return Screen(text, Kb(rows))


def transfer_instructions(menu: Menu, account: dict, total: int, lang: str = "en", bill: dict | None = None) -> Screen:
    holder = f"\n👤 {escape(account['holder'])}" if account.get("holder") else ""
    text = tr(lang, "transfer", name=escape(account["name"]), total=menu.money(total),
              account=escape(account["account"]), holder=holder)
    if bill:   # what the money is for, line by line, so the amount makes sense
        text += "\n\n" + tr(lang, "bill_h") + "\n" + bill_text(menu, bill, lang)
    return Screen(text, Kb([[Btn(tr(lang, "btn_other_pay"), callback_data="checkout")]]))


def demo_pay(menu: Menu, total: int) -> Screen:
    text = ("💳 Card payments aren't connected yet (no PAYMENT_PROVIDER_TOKEN), so this is a demo.\n"
            "Tap below to simulate a successful card payment.")
    return Screen(text, Kb([[Btn(f"💳 Pay {menu.money(total)} (demo)", callback_data="pay:demo")],
                            [Btn("← Back", callback_data="checkout")]]))


def confirmed(menu: Menu, o: Order, lang: str = "en") -> str:
    if o.payment.startswith("transfer"):
        head = tr(lang, "conf_transfer", code=o.code)
    elif o.paid:
        head = tr(lang, "conf_paid", code=o.code, total=menu.money(o.total))
    else:
        head = tr(lang, "conf_cash_delivery" if o.is_delivery else "conf_cash_pickup", code=o.code,
                  total=menu.money(o.total))
    if o.scheduled_for:
        head += tr(lang, "conf_for", when=when(o.scheduled_for))
    return head + "\n\n" + tr(lang, "bill_h") + "\n" + order_bill(menu, o, lang) + "\n" + tr(lang, "conf_sending")


def human_started(menu: Menu) -> Screen:
    call = f"\nOr call us: <b>{escape(menu.restaurant.phone)}</b> 📞" if menu.restaurant.phone else ""
    return Screen(f"Connecting you to the {escape(menu.restaurant.name)} team 👋\n"
                  f"Type your message here and someone will reply shortly.{call}",
                  Kb([[Btn("🤖 Back to the assistant", callback_data="bot")]]))


STATUS_STEPS = [
    (db.NEW, "Order received"),
    (db.ACCEPTED, "Cooking"),
    (db.READY, "Ready"),
    (db.OUT_FOR_DELIVERY, "On the way"),
    (db.DELIVERED, "Delivered"),
]


def tracking(menu: Menu, o: Order | None) -> Screen:
    kb = Kb([[Btn("🔄 Refresh", callback_data="track"), Btn("🏠 Home", callback_data="home")]])
    if o is None:
        return Screen("You don't have any orders yet. Hungry? 😋",
                      Kb([[Btn("🍔 Order now", callback_data="menu")]]))
    items = ", ".join(f"{q} × {escape(n)}" for _, n, q, _ in lines_of(menu, o))
    text = f"📦 <b>Order {o.code}</b>\n{items}\n\n"
    if o.status == db.REJECTED:
        phone = menu.restaurant.phone
        return Screen(text + f"❌ Sorry, this order couldn't be accepted. Please call us at {escape(phone)}.", kb)
    if o.status == db.CANCELLED:
        return Screen(text + "🚫 You cancelled this order.", kb)
    if o.scheduled_for and o.status in (db.NEW, db.ACCEPTED):
        text += f"🗓 For <b>{when(o.scheduled_for)}</b>\n"
    order_of = [s[0] for s in STATUS_STEPS]
    reached = order_of.index(o.status)
    for code, label in STATUS_STEPS:
        if code == db.OUT_FOR_DELIVERY and not o.is_delivery:
            continue
        idx = order_of.index(code)
        if code == db.DELIVERED and not o.is_delivery:
            label = "Picked up"
        if code == db.ACCEPTED and o.eta_min and idx <= reached:
            label += f" — ready in about {o.eta_min} min"
        if idx < reached or (idx == reached and code == db.DELIVERED):
            mark = "✅"
        elif idx == reached:
            mark = "🟢"
        else:
            mark = "⚪️"
        text += f"{mark} {label}\n"
    if o.drop_code and o.is_delivery and o.status in (db.NEW, db.ACCEPTED, db.READY, db.OUT_FOR_DELIVERY):
        text += f"\n🔐 Code for the rider: <b>{o.drop_code}</b>"
    if o.status == db.NEW:
        kb = Kb(kb.inline_keyboard + ((Btn("🚫 Cancel order", callback_data=f"cancel:{o.id}"),),))
    return Screen(text, kb)


def rating_request(menu: Menu, o: Order, lang: str = "en", app_url: str = "", dish: str = "") -> Screen:
    """"How was it?" with star buttons, and (with the app) a button to rate the rider and write a few words."""
    text = tr(lang, "rate_meal", name=escape(menu.restaurant.name), code=o.code, dish=escape(dish or o.code))
    rows = [[Btn(f"{n}⭐", callback_data=f"rate:{o.id}:{n}") for n in range(1, 6)]]
    if app_url.startswith("https://"):
        rows.append([Btn(tr(lang, "write_feedback"), web_app=WebAppInfo(app_url + "#rate"))])
    return Screen(text, Kb(rows))


def rating_thanks(menu: Menu, stars: int, lang: str = "en") -> Screen:
    if stars >= 4:
        rows = []
        if menu.restaurant.review_url:
            rows.append([Btn(tr(lang, "btn_review"), url=menu.restaurant.review_url)])
        links = _link_buttons(menu)
        if links:
            rows.append(links)
        return Screen(tr(lang, "rate_good", stars="⭐" * stars), Kb(rows) if rows else None)
    return Screen(tr(lang, "rate_bad", stars="⭐" * stars), Kb([[Btn(tr(lang, "btn_talk"), callback_data="human")]]))


TZ_HOURS = 3  # set from the config by bot.py


def when(ts: float) -> str:
    from rules import day_and_clock
    return day_and_clock(ts, TZ_HOURS)


def lines_of(menu: Menu, o: Order) -> list[tuple[str, str, int, int]]:
    """[(key, name, qty, line_total)] of an order: the snapshot taken when it was placed (so a dish hidden or
    repriced later still shows as ordered), or the live menu for orders from before snapshots."""
    items = getattr(o, "items", None)
    if isinstance(items, list) and items:
        out = []
        for ln in items:
            if isinstance(ln, dict) and ln.get("name"):
                try:
                    out.append((str(ln.get("key", "")), str(ln["name"]), int(ln.get("qty") or 0),
                                int(ln.get("total") or 0)))
                except (TypeError, ValueError):
                    continue
        if out:
            return out
    return menu.cart_lines(o.cart)


# ---- kitchen -------------------------------------------------------------------
STATUS_LABEL = {
    db.NEW: "🆕 NEW", db.ACCEPTED: "👨‍🍳 COOKING", db.READY: "🍔 READY",
    db.OUT_FOR_DELIVERY: "🛵 OUT FOR DELIVERY", db.DELIVERED: "✅ DONE", db.REJECTED: "❌ REJECTED",
    db.CANCELLED: "🚫 CANCELLED BY CUSTOMER",
}


def kitchen_card(menu: Menu, o: Order) -> Screen:
    if o.payment == "card_demo":
        pay = f"💳 PAID {menu.money(o.total)} (⚠️ DEMO payment, not real money)"
    elif o.payment.startswith("transfer"):
        method = o.payment.partition(":")[2] or "transfer"
        pay = (f"📱 {escape(method)} — {menu.money(o.total)} ✅ verified" if o.paid else
               f"📱 {escape(method)} — {menu.money(o.total)} · ⚠️ CHECK RECEIPT "
               + ("ON THE ORDER BOARD" if o.receipt_file == db.APP_RECEIPT else "BELOW") + " before accepting")
    elif o.payment == "chapa":
        pay = f"✅ PAID ONLINE (Chapa) {menu.money(o.total)}"
    elif o.paid:
        pay = f"💳 PAID {menu.money(o.total)}"
    else:
        pay = f"💵 CASH — collect {menu.money(o.total)}"
    items = "\n".join(f"<b>{q} × {escape(n)}</b>" for _, n, q, _ in lines_of(menu, o))
    if o.discount:
        pay += f" (after {menu.money(o.discount)} off{' · ' + escape(o.promo) if o.promo else ''})"
    text = f"🔔 <b>Order {o.code}</b> · {STATUS_LABEL[o.status]}\n{pay}\n\n{items}\n"
    if o.scheduled_for:
        text = f"🗓 <b>FOR {when(o.scheduled_for).upper()}</b>\n" + text
    if o.notes:
        text += f"\n🔴🔴 <b>{escape(o.notes.upper())}</b> 🔴🔴\n"
    text += (f"\n🛵 Delivery: {escape(o.address)}" if o.is_delivery else
             f"\n🍽 Dine-in · table {escape(o.table_no)}" if o.is_dinein else "\n🏃 Pickup")
    name = escape(o.customer_name or "Customer")
    text += f'\n👤 <a href="tg://user?id={o.user_id}">{name}</a>' if o.has_chat else f"\n👤 {name}"
    if o.source:
        from staff import source_line
        text += "\n" + source_line(o)
    if o.phone:
        text += f"  📞 {escape(o.phone)}"
    if o.rider_name and o.is_delivery:
        text += f"\n🛵 Rider: {escape(o.rider_name)}"
    if o.eta_min and o.status not in db.CLOSED_STATUSES:
        text += f"\n⏱ Promised: {o.eta_min} min"
    if o.rating:
        text += f"\n{'⭐' * o.rating} customer rating"
    return Screen(text, kitchen_buttons(menu, o))


def kitchen_buttons(menu: Menu, o: Order) -> Kb | None:
    if o.status == db.NEW and (not o.receipt_file or o.receipt_file == db.APP_RECEIPT) and not o.paid and o.payment.startswith("transfer"):
        return Kb([[Btn("❌ Reject", callback_data=f"k:rej:{o.id}")]])   # accepted on the board, with the receipt
    if o.status == db.NEW:
        return Kb([[Btn(f"✅ {m} min", callback_data=f"k:acc:{o.id}:{m}") for m in menu.restaurant.prep_times],
                   [Btn("❌ Reject", callback_data=f"k:rej:{o.id}")]])
    if o.status == db.ACCEPTED:
        return Kb([[Btn("🍔 Mark ready", callback_data=f"k:ready:{o.id}")]])
    if o.status == db.READY:
        if o.is_delivery:
            return Kb([[Btn("🛵 Out for delivery", callback_data=f"k:out:{o.id}")]])
        return Kb([[Btn("✅ Picked up", callback_data=f"k:done:{o.id}")]])
    if o.status == db.OUT_FOR_DELIVERY:
        return Kb([[Btn("✅ Delivered", callback_data=f"k:done:{o.id}")]])
    return None

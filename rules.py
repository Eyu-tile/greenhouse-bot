"""The shop's own rules, set by the owner in the staff app (no redeploy needed).

All of them are kept as JSON in the `settings` table:
  rules       delivery zone and fee by distance, opening hours, order limits, alarms, loyalty
  promos      promo codes
  menu_edits  price changes, hidden dishes and extra dishes on top of the website menu
  payments    cash on/off and the accounts customers transfer to (telebirr, banks, wallets)
  blocked     customers who may not order

Money is in cents, like everywhere else in the bot.
"""
from __future__ import annotations

import copy
import json
import math
import re
import secrets
import time
from dataclasses import replace

from menu import SIZE_NAMES, Category, Item, Menu, Variant, slug

DEFAULT_RULES = {
    # base_fee None = the delivery_fee from restaurant.json
    "delivery": {"max_km": 0, "base_fee": None, "per_km": 0, "free_km": 0},
    "hours": {"enabled": False, "open": "08:00", "close": "22:00", "closed_days": []},  # 0 = Monday
    # cash_online: customers ordering themselves may pay cash (off: telebirr / bank only; phone orders still can)
    "limits": {"verify_cash": True, "cash_online": False},
    # operator_min: an order the operator hasn't checked by then: a reminder to them (it stays theirs)
    "alarms": {"new_min": 3, "customer_min": 10, "norider_min": 3, "operator_min": 5},
    "loyalty": {"enabled": False, "every": 10, "reward": 10000},
    "schedule": {"enabled": True, "min_ahead": 30, "max_days": 2},
    # take-away packing, per item: a box for each pizza, foil for each other dish (drinks and extras get
    # nothing). Prices in cents, 0 = not charged. kinds: a category's own choice, over the default.
    "packaging": {"box": 0, "foil": 0, "kinds": {}},
}
PACK_KINDS = ("box", "foil", "none")
_NO_PACK_WORDS = ("shake", "juice", "beverage", "drink", "coffee", "tea", "soda", "water", "smoothie", "extra",
                  "topping", "sauce", "add-on", "addon")
_CAT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def merge_rules(raw: str) -> dict:
    """The saved rules on top of the defaults (unknown keys are dropped)."""
    rules = copy.deepcopy(DEFAULT_RULES)
    try:
        saved = json.loads(raw or "{}")
    except ValueError:
        saved = {}
    for group, values in (saved if isinstance(saved, dict) else {}).items():
        if group in rules and isinstance(values, dict):
            rules[group].update({k: v for k, v in values.items() if k in rules[group]})
    return rules


def clean_rules(new: dict, current: dict) -> dict:
    """Check rules sent from the staff app. Raises ValueError with a message for the owner."""
    if not isinstance(new, dict):
        raise ValueError("The rules must be a set of groups")
    for group, values in new.items():
        if values is not None and not isinstance(values, dict):
            raise ValueError(f"{group}: expected a group of settings")
    new = {g: v or {} for g, v in new.items()}
    out = copy.deepcopy(current)

    def num(group, key, lo, hi, as_int=True):
        if key not in new.get(group, {}):
            return
        v = new[group][key]
        if v in (None, "") and key == "base_fee":
            out[group][key] = None
            return
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{group} {key}: not a number")
        if math.isnan(v) or not lo <= v <= hi:
            raise ValueError(f"{group} {key} must be between {lo} and {hi}")
        out[group][key] = int(round(v)) if as_int else round(v, 2)

    num("delivery", "max_km", 0, 100, as_int=False)
    num("delivery", "base_fee", 0, 10_000_00)
    num("delivery", "per_km", 0, 10_000_00)
    num("delivery", "free_km", 0, 100, as_int=False)
    num("alarms", "new_min", 1, 60)
    num("alarms", "customer_min", 2, 120)
    num("alarms", "norider_min", 1, 60)
    num("alarms", "operator_min", 1, 60)
    num("loyalty", "every", 2, 100)
    num("loyalty", "reward", 0, 10_000_00)
    num("schedule", "min_ahead", 10, 24 * 60)
    num("schedule", "max_days", 1, 14)
    num("packaging", "box", 0, 1000_00)
    num("packaging", "foil", 0, 1000_00)
    if "kinds" in new.get("packaging", {}):
        kinds = new["packaging"]["kinds"]
        if not isinstance(kinds, dict) or len(kinds) > 60 or not all(
                isinstance(k, str) and _CAT_ID.match(k) and v in PACK_KINDS for k, v in kinds.items()):
            raise ValueError("Packing: each menu section is a box, foil or nothing")
        out["packaging"]["kinds"] = dict(kinds)
    for group, key in (("limits", "verify_cash"), ("limits", "cash_online"), ("hours", "enabled"), ("loyalty", "enabled"),
                       ("schedule", "enabled")):
        if key in new.get(group, {}):
            out[group][key] = bool(new[group][key])
    for key in ("open", "close"):
        if key in new.get("hours", {}):
            v = str(new["hours"][key]).strip()
            if not _TIME.match(v):
                raise ValueError("Opening hours look like 08:00 or 22:30")
            out["hours"][key] = f"{int(v.split(':')[0]):02d}:{v.split(':')[1]}"
    if "closed_days" in new.get("hours", {}):
        days = new["hours"]["closed_days"]
        if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
            raise ValueError("Closed days must be weekdays")
        out["hours"]["closed_days"] = sorted(set(days))
    return out


# ---- take-away packing ------------------------------------------------------------
def default_pack_kind(cat_id: str, name: str = "") -> str:
    """Pizza goes in a box, drinks and extras in nothing, every other dish in foil."""
    words = f"{cat_id} {name}".lower()
    if "pizza" in words:
        return "box"
    if any(w in words for w in _NO_PACK_WORDS):
        return "none"
    return "foil"


def pack_kind(pack: dict, cat_id: str, name: str = "") -> str:
    kinds = pack.get("kinds")
    kind = kinds.get(cat_id) if isinstance(kinds, dict) else None
    return kind if kind in PACK_KINDS else default_pack_kind(cat_id, name)


def packaging_lines(menu: Menu, cart: dict, pack: dict) -> list[dict]:
    """[{"kind": "box"|"foil", "qty", "unit", "total"}] for this cart: one box or foil per item, cents.
    Only what the owner charges for (a price above 0)."""
    qty = {"box": 0, "foil": 0}
    for key, n in cart.items():
        r = menu.resolve(key)
        if not r or n <= 0:
            continue
        cat = menu.category(r[2])
        kind = pack_kind(pack, r[2], cat.name if cat else "")
        if kind in qty:
            qty[kind] += n
    out = []
    for kind in ("box", "foil"):
        unit = int(pack.get(kind) or 0)
        if unit > 0 and qty[kind]:
            out.append({"kind": kind, "qty": qty[kind], "unit": unit, "total": unit * qty[kind]})
    return out


_TAKEAWAY = re.compile(r"take[\s-]?away|to[\s-]go|packag|pizza box", re.I)


def menu_pack_item(menu: Menu, kind: str) -> Item | None:
    """The menu's own take-away box or foil (e.g. "Takeaway Box"): one price for it, on the menu and on the bill."""
    word = re.compile(rf"\b{kind}\b", re.I)
    for c in menu.categories:
        for i in c.items:
            if not i.variants and i.price and word.search(i.name) and _TAKEAWAY.search(i.name):
                return i
    return None


def menu_packaging(menu: Menu, packaging: dict, sale: dict | None) -> tuple[dict, dict | None, dict]:
    """(the packing rules with the prices to charge, the prices before a discount or None, the dish each follows).
    A box or foil the menu sells follows the menu's price (with the discount the menu gives it); otherwise the
    owner's own price, with the discount if it covers packing."""
    out, was, linked = dict(packaging), {}, {}
    own = sale_packaging(packaging, sale)
    for kind in ("box", "foil"):
        item = menu_pack_item(menu, kind)
        if item:
            on = bool(packaging.get(kind))   # the owner's price only says whether it's charged at all
            linked[kind] = {"id": item.id, "name": item.name, "price": item.price, "on": on}
            out[kind] = item.price if on else 0
            if on and item.was and item.was > item.price:
                was[kind] = item.was
        else:
            out[kind] = own.get(kind, 0)
            if own.get(kind) != packaging.get(kind):
                was[kind] = packaging.get(kind)
    return out, ({**{k: out[k] for k in ("box", "foil")}, **was} if was else None), linked


def packaging_total(lines: list | None) -> int:
    return sum(int(x.get("total") or 0) for x in lines or [])


# ---- opening hours -------------------------------------------------------------
def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def local(ts: float, tz_hours: int) -> time.struct_time:
    return time.gmtime(ts + tz_hours * 3600)


def within_hours(hours: dict, ts: float, tz_hours: int) -> bool:
    """Is the shop open by its timetable at `ts`? Closing after midnight (18:00–02:00) works too."""
    if not hours.get("enabled"):
        return True
    t = local(ts, tz_hours)
    now = t.tm_hour * 60 + t.tm_min
    start, end = _minutes(hours["open"]), _minutes(hours["close"])
    closed = set(hours.get("closed_days") or [])
    if start == end:
        return t.tm_wday not in closed
    if start < end:
        return t.tm_wday not in closed and start <= now < end
    # past midnight: the evening belongs to today, the small hours to yesterday's opening
    if now >= start:
        return t.tm_wday not in closed
    return now < end and (t.tm_wday - 1) % 7 not in closed


def next_opening(hours: dict, ts: float, tz_hours: int) -> float | None:
    """When the timetable opens next (searching a week ahead in 5-minute steps)."""
    if not hours.get("enabled"):
        return None
    step = 300
    t = ts - ts % step + step
    for _ in range(7 * 24 * 12):
        if within_hours(hours, t, tz_hours):
            return t
        t += step
    return None


def clock(ts: float, tz_hours: int) -> str:
    t = local(ts, tz_hours)
    return f"{t.tm_hour:02d}:{t.tm_min:02d}"


def day_and_clock(ts: float, tz_hours: int, now: float | None = None) -> str:
    now = now or time.time()
    day = int((ts + tz_hours * 3600) // 86400) - int((now + tz_hours * 3600) // 86400)
    when = "today" if day == 0 else "tomorrow" if day == 1 else DAY_NAMES[local(ts, tz_hours).tm_wday]
    return f"{when} {clock(ts, tz_hours)}"


# ---- delivery fee by distance ------------------------------------------------------
def delivery_fee(delivery: dict, restaurant_fee: int, km: float | None, lang: str = "en") -> tuple[int, str]:
    """(fee in cents, error in `lang`) for a delivery `km` away (None = no map pin, so the base fee)."""
    base = restaurant_fee if delivery.get("base_fee") is None else int(delivery["base_fee"])
    if km is None:
        return base, ""
    max_km = float(delivery.get("max_km") or 0)
    if max_km and km > max_km:
        from i18n_extra import t
        return 0, t(lang, "too_far", max=max_km, km=km)
    extra_km = max(0.0, km - float(delivery.get("free_km") or 0))
    fee = base + int(math.ceil(extra_km)) * int(delivery.get("per_km") or 0)
    return int(round(fee / 100.0)) * 100, ""  # whole birr


# ---- promo codes ------------------------------------------------------------------
def clean_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())[:20]


def clean_promo(p: dict) -> dict:
    if not isinstance(p, dict):
        raise ValueError("Check the promo details.")
    kind = p.get("kind")
    if kind not in ("percent", "amount"):
        raise ValueError("Choose a percent or an amount off.")
    try:
        value = int(round(float(p.get("value"))))
        min_total = int(round(float(p.get("min_total") or 0)))
        max_uses = int(p.get("max_uses") or 0)
        until = float(p.get("until") or 0)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Check the numbers.")
    if kind == "percent" and not 1 <= value <= 100:
        raise ValueError("A percent off is between 1 and 100.")
    if kind == "amount" and value <= 0:
        raise ValueError("The amount off must be more than 0.")
    return {"kind": kind, "value": value, "min_total": max(0, min_total), "max_uses": max(0, max_uses),
            "once_per_customer": bool(p.get("once_per_customer", True)), "until": until,
            "active": bool(p.get("active", True))}


def promo_discount(promo: dict, subtotal: int, fee: int) -> int:
    if promo["kind"] == "percent":
        return int(round(subtotal * promo["value"] / 100 / 100.0)) * 100
    return min(promo["value"], subtotal + fee)


# ---- payment accounts --------------------------------------------------------------
MAX_ACCOUNTS = 8
_CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")


def account_kind(name: str) -> str:
    """Which payment screen a receipt for this account should look like: telebirr, CBE, Awash and Dashen screens
    are recognised by the receipt check; any other bank or wallet is 'other' and the cashier checks it by eye."""
    n = " ".join(str(name or "").lower().split())
    if "telebirr" in n or n in ("tele birr", "tele"):
        return "telebirr"
    if n in ("cbe", "commercial bank", "commercial bank of ethiopia", "cbe mobile") or (n.startswith("cbe ") and "birr" not in n):
        return "cbe"
    if "awash" in n:
        return "awash"
    if "dashen" in n:
        return "dashen"
    return "other"


def clean_accounts(raw) -> list[dict]:
    """The owner's list of accounts, checked. Orders remember the account by its name, so names are unique."""
    if not isinstance(raw, list):
        raise ValueError("Check the accounts.")
    if len(raw) > MAX_ACCOUNTS:
        raise ValueError(f"At most {MAX_ACCOUNTS} accounts.")
    out, seen = [], set()
    for a in raw:
        if not isinstance(a, dict):
            raise ValueError("Check the accounts.")
        name = " ".join(_CONTROL.sub("", str(a.get("name") or "")).split())[:30]
        number = " ".join(str(a.get("account") or "").split())
        holder = " ".join(_CONTROL.sub("", str(a.get("holder") or "")).split())[:60]
        if not name and not number:
            continue                                   # an empty row the owner added and left
        if len(name) < 2:
            raise ValueError("Each account needs a name, like telebirr or Awash Bank.")
        if name.lower() in seen:
            raise ValueError(f"Two accounts are called {name}: give each its own name.")
        if not re.fullmatch(r"\+?[0-9][0-9 \-]{2,30}", number) or not 4 <= sum(c.isdigit() for c in number) <= 24:
            raise ValueError(f"Check the account number for {name}: digits only (spaces and dashes are fine).")
        seen.add(name.lower())
        out.append({"name": name, "account": number, "holder": holder, "on": bool(a.get("on", True)),
                    "kind": account_kind(name)})
    return out


def clean_payments(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Check the payment settings.")
    accounts = clean_accounts(raw.get("accounts", []))
    cash = bool(raw.get("cash", True))
    if not cash and not any(a["on"] for a in accounts):
        raise ValueError("Customers need at least one way to pay: keep cash on, or show an account.")
    return {"cash": cash, "accounts": accounts}


def account_key(a: dict) -> tuple:
    """What makes two accounts the same for a customer paying into them: name, digits, holder."""
    return (a["name"].casefold(), re.sub(r"\D", "", a["account"]), (a.get("holder") or "").casefold())


def new_payees(old: dict, new: dict) -> list[dict]:
    """Accounts customers would be shown after this change that weren't saved before (with this exact
    name, number and holder). Only these can send money somewhere new: they need the owner's OK in Telegram.
    Hiding, removing and switching cash need none."""
    known = {account_key(a) for a in old.get("accounts", [])}
    return [a for a in new["accounts"] if a["on"] and account_key(a) not in known]


_NUMBER_LIKE = re.compile(r"(?<![\d])\+?\d[\d \-.]{6,}\d(?![\d])")
ACCOUNT_IN_TEXT = ("Phone and account numbers can only be given to customers by the owner (in Payment accounts): "
                   "take the number out.")


def has_account_number(text) -> bool:
    """True if the text holds a number a customer could pay into or call: 8 or more digits in a row
    (spaces, dashes and dots between them count too). Staff texts that reach customers may not carry one,
    so a stolen staff login can't tell customers to pay somewhere else."""
    if isinstance(text, dict):
        return any(has_account_number(v) for k, v in text.items() if k != "initData")
    if isinstance(text, (list, tuple)):
        return any(has_account_number(v) for v in text)
    if not isinstance(text, str) or len(text) > 2000:   # photos travel as long base64 strings
        return False
    return any(len(re.sub(r"\D", "", m.group())) >= 8 for m in _NUMBER_LIKE.finditer(text))


def hide_numbers(text: str) -> str:
    """The text with any phone or account number blanked out."""
    return _NUMBER_LIKE.sub(lambda m: "•••" if len(re.sub(r"\D", "", m.group())) >= 8 else m.group(), text)


def apply_payments(menu: Menu, payments: dict | None) -> Menu:
    """The menu with the owner's payment settings in place of restaurant.json's (the base is not changed)."""
    if not payments:
        return menu
    shown = [{"name": a["name"], "account": a["account"], "holder": a.get("holder", ""), "kind": a.get("kind", "other")}
             for a in payments["accounts"] if a.get("on")]
    out = copy.copy(menu)
    out.restaurant = replace(menu.restaurant, cash=bool(payments["cash"]), transfer_accounts=shown)
    return out


# ---- menu edits ------------------------------------------------------------------
# ---- a discount on the menu for some days: the prices themselves change, so every total uses them ----
SALE_MAX_DAYS = 92
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _day_start(day: str, tz_hours: float) -> float:
    import calendar
    return calendar.timegm(time.strptime(day, "%Y-%m-%d")) - tz_hours * 3600


def sale_window(sale: dict | None, tz_hours: float) -> tuple[float, float] | None:
    """(start, end) of a menu discount: from the first day's midnight to the night after the last day,
    in the shop's clock."""
    if not sale or not sale.get("on"):
        return None
    try:
        return _day_start(sale["from"], tz_hours), _day_start(sale["to"], tz_hours) + 86400
    except (KeyError, TypeError, ValueError):
        return None


def sale_live(sale: dict | None, now: float, tz_hours: float) -> bool:
    w = sale_window(sale, tz_hours)
    return bool(w) and w[0] <= now < w[1]


def clean_sale(d: dict, menu: Menu, tz_hours: float, now: float | None = None) -> dict:
    """The owner's menu discount, checked: what's off, on which dishes, from which day to which day."""
    now = time.time() if now is None else now
    kind = d.get("kind") if d.get("kind") in ("percent", "amount") else None
    if not kind:
        raise ValueError("Choose % off or birr off.")
    try:
        value = float(d.get("value"))
    except (TypeError, ValueError):
        raise ValueError("Write how much off.") from None
    if kind == "percent":
        if not 1 <= value <= 90:
            raise ValueError("A % discount is between 1 and 90.")
        value = int(round(value))
    else:
        if not 1 <= value <= 100000:
            raise ValueError("Write the birr off, e.g. 20.")
        value = int(round(value * 100))   # cents
    scope = d.get("scope") if d.get("scope") in ("all", "cats", "items") else "all"
    cats = [c for c in (d.get("cats") or []) if isinstance(c, str) and menu.category(c)][:50]
    items = [i for i in (d.get("items") or []) if isinstance(i, str) and menu.item(i)][:200]
    if scope == "cats" and not cats:
        raise ValueError("Choose at least one menu section.")
    if scope == "items" and not items:
        raise ValueError("Choose at least one dish.")
    start, end = d.get("from"), d.get("to")
    if not (isinstance(start, str) and _DATE.match(start) and isinstance(end, str) and _DATE.match(end)):
        raise ValueError("Choose the first and the last day.")
    try:
        a, b = _day_start(start, tz_hours), _day_start(end, tz_hours)
    except ValueError:
        raise ValueError("Those dates don't look right.") from None
    if b < a:
        raise ValueError("The last day is before the first day.")
    if (b - a) / 86400 + 1 > SALE_MAX_DAYS:
        raise ValueError(f"A discount runs {SALE_MAX_DAYS} days at most.")
    if b + 86400 <= now:
        raise ValueError("Those days are over already.")
    title = re.sub(r"\s+", " ", d.get("title") if isinstance(d.get("title"), str) else "").strip()[:40]
    return {"on": True, "kind": kind, "value": value, "scope": scope, "cats": cats if scope == "cats" else [],
            "items": items if scope == "items" else [], "from": start, "to": end, "title": title,
            # also off the take-away box / foil charge and the delivery fee (both on unless the owner unticks)
            "pack": d.get("pack") is not False, "fee": d.get("fee") is not False}


def sale_on_pack(sale: dict | None) -> bool:
    """The discount also takes its share off each box / foil (a discount saved before the choice existed: yes)."""
    return bool(sale) and sale.get("pack", True) is not False


def sale_on_fee(sale: dict | None) -> bool:
    return bool(sale) and sale.get("fee", True) is not False


def sale_packaging(packaging: dict, sale: dict | None) -> dict:
    """The box and foil prices with the discount, when it covers them."""
    if not sale_on_pack(sale):
        return packaging
    out = dict(packaging)
    for kind in ("box", "foil"):
        if out.get(kind):
            out[kind] = sale_price(sale, int(out[kind]))
    return out


def sale_price(sale: dict, price: int) -> int:
    """A price with the discount: whole birr, and never below 1 birr."""
    if sale["kind"] == "percent":
        new = round(price * (100 - sale["value"]) / 100 / 100) * 100
    else:
        new = price - sale["value"]
    return max(100, min(price, int(new)))


def apply_sale(menu: Menu, sale: dict) -> Menu:
    """The menu with a live discount: each dish it covers costs less, and remembers its old price."""
    def covered(i: Item) -> bool:
        return sale["scope"] == "all" or (sale["scope"] == "cats" and i.category_id in sale["cats"]) or \
            (sale["scope"] == "items" and i.id in sale["items"])
    cats = []
    for c in menu.categories:
        new_items = []
        for i in c.items:
            if covered(i):
                if i.variants:
                    i = replace(i, variants=tuple(replace(v, price=sale_price(sale, v.price), was=v.price)
                                                  for v in i.variants))
                elif i.price:
                    i = replace(i, price=sale_price(sale, i.price), was=i.price)
            new_items.append(i)
        cats.append(replace(c, items=tuple(new_items)))
    out = Menu(menu.restaurant, cats)
    out.builder = menu.builder
    return out


def apply_menu_edits(menu: Menu, edits: dict) -> Menu:
    """The website menu with the owner's price changes, hidden dishes and extra dishes."""
    items_edits = edits.get("items") or {}
    custom = edits.get("custom") or []
    if not items_edits and not custom:
        return menu
    cats = []
    for c in menu.categories:
        new_items = []
        for i in c.items:
            e = items_edits.get(i.id) or {}
            if e.get("hidden"):
                continue
            if e.get("photo"):   # the owner's own photo of it, taken on their phone
                i = replace(i, photo=str(e["photo"]))
            if e.get("price") and not i.variants:
                i = replace(i, price=int(e["price"]))
            elif e.get("prices") and i.variants:
                prices = e["prices"]
                i = replace(i, variants=tuple(replace(v, price=int(prices.get(v.id) or v.price)) for v in i.variants))
                if prices.get("s") and not i.variant("s"):   # a small size the website doesn't have
                    i = replace(i, variants=(Variant("s", SIZE_NAMES["s"], int(prices["s"])),) + i.variants)
            new_items.append(i)
        # a dish added here that the website now has too (same name, same section) shows once: the website's
        names = {i.name.strip().lower() for i in c.items}
        extra = [_custom_item(d, c.id) for d in custom if d.get("category") == c.id and not d.get("hidden")
                 and str(d.get("name") or "").strip().lower() not in names]
        new_items += [x for x in extra if x]
        if new_items:
            cats.append(replace(c, items=tuple(new_items)))
    known = {c.id for c in menu.categories}
    loose = [_custom_item(d, "specials") for d in custom if d.get("category") not in known and not d.get("hidden")]
    loose = [x for x in loose if x]
    if loose:
        cats.append(Category("specials", "Specials", "✨", loose[0].photo, tuple(loose)))
    return Menu(menu.restaurant, cats)


def _custom_item(d: dict, category_id: str) -> Item | None:
    try:
        price = int(d["price"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0 or not d.get("name"):
        return None
    return Item(id=str(d["id"]), name=str(d["name"])[:60], desc=str(d.get("desc") or "")[:200],
                category_id=category_id, price=price, photo=str(d.get("photo") or ""))


def new_custom_id(name: str, taken=()) -> str:
    """A fresh id for an extra dish; a random part keeps two dishes with the same name apart."""
    while True:
        new = f"x-{slug(name)[:24]}-{secrets.token_hex(3)}"
        if new not in taken:
            return new

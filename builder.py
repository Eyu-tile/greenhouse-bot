"""Build your own burger: the pieces customers stack, with the prices the owner or an admin sets.

A built burger is one cart line whose key lists its pieces: "build:brioche-beef*2-cheddar-lettuce".
The server prices it from the saved pieces (never from what the phone says), so it goes through quotes,
promo codes, payments, the kitchen board and receipts exactly like any dish.

Settings (the "builder" setting, JSON):
  {"on": bool, "base": cents,
   "groups": {"bun": {"min": 1, "max": 1}, "patty": {...}, "cheese": {...}, "topping": {...}, "sauce": {...}},
   "pieces": [{"id", "group", "name", "price" (cents), "look", "on"}]}
`look` picks the drawing the app stacks for the piece (see LOOKS).
"""
from __future__ import annotations

import re

GROUPS = ("bun", "patty", "cheese", "topping", "sauce")      # bottom to top, as the kitchen builds it
GROUP_LIMITS = {"bun": (1, 1), "patty": (0, 4), "cheese": (0, 4), "topping": (0, 10), "sauce": (0, 4)}
# the drawings the app has, per group
# the pictures a piece can use: one per file in webapp/build/ (buns have a -top and a -bottom picture)
LOOKS = {
    "bun": ("bun-sesame", "bun-brioche", "bun-wheat"),
    "patty": ("patty-beef", "patty-chicken", "patty-veg"),
    "cheese": ("cheese-yellow", "cheese-white"),
    "topping": ("lettuce", "tomato", "onion", "pickles", "egg", "avocado", "bacon", "jalapeno", "mushroom", "onion-rings"),
    "sauce": ("sauce-red", "sauce-yellow", "sauce-white", "sauce-brown", "sauce-hot"),
}
MAX_PIECES = 60
MAX_EACH = 3           # the same piece at most this many times (three patties, double cheese...)
MAX_KEY = 240
TITLE = "Your burger"
_ID = re.compile(r"[a-z0-9]{1,12}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")


def _p(pid, group, name, birr, look):
    return {"id": pid, "group": group, "name": name, "price": birr * 100, "look": look, "on": True}


# A starting set with suggested prices: the owner checks them before switching the builder on.
DEFAULT = {
    "on": False, "base": 0,
    "groups": {"bun": {"min": 1, "max": 1}, "patty": {"min": 1, "max": 3}, "cheese": {"min": 0, "max": 3},
               "topping": {"min": 0, "max": 6}, "sauce": {"min": 0, "max": 3}},
    "pieces": [
        _p("sesame", "bun", "Sesame bun", 40, "bun-sesame"),
        _p("brioche", "bun", "Brioche bun", 60, "bun-brioche"),
        _p("wheat", "bun", "Whole wheat bun", 50, "bun-wheat"),
        _p("beef", "patty", "Beef patty", 320, "patty-beef"),
        _p("chicken", "patty", "Crispy chicken", 260, "patty-chicken"),
        _p("veggie", "patty", "Veggie patty", 200, "patty-veg"),
        _p("cheddar", "cheese", "Cheddar", 60, "cheese-yellow"),
        _p("swiss", "cheese", "Swiss", 70, "cheese-white"),
        _p("lettuce", "topping", "Lettuce", 15, "lettuce"),
        _p("tomato", "topping", "Tomato", 20, "tomato"),
        _p("onion", "topping", "Red onion", 15, "onion"),
        _p("pickles", "topping", "Pickles", 25, "pickles"),
        _p("egg", "topping", "Fried egg", 40, "egg"),
        _p("avocado", "topping", "Avocado", 50, "avocado"),
        _p("bacon", "topping", "Beef bacon", 90, "bacon"),
        _p("jalapeno", "topping", "Jalapeño", 25, "jalapeno"),
        _p("mushroom", "topping", "Mushrooms", 45, "mushroom"),
        _p("rings", "topping", "Onion rings", 50, "onion-rings"),
        _p("ketchup", "sauce", "Ketchup", 10, "sauce-red"),
        _p("mustard", "sauce", "Mustard", 10, "sauce-yellow"),
        _p("mayo", "sauce", "Garlic mayo", 15, "sauce-white"),
        _p("bbq", "sauce", "BBQ sauce", 20, "sauce-brown"),
        _p("hot", "sauce", "Hot sauce", 15, "sauce-hot"),
    ],
}


def _money(raw) -> int:
    """Birr as typed (12, "12.50") to cents; ValueError if it isn't a price."""
    if isinstance(raw, bool):
        raise ValueError
    try:
        cents = round(float(str(raw).strip() or "x") * 100)
    except ValueError:
        raise ValueError from None
    if not 0 <= cents <= 1_000_000:
        raise ValueError
    return cents


def clean(raw) -> dict:
    """Check the builder settings from the staff app. Prices arrive in cents (`price`) or birr (`birr`)."""
    if not isinstance(raw, dict):
        raise ValueError("Check the burger builder settings.")
    groups = {}
    for g in GROUPS:
        lo_cap, hi_cap = GROUP_LIMITS[g]
        got = (raw.get("groups") or {}).get(g) or DEFAULT["groups"][g]
        try:
            lo, hi = int(got.get("min", 0)), int(got.get("max", hi_cap))
        except (TypeError, ValueError, AttributeError):
            raise ValueError(f"Check the limits for {g}.") from None
        lo, hi = max(lo_cap, min(lo, hi_cap)), max(1, min(hi, hi_cap))
        if g == "bun":
            lo = hi = 1
        if lo > hi:
            raise ValueError(f"The least {g} pieces can't be more than the most.")
        groups[g] = {"min": lo, "max": hi}
    pieces_raw = raw.get("pieces")
    if not isinstance(pieces_raw, list) or len(pieces_raw) > MAX_PIECES:
        raise ValueError(f"Up to {MAX_PIECES} pieces.")
    pieces, ids, names = [], set(), set()
    for p in pieces_raw:
        if not isinstance(p, dict):
            raise ValueError("Check the pieces.")
        group = p.get("group")
        if group not in GROUPS:
            raise ValueError("Each piece needs a group: bun, patty, cheese, topping or sauce.")
        name = " ".join(_CONTROL.sub("", str(p.get("name") or "")).split())[:30]
        if len(name) < 2:
            raise ValueError("Each piece needs a name.")
        if name.casefold() in names:
            raise ValueError(f"Two pieces are called {name}: give each its own name.")
        names.add(name.casefold())
        try:
            price = _money(p["birr"]) if "birr" in p else _money(int(p.get("price", 0)) / 100)
        except (ValueError, TypeError):
            raise ValueError(f"Check the price of {name}.") from None
        look = p.get("look") if p.get("look") in LOOKS[group] else LOOKS[group][0]
        pid = str(p.get("id") or "")
        if not _ID.fullmatch(pid) or pid in ids:
            pid = _new_id(name, ids)
        ids.add(pid)
        pieces.append({"id": pid, "group": group, "name": name, "price": price, "look": look, "on": bool(p.get("on", True))})
    try:
        base = _money(raw["base_birr"]) if "base_birr" in raw else _money(int(raw.get("base", 0)) / 100)
    except (ValueError, TypeError):
        raise ValueError("Check the base price.") from None
    out = {"on": bool(raw.get("on")), "base": base, "groups": groups, "pieces": pieces}
    if out["on"]:
        for g in GROUPS:
            if groups[g]["min"] and not any(p["on"] and p["group"] == g for p in pieces):
                raise ValueError(f"Customers must pick a {g}, but no {g} is available: add one, or switch the builder off.")
    return out


def _new_id(name: str, taken: set) -> str:
    stem = re.sub(r"[^a-z0-9]", "", name.lower())[:8] or "p"
    pid, n = stem, 2
    while pid in taken:
        pid, n = f"{stem[:9]}{n}", n + 1
    return pid


def load(raw_json_value) -> dict:
    """The saved settings, or the starting set (switched off)."""
    if isinstance(raw_json_value, dict) and raw_json_value.get("pieces") is not None:
        try:
            return clean(raw_json_value)
        except ValueError:
            pass
    return clean(DEFAULT)


def public(b: dict | None) -> dict | None:
    """What the customer app needs: the pieces on offer, their prices and drawings."""
    if not b or not b.get("on"):
        return None
    return {"base": b["base"], "groups": [{"id": g, **b["groups"][g]} for g in GROUPS], "max_each": MAX_EACH,
            "pieces": [{k: p[k] for k in ("id", "group", "name", "price", "look")} for p in b["pieces"] if p["on"]]}


def parse(b: dict | None, key: str) -> list[tuple[dict, int]] | None:
    """[(piece, count)] from the plate up, for a "build:" key, or None if it isn't a burger we can make now.

    The key lists the pieces in the order the customer stacked them: the bun first (it's the bottom and the top),
    then each piece on top of the last. A piece can come back higher up (beef, cheese, beef); the same piece twice
    in a row is written once with a count (beef*2), so each burger has one key and the same burger adds up."""
    if not b or not b.get("on") or not key.startswith("build:") or len(key) > MAX_KEY:
        return None
    by_id = {p["id"]: p for p in b["pieces"] if p["on"]}
    parts: list[tuple[dict, int]] = []
    total: dict[str, int] = {}
    for tok in key[6:].split("-"):
        pid, _, n = tok.partition("*")
        if pid not in by_id or (n and not (n.isdigit() and 2 <= int(n) <= MAX_EACH)):
            return None
        if parts and parts[-1][0]["id"] == pid:   # beef-beef is written beef*2
            return None
        parts.append((by_id[pid], int(n) if n else 1))
        total[pid] = total.get(pid, 0) + parts[-1][1]
        if total[pid] > MAX_EACH:
            return None
    if not parts or parts[0][0]["group"] != "bun":   # the bun is at the bottom
        return None
    in_group = {g: 0 for g in GROUPS}
    for p, n in parts:
        in_group[p["group"]] += n
    for g in GROUPS:
        if not b["groups"][g]["min"] <= in_group[g] <= b["groups"][g]["max"]:
            return None
    return parts


def key_for(parts: list[tuple[dict, int]]) -> str:
    """The key for a burger stacked this way (the same piece twice in a row is counted, not repeated)."""
    merged: list[list] = []
    for p, n in parts:
        if merged and merged[-1][0]["id"] == p["id"]:
            merged[-1][1] += n
        else:
            merged.append([p, n])
    return "build:" + "-".join(p["id"] + (f"*{n}" if n > 1 else "") for p, n in merged)


def describe(parts: list[tuple[dict, int]], title: str = TITLE) -> str:
    """What the kitchen reads: the pieces from the bottom bun up, in the order the customer stacked them."""
    return title + " (bottom → top): " + ", ".join(p["name"] + (f" ×{n}" if n > 1 else "") for p, n in parts)


def price(b: dict, parts: list[tuple[dict, int]]) -> int:
    return b["base"] + sum(p["price"] * n for p, n in parts)

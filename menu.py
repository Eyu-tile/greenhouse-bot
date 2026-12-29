"""Menu, prices and cart math.

The menu comes from the GREEN HOUSE website's own API (the same data the owner edits under
"Owner access"), so the bot always shows what the website shows. Restaurant settings
(phones, upsell, payment accounts...) live in restaurant.json.

Prices are kept in cents (int) so totals never drift. A cart is {line_key: qty}, where a
line key is "item_id" or "item_id:m" / "item_id:l" for items with two sizes.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SIZE_NAMES = {"s": "Small", "m": "Medium", "l": "Large"}


def to_cents(amount: float) -> int:
    return int(round(float(amount) * 100))


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    price: int  # cents
    was: int | None = None   # the price before a menu discount, while one is on


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    desc: str
    category_id: str
    price: int | None  # cents; None when the item has sizes
    photo: str = ""
    variants: tuple[Variant, ...] = ()
    best_seller: bool = False
    chef_special: bool = False
    was: int | None = None   # the price before a menu discount, while one is on (cents)

    def variant(self, variant_id: str) -> Variant | None:
        return next((v for v in self.variants if v.id == variant_id), None)

    @property
    def from_price(self) -> int:
        return self.price if self.price is not None else min(v.price for v in self.variants)

    @property
    def badge(self) -> str:
        return ("⭐" if self.best_seller else "") + ("👨‍🍳" if self.chef_special else "")


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    emoji: str
    photo: str
    items: tuple[Item, ...]


@dataclass
class Restaurant:
    name: str
    tagline: str = ""
    subtitle: str = ""
    currency: str = "ETB"
    order_prefix: str = "ORD"
    address: str = ""
    hours: str = ""
    phones: list[str] = field(default_factory=list)
    delivery_fee: int = 0
    delivery_note: str = ""
    prep_times: list[int] = field(default_factory=lambda: [15, 25, 40])
    menu_api: str = ""
    menu_refresh_minutes: int = 10
    website: str = ""
    links: dict[str, str] = field(default_factory=dict)
    review_url: str = ""
    upsell_title: str = ""
    upsell_trigger_categories: list[str] = field(default_factory=list)
    upsell_skip_categories: list[str] = field(default_factory=list)
    upsell_offer_items: list[str] = field(default_factory=list)
    cash: bool = True
    transfer_accounts: list[dict] = field(default_factory=list)
    category_emoji: dict[str, str] = field(default_factory=dict)

    @property
    def phone(self) -> str:
        return self.phones[0] if self.phones else ""

    @property
    def active_transfer_accounts(self) -> list[dict]:
        return [a for a in self.transfer_accounts if a.get("account")]


@dataclass
class Menu:
    restaurant: Restaurant
    categories: list[Category]
    _items: dict[str, Item] = field(default_factory=dict)
    builder: dict | None = None      # build-your-own burger pieces and prices (builder.py), when switched on

    def __post_init__(self) -> None:
        self._items = {i.id: i for c in self.categories for i in c.items}

    # ---- lookups -------------------------------------------------------
    def category(self, cat_id: str) -> Category | None:
        return next((c for c in self.categories if c.id == cat_id), None)

    def item(self, item_id: str) -> Item | None:
        return self._items.get(item_id)

    @property
    def items(self) -> list[Item]:
        return list(self._items.values())

    @property
    def best_sellers(self) -> list[Item]:
        return [i for i in self.items if i.best_seller or i.chef_special]

    def money(self, cents: int) -> str:
        cur = self.restaurant.currency
        amount = f"{cents // 100:,}" if cents % 100 == 0 else f"{cents / 100:,.2f}"
        return f"{cur} {amount}"

    # ---- cart lines ----------------------------------------------------
    @staticmethod
    def line_key(item_id: str, variant_id: str | None = None) -> str:
        return f"{item_id}:{variant_id}" if variant_id else item_id

    def resolve(self, key: str) -> tuple[str, int, str] | None:
        """(display name, unit price cents, category id) for a cart line key, or None if invalid."""
        if key.startswith("build:"):
            import builder
            parts = builder.parse(self.builder, key)
            if not parts:
                return None
            return (builder.describe(parts), builder.price(self.builder, parts),
                    "burger" if self.category("burger") else "build")
        item_id, _, variant_id = key.partition(":")
        item = self.item(item_id)
        if not item:
            return None
        if item.variants:
            v = item.variant(variant_id)
            return (f"{item.name} ({v.name})", v.price, item.category_id) if v else None
        if variant_id:
            return None
        return (item.name, item.price, item.category_id)

    def is_valid_key(self, key: str) -> bool:
        return self.resolve(key) is not None

    def cart_lines(self, cart: dict[str, int]) -> list[tuple[str, str, int, int]]:
        """[(key, name, qty, line_total_cents)] for valid, positive lines."""
        out = []
        for key, qty in cart.items():
            r = self.resolve(key)
            if r and qty > 0:
                out.append((key, r[0], qty, r[1] * qty))
        return out

    def snapshot(self, cart: dict[str, int]) -> list[dict]:
        """The order's lines as they are now (name with size, prices in cents), saved with the order so a
        later menu change doesn't change what was ordered."""
        out = []
        for key, name, qty, total in self.cart_lines(cart):
            out.append({"key": key, "name": name, "qty": qty, "unit": total // qty, "total": total})
        return out

    def subtotal(self, cart: dict[str, int]) -> int:
        return sum(line[3] for line in self.cart_lines(cart))

    def total(self, cart: dict[str, int], delivery: bool) -> int:
        return self.subtotal(cart) + (self.restaurant.delivery_fee if delivery else 0)

    def cart_categories(self, cart: dict[str, int]) -> set[str]:
        cats = set()
        for key, qty in cart.items():
            r = self.resolve(key)
            if r and qty > 0:
                cats.add(r[2])
        return cats

    # ---- upsell --------------------------------------------------------
    def upsell_offers(self) -> list[Item]:
        return [i for i in (self.item(x) for x in self.restaurant.upsell_offer_items) if i and not i.variants]

    def should_offer_upsell(self, cart: dict[str, int]) -> bool:
        r = self.restaurant
        if not self.upsell_offers():
            return False
        cats = self.cart_categories(cart)
        trigger = {slug(c) for c in r.upsell_trigger_categories}
        skip = {slug(c) for c in r.upsell_skip_categories}
        return bool(cats & trigger) and not (cats & skip)

    # ---- text helpers --------------------------------------------------
    def cart_text(self, cart: dict[str, int]) -> str:
        lines = [f"{qty} × {name} — {self.money(total)}" for _, name, qty, total in self.cart_lines(cart)]
        return "\n".join(lines) if lines else "Your cart is empty."

    def catalog_for_ai(self) -> str:
        """Compact menu listing the AI uses to map words to item ids."""
        rows = []
        for c in self.categories:
            rows.append(f"## {c.name}")
            for i in c.items:
                tags = (" [best seller]" if i.best_seller else "") + (" [chef special]" if i.chef_special else "")
                if i.variants:
                    sizes = ", ".join(f"{v.name} [variant id: {v.id}] {self.money(v.price)}" for v in i.variants)
                    rows.append(f"- {i.name} [item id: {i.id}]{tags} — {i.desc} Sizes: {sizes}")
                else:
                    rows.append(f"- {i.name} [item id: {i.id}]{tags} — {i.desc} {self.money(i.price)}")
        offers = ", ".join(f"{i.name} [item id: {i.id}]" for i in self.upsell_offers())
        if offers:
            rows.append(f"## Drinks we suggest with food: {offers}")
        return "\n".join(rows)


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------
def load_restaurant(path: str | Path) -> Restaurant:
    r = json.loads(Path(path).read_text(encoding="utf-8"))
    up = r.get("upsell", {})
    pay = r.get("payments", {})
    return Restaurant(
        name=r["name"],
        tagline=r.get("tagline", ""),
        subtitle=r.get("subtitle", ""),
        currency=r.get("currency", "ETB"),
        order_prefix=r.get("order_prefix", "ORD"),
        address=r.get("address", ""),
        hours=r.get("hours", ""),
        phones=list(r.get("phones", [])),
        delivery_fee=to_cents(r.get("delivery_fee", 0)),
        delivery_note=r.get("delivery_note", ""),
        prep_times=list(r.get("prep_times", [15, 25, 40])),
        menu_api=r.get("menu_api", ""),
        menu_refresh_minutes=int(r.get("menu_refresh_minutes", 10)),
        website=r.get("website", ""),
        links={k: v for k, v in r.get("links", {}).items() if v},
        review_url=r.get("review_url", ""),
        upsell_title=up.get("title", ""),
        upsell_trigger_categories=list(up.get("trigger_categories", [])),
        upsell_skip_categories=list(up.get("skip_if_cart_has_categories", [])),
        upsell_offer_items=list(up.get("offer_items", [])),
        cash=bool(pay.get("cash", True)),
        transfer_accounts=list(pay.get("transfer_accounts", [])),
        category_emoji=dict(r.get("category_emoji", {})),
    )


def build_menu(restaurant: Restaurant, data: dict) -> Menu:
    """Build a Menu from the website API's JSON: {"categories": [...], "products": [...]}."""
    cats_raw = sorted((c for c in data.get("categories", []) if c.get("published", True)),
                      key=lambda c: c.get("displayOrder", 0))
    products = [p for p in data.get("products", []) if p.get("published", True)]
    categories = []
    for c in cats_raw:
        cid = slug(c["name"])
        items = []
        for p in sorted((p for p in products if p.get("category") == c["name"]),
                        key=lambda p: (p.get("displayOrder", 0), p.get("name", ""))):
            prices = p.get("price")
            prices = prices if isinstance(prices, list) else [prices]
            prices = [x for x in prices if isinstance(x, (int, float)) and x > 0]
            if not prices:
                continue
            variants = ()
            if len(prices) >= 2:   # two prices: medium and large; three: small, medium and large
                ids = ("s", "m", "l") if len(prices) >= 3 else ("m", "l")
                variants = tuple(Variant(vid, SIZE_NAMES[vid], to_cents(pr)) for vid, pr in zip(ids, prices))
            items.append(Item(
                id=str(p["id"]),
                name=p["name"].strip(),
                desc=(p.get("description") or p.get("ingredients") or "").strip(),
                category_id=cid,
                price=None if variants else to_cents(prices[0]),
                photo=p.get("photo") or "",
                variants=variants,
                best_seller=bool(p.get("bestSeller")),
                chef_special=bool(p.get("chefSpecial")),
            ))
        if not items:
            continue
        cover = c.get("photo") or next((i.photo for i in items if i.best_seller and i.photo), "") \
            or next((i.photo for i in items if i.photo), "")
        emoji = restaurant.category_emoji.get(c["name"], "🍽")
        categories.append(Category(cid, c["name"], emoji, cover, tuple(items)))
    return Menu(restaurant, categories)


def load_menu_file(restaurant: Restaurant, path: str | Path) -> Menu:
    """The saved menu; an empty menu (with a warning) if the file is missing or broken."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return build_menu(restaurant, data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log.warning("Menu file %s can't be used (%s); starting with an empty menu", path, e)
        return Menu(restaurant, [])

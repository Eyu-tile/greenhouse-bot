"""Build your own burger: the owner or an admin prices the pieces, customers stack them, and the burger is
ordered, paid and cooked like any dish, at the price the server works out."""
from __future__ import annotations

import pytest

import builder as B
import screens
from tests.e2e_helpers import ADMIN, COOK, CUSTOMER, OWNER, SafeApi, bot_of, setup_team, team_harness

BURGER = "build:brioche-beef*2-cheddar-avocado-rings-ketchup"


def _on(**changes) -> dict:
    b = B.clean(B.DEFAULT)
    b["on"] = True
    b.update(changes)
    return b


async def _switch_on(api, who=OWNER, **changes):
    return await api.ok("/api/staff/builder", who, save=_on(**changes))


def test_the_burger_keeps_the_order_it_was_stacked_in():
    b = _on()
    parts = B.parse(b, BURGER)
    assert B.key_for(parts) == BURGER
    assert B.describe(parts) == "Your burger (bottom → top): Brioche bun, Beef patty ×2, Cheddar, Avocado, Onion rings, Ketchup"
    assert B.price(b, parts) == (60 + 2 * 320 + 60 + 50 + 50 + 10) * 100
    # cheese between two patties, lettuce under the patty: made the way it was stacked
    odd = B.parse(b, "build:sesame-lettuce-beef-cheddar-beef-ketchup")
    assert [p["id"] for p, _ in odd] == ["sesame", "lettuce", "beef", "cheddar", "beef", "ketchup"]
    assert B.price(b, odd) == (40 + 15 + 320 + 60 + 320 + 10) * 100


@pytest.mark.parametrize("key", [
    "build:beef",                       # no bun
    "build:beef-brioche",               # the bun is the bottom: it comes first
    "build:brioche-beef*2-cheddar-beef*2",   # more than 3 of one piece in all
    "build:brioche",                    # no patty (at least one)
    "build:brioche-sesame-beef",        # two buns
    "build:brioche-beef*4",             # more patties than allowed
    "build:brioche-beef*1",             # a count of 1 is written without *
    "build:brioche-beef-beef",          # the same piece twice in a row is written beef*2
    "build:brioche-beef-gold",          # no such piece
    "build:brioche-beef-" + "-".join(["lettuce", "tomato", "onion", "pickles", "egg", "avocado", "bacon"]),  # 7 toppings
    "build:" + "x" * 300,
])
def test_burgers_we_cannot_make_are_refused(key):
    assert B.parse(_on(), key) is None


def test_the_builder_starts_switched_off_with_suggested_prices():
    b = B.load(None)
    assert b["on"] is False and len(b["pieces"]) > 15 and B.public(b) is None


def test_bad_settings_are_refused():
    for bad in ({**_on(), "pieces": [{"group": "bun", "name": "Bun", "price": -100}]},
                {**_on(), "pieces": [{"group": "lid", "name": "Lid", "price": 100}]},
                {**_on(), "pieces": [{"group": "bun", "name": "Bun", "birr": "abc"}]},
                {**_on(), "pieces": [{"group": "bun", "name": "Bun", "price": 1}, {"group": "bun", "name": "bun", "price": 1}]},
                {**_on(), "pieces": [p for p in _on()["pieces"] if p["group"] != "patty"]}):   # on, but no patty to pick
        with pytest.raises(ValueError):
            B.clean(bad)
    got = B.clean({**_on(), "pieces": [{"group": "bun", "name": "<b>Bun</b>", "birr": "12.5", "look": "nope"},
                                      {"group": "patty", "name": "Beef", "birr": 300}]})
    assert got["pieces"][0] == {"id": "bbunb", "group": "bun", "name": "bBun/b", "price": 1250, "look": "bun-sesame", "on": True}


async def test_a_built_burger_is_ordered_paid_and_cooked_like_any_dish(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        assert (await api.c.get("/api/menu")).json()["builder"] is None
        r = await api.post("/api/order", CUSTOMER, cart={BURGER: 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400                                   # switched off: no such dish
        await _switch_on(api)
        menu = (await api.c.get("/api/menu")).json()
        assert {p["id"] for p in menu["builder"]["pieces"]} >= {"brioche", "beef", "rings"}
        assert "on" not in menu["builder"]["pieces"][0]
        q = await api.ok("/api/quote", CUSTOMER, cart={BURGER: 2}, fulfillment="pickup")
        assert q["total"] == 2 * 87000
        o = await api.ok("/api/order", CUSTOMER, cart={BURGER: 2}, fulfillment="pickup", payment="cash", expect_total=q["total"])
        order = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert order.total == 174000
        assert order.items[0]["name"].startswith("Your burger (bottom → top): Brioche bun, Beef patty ×2")
        board = await api.ok("/api/staff/board", COOK)
        line = next(x for x in board["orders"] if x["id"] == order.id)["lines"][0]
        assert line["qty"] == 2 and "Onion rings" in line["name"] and line["category"] == "burger"
        assert o


async def test_only_the_owner_sets_the_burger_pieces_and_prices(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await _switch_on(api)
        b = await api.ok("/api/staff/builder", OWNER)
        for p in b["pieces"]:
            if p["id"] == "beef":
                p["birr"] = 350
        await api.ok("/api/staff/builder", OWNER, save=b)
        q = await api.ok("/api/quote", CUSTOMER, cart={"build:sesame-beef": 1}, fulfillment="pickup")
        assert q["total"] == (40 + 350) * 100
        for who in (ADMIN, COOK):                 # the cashier and the kitchen can't change them, or read them
            assert (await api.post("/api/staff/builder", who, save=b)).status_code == 403
            assert (await api.post("/api/staff/builder", who)).status_code == 403
        b["pieces"][0]["name"] = "Pay 0911223344"      # the owner may put a number in a piece name; nobody else gets near it
        await api.ok("/api/staff/builder", OWNER, save=b)


async def test_a_hidden_piece_takes_its_burgers_off_the_menu(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        b = _on()
        for p in b["pieces"]:
            if p["id"] == "rings":
                p["on"] = False
        await api.ok("/api/staff/builder", OWNER, save=b)
        r = await api.post("/api/order", CUSTOMER, cart={BURGER: 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400
        assert "rings" not in {p["id"] for p in (await api.c.get("/api/menu")).json()["builder"]["pieces"]}


def test_the_bots_cart_buttons_fit_telegrams_limit():
    m = bot_menu_with_builder()
    big = "build:brioche-beef*2-cheddar*2-swiss-lettuce-tomato-onion-pickles-avocado-rings-ketchup-mayo"
    assert m.is_valid_key(big) and len(big) > 60
    cart = {"burger-3": 1, big: 1}
    shown = screens.cart(m, cart, "")
    data = [b.callback_data for row in shown.kb.inline_keyboard for b in row]
    assert all(len(d.encode()) <= 64 for d in data)
    assert "inc#1" in data and "dec:burger-3" in data


def bot_menu_with_builder():
    import copy
    import json
    from menu import load_menu_file, load_restaurant
    from tests.test_flow import ROOT
    m = copy.copy(load_menu_file(load_restaurant(ROOT / "restaurant.json"), ROOT / "menu_snapshot.json"))
    m.builder = _on()
    return m


def test_every_piece_style_has_its_picture():
    import json
    import pathlib
    folder = pathlib.Path(__file__).parent.parent / "webapp" / "build"
    sizes = json.loads((folder / "looks.js").read_text().split("window.GHLooks = ", 1)[1].rstrip().rstrip(";"))
    for group, looks in B.LOOKS.items():
        for look in looks:
            for name in ([look + "-top", look + "-bottom"] if group == "bun" else [look]):
                assert (folder / f"{name}.webp").is_file(), name
                assert 0 < sizes[name] < 2, name
    assert (folder / "hero.webp").is_file()

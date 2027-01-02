"""A discount on the menu for some days: struck old prices in the menu, new prices in every total."""
from __future__ import annotations

import time

import pytest

import rules as R
from tests.e2e_helpers import ADMIN, CUSTOMER, OWNER, SafeApi, bot_of, setup_team, team_harness


def day(plus: int, tz: float = 3) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + tz * 3600 + plus * 86400))


async def test_a_discount_lowers_the_menu_and_every_total_while_it_runs(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        burger = bot.menu.item("burger-3")
        full = burger.price
        menu = (await api.c.get("/api/menu")).json()
        assert menu["sale"] is None and next(i for i in menu["items"] if i["id"] == "burger-3")["was"] is None

        # only the owner sets it; the cashier may look
        r = await api.post("/api/staff/sale", ADMIN, sale={"kind": "percent", "value": 20, "scope": "all", "from": day(0), "to": day(2)})
        assert r.status_code == 403
        got = await api.ok("/api/staff/sale", OWNER, sale={"kind": "percent", "value": 20, "scope": "cats",
                                                           "cats": [burger.category_id], "from": day(0), "to": day(2)})
        assert got["sale"]["live"] and got["sale"]["value"] == 20
        assert (await api.ok("/api/staff/sale", ADMIN))["sale"]["live"]

        menu = (await api.c.get("/api/menu")).json()
        item = next(i for i in menu["items"] if i["id"] == "burger-3")
        new = R.sale_price({"kind": "percent", "value": 20}, full)
        assert item["was"] == full and item["price"] == new < full
        assert menu["sale"]["live"] and menu["sale"]["scope"] == "cats"
        other = next(i for i in menu["items"] if i["category"] != burger.category_id and i["price"])
        assert other["was"] is None                                     # another section: full price

        q = await api.ok("/api/quote", CUSTOMER, cart={"burger-3": 2}, fulfillment="pickup")
        assert q["subtotal"] == 2 * new
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 2}, fulfillment="pickup", payment="cash", expect_total=q["total"])
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o.subtotal == 2 * new and o.items[0]["unit"] == new

        # ended: back to the full price
        assert (await api.ok("/api/staff/sale", OWNER, off=True))["sale"] is None
        assert next(i for i in (await api.c.get("/api/menu")).json()["items"] if i["id"] == "burger-3")["price"] == full


async def test_a_discount_for_later_days_waits_and_bad_ones_are_refused(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        full = bot_of(h).menu.item("burger-3").price
        got = await api.ok("/api/staff/sale", OWNER, sale={"kind": "amount", "value": 30, "scope": "items",
                                                           "items": ["burger-3"], "from": day(3), "to": day(5)})
        assert got["sale"] and not got["sale"]["live"]
        menu = (await api.c.get("/api/menu")).json()
        assert menu["sale"] is None                                     # customers don't see it before it starts
        assert next(i for i in menu["items"] if i["id"] == "burger-3")["price"] == full
        for bad in ({"kind": "percent", "value": 95, "from": day(0), "to": day(1)},
                    {"kind": "percent", "value": 10, "from": day(2), "to": day(1)},
                    {"kind": "percent", "value": 10, "from": day(-5), "to": day(-3)},
                    {"kind": "percent", "value": 10, "from": "soon", "to": day(1)},
                    {"kind": "percent", "value": 10, "scope": "items", "items": ["nope"], "from": day(0), "to": day(1)},
                    {"kind": "percent", "value": 10, "from": day(0), "to": day(200)}):
            r = await api.post("/api/staff/sale", OWNER, sale=bad)
            assert r.status_code == 400, bad


def test_sale_prices_and_days():
    assert R.sale_price({"kind": "percent", "value": 20}, 25000) == 20000
    assert R.sale_price({"kind": "percent", "value": 15}, 25000) == 21200          # whole birr
    assert R.sale_price({"kind": "amount", "value": 5000}, 3000) == 100            # never free
    s = {"on": True, "from": "2027-01-03", "to": "2027-01-04"}
    start, end = R.sale_window(s, 3)
    assert end - start == 2 * 86400
    assert R.sale_live(s, start, 3) and not R.sale_live(s, end, 3) and not R.sale_live(s, start - 1, 3)
    with pytest.raises(ValueError):
        R.clean_sale({"kind": "percent", "value": 0, "from": "2027-01-03", "to": "2027-01-04"}, None, 3)


async def test_a_pop_up_can_show_on_chosen_days(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        base = {"on": True, "theme": "hot", "title": "Holiday week", "text": "", "action": "menu"}
        got = await api.ok("/api/staff/announcement", OWNER, save={**base, "from": day(2), "to": day(4)})
        assert got["announcement"]["starts"] and got["live"] is None    # not yet
        assert (await api.c.get("/api/menu")).json()["announcement"] is None
        got = await api.ok("/api/staff/announcement", OWNER, save={**base, "from": day(0), "to": day(1)})
        assert got["live"]["title"] == "Holiday week"
        r = await api.post("/api/staff/announcement", OWNER, save={**base, "from": day(3), "to": day(1)})
        assert r.status_code == 400


async def test_the_discount_covers_box_foil_and_delivery_unless_the_owner_unticks_them(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": 10000, "foil": 5000},
                                                       "delivery": {"base_fee": 5000}})
        cart = {"pizza-0:l": 1, "burger-0": 1}
        before = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery")
        assert before["fee"] == 5000 and before["fee_was"] is None
        await api.ok("/api/staff/sale", OWNER, sale={"kind": "percent", "value": 10, "scope": "all", "from": day(0), "to": day(2)})
        q = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery")
        assert q["fee"] == 4500 and q["fee_was"] == 5000
        # the box follows the menu's "Takeaway Box" (75, with 10% off: 68); foil has no dish: 50 less 10%
        assert {x["kind"]: x["unit"] for x in q["pack"]} == {"box": 6800, "foil": 4500}
        assert q["total"] == q["subtotal"] + 4500 + 6800 + 4500
        menu = (await api.c.get("/api/menu")).json()
        assert menu["delivery"]["base_fee"] == 4500 and menu["delivery"]["was"] == 5000
        assert menu["packaging"]["box"] == 6800 and menu["packaging"]["was"] == {"box": 7500, "foil": 5000}
        # the owner can leave them out
        await api.ok("/api/staff/sale", OWNER, sale={"kind": "percent", "value": 10, "scope": "all", "from": day(0), "to": day(2),
                                                     "pack": False, "fee": False})
        q = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery")
        # (the box still costs what the menu shows for its "Takeaway Box", which the menu discount covers)
        assert q["fee"] == 5000 and {x["kind"]: x["unit"] for x in q["pack"]} == {"box": 6800, "foil": 5000}
        menu = (await api.c.get("/api/menu")).json()
        assert menu["delivery"]["was"] is None and menu["packaging"]["was"] == {"box": 7500, "foil": 5000}
        # a discount saved before these choices existed covers them
        assert R.sale_on_pack({"kind": "percent", "value": 5}) and R.sale_on_fee({"kind": "percent", "value": 5})

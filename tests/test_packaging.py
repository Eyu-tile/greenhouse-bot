"""Take-away packing: a pizza box for each pizza, foil for each other dish, none for drinks and extras.
The owner sets the prices (0 = not charged) and which menu section takes which; the customer sees every line
of it on the bill."""
from __future__ import annotations

import pytest

import rules as R
from menu import load_menu_file, load_restaurant
from tests.e2e_helpers import ADMIN, COOK, CUSTOMER, OWNER, bot_of, setup_team, team_harness
from tests.test_staff import Api

# the test menu sells a "Takeaway Box" at ETB 75: a box on the bill costs what the menu says (foil has no dish here)
BOX, FOIL = 7500, 500      # ETB 75 a box, ETB 5 a foil (cents)
CART = {"pizza-0:l": 2, "burger-0": 1, "juice-0": 1, "extra-0:m": 1}


def _menu():
    return load_menu_file(load_restaurant("restaurant.json"), "menu_snapshot.json")


def test_each_section_has_a_sensible_default():
    assert R.default_pack_kind("pizza", "Pizza") == "box"
    for cat in ("burger", "sandwiches", "breakfast", "snacks"):
        assert R.default_pack_kind(cat, cat.title()) == "foil", cat
    for cat in ("shake", "juice", "beverage", "extra"):
        assert R.default_pack_kind(cat, cat.title()) == "none", cat


def test_one_box_or_foil_per_item_and_nothing_when_unpriced():
    m = _menu()
    pack = {"box": BOX, "foil": FOIL, "kinds": {}}
    lines = R.packaging_lines(m, CART, pack)
    assert lines == [{"kind": "box", "qty": 2, "unit": BOX, "total": 2 * BOX},
                     {"kind": "foil", "qty": 1, "unit": FOIL, "total": FOIL}]
    assert R.packaging_total(lines) == 2 * BOX + FOIL
    # nothing is charged until the owner sets a price
    assert R.packaging_lines(m, CART, {"box": 0, "foil": 0, "kinds": {}}) == []
    # the owner's own choice for a section wins over the default
    lines = R.packaging_lines(m, CART, {"box": BOX, "foil": FOIL, "kinds": {"burger": "none", "juice": "foil"}})
    assert lines == [{"kind": "box", "qty": 2, "unit": BOX, "total": 2 * BOX},
                     {"kind": "foil", "qty": 1, "unit": FOIL, "total": FOIL}]   # the juice now, not the burger


def test_the_owner_s_packing_rules_are_checked():
    cur = R.merge_rules("")
    out = R.clean_rules({"packaging": {"box": 1500, "foil": 500, "kinds": {"pizza": "box", "snacks": "none"}}}, cur)
    assert out["packaging"] == {"box": 1500, "foil": 500, "kinds": {"pizza": "box", "snacks": "none"}}
    for bad in ({"box": -1}, {"foil": "lots"}, {"kinds": {"pizza": "bag"}}, {"kinds": ["pizza"]},
                {"kinds": {"<b>": "box"}}):
        with pytest.raises(ValueError):
            R.clean_rules({"packaging": bad}, cur)


async def test_the_bill_shows_every_box_and_foil_and_the_total_adds_up(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        # only the owner sets the prices
        assert (await api.post("/api/staff/rules", ADMIN, rules={"packaging": {"box": BOX}})).status_code == 403
        res = await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": BOX, "foil": FOIL}})
        sections = {c["id"]: c["kind"] for c in res["sections"]}
        assert sections["pizza"] == "box" and sections["burger"] == "foil" and sections["juice"] == "none"
        # the customer app knows the prices and what each section takes, so its total is right at once
        menu = (await api.c.get("/api/menu")).json()
        assert menu["packaging"]["box"] == BOX and menu["packaging"]["kinds"]["pizza"] == "box"

        b = bot_of(h)
        q = await api.ok("/api/quote", CUSTOMER, cart=CART, fulfillment="pickup")
        assert q["pack"] == [{"kind": "box", "qty": 2, "unit": BOX, "total": 2 * BOX},
                             {"kind": "foil", "qty": 1, "unit": FOIL, "total": FOIL}]
        assert q["packaging"] == 2 * BOX + FOIL
        assert q["total"] == q["subtotal"] + q["fee"] + q["packaging"] - q["discount"]

        await api.ok("/api/order", CUSTOMER, cart=CART, fulfillment="pickup", payment="cash", phone="0917000111")
        o = b.store.latest_order(CUSTOMER["id"])
        assert o.packaging == 2 * BOX + FOIL and o.total == o.subtotal + o.packaging
        # the customer's chat gets the whole bill
        bill = h.all_text(CUSTOMER["id"])
        assert "Your bill" in bill and "2 × Pizza box (ETB 75) — ETB 150" in bill and "1 × Foil (ETB 5) — ETB 5" in bill
        assert f"Total — {b.menu.money(o.total)}" in bill
        # their tracking screen lists it too
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert mine["pack"] == o.pack and mine["total"] == o.total
        # the cashier sees it on the board; the kitchen never sees money
        board = await api.ok("/api/staff/board", ADMIN)
        card = next(x for x in board["orders"] if x["id"] == o.id)
        assert card["pack"] == o.pack and card["total"] == o.total
        kitchen = await api.ok("/api/staff/board", COOK)
        assert all("pack" not in x and "total" not in x for x in kitchen["orders"])
        # and the sales sheet has its own column
        csv_text = b.csv_bytes(1).decode("utf-8-sig")
        assert "packaging" in csv_text.splitlines()[0] and ",155.0," in csv_text


async def test_no_price_set_means_no_packing_lines(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        q = await api.ok("/api/quote", CUSTOMER, cart=CART, fulfillment="pickup")
        assert q["pack"] == [] and q["packaging"] == 0 and q["total"] == q["subtotal"]


async def test_the_receipt_step_shows_the_whole_bill(tmp_path):
    """Paying by transfer: the screen that takes the receipt lists the boxes, foil and delivery too, and
    still does after the app is closed and opened again."""
    async with team_harness(tmp_path, transfer=True, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": BOX, "foil": FOIL}})
        res = await api.ok("/api/order", CUSTOMER, cart=CART, fulfillment="delivery", payment="tr:0",
                           address="Hermata, blue gate", phone="0917000111")
        assert res["next"] == "receipt"
        bill = res["bill"]
        assert bill["pack"] == [{"kind": "box", "qty": 2, "unit": BOX, "total": 2 * BOX},
                                {"kind": "foil", "qty": 1, "unit": FOIL, "total": FOIL}]
        assert bill["delivery"] is True and "fee" in bill
        assert bill["total"] == res["total"] == bill["subtotal"] + bill["fee"] + 2 * BOX + FOIL - bill["discount"]
        assert [x["qty"] for x in bill["lines"]] == [2, 1, 1, 1]
        # opened again later: the same bill comes back with the account to pay
        me = await api.ok("/api/me", CUSTOMER)
        assert me["awaiting_receipt"]["bill"] == bill and me["awaiting_receipt"]["total"] == res["total"]


async def test_the_chat_transfer_message_has_the_whole_bill(tmp_path):
    import screens
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": BOX, "foil": FOIL}})
        b = bot_of(h)
        s = b.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        s.cart, s.fulfillment = dict(CART), "pickup"
        q = b.session_quote(s)
        account = {"name": "telebirr", "account": "0917000000"}
        text = screens.transfer_instructions(b.menu, account, q["total"], "en", b.bill_of(s, q)).text
        assert "Your bill" in text and "2 × Pizza box (ETB 75) — ETB 150" in text and "1 × Foil (ETB 5) — ETB 5" in text
        assert f"Total — {b.menu.money(q['total'])}" in text


async def test_a_placed_order_comes_back_with_its_saved_bill(tmp_path):
    """The screen after ordering shows the server's own bill, so it always matches what is charged."""
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": BOX, "foil": FOIL}})
        res = await api.ok("/api/order", CUSTOMER, cart={"breakfast-0": 1}, fulfillment="pickup", payment="cash",
                           phone="0917000111")
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert res["bill"] == {"lines": [{"name": o.items[0]["name"], "qty": 1, "total": o.subtotal}],
                               "subtotal": o.subtotal, "pack": [{"kind": "foil", "qty": 1, "unit": FOIL, "total": FOIL}],
                               "delivery": False, "fee": 0, "discount": 0, "promo": "", "total": o.total}
        # and the app learns its version, to reload itself after an update
        menu = (await api.c.get("/api/menu")).json()
        assert len(menu["app_v"]) == 10


async def test_the_customer_sees_the_riders_number_once_one_takes_the_order(tmp_path):
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        await setup_team(h, api)
        b = bot_of(h)
        await api.ok("/api/order", CUSTOMER, cart={"burger-0": 1}, fulfillment="delivery", payment="cash",
                     address="Hermata, blue gate", phone="0917000111")
        o = b.store.latest_order(CUSTOMER["id"])
        rider = next(m for m in b.store.list_staff() if m["role"] == "rider")
        b.store.set_staff_phone(rider["user_id"], "+251911223344")
        before = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert not before.get("rider_phone")          # no rider yet: nothing to show
        b.store.update_order_if(o.id, (o.status,), status="accepted", rider_id=rider["user_id"], rider_name="Abel")
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert mine["rider_name"] == "Abel" and mine["rider_phone"] == "+251911223344"


async def test_a_box_the_menu_sells_costs_the_menu_price_on_the_bill(tmp_path):
    """One box, one price: the "Takeaway Box" dish and the box added for each pizza cost the same, discount too."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        menu_box = bot_of(h).menu.item("extra-7")
        assert menu_box.name == "Takeaway Box" and menu_box.price == 7500
        res = await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": 10000, "foil": 500}})
        assert res["pack_linked"]["box"] == {"id": "extra-7", "name": "Takeaway Box", "price": 7500, "on": True}
        q = await api.ok("/api/quote", CUSTOMER, cart={"pizza-0:l": 1}, fulfillment="pickup")
        assert q["pack"] == [{"kind": "box", "qty": 1, "unit": 7500, "total": 7500}]    # not the 100 typed in Shop
        # the owner changes the dish's price in Menu: the bill follows
        await api.ok("/api/staff/menu-edit", OWNER, item="extra-7", price=80)
        q = await api.ok("/api/quote", CUSTOMER, cart={"pizza-0:l": 1}, fulfillment="pickup")
        assert q["pack"][0]["unit"] == 8000
        assert (await api.c.get("/api/menu")).json()["packaging"]["box"] == 8000
        # switched off: no box charged at all
        await api.ok("/api/staff/rules", OWNER, rules={"packaging": {"box": 0}})
        assert (await api.ok("/api/quote", CUSTOMER, cart={"pizza-0:l": 1}, fulfillment="pickup"))["pack"] == []

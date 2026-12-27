"""Maps: the customer's pin, riders' live location (Telegram or the app) and the customer's live map."""
from __future__ import annotations

import time

from staff import distance_km, pin_from_address, ride_minutes
from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, OWNER, RIDER, Api, place_delivery, setup_team, team_harness

HOME = (7.6781, 36.8344)
SHOP = (7.6669, 36.8361)


def test_geo_helpers():
    assert pin_from_address("near the mosque · 📍 https://maps.google.com/?q=7.678100,36.834400") == HOME
    assert pin_from_address("Merkato, blue gate") is None
    km = distance_km(SHOP, HOME)
    assert 1.1 < km < 1.4 and 4 <= ride_minutes(km) <= 7


async def edit_live_location(h, user, message_id, lat, lon):
    n = next(h.ids)
    await h._process({"update_id": n, "edited_message": {
        "message_id": message_id, "date": int(time.time()), "edit_date": int(time.time()),
        "chat": h._chat(user["id"]), "from": user,
        "location": {"latitude": lat, "longitude": lon, "live_period": 3600, "heading": 90}}})


async def test_live_rider_on_the_customers_map(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/menu", OWNER, shop_location=list(SHOP))
        # the customer pins their door on the map (and adds a landmark)
        await place_delivery(api, lat=HOME[0], lon=HOME[1], address="green gate")
        bot = h.app.bot_data["restaurant_bot"]
        o = bot.store.latest_order(CUSTOMER["id"])
        assert (o.lat, o.lon) == HOME and "green gate" in o.address
        me = await api.ok("/api/me", CUSTOMER)
        assert me["address"] == "green gate" and me["pin"] == {"lat": HOME[0], "lon": HOME[1]}
        board = await api.ok("/api/staff/board", ADMIN)
        assert board["orders"][0]["km_from_shop"] == 1.3 and board["shop"]["lat"] == SHOP[0]

        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        # the rider's phone reports from the app; nothing is shown to the customer before pickup
        await api.ok("/api/staff/location", RIDER, lat=SHOP[0], lon=SHOP[1], accuracy=12)
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert "rider_pos" not in mine and mine["lat"] == HOME[0]

        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")   # the cashier sends it out
        assert "who takes it" in h.all_text(RIDER["id"])                   # every rider on duty hears of it
        await api.ok("/api/staff/action", RIDER, id=o.id, action="take")   # and one picks it up
        assert "Share My Live Location" in h.last(RIDER["id"]).text  # the bot asks for a live location
        # the rider shares a live location in the chat; Telegram then keeps editing it as they ride
        n, msg = h._msg(RIDER["id"], RIDER, location={"latitude": SHOP[0], "longitude": SHOP[1], "live_period": 3600})
        await h._process({"update_id": n, "message": msg})
        assert "follow you on the map" in h.last(RIDER["id"]).text
        await edit_live_location(h, RIDER, n, 7.6740, 36.8350)
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert mine["rider_pos"]["lat"] == 7.674 and mine["rider_pos"]["heading"] == 90
        assert 0.4 < mine["trip"]["km"] < 0.6 and mine["trip"]["min"] >= 1
        assert mine["shop"] == {"lat": SHOP[0], "lon": SHOP[1]}
        # the admin's map sees the rider too; the rider sees how far the customer is
        riders = (await api.ok("/api/staff/board", ADMIN))["riders"]
        assert next(r for r in riders if r["id"] == RIDER["id"])["pos"]["lat"] == 7.674
        board = await api.ok("/api/staff/board", RIDER)
        assert board["orders"][0]["km_from_me"] == 0.5
        # the rider's screen knows the Telegram live location is on, and until when
        assert time.time() + 3500 < board["live_until"] <= time.time() + 3700
        # they stop sharing: Telegram edits the message once more, without live_period
        n2 = next(h.ids)
        await h._process({"update_id": n2, "edited_message": {
            "message_id": n, "date": int(time.time()), "edit_date": int(time.time()), "chat": h._chat(RIDER["id"]),
            "from": RIDER, "location": {"latitude": 7.6740, "longitude": 36.8350}}})
        assert (await api.ok("/api/staff/board", RIDER))["live_until"] is None

        # once delivered, the customer no longer sees where the rider is
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert "rider_pos" not in mine


async def test_location_shared_in_the_chat_pins_the_order(tmp_path):
    async with team_harness(tmp_path) as h:
        await h.say("/menu")
        await h.press("Burger")
        await h.press("Special Cheese Burger")
        await h.press("Add to cart")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Delivery")
        await h.send(location={"latitude": HOME[0], "longitude": HOME[1]})
        await h.send(contact={"phone_number": "251917000111", "first_name": "Abel", "user_id": CUSTOMER["id"]})
        await h.press("Cash")
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        assert (o.lat, o.lon) == HOME


async def test_pin_survives_a_transfer_payment(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="delivery", phone="0917000111",
                     lat=HOME[0], lon=HOME[1], payment="tr:0")
        await h.send(photo=[{"file_id": "r", "file_unique_id": "u", "width": 10, "height": 10}])
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        assert (o.lat, o.lon) == HOME
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="delivery", phone="0917000111",
                           payment="cash")
        assert r.status_code == 400 and "pin it on the map" in r.json()["error"]
        assert (await api.post("/api/staff/location", CUSTOMER, lat=1, lon=2)).status_code == 403

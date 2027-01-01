"""Running the shop: rider sign-up, duty, alarms, anti-fake-order rules, delivery rules, cash,
reports, customer extras, promo codes, loyalty, scheduled orders, menu edits, Chapa, languages."""
from __future__ import annotations

import time

import pytest

import db
import rules as R
from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness
from tests.test_maps import HOME, SHOP
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, RIDER2, Api, place_delivery, setup_team, team_harness
from webapp import sign_init_data

APPLICANT = {"id": 6001, "is_bot": False, "first_name": "Kaleb", "last_name": "M.", "username": "kaleb"}
TOKEN = "123:TEST"


def bot_of(h):
    return h.app.bot_data["restaurant_bot"]


async def contact(h, user, phone, owner_id=None):
    await h.send(user=user, contact={"phone_number": phone, "first_name": user["first_name"],
                                     "user_id": owner_id or user["id"]})


# ---- rider sign-up ------------------------------------------------------------------
async def test_rider_signs_up_and_an_admin_approves(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await h.say("/start rider", user=APPLICANT)
        assert "Share my phone number" in str(h.last(APPLICANT["id"]).markup)
        await contact(h, APPLICANT, "251911000999", owner_id=CUSTOMER["id"])  # someone else's number
        assert "someone else's number" in h.last(APPLICANT["id"]).text
        await contact(h, APPLICANT, "251911000999")
        await h.press("Motorbike", user=APPLICANT)
        await h.say("3-a12345", user=APPLICANT)
        assert "photo of yourself" in h.last(APPLICANT["id"]).text
        await h.press("Skip", user=APPLICANT)
        assert "+251911000999" in h.last(APPLICANT["id"]).text and "3-A12345" in h.last(APPLICANT["id"]).text
        await h.press("Send application", user=APPLICANT)
        assert "Application sent" in h.last(APPLICANT["id"]).text
        # the owner gets a card with approve / reject (the cashier doesn't); the app lists it too
        assert "New rider application" in h.last(OWNER["id"]).text
        assert "New rider application" not in h.all_text(ADMIN["id"])
        apps = (await api.ok("/api/staff/applications", OWNER))["applications"]
        assert [a["name"] for a in apps] == ["Kaleb M."] and apps[0]["plate"] == "3-A12345"
        board = await api.ok("/api/staff/board", OWNER)
        assert board["applications"] == 1
        # a second tap of /rider while pending doesn't start again
        await h.say("/rider", user=APPLICANT)
        assert "with the team" in h.last(APPLICANT["id"]).text
        assert (await api.post("/api/staff/applications", ADMIN)).status_code == 403
        await h.press("Approve", chat_id=OWNER["id"], user=OWNER)
        assert "Approved by" in h.last(OWNER["id"]).text
        assert "You're in!" in h.all_text(APPLICANT["id"])
        assert (await api.ok("/api/me", APPLICANT))["role"] == "rider"
        member = bot_of(h).store.staff_member(APPLICANT["id"])
        assert member["phone"] == "+251911000999" and member["vehicle"] == "moto" and member["on_duty"] == 0  # until they switch on
        # deciding twice is refused
        assert (await api.post("/api/staff/application", OWNER, id=APPLICANT["id"], approve=False)).status_code == 409


async def test_application_can_be_rejected_in_the_app(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await h.say("/rider", user=APPLICANT)
        await contact(h, APPLICANT, "+251911000999")
        await h.press("Bicycle", user=APPLICANT)
        await h.send(user=APPLICANT, photo=[{"file_id": "selfie", "file_unique_id": "s", "width": 9, "height": 9}])
        await h.press("Send application", user=APPLICANT)
        assert h.last(OWNER["id"]).photo  # the card carries the photo
        r = await api.post("/api/staff/photo", OWNER, id=APPLICANT["id"])
        assert r.status_code == 200 and r.content.startswith(b"\xff\xd8")
        assert (await api.post("/api/staff/photo", RIDER, id=APPLICANT["id"])).status_code == 403
        await api.ok("/api/staff/application", OWNER, id=APPLICANT["id"], approve=False)
        assert "can't take you on" in h.last(APPLICANT["id"]).text
        assert (await api.ok("/api/me", APPLICANT))["role"] is None


# ---- duty ---------------------------------------------------------------------------
async def test_only_riders_on_duty_get_jobs(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        board = await api.ok("/api/staff/duty", RIDER2, on=False)
        assert board["on_duty"] is False
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        assert o.code not in h.all_text(RIDER["id"])   # nothing for the riders until it's sent out
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        assert "Out for delivery: who takes it?" in h.last(RIDER["id"]).text
        assert o.code not in h.all_text(RIDER2["id"])
        riders = {r["id"]: r for r in (await api.ok("/api/staff/board", ADMIN))["riders"]}
        assert riders[RIDER2["id"]]["on_duty"] is False and riders[RIDER["id"]]["on_duty"] is True
        # nobody on duty: the admins are warned instead
        await api.ok("/api/staff/duty", RIDER, on=False)
        await place_delivery(api)
        o2 = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="accept", eta=15)
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="out")
        assert "No rider is on duty" in h.all_text(OWNER["id"])
        # /duty in the chat switches back on
        await h.say("/duty", user=RIDER)
        assert "on duty" in h.last(RIDER["id"]).text and bot_of(h).riders_on_duty() == [RIDER["id"]]


# ---- watchdog ------------------------------------------------------------------------
async def test_alarms_for_orders_nobody_answers(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api)
        o = bot.store.latest_order(CUSTOMER["id"])
        await bot.watchdog(bot.ctx)
        assert "Still waiting" not in h.all_text(ADMIN["id"])
        bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 4 * 60, o.id))
        await bot.watchdog(bot.ctx)
        assert "Still waiting" in h.last(ADMIN["id"]).text and "15 min" in str(h.last(ADMIN["id"]).markup)
        await bot.watchdog(bot.ctx)  # once only
        assert h.all_text(ADMIN["id"]).count("Still waiting") == 1
        bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 11 * 60, o.id))
        await bot.watchdog(bot.ctx)
        assert "Sorry for the wait" in h.all_text() and "has waited 11 min" in h.all_text(OWNER["id"])
        # ready, but nobody sends it out
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        bot.store.update_order(o.id, ready_at=time.time() - 5 * 60)
        await bot.watchdog(bot.ctx)
        assert "Send it out for delivery" in h.all_text(ADMIN["id"])
        # sent out, but no rider picks it up
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        bot.store.update_order(o.id, out_at=time.time() - 5 * 60)
        await bot.watchdog(bot.ctx)
        assert "no rider has picked it up" in h.all_text(ADMIN["id"])


async def test_keep_awake_pings_health(tmp_path, monkeypatch):
    pinged = []

    class FakeClient:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): ...
        async def get(self, url): pinged.append(url)

    import ops
    monkeypatch.setattr(ops.httpx, "AsyncClient", FakeClient)
    async with Harness(tmp_path, keep_awake=True, webhook_url="https://gh.example") as h:
        bot = bot_of(h)
        await bot.watchdog(bot.ctx)
        await bot.watchdog(bot.ctx)  # not again within 10 minutes
        assert pinged == ["https://gh.example/health"]


# ---- customers: cancel, guards ---------------------------------------------------------
async def test_customer_cancels_while_new_only(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert mine["can_cancel"] and len(mine["drop_code"]) == 4
        await api.ok("/api/cancel", CUSTOMER, id=o.id)
        assert bot_of(h).store.get_order(o.id).status == "cancelled"
        assert "cancelled" in h.last(ADMIN["id"]).text and "CANCELLED" in h.all_text(STAFF_CHAT)
        # an accepted order can't be cancelled by the customer
        await place_delivery(api)
        o2 = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="accept", eta=15)
        r = await api.post("/api/cancel", CUSTOMER, id=o2.id)
        assert r.status_code == 409 and "already started" in r.json()["error"]
        # nor can someone else's
        assert (await api.post("/api/cancel", RIDER, id=o2.id)).status_code == 409


async def test_cancel_from_the_chat(tmp_path):
    async with Harness(tmp_path) as h:
        await h.say("1 chips")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        await h.press("Cash at pickup")
        await h.say("/track")
        await h.press("Cancel order")
        assert "You cancelled this order" in h.last().text


async def test_fake_order_rules(tmp_path):
    async with team_harness(tmp_path, rules={"limits": {"max_open": 2, "verify_cash": True, "cash_online": True}}) as h, Api(h) as api:
        await setup_team(h, api)
        body = {"cart": {"burger-3": 1}, "fulfillment": "delivery", "address": "Hermata", "phone": "0917000111",
                "payment": "cash"}
        r = await api.post("/api/order", CUSTOMER, **body)
        assert r.status_code == 400 and r.json()["need"] == "phone"
        # Telegram.WebApp.requestContact hands the app a signed contact
        signed = sign_init_data({"id": CUSTOMER["id"]}, TOKEN).replace("user=", "x=")
        from urllib.parse import parse_qsl, urlencode
        import hashlib, hmac, json
        fields = {"auth_date": str(int(time.time())),
                  "contact": json.dumps({"user_id": CUSTOMER["id"], "phone_number": "251917000111"})}
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        bad = await api.post("/api/verify-phone", CUSTOMER, response=urlencode({**fields, "hash": "0" * 64}))
        assert bad.status_code == 400 and signed
        ok = await api.ok("/api/verify-phone", CUSTOMER, response=urlencode(fields))
        assert ok == {"phone": "+251917000111", "verified": True}
        for _ in range(4):   # no limit on orders in progress
            await api.ok("/api/order", CUSTOMER, **body)
        # an admin blocks the customer
        team = await api.ok("/api/staff/block", ADMIN, id=CUSTOMER["id"], block=True, name="Abel")
        assert team["blocked"][0]["id"] == CUSTOMER["id"]
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject")
        r = await api.post("/api/order", CUSTOMER, **body)
        assert "can't take orders from this account" in r.json()["error"]
        assert (await api.post("/api/staff/block", ADMIN, id=RIDER["id"], block=True)).status_code == 400
        await api.ok("/api/staff/block", ADMIN, id=CUSTOMER["id"], block=False)
        await api.ok("/api/order", CUSTOMER, **body)


async def test_chat_cash_order_asks_for_the_phone_first(tmp_path):
    async with Harness(tmp_path, rules={"limits": {"verify_cash": True, "max_open": 5, "cash_online": True}}) as h:
        await h.say("1 chips")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        await h.press("Cash at pickup")
        assert "share your phone number" in h.last().text
        await contact(h, CUSTOMER, "251917000111")
        await h.press("Cash at pickup")
        assert "placed!" in h.all_text()


# ---- delivery rules ---------------------------------------------------------------------
def test_rules_helpers():
    hours = {"enabled": True, "open": "08:00", "close": "22:00", "closed_days": [6]}
    monday_noon = 1767225600 + 4 * 86400 + 9 * 3600  # Monday 2026-01-05, 12:00 in UTC+3
    assert R.within_hours(hours, monday_noon, 3)
    assert not R.within_hours(hours, monday_noon + 11 * 3600, 3)  # 23:00
    assert not R.within_hours(hours, monday_noon + 6 * 86400, 3)  # Sunday
    late = {"enabled": True, "open": "18:00", "close": "02:00", "closed_days": []}
    assert R.within_hours(late, monday_noon + 13 * 3600, 3)  # 01:00
    assert R.next_opening(hours, monday_noon + 11 * 3600, 3) == monday_noon + 20 * 3600  # 08:00 next day
    d = {"max_km": 5, "base_fee": 3000, "per_km": 1000, "free_km": 2}
    assert R.delivery_fee(d, 0, 1.5) == (3000, "")
    assert R.delivery_fee(d, 0, 3.2) == (5000, "")
    assert R.delivery_fee(d, 0, None) == (3000, "")
    assert R.delivery_fee(d, 0, 6)[1].startswith("Sorry, we deliver up to 5 km")
    with pytest.raises(ValueError):
        R.clean_rules({"hours": {"open": "25:00"}}, R.merge_rules(""))


async def test_fee_by_distance_zone_and_promo(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/menu", OWNER, shop_location=list(SHOP))
        assert (await api.post("/api/staff/rules", ADMIN, rules={"delivery": {"per_km": 1000}})).status_code == 403
        await api.ok("/api/staff/rules", OWNER, rules={"delivery": {"base_fee": 2000, "per_km": 1000, "free_km": 1,
                                                                    "max_km": 1.2}})
        cart = {"burger-3": 1}
        q = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery", lat=HOME[0], lon=HOME[1])
        assert q["error"].startswith("Sorry, we deliver up to 1.2 km")
        await api.ok("/api/staff/rules", OWNER, rules={"delivery": {"max_km": 3}})
        q = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery", lat=HOME[0], lon=HOME[1])
        assert q["fee"] == 3000 and q["km"] == 1.3 and q["total"] == q["subtotal"] + 3000
        # a promo code
        assert (await api.post("/api/staff/promos", ADMIN, code="lunch10", promo={})).status_code == 403
        await api.ok("/api/staff/promos", OWNER, code="lunch10", promo={"kind": "percent", "value": 10})
        q2 = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="delivery", lat=HOME[0], lon=HOME[1],
                          promo="Lunch-10")
        assert q2["promo"] == "LUNCH10" and q2["discount"] == round(q["subtotal"] * 0.1 / 100) * 100
        res = await place_delivery(api, cart=cart, lat=HOME[0], lon=HOME[1], promo="lunch10", expect_total=q2["total"])
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert o.discount == q2["discount"] and o.delivery_fee == 3000 and o.total == res["total"] == q2["total"]
        # once per customer
        q3 = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="pickup", promo="LUNCH10")
        assert q3["promo_error"] == "You've already used that code." and q3["discount"] == 0
        r = await api.post("/api/order", CUSTOMER, cart=cart, fulfillment="pickup", payment="cash", promo="LUNCH10")
        assert r.status_code == 400
        # the price the app showed is checked
        r = await api.post("/api/order", CUSTOMER, cart=cart, fulfillment="pickup", payment="cash", expect_total=1)
        assert "price changed" in r.json()["error"]
        promos = (await api.ok("/api/staff/promos", OWNER))["promos"]
        assert promos[0]["code"] == "LUNCH10" and promos[0]["used"] == 1


async def test_opening_hours_and_scheduled_orders(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        now_local = R.local(time.time(), 3)
        start = f"{(now_local.tm_hour + 3) % 24:02d}:00"
        end = f"{(now_local.tm_hour + 7) % 24:02d}:00"
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": start, "close": end}})
        menu = (await api.c.get("/api/menu")).json()
        assert menu["open"] is False and menu["open_info"]["opens_at"].startswith("today") or \
            menu["open_info"]["opens_at"].startswith("tomorrow")
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400 and "We open again" in r.json()["error"]
        too_late = time.time() + 7 * 3600
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash",
                           scheduled_for=R.next_opening(bot.rules["hours"], time.time(), 3) - 3600)
        assert r.status_code == 400 and "closed at that time" in r.json()["error"]
        when = R.next_opening(bot.rules["hours"], time.time(), 3) + 1800
        res = await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash",
                           scheduled_for=when)
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o.scheduled_for == when and "🗓 For" in h.all_text() and res["code"] == o.code
        assert "FOR " in h.fake.messages[(STAFF_CHAT, o.kitchen_msg_id)].text
        # an hour or more before the time nobody is chased about it
        bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 30 * 60, o.id))
        await bot.watchdog(bot.ctx)
        assert "Still waiting" not in h.all_text(ADMIN["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert "is confirmed for" in h.last().text
        # the kitchen is reminded when it's time to cook
        bot.store.update_order(o.id, scheduled_for=time.time() + 20 * 60)
        await bot.watchdog(bot.ctx)
        assert "Start on" in h.last(COOK["id"]).text
        assert too_late


# ---- the handover code, near, cash -------------------------------------------------------
async def test_code_near_message_and_cash_handover(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api, lat=HOME[0], lon=HOME[1])
        o = bot.store.latest_order(CUSTOMER["id"])
        board = await api.ok("/api/staff/board", ADMIN)
        assert board["orders"][0]["drop_code"] == o.drop_code
        for who, action in ((ADMIN, "accept"), (COOK, "ready"), (ADMIN, "out"), (RIDER, "take")):
            await api.ok("/api/staff/action", who, id=o.id, action=action, eta=15)
        assert o.drop_code in h.all_text()  # the customer has the code
        job = (await api.ok("/api/staff/board", RIDER))["orders"][0]
        assert "drop_code" not in job  # ... and the rider doesn't
        # riding up to the door: "2 minutes away", once
        await api.ok("/api/staff/location", RIDER, lat=HOME[0] + 0.004, lon=HOME[1])
        assert "2 minutes away" in h.last().text
        await api.ok("/api/staff/location", RIDER, lat=HOME[0] + 0.001, lon=HOME[1])
        assert h.all_text().count("2 minutes away") == 1
        r = await api.act(RIDER, o.id, "done", code="0000" if o.drop_code != "0000" else "1111")
        assert r.status_code == 409 and "doesn't match" in r.json()["error"]
        assert "4-digit code" in (await api.act(RIDER, o.id, "done")).json()["error"]
        res = await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        assert res["board"]["cash"] == {"amount": o.total, "orders": 1}
        riders = {r["id"]: r for r in (await api.ok("/api/staff/board", ADMIN))["riders"]}
        assert riders[RIDER["id"]]["cash"]["amount"] == o.total
        settled = await api.ok("/api/staff/cash", ADMIN, rider=RIDER["id"])
        assert settled["settled"]["amount"] == o.total and "handed over" in h.last(RIDER["id"]).text
        assert (await api.post("/api/staff/cash", ADMIN, rider=RIDER["id"])).status_code == 409
        assert (await api.ok("/api/staff/board", RIDER))["cash"]["amount"] == 0
        # ready needs no rider and none can be picked ahead: once sent out, a rider on duty takes it
        await place_delivery(api)
        o2 = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="accept", eta=15)
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="ready")
        assert bot.store.get_order(o2.id).rider_id is None
        assert (await api.act(ADMIN, o2.id, "assign", rider=RIDER["id"])).status_code == 409
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="out")
        assert "who takes it" in h.all_text(RIDER["id"])
        await api.ok("/api/staff/action", RIDER, id=o2.id, action="take")
        assert bot.store.get_order(o2.id).rider_id == RIDER["id"]
        # the cashier can't mark a rider's delivery delivered: the rider does, with the code ...
        r = await api.act(ADMIN, o2.id, "done")
        assert r.status_code == 409 and "Only the rider" in r.json()["error"]
        assert bot.store.get_order(o2.id).status == db.OUT_FOR_DELIVERY
        assert (await api.act(ADMIN, o2.id, "confirm")).status_code == 409   # nothing to confirm yet
        await api.ok("/api/staff/action", RIDER, id=o2.id, action="done", code=o2.drop_code)
        # ... then the cashier confirms it, once
        board = await api.ok("/api/staff/board", ADMIN)
        card = next(x for x in board["orders"] if x["id"] == o2.id)
        assert card["status"] == "delivered" and not card["confirmed_by"]
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="confirm")
        assert bot.store.get_order(o2.id).confirmed_by and bot.store.get_order(o2.id).confirmed_at
        r = await api.act(OWNER, o2.id, "confirm")
        assert r.status_code == 409 and "already confirmed" in r.json()["error"]


# ---- reports, history, places, ratings ------------------------------------------------------
async def test_reports_csv_and_daily_summary(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api)
        o = bot.store.latest_order(CUSTOMER["id"])
        for who, action in ((ADMIN, "accept"), (ADMIN, "ready"), (ADMIN, "out"), (RIDER, "take")):
            await api.ok("/api/staff/action", who, id=o.id, action=action, eta=15)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        await place_delivery(api)
        await api.ok("/api/staff/action", ADMIN, id=bot.store.latest_order(CUSTOMER["id"]).id, action="reject")
        rep = await api.ok("/api/staff/report", OWNER, days=7)
        assert rep["orders"] == 1 and rep["rejected"] == 1 and rep["sales"] == o.total
        assert rep["top"][0]["qty"] == 2 and rep["riders"][0]["name"] == "Dawit T." and rep["riders"][0]["deliveries"] == 1
        assert (await api.post("/api/staff/report", RIDER, days=1)).status_code == 403
        await api.ok("/api/staff/csv", OWNER, days=1)
        assert h.fake.last(OWNER["id"]).method == "sendDocument"
        csv_text = bot.csv_bytes(1).decode("utf-8-sig")
        assert o.code in csv_text and "rejected" in csv_text
        # the summary goes out once a day after closing
        await bot._daily_summary(bot.ctx)
        sent = "Today at GREEN HOUSE" in h.all_text(OWNER["id"])
        await bot._daily_summary(bot.ctx)
        assert h.all_text(OWNER["id"]).count("Today at GREEN HOUSE") == (1 if sent else 0)


async def test_history_order_again_places_and_rider_rating(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api)
        o = bot.store.latest_order(CUSTOMER["id"])
        for who, action in ((ADMIN, "accept"), (ADMIN, "ready"), (ADMIN, "out"), (RIDER, "take")):
            await api.ok("/api/staff/action", who, id=o.id, action=action, eta=15)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        hist = (await api.ok("/api/history", CUSTOMER))["orders"]
        assert hist[0]["code"] == o.code and hist[0]["lines"][0] == {
            "key": "burger-3", "name": hist[0]["lines"][0]["name"], "qty": 2, "available": True}
        await api.ok("/api/staff/menu", OWNER, item="burger-3", sold_out=True)
        assert (await api.ok("/api/history", CUSTOMER))["orders"][0]["lines"][0]["available"] is False
        # saved places
        places = (await api.ok("/api/places", CUSTOMER, key="home", place={"address": "Hermata", "lat": HOME[0],
                                                                           "lon": HOME[1]}))["places"]
        assert places["home"]["lat"] == HOME[0]
        assert (await api.post("/api/places", CUSTOMER, key="moon", place={"address": "x"})).status_code == 400
        assert (await api.ok("/api/me", CUSTOMER))["places"]["home"]["address"] == "Hermata"
        await api.ok("/api/places", CUSTOMER, key="home", delete=True)
        assert (await api.ok("/api/me", CUSTOMER))["places"] == {}
        # the app knows there's an order to rate, but doesn't pop up while they're still eating
        to_rate = (await api.ok("/api/me", CUSTOMER))["to_rate"]
        assert to_rate["id"] == o.id and to_rate["due"] is False and to_rate["rider_name"]
        # food and rider stars from the app
        res = await api.ok("/api/rate", CUSTOMER, id=o.id, food=5, rider=4)
        assert res == {"rating": 5, "rider_rating": 4, "feedback": ""}
        # then a few words, with quick tags about the rider: saved once and sent to the team
        res = await api.ok("/api/rate", CUSTOMER, id=o.id, feedback="  Very   tasty, thank you <3 ",
                           tags=["on_time", "friendly", "hacked", "on_time"])
        assert res["feedback"] == "On time, Friendly: Very tasty, thank you <3"
        assert "Very tasty, thank you &lt;3" in h.all_text(STAFF_CHAT)
        again = await api.ok("/api/rate", CUSTOMER, id=o.id, feedback="changed my mind")
        assert again["feedback"] == res["feedback"]
        assert (await api.ok("/api/me", CUSTOMER))["to_rate"] is None   # said and done: no more pop-ups
        board = await api.ok("/api/staff/board", ADMIN)
        assert any(x.get("feedback") == res["feedback"] for x in board["orders"])
        assert "Very tasty" in bot_of(h).csv_bytes(1).decode("utf-8")
        rep = await api.ok("/api/staff/report", OWNER, days=1)
        assert rep["riders"][0]["rating"] == 4.0 and rep["rating"] == 5.0


async def test_rider_rating_in_the_chat(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api)
        o = bot.store.latest_order(CUSTOMER["id"])
        for who, action in ((ADMIN, "accept"), (ADMIN, "ready"), (ADMIN, "out"), (RIDER, "take")):
            await api.ok("/api/staff/action", who, id=o.id, action=action, eta=15)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        from tests.test_flow import wait_for
        await wait_for(h, "Hope you enjoyed it")
        await h.press("5⭐")
        assert "how was your rider" in h.last().text.lower()
        await h.press("2⭐")
        assert bot.store.get_order(o.id).rider_rating == 2
        assert "rider 2⭐" in h.all_text(STAFF_CHAT)


# ---- loyalty, menu edits, languages ------------------------------------------------------
async def test_loyalty_reward(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/rules", OWNER, rules={"loyalty": {"enabled": True, "every": 2, "reward": 5000}})
        for _ in range(2):
            await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
            o = bot.store.latest_order(CUSTOMER["id"])
            for action in ("accept", "ready", "done"):
                await api.ok("/api/staff/action", ADMIN, id=o.id, action=action, eta=15)
        me = await api.ok("/api/me", CUSTOMER)
        assert me["loyalty"] == {"every": 2, "reward": 5000, "stamps": 2, "ready": True}
        q = await api.ok("/api/quote", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup")
        assert q["promo"] == "LOYALTY" and q["discount"] == 5000
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        assert bot.store.latest_order(CUSTOMER["id"]).promo == "LOYALTY"
        assert (await api.ok("/api/me", CUSTOMER))["loyalty"]["ready"] is False


async def test_menu_edits(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        old = bot.menu.item("burger-3").from_price
        edits = await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", price=999)
        assert next(i for i in edits["items"] if i["id"] == "burger-3")["new_price"] == 99900
        assert bot.menu.item("burger-3").price == 99900 != old
        q = await api.ok("/api/quote", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup")
        assert q["subtotal"] == 99900
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", price="")
        assert bot.menu.item("burger-3").price == old
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", hidden=True)
        assert bot.menu.item("burger-3") is None
        menu = (await api.c.get("/api/menu")).json()
        assert all(i["id"] != "burger-3" for i in menu["items"])
        cat = bot.source.menu.categories[0].id
        edits = await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Avocado Toast", "price": 180,
                                                                 "category": cat})
        new = next(i for i in edits["items"] if i["custom"])
        assert bot.menu.item(new["id"]).price == 18000
        res = await api.ok("/api/order", CUSTOMER, cart={new["id"]: 2}, fulfillment="pickup", payment="cash")
        assert res["total"] == 36000
        await api.ok("/api/staff/menu-edit", OWNER, item=new["id"], delete=True)
        assert bot.menu.item(new["id"]) is None
        assert (await api.post("/api/staff/menu-edit", OWNER, add={"name": "x", "price": 1,
                                                                   "photo": "http://x"})).status_code == 400


async def test_customer_messages_in_amharic(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/lang", CUSTOMER, lang="am")
        assert (await api.post("/api/lang", CUSTOMER, lang="xx")).status_code == 400
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=25)
        assert "ወጥ ቤት ደርሷል" in h.last().text and "25" in h.last().text
        assert (await api.ok("/api/me", CUSTOMER))["lang"] == "am"


# ---- Chapa ------------------------------------------------------------------------------
async def test_chapa_payment(tmp_path, monkeypatch):
    import chapa
    state = {"status": "pending"}

    async def initialize(self, **kw):
        state["init"] = kw
        return "https://checkout.chapa.co/checkout/payment/abc"

    async def verify(self, tx_ref):
        assert tx_ref == state["init"]["tx_ref"]
        return {"status": state["status"], "amount": f"{state['init']['amount_cents'] / 100:.2f}", "currency": "ETB",
                "tx_ref": tx_ref}

    monkeypatch.setattr(chapa.Chapa, "initialize", initialize)
    monkeypatch.setattr(chapa.Chapa, "verify", verify)
    async with team_harness(tmp_path, chapa_secret_key="CHASECK_TEST-x", chapa_webhook_secret="hush",
                            webhook_url="https://gh.example") as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        assert (await api.c.get("/api/menu")).json()["payments"]["chapa"] is True
        res = await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="chapa")
        assert res["next"] == "chapa" and res["checkout_url"].startswith("https://checkout.chapa.co") and res["test"]
        assert state["init"]["callback_url"] == "https://gh.example/chapa/callback"
        tx = res["tx_ref"]
        assert (await api.ok("/api/pay-status", CUSTOMER, tx_ref=tx))["status"] == "pending"
        assert bot.store.latest_order(CUSTOMER["id"]) is None
        assert (await api.post("/api/pay-status", RIDER, tx_ref=tx)).status_code == 404
        # a forged webhook is refused
        r = await api.c.post("/chapa/webhook", content=b'{"tx_ref": "%s"}' % tx.encode(),
                             headers={"x-chapa-signature": "nope"})
        assert r.status_code == 401
        state["status"] = "success"
        r = await api.c.get(f"/chapa/callback?trx_ref={tx}&status=success")
        assert r.status_code == 200
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o and o.paid and o.payment == "chapa" and "PAID ONLINE" in h.fake.messages[(STAFF_CHAT, o.kitchen_msg_id)].text
        # asking again doesn't make a second order
        again = await api.ok("/api/pay-status", CUSTOMER, tx_ref=tx)
        assert again == {"status": "paid", "code": o.code, "order_id": o.id}
        import hashlib, hmac
        body = b'{"tx_ref": "%s", "status": "success"}' % tx.encode()
        sig = hmac.new(b"hush", body, hashlib.sha256).hexdigest()
        assert (await api.c.post("/chapa/webhook", content=body, headers={"x-chapa-signature": sig})).status_code == 200
        assert len(bot.store.orders_for_user(CUSTOMER["id"], 10)) == 1


def test_chapa_amount_check():
    from chapa import paid_enough
    assert paid_enough({"status": "success", "amount": "250.00", "currency": "ETB"}, 25000, "ETB")
    assert not paid_enough({"status": "success", "amount": "249.00", "currency": "ETB"}, 25000, "ETB")
    assert not paid_enough({"status": "pending", "amount": "250", "currency": "ETB"}, 25000, "ETB")
    assert not paid_enough({"status": "success", "amount": "250", "currency": "USD"}, 25000, "ETB")
    assert not paid_enough(None, 1, "ETB")


def test_asking_how_it_was_waits_for_the_meal():
    """The "how was it?" message comes when they've likely finished eating, and never at night."""
    from types import SimpleNamespace as NS

    from db import Order
    from ops import ask_rating_at, eating_minutes
    menu = NS(item=lambda key: NS(category_id={"burger": "burger", "juice": "juice"}.get(key.split("-")[0], "")))
    def order(items, kind="delivery", done=0.0):
        return Order(id=1, code="#GH-1", user_id=1, chat_id=1, customer_name="A", cart={}, notes="",
                     fulfillment=kind, address="", phone="", subtotal=0, delivery_fee=0, total=0, payment="cash",
                     paid=False, status="delivered", eta_min=None, kitchen_msg_id=None, created_at=0,
                     done_at=done, items=[{"key": k, "name": n, "qty": q, "total": 100} for k, n, q in items])
    juice = [("juice-1", "Mango Juice", 2)]
    meal = [("burger-1", "Cheese Burger", 1), ("juice-1", "Mango Juice", 1)]
    family = [("burger-1", "Cheese Burger", 6)]
    assert eating_minutes(menu, order(juice)) == 10
    assert eating_minutes(menu, order(meal)) == 20
    assert eating_minutes(menu, order(family)) == 35
    assert eating_minutes(menu, order(meal, "pickup")) == 30
    noon = 1_766_000_000 // 86400 * 86400 + 9 * 3600     # 12:00 in Jimma (UTC+3)
    assert ask_rating_at(menu, order(meal, done=noon), 3) == noon + 20 * 60
    late = noon + 10 * 3600 + 30 * 60                      # delivered 22:30: ask at 9:00 the next morning
    assert ask_rating_at(menu, order(meal, done=late), 3) == noon + 21 * 3600
    early = noon - 6 * 3600                                 # 06:00 (+20 min): ask at 9:00 the same morning
    assert ask_rating_at(menu, order(meal, done=early), 3) == noon - 3 * 3600


async def test_admin_posts_a_pop_up_offer(tmp_path):
    """Owners and admins post a pop-up for the customer app: a holiday offer with a code and a photo."""
    import base64
    import io

    from PIL import Image
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        menu = lambda: api.c.get("/api/menu")
        assert (await menu()).json()["announcement"] is None
        offer = {"theme": "holiday", "title": "Holiday  special", "text": "20% off all pizzas this week!",
                 "code": "holiday20", "action": "code", "days": 7}
        # the code has to exist first; customers and the kitchen can't post
        r = await api.post("/api/staff/announcement", OWNER, save=offer)
        assert r.status_code == 400 and "no promo code HOLIDAY20" in r.json()["error"]
        assert (await api.post("/api/staff/announcement", COOK, save=offer)).status_code == 403
        assert (await api.post("/api/staff/announcement", CUSTOMER, save=offer)).status_code == 403
        await api.ok("/api/staff/promos", OWNER, code="HOLIDAY20", promo={"kind": "percent", "value": 20})

        jpg = io.BytesIO()
        Image.new("RGB", (40, 20), (200, 30, 30)).save(jpg, "JPEG")
        photo = "data:image/jpeg;base64," + base64.b64encode(jpg.getvalue()).decode()
        res = await api.ok("/api/staff/announcement", OWNER, save={**offer, "image": photo})
        live = res["live"]
        assert live["title"] == "Holiday special" and live["emoji"] == "🎉" and live["code"] == "HOLIDAY20"
        assert live["offer"] == "20%" and live["action"] == "code" and live["until"] > time.time() + 6 * 86400
        assert (await menu()).json()["announcement"]["id"] == live["id"]
        pic = await api.c.get(live["image"])
        assert pic.status_code == 200 and pic.content == jpg.getvalue()

        # edited without a new photo: keeps the photo, gets a new id (customers see it again)
        again = (await api.ok("/api/staff/announcement", OWNER, save={**offer, "title": "Ends Sunday!", "image": "keep"}))["live"]
        assert again["id"] != live["id"] and again["image"]
        # a paused code: the pop-up still shows, without the code
        bot_of(h).store.set_setting("promos", '{"HOLIDAY20": {"kind": "percent", "value": 20, "active": false}}')
        assert (await menu()).json()["announcement"]["code"] == ""
        # switched off: gone from the app
        await api.ok("/api/staff/announcement", OWNER, save={"on": False})
        assert (await menu()).json()["announcement"] is None


async def test_the_offer_goes_out_as_a_telegram_message(tmp_path):
    """The live pop-up can also be sent to customers in Telegram, once a day; each can turn offers off."""
    import asyncio
    other = {"id": 1002, "is_bot": False, "first_name": "Hana"}
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        for u in (CUSTOMER, other):
            await h.send(user=u, text="/start")
        b = bot_of(h)
        # nothing live yet: can't send
        r = await api.post("/api/staff/announcement", OWNER, broadcast=True)
        assert r.status_code == 400 and "Post the pop-up first" in r.json()["error"]
        await api.ok("/api/staff/promos", OWNER, code="EID15", promo={"kind": "percent", "value": 15})
        res = await api.ok("/api/staff/announcement", OWNER, save={"theme": "holiday", "title": "Eid <b>special</b>",
                                                                    "text": "Pizza for the family", "code": "EID15",
                                                                    "action": "code", "days": 3})
        assert res["can_send"] == "" and res["reach"] >= 2
        assert (await api.post("/api/staff/announcement", CUSTOMER, broadcast=True)).status_code == 403
        await api.ok("/api/staff/announcement", OWNER, broadcast=True)
        for _ in range(100):
            if b.broadcast_info.get("done"):
                break
            await asyncio.sleep(0.05)
        info = b.broadcast_info
        assert info["done"] and info["sent"] >= 2 and info["failed"] == 0
        msg = h.last(CUSTOMER["id"])
        assert "Eid &lt;b&gt;special&lt;/b&gt;" in msg.text and "EID15" in msg.text and "15%" in msg.text
        assert any("No more offers" in label for label, _ in msg.buttons())
        assert "reached" in h.last(OWNER["id"]).text            # the sender is told how it went
        # once per pop-up, and once a day
        again = await api.post("/api/staff/announcement", OWNER, broadcast=True)
        assert again.status_code == 400 and "already sent" in again.json()["error"]
        await api.ok("/api/staff/announcement", OWNER, save={"title": "New burger", "days": 2})
        again = await api.post("/api/staff/announcement", OWNER, broadcast=True)
        assert again.status_code == 400 and "One a day" in again.json()["error"]

        # the customer turns offers off: left out next time, and can turn them back on
        await h.press("No more offers")
        assert b.store.offer_chats() and CUSTOMER["id"] not in [u for u, _, _ in b.store.offer_chats()]
        assert any("Send me offers again" in label for label, _ in h.last(CUSTOMER["id"]).buttons())
        await h.press("Send me offers again")
        assert CUSTOMER["id"] in [u for u, _, _ in b.store.offer_chats()]

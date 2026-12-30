"""Schedules and hours, delivery zone, Telegram failures, watchdog, daily summary, menu edits, reports."""
from __future__ import annotations

import csv
import io
import time
import types

import rules as R
from tests.e2e_helpers import (ADMIN, COOK, CUSTOMER, DELIVERY, OWNER, PICKUP, RIDER, STAFF_CHAT, SafeApi, bot_of,
                         failing_harness, setup_team, team_harness)
from tests.test_maps import HOME, SHOP


# ---- scheduling / hours ------------------------------------------------------------
async def test_schedule_outside_hours_in_past_too_far_and_while_closed(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "18:00", "close": "02:00"}})
        tomorrow = bot.day_start() + 86400
        bad = {"past": time.time() - 3600, "noon": tomorrow + 12 * 3600, "too far": tomorrow + 5 * 86400 + 20 * 3600,
               "10 min": time.time() + 600}
        for name, when in bad.items():
            r = await api.post("/api/order", CUSTOMER, **PICKUP, scheduled_for=when)
            assert r.status_code == 400, (name, r.text)
        # after midnight still counts as the evening's opening
        res = await api.ok("/api/order", CUSTOMER, **PICKUP, scheduled_for=tomorrow + 3600)
        assert res["next"] == "done"
        await api.ok("/api/staff/menu", OWNER, open=False)
        r = await api.post("/api/order", CUSTOMER, **PICKUP, scheduled_for=tomorrow + 3600 + 600)
        assert r.status_code == 400
        assert len(bot.store.orders_for_user(CUSTOMER["id"], 10)) == 1


def test_hours_spanning_midnight_respect_closed_days():
    late = {"enabled": True, "open": "18:00", "close": "02:00", "closed_days": [6]}  # closed Sundays
    sunday_0100 = 1767225600 + 2 * 86400 + 22 * 3600  # Sun 2026-01-04 01:00 in UTC+3 (Saturday night)
    assert time.gmtime(sunday_0100 + 3 * 3600).tm_wday == 6 and time.gmtime(sunday_0100 + 3 * 3600).tm_hour == 1
    assert R.within_hours(late, sunday_0100, 3)          # Saturday's evening goes on
    assert not R.within_hours(late, sunday_0100 + 18 * 3600, 3)  # Sunday 19:00: closed day
    assert not R.within_hours(late, sunday_0100 + 24 * 3600, 3)  # Monday 01:00: Sunday's opening never happened


# ---- delivery zone ---------------------------------------------------------------------
async def test_delivery_beyond_max_km_and_zero_fees(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/menu", OWNER, shop_location=list(SHOP))
        await api.ok("/api/staff/rules", OWNER, rules={"delivery": {"max_km": 1.0, "base_fee": 0, "per_km": 0}})
        r = await api.post("/api/order", CUSTOMER, **DELIVERY, lat=HOME[0], lon=HOME[1])
        assert r.status_code == 400 and "deliver up to" in r.json()["error"]
        await api.ok("/api/staff/rules", OWNER, rules={"delivery": {"max_km": 5}})
        res = await api.ok("/api/order", CUSTOMER, **DELIVERY, lat=HOME[0], lon=HOME[1])
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert o.delivery_fee == 0 and o.total == o.subtotal == res["total"]


# ---- Telegram failures -------------------------------------------------------------------
async def test_customer_blocked_the_bot(tmp_path):
    async with failing_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        h.fake.fail[CUSTOMER["id"]] = "forbidden"
        r = await api.post("/api/order", CUSTOMER, **DELIVERY)
        assert r.status_code == 200, r.text[:300]
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert o.code in h.all_text(STAFF_CHAT)
        assert (await api.act(ADMIN, o.id, "accept", eta=15)).status_code == 200
        assert bot_of(h).store.get_order(o.id).status == "accepted"


async def test_telegram_timeout_to_customer_while_ordering(tmp_path):
    async with failing_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        h.fake.fail[CUSTOMER["id"]] = "timeout"
        r = await api.post("/api/order", CUSTOMER, **DELIVERY)
        n = len(bot_of(h).store.orders_for_user(CUSTOMER["id"], 10))
        assert n == 1
        assert r.status_code == 200, f"order #{n} was created but the app got {r.status_code}, so it will retry"


async def test_telegram_timeout_to_customer_while_staff_accepts(tmp_path):
    async with failing_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        h.fake.fail[CUSTOMER["id"]] = "timeout"
        r = await api.act(ADMIN, o.id, "accept", eta=15)
        assert bot_of(h).store.get_order(o.id).status == "accepted"
        assert r.status_code == 200, f"accepted, but the admin's app got {r.status_code}"
        assert "New ticket" in h.all_text(COOK["id"])  # the rest of the team still hears about it


async def test_huge_cart_still_reaches_the_team(tmp_path):
    async with failing_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        h.fake.enforce_length = True
        m = bot_of(h).menu
        cart = {}
        for i in m.items:
            for key in ([f"{i.id}:{v.id}" for v in i.variants] or [i.id]):
                cart[key] = 99
        r = await api.post("/api/order", CUSTOMER, cart=cart, fulfillment="pickup", payment="cash")
        if r.status_code == 400:
            return  # refusing an absurd order is fine too
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        told = [t for t in h.fake.texts(STAFF_CHAT) + h.fake.texts(ADMIN["id"]) if o.code in t]
        assert told, f"{len(cart)} lines: order {o.code} was created but no staff message got through"


# ---- watchdog / daily summary --------------------------------------------------------------
async def test_watchdog_twice_in_a_row_sends_each_alarm_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot.store.latest_order(CUSTOMER["id"])
        bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 11 * 60, o.id))
        for _ in range(3):
            await bot.watchdog(bot.ctx)
        assert h.all_text().count("Sorry for the wait") == 1
        assert h.all_text(OWNER["id"]).count("has waited") == 1
        assert h.all_text(OWNER["id"]).count("Still waiting") == 1
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        bot.store.update_order(o.id, ready_at=time.time() - 5 * 60)
        for _ in range(3):
            await bot.watchdog(bot.ctx)
        assert h.all_text(ADMIN["id"]).count("Send it out for delivery") == 1
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        bot.store.update_order(o.id, out_at=time.time() - 5 * 60)
        for _ in range(3):
            await bot.watchdog(bot.ctx)
        assert h.all_text(ADMIN["id"]).count("no rider has picked it up") == 1


async def _count_summaries(bot, monkeypatch) -> list[str]:
    import ops
    now = [0.0]
    monkeypatch.setattr(ops, "time", types.SimpleNamespace(time=lambda: now[0], strftime=time.strftime,
                                                           gmtime=time.gmtime))
    fired = []
    start = bot.day_start() + 12 * 3600
    for step in range(24 * 12):
        now[0] = start + step * 300
        before = bot.store.get_setting("summary_sent", "")
        await bot._daily_summary(bot.ctx)
        after = bot.store.get_setting("summary_sent", "")
        if after != before:
            fired.append(f"{R.clock(now[0], bot.cfg.tz_offset_hours)} for {after}")
    return fired


async def test_daily_summary_once_a_night_when_open_past_midnight(tmp_path, monkeypatch):
    """Open 18:00-02:00. In steady state (yesterday's summary already sent) tonight's summary must go out
    once, soon after closing (02:15), not at 06:00 the next morning."""
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "18:00", "close": "02:00"}})
        # steady state: this morning's run already went out under today's date
        today = time.strftime("%Y-%m-%d", R.local(bot.day_start() + 3600, bot.cfg.tz_offset_hours))
        bot.store.set_setting("summary_sent", today)
        fired = await _count_summaries(bot, monkeypatch)
        assert len(fired) == 1 and "02:15" <= fired[0][:5] <= "03:00", fired


async def test_daily_summary_when_closing_at_23_50(tmp_path, monkeypatch):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "10:00", "close": "23:50"}})
        fired = await _count_summaries(bot_of(h), monkeypatch)
        assert len(fired) == 1, fired


async def test_daily_summary_normal_hours_once(tmp_path, monkeypatch):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "08:00", "close": "22:00"}})
        fired = await _count_summaries(bot_of(h), monkeypatch)
        assert len(fired) == 1, fired


# ---- menu edits ----------------------------------------------------------------------------
async def test_hiding_a_dish_keeps_it_on_orders_already_placed(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **{**PICKUP, "cart": {"burger-3": 2, "juice-0": 1}})
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", hidden=True)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        ticket = (await api.ok("/api/staff/board", COOK))["orders"][0]
        assert sum(line["qty"] for line in ticket["lines"]) == 3, ticket["lines"]
        assert "Burger" in h.fake.last(COOK["id"]).text


async def test_hidden_dish_in_a_cart_with_an_old_quote(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        cart = {"burger-3": 1, "juice-0": 1}
        q = await api.ok("/api/quote", CUSTOMER, cart=cart, fulfillment="pickup")
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", hidden=True)
        r = await api.post("/api/order", CUSTOMER, **{**PICKUP, "cart": cart}, expect_total=q["total"])
        assert r.status_code == 400


async def test_deleting_a_custom_dish_that_was_ordered(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        cat = bot_of(h).source.menu.categories[0].id
        edits = await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Avocado Toast", "price": 180, "category": cat})
        dish = next(i for i in edits["items"] if i["custom"])["id"]
        await api.ok("/api/order", CUSTOMER, **{**PICKUP, "cart": {dish: 2}})
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/menu-edit", OWNER, item=dish, delete=True)
        board = (await api.ok("/api/staff/board", ADMIN))["orders"][0]
        assert board["lines"] and board["lines"][0]["qty"] == 2, board["lines"]
        assert (await api.ok("/api/history", CUSTOMER))["orders"][0]["lines"], "the order history lost its dish"
        assert o.total == 36000


async def test_two_extra_dishes_with_the_same_name_get_different_ids(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        for price in (100, 120):
            edits = await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Special", "price": price})
        ids = [i["id"] for i in edits["items"] if i["custom"]]
        assert len(ids) == 2 and len(set(ids)) == 2, ids


async def test_price_change_between_quote_and_order(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        q = await api.ok("/api/quote", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup")
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", price=999)
        r = await api.post("/api/order", CUSTOMER, **PICKUP, expect_total=q["total"])
        assert r.status_code == 400 and "price changed" in r.json()["error"]


# ---- reports ---------------------------------------------------------------------------------
async def test_csv_keeps_the_price_the_customer_paid(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **PICKUP)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)  # reports count accepted orders
        await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", price=999)
        rows = list(csv.DictReader(io.StringIO(bot_of(h).csv_bytes(1).decode("utf-8-sig"))))
        assert float(rows[0]["subtotal"]) == o.subtotal / 100, (rows[0]["subtotal"], o.subtotal)
        rep = await api.ok("/api/staff/report", OWNER, days=1)
        assert rep["top"][0]["sales"] == o.subtotal, rep["top"]


async def test_report_and_csv_with_cancelled_rejected_and_scheduled(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        codes = {}
        for kind in ("delivered", "rejected", "cancelled", "scheduled"):
            extra = {"scheduled_for": bot.day_start() + 86400 + 12 * 3600} if kind == "scheduled" else {}
            await api.ok("/api/order", CUSTOMER, **PICKUP, **extra)
            o = bot.store.latest_order(CUSTOMER["id"])
            codes[kind] = o
            if kind == "delivered":
                for a in ("accept", "ready", "done"):
                    await api.ok("/api/staff/action", ADMIN, id=o.id, action=a, eta=15)
            elif kind == "rejected":
                await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject")
            elif kind == "cancelled":
                await api.ok("/api/cancel", CUSTOMER, id=o.id)
        rep = await api.ok("/api/staff/report", OWNER, days=1)
        assert rep["rejected"] == 1 and rep["cancelled"] == 1 and rep["discounts"] == 0
        # sales count accepted orders on the day they are for: tomorrow's order isn't today's sales
        assert rep["sales"] == codes["delivered"].total
        rows = {r["code"]: r for r in csv.DictReader(io.StringIO(bot.csv_bytes(1).decode("utf-8-sig")))}
        assert {k: rows[o.code]["status"] for k, o in codes.items()} == {
            "delivered": "delivered", "rejected": "rejected", "cancelled": "cancelled", "scheduled": "new"}
        assert rows[codes["scheduled"].code]["scheduled_for"]


# ---- the team hears about a rejection ------------------------------------------------------
async def test_kitchen_is_told_when_an_accepted_order_is_rejected(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        # no rider before it goes out: the riders pick it once the cashier sends it out
        assert (await api.post("/api/staff/action", ADMIN, id=o.id, action="assign", rider=RIDER["id"])).status_code == 409
        n_cook = len(h.fake.texts(COOK["id"]))
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject")
        assert any(o.code in t for t in h.fake.texts(COOK["id"])[n_cook:])


async def test_customer_cannot_cancel_after_accept(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert (await api.post("/api/cancel", CUSTOMER, id=o.id)).status_code == 409
        await h.say("/track")
        assert "Cancel order" not in str(h.last().markup)
        assert bot_of(h).store.get_order(o.id).status == "accepted"


async def test_extra_dish_price_edits_are_checked(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        edits = await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Toast", "price": 50})
        dish = next(i for i in edits["items"] if i["custom"])["id"]
        r = await api.post("/api/staff/menu-edit", OWNER, item=dish, price="abc")
        assert r.status_code == 400, r.status_code
        r = await api.post("/api/staff/menu-edit", OWNER, item=dish, price=-5)
        assert r.status_code == 400 and bot_of(h).menu.item(dish) is not None, r.status_code


async def test_the_owner_adds_a_small_size_to_a_dish_with_medium_and_large(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        edits = await api.ok("/api/staff/menu-edit", OWNER)
        cheese = next(i for i in edits["items"] if i["id"] == "extra-0")
        assert [v["id"] for v in cheese["variants"]] == ["s", "m", "l"] and cheese["variants"][0]["added"]
        assert bot_of(h).menu.item("extra-0").variant("s") is None          # not sold until it has a price
        await api.ok("/api/staff/menu-edit", OWNER, item="extra-0", variant="s", price=70)
        item = bot_of(h).menu.item("extra-0")
        assert [(v.id, v.name) for v in item.variants] == [("s", "Small"), ("m", "Medium"), ("l", "Large")]
        assert item.variant("s").price == 7000
        q = await api.ok("/api/quote", CUSTOMER, cart={"extra-0:s": 2}, fulfillment="pickup")
        assert q["subtotal"] == 14000
        # changing medium leaves small alone; emptying small takes it off again
        await api.ok("/api/staff/menu-edit", OWNER, item="extra-0", variant="m", price=120)
        assert bot_of(h).menu.item("extra-0").variant("s").price == 7000
        await api.ok("/api/staff/menu-edit", OWNER, item="extra-0", variant="s", price="")
        item = bot_of(h).menu.item("extra-0")
        assert item.variant("s") is None and item.variant("m").price == 12000


async def test_a_dish_added_here_that_the_website_also_has_shows_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        base = bot_of(h).source.menu.item("extra-8")   # on the website
        await api.ok("/api/staff/menu-edit", OWNER, add={"name": base.name.upper(), "price": 65, "category": "extra"})
        await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Ketchup", "price": 65, "category": "extra"})
        names = [i.name for i in bot_of(h).menu.category("extra").items]
        assert names.count(base.name) == 1 and base.name.upper() not in names and "Ketchup" in names


async def test_a_dish_photo_from_the_phone(tmp_path):
    from tests import receipt_pics as pics
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, SafeApi(h) as api:
        await setup_team(h, api)
        r = await api.ok("/api/staff/dish-photo", OWNER, file=pics.data_url(pics.photo()))
        assert r["url"].startswith("https://gh.example/app/dish/") and r["url"].endswith(".jpg")
        path = r["url"].split("gh.example", 1)[1]
        got = await api.c.get(path)
        assert got.status_code == 200 and got.content[:3] == b"\xff\xd8\xff" and "immutable" in got.headers["cache-control"]
        edits = await api.ok("/api/staff/menu-edit", OWNER, add={"name": "Ketchup", "price": 65, "category": "extra", "photo": r["url"]})
        dish = next(i for i in edits["items"] if i["custom"])
        assert dish["photo"] == r["url"] and bot_of(h).menu.item(dish["id"]).photo == r["url"]
        # a new photo for it later
        r2 = await api.ok("/api/staff/dish-photo", OWNER, file=pics.data_url(pics.photo(2)))
        await api.ok("/api/staff/menu-edit", OWNER, item=dish["id"], photo=r2["url"])
        assert bot_of(h).menu.item(dish["id"]).photo == r2["url"]
        # not a picture, or not the owner: refused
        assert (await api.post("/api/staff/dish-photo", OWNER, file="data:image/jpeg;base64,aGVsbG8=")).status_code == 400
        assert (await api.post("/api/staff/dish-photo", ADMIN, file=pics.data_url(pics.photo()))).status_code == 403
        assert (await api.c.get("/app/dish/../../etc.jpg")).status_code == 404


async def test_a_phone_photo_for_a_website_dish(tmp_path):
    from tests import receipt_pics as pics
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, SafeApi(h) as api:
        await setup_team(h, api)
        url = (await api.ok("/api/staff/dish-photo", OWNER, file=pics.data_url(pics.photo())))["url"]
        edits = await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", photo=url)
        x = next(i for i in edits["items"] if i["id"] == "burger-3")
        assert x["photo"] == url and x["own_photo"] and bot_of(h).menu.item("burger-3").photo == url
        edits = await api.ok("/api/staff/menu-edit", OWNER, item="burger-3", photo="")
        assert bot_of(h).menu.item("burger-3").photo == bot_of(h).source.menu.item("burger-3").photo
        assert not next(i for i in edits["items"] if i["id"] == "burger-3")["own_photo"]

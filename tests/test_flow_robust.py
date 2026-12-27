"""The order flow when things go wrong: wrong people tapping buttons, two riders at once, wrong codes,
riders leaving, late-night closing, Chapa hiccups, spreadsheet tricks, huge or rapid requests."""
from __future__ import annotations

import asyncio
import calendar
import time

import db
from ops import csv_safe
from tests.test_flow import CUSTOMER, STAFF_CHAT
from tests.test_ops import bot_of
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, RIDER2, STRANGER, Api, place_delivery, setup_team, team_harness
from webapp import RateLimiter


async def group_tap(h, user: dict, data: str, o) -> str:
    """Tap a button on the order's card in the staff group; returns the alert text (if any)."""
    before = len(h.fake.calls)
    await h._process({"update_id": 7000 + len(h.fake.calls), "callback_query": {
        "id": f"g{len(h.fake.calls)}", "from": user, "chat_instance": "ci", "data": data,
        "message": h.fake._message(STAFF_CHAT, o.kitchen_msg_id, "card", None)}})
    answers = [p for a, p in h.fake.calls[before:] if a == "answerCallbackQuery"]
    return (answers[-1].get("text") or "") if answers else ""


async def out_for_delivery(h, api, rider=RIDER):
    await place_delivery(api)
    o = bot_of(h).store.latest_order(CUSTOMER["id"])
    # the new flow: the cashier sends it out, then a rider picks it up
    for who, action in ((ADMIN, "accept"), (COOK, "ready"), (ADMIN, "out"), (rider, "take")):
        await api.ok("/api/staff/action", who, id=o.id, action=action, eta=15)
    return bot_of(h).store.get_order(o.id)


async def test_group_buttons_need_a_team_role(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert "Only the GREEN HOUSE team" in await group_tap(h, STRANGER, f"k:acc:{o.id}:15", o)
        assert bot_of(h).store.get_order(o.id).status == db.NEW
        # the kitchen can't accept from the group either: the role counts, not the chat
        await group_tap(h, COOK, f"k:acc:{o.id}:15", o)
        assert bot_of(h).store.get_order(o.id).status == db.NEW
        # a rider can't skip the customer's code by tapping "Delivered" in the group
        o = await out_for_delivery(h, api)
        assert "staff app" in await group_tap(h, RIDER, f"k:done:{o.id}", o)
        assert bot_of(h).store.get_order(o.id).status == db.OUT_FOR_DELIVERY


async def test_two_riders_take_the_same_job_at_once(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert (await api.act(RIDER, o.id, "take")).status_code == 409   # not out yet: nothing to pick up
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        r1, r2 = await asyncio.gather(api.act(RIDER, o.id, "take"), api.act(RIDER2, o.id, "take"))
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        winner = RIDER["id"] if r1.status_code == 200 else RIDER2["id"]
        assert bot_of(h).store.get_order(o.id).rider_id == winner
        loser = r2 if r1.status_code == 200 else r1
        assert "took" in loser.json()["error"] or "already" in loser.json()["error"]


async def test_wrong_codes_lock_the_handover(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        o = await out_for_delivery(h, api)
        wrong = "0000" if o.drop_code != "0000" else "1111"
        for _ in range(5):
            r = await api.act(RIDER, o.id, "done", code=wrong)
            assert r.status_code == 409
        assert "last try" in r.json()["error"]
        assert "wrong handover code 5 times" in h.all_text(ADMIN["id"])
        # now even the right code doesn't work for the rider ...
        r = await api.act(RIDER, o.id, "done", code=o.drop_code)
        assert r.status_code == 409 and "Too many wrong codes" in r.json()["error"]
        assert h.all_text(ADMIN["id"]).count("wrong handover code") == 1
        # ... but a manager can finish it
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="done")
        assert bot_of(h).store.get_order(o.id).status == db.DELIVERED


async def test_reject_after_accept_tells_kitchen_and_rider(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="assign", rider=RIDER["id"])   # chosen ahead
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject")
        assert o.code in h.last(COOK["id"]).text and "top" in h.last(COOK["id"]).text.lower()
        assert o.code in h.last(RIDER["id"]).text


async def test_removing_a_rider(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        # out delivering: can't be removed yet
        o = await out_for_delivery(h, api)
        r = await api.post("/api/staff/remove", OWNER, id=RIDER["id"])
        assert r.status_code == 409 and "out delivering" in r.json()["error"]
        # delivered with cash: still holds the money
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        r = await api.post("/api/staff/remove", OWNER, id=RIDER["id"])
        assert r.status_code == 409 and "cash" in r.json()["error"]
        await api.ok("/api/staff/cash", ADMIN, rider=RIDER["id"])
        # a job the cashier gave them that hasn't left the shop goes back to nobody (the cashier sends it out)
        await place_delivery(api)
        o2 = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="accept", eta=15)
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="assign", rider=RIDER["id"])
        await api.ok("/api/staff/remove", OWNER, id=RIDER["id"])
        assert bot.store.get_order(o2.id).rider_id is None
        assert (await api.post("/api/staff/board", RIDER)).status_code == 403


async def test_board_stats_leave_out_cancelled_orders(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/cancel", CUSTOMER, id=o.id)
        bot_of(h).forget_board()
        stats = (await api.ok("/api/staff/board", ADMIN))["stats"]
        assert stats.get("new", 0) == 0 and stats.get("total", 0) == 0 and stats.get("sales", 0) == 0


async def test_nightly_summary_after_midnight(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "10:00", "close": "01:00"}})
        tz = bot.cfg.tz_offset_hours

        def at(day: int, hh: int, mm: int) -> float:
            return calendar.timegm((2026, 12, day, hh, mm, 0)) - tz * 3600

        due, day, start, end = bot.summary_window(at(18, 1, 30))
        assert due and day == "2026-12-18"  # keyed by the closing date ...
        assert start == at(17, 10, 0) and end == at(18, 1, 0) + 60  # ... covering the evening before
        assert not bot.summary_window(at(18, 1, 5))[0]    # too soon after closing
        assert not bot.summary_window(at(17, 20, 0))[0]   # still open
        assert not bot.summary_window(at(18, 6, 0))[0]    # far too late: wait for tomorrow
        # closing right at midnight
        await api.ok("/api/staff/rules", OWNER, rules={"hours": {"enabled": True, "open": "08:00", "close": "00:00"}})
        due, day, start, _ = bot.summary_window(at(18, 0, 20))
        assert due and day == "2026-12-18" and start == at(17, 8, 0)


async def test_chapa_order_that_fails_to_save_is_retried(tmp_path, monkeypatch):
    import chapa
    state = {}

    async def initialize(self, **kw):
        state["init"] = kw
        return "https://checkout.chapa.co/checkout/payment/abc"

    async def verify(self, tx_ref):
        return {"status": "success", "amount": f"{state['init']['amount_cents'] / 100:.2f}", "currency": "ETB",
                "tx_ref": tx_ref}

    monkeypatch.setattr(chapa.Chapa, "initialize", initialize)
    monkeypatch.setattr(chapa.Chapa, "verify", verify)
    async with team_harness(tmp_path, chapa_secret_key="CHASECK_TEST-x", chapa_webhook_secret="hush",
                            webhook_url="https://gh.example") as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        res = await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="chapa")
        tx = res["tx_ref"]
        real = bot._order_from_payment
        calls = []

        def broken(*a, **kw):
            calls.append(1)
            raise RuntimeError("database hiccup")

        monkeypatch.setattr(bot, "_order_from_payment", broken)
        assert (await bot.complete_chapa(tx))["status"] == "pending"
        assert len(calls) == 1  # tried once, no retry loop
        assert bot.store.payment(tx)["status"] in ("pending", "failed")  # released for the next check
        assert "could not be saved" in h.all_text(ADMIN["id"])
        assert bot.store.latest_order(CUSTOMER["id"]) is None
        monkeypatch.setattr(bot, "_order_from_payment", real)
        done = await bot.complete_chapa(tx)
        o = bot.store.latest_order(CUSTOMER["id"])
        assert done["status"] == "paid" and o and o.paid and o.items
        assert (await bot.complete_chapa(tx))["order_id"] == o.id
        assert len(bot.store.orders_for_user(CUSTOMER["id"], 10)) == 1


async def test_csv_cells_cannot_be_formulas(tmp_path):
    assert csv_safe("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert csv_safe("+251911") == "'+251911" and csv_safe("@x") == "'@x" and csv_safe("-1") == "'-1"
    assert csv_safe("Abel") == "Abel" and csv_safe(12.5) == 12.5
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api, address="=cmd|' /C calc'!A0")
        text = bot_of(h).csv_bytes(1).decode("utf-8-sig")
        assert "'=cmd" in text and ",=cmd" not in text


async def test_huge_bodies_are_refused(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        r = await api.c.post("/api/quote", content=b"{" + b" " * (2 << 20) + b"}",
                             headers={"content-type": "application/json"})
        assert r.status_code == 413
        r = await api.c.post("/api/quote", content=b"[1, 2", headers={"content-type": "application/json"})
        assert r.status_code in (400, 401)


async def test_rapid_requests_are_slowed_down(tmp_path):
    limiter = RateLimiter({"default": (3, 1.0)})
    now = 1000.0
    assert [limiter.allow(1, "x", now) for _ in range(4)] == [True, True, True, False]
    assert limiter.allow(2, "x", now)  # per person
    assert limiter.allow(1, "x", now + 1.5)  # refills
    async with team_harness(tmp_path) as h, Api(h) as api:
        codes = []
        for _ in range(12):
            r = await api.post("/api/order", CUSTOMER, cart={}, fulfillment="pickup")
            codes.append(r.status_code)
        assert 429 in codes and codes.index(429) >= 10
        assert "error" in r.json()

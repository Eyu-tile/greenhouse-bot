"""Speed and reliability guards: shared boards stay correct, slow senders can't block uploads, writes aren't
sent twice, timed jobs run on one instance, and shutdown stops long jobs where they can carry on."""
from __future__ import annotations

import asyncio
import dataclasses
import json

import httpx
import pytest

import db
import turso
import webapp
from tests.test_db_robust import _client, _ok_body
from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, TOKEN, Api, place_delivery, setup_team, team_harness
from tests.test_takers import JPEG


def bot_of(h):
    return h.app.bot_data["restaurant_bot"]


async def test_a_shared_board_shows_every_change_at_once(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        first = await api.ok("/api/staff/board", ADMIN)
        await place_delivery(api)
        o = {"id": bot_of(h).store.latest_order(CUSTOMER["id"]).id}
        b = await api.ok("/api/staff/board", ADMIN)            # a new order: seen at once
        assert o["id"] in [x["id"] for x in b["orders"]] and b["v"] != first["v"]
        bot.store.set_setting("sold_out", json.dumps(["burger-3"]))   # a change that isn't an order
        assert (await api.ok("/api/staff/board", ADMIN))["sold_out"] == ["burger-3"]
        await api.ok("/api/staff/action", ADMIN, id=o["id"], action="accept", eta=15)
        cook = await api.ok("/api/staff/board", COOK)
        assert [x for x in cook["orders"] if x["id"] == o["id"]][0]["status"] == "accepted"
        assert "phone" not in json.dumps(cook["orders"])      # the kitchen's board is still the kitchen's
        # the same board, compressed once, for anyone else in the job
        r = await api.c.post("/api/staff/board", json={}, headers={
            "X-Init-Data": webapp.sign_init_data(ADMIN, TOKEN), "Accept-Encoding": "gzip"})
        assert r.headers["content-encoding"] == "gzip" and r.json()["orders"]


async def test_a_rider_sees_only_their_own_board(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = {"id": bot_of(h).store.latest_order(CUSTOMER["id"]).id}
        await api.ok("/api/staff/action", ADMIN, id=o["id"], action="accept", eta=15)
        # still in the kitchen: nothing on the rider's board yet
        assert (await api.ok("/api/staff/board", RIDER))["orders"] == []
        await api.ok("/api/staff/action", ADMIN, id=o["id"], action="ready")
        assert (await api.ok("/api/staff/board", RIDER))["orders"] == []
        await api.ok("/api/staff/action", ADMIN, id=o["id"], action="out")
        await api.ok("/api/staff/action", RIDER, id=o["id"], action="take")
        mine = await api.ok("/api/staff/board", RIDER)
        assert [x["id"] for x in mine["orders"]] == [o["id"]] and mine["orders"][0]["phone"]
        from tests.test_staff import RIDER2
        other = await api.ok("/api/staff/board", RIDER2)
        assert o["id"] not in [x["id"] for x in other["orders"]]


async def test_a_slow_upload_is_cut_off(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "UPLOAD_READ_SECONDS", 0.3)
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="tr:0")

        async def trickle():
            yield b'{"file": "'
            await asyncio.sleep(1)
            yield b'"}'
        init = webapp.sign_init_data(CUSTOMER, TOKEN)
        r = await api.c.post("/api/receipt", content=trickle(), headers={"X-Init-Data": init,
                                                                       "Content-Type": "application/json"})
        assert r.status_code == 408
        # and the next one goes through as usual
        await api.ok("/api/receipt", CUSTOMER, file=JPEG)


async def test_an_unreadable_receipt_is_marked_not_checked(tmp_path):
    async with team_harness(tmp_path) as h:
        bot = bot_of(h)
        some = dataclasses.replace(_blank_order(), receipt_file="photo-id", receipt_check="")
        assert bot._receipt_note(some) == "⚠️ not checked"
        assert bot._receipt_note(dataclasses.replace(some, receipt_file="")) == ""


def _blank_order():
    kw = {}
    for f in dataclasses.fields(db.Order):
        if f.default is not dataclasses.MISSING:
            continue
        if f.default_factory is not dataclasses.MISSING:
            continue
        kw[f.name] = 0 if f.type in ("int", "float", "int | None", "float | None") else ""
    kw.update(cart={}, paid=False)
    return db.Order(**kw)


async def test_timed_jobs_run_on_one_instance_only(tmp_path, monkeypatch):
    async with team_harness(tmp_path) as h:
        bot = bot_of(h)
        ran = []
        monkeypatch.setattr(bot, "_watch_orders", lambda ctx: ran.append(1) or asyncio.sleep(0))
        monkeypatch.setattr(db.Store, "primary", property(lambda s: False))
        await bot.watchdog(bot.ctx)
        assert ran == []
        monkeypatch.setattr(db.Store, "primary", property(lambda s: True))
        await bot.watchdog(bot.ctx)
        assert ran == [1]


async def test_the_owner_hears_about_changes_the_database_refused(tmp_path, monkeypatch):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        monkeypatch.setattr(bot.store, "lost_writes", lambda: 2)
        await bot._watch_lost(bot.ctx)
        await bot._watch_lost(bot.ctx)   # once, not every minute
        notes = [x for x in h.fake.texts(OWNER["id"]) if "could not be saved" in x]
        assert len(notes) == 1 and "2 change(s)" in notes[0]


async def test_offer_messages_stop_at_shutdown_and_carry_on_later(tmp_path):
    async with team_harness(tmp_path) as h:
        bot = bot_of(h)
        bot._save_json("broadcast", {"ann_id": "x", "after": 0, "sent": 0, "failed": 0, "done": False, "by": 1})
        bot.__dict__["_stopping"] = True
        await bot._resume_broadcast(bot.ctx)    # nothing new starts while stopping
        assert bot.__dict__.get("_broadcast_task") is None
        await bot.daily_tick()                  # nor the daily message
        assert getattr(bot, "_daily_task", None) is None


def test_a_write_is_not_sent_again_after_a_gateway_timeout(monkeypatch):
    monkeypatch.setattr(turso.time, "sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(504) if len(calls) == 1 else httpx.Response(200, json=_ok_body())
    t = _client(handler)
    with pytest.raises(httpx.HTTPStatusError):
        t.execute_many([("UPDATE orders SET code_fails = code_fails + 1 WHERE id = ?", (1,))])
    assert len(calls) == 1          # (it may have run: not sent twice)
    calls.clear()
    t.execute("SELECT 1", ())       # a read is asked again
    assert len(calls) == 2


async def test_an_off_duty_rider_cant_take_a_job_from_the_staff_group(tmp_path):
    from staff import ActionError
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await place_delivery(api)
        o = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        me = {"id": RIDER["id"], "role": "rider", "name": "Dawit"}
        with pytest.raises(ActionError):   # still at the counter: the cashier sends it out, not the rider
            await bot.change_order(o.id, "out", me, from_group=True)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        bot.set_duty(RIDER["id"], False)
        with pytest.raises(ActionError, match="On duty"):
            await bot.change_order(o.id, "take", me, from_group=True)
        bot.set_duty(RIDER["id"], True)
        assert (await bot.change_order(o.id, "take", me, from_group=True)).rider_id == RIDER["id"]


async def test_shutting_down_answers_waiting_phones_at_once():
    """At a deploy the old instance answers every held long poll right away (the phone asks again and
    reaches the new one) instead of cutting it off; new polls aren't held either."""
    import asyncio
    import time as _time
    from watch import Watch
    w = Watch()
    since = w.version(7)
    t0 = _time.monotonic()
    held = asyncio.ensure_future(w.wait(7, since, 20))
    await asyncio.sleep(0.1)
    assert not held.done()
    w.stop()
    await asyncio.wait_for(held, 1)
    await asyncio.wait_for(w.wait(7, since, 20), 1)   # a new one comes straight back
    assert _time.monotonic() - t0 < 1.5

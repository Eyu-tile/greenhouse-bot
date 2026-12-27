"""One test per problem the full logic review found (and that is now fixed)."""
from __future__ import annotations

import asyncio

import db
from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, Api, place_delivery, setup_team, team_harness
from tests.test_takers import JPEG, OPER, WAIT, crew, phone_order


async def test_a_transfer_phone_order_cant_be_accepted_without_a_receipt(tmp_path):
    """Accepting it used to mark it paid with nothing checked: the rider was told 'nothing to collect'."""
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        r = await api.ok("/api/staff/order", OPER, **phone_order(payment="tr:0", fulfillment="pickup", address=""))
        oid = r["order"]["id"]
        bad = await api.act(OWNER, oid, "accept", eta=20)   # (even the owner, who may skip the operator)
        assert bad.status_code == 409 and "no receipt" in bad.json()["error"]
        o = store.get_order(oid)
        assert o.status == db.NEW and not o.paid
        await api.ok("/api/staff/attach", OPER, id=oid, file=JPEG)
        await api.ok("/api/staff/action", OWNER, id=oid, action="accept", eta=20)   # with a receipt: fine


async def test_one_screenshot_attached_to_two_phone_orders_is_flagged(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        ids = []
        for k in ("a", "b"):
            r = await api.ok("/api/staff/order", OPER, **phone_order(payment="tr:0", fulfillment="pickup", address="",
                                                                    order_key="same-" + k))
            ids.append(r["order"]["id"])
            await api.ok("/api/staff/attach", OPER, id=ids[-1], file=JPEG)
        assert "|same:" not in store.get_order(ids[0]).receipt_check
        assert f"|same:{ids[0]}" in store.get_order(ids[1]).receipt_check


async def test_customer_tracker_keeps_dish_prices(tmp_path):
    """The kitchen's view drops money; the customer's own tracker must not ('ETB NaN')."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert all(isinstance(line.get("total"), int) for line in mine["lines"])
        k = (await api.ok("/api/staff/board", COOK))["orders"]
        assert all("total" not in line for o in k for line in o["lines"])


async def test_rejected_job_leaves_the_riders_list(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="assign", rider=RIDER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        assert o.id in [x["id"] for x in (await api.ok("/api/staff/board", RIDER))["orders"]]
        store.update_order(o.id, status=db.CANCELLED)
        assert o.id not in [x["id"] for x in (await api.ok("/api/staff/board", RIDER))["orders"]]


async def test_board_sales_count_only_accepted_orders(tmp_path):
    """Like the report: an order waiting for an answer isn't a sale yet."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        stats = (await api.ok("/api/staff/board", ADMIN))["stats"]
        assert stats["orders"] == 1 and stats["sales"] == 0
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        assert (await api.ok("/api/staff/board", ADMIN))["stats"]["sales"] == o.total


async def test_a_staff_order_key_never_returns_someone_elses_order(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        await api.ok("/api/staff/order", OPER, **phone_order(order_key="shared"))
        r = await api.post("/api/staff/order", OWNER, **phone_order(order_key="shared", name="Other"))
        assert r.status_code == 400 and "Abebe" not in r.text


async def test_phone_order_refuses_a_total_the_caller_wasnt_told(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        q = await api.ok("/api/staff/quote", OPER, cart={"burger-3": 2}, fulfillment="pickup")
        bad = await api.post("/api/staff/order", OPER, **phone_order(fulfillment="pickup", address="", expect_total=1,
                                                                      order_key="x-1"))
        assert bad.status_code == 400 and "total is now" in bad.json()["error"]
        await api.ok("/api/staff/order", OPER, **phone_order(fulfillment="pickup", address="", expect_total=q["total"],
                                                             order_key="x-2"))


async def test_no_riders_on_the_team_the_cashier_can_finish_the_delivery(tmp_path, monkeypatch):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = h.app.bot_data["restaurant_bot"]
        store = bot.store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")   # no rider needed to mark it ready
        assert store.get_order(o.id).status == db.READY
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        r = await api.act(ADMIN, o.id, "done")   # riders on the team: one of them brings it and marks it
        assert r.status_code == 409 and "Only the rider" in r.json()["error"]
        real = bot.ids_with_role
        monkeypatch.setattr(bot, "ids_with_role", lambda *roles: [] if roles == ("rider",) else real(*roles))
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="done")   # none: the shop delivers it
        done = store.get_order(o.id)
        assert done.status == db.DELIVERED and done.confirmed_by   # finished by the cashier = confirmed too


async def test_alarm_flags_from_an_old_copy_are_kept(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = h.app.bot_data["restaurant_bot"]
        await place_delivery(api)
        old = bot.store.latest_order(CUSTOMER["id"])
        bot._mark(old, "near")
        bot._mark(old, "overdue")   # the watchdog's copy from before "near"
        assert set(bot.store.get_order(old.id).alarms.split(",")) == {"near", "overdue"}


async def test_a_rider_leaving_doesnt_clear_a_job_given_to_someone_else(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = h.app.bot_data["restaurant_bot"]
        store = bot.store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        store.update_order_if(o.id, (o.status, db.ACCEPTED), rider_id=RIDER["id"], rider_name="R")
        stale = store.get_order(o.id)
        store.update_order(o.id, rider_id=4242, rider_name="Other")   # the cashier gave it to someone else meanwhile
        real_jobs = bot.active_jobs
        bot.active_jobs = lambda rider_id: [stale]   # the list read before the cashier's change
        try:
            await bot.release_rider_jobs(RIDER["id"])
        finally:
            bot.active_jobs = real_jobs
        assert store.get_order(o.id).rider_id == 4242


async def test_waiter_and_owner_take_modes_are_separate(tmp_path):
    """A table order is always cash, whatever the last phone order used."""
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        r = await api.ok("/api/staff/order", WAIT, kind="table", cart={"burger-3": 1}, table="3", payment="tr:0",
                         order_key="t-9")
        assert store.get_order(r["order"]["id"]).payment == "cash"
        await asyncio.sleep(0)

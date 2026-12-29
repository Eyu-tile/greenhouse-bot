"""The operator checks every transfer payment first; the cashier gets the order once it's approved.
Cash, Chapa and table orders go straight to the cashier, and so does everything while no operator is on duty."""
from __future__ import annotations

import asyncio
import dataclasses
import time

from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, COOK, OWNER, Api, place_delivery, setup_team, team_harness
from tests.test_takers import JPEG, OPER, WAIT, crew, verify


def bot_of(h):
    return h.app.bot_data["restaurant_bot"]


async def transfer_order(api, store):
    await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="tr:0")
    await api.ok("/api/receipt", CUSTOMER, file=JPEG)
    await asyncio.sleep(0.05)
    return store.latest_order(CUSTOMER["id"])


def card(board, oid):
    return next(x for x in board["orders"] if x["id"] == oid)


async def test_the_cashier_gets_a_transfer_only_after_the_operator_approves_it(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = bot_of(h).store
        o = await transfer_order(api, store)
        # the operator hears about it; the cashier doesn't yet, and the kitchen doesn't see it at all
        assert "New order to check" in h.all_text(OPER["id"])
        assert o.code not in h.all_text(ADMIN["id"])
        assert o.id not in [x["id"] for x in (await api.ok("/api/staff/board", COOK))["orders"]]
        b = await api.ok("/api/staff/board", ADMIN)
        assert card(b, o.id)["with_operator"] and b["stats"]["new"] == 0 and b["stats"]["with_operator"] == 1
        # the cashier can't check or accept it meanwhile (the owner could)
        for action in ("receipt_ok", "accept"):
            r = await api.act(ADMIN, o.id, action, eta=15)
            assert r.status_code == 409 and "operator is checking" in r.json()["error"]
        # the operator can't approve before opening the receipt and tapping VERIFIED inside it
        r = await api.act(OPER, o.id, "receipt_ok")
        assert r.status_code == 409 and "Verify the receipt first" in r.json()["error"]
        r = await api.act(OPER, o.id, "verify")               # not opened yet: VERIFIED is refused too
        assert r.status_code == 409 and "Open the receipt first" in r.json()["error"]
        assert card(await api.ok("/api/staff/board", OPER), o.id)["verified"] is False
        assert (await api.post("/api/staff/receipt", OPER, id=o.id)).status_code == 200
        r = await api.act(OPER, o.id, "receipt_ok")            # opened, but VERIFIED not tapped yet
        assert r.status_code == 409 and "Verify the receipt first" in r.json()["error"]
        await api.ok("/api/staff/action", OPER, id=o.id, action="verify")
        assert card(await api.ok("/api/staff/board", OPER), o.id)["verified"] is True
        assert not store.get_order(o.id).paid                  # verifying alone passes nothing on
        # approved: the customer hears the payment arrived, the cashier gets it with accept buttons
        await api.ok("/api/staff/action", OPER, id=o.id, action="receipt_ok")
        await asyncio.sleep(0.05)
        o = store.get_order(o.id)
        assert o.paid and o.receipt_ok_by == "Hana" and o.receipt_ok_at and o.status == "new"
        assert "We got your payment" in h.all_text()
        assert "Approved</b> by Hana" in h.last(ADMIN["id"]).text and "15 min" in str(h.last(ADMIN["id"]).markup)
        b = await api.ok("/api/staff/board", ADMIN)
        assert not card(b, o.id)["with_operator"] and b["stats"]["new"] == 1
        assert o.id in [x["id"] for x in (await api.ok("/api/staff/board", COOK))["orders"]]
        # accepted: "payment confirmed" isn't said twice
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        await asyncio.sleep(0.05)
        assert "kitchen has your order" in h.last().text and "Payment confirmed" not in h.last().text


async def test_the_operator_can_still_say_no_and_the_cashier_can_reject(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = bot_of(h).store
        o = await transfer_order(api, store)
        r = await api.post("/api/staff/action", ADMIN, id=o.id, action="reject", reason="sold_out")
        assert r.status_code == 200 and store.get_order(o.id).status == "rejected"   # e.g. sold out


async def test_the_operator_passes_a_customers_cash_order_to_the_cashier(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = bot_of(h).store
        await place_delivery(api)   # cash, placed by the customer
        o = store.latest_order(CUSTOMER["id"])
        await asyncio.sleep(0.05)
        assert "New cash order to check" in h.all_text(OPER["id"]) and o.code not in h.all_text(ADMIN["id"])
        assert o.id not in [x["id"] for x in (await api.ok("/api/staff/board", COOK))["orders"]]
        ob = await api.ok("/api/staff/board", OPER)
        assert card(ob, o.id)["to_pass"] and ob["stats"]["to_check"] == 1
        b = await api.ok("/api/staff/board", ADMIN)
        assert card(b, o.id)["with_operator"] and b["stats"]["new"] == 0
        r = await api.act(ADMIN, o.id, "accept", eta=15)
        assert r.status_code == 409 and "operator is checking" in r.json()["error"]
        # receipt_ok is for transfers only; the operator passes it
        assert (await api.act(OPER, o.id, "receipt_ok")).status_code == 409
        await api.ok("/api/staff/action", OPER, id=o.id, action="pass")
        await asyncio.sleep(0.05)
        o = store.get_order(o.id)
        assert not o.paid and o.receipt_ok_by == "Hana" and o.status == "new"   # the cash isn't in yet
        assert "Passed</b> by Hana" in h.last(ADMIN["id"]).text and "15 min" in str(h.last(ADMIN["id"]).markup)
        assert (await api.act(OPER, o.id, "pass")).status_code == 409   # once only
        b = await api.ok("/api/staff/board", ADMIN)
        assert not card(b, o.id)["with_operator"] and b["stats"]["new"] == 1
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert not store.get_order(o.id).paid


async def test_the_operator_can_turn_down_a_fake_cash_order(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = bot_of(h).store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", OPER, id=o.id, action="reject", reason="rr:busy")
        assert store.get_order(o.id).status == "rejected"


async def test_team_orders_and_online_payments_skip_the_operator(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = bot_of(h).store
        t = await api.ok("/api/staff/order", WAIT, kind="table", cart={"burger-1": 1}, table="2", order_key="t-9")
        p = await api.ok("/api/staff/order", OPER, kind="phone", cart={"burger-1": 1}, fulfillment="pickup",
                         name="Abebe", phone="0912345678", payment="cash", order_key="p-9")
        b = await api.ok("/api/staff/board", ADMIN)
        for r in (t, p):
            assert not card(b, r["order"]["id"])["with_operator"]
            await api.ok("/api/staff/action", ADMIN, id=r["order"]["id"], action="accept", eta=15)
        # (a card or Chapa payment is paid already: the same rule, no operator)
        o = store.get_order(p["order"]["id"])
        assert not bot_of(h).to_check(dataclasses.replace(o, status="new", payment="chapa", source=""))


async def test_an_order_stays_with_the_operator_however_long_it_waits(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        bot = bot_of(h)
        await place_delivery(api)   # cash
        cash = bot.store.latest_order(CUSTOMER["id"])
        o = await transfer_order(api, bot.store)
        for x in (cash, o):
            bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 30 * 60, x.id))
        await bot.watchdog(bot.ctx)
        # the operator is reminded, the owner hears; the cashier still can't take it
        assert "Please check it now" in h.all_text(OPER["id"]) and "hasn't checked" in h.all_text(OWNER["id"])
        assert "Still waiting" not in h.all_text(ADMIN["id"])
        await bot.watchdog(bot.ctx)   # once only
        assert h.all_text(OPER["id"]).count("Please check it now") == 2
        b = await api.ok("/api/staff/board", ADMIN)
        for x in (cash, o):
            assert card(b, x.id)["with_operator"]
            r = await api.act(ADMIN, x.id, "accept", eta=15)
            assert r.status_code == 409 and "operator is checking" in r.json()["error"]
        await api.ok("/api/staff/action", OPER, id=cash.id, action="pass")
        await verify(api, OPER, o.id)
        await api.ok("/api/staff/action", OPER, id=o.id, action="receipt_ok")
        for x in (cash, o):
            await api.ok("/api/staff/action", ADMIN, id=x.id, action="accept", eta=15)


async def test_operators_have_no_duty_switch(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        assert (await api.post("/api/staff/duty", OPER, on=False)).status_code in (401, 403)
        await h.say("/duty", user=OPER)
        assert "for riders" in h.last(OPER["id"]).text
        o = await transfer_order(api, bot_of(h).store)
        assert "New order to check" in h.all_text(OPER["id"])
        assert card(await api.ok("/api/staff/board", ADMIN), o.id)["with_operator"]


async def test_a_team_without_an_operator_leaves_it_to_the_cashier(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await setup_team(h, api)   # (no operator on this team)
        store = bot_of(h).store
        o = await transfer_order(api, store)
        assert not card(await api.ok("/api/staff/board", ADMIN), o.id)["with_operator"]
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="receipt_ok")
        await place_delivery(api)
        cash = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=cash.id, action="accept", eta=15)


async def test_the_cashiers_reminder_counts_from_the_approval(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        bot = bot_of(h)
        o = await transfer_order(api, bot.store)
        bot.store._q("UPDATE orders SET created_at = ? WHERE id = ?", (time.time() - 4 * 60, o.id))
        await verify(api, OPER, o.id)
        await api.ok("/api/staff/action", OPER, id=o.id, action="receipt_ok")
        await bot.watchdog(bot.ctx)
        assert "Still waiting" not in h.all_text(ADMIN["id"])   # approved just now
        bot.store._q("UPDATE orders SET receipt_ok_at = ? WHERE id = ?", (time.time() - 4 * 60, o.id))
        await bot.watchdog(bot.ctx)
        assert "Still waiting" in h.all_text(ADMIN["id"])


async def test_the_operator_alarm_is_a_shop_rule(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        r = await api.ok("/api/staff/rules", OWNER, rules={"alarms": {"operator_min": 8}})
        assert r["rules"]["alarms"]["operator_min"] == 8 and r["rules"]["alarms"]["new_min"] == 3
        assert (await api.post("/api/staff/rules", OWNER, rules={"alarms": {"operator_min": 0}})).status_code == 400


async def test_a_new_receipt_must_be_verified_again(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        bot = bot_of(h)
        o = await transfer_order(api, bot.store)
        await verify(api, OPER, o.id)
        assert bot.receipt_mark(o.id, OPER["id"]) == "verified"
        bot.receipt_replaced(o.id)            # the customer sent another screenshot
        r = await api.act(OPER, o.id, "receipt_ok")
        assert r.status_code == 409 and "Verify the receipt first" in r.json()["error"]
        # opening it again doesn't undo a verification, and the cashier never needs one
        await verify(api, OPER, o.id)
        bot.receipt_opened(o.id, OPER["id"])
        assert bot.receipt_mark(o.id, OPER["id"]) == "verified"

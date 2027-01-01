"""Orders the team puts in for someone: the operator on the phone, a waiter at a table. Plus the operator
checking receipts, and the cashier having to choose a rider before a delivery is marked ready."""
from __future__ import annotations

import asyncio

from tests import receipt_pics as pics
from tests.test_flow import CUSTOMER
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, RIDER2, Api, join, place_delivery, setup_team, team_harness

OPER = {"id": 5011, "is_bot": False, "first_name": "Hana"}
WAIT = {"id": 5012, "is_bot": False, "first_name": "Lidya"}
JPEG = pics.data_url(pics.telebirr())


async def verify(api, user: dict, order_id: int) -> None:
    """The operator opens the receipt in the app and taps VERIFIED inside it (APPROVE works only after)."""
    r = await api.post("/api/staff/receipt", user, id=order_id)
    assert r.status_code == 200, r.text
    await api.ok("/api/staff/action", user, id=order_id, action="verify")


async def crew(h, api):
    await setup_team(h, api)
    await join(h, api, OWNER, OPER, "operator")
    await join(h, api, OWNER, WAIT, "waiter")


def phone_order(**kw):
    return {"kind": "phone", "cart": {"burger-3": 2}, "fulfillment": "delivery", "name": "Abebe", "phone": "0912345678",
            "address": "Near the stadium", "payment": "cash", "notes": "no onion", "order_key": "k-1", **kw}


async def test_operator_takes_a_phone_order_for_the_cashier(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        before = len(h.fake.calls)
        r = await api.ok("/api/staff/order", OPER, **phone_order())
        o = store.get_order(r["order"]["id"])
        assert (o.source, o.taken_by, o.taken_by_name, o.user_id, o.chat_id) == ("operator", OPER["id"], "Hana", 0, 0)
        assert o.customer_name == "Abebe" and o.phone == "0912345678" and o.status == "new"
        # sending it again after a timeout doesn't make a second one
        again = await api.ok("/api/staff/order", OPER, **phone_order())
        assert again["order"]["id"] == o.id
        await asyncio.sleep(0.05)
        # no customer chat to message: nothing goes to chat 0
        assert not [p for a, p in h.fake.calls[before:] if isinstance(p, dict) and p.get("chat_id") in (0, "0")]
        # the cashier sees it, and where it came from
        card = next(x for x in (await api.ok("/api/staff/board", ADMIN))["orders"] if x["id"] == o.id)
        assert card["source"] == "operator" and card["taken_by_name"] == "Hana"
        assert "Phone order" in h.all_text(ADMIN["id"]) and "taken by Hana (Operator)" in h.all_text(ADMIN["id"])
        # the kitchen sees where it came from, not the caller's phone
        k = next(x for x in (await api.ok("/api/staff/board", COOK))["orders"] if x["id"] == o.id)
        assert k["source"] == "operator" and "phone" not in k
        # the operator follows their own phone orders
        mine = await api.ok("/api/staff/board", OPER)
        assert [x["id"] for x in mine["orders"]] == [o.id] and mine["stats"]["taken"] == 1
        # the operator can't accept or cook it
        assert (await api.act(OPER, o.id, "accept", eta=20)).status_code == 409
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        # nobody to block
        assert (await api.post("/api/staff/block", ADMIN, id=0, block=True)).status_code == 400
        # the report counts it under the operator
        rep = await api.ok("/api/staff/report", OWNER, days=1)
        assert rep["sources"]["operator"]["orders"] == 1


async def test_phone_order_needs_the_callers_details(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        bad = await api.post("/api/staff/order", OPER, **phone_order(phone="12", order_key="k-2"))
        assert bad.status_code == 400 and "phone number" in bad.json()["error"]
        bad = await api.post("/api/staff/order", OPER, **phone_order(address="", order_key="k-3"))
        assert bad.status_code == 400 and "address" in bad.json()["error"]
        # only the people who take orders can
        for who in (COOK, RIDER, CUSTOMER):
            assert (await api.post("/api/staff/order", who, **phone_order(order_key="k-4"))).status_code in (401, 403)
        q = await api.ok("/api/staff/quote", OPER, cart={"burger-3": 1}, fulfillment="pickup")
        assert q["total"] == q["subtotal"] + sum(x["total"] for x in q["pack"])


async def test_waiter_table_order_is_served_at_the_table(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        r = await api.ok("/api/staff/order", WAIT, kind="table", cart={"burger-3": 1}, table="7", order_key="t-1",
                         fulfillment="delivery", payment="tr:0")   # the waiter can't make it a delivery or a transfer
        o = store.get_order(r["order"]["id"])
        assert (o.fulfillment, o.table_no, o.source, o.payment, o.delivery_fee, o.pack) == ("dinein", "7", "waiter", "cash", 0, [])
        assert o.customer_name == "Table 7" and o.total == o.subtotal
        q = await api.ok("/api/staff/quote", WAIT, cart={"burger-3": 1}, fulfillment="dinein")
        assert q["pack"] == [] and q["fee"] == 0
        assert (await api.post("/api/staff/order", WAIT, kind="table", cart={"burger-3": 1}, order_key="t-2")).status_code == 400
        # the waiter can't serve it before it's cooked
        assert (await api.act(WAIT, o.id, "done")).status_code == 409
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=10)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")   # no rider needed at a table
        await asyncio.sleep(0.05)
        assert "table 7" in h.all_text(WAIT["id"]) and "ready" in h.all_text(WAIT["id"]).lower()
        await api.ok("/api/staff/action", WAIT, id=o.id, action="done")
        assert store.get_order(o.id).status == "delivered"
        # the operator never sees table orders; the waiter sees only theirs
        assert (await api.ok("/api/staff/board", OPER))["orders"] == []
        await place_delivery(api)
        assert [x["id"] for x in (await api.ok("/api/staff/board", WAIT))["orders"]] == [o.id]


async def test_operator_checks_every_receipt(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="tr:0")
        await api.ok("/api/receipt", CUSTOMER, file=JPEG)   # the order is made when the receipt comes in
        o = store.latest_order(CUSTOMER["id"])
        await asyncio.sleep(0.05)
        assert "Check the receipt" in " ".join(h.labels(OPER["id"])) or "receipt" in h.all_text(OPER["id"]).lower()
        board = await api.ok("/api/staff/board", OPER)
        assert [x["id"] for x in board["orders"]] == [o.id] and board["stats"]["to_check"] == 1
        assert (await api.post("/api/staff/receipt", OPER, id=o.id)).status_code == 200
        assert "New order" not in h.all_text(ADMIN["id"])   # the cashier hears once it's approved
        # the operator can't accept the order itself
        assert (await api.act(OPER, o.id, "accept", eta=15)).status_code == 409
        await verify(api, OPER, o.id)
        await api.ok("/api/staff/action", OPER, id=o.id, action="receipt_ok")
        o = store.get_order(o.id)
        assert o.paid and o.receipt_ok_by == "Hana" and o.status == "new"   # the cashier still accepts it
        await asyncio.sleep(0.05)
        assert "Approved</b> by Hana" in h.all_text(ADMIN["id"])
        card = next(x for x in (await api.ok("/api/staff/board", ADMIN))["orders"] if x["id"] == o.id)
        assert card["paid"] and card["receipt_ok_by"] == "Hana"
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)


async def test_operator_rejects_a_bad_receipt_but_nothing_else(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        await place_delivery(api)   # cash: once the operator passed it on, it's not theirs to reject
        cash = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", OPER, id=cash.id, action="pass")
        assert (await api.act(OPER, cash.id, "reject", reason="rr:busy")).status_code == 409
        await api.ok("/api/staff/action", ADMIN, id=cash.id, action="reject", reason="rr:busy")
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="tr:0")
        await api.ok("/api/receipt", CUSTOMER, file=JPEG)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", OPER, id=o.id, action="reject", reason="rr:receipt_bad")
        assert store.get_order(o.id).status == "rejected"


async def test_operator_adds_the_receipt_a_caller_sent(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        r = await api.ok("/api/staff/order", OPER, **phone_order(payment="tr:0", fulfillment="pickup", address=""))
        o = store.get_order(r["order"]["id"])
        assert o.payment.startswith("transfer") and not o.receipt_file
        assert (await api.act(OPER, o.id, "receipt_ok")).status_code == 409   # nothing to check yet
        res = await api.ok("/api/staff/attach", OPER, id=o.id, file=JPEG)
        assert next(x for x in res["board"]["orders"] if x["id"] == o.id)["has_receipt"]
        assert store.get_order(o.id).receipt_file
        await verify(api, OPER, o.id)
        await api.ok("/api/staff/action", OPER, id=o.id, action="receipt_ok")
        assert store.get_order(o.id).paid
        # not on someone else's order, nor once it's paid
        assert (await api.post("/api/staff/attach", OPER, id=o.id, file=JPEG)).status_code == 400
        assert (await api.post("/api/staff/attach", WAIT, id=o.id, file=JPEG)).status_code == 403


async def test_a_ready_delivery_needs_no_rider_yet(tmp_path):
    """Ready needs no rider and none is picked ahead: once the cashier sends it out, every rider on duty sees
    it (even one that had a rider set from before) and the first to tap takes it."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        await place_delivery(api)
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=20)
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready", rider=RIDER["id"])   # (a rider is ignored)
        o = store.get_order(o.id)
        assert o.status == "ready" and o.rider_id is None
        await asyncio.sleep(0.05)
        assert o.code not in h.all_text(RIDER["id"]) and o.code not in h.all_text(RIDER2["id"])
        for r in (RIDER, RIDER2):
            assert (await api.ok("/api/staff/board", r))["orders"] == []      # nothing before it's out
        # a rider left on it from before (an older way of working): going out opens it to everyone anyway
        store.update_order_if(o.id, ("ready",), rider_id=RIDER2["id"], rider_name="Yonas")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        assert store.get_order(o.id).rider_id is None
        await asyncio.sleep(0.05)
        for r in (RIDER, RIDER2):
            assert "who takes it" in h.all_text(r["id"])
            assert [x["id"] for x in (await api.ok("/api/staff/board", r))["orders"]] == [o.id]
        await api.ok("/api/staff/action", RIDER, id=o.id, action="take")
        assert (await api.act(RIDER2, o.id, "take")).status_code == 409          # first one wins
        assert (await api.ok("/api/staff/board", RIDER2))["orders"] == []


async def test_a_phone_order_carries_the_pin_and_the_place_in_words_to_the_cashier(tmp_path):
    """The operator pins the map while the caller explains, and writes the place as they say it: a pin alone
    is refused (the cashier and rider need the words), and with both the cashier's card shows the words and the pin."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        bad = await api.post("/api/staff/order", OPER, **phone_order(address="", lat=7.6761, lon=36.8352, order_key="k-pin1"))
        assert bad.status_code in (400, 409) and "place" in bad.json()["error"]
        r = await api.ok("/api/staff/order", OPER, **phone_order(address="Ajip, behind the mosque, blue gate",
                                                                lat=7.6761, lon=36.8352, order_key="k-pin2"))
        card = next(x for x in (await api.ok("/api/staff/board", ADMIN))["orders"] if x["id"] == r["order"]["id"])
        assert "Ajip, behind the mosque, blue gate" in card["address"] and (card["lat"], card["lon"]) == (7.6761, 36.8352)


async def test_a_phone_delivery_needs_no_code_the_rider_just_marks_it_delivered(tmp_path):
    """A caller has no app to read a code from: the rider marks it delivered and the cashier is told."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        o = store.get_order((await api.ok("/api/staff/order", OPER, **phone_order()))["order"]["id"])
        assert o.drop_code == ""
        for step in ("accept", "ready", "out"):
            await api.ok("/api/staff/action", ADMIN, id=o.id, action=step, eta=20)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="take")
        card = next(x for x in (await api.ok("/api/staff/board", RIDER))["orders"] if x["id"] == o.id)
        assert card["needs_code"] is False
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done")          # no code
        assert store.get_order(o.id).status == "delivered"
        await asyncio.sleep(0.05)
        assert o.code in h.all_text(ADMIN["id"]) and "delivered" in h.last(ADMIN["id"]).text.lower()
        # an online customer's delivery still needs the customer's code
        await place_delivery(api)
        c = store.latest_order(CUSTOMER["id"])
        assert len(c.drop_code) == 4
        await api.ok("/api/staff/action", OPER, id=c.id, action="pass")       # the operator passes it on first
        for step in ("accept", "ready", "out"):
            await api.ok("/api/staff/action", ADMIN, id=c.id, action=step, eta=20)
        await api.ok("/api/staff/action", RIDER, id=c.id, action="take")
        assert next(x for x in (await api.ok("/api/staff/board", RIDER))["orders"] if x["id"] == c.id)["needs_code"]
        r = await api.act(RIDER, c.id, "done")
        assert r.status_code == 409 and "code" in r.json()["error"]


async def test_the_owner_looks_at_each_jobs_screen(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        await api.ok("/api/staff/order", OPER, **phone_order())
        for job in ("admin", "operator", "kitchen", "rider", "waiter"):
            b = await api.ok("/api/staff/board", OWNER, **{"as": job})
            assert b["role"] == job
        assert (await api.ok("/api/staff/board", OWNER, **{"as": "operator"}))["stats"]["to_check"] == 0
        # only the owner can: anyone else gets their own screen
        assert (await api.ok("/api/staff/board", ADMIN, **{"as": "operator"}))["role"] == "admin"
        assert (await api.ok("/api/staff/board", OWNER, **{"as": "nobody"}))["role"] == "owner"


async def test_the_operator_cancels_a_phone_order_until_the_kitchen_has_it(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await crew(h, api)
        store = h.app.bot_data["restaurant_bot"].store
        o = store.get_order((await api.ok("/api/staff/order", OPER, **phone_order()))["order"]["id"])
        await api.ok("/api/staff/action", OPER, id=o.id, action="cancel")
        assert store.get_order(o.id).status == "cancelled"
        await asyncio.sleep(0.05)
        assert "was cancelled by the operator" in h.all_text(ADMIN["id"])
        # once the cashier has sent it to the kitchen it's theirs to stop
        o2 = store.get_order((await api.ok("/api/staff/order", OPER, **phone_order(order_key="k-2")))["order"]["id"])
        await api.ok("/api/staff/action", ADMIN, id=o2.id, action="accept", eta=20)
        r = await api.act(OPER, o2.id, "cancel")
        assert r.status_code == 409 and "kitchen already" in r.json()["error"]
        # an online customer's order isn't the operator's to cancel
        await place_delivery(api)
        c = store.latest_order(CUSTOMER["id"])
        r = await api.act(OPER, c.id, "cancel")
        assert r.status_code == 409 and "only phone orders" in r.json()["error"]
        # nor can the cashier or kitchen use the customer's cancel
        assert (await api.act(ADMIN, c.id, "cancel")).status_code == 409


async def test_customers_pay_by_transfer_only_unless_the_owner_allows_cash(tmp_path):
    async with team_harness(tmp_path, transfer=True, rules={"limits": {"verify_cash": False}}) as h, Api(h) as api:
        await crew(h, api)
        bot = h.app.bot_data["restaurant_bot"]
        assert bot.rules["limits"]["cash_online"] is False                 # off unless the owner turns it on
        menu = (await api.c.get("/api/menu")).json()
        assert menu["payments"]["cash"] is False and [t["name"] for t in menu["payments"]["transfers"]] == ["telebirr"]
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400
        # phone orders can still be cash: the caller pays the rider
        o = (await api.ok("/api/staff/order", OPER, **phone_order()))["order"]
        assert bot.store.get_order(o["id"]).payment == "cash"
        assert (await api.ok("/api/staff/board", OPER))["cash"] is True
        # the owner turns it on
        await api.ok("/api/staff/rules", OWNER, rules={"limits": {"cash_online": True}})
        assert (await api.c.get("/api/menu")).json()["payments"]["cash"] is True
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")

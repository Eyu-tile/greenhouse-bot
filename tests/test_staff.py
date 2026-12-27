"""The team side: owner, admins, kitchen and riders working one order from the same Mini App."""
from __future__ import annotations

import asyncio
import time

import httpx

from bot import web_app
from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness
from watch import ANY_ORDER
from webapp import sign_init_data

TOKEN = "123:TEST"
OWNER = {"id": 5001, "is_bot": False, "first_name": "Biruk"}
ADMIN = {"id": 5002, "is_bot": False, "first_name": "Sara"}
COOK = {"id": 5003, "is_bot": False, "first_name": "Kebede"}
RIDER = {"id": 5004, "is_bot": False, "first_name": "Dawit", "last_name": "T."}
RIDER2 = {"id": 5005, "is_bot": False, "first_name": "Yonas"}
STRANGER = {"id": 5009, "is_bot": False, "first_name": "Eve"}


def team_harness(tmp_path, **kw) -> Harness:
    return Harness(tmp_path, owner_ids=(OWNER["id"],), **kw)


class Api:
    def __init__(self, h: Harness):
        self.h = h
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app)), base_url="http://app")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.c.aclose()

    async def post(self, path: str, user: dict, **body) -> httpx.Response:
        init = sign_init_data(user, TOKEN)   # like the app: in the body and in the X-Init-Data header
        return await self.c.post(path, json={"initData": init, **body}, headers={"X-Init-Data": init})

    async def ok(self, path: str, user: dict, **body) -> dict:
        r = await self.post(path, user, **body)
        assert r.status_code == 200, (path, r.status_code, r.text)
        return r.json()

    async def act(self, user: dict, order_id: int, action: str, **kw) -> httpx.Response:
        return await self.post("/api/staff/action", user, id=order_id, action=action, **kw)


async def join(h: Harness, api: Api, inviter: dict, user: dict, role: str) -> None:
    link = (await api.ok("/api/staff/invite", inviter, role=role))["link"]
    assert link.startswith("https://t.me/greenhouse_test_bot?startapp=join-")   # opens the app
    await h.say("/start " + link.rsplit("=", 1)[1], user=user)
    assert "Welcome to the GREEN HOUSE team" in h.all_text(user["id"])


async def setup_team(h: Harness, api: Api) -> None:
    await join(h, api, OWNER, ADMIN, "admin")
    await join(h, api, OWNER, COOK, "kitchen")
    await join(h, api, OWNER, RIDER, "rider")
    await join(h, api, OWNER, RIDER2, "rider")
    await api.ok("/api/staff/profile", RIDER, phone="0911222333")


async def place_delivery(api: Api, **extra) -> dict:
    body = {"cart": {"burger-3": 2}, "fulfillment": "delivery", "address": "Hermata, blue gate",
            "phone": "0917000111", "notes": "extra hot", "payment": "cash", **extra}
    return await api.ok("/api/order", CUSTOMER, **body)


async def test_team_roles_and_invites(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        # the owner comes from OWNER_IDS; /myid tells anyone their id
        await h.say("/myid", user=STRANGER)
        assert "5009" in h.all_text(STRANGER["id"]) and "OWNER_IDS" in h.all_text(STRANGER["id"])
        assert (await api.ok("/api/me", OWNER))["role"] == "owner"
        assert (await api.ok("/api/me", CUSTOMER))["role"] is None
        assert (await api.post("/api/staff/board", CUSTOMER)).status_code == 403

        await setup_team(h, api)
        assert (await api.ok("/api/me", RIDER))["role"] == "rider"
        assert "Sara joined the team as <b>Kitchen</b>" not in h.all_text(OWNER["id"])
        assert "Kebede joined the team as <b>Kitchen</b>" in h.all_text(OWNER["id"])
        team = await api.ok("/api/staff/team", OWNER)
        assert [m["role"] for m in team["members"]] == ["owner", "admin", "kitchen", "rider", "rider"]
        assert team["can_invite"] == ["admin", "operator", "waiter", "kitchen", "rider"]
        # only the owner manages the team: not the cashier, not the kitchen
        assert (await api.post("/api/staff/invite", ADMIN, role="rider")).status_code == 403
        assert (await api.post("/api/staff/team", ADMIN)).status_code == 403
        assert (await api.post("/api/staff/remove", ADMIN, id=RIDER["id"])).status_code == 403
        assert (await api.post("/api/staff/team", COOK)).status_code == 403
        # an invite works once
        link = (await api.ok("/api/staff/invite", OWNER, role="rider"))["link"]
        await h.say("/start " + link.rsplit("=", 1)[1], user=STRANGER)
        await h.say("/start " + link.rsplit("=", 1)[1], user={**STRANGER, "id": 5010})
        assert "expired or was already used" in h.all_text(5010)
        # removing someone takes them off the team
        await api.ok("/api/staff/remove", OWNER, id=STRANGER["id"])
        assert (await api.ok("/api/me", STRANGER))["role"] is None
        assert (await api.post("/api/staff/remove", OWNER, id=OWNER["id"])).status_code == 403


async def test_one_order_through_the_whole_team(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        store = h.app.bot_data["restaurant_bot"].store
        o = store.latest_order(CUSTOMER["id"])

        # 1. the admins get it privately, with quick buttons and the app
        for boss in (OWNER, ADMIN):
            assert "New order" in h.all_text(boss["id"]) and "EXTRA HOT" in h.all_text(boss["id"])
        assert "25 min" in " ".join(h.labels(ADMIN["id"]))
        board = await api.ok("/api/staff/board", ADMIN)
        assert board["stats"]["new"] == 1 and board["orders"][0]["phone"] == "0917000111"
        assert [r["name"] for r in board["riders"]] == ["Dawit T.", "Yonas"]

        # the kitchen can't accept; the admin does, from the app
        assert (await api.act(COOK, o.id, "accept", eta=25)).status_code == 409
        r = await api.ok("/api/staff/board", COOK)
        # the kitchen sees it coming (a heads-up to start), without the customer's details
        assert [(x["status"], x["notes"]) for x in r["orders"]] == [("new", "extra hot")]
        assert "phone" not in r["orders"][0] and "address" not in r["orders"][0]
        assert r["stats"] == {"cooked": 0, "later": 0, "typical_minutes": None}
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=25)
        assert "Ready in about <b>25 min</b>" in h.all_text()

        # 2. the kitchen gets a ticket (no customer phone or money on it)
        assert "New ticket" in h.all_text(COOK["id"])
        ticket = (await api.ok("/api/staff/board", COOK))["orders"][0]
        assert ticket["notes"] == "extra hot" and "phone" not in ticket and "total" not in ticket

        # 3. still in the kitchen: the riders hear nothing yet, and their boards are empty
        assert o.code not in h.all_text(RIDER["id"]) and o.code not in h.all_text(RIDER2["id"])
        assert (await api.ok("/api/staff/board", RIDER))["orders"] == []
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        assert o.code not in h.all_text(RIDER["id"])
        assert (await api.act(RIDER, o.id, "take")).status_code == 409   # at the counter, not out yet
        assert (await api.act(RIDER, o.id, "out")).status_code == 409    # only the cashier sends it out

        # 4. the cashier sends it out: both riders on duty hear about it and see it; the first to tap gets it
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        assert "who takes it" in h.all_text(RIDER["id"]) and "who takes it" in h.all_text(RIDER2["id"])
        assert [x["id"] for x in (await api.ok("/api/staff/board", RIDER2))["orders"]] == [o.id]
        await h.press("Take this delivery", chat_id=RIDER["id"], user=RIDER)
        await h.press("Take this delivery", chat_id=RIDER2["id"], user=RIDER2)
        alert = [p for a, p in h.fake.calls if a == "answerCallbackQuery"][-1]
        assert "Too late, Dawit T. took" in alert["text"]
        assert "Dawit T. took" in h.all_text(ADMIN["id"])
        assert (await api.ok("/api/staff/board", RIDER2))["orders"] == []  # gone from the other rider
        assert (await api.act(RIDER2, o.id, "done", code=o.drop_code)).status_code == 409

        # 5. picked up -> the customer gets the rider's name and number
        assert "Dawit T." in h.all_text() and "0911222333" in h.all_text()
        mine = await api.ok("/api/my-orders", CUSTOMER)
        assert mine["orders"][0]["status"] == "out_for_delivery" and mine["orders"][0]["rider_phone"] == "0911222333"
        # the cashier can't mark it delivered for the rider
        r = await api.act(ADMIN, o.id, "done")
        assert r.status_code == 409 and "Only the rider" in r.json()["error"]

        # 6. delivered: the rider's cash for the day adds up, the staff group log followed along
        res = await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        assert res["board"]["stats"] == {"delivered": 1, "cash": o.total}
        assert "Delivered" in h.all_text()
        group = h.fake.messages[(STAFF_CHAT, store.get_order(o.id).kitchen_msg_id)]
        assert "DONE" in group.text and "Rider: Dawit T." in group.text and not group.buttons()
        stats = (await api.ok("/api/staff/board", OWNER))["stats"]
        assert stats["orders"] == 1 and stats["sales"] == o.total and stats["cash_open"] == 0


async def test_admin_assigns_and_reassigns_riders(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        await h.press("15 min", chat_id=ADMIN["id"], user=ADMIN)  # quick accept from the private message
        assert "Accepted · 15 min" in h.last(ADMIN["id"]).text
        # no rider before it's out; once out and nobody picked it, the cashier may give it to one by name
        assert (await api.act(ADMIN, o.id, "assign", rider=RIDER2["id"])).status_code == 409
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="assign", rider=RIDER2["id"])
        assert "You have a delivery" in h.last(RIDER2["id"]).text
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="assign", rider=RIDER["id"])
        assert "given to another rider" in h.last(RIDER2["id"]).text
        assert (await api.act(ADMIN, o.id, "assign", rider=COOK["id"])).status_code == 409  # not a rider
        # a rider can't reject
        assert (await api.act(RIDER, o.id, "reject")).status_code == 409


async def test_sold_out_and_closed(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/menu", OWNER, item="burger-3", sold_out=True)
        m = (await api.c.get("/api/menu")).json()
        assert next(i for i in m["items"] if i["id"] == "burger-3")["sold_out"]
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400 and "sold out" in r.json()["error"]
        # in the chat too
        await h.say("/menu")
        await h.press("Burger")
        await h.press("Special Cheese Burger")
        await h.press("Add to cart")
        alert = [p for a, p in h.fake.calls if a == "answerCallbackQuery"][-1]
        assert "sold out" in alert["text"]
        await api.ok("/api/staff/menu", OWNER, item="burger-3", sold_out=False)

        await api.ok("/api/staff/menu", OWNER, open=False)
        assert (await api.ok("/api/me", CUSTOMER))["open"] is False
        r = await api.post("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        assert r.status_code == 400 and "not taking orders" in r.json()["error"]
        assert (await api.post("/api/staff/menu", COOK, open=True)).status_code == 403


async def test_admin_sees_the_transfer_receipt(tmp_path):
    async with team_harness(tmp_path, transfer=True) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="tr:0")
        await h.send(photo=[{"file_id": "small", "file_unique_id": "u1", "width": 10, "height": 10},
                            {"file_id": "big", "file_unique_id": "u2", "width": 900, "height": 900}])
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        assert o.receipt_file == "big"
        board = await api.ok("/api/staff/board", ADMIN)
        assert board["orders"][0]["has_receipt"] and board["orders"][0]["paid"] is False
        r = await api.post("/api/staff/receipt", ADMIN, id=o.id)
        assert r.status_code == 200 and r.content.startswith(b"\xff\xd8")
        assert (await api.post("/api/staff/receipt", COOK, id=o.id)).status_code == 403
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert "Payment confirmed" in h.all_text()


async def test_an_invite_opened_in_the_app_joins_and_opens_the_dashboard(tmp_path):
    import asyncio
    async with team_harness(tmp_path, webapp_url="https://gh.example/app") as h, Api(h) as api:
        link = (await api.ok("/api/staff/invite", OWNER, role="rider"))["link"]
        code = link.rsplit("join-", 1)[1]
        # a made-up or broken code gets a clear answer, not a role
        assert (await api.post("/api/join", STRANGER, code="nope")).status_code == 410
        assert (await api.post("/api/join", STRANGER, code="<script>")).status_code == 410
        r = await api.ok("/api/join", STRANGER, code=code)
        assert r == {"ok": True, "role": "rider"}
        assert (await api.ok("/api/me", STRANGER))["role"] == "rider"
        await asyncio.sleep(0.05)   # the welcome and the managers' note go out in the background
        assert "Welcome to the GREEN HOUSE team" in h.all_text(STRANGER["id"])
        assert "joined the team as" in h.all_text(OWNER["id"])
        # opening their own link again is fine; someone else can't reuse it
        assert (await api.ok("/api/join", STRANGER, code=code)).get("already") is True
        assert (await api.post("/api/join", CUSTOMER, code=code)).status_code == 410
        assert (await api.ok("/api/me", CUSTOMER))["role"] is None
        # in the chat, /start gives a team member their dashboard, not the customer menu
        await h.say("/start", user=STRANGER)
        assert "dashboard" in h.all_text(STRANGER["id"]).lower()
        # a customer who opens the staff link just gets the shop (it used to loop)
        await h.say("/start staff", user=CUSTOMER)
        assert "dashboard" not in h.all_text(CUSTOMER["id"]).lower()


async def test_reject_with_a_reason_reaches_the_customer(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        bot = h.app.bot_data["restaurant_bot"]
        # a preset: translated for the customer, shown on the board in English
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        o = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject", reason="rr:sold_out")
        assert bot.store.get_order(o.id).reject_reason == "rr:sold_out"
        assert "Reason:</b> Something in your order is sold out." in h.all_text()
        mine = (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]
        assert mine["status"] == "rejected" and mine["reject_reason"] == "Something in your order is sold out."
        board = await api.ok("/api/staff/board", ADMIN)
        assert board["orders"][0]["reject_reason"] == "Something in your order is sold out."
        # their own words: one line, trimmed, escaped in the message
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        o = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject", reason="  The <grill>\n is down " + "x" * 300)
        saved = bot.store.get_order(o.id).reject_reason
        assert saved.startswith("The <grill> is down") and len(saved) == 200
        assert "The &lt;grill&gt; is down" in h.all_text()
        # an unknown preset is dropped, and no reason at all still works (the group's quick button)
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        o = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject", reason="rr:nope")
        assert bot.store.get_order(o.id).reject_reason == ""


async def test_waiting_apps_hear_about_an_order_change_at_once(tmp_path):
    import asyncio
    import time as _t
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        bot = h.app.bot_data["restaurant_bot"]
        o = bot.store.latest_order(CUSTOMER["id"])
        first = await api.ok("/api/my-orders", CUSTOMER)
        board = await api.ok("/api/staff/board", ADMIN)
        assert isinstance(first["v"], int) and isinstance(board["v"], int)
        # nothing changes: the server holds the request for `wait` seconds, then answers
        t0 = _t.monotonic()
        same = await api.ok("/api/my-orders", CUSTOMER, since=first["v"], wait=0.3)
        assert _t.monotonic() - t0 >= 0.25 and same["v"] == first["v"]
        # an old version: answered at once
        t0 = _t.monotonic()
        await api.ok("/api/my-orders", CUSTOMER, since=first["v"] - 1, wait=20)
        assert _t.monotonic() - t0 < 1
        # the cashier accepts: the waiting customer and the waiting board answer right away
        cust = asyncio.create_task(api.ok("/api/my-orders", CUSTOMER, since=first["v"], wait=20))
        team = asyncio.create_task(api.ok("/api/staff/board", COOK, since=board["v"], wait=20))
        await asyncio.sleep(0.2)
        assert not cust.done() and not team.done()
        t0 = _t.monotonic()
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        got, kb = await asyncio.wait_for(asyncio.gather(cust, team), 3)
        assert _t.monotonic() - t0 < 2
        assert got["orders"][0]["status"] == "accepted" and got["v"] > first["v"]
        assert any(x["id"] == o.id and x["status"] == "accepted" for x in kb["orders"]) and kb["v"] > board["v"]
        # someone else's order doesn't wake this customer
        other = {"id": 4242, "is_bot": False, "first_name": "Other"}
        mine = asyncio.create_task(api.ok("/api/my-orders", CUSTOMER, since=got["v"], wait=0.5))
        await asyncio.sleep(0.1)
        bot._order_changed(other["id"])
        await asyncio.sleep(0.1)
        assert not mine.done()
        assert (await mine)["v"] == got["v"]
        # a silly wait is capped, not trusted
        from webapp import _wait_of
        assert _wait_of({"wait": 10_000}) == 25.0 and _wait_of({"wait": "5"}) == 0 and _wait_of({"wait": True}) == 0


async def test_a_long_poll_is_not_logged_as_a_slow_request(tmp_path, caplog, monkeypatch):
    import logging
    import webapp
    monkeypatch.setattr(webapp, "SLOW_REQUEST", 0.2)
    async with team_harness(tmp_path) as h, Api(h) as api:
        first = await api.ok("/api/my-orders", CUSTOMER)
        with caplog.at_level(logging.WARNING, logger="greenhouse-bot"):
            await api.ok("/api/my-orders", CUSTOMER, since=first["v"], wait=0.5)
        assert "slow request" not in caplog.text


async def test_saves_close_together_wake_a_waiting_phone_once_and_bookkeeping_wakes_no_one():
    import watch
    w = watch.Watch()
    v = w.version(watch.ANY_ORDER)
    woken = []
    async def phone():
        t0 = time.perf_counter()
        await w.wait(watch.ANY_ORDER, v, 2)
        woken.append(time.perf_counter() - t0)
    task = asyncio.create_task(phone())
    await asyncio.sleep(0.01)
    for _ in range(3):                                  # one order saved three times in a row
        w.changed(watch.ANY_ORDER)
    assert w.version(watch.ANY_ORDER) > v               # a reply built now already carries the change
    await task
    assert len(woken) == 1 and woken[0] < 0.5
    # a phone that already has the newest version isn't woken by the batch it already saw
    v2 = w.version(watch.ANY_ORDER)
    w.changed(watch.ANY_ORDER)
    t0 = time.perf_counter()
    await w.wait(watch.ANY_ORDER, v2, 0.3)              # behind by one: returns at once
    assert time.perf_counter() - t0 < 0.05


async def test_saving_only_bookkeeping_fields_wakes_no_phone(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup", payment="cash")
        bot = h.app.bot_data["restaurant_bot"]
        o = bot.store.latest_order(CUSTOMER["id"])
        v = bot.watch.version(ANY_ORDER)
        bot.store.update_order(o.id, kitchen_msg_id=1234, rating_asked=1, alarms="late")
        assert bot.watch.version(ANY_ORDER) == v
        bot.store.update_order(o.id, eta_min=30)
        assert bot.watch.version(ANY_ORDER) > v


async def test_the_cashier_works_the_orders_and_only_the_owner_runs_the_rest(tmp_path):
    """The owner has the last word on everything; a cashier (stored as "admin") gets the order board only."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        # the order work: the board, accept, send out, give it to a rider, open or close the shop
        board = await api.ok("/api/staff/board", ADMIN)
        assert any(x["id"] == o.id for x in board["orders"])
        assert (await api.act(ADMIN, o.id, "accept", eta=15)).status_code == 200
        assert (await api.act(ADMIN, o.id, "ready")).status_code == 200
        assert (await api.act(ADMIN, o.id, "out")).status_code == 200
        assert (await api.act(ADMIN, o.id, "assign", rider=RIDER["id"])).status_code == 200
        await api.ok("/api/staff/menu", ADMIN, open=False)
        await api.ok("/api/staff/menu", ADMIN, open=True)
        # everything else is the owner's, refused on the server (not only hidden in the app)
        owner_only = ["team", "invite", "remove", "applications", "application", "photo", "announcement", "daily",
                      "rules", "promos", "payments", "builder", "report", "csv", "menu-edit"]
        for path in owner_only:
            r = await api.post("/api/staff/" + path, ADMIN)
            assert r.status_code == 403 and r.json()["error"] == "Only the owner can do this.", path
        assert (await api.post("/api/staff/menu", ADMIN, shop_location=[7.67, 36.83])).status_code == 403
        assert (await api.post("/api/staff/menu", ADMIN, item="burger-3", sold_out=True)).status_code == 403
        # the owner can do all of it
        for path in ("team", "rules", "payments", "builder", "report"):
            assert (await api.post("/api/staff/" + path, OWNER)).status_code == 200, path
        await api.ok("/api/staff/menu", OWNER, item="burger-3", sold_out=True)
        # the team list names the role "Cashier", and only the owner may add people
        assert (await api.ok("/api/staff/team", OWNER))["can_invite"] == ["admin", "operator", "waiter", "kitchen", "rider"]
        assert "joined the team as <b>Cashier</b>" in h.all_text(OWNER["id"])


async def test_delivered_closes_the_order_for_everyone_and_shows_in_the_day_sheets(tmp_path):
    """The rider's "delivered" tells the cashier and the owner (who, and the cash), closes the order on
    every screen, and lands in the rider's History and the cashier's Sales with who delivered it."""
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        store = h.app.bot_data["restaurant_bot"].store
        o = store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=25)
        await api.ok("/api/staff/action", COOK, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        await api.ok("/api/staff/action", RIDER, id=o.id, action="take")
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        for who in (ADMIN, OWNER):
            assert f"{o.code}</b> delivered by Dawit T." in h.all_text(who["id"]) and "cash" in h.last(who["id"]).text
        for who in (ADMIN, OWNER, COOK):
            b = await api.ok("/api/staff/board", who)
            assert next(x for x in b["orders"] if x["id"] == o.id)["status"] == "delivered"
        # the rider's board holds only what's out: the delivered job moves to their History
        assert o.id not in [x["id"] for x in (await api.ok("/api/staff/board", RIDER))["orders"]]
        # the cashier's card says the rider delivered it and waits for a confirm; it is confirmed once
        card = next(x for x in (await api.ok("/api/staff/board", ADMIN))["orders"] if x["id"] == o.id)
        assert card["confirmed_by"] == "" and card["rider_name"] == "Dawit T."
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="confirm")
        card = next(x for x in (await api.ok("/api/staff/board", OWNER))["orders"] if x["id"] == o.id)
        assert card["confirmed_by"]
        assert (await api.act(OWNER, o.id, "confirm")).status_code == 409
        assert (await api.act(RIDER, o.id, "confirm")).status_code == 409   # riders don't confirm
        assert (await api.ok("/api/my-orders", CUSTOMER))["orders"][0]["status"] == "delivered"

        # the rider's History: today's delivery and the cash still to hand in
        mine = await api.ok("/api/staff/day", RIDER, back=0)
        assert mine["deliveries"] == 1 and mine["cash"] == o.total and mine["handed"] == 0
        assert mine["orders"][0]["code"] == o.code and "Burger" in mine["orders"][0]["items"]
        assert (await api.ok("/api/staff/day", RIDER2, back=0))["orders"] == []   # only their own
        assert (await api.ok("/api/staff/day", RIDER, back=1))["orders"] == []    # yesterday: nothing

        # the cashier's Sales: every order with who delivered it, and a line per rider
        sales = await api.ok("/api/staff/day", ADMIN, back=0)
        assert sales["orders_count"] == 1 and sales["sales"] == o.total and sales["cash"] == o.total
        row = sales["orders"][0]
        assert row["rider"] == "Dawit T." and row["status"] == "delivered" and row["handed"] is False
        assert sales["riders"] == [{"id": RIDER["id"], "name": "Dawit T.", "deliveries": 1, "sales": o.total,
                                    "cash": o.total, "handed": 0}]
        await api.ok("/api/staff/cash", ADMIN, rider=RIDER["id"])
        assert (await api.ok("/api/staff/day", ADMIN))["riders"][0]["handed"] == o.total
        assert (await api.ok("/api/staff/day", RIDER))["handed"] == o.total
        # the kitchen and strangers don't get the money
        assert (await api.post("/api/staff/day", COOK)).status_code == 403
        assert (await api.post("/api/staff/day", CUSTOMER)).status_code == 403


async def test_one_owners_change_reaches_every_open_screen_at_once(tmp_path):
    """Two owners on their phones: one adds a cashier, marks a dish sold out, removes the cashier. The other
    owner's screen (and a customer's app) is waiting on a long poll and hears each change at once, with no
    refresh; a customer's app learns it on its next look; the removed cashier's screen is refused at once."""
    owner2 = {"id": 5010, "is_bot": False, "first_name": "Mati"}
    async with Harness(tmp_path, owner_ids=(OWNER["id"], owner2["id"])) as h, Api(h) as api:
        b = await api.ok("/api/staff/board", OWNER)
        mine = await api.ok("/api/my-orders", CUSTOMER)
        assert b["cfg"] and mine["cfg"] == b["cfg"]

        async def waiting(user, path, since):
            task = asyncio.create_task(api.post(path, user, since=since, wait=20))
            await asyncio.sleep(0.2)
            assert not task.done()   # really waiting
            return task

        owner_screen = await waiting(OWNER, "/api/staff/board", b["v"])
        customer_app = await waiting(CUSTOMER, "/api/my-orders", mine["v"])
        t0 = time.monotonic()
        await join(h, api, owner2, ADMIN, "admin")          # the other owner adds a cashier
        b2 = (await asyncio.wait_for(owner_screen, 5)).json()
        assert time.monotonic() - t0 < 3 and b2["cfg"] != b["cfg"]
        assert ADMIN["id"] in [m["id"] for m in (await api.ok("/api/staff/team", OWNER))["members"]]
        # customers aren't all woken at once (a stampede); their next look carries the news, menu reloads
        assert not customer_app.done()
        customer_app.cancel()
        assert (await api.ok("/api/my-orders", CUSTOMER))["cfg"] == b2["cfg"]

        owner_screen = await waiting(OWNER, "/api/staff/board", b2["v"])
        await api.ok("/api/staff/menu", owner2, item="burger-3", sold_out=True)
        b3 = (await asyncio.wait_for(owner_screen, 5)).json()
        assert "burger-3" in b3["sold_out"] and b3["cfg"] != b2["cfg"]

        cashier_screen = await waiting(ADMIN, "/api/staff/board", b3["v"])
        await api.ok("/api/staff/remove", owner2, id=ADMIN["id"])
        await asyncio.wait_for(cashier_screen, 5)           # woken: it asks again...
        assert (await api.post("/api/staff/board", ADMIN)).status_code == 403   # ...and is told it's off the team

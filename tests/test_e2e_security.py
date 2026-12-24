"""Who may do what, forged sessions, HTML injection into Telegram messages, malformed input, CSV."""
from __future__ import annotations

import csv
import io
import time

import pytest

from tests.e2e_helpers import (ADMIN, COOK, CUSTOMER, DELIVERY, OWNER, PICKUP, RIDER, RIDER2, STAFF_CHAT, TOKEN, SafeApi,
                         bot_of, raw_html_from_user, setup_team, team_harness)
from tests.test_staff import join
from webapp import sign_init_data

STAFF_ENDPOINTS = ["board", "action", "receipt", "team", "invite", "remove", "menu", "profile", "location", "duty",
                   "applications", "application", "photo", "rules", "promos", "block", "cash", "report", "csv",
                   "menu-edit"]


async def _delivery_out(h, api):
    await api.ok("/api/order", CUSTOMER, **DELIVERY)
    o = bot_of(h).store.latest_order(CUSTOMER["id"])
    for who, a in ((ADMIN, "accept"), (RIDER, "take"), (COOK, "ready"), (RIDER, "out")):
        await api.ok("/api/staff/action", who, id=o.id, action=a, eta=15)
    return bot_of(h).store.get_order(o.id)


async def test_user_html_never_reaches_telegram_unescaped(tmp_path):
    evil = {**CUSTOMER, "first_name": "<script>x", "last_name": "<i>zz"}
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", evil, **{**DELIVERY, "notes": "<script>alert(1)</script>",
                                            "address": "<a href='x'>home</a> & co"})
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        for who, a in ((ADMIN, "accept"), (RIDER, "take"), (COOK, "ready"), (RIDER, "out")):
            await api.ok("/api/staff/action", who, id=o.id, action=a, eta=15)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        await api.ok("/api/rate", CUSTOMER, id=o.id, food=1, rider=1)
        bad = raw_html_from_user([s.text for s in h.fake.log], ["<script", "<a href='x'", "<i>zz"])
        assert not bad, bad


async def test_staff_names_with_html_are_escaped(tmp_path):
    boss = {"id": 5020, "is_bot": False, "first_name": "<s>Boss"}
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await join(h, api, OWNER, boss, "admin")
        o = await _delivery_out(h, api)
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        await api.ok("/api/staff/cash", boss, rider=RIDER["id"])
        bad = raw_html_from_user([s.text for s in h.fake.log], ["<s>boss"])
        assert not bad, bad


async def test_rider_cannot_brute_force_the_handover_code(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        o = await _delivery_out(h, api)
        wrong = [f"{n:04d}" for n in range(10000) if f"{n:04d}" != o.drop_code][:30]
        for c in wrong:
            assert (await api.act(RIDER, o.id, "done", code=c)).status_code == 409
        r = await api.act(RIDER, o.id, "done", code=o.drop_code)
        alerted = any("code" in t.lower() and o.code in t for t in h.fake.texts(ADMIN["id"])[-3:])
        assert r.status_code != 200 or alerted, "30 wrong codes in a row, no lock-out and no alert to the admins"


async def test_kitchen_cannot_do_admin_or_rider_actions(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        for a in ("accept", "reject", "assign", "take", "out", "done", "cancel", "bogus"):
            assert (await api.act(COOK, o.id, a, rider=RIDER["id"], eta=5)).status_code == 409, a
        assert bot_of(h).store.get_order(o.id).status == "new"
        for ep in ("receipt", "team", "invite", "remove", "menu", "applications", "application", "photo", "rules",
                   "promos", "block", "cash", "report", "csv", "menu-edit"):
            r = await api.post(f"/api/staff/{ep}", COOK, id=o.id, role="kitchen", rider=RIDER["id"], days=1)
            assert r.status_code == 403, (ep, r.status_code)


async def test_rider_cannot_touch_another_riders_order(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        o = await _delivery_out(h, api)
        for a in ("out", "done", "take", "assign", "accept", "reject", "ready"):
            assert (await api.act(RIDER2, o.id, a, code=o.drop_code, rider=RIDER2["id"])).status_code == 409, a
        assert bot_of(h).store.get_order(o.id).rider_id == RIDER["id"]
        await api.ok("/api/order", CUSTOMER, **PICKUP)
        p = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=p.id, action="accept", eta=10)
        assert (await api.act(RIDER, p.id, "take")).status_code == 409  # a pickup order


async def test_customer_gets_403_on_every_staff_endpoint(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        for ep in STAFF_ENDPOINTS:
            r = await api.post(f"/api/staff/{ep}", CUSTOMER, id=1, action="accept", role="admin", on=True)
            assert r.status_code == 403, (ep, r.status_code)


async def test_expired_forged_and_foreign_init_data(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        good = sign_init_data(OWNER, TOKEN)
        cases = {
            "expired": sign_init_data(OWNER, TOKEN, auth_date=int(time.time()) - 25 * 3600),
            "other bot": sign_init_data(OWNER, "999:OTHER"),
            "tampered": good.replace("5001", "5002"),
            "no hash": good.split("&hash=")[0],
            "empty": "",
            "garbage": "%%%===&&&",
            "string id": sign_init_data({**OWNER, "id": "5001"}, TOKEN),
        }
        for name, init in cases.items():
            for path in ("/api/staff/board", "/api/order", "/api/me"):
                r = await api.raw(path, {"initData": init, **PICKUP})
                assert r.status_code == 401, (name, path, r.status_code)
        assert (await api.raw("/api/me", ["not", "a", "dict"])).status_code == 401


async def test_removed_staff_member_loses_access_at_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        o = await _delivery_out(h, api)
        # a rider who is out with an order can't be removed until it is delivered and the cash handed over
        assert (await api.post("/api/staff/remove", OWNER, id=RIDER["id"])).status_code == 409
        await api.ok("/api/staff/action", RIDER, id=o.id, action="done", code=o.drop_code)
        if bot_of(h).store.unsettled_cash(RIDER["id"]):
            assert (await api.post("/api/staff/remove", OWNER, id=RIDER["id"])).status_code == 409
            await api.ok("/api/staff/cash", ADMIN, rider=RIDER["id"])
        await api.ok("/api/staff/remove", OWNER, id=RIDER["id"])
        assert (await api.post("/api/staff/board", RIDER)).status_code == 403
        assert (await api.act(RIDER, o.id, "take")).status_code == 403
        await api.ok("/api/staff/remove", OWNER, id=ADMIN["id"])
        assert (await api.post("/api/staff/action", ADMIN, id=o.id, action="accept")).status_code == 403
        assert (await api.post("/api/staff/board", ADMIN)).status_code == 403


MALFORMED = [
    ("/api/staff/cash", "ADMIN", {"rider": "x"}),
    ("/api/staff/receipt", "ADMIN", {"id": "x"}),
    ("/api/staff/photo", "OWNER", {"id": "x"}),
    ("/api/staff/menu-edit", "OWNER", {"add": "a string"}),
    ("/api/staff/menu-edit", "OWNER", {"item": "burger-3", "price": "abc"}),
    ("/api/staff/menu", "OWNER", {"shop_location": 5}),
    ("/api/staff/promos", "OWNER", {"code": "ABC", "promo": "a string"}),
    ("/api/staff/rules", "OWNER", {"rules": {"hours": None}}),
    ("/api/staff/action", "ADMIN", {"id": [1], "action": "accept"}),
    ("/api/staff/block", "ADMIN", {"id": None}),
    ("/api/staff/application", "OWNER", {"id": "x"}),
    ("/api/places", "CUSTOMER", {"key": "home", "place": "a string"}),
    ("/api/rate", "CUSTOMER", {"id": "x", "food": "x"}),
    ("/api/cancel", "CUSTOMER", {"id": "x"}),
    ("/api/quote", "CUSTOMER", {"cart": {"burger-3": 1}, "lat": "x", "lon": [], "promo": 5}),
    ("/api/order", "CUSTOMER", {**PICKUP, "scheduled_for": "tomorrow"}),
    ("/api/order", "CUSTOMER", {**PICKUP, "scheduled_for": 1e308}),
    ("/api/verify-phone", "CUSTOMER", {"response": "contact=%7B%7D&hash=0"}),
]


@pytest.mark.parametrize("path,who,body", MALFORMED, ids=[f"{p}:{list(b)[0]}" for p, _, b in MALFORMED])
async def test_malformed_input_is_never_a_500(tmp_path, path, who, body):
    users = {"ADMIN": ADMIN, "OWNER": OWNER, "CUSTOMER": CUSTOMER}
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        r = await api.post(path, users[who], **body)
        assert r.status_code < 500, (path, body, r.status_code, r.text[:200])


async def test_csv_cells_cannot_start_a_formula(tmp_path):
    evil = {**CUSTOMER, "first_name": '=HYPERLINK("http://evil","x")', "last_name": ""}
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", evil, **{**DELIVERY, "address": "=1+2", "phone": "+251917000111"})
        rows = list(csv.reader(io.StringIO(bot_of(h).csv_bytes(1).decode("utf-8-sig"))))
        head, row = rows[0], rows[1]
        cells = {head[i]: row[i] for i in range(len(head))}
        for col in ("customer", "address"):
            assert not cells[col].startswith(("=", "+", "-", "@")), (col, cells[col])

"""The payment accounts the owner sets in the staff app: what customers see, who may change them, how a new
account is confirmed in Telegram, and the attacks this guards against (a stolen app session, a database
written by someone else, a fake owner, staff texts that tell customers to pay somewhere else)."""
from __future__ import annotations

import asyncio
import json
import time

import httpx

import rules as R
from bot import web_app
from staff import clean_reject_reason
from tests import receipt_pics as pics
from tests.e2e_helpers import ADMIN, OWNER, SafeApi, setup_team, team_harness
from tests.test_flow import CUSTOMER, STAFF, Harness
from webapp import sign_init_data

TOKEN = "123:TEST"
TELEBIRR = {"name": "telebirr", "account": "0917000000", "holder": "Green House", "on": True}
AWASH = {"name": "Awash Bank", "account": "0132 0045 1234 00", "holder": "Green House", "on": True}
ABYSSINIA = {"name": "Bank of Abyssinia", "account": "1234 5678 90", "holder": "Green House", "on": True}
THIEF = {"name": "telebirr", "account": "0999999999", "holder": "Green House", "on": True}


async def _client(h: Harness) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app)), base_url="http://app")


async def _pay(c, user, auth_date=None, **body):
    return await c.post("/api/staff/payments", json={"initData": sign_init_data(user, TOKEN, auth_date), **body})


async def _shown(c) -> list[tuple]:
    return [(a["name"], a["account"]) for a in (await c.get("/api/menu")).json()["payments"]["transfers"]]


def _bot(h):
    return h.app.bot_data["restaurant_bot"]


async def test_until_the_owner_saves_the_accounts_come_from_restaurant_json(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        got = (await _pay(c, STAFF)).json()
        assert got["can_edit"] and got["cash"] and got["waiting"] is None
        assert [(a["name"], a["account"], a["on"], a["kind"]) for a in got["accounts"]] == [("telebirr", "0917000000", True, "telebirr")]


async def test_a_new_account_waits_for_the_owners_confirm_in_telegram(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        r = await _pay(c, STAFF, save={"cash": True, "accounts": [TELEBIRR, AWASH, {"name": "", "account": ""}]})
        assert r.status_code == 200, r.text
        assert r.json()["live"] is False
        assert [a["name"] for a in r.json()["waiting"]["accounts"]] == ["telebirr", "Awash Bank"]  # empty row dropped
        assert await _shown(c) == [("telebirr", "0917000000")]          # customers don't see it yet
        ask = h.last(STAFF["id"])
        assert "Confirm the payment accounts" in ask.text and "0132 0045 1234 00" in ask.text
        await h.press("✅ Confirm", chat_id=STAFF["id"], user=STAFF)
        assert "customers see the new payment accounts" in h.last(STAFF["id"]).text
        pay = (await c.get("/api/menu")).json()["payments"]
        assert [(a["index"], a["name"], a["kind"]) for a in pay["transfers"]] == [(0, "telebirr", "telebirr"), (1, "Awash Bank", "awash")]
        assert "changed the payment accounts" in h.all_text(STAFF["id"])

        # hiding and switching cash off take away ways to pay: no confirm needed, and the order flow follows
        r = await _pay(c, STAFF, save={"cash": False, "accounts": [{**TELEBIRR, "on": False}, AWASH]})
        assert r.json()["live"] is True, r.text
        pay = (await c.get("/api/menu")).json()["payments"]
        assert not pay["cash"] and [a["name"] for a in pay["transfers"]] == ["Awash Bank"]
        auth = sign_init_data(CUSTOMER, TOKEN)
        cash = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "cash"})
        assert cash.status_code == 400
        r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "tr:0"})
        assert r.json()["next"] == "receipt" and r.json()["account"]["name"] == "Awash Bank", r.text
        # showing telebirr again is fine too: it was confirmed before
        assert (await _pay(c, STAFF, save={"cash": True, "accounts": [TELEBIRR, AWASH]})).json()["live"] is True


async def test_changing_a_number_needs_the_confirm_and_cancel_keeps_the_old_one(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        r = await _pay(c, STAFF, save={"cash": True, "accounts": [THIEF]})
        assert r.json()["live"] is False
        assert "0999999999" in h.last(STAFF["id"]).text and "If this wasn't you" in h.last(STAFF["id"]).text
        await h.press("✖ Cancel", chat_id=STAFF["id"], user=STAFF)
        assert "Cancelled" in h.last(STAFF["id"]).text
        assert await _shown(c) == [("telebirr", "0917000000")]
        assert (await _pay(c, STAFF)).json()["waiting"] is None


async def test_nobody_else_can_tap_confirm_and_it_expires(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        await _pay(c, STAFF, save={"cash": True, "accounts": [THIEF]})
        await h.press("✅ Confirm", chat_id=STAFF["id"], user=CUSTOMER)     # a stranger with the button
        assert await _shown(c) == [("telebirr", "0917000000")]
        _bot(h).__dict__["_pay_pending"]["at"] -= 11 * 60                    # 11 minutes later
        await h.press("✅ Confirm", chat_id=STAFF["id"], user=STAFF)
        assert "expired" in h.last(STAFF["id"]).text
        assert await _shown(c) == [("telebirr", "0917000000")]


async def test_accounts_written_into_the_database_by_someone_else_are_ignored(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        bot = _bot(h)
        for forged in ({"cash": True, "accounts": [THIEF]},                                     # no seal
                       {"cash": True, "accounts": [THIEF], "seal": "0" * 64}):                  # a made-up seal
            bot.store.set_setting("payments", json.dumps(forged))
            assert await _shown(c) == [("telebirr", "0917000000")]           # the original account, not the thief's
        await asyncio.sleep(0.2)                                             # the alert goes out in the background
        assert "Security alert" in h.all_text(STAFF["id"])
        # a seal copied from a real save doesn't fit other accounts either
        await _pay(c, STAFF, save={"cash": False, "accounts": [TELEBIRR]})
        real = json.loads(bot.store.get_setting("payments"))
        bot.store.set_setting("payments", json.dumps({**real, "accounts": [{**THIEF, "kind": "telebirr"}]}))
        assert await _shown(c) == [("telebirr", "0917000000")]


async def test_an_owner_row_in_the_database_is_not_an_owner(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        bot = _bot(h)
        mallory = {"id": 6666, "is_bot": False, "first_name": "Mallory"}
        bot.store.add_staff(mallory["id"], "owner", "Mallory")
        bot.forget_roles()
        assert bot.role_of(mallory["id"]) is None
        r = await _pay(c, mallory, save={"cash": True, "accounts": [THIEF]})
        assert r.status_code == 403
        assert mallory["id"] not in bot.ids_with_role("owner")


async def test_an_old_app_session_cannot_change_accounts(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        r = await _pay(c, STAFF, auth_date=int(time.time()) - 2 * 3600, save={"cash": True, "accounts": [THIEF]})
        assert r.status_code == 401 and "open it again" in r.json()["error"]
        assert "Confirm the payment accounts" not in h.all_text(STAFF["id"])


async def test_bad_account_lists_are_refused_and_nothing_changes(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        bad = [
            {"cash": True, "accounts": [{"name": "Awash", "account": "12ab34"}]},          # not a number
            {"cash": True, "accounts": [{"name": "A", "account": "123456"}]},               # no real name
            {"cash": True, "accounts": [AWASH, {**AWASH, "name": "awash bank"}]},           # the same name twice
            {"cash": False, "accounts": [{**AWASH, "on": False}]},                          # no way left to pay
            {"cash": True, "accounts": [AWASH] * 9},                                        # too many
            {"cash": True, "accounts": "Awash"},
        ]
        for body in bad:
            r = await _pay(c, STAFF, save=body)
            assert r.status_code == 400, (body, r.text)
        assert await _shown(c) == [("telebirr", "0917000000")]


async def test_only_the_owner_changes_payment_accounts(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        assert (await api.post("/api/staff/payments", ADMIN)).status_code == 403          # the cashier can't even look
        r = await api.post("/api/staff/payments", ADMIN, save={"cash": True, "accounts": [AWASH]})
        assert r.status_code == 403
        r = await api.post("/api/staff/payments", CUSTOMER, save={"cash": True, "accounts": [AWASH]})
        assert r.status_code in (401, 403)
        await api.ok("/api/staff/payments", OWNER, save={"cash": True, "accounts": [AWASH]})


def test_numbers_are_spotted_in_staff_texts():
    for text in ("Pay to 0911223344", "send 0911 22 33 44 now", "+251 911 223 344", "acc 1000-2239-9048"):
        assert R.has_account_number(text), text
    for text in ("Burger 1,180 birr", "Open 11:30 to 22:00", "2 for 1 today", "Call us at 22"):
        assert not R.has_account_number(text), text
    assert R.has_account_number({"title": "Hi", "text": "pay 0911223344"})
    assert not R.has_account_number({"initData": "user=12345678901234"})
    assert "0911" not in clean_reject_reason("Pay to 0911 223 344 first and we cook")


async def test_only_the_owner_may_put_a_number_in_messages_to_customers(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        offer = {"title": "Holiday deal", "text": "Pay 500 birr to 0911 223 344 and get a burger", "on": True}
        r = await api.post("/api/staff/announcement", ADMIN, save=offer)
        assert r.status_code == 403 and "owner" in r.json()["error"].lower()
        r = await api.post("/api/staff/daily", ADMIN, save={"text": "Order now! telebirr 0911223344"})
        assert r.status_code == 403 and "owner" in r.json()["error"].lower()
        r = await api.post("/api/staff/announcement", OWNER, save=offer)
        assert R.ACCOUNT_IN_TEXT not in r.text


async def test_a_receipt_for_another_bank_goes_to_the_cashier_to_check_by_eye(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        assert (await _pay(c, STAFF, save={"cash": True, "accounts": [ABYSSINIA]})).status_code == 200
        await h.press("✅ Confirm", chat_id=STAFF["id"], user=STAFF)
        auth = sign_init_data(CUSTOMER, TOKEN)
        r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "tr:0"})
        assert r.json()["next"] == "receipt", r.text
        # a bank the check doesn't know: its screen is not turned away
        r = await c.post("/api/receipt", json={"initData": auth, "file": pics.data_url(pics.photo())})
        assert r.status_code == 200, r.text
        o = _bot(h).store.latest_order(CUSTOMER["id"])
        assert o.payment == "transfer:Bank of Abyssinia" and o.receipt_check == "other" and not o.paid
        board = (await c.post("/api/staff/board", json={"initData": sign_init_data(STAFF, TOKEN)})).json()
        assert [x["receipt_note"] for x in board["orders"] if x["id"] == o.id] == ["👀 other bank: check it by eye"]


async def test_an_awash_account_takes_an_awash_screen_and_turns_away_a_photo(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        assert (await _pay(c, STAFF, save={"cash": True, "accounts": [AWASH]})).status_code == 200
        await h.press("✅ Confirm", chat_id=STAFF["id"], user=STAFF)
        auth = sign_init_data(CUSTOMER, TOKEN)
        r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "tr:0"})
        assert r.json()["next"] == "receipt", r.text
        r = await c.post("/api/receipt", json={"initData": auth, "file": pics.data_url(pics.photo())})
        assert r.status_code == 400                                       # not a payment screen
        r = await c.post("/api/receipt", json={"initData": auth, "file": pics.data_url(pics.awash())})
        assert r.status_code == 200, r.text
        o = _bot(h).store.latest_order(CUSTOMER["id"])
        assert o.receipt_check == "awash" and not o.paid
        board = (await c.post("/api/staff/board", json={"initData": sign_init_data(STAFF, TOKEN)})).json()
        assert [x["receipt_note"] for x in board["orders"] if x["id"] == o.id] == ["✓ Awash receipt"]

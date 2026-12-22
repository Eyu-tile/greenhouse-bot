"""The payment accounts the owner sets in the staff app: what customers see, who may change them, and receipts
for banks and wallets the receipt check doesn't know."""
from __future__ import annotations

import httpx

from bot import web_app
from tests import receipt_pics as pics
from tests.e2e_helpers import ADMIN, OWNER, SafeApi, setup_team, team_harness
from tests.test_flow import CUSTOMER, STAFF, Harness
from webapp import sign_init_data

TOKEN = "123:TEST"
AWASH = {"name": "Awash Bank", "account": "0132 0045 1234 00", "holder": "Green House", "on": True}


async def _client(h: Harness) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app)), base_url="http://app")


async def _pay(c, user, **body):
    return await c.post("/api/staff/payments", json={"initData": sign_init_data(user, TOKEN), **body})


async def _transfers(c):
    return (await c.get("/api/menu")).json()["payments"]


async def test_until_the_owner_saves_the_accounts_come_from_restaurant_json(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        got = (await _pay(c, STAFF)).json()
        assert got["can_edit"] and got["cash"]
        assert [(a["name"], a["account"], a["on"], a["kind"]) for a in got["accounts"]] == [("telebirr", "0917000000", True, "telebirr")]


async def test_the_owner_adds_an_account_and_customers_see_it_at_once(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        telebirr = {"name": "telebirr", "account": "0917000000", "holder": "Green House", "on": True}
        r = await _pay(c, STAFF, save={"cash": True, "accounts": [telebirr, AWASH, {"name": "", "account": ""}]})
        assert r.status_code == 200, r.text
        assert [a["name"] for a in r.json()["accounts"]] == ["telebirr", "Awash Bank"]   # the empty row is dropped
        pay = await _transfers(c)
        assert [(a["index"], a["name"], a["account"], a["kind"]) for a in pay["transfers"]] == [
            (0, "telebirr", "0917000000", "telebirr"), (1, "Awash Bank", "0132 0045 1234 00", "other")]
        # every owner is told, with the number, so a changed account never goes unseen
        assert "Awash Bank" in h.all_text(STAFF["id"]) and "0132 0045 1234 00" in h.all_text(STAFF["id"])

        # hide telebirr, switch cash off: only Awash is left
        r = await _pay(c, STAFF, save={"cash": False, "accounts": [{**telebirr, "on": False}, AWASH]})
        assert r.status_code == 200, r.text
        pay = await _transfers(c)
        assert not pay["cash"] and [a["name"] for a in pay["transfers"]] == ["Awash Bank"]
        assert "telebirr now hidden" in h.all_text(STAFF["id"])
        # the order flow follows: cash is refused, the bank transfer is offered
        auth = sign_init_data(CUSTOMER, TOKEN)
        cash = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "cash"})
        assert cash.status_code == 400
        r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "tr:0"})
        assert r.json()["next"] == "receipt" and r.json()["account"]["name"] == "Awash Bank", r.text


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
        assert [a["name"] for a in (await _transfers(c))["transfers"]] == ["telebirr"]


async def test_only_the_owner_changes_payment_accounts(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        seen = await api.ok("/api/staff/payments", ADMIN)
        assert seen["can_edit"] is False                                   # an admin can look
        r = await api.post("/api/staff/payments", ADMIN, save={"cash": True, "accounts": [AWASH]})
        assert r.status_code == 403
        r = await api.post("/api/staff/payments", CUSTOMER, save={"cash": True, "accounts": [AWASH]})
        assert r.status_code in (401, 403)
        await api.ok("/api/staff/payments", OWNER, save={"cash": True, "accounts": [AWASH]})


async def test_a_receipt_for_another_bank_goes_to_the_cashier_to_check_by_eye(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        assert (await _pay(c, STAFF, save={"cash": True, "accounts": [AWASH]})).status_code == 200
        auth = sign_init_data(CUSTOMER, TOKEN)
        r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "tr:0"})
        assert r.json()["next"] == "receipt", r.text
        # an Awash app screen looks like nothing the check knows: it is not turned away
        r = await c.post("/api/receipt", json={"initData": auth, "file": pics.data_url(pics.photo())})
        assert r.status_code == 200, r.text
        bot = h.app.bot_data["restaurant_bot"]
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o.payment == "transfer:Awash Bank" and o.receipt_check == "other" and not o.paid
        board = (await c.post("/api/staff/board", json={"initData": sign_init_data(STAFF, TOKEN)})).json()
        assert [x["receipt_note"] for x in board["orders"] if x["id"] == o.id] == ["👀 other bank: check it by eye"]

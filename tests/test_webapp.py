"""The Mini App: menu feed, Telegram signature check, and orders placed from the app."""
from __future__ import annotations

import httpx

from bot import web_app
from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness
from webapp import sign_init_data, verify_init_data

TOKEN = "123:TEST"


def test_init_data_signature():
    good = sign_init_data(CUSTOMER, TOKEN)
    assert verify_init_data(good, TOKEN)["id"] == CUSTOMER["id"]
    assert verify_init_data(good, "999:OTHER") is None                      # signed for another bot
    assert verify_init_data(good.replace("Abel", "Eve"), TOKEN) is None      # changed after signing
    assert verify_init_data(sign_init_data(CUSTOMER, TOKEN, auth_date=1000), TOKEN) is None  # too old
    assert verify_init_data("", TOKEN) is None


async def _client(h: Harness) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app)), base_url="http://app")


async def test_menu_feed_and_page(tmp_path):
    async with Harness(tmp_path) as h, await _client(h) as c:
        page = await c.get("/app")
        assert page.status_code == 200 and "app.js?v=" in page.text and "{{V}}" not in page.text
        assert (await c.get("/app/static/app.js")).status_code == 200
        m = (await c.get("/api/menu")).json()
        assert len(m["categories"]) == 9 and len(m["items"]) == 93
        burger = next(i for i in m["items"] if i["id"] == "burger-3")
        assert burger["price"] == 59000 and burger["cutout"] and burger["image"].startswith("/assets/cutouts/")
        assert (await c.get(burger["image"])).headers["content-type"] == "image/webp"
        pizza = next(i for i in m["items"] if i["id"] == "pizza-0")
        assert [v["id"] for v in pizza["variants"]] == ["m", "l"] and pizza["price"] is None
        assert m["upsell"]["items"] and "burger" in m["upsell"]["trigger"]
        assert m["payments"] == {"cash": True, "transfers": [], "card": False, "chapa": False}


async def test_cash_order_from_the_app(tmp_path):
    async with Harness(tmp_path) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        body = {"initData": auth, "cart": {"burger-3": 1, "juice-0": 1, "pizza-0:l": 1, "nope": 3},
                "fulfillment": "delivery", "address": "Merkato, near the mosque", "phone": "0917000111",
                "notes": "no onions", "payment": "cash"}
        r = await c.post("/api/order", json=body)
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["next"] == "done" and res["code"] == "#GH-201"
        # the customer gets the confirmation in the chat, the kitchen gets the order card
        assert "#GH-201" in h.all_text()
        kitchen = h.all_text(STAFF_CHAT)
        assert "#GH-201" in kitchen and "NO ONIONS" in kitchen.upper() and "Merkato" in kitchen
        o = h.app.bot_data["restaurant_bot"].store.latest_order(CUSTOMER["id"])
        assert o.cart == {"burger-3": 1, "juice-0": 1, "pizza-0:l": 1} and o.phone == "0917000111"
        # address and phone are remembered for next time
        me = (await c.post("/api/me", json={"initData": auth})).json()
        assert me["phone"] == "0917000111" and me["address"] == "Merkato, near the mosque"
        # the kitchen's buttons work on app orders like on chat orders
        await h.press("25 min", chat_id=STAFF_CHAT, user={"id": 2002, "is_bot": False, "first_name": "Hana"})
        assert "Ready in about <b>25 min</b>" in h.all_text()


async def test_transfer_order_waits_for_receipt(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        m = (await c.get("/api/menu")).json()
        assert [a["name"] for a in m["payments"]["transfers"]] == ["telebirr"]  # CBE has no account yet
        r = await c.post("/api/order", json={"initData": sign_init_data(CUSTOMER, TOKEN), "cart": {"burger-3": 2},
                                             "fulfillment": "pickup", "payment": "tr:0"})
        res = r.json()
        assert res["next"] == "receipt" and res["account"]["account"] == "0917000000" and res["total"] == 118000
        assert "0917000000" not in h.all_text() and not h.all_text(STAFF_CHAT)   # the app shows it, not the chat
        # a screenshot sent in the chat still completes it, for someone who does that anyway
        await h.send(photo=[{"file_id": "p1", "file_unique_id": "u1", "width": 10, "height": 10}])
        assert "#GH-201" in h.all_text(STAFF_CHAT)


async def test_app_rejects_bad_orders(tmp_path):
    async with Harness(tmp_path) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        base = {"initData": auth, "cart": {"burger-3": 1}, "fulfillment": "delivery",
                "address": "Merkato", "phone": "0917000111", "payment": "cash"}
        assert (await c.post("/api/order", json={**base, "initData": "user=%7B%7D&hash=x"})).status_code == 401
        assert (await c.post("/api/order", json={**base, "cart": {"ghost": 1}})).status_code == 400
        assert (await c.post("/api/order", json={**base, "cart": {"burger-3": -4}})).status_code == 400
        assert (await c.post("/api/order", json={**base, "address": " "})).status_code == 400
        assert (await c.post("/api/order", json={**base, "phone": "12"})).status_code == 400
        assert (await c.post("/api/order", json={**base, "payment": "card"})).status_code == 400  # no card set up
        assert not h.all_text(STAFF_CHAT)


async def test_welcome_offers_the_app(tmp_path):
    async with Harness(tmp_path, webapp_url="https://gh.example/app") as h:
        await h.say("/start")
        rows = h.last().markup["inline_keyboard"]
        first = rows[0][0]
        assert first["web_app"]["url"] == "https://gh.example/app"
        assert "Order now" in first["text"] and len(rows[0]) == 1  # the app is the one big first button
        buttons = [b for row in rows for b in row]
        track = next(b for b in buttons if "Track" in b["text"])
        assert track["web_app"]["url"] == "https://gh.example/app#track"
        assert "Order now" in h.last().text
        # people who'd rather stay in the chat still can
        await h.press("Order here in the chat instead")
        assert h.last().markup  # the chat menu opened


async def test_share_card_has_a_button_that_opens_the_app(tmp_path):
    async with Harness(tmp_path, webapp_url="https://gh.example/app") as h:
        await h.say("/share")
        card = [m for m in h.fake.log if m.chat_id == CUSTOMER["id"]][-2]
        button = card.markup["inline_keyboard"][0][0]
        assert "Open the menu" in card.text
        assert button["url"].endswith("?startapp") and button["url"].startswith("https://t.me/")
        assert "Forward the message above" in h.last().text and "?startapp" in h.last().text


async def test_page_carries_the_menu_and_light_pictures(tmp_path):
    """The app page brings the menu with it (no second request), safely escaped, pointing at small pictures."""
    import json
    import re
    async with Harness(tmp_path) as h, await _client(h) as c:
        bot = h.app.bot_data["restaurant_bot"]
        bot.save_announcement({"title": "</script><script>alert(1)</script> & more"}, 1)
        page = (await c.get("/app")).text
        found = re.search(r'<script type="application/json" id="menu-data">(.*?)</script>', page, re.S)
        assert found and "<!--MENU-->" not in page
        assert "<script>alert" not in found.group(1) and "</" not in found.group(1)
        m = json.loads(found.group(1))
        assert m["announcement"]["title"].startswith("</script>") and len(m["items"]) == 93
        burger = next(i for i in m["items"] if i["id"] == "burger-3")
        assert burger["thumb"].startswith("/assets/cutouts/s/") and burger["hero"].startswith("/assets/cutouts/m/")
        small, full = await c.get(burger["thumb"]), await c.get(burger["image"])
        assert small.status_code == 200 and len(small.content) * 2 < len(full.content)
        assert "immutable" in small.headers["cache-control"]
        assert (await c.get("/assets/logo-192.webp")).status_code == 200
        assert (await c.get("/assets/fonts/DMSans.woff2")).status_code == 200
        assert "defer" in page and "/assets/logo-192.webp" in page

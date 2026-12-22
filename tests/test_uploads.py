"""Files sent from the Mini App instead of the chat: the transfer receipt, and the rider sign-up form."""
from __future__ import annotations

import base64
import json
import time

import httpx

from bot import web_app
from tests.test_flow import CUSTOMER, STAFF, STAFF_CHAT, Harness
from webapp import MAX_FILE, decode_upload, sign_init_data

TOKEN = "123:TEST"
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\0" * 200).decode()
PDF = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.4 receipt").decode()


async def _client(h: Harness) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app)), base_url="http://app")


def test_decode_upload_checks_the_bytes_not_the_name():
    assert decode_upload(JPEG)[1] == "photo"
    assert decode_upload(PDF)[1] == "pdf"
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 20).decode()
    assert decode_upload(png)[1] == "photo"                                   # bare base64 is fine too
    assert decode_upload("data:image/jpeg;base64," + base64.b64encode(b"<script>").decode()) is None
    assert decode_upload("data:image/jpeg;base64,not base64!!") is None
    assert decode_upload("") is None and decode_upload(None) is None and decode_upload(123) is None
    big = base64.b64encode(b"\xff\xd8\xff" + b"\0" * MAX_FILE).decode()
    assert decode_upload(big) is None


async def _transfer_order(c, auth):
    r = await c.post("/api/order", json={"initData": auth, "cart": {"burger-3": 2}, "fulfillment": "pickup",
                                         "payment": "tr:0"})
    assert r.json()["next"] == "receipt", r.text


async def test_receipt_uploaded_in_the_app_places_the_order(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        await _transfer_order(c, auth)
        me = (await c.post("/api/me", json={"initData": auth})).json()
        assert me["awaiting_receipt"]["total"] == 118000 and me["awaiting_receipt"]["account"]["name"] == "telebirr"
        assert (await c.post("/api/receipt", json={"initData": auth, "file": "data:image/png;base64,aGk="})).status_code == 400
        r = await c.post("/api/receipt", json={"initData": auth, "file": JPEG})
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["next"] == "done" and res["code"] == "#GH-201" and res["total"] == 118000
        bot = h.app.bot_data["restaurant_bot"]
        o = bot.store.latest_order(CUSTOMER["id"])
        # the receipt is kept in our database: nothing is posted in the customer's chat or the staff group
        assert o.payment == "transfer:telebirr" and o.receipt_file == "app"
        assert bot.store.get_receipt(o.id) == ("photo", base64.b64decode(JPEG.split(",", 1)[1]))
        assert not [s for s in h.fake.log if s.method in ("sendPhoto", "sendDocument", "copyMessage")]
        assert "0917000000" not in h.all_text()                               # no payment instructions in the chat
        assert "#GH-201" in h.all_text(STAFF_CHAT) and "ON THE ORDER BOARD" in h.all_text(STAFF_CHAT)
        # the cashier opens it on the order board
        got = await c.post("/api/staff/receipt", json={"initData": sign_init_data(STAFF, TOKEN), "id": o.id})
        assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
        assert got.content == base64.b64decode(JPEG.split(",", 1)[1])
        # done: nothing waits any more, and a second upload can't make a second order
        assert (await c.post("/api/me", json={"initData": auth})).json()["awaiting_receipt"] is None
        again = await c.post("/api/receipt", json={"initData": auth, "file": JPEG})
        assert again.status_code == 400 and "no transfer" in again.json()["error"].lower()


async def test_pdf_receipt_works_too(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        await _transfer_order(c, auth)
        r = await c.post("/api/receipt", json={"initData": auth, "file": PDF})
        assert r.status_code == 200 and r.json()["code"] == "#GH-201", r.text
        bot = h.app.bot_data["restaurant_bot"]
        assert bot.store.get_receipt(bot.store.latest_order(CUSTOMER["id"]).id)[0] == "pdf"


async def test_receipt_without_a_transfer_or_after_it_expired(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        r = await c.post("/api/receipt", json={"initData": auth, "file": JPEG})
        assert r.status_code == 400 and "no transfer" in r.json()["error"].lower()
        assert (await c.post("/api/receipt", json={"file": JPEG})).status_code == 401
        await _transfer_order(c, auth)
        bot = h.app.bot_data["restaurant_bot"]
        pending = json.loads(bot.store.get_setting(f"pending:{CUSTOMER['id']}"))
        bot.store.set_setting(f"pending:{CUSTOMER['id']}", json.dumps({**pending, "at": time.time() - 4 * 3600}))
        r = await c.post("/api/receipt", json={"initData": auth, "file": JPEG})
        err = r.json()["error"]
        assert r.status_code == 400 and "expired" in err and "refund" in err and "<" not in err
        assert bot.store.latest_order(CUSTOMER["id"]) is None
        # they may have paid: the team gets the receipt to check
        assert "sent a payment receipt" in h.all_text(STAFF_CHAT)
        assert [s for s in h.fake.log if s.method == "sendPhoto" and s.chat_id == STAFF_CHAT]
        assert "refund" not in h.all_text().lower()   # the app told the customer; nothing in their chat


async def test_receipt_too_big_is_refused_before_reading_it(tmp_path):
    async with Harness(tmp_path, transfer=True) as h, await _client(h) as c:
        auth = sign_init_data(CUSTOMER, TOKEN)
        r = await c.post("/api/receipt", content=json.dumps({"initData": auth, "file": "A" * (MAX_FILE * 2)}),
                         headers={"content-type": "application/json"})
        assert r.status_code == 413


async def test_rider_signs_up_in_the_app(tmp_path):
    async with Harness(tmp_path, webapp_url="https://gh.example/app") as h, await _client(h) as c:
        bot = h.app.bot_data["restaurant_bot"]
        auth = sign_init_data(CUSTOMER, TOKEN)
        assert (await c.post("/api/me", json={"initData": auth})).json()["rider_app"] == ""
        # /rider in the chat now opens the form
        await h.send(text="/rider", entities=[{"type": "bot_command", "offset": 0, "length": 6}])
        last = h.last()
        assert "rider form" in last.text and "#rider" in json.dumps(last.markup)
        # the phone must be the one shared from Telegram
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "moto", "plate": "3-A12345"})
        assert r.status_code == 400 and r.json()["need"] == "phone"
        s = bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        s.phone, s.phone_verified = "+251917000111", True
        bot.store.save_session(s)
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "plane"})
        assert r.status_code == 400 and "how you'll deliver" in r.json()["error"]
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "moto", "plate": " "})
        assert r.status_code == 400 and "plate" in r.json()["error"]
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "moto", "plate": "3-a1", "photo": PDF})
        assert r.status_code == 400 and "photo" in r.json()["error"]
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "moto", "plate": "3-a12345",
                                                   "photo": JPEG})
        assert r.status_code == 200 and r.json() == {"status": "pending"}, r.text
        a = bot.store.application(CUSTOMER["id"])
        assert (a["status"], a["vehicle"], a["plate"], a["phone"], a["photo_file"]) == \
            ("pending", "moto", "3-A12345", "+251917000111", "p")
        assert "Application sent" in h.all_text()
        # the owner gets it with Approve / Reject, as before
        assert "New rider application" in h.all_text(STAFF["id"])
        assert (await c.post("/api/me", json={"initData": auth})).json()["rider_app"] == "pending"
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "foot"})
        assert r.status_code == 400 and "already with the team" in r.json()["error"]
        # approved: they're a rider, off duty until they switch on
        await bot.decide_application(CUSTOMER["id"], True, STAFF["id"])
        assert bot.role_of(CUSTOMER["id"]) == "rider"
        r = await c.post("/api/rider/apply", json={"initData": auth, "vehicle": "foot"})
        assert r.status_code == 400 and "already on the" in r.json()["error"]


async def test_rider_on_foot_needs_no_plate_or_photo(tmp_path):
    async with Harness(tmp_path) as h, await _client(h) as c:
        bot = h.app.bot_data["restaurant_bot"]
        s = bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        s.phone, s.phone_verified = "+251917000111", True
        bot.store.save_session(s)
        r = await c.post("/api/rider/apply", json={"initData": sign_init_data(CUSTOMER, TOKEN), "vehicle": "foot",
                                                   "plate": "ignored"})
        assert r.status_code == 200, r.text
        a = bot.store.application(CUSTOMER["id"])
        assert a["plate"] == "" and a["photo_file"] == ""

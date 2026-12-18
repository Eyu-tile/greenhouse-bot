"""Hosting pieces: the webhook web server, and rating requests that survive a restart."""
from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace

from starlette.testclient import TestClient

from bot import web_app, webhook_secret
from db import DELIVERED, Session, Store
from tests.test_flow import CUSTOMER, Harness, fresh_test_database


def test_webhook_server(tmp_path):
    h = Harness(tmp_path)
    client = TestClient(web_app(h.app))
    assert client.get("/health").text == "ok"
    assert client.get("/").status_code == 200

    update = {"update_id": 7, "message": {"message_id": 1, "date": int(time.time()), "text": "/start",
                                          "chat": {"id": CUSTOMER["id"], "type": "private"}, "from": CUSTOMER}}
    # without Telegram's secret header the update is refused
    assert client.post("/telegram", json=update).status_code == 403
    assert h.app.update_queue.qsize() == 0
    ok = client.post("/telegram", json=update,
                     headers={"X-Telegram-Bot-Api-Secret-Token": webhook_secret(h.cfg.bot_token)})
    assert ok.status_code == 200
    assert h.app.update_queue.get_nowait().message.text == "/start"


def _delivered_order(store: Store):
    s = Session(user_id=CUSTOMER["id"], chat_id=CUSTOMER["id"], name="Abel", cart={"burger-3": 1},
                fulfillment="pickup")
    store.save_session(s)
    o = store.create_order(s, "GH", subtotal=118000, delivery_fee=0, payment="cash", paid=False)
    return store.update_order(o.id, status=DELIVERED)


def test_rating_requests_survive_a_restart(tmp_path):
    async def run():
        h = Harness(tmp_path, review_delay_seconds=600)
        bot = h.app.bot_data["restaurant_bot"]
        o = _delivered_order(bot.store)
        # the bot restarted before the 10-minute rating timer fired: it plans the request again
        planned = []
        ctx = SimpleNamespace(job_queue=SimpleNamespace(run_once=lambda cb, when, data, name: planned.append(
            (cb, when, data))))
        await bot.resume_ratings(ctx)
        assert [(d["order_id"], round(w, -1)) for _, w, d in planned] == [(o.id, 600)]

        async with h:
            await bot.send_rating_request(SimpleNamespace(job=SimpleNamespace(data={"order_id": o.id}),
                                                          bot=h.app.bot))
        asked = [b for m in h.fake.log if m.chat_id == CUSTOMER["id"] for _, b in m.buttons()]
        assert f"rate:{o.id}:5" in asked
        # once asked, it is not asked again after the next restart
        planned.clear()
        await bot.resume_ratings(ctx)
        assert planned == []
    asyncio.run(run())


def test_store_keeps_big_telegram_ids(tmp_path):
    store = Store(str(tmp_path / "t.db"), fresh_test_database(), os.getenv("TEST_DATABASE_TOKEN", ""))
    store.link_support_message(9_000_000_001, -1002345678901)
    store.link_support_message(9_000_000_001, -1002345678902)  # same message again: updated
    assert store.user_for_support_message(9_000_000_001) == -1002345678902

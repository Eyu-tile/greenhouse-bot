"""Robustness of the core bot: Telegram failures after an order is saved, app order retries, payment steps
that can't leak or go stale, refusals when the shop closes mid-checkout, settings that fail loudly."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from telegram.error import RetryAfter, TimedOut

import bot as botmod
import i18n
from chapa import Chapa
from db import DELIVERED
from tests.fake_telegram import FakeTelegram
from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness

PHOTO = [{"file_id": "rcpt", "file_unique_id": "rcpt", "width": 10, "height": 10}]
PICKUP = {"cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "cash"}


@pytest.fixture(autouse=True)
def no_retry_pause(monkeypatch):
    monkeypatch.setattr(botmod, "RETRY_PAUSE", 0)


class FlakyTelegram(FakeTelegram):
    """Fails sends to chosen chats: "timeout" every time, or "flood" once (Telegram's 429)."""

    def __init__(self) -> None:
        super().__init__()
        self.fail: dict[int, str] = {}
        self.invoice_links: list[dict] = []

    def _handle(self, api, p):
        if api in ("sendMessage", "sendPhoto") and "chat_id" in p:
            kind = self.fail.get(int(p["chat_id"]))
            if kind == "timeout":
                raise TimedOut("Timed out")
            if kind == "flood":
                self.fail.pop(int(p["chat_id"]))
                raise RetryAfter(0)
        if api == "createInvoiceLink":
            self.invoice_links.append(p)
            return "https://t.me/$invoice"
        return super()._handle(api, p)


def flaky_harness(tmp_path, **kw) -> Harness:
    h = Harness(tmp_path, **kw)
    h.fake = FlakyTelegram()
    h.app = botmod.build_app(h.cfg, request=h.fake, sync_menu=False)
    h.bot = h.app.bot_data["restaurant_bot"]
    h.bot.save_rules({"limits": {"verify_cash": False, "max_open": 20}})
    return h


async def test_customer_unreachable_still_sends_the_kitchen_ticket(tmp_path):
    async with flaky_harness(tmp_path) as h:
        h.fake.fail[CUSTOMER["id"]] = "timeout"
        res = await h.bot.place_app_order(CUSTOMER, dict(PICKUP))
        assert res["ok"] and res["next"] == "done"
        o = h.bot.store.latest_order(CUSTOMER["id"])
        assert o.code == res["code"]
        assert any(o.code in t for t in h.fake.texts(STAFF_CHAT))  # the kitchen ticket went out anyway
        # the session was cleared, so the customer's retry isn't a second order of the same cart
        assert h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"]).cart == {}


async def test_flood_control_is_waited_out_once(tmp_path):
    async with flaky_harness(tmp_path) as h:
        h.fake.fail[STAFF_CHAT] = "flood"
        await h.bot.place_app_order(CUSTOMER, dict(PICKUP))
        o = h.bot.store.latest_order(CUSTOMER["id"])
        assert any(o.code in t for t in h.fake.texts(STAFF_CHAT))


async def test_app_order_key_makes_one_order(tmp_path):
    async with Harness(tmp_path) as h:
        first = await h.bot.place_app_order(CUSTOMER, {**PICKUP, "order_key": "k-123"})
        again = await h.bot.place_app_order(CUSTOMER, {**PICKUP, "order_key": "k-123"})
        assert again == first
        assert len(h.bot.store.orders_for_user(CUSTOMER["id"], 10)) == 1
        o = h.bot.store.latest_order(CUSTOMER["id"])
        assert o.items and o.items[0]["name"] == "Special Cheese Burger" and o.items[0]["unit"] == 59000
        # a new key is a new order
        await h.bot.place_app_order(CUSTOMER, {**PICKUP, "order_key": "k-456"})
        assert len(h.bot.store.orders_for_user(CUSTOMER["id"], 10)) == 2


async def test_double_tap_without_a_key_makes_one_order(tmp_path):
    async with Harness(tmp_path) as h:
        real = h.bot.post_to_kitchen

        async def slow(*a, **kw):  # like a real network: the second tap arrives while the first is sent
            await asyncio.sleep(0.05)
            return await real(*a, **kw)

        h.bot.post_to_kitchen = slow
        r1, r2 = await asyncio.gather(h.bot.place_app_order(CUSTOMER, dict(PICKUP)),
                                      h.bot.place_app_order(CUSTOMER, dict(PICKUP)))
        assert r1["code"] == r2["code"]
        assert len(h.bot.store.orders_for_user(CUSTOMER["id"], 10)) == 1


@pytest.mark.parametrize("expect", [[], {}, "abc", "1e9", True])
async def test_malformed_expected_total_is_refused_politely(tmp_path, expect):
    async with Harness(tmp_path) as h:
        with pytest.raises(ValueError) as e:
            await h.bot.place_app_order(CUSTOMER, {**PICKUP, "expect_total": expect})
        assert "check your order" in str(e.value) or "price changed" in str(e.value)


async def test_absurd_quantities_are_refused(tmp_path):
    async with Harness(tmp_path) as h:
        with pytest.raises(ValueError, match="very big order"):
            await h.bot.place_app_order(CUSTOMER, {**PICKUP, "cart": {"burger-3": 99}})
        assert h.bot.store.latest_order(CUSTOMER["id"]) is None


async def test_app_errors_come_in_the_customers_language(tmp_path):
    async with Harness(tmp_path) as h:
        s = h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        s.lang = "am"
        h.bot.store.save_session(s)
        with pytest.raises(ValueError) as e:
            await h.bot.place_app_order(CUSTOMER, {**PICKUP, "fulfillment": "drone"})
        assert str(e.value) == i18n.tr("am", "choose_fulfillment")


async def test_delivery_needs_a_pin_when_the_shop_limits_distance(tmp_path):
    async with Harness(tmp_path) as h:
        h.bot.store.set_setting("shop_location", "9.0,38.7")
        h.bot.save_rules({"delivery": {"max_km": 5}, "limits": {"verify_cash": False, "max_open": 20}})
        body = {"cart": {"burger-3": 1}, "fulfillment": "delivery", "payment": "cash",
                "address": "Bole, blue gate", "phone": "0917000111"}
        with pytest.raises(ValueError, match="pin your location"):
            await h.bot.place_app_order(CUSTOMER, body)
        res = await h.bot.place_app_order(CUSTOMER, {**body, "lat": 9.001, "lon": 38.701})
        assert res["ok"]


async def test_loyalty_reward_can_be_paid_by_card(tmp_path):
    async with flaky_harness(tmp_path, payment_provider_token="TEST:provider") as h:
        h.bot.save_rules({"loyalty": {"enabled": True, "every": 2, "reward": 10000},
                          "limits": {"verify_cash": False, "max_open": 20}})
        for _ in range(2):
            await h.bot.place_app_order(CUSTOMER, dict(PICKUP))
            o = h.bot.store.latest_order(CUSTOMER["id"])
            h.bot.store.update_order(o.id, status=DELIVERED)
        res = await h.bot.place_app_order(CUSTOMER, {**PICKUP, "payment": "card"})
        assert res["next"] == "invoice"
        prices = h.fake.invoice_links[-1]["prices"]
        assert {"label": "Discount", "amount": -10000} in prices
        assert sum(p["amount"] for p in prices) == res["total"]


async def test_an_old_app_promo_never_reaches_a_chat_transfer(tmp_path):
    async with Harness(tmp_path, transfer=True) as h:
        # left behind by an app transfer days ago, with a promo and a later time
        h.bot.store.set_setting(f"pending:{CUSTOMER['id']}", json.dumps(
            {"promo": "OLD50", "scheduled_for": time.time() + 86400, "at": time.time() - 60, "total": 1}))
        await h.say("2 cheese burgers")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        await h.press("telebirr")
        pending = json.loads(h.bot.store.get_setting(f"pending:{CUSTOMER['id']}"))
        assert pending["promo"] == "" and pending["scheduled_for"] is None and pending["total"] == 110000
        await h.send(photo=PHOTO)
        o = h.bot.store.latest_order(CUSTOMER["id"])
        assert o.promo == "" and o.scheduled_for is None and o.total == 110000
        assert h.bot.store.get_setting(f"pending:{CUSTOMER['id']}") == ""


async def test_receipt_after_three_hours_is_not_an_order(tmp_path):
    async with Harness(tmp_path, transfer=True) as h:
        await h.say("2 cheese burgers")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        await h.press("telebirr")
        key = f"pending:{CUSTOMER['id']}"
        pending = json.loads(h.bot.store.get_setting(key))
        h.bot.store.set_setting(key, json.dumps({**pending, "at": time.time() - 4 * 3600}))
        await h.send(photo=PHOTO)
        assert h.bot.store.latest_order(CUSTOMER["id"]) is None
        assert "expired" in h.all_text()
        assert any("sent a payment receipt" in t for t in h.fake.texts(STAFF_CHAT))  # the team can refund


async def test_paying_after_the_shop_closed_is_refused(tmp_path):
    async with Harness(tmp_path) as h:
        await h.say("2 cheese burgers")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        assert "Order summary" in h.last().text
        h.bot.store.set_setting("shop_open", "0")  # switched off while the customer reads the summary
        await h.press("Cash")
        assert h.bot.store.latest_order(CUSTOMER["id"]) is None
        assert "not taking orders" in h.last().text or "closed" in h.last().text


async def test_sold_out_at_payment_time_is_taken_out(tmp_path):
    async with Harness(tmp_path) as h:
        await h.say("2 cheese burgers")
        await h.press("Place order")
        await h.press("No thanks")
        await h.press("Pickup")
        item = next(iter(h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"]).cart)).partition(":")[0]
        h.bot.set_sold_out(item, True)
        await h.press("Cash")
        assert h.bot.store.latest_order(CUSTOMER["id"]) is None
        assert "Sold out today" in h.all_text()


async def test_typed_message_does_not_undo_changes_made_while_the_ai_thinks(tmp_path):
    async with Harness(tmp_path) as h:
        real = h.bot.waiter.interpret

        async def slow(*a, **kw):
            s = h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
            s.places = {"home": {"address": "Bole", "lat": None, "lon": None}}  # saved in the app meanwhile
            s.lang = "om"
            h.bot.store.save_session(s)
            return await real(*a, **kw)

        h.bot.waiter.interpret = slow
        await h.say("2 cheese burgers")
        s = h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        assert s.places.get("home") and s.lang == "om"
        assert sum(s.cart.values()) == 2


async def test_typed_phone_is_not_verified(tmp_path):
    async with Harness(tmp_path) as h:
        await h.send(contact={"phone_number": "251917000111", "first_name": "Abel", "user_id": CUSTOMER["id"]})
        s = h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        assert s.phone_verified
        await h.bot.place_app_order(CUSTOMER, {"cart": {"burger-3": 1}, "fulfillment": "delivery",
                                               "payment": "cash", "address": "Bole", "phone": "0911222333"})
        s = h.bot.store.get_session(CUSTOMER["id"], CUSTOMER["id"])
        assert s.phone == "0911222333" and not s.phone_verified


async def test_free_text_does_not_block_other_customers_in_production(tmp_path):
    h = Harness(tmp_path)
    text_handlers = [x for x in h.app.handlers[0] if getattr(x, "callback", None) == h.bot.on_text]
    assert text_handlers and text_handlers[0].block is True  # tests: one update at a time
    app = botmod.build_app(h.cfg, sync_menu=False)  # no fake transport: production wiring
    bot = app.bot_data["restaurant_bot"]
    assert [x for x in app.handlers[0] if getattr(x, "callback", None) == bot.on_text][0].block is False


async def test_kitchen_card_keeps_a_dish_hidden_after_ordering(tmp_path):
    async with Harness(tmp_path) as h:
        await h.bot.place_app_order(CUSTOMER, dict(PICKUP))
        o = h.bot.store.latest_order(CUSTOMER["id"])
        o.cart = {"gone-dish": 1}  # as if the dish was deleted from the menu since
        import screens
        assert "Special Cheese Burger" in screens.kitchen_card(h.bot.menu, o).text
        assert "Special Cheese Burger" in screens.tracking(h.bot.menu, o).text


def test_chapa_webhook_needs_the_body_signature():
    import hashlib
    import hmac
    c = Chapa("CHASECK_TEST-x", webhook_secret="s3cret")
    of_secret = hmac.new(b"s3cret", b"s3cret", hashlib.sha256).hexdigest()
    assert not c.signature_ok(b'{"tx_ref":"x"}', {"x-chapa-signature": of_secret})
    good = hmac.new(b"s3cret", b'{"tx_ref":"x"}', hashlib.sha256).hexdigest()
    assert c.signature_ok(b'{"tx_ref":"x"}', {"chapa-signature": good})


def test_bad_settings_fail_clearly(monkeypatch):
    import config
    monkeypatch.setenv("PORT", "ten")
    with pytest.raises(config.ConfigError, match="PORT"):
        config.load_config()
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setenv("TURSO_DATABASE_URL", "mysql://db")
    with pytest.raises(config.ConfigError, match="libsql"):
        config.load_config()
    monkeypatch.setenv("TURSO_DATABASE_URL", "")
    monkeypatch.setenv("OWNER_IDS", "123, @boss ,456")
    assert config.load_config().owner_ids == (123, 456)


def test_broken_menu_snapshot_does_not_stop_the_bot(tmp_path):
    from menu import load_menu_file, load_restaurant
    from tests.test_flow import ROOT
    r = load_restaurant(ROOT / "restaurant.json")
    for raw in ("[1, 2]", "{not json", ""):
        (tmp_path / "m.json").write_text(raw, encoding="utf-8")
        assert load_menu_file(r, tmp_path / "m.json").items == []


def test_i18n_reads_extra_keys(monkeypatch):
    import types
    fake = types.SimpleNamespace(T_EXTRA={"en": {"x_hello": "Hi {name}"}, "am": {"x_hello": "ሰላም {name}"}})
    monkeypatch.setitem(__import__("sys").modules, "i18n_extra", fake)
    assert i18n.tr("am", "x_hello", name="A") == "ሰላም A"
    assert i18n.tr("om", "x_hello", name="A") == "Hi A"  # falls back to English
    assert i18n.tr("en", "accepted_later", paid="", code="#1", when="now").startswith("✅")

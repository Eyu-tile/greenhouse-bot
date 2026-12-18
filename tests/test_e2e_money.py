"""Prices, quantities, promo codes, loyalty and Chapa amounts."""
from __future__ import annotations

import pytest

from tests.e2e_helpers import (ADMIN, CUSTOMER, CUSTOMER2, OWNER, PICKUP, DELIVERY, RIDER, SafeApi, bot_of, setup_team,
                         team_harness)


def patch_chapa(monkeypatch, amount_factor: float = 1.0) -> dict:
    """Chapa stand-in: state[tx_ref] = 'pending' | 'success' | 'failed'; records amounts per tx_ref."""
    import chapa
    state: dict = {}
    amounts: dict = {}

    async def initialize(self, **kw):
        state.setdefault(kw["tx_ref"], "pending")
        amounts[kw["tx_ref"]] = kw["amount_cents"]
        return "https://checkout.chapa.co/checkout/payment/" + kw["tx_ref"]

    async def verify(self, tx_ref):
        if tx_ref not in amounts:
            return None
        return {"status": state.get(tx_ref, "pending"), "currency": "ETB", "tx_ref": tx_ref,
                "amount": f"{amounts[tx_ref] * state.get('factor', amount_factor) / 100:.2f}"}

    monkeypatch.setattr(chapa.Chapa, "initialize", initialize)
    monkeypatch.setattr(chapa.Chapa, "verify", verify)
    return state


CHAPA_KW = dict(chapa_secret_key="CHASECK_TEST-x", webhook_url="https://gh.example")


async def test_expect_total_lower_than_real_is_refused(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        q = await api.ok("/api/quote", CUSTOMER, cart={"burger-3": 1}, fulfillment="pickup")
        r = await api.post("/api/order", CUSTOMER, **PICKUP, expect_total=q["total"] - 100)
        assert r.status_code == 400 and "price changed" in r.json()["error"]
        assert bot_of(h).store.latest_order(CUSTOMER["id"]) is None


@pytest.mark.parametrize("cart", [
    {"burger-3": 0}, {"burger-3": -1}, {"burger-3": 100}, {"burger-3": "2"}, {"burger-3": 1.5},
    {"burger-3": None}, {"nope": 1}, {"burger-3:zz": 1}, {"pizza-0": 1}, [], "burger-3", {},
])
async def test_bad_carts_are_refused(tmp_path, cart):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        r = await api.post("/api/order", CUSTOMER, **{**PICKUP, "cart": cart})
        assert r.status_code == 400, (cart, r.status_code, r.text)
        assert bot_of(h).store.latest_order(CUSTOMER["id"]) is None


@pytest.mark.parametrize("expect", [[], {}, "abc", "1e9"])
async def test_malformed_expect_total_is_a_400_not_a_crash(tmp_path, expect):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        r = await api.post("/api/order", CUSTOMER, **PICKUP, expect_total=expect)
        assert r.status_code == 400, (expect, r.status_code, r.text[:200])


async def test_huge_notes_and_address_are_trimmed(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **{**DELIVERY, "notes": "n" * 100_000, "address": "a" * 100_000,
                                                "phone": "0917000111" + "9" * 1000})
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        assert len(o.notes) <= 300 and len(o.address) <= 300 and len(o.phone) <= 30
        assert all(len(t) <= 4096 for t in h.fake.texts(ADMIN["id"]))


async def test_once_per_customer_code_after_reject_and_cancel(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/promos", OWNER, code="WELCOME", promo={"kind": "amount", "value": 5000})
        # used, then the shop rejects the order: the code comes back
        await api.ok("/api/order", CUSTOMER, **PICKUP, promo="WELCOME")
        o = bot.store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="reject")
        # used, then the customer cancels: the code comes back
        await api.ok("/api/order", CUSTOMER, **PICKUP, promo="WELCOME")
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o.promo == "WELCOME" and o.discount == 5000
        await api.ok("/api/cancel", CUSTOMER, id=o.id)
        # used and delivered: gone for good
        await api.ok("/api/order", CUSTOMER, **PICKUP, promo="WELCOME")
        o = bot.store.latest_order(CUSTOMER["id"])
        for a in ("accept", "ready", "done"):
            await api.ok("/api/staff/action", ADMIN, id=o.id, action=a, eta=15)
        r = await api.post("/api/order", CUSTOMER, **PICKUP, promo="WELCOME")
        assert r.status_code == 400 and "already used" in r.json()["error"]


async def test_loyalty_ignores_cancelled_and_rejected_and_returns_a_cancelled_reward(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        bot = bot_of(h)
        await api.ok("/api/staff/rules", OWNER, rules={"loyalty": {"enabled": True, "every": 2, "reward": 5000}})
        await api.ok("/api/order", CUSTOMER, **PICKUP)
        await api.ok("/api/cancel", CUSTOMER, id=bot.store.latest_order(CUSTOMER["id"]).id)
        await api.ok("/api/order", CUSTOMER, **PICKUP)
        await api.ok("/api/staff/action", ADMIN, id=bot.store.latest_order(CUSTOMER["id"]).id, action="reject")
        assert (await api.ok("/api/me", CUSTOMER))["loyalty"]["stamps"] == 0
        for _ in range(2):
            await api.ok("/api/order", CUSTOMER, **PICKUP)
            o = bot.store.latest_order(CUSTOMER["id"])
            for a in ("accept", "ready", "done"):
                await api.ok("/api/staff/action", ADMIN, id=o.id, action=a, eta=15)
        await api.ok("/api/order", CUSTOMER, **PICKUP)
        o = bot.store.latest_order(CUSTOMER["id"])
        assert o.promo == "LOYALTY"
        await api.ok("/api/cancel", CUSTOMER, id=o.id)
        assert (await api.ok("/api/me", CUSTOMER))["loyalty"]["ready"] is True


async def test_chapa_once_per_customer_code_cannot_be_used_on_two_payments(tmp_path, monkeypatch):
    """Two Chapa checkouts started with the same once-per-customer code, both paid."""
    state = patch_chapa(monkeypatch)
    async with team_harness(tmp_path, **CHAPA_KW) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/promos", OWNER, code="ONCE", promo={"kind": "amount", "value": 5000})
        tx = []
        for _ in range(2):
            r = await api.post("/api/order", CUSTOMER, **{**PICKUP, "payment": "chapa"}, promo="ONCE")
            if r.status_code == 200:
                tx.append(r.json()["tx_ref"])
        for t in tx:
            state[t] = "success"
            await api.ok("/api/pay-status", CUSTOMER, tx_ref=t)
        assert bot_of(h).store.count_promo_uses("ONCE", CUSTOMER["id"]) <= 1


async def test_chapa_max_uses_1_code_two_customers_both_pay(tmp_path, monkeypatch):
    state = patch_chapa(monkeypatch)
    async with team_harness(tmp_path, **CHAPA_KW) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/promos", OWNER, code="FIRST", promo={"kind": "amount", "value": 5000, "max_uses": 1})
        tx = []
        for who in (CUSTOMER, CUSTOMER2):
            r = await api.post("/api/order", who, **{**PICKUP, "payment": "chapa"}, promo="FIRST")
            if r.status_code == 200:
                tx.append((who, r.json()["tx_ref"]))
        for who, t in tx:
            state[t] = "success"
            await api.ok("/api/pay-status", who, tx_ref=t)
        assert bot_of(h).store.count_promo_uses("FIRST") <= 1


async def test_chapa_paid_less_than_the_order_makes_no_order(tmp_path, monkeypatch):
    state = patch_chapa(monkeypatch)
    async with team_harness(tmp_path, **CHAPA_KW) as h, SafeApi(h) as api:
        await setup_team(h, api)
        res = await api.ok("/api/order", CUSTOMER, **{**PICKUP, "payment": "chapa"})
        state[res["tx_ref"]] = "success"
        state["factor"] = 0.5
        assert (await api.ok("/api/pay-status", CUSTOMER, tx_ref=res["tx_ref"]))["status"] == "pending"
        await api.c.get(f"/chapa/callback?trx_ref={res['tx_ref']}")
        assert bot_of(h).store.latest_order(CUSTOMER["id"]) is None


async def test_chapa_failed_then_paid_does_not_crash(tmp_path, monkeypatch):
    """Chapa first reports the attempt failed (the customer retried on the checkout page), then success."""
    state = patch_chapa(monkeypatch)
    async with team_harness(tmp_path, **CHAPA_KW) as h, SafeApi(h) as api:
        await setup_team(h, api)
        res = await api.ok("/api/order", CUSTOMER, **{**PICKUP, "payment": "chapa"})
        state[res["tx_ref"]] = "failed"
        assert (await api.ok("/api/pay-status", CUSTOMER, tx_ref=res["tx_ref"]))["status"] == "failed"
        state[res["tx_ref"]] = "success"
        r = await api.post("/api/pay-status", CUSTOMER, tx_ref=res["tx_ref"])
        assert r.status_code == 200, r.text[:300]
        assert r.json()["status"] == "paid" and bot_of(h).store.latest_order(CUSTOMER["id"]) is not None


async def test_pay_status_for_another_users_tx_ref(tmp_path, monkeypatch):
    patch_chapa(monkeypatch)
    async with team_harness(tmp_path, **CHAPA_KW) as h, SafeApi(h) as api:
        await setup_team(h, api)
        res = await api.ok("/api/order", CUSTOMER, **{**PICKUP, "payment": "chapa"})
        assert (await api.post("/api/pay-status", CUSTOMER2, tx_ref=res["tx_ref"])).status_code == 404
        assert (await api.post("/api/pay-status", RIDER, tx_ref=res["tx_ref"])).status_code == 404
        assert (await api.post("/api/pay-status", CUSTOMER2, tx_ref="")).status_code == 404

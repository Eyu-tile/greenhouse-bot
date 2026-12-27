"""Races: double submits, shared promo codes, two riders / two admins at once, Chapa callbacks."""
from __future__ import annotations

import asyncio

from tests.e2e_helpers import (ADMIN, CUSTOMER, CUSTOMER2, OWNER, PICKUP, RIDER, RIDER2, DELIVERY, SafeApi, bot_of,
                         setup_team, team_harness)


async def test_same_app_order_submitted_twice_quickly_makes_one_order(tmp_path):
    """A double tap on "Place order" (or a client retry) must not make two orders."""
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        r1, r2 = await asyncio.gather(api.post("/api/order", CUSTOMER, **DELIVERY, order_key="k-123"),
                                      api.post("/api/order", CUSTOMER, **DELIVERY, order_key="k-123"))
        assert r1.status_code == r2.status_code == 200, (r1.text, r2.text)
        orders = bot_of(h).store.orders_for_user(CUSTOMER["id"], 10)
        assert len(orders) == 1, f"double submit created {len(orders)} orders ({r1.status_code}, {r2.status_code})"


async def test_promo_max_uses_1_used_by_two_customers_at_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/staff/promos", OWNER, code="ONLY1", promo={"kind": "amount", "value": 5000, "max_uses": 1})
        r1, r2 = await asyncio.gather(api.post("/api/order", CUSTOMER, **PICKUP, promo="ONLY1"),
                                      api.post("/api/order", CUSTOMER2, **PICKUP, promo="ONLY1"))
        assert sorted([r1.status_code, r2.status_code]) == [200, 400]
        assert bot_of(h).store.count_promo_uses("ONLY1") == 1


async def test_two_riders_take_the_same_job_at_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        assert (await api.act(RIDER, o.id, "take")).status_code == 409   # not out yet: nothing to pick up
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="ready")
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="out")
        r1, r2 = await asyncio.gather(api.act(RIDER, o.id, "take"), api.act(RIDER2, o.id, "take"))
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        winner = RIDER if r1.status_code == 200 else RIDER2
        assert bot_of(h).store.get_order(o.id).rider_id == winner["id"]


async def test_two_admins_accept_at_once(tmp_path):
    async with team_harness(tmp_path) as h, SafeApi(h) as api:
        await setup_team(h, api)
        await api.ok("/api/order", CUSTOMER, **DELIVERY)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        r1, r2 = await asyncio.gather(api.act(ADMIN, o.id, "accept", eta=15), api.act(OWNER, o.id, "accept", eta=25))
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        assert h.all_text().count("Ready in about") == 1  # the customer hears it once


async def test_chapa_callback_called_twice_concurrently_makes_one_order(tmp_path, monkeypatch):
    from tests.test_e2e_money import patch_chapa
    state = patch_chapa(monkeypatch)
    async with team_harness(tmp_path, chapa_secret_key="CHASECK_TEST-x", webhook_url="https://gh.example") as h, \
            SafeApi(h) as api:
        await setup_team(h, api)
        res = await api.ok("/api/order", CUSTOMER, **{**PICKUP, "payment": "chapa"})
        state[res["tx_ref"]] = "success"
        rs = await asyncio.gather(*[api.c.get(f"/chapa/callback?trx_ref={res['tx_ref']}&status=success")
                                    for _ in range(3)],
                                  api.post("/api/pay-status", CUSTOMER, tx_ref=res["tx_ref"]))
        assert all(r.status_code == 200 for r in rs)
        assert len(bot_of(h).store.orders_for_user(CUSTOMER["id"], 10)) == 1

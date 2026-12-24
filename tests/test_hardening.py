"""Abuse limits and safety checks added in the security review."""
from __future__ import annotations

import json
import time

from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness
from tests.test_staff import OWNER, TOKEN, Api, setup_team, team_harness
from webapp import sign_init_data


async def test_a_customer_cant_flood_the_staff_group(tmp_path):
    """/team over and over gives one note; a flood of messages is cut off (the kitchen's tickets share the group)."""
    async with Harness(tmp_path) as h:
        before = len(h.fake.texts(STAFF_CHAT))
        for _ in range(3):
            await h.say("/team")
        notes = [x for x in h.fake.texts(STAFF_CHAT)[before:] if "wants to talk" in x]
        assert len(notes) == 1
        for n in range(30):
            await h.say(f"hello {n}")
        relayed = [x for x in h.fake.texts(STAFF_CHAT) if "hello" in x]
        assert 5 <= len(relayed) <= 8
        assert "Too many" in h.all_text()


async def test_the_ai_rests_after_too_many_messages(tmp_path):
    async with Harness(tmp_path) as h:
        seen = []
        real = h.bot.waiter.interpret

        async def spy(*a, use_ai=True, **kw):
            seen.append(use_ai)
            return await real(*a, use_ai=use_ai, **kw)

        h.bot.waiter.interpret = spy
        for n in range(16):
            await h.say("what do you have")
        assert seen[:12] == [True] * 12 and seen[-1] is False


async def test_sign_in_is_checked_before_a_big_body_is_read(tmp_path):
    async with team_harness(tmp_path) as h, Api(h) as api:
        big = {"initData": sign_init_data(CUSTOMER, TOKEN), "photo": "x" * (200 << 10)}
        # no sign-in header: only small bodies are read
        r = await api.c.post("/api/receipt", json=big)
        assert r.status_code == 413
        # a wrong header: refused without reading the body
        r = await api.c.post("/api/receipt", content=b"{" * (3 << 20), headers={"X-Init-Data": "auth_date=1&hash=00"})
        assert r.status_code == 401
        # deeply nested JSON: a clean refusal, not a crash
        r = await api.c.post("/api/me", content=b"[" * 50000)
        assert r.status_code == 401
        # the real app (header + body) still works
        assert (await api.post("/api/me", CUSTOMER)).status_code == 200


async def test_headers_and_pop_up_picture(tmp_path):
    import base64
    import io

    from PIL import Image
    async with team_harness(tmp_path) as h, Api(h) as api:
        await setup_team(h, api)
        page = await api.c.get("/app")
        assert "max-age=31536000" in page.headers["strict-transport-security"]
        png = io.BytesIO()
        Image.new("RGB", (30, 20), (0, 200, 0)).save(png, "PNG")
        from tests.test_staff import ADMIN
        res = await api.ok("/api/staff/announcement", OWNER, save={
            "title": "Hi", "image": "data:image/png;base64," + base64.b64encode(png.getvalue()).decode()})
        pic = await api.c.get(res["live"]["image"])
        assert pic.headers["content-type"] == "image/png" and pic.headers["x-content-type-options"] == "nosniff"


async def test_a_rejected_rider_waits_a_week(tmp_path):
    import pytest
    async with Harness(tmp_path) as h:
        b = h.bot
        b.store.save_application(CUSTOMER["id"], status="rejected", decided_at=time.time() - 86400)
        with pytest.raises(ValueError, match="apply again after"):
            await b.apply_from_app(CUSTOMER, {"vehicle": "bike"}, None)
        b.store.save_application(CUSTOMER["id"], status="rejected", decided_at=time.time() - 8 * 86400)
        with pytest.raises(Exception) as e:   # past the week: on to the usual checks (here: the phone)
            await b.apply_from_app(CUSTOMER, {"vehicle": "bike"}, None)
        assert "apply again" not in str(e.value)

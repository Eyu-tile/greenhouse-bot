"""Background messages: the app gets its answer at once, Telegram messages follow in order."""
from __future__ import annotations

import asyncio

from tests.fake_telegram import FakeTelegram
from tests.test_flow import CUSTOMER, STAFF_CHAT
from tests.test_staff import ADMIN, Api, place_delivery, setup_team, team_harness


class SlowTelegram(FakeTelegram):
    """Telegram that takes a while to answer, like on a busy evening."""
    delay = 0.0

    async def do_request(self, url, method, request_data=None, **kw):
        if self.delay:
            await asyncio.sleep(self.delay)
        return await super().do_request(url, method, request_data, **kw)


def bot_of(h):
    return h.app.bot_data["restaurant_bot"]


async def test_order_and_accept_answer_before_telegram_and_messages_keep_order(tmp_path):
    async with team_harness(tmp_path, background_messages=True) as h, Api(h) as api:
        slow = SlowTelegram()
        slow.__dict__.update(h.fake.__dict__)       # same recorded messages, now slow
        h.app.bot._request = (slow, slow)            # type: ignore[attr-defined]
        h.fake = slow
        await setup_team(h, api)
        await bot_of(h).settle()

        slow.delay = 0.3
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await place_delivery(api)
        o = bot_of(h).store.latest_order(CUSTOMER["id"])
        await api.ok("/api/staff/action", ADMIN, id=o.id, action="accept", eta=15)
        took = loop.time() - t0
        assert took < 0.3, f"the app waited {took:.2f}s for Telegram"

        await bot_of(h).settle()
        text = h.all_text()
        assert "Ready in about" in text
        # the order's own messages to the customer went out in the order they happened
        got = text.index("#" + o.code) if ("#" + o.code) in text else text.index(o.code)
        assert got < text.index("Ready in about")
        # the staff group got the new order's card and it shows the accepted order
        card = slow.messages[(STAFF_CHAT, bot_of(h).store.get_order(o.id).kitchen_msg_id)]
        assert "15" in card.text or "Accepted" in card.text or "accepted" in card.text.lower()


async def test_a_rush_of_changes_sends_only_the_newest_group_card(tmp_path):
    async with team_harness(tmp_path, background_messages=True) as h, Api(h) as api:
        await setup_team(h, api)
        await place_delivery(api)
        b = bot_of(h)
        await b.settle()
        o = b.store.latest_order(CUSTOMER["id"])
        before = sum(1 for m, p in h.fake.calls if m == "editMessageText" and p.get("chat_id") == STAFF_CHAT)
        # five updates of the same card asked for at once: only the newest is worth sending
        for _ in range(5):
            await b.later_card(h.app, b.store.get_order(o.id))
        await b.settle()
        after = sum(1 for m, p in h.fake.calls if m == "editMessageText" and p.get("chat_id") == STAFF_CHAT)
        assert after - before == 1


async def test_a_failing_message_does_not_stop_the_next_one(tmp_path):
    async with team_harness(tmp_path, background_messages=True) as h:
        b = bot_of(h)
        sent = []

        async def boom():
            raise RuntimeError("telegram down")

        async def ok(n):
            await asyncio.sleep(0.01)
            sent.append(n)

        await b.later(("chat", 1), ("first", ok(1)), ("broken", boom()))
        await b.later(("chat", 1), ("second", ok(2)))
        await b.later(("chat", 2), ("other", ok(3)))
        await b.settle()
        assert sent.index(1) < sent.index(2) and 3 in sent

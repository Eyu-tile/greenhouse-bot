"""Shared helpers for the adversarial end-to-end scenarios."""
from __future__ import annotations

import re

import httpx
from telegram.error import BadRequest, Forbidden, TimedOut

from bot import web_app
from tests.fake_telegram import FakeTelegram
from tests.test_flow import CUSTOMER, STAFF_CHAT, Harness
from tests.test_staff import ADMIN, COOK, OWNER, RIDER, RIDER2, Api, setup_team, team_harness
from webapp import sign_init_data

TOKEN = "123:TEST"
CUSTOMER2 = {"id": 1002, "is_bot": False, "first_name": "Bethel"}
CUSTOMER3 = {"id": 1003, "is_bot": False, "first_name": "Chala"}


def bot_of(h):
    return h.app.bot_data["restaurant_bot"]


class SafeApi(Api):
    """Like tests.test_staff.Api, but app exceptions become HTTP 500 instead of raising in the test."""

    def __init__(self, h):
        self.h = h
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(app=web_app(h.app), raise_app_exceptions=False),
                                   base_url="http://app")

    async def raw(self, path: str, body) -> httpx.Response:
        return await self.c.post(path, json=body)


class FailingTelegram(FakeTelegram):
    """FakeTelegram that can fail sends to chosen chats, or enforce Telegram's 4096-char limit."""

    def __init__(self):
        super().__init__()
        self.fail: dict[int, str] = {}
        self.enforce_length = False

    def _handle(self, api, p):
        if api in ("sendMessage", "sendPhoto", "editMessageText", "sendDocument") and "chat_id" in p:
            kind = self.fail.get(int(p["chat_id"]))
            if kind == "forbidden":
                raise Forbidden("Forbidden: bot was blocked by the user")
            if kind == "timeout":
                raise TimedOut("Timed out")
            text = p.get("text") or p.get("caption") or ""
            if self.enforce_length and len(text) > (4096 if "text" in p else 1024):
                raise BadRequest("Message is too long")
        return super()._handle(api, p)


def failing_harness(tmp_path, **kw) -> Harness:
    h = team_harness(tmp_path, **kw)
    fake = FailingTelegram()
    # rebuild the app around the failing fake
    from bot import build_app
    h.fake = fake
    h.app = build_app(h.cfg, request=fake, sync_menu=False)
    h.bot = h.app.bot_data["restaurant_bot"]
    from tests.test_flow import EASY_RULES
    h.bot.save_rules(kw.get("rules", EASY_RULES))
    return h


PICKUP = {"cart": {"burger-3": 1}, "fulfillment": "pickup", "payment": "cash"}
DELIVERY = {"cart": {"burger-3": 2}, "fulfillment": "delivery", "address": "Hermata, blue gate",
            "phone": "0917000111", "notes": "extra hot", "payment": "cash"}


def raw_html_from_user(texts, needles):
    """Texts that contain a user-supplied HTML-ish fragment unescaped."""
    bad = []
    for t in texts:
        for n in needles:
            if re.search(re.escape(n), t, re.IGNORECASE):
                bad.append((n, t[:200]))
    return bad

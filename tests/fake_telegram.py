"""In-process stand-in for the Telegram Bot API, for end-to-end tests without a real bot.

Plug it into python-telegram-bot with ApplicationBuilder().request(FakeTelegram(...)).
Every API call the bot makes is recorded; messages get ids so tests can press their buttons.
"""
from __future__ import annotations

import itertools
import json
import time
from dataclasses import dataclass, field

from telegram.request import BaseRequest, RequestData

BOT_USER = {"id": 999, "is_bot": True, "first_name": "GreenHouseBot", "username": "greenhouse_test_bot"}


@dataclass
class Sent:
    method: str
    chat_id: int
    message_id: int
    text: str
    markup: dict | None
    params: dict = field(default_factory=dict)
    photo: bool = False

    def buttons(self) -> list[tuple[str, str]]:
        if not self.markup:
            return []
        return [(b["text"], b.get("callback_data") or b.get("url", ""))
                for row in self.markup.get("inline_keyboard", []) for b in row]


class FakeTelegram(BaseRequest):
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.messages: dict[tuple[int, int], Sent] = {}
        self.log: list[Sent] = []
        self._ids = itertools.count(100)
        self.deleted: set[tuple[int, int]] = set()

    async def initialize(self) -> None: ...
    async def shutdown(self) -> None: ...

    @property
    def read_timeout(self) -> float:
        return 5.0

    async def do_request(self, url, method, request_data: RequestData | None = None, **kw):
        if "/file/bot" in url:  # downloading a file a customer sent (a receipt screenshot)
            return 200, b"\xff\xd8\xff fake jpeg"
        api = url.rsplit("/", 1)[-1]
        params = {}
        if request_data is not None:
            for k, v in request_data.json_parameters.items():
                try:
                    params[k] = json.loads(v)
                except (json.JSONDecodeError, TypeError):
                    params[k] = v
        self.calls.append((api, params))
        result = self._handle(api, params)
        return 200, json.dumps({"ok": True, "result": result}).encode()

    # ------------------------------------------------------------------
    def _message(self, chat_id: int, message_id: int, text: str, markup, photo: bool = False) -> dict:
        chat = {"id": chat_id, "type": "private" if chat_id > 0 else "supergroup"}
        if chat_id < 0:
            chat["title"] = "Staff"
        else:
            chat["first_name"] = "Customer"
        m = {"message_id": message_id, "date": int(time.time()), "chat": chat, "from": BOT_USER}
        if photo:
            m["photo"] = [{"file_id": "p", "file_unique_id": "p", "width": 1, "height": 1}]
            m["caption"] = text
        else:
            m["text"] = text
        if markup and "inline_keyboard" in markup:  # Telegram only echoes inline keyboards
            m["reply_markup"] = markup
        return m

    def _record(self, method, chat_id, message_id, text, markup, params, photo=False) -> dict:
        s = Sent(method, chat_id, message_id, text, markup, params, photo)
        self.messages[(chat_id, message_id)] = s
        self.log.append(s)
        return self._message(chat_id, message_id, text, markup, photo)

    def _handle(self, api: str, p: dict):
        if api == "getMe":
            return BOT_USER
        if api in ("sendMessage", "sendPhoto"):
            text = p.get("text") or p.get("caption") or ""
            return self._record(api, int(p["chat_id"]), next(self._ids), text, p.get("reply_markup"), p,
                                photo=api == "sendPhoto")
        if api == "sendDocument":
            return self._record(api, int(p["chat_id"]), next(self._ids), p.get("caption", ""), None, p)
        if api == "sendInvoice":
            return self._record(api, int(p["chat_id"]), next(self._ids), p.get("title", ""), None, p)
        if api == "copyMessage":
            mid = next(self._ids)
            self._record(api, int(p["chat_id"]), mid, f"<copy of {p['message_id']}>", p.get("reply_markup"), p)
            return {"message_id": mid}
        if api in ("editMessageText", "editMessageReplyMarkup", "editMessageMedia", "editMessageCaption"):
            key = (int(p["chat_id"]), int(p["message_id"]))
            old = self.messages.get(key)
            text = p.get("text") or (p.get("media") or {}).get("caption") or (old.text if old else "")
            markup = p.get("reply_markup") if "reply_markup" in p else (None if api != "editMessageText" else None)
            photo = api == "editMessageMedia" or bool(old and old.photo and api != "editMessageText")
            return self._record(api, key[0], key[1], text, markup, p, photo=photo)
        if api == "getFile":
            return {"file_id": p["file_id"], "file_unique_id": "f", "file_size": 11, "file_path": "photos/r.jpg"}
        if api == "deleteMessage":
            self.deleted.add((int(p["chat_id"]), int(p["message_id"])))
            return True
        if api in ("answerCallbackQuery", "sendChatAction", "answerPreCheckoutQuery",
                   "deleteWebhook", "setMyCommands"):
            return True
        raise AssertionError(f"FakeTelegram: unhandled method {api} {p}")

    # ---- helpers for tests ---------------------------------------------
    def last(self, chat_id: int) -> Sent:
        for s in reversed(self.log):
            if s.chat_id == chat_id and s.method != "copyMessage":
                return s
        raise AssertionError(f"no message in chat {chat_id}")

    def texts(self, chat_id: int) -> list[str]:
        return [s.text for s in self.log if s.chat_id == chat_id]

    def find_button(self, chat_id: int, label_part: str) -> tuple[Sent, str]:
        """Most recent live message in chat with a button containing label_part -> (message, callback_data)."""
        seen = set()
        for s in reversed(self.log):
            if s.chat_id != chat_id or (s.chat_id, s.message_id) in seen | self.deleted:
                continue
            seen.add((s.chat_id, s.message_id))
            current = self.messages[(s.chat_id, s.message_id)]
            for text, data in current.buttons():
                if label_part.lower() in text.lower():
                    return current, data
        raise AssertionError(f"no button containing {label_part!r} in chat {chat_id}")

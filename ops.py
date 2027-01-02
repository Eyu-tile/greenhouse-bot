"""Running the shop day to day, on top of staff.py:

  rider sign-up    "Become a rider" in the bot: own phone (shared from Telegram), vehicle, plate, a
                   photo → the owner approves or rejects (in the chat or the staff app)
  on/off duty      only riders on duty get new delivery jobs
  watchdog         every minute: re-ping admins about orders nobody answered, apologise to a
                   customer kept waiting, warn when a ready delivery has no rider, remind the
                   kitchen about scheduled orders, send the day's summary at closing time, and
                   keep a free server awake
  protection       blocked customers, a limit on open orders, a verified phone before the first
                   cash order
  delivery         zone + fee by distance, the 4-digit handover code, "rider 2 min away"
  cash             what each rider holds, and the admin confirming they handed it over
  reports          today / 7 / 30 days, a CSV file, the daily summary
  customer extras  history + order again, saved places, cancel while new, rate the rider,
                   promo codes, loyalty reward, scheduled orders, Chapa online payment
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import logging
import math
import re
import secrets
import time
from collections import Counter, defaultdict
from html import escape

import httpx
from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Kb
from telegram import InputFile, KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update, WebAppInfo
from telegram.error import TelegramError

import builder as B
import db
import rules as R
from chapa import Chapa, ChapaError, paid_enough
from db import Order, Session
from i18n import lang_of, tr
from i18n_extra import t
from staff import ADMIN, KITCHEN, MANAGERS, OPERATOR, OWNER, RIDER, distance_km, order_lines, ride_minutes, valid_point

DB_ALARM_SECONDS = 3 * 60  # changes waiting this long for Turso: tell the owners
log = logging.getLogger("greenhouse-bot")

VEHICLES = {"moto": "🏍 Motorbike", "bike": "🚲 Bicycle", "foot": "🚶 On foot", "car": "🚗 Car"}
NEAR_MINUTES = 2.5
OVERDUE_GRACE = 15 * 60       # how late past the promised time before we apologise
CHAPA_RECHECK = 5 * 60        # how often the watchdog asks Chapa about unfinished payments
_CSV_RISKY = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value):
    """A spreadsheet cell that can't start a formula."""
    if isinstance(value, str) and value.startswith(_CSV_RISKY):
        return "'" + value
    return value


class NeedPhone(ValueError):
    """The first cash order needs the customer's own phone number, shared from Telegram."""


# quick tags a customer can tap about the rider (the app shows the good ones after 4-5 stars, the others below)
FEEDBACK_TAGS = {"on_time": "On time", "friendly": "Friendly", "careful": "Careful with the food",
                 "late": "Late", "rude": "Not polite", "cold": "Food arrived cold", "lost": "Hard to find me"}
FEEDBACK_MAX = 500
RIDER_REAPPLY = 7 * 86400   # a rejected rider can apply again after a week
BROADCAST_GAP = 20 * 3600   # one offer message a day at most: more and people block the bot
DAILY_DEFAULT = {"on": False, "time": "11:30", "days": [0, 1, 2, 3, 4, 5, 6], "text": "", "dish": "auto"}
DAILY_WINDOW = 120           # minutes after the set time it may still go out (shop opening late, a restart)
DAILY_AFTER_OFFER = 12 * 3600  # an offer message went out this recently: no daily message today


ANN_THEMES = {"holiday": "🎉", "hot": "🔥", "new": "🍔", "info": "📢"}   # look of the pop-up -> its default emoji


def clean_feedback(text, tags) -> str:
    """'Tag, Tag: their words' from the app's free text and tag keys (unknown tags dropped)."""
    words = re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()[:FEEDBACK_MAX]
    keys = [k for k in (tags if isinstance(tags, list) else []) if isinstance(k, str) and k in FEEDBACK_TAGS]
    labels = ", ".join(FEEDBACK_TAGS[k] for k in dict.fromkeys(keys))
    return f"{labels}: {words}" if labels and words else labels or words


DRINKS = ("shake", "juice", "beverage", "drink", "coffee", "tea", "smoothie", "soda")


def eating_minutes(menu, o: Order) -> int:
    """A guess at when the customer has finished eating, counted from the hand-over: drinks only go
    quickly, one meal takes about 20 minutes, a big family order longer; pickups add the trip home."""
    food = drink = 0
    for key, name, qty, _ in order_lines(menu, o):
        item = menu.item(key.partition(":")[0])
        what = f"{item.category_id if item else ''} {name}".lower()
        if any(d in what for d in DRINKS):
            drink += qty
        else:
            food += qty
    minutes = 20 + min(25, 3 * max(0, food - 1)) if food else 10 if drink else 20
    return minutes + (0 if o.is_delivery else 10)


def ask_rating_at(menu, o: Order, tz_hours: int, now: float | None = None) -> float:
    """When to ask "how was it?": after the meal, but not at night (then 9:00 the next morning)."""
    at = (o.done_at or now or time.time()) + eating_minutes(menu, o) * 60
    hour = R.local(at, tz_hours).tm_hour
    if hour >= 22 or hour < 7:
        day = (at + tz_hours * 3600) // 86400 + (1 if hour >= 22 else 0)
        at = day * 86400 + 9 * 3600 - tz_hours * 3600
    return at


def _stars(value) -> int | None:
    """1-5 stars from the app or a button, None for nothing or nonsense."""
    try:
        n = int(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError, OverflowError):
        return None
    return max(1, min(5, n)) if n else None


class OpsMixin:
    """Mixed into RestaurantBot (bot.py), after StaffMixin."""

    # =========================================================================
    # settings kept as JSON
    # =========================================================================
    def _json_setting(self, key: str, default):
        try:
            value = json.loads(self.store.get_setting(key, "") or "null")
        except ValueError:
            value = None
        return value if isinstance(value, type(default)) else default

    def _save_json(self, key: str, value) -> None:
        self.store.set_setting(key, json.dumps(value, separators=(",", ":")))

    @property
    def rules(self) -> dict:
        return R.merge_rules(self.store.get_setting("rules", ""))

    def save_rules(self, new: dict) -> dict:
        rules = R.clean_rules(new, self.rules)
        self._save_json("rules", rules)
        return rules

    # ---- how customers pay: cash on/off and the transfer accounts (owner only) ----
    # ---- payment accounts: where customers send money, so the best-guarded setting ----
    # Saved with a seal (HMAC) made from the bot token, which only the server has: a value written into
    # the database by anyone else (a leaked database token) is ignored and the owners are told. An account
    # customers haven't been shown before goes live only when the owner who made the change taps Confirm in
    # their own Telegram chat with the bot: a stolen app session alone can't redirect money.
    PAY_CONFIRM_SECONDS = 10 * 60

    def _pay_seal(self, p: dict) -> str:
        key = hmac.new(self.cfg.bot_token.encode(), b"greenhouse payment accounts v1", hashlib.sha256).digest()
        body = json.dumps({"cash": p["cash"], "accounts": p["accounts"]}, sort_keys=True, separators=(",", ":"))
        return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()

    def _default_payments(self) -> dict:
        r = self.source.menu.restaurant
        accounts = [{"name": a.get("name", ""), "account": a.get("account", ""), "holder": a.get("holder", ""), "on": True}
                    for a in r.transfer_accounts if a.get("account")]
        try:
            return {"cash": r.cash, "accounts": R.clean_accounts(accounts)}
        except ValueError:
            return {"cash": r.cash, "accounts": []}

    @property
    def payments(self) -> dict:
        """The owner's payment settings; until the owner saves any (or if the saved ones lost their seal),
        the ones in restaurant.json."""
        saved = self._json_setting("payments", {})
        if saved.get("accounts") is not None:
            try:
                got = R.clean_payments(saved)
                if hmac.compare_digest(str(saved.get("seal", "")), self._pay_seal(got)):
                    return got
                self._pay_tampered(saved)
            except ValueError:
                log.warning("saved payment settings unreadable: using restaurant.json")
        return self._default_payments()

    def _pay_tampered(self, saved: dict) -> None:
        """Saved accounts without a good seal: not from this server. Once per value, warn every owner."""
        mark = hashlib.sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest()
        if self.__dict__.get("_pay_alerted") == mark:
            return
        self.__dict__["_pay_alerted"] = mark
        log.warning("SECURITY: payment accounts in the database carry no valid seal; ignored")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._quietly(self.dm(self.ctx, self.ids_with_role(OWNER),
            "🚨 <b>Security alert</b>\nThe payment accounts saved in the database were changed outside GREEN HOUSE "
            "(not through the staff app). They are <b>ignored</b>: customers see the accounts from the original "
            "settings.\n\nOpen the staff app → Shop → Payment accounts, check them and save again. Then change "
            "the database password (Turso token)."), "payment tamper alert"))

    def _store_payments(self, got: dict) -> None:
        self._save_json("payments", {**got, "seal": self._pay_seal(got)})

    def _pay_lines(self, old: dict, got: dict) -> list[str]:
        before = {a["name"]: a for a in old["accounts"]}
        after = {a["name"]: a for a in got["accounts"]}
        lines = []
        if old["cash"] != got["cash"]:
            lines.append("💵 Cash: " + ("on" if got["cash"] else "off"))
        for name, a in after.items():
            b = before.get(name)
            shown = "" if a["on"] else " (hidden)"
            if not b:
                lines.append(f"➕ {escape(name)}: <code>{escape(a['account'])}</code>"
                             + (f" ({escape(a['holder'])})" if a["holder"] else "") + shown)
            elif (b["account"], b["holder"], b["on"]) != (a["account"], a["holder"], a["on"]):
                if b["account"] != a["account"]:
                    lines.append(f"✏️ {escape(name)}: <code>{escape(b['account'])}</code> → <code>{escape(a['account'])}</code>{shown}")
                else:
                    lines.append(f"✏️ {escape(name)}" + (f": holder {escape(a['holder'] or '-')}" if b["holder"] != a["holder"] else "")
                                 + (" now shown" if a["on"] and not b["on"] else " now hidden" if b["on"] and not a["on"] else ""))
        lines += [f"➖ {escape(name)} removed" for name in before if name not in after]
        return lines

    async def _apply_payments(self, old: dict, got: dict, by: int) -> None:
        self._store_payments(got)
        log.info("payment settings changed by %s", by)
        lines = self._pay_lines(old, got)
        if lines:
            await self._quietly(self.dm(self.ctx, self.ids_with_role(OWNER), f"💳 {escape(self.staff_name(by))} changed "
                                        "the payment accounts customers see:\n" + "\n".join(lines)), "payment change note")

    def pending_payments(self, by: int) -> dict | None:
        """The change this owner saved and hasn't confirmed in Telegram yet (and that hasn't expired)."""
        p = self.__dict__.get("_pay_pending")
        if p and p["by"] == by and time.time() - p["at"] < self.PAY_CONFIRM_SECONDS:
            return p
        return None

    async def save_payments(self, new: dict, by: int) -> dict:
        """Check the owner's change. Hiding or removing accounts and switching cash apply at once; an account
        customers haven't been shown before waits for the owner's Confirm in Telegram.
        Returns {"live": bool}: False while it waits."""
        old = self.payments
        got = R.clean_payments(new)
        fresh = R.new_payees(old, got)
        if not fresh:
            await self._apply_payments(old, got, by)
            self.__dict__.pop("_pay_pending", None)
            return {"live": True}
        token = secrets.token_urlsafe(12)
        text = ("🔐 <b>Confirm the payment accounts</b>\nSomeone using your GREEN HOUSE staff app wants customers "
                "to pay into:\n" + "\n".join(f"• <b>{escape(a['name'])}</b>: <code>{escape(a['account'])}</code>"
                                               + (f" ({escape(a['holder'])})" if a["holder"] else "") for a in fresh)
                + "\n\nAll changes:\n" + "\n".join(self._pay_lines(old, got))
                + "\n\nNothing changes for customers until you tap <b>Confirm</b> (within 10 minutes). "
                "<b>If this wasn't you, tap Cancel</b>: someone has your staff app.")
        kb = Kb([[Btn("✅ Confirm", callback_data=f"payok:{token}"), Btn("✖ Cancel", callback_data=f"payno:{token}")]])
        if not await self.dm(self.ctx, [by], text, kb):
            raise ValueError("Open the bot chat in Telegram and press Start first: new accounts are confirmed there.")
        self.__dict__["_pay_pending"] = {"token": token, "by": by, "at": time.time(), "data": got,
                                         "base": self._pay_seal(old)}
        log.info("payment change by %s waits for confirmation", by)
        return {"live": False}

    async def confirm_payments(self, token: str, user_id: int, yes: bool) -> str:
        """The owner's tap on Confirm or Cancel in Telegram. Returns what to tell them. A tap by anyone else
        changes nothing and leaves the request open for the owner."""
        p = self.__dict__.get("_pay_pending")
        if not p or not hmac.compare_digest(p["token"], token or ""):
            return "This request is no longer open. Nothing was changed."
        if p["by"] != user_id or self.role_of(user_id) != OWNER:
            log.warning("SECURITY: payment confirmation tapped by %s, not by the owner who asked", user_id)
            return "Only the owner who made this change can confirm it."
        self.__dict__.pop("_pay_pending", None)
        if not yes:
            log.info("payment change cancelled by %s", user_id)
            await self._quietly(self.dm(self.ctx, self.ids_with_role(OWNER), f"🛑 {escape(self.staff_name(user_id))} "
                                        "cancelled a change to the payment accounts. Nothing changed for customers.",
                                        skip=user_id), "payment cancel note")
            return "Cancelled. Customers still see the same accounts.\nIf you didn't start this, remove the staff " \
                   "app's access: close it on other phones, and ask us to change the bot token."
        if time.time() - p["at"] >= self.PAY_CONFIRM_SECONDS:
            return "Too late: this request expired. Save it again in the staff app."
        old = self.payments
        if not hmac.compare_digest(self._pay_seal(old), p["base"]):
            return "The accounts changed since this request. Save it again in the staff app."
        await self._apply_payments(old, p["data"], user_id)
        return "✅ Done: customers see the new payment accounts now."

    # ---- build your own burger: pieces and prices (builder.py) ----
    @property
    def builder(self) -> dict:
        return B.load(self._json_setting("builder", {}))

    async def save_builder(self, new: dict, by: int, role: str) -> dict:
        """Save the pieces and prices. An admin's price changes are sent to the owners."""
        old = self.builder
        got = B.clean(new)
        self._save_json("builder", got)
        log.info("burger builder changed by %s", by)
        before = {p["id"]: p for p in old["pieces"]}
        lines = []
        if old["on"] != got["on"]:
            lines.append("🍔 Build your burger: " + ("on" if got["on"] else "off"))
        if old["base"] != got["base"]:
            lines.append(f"Base price: {self.menu.money(old['base'])} → {self.menu.money(got['base'])}")
        for p in got["pieces"]:
            b = before.get(p["id"])
            if b and b["price"] != p["price"]:
                lines.append(f"{escape(p['name'])}: {self.menu.money(b['price'])} → {self.menu.money(p['price'])}")
            elif not b:
                lines.append(f"➕ {escape(p['name'])}: {self.menu.money(p['price'])}")
        if lines and role != OWNER:
            await self._quietly(self.dm(self.ctx, self.ids_with_role(OWNER), f"🍔 {escape(self.staff_name(by))} changed "
                                        "the burger builder:\n" + "\n".join(lines[:20])), "builder change note")
        return got

    @property
    def promos(self) -> dict:
        return self._json_setting("promos", {})

    @property
    def sale(self) -> dict:
        """The owner's discount on the menu (dates, % or birr off, which dishes); {} when there's none."""
        return self._json_setting("sale", {})

    @property
    def customer_cash(self) -> bool:
        """Customers ordering themselves may pay cash: cash is on and the owner lets online orders use it.
        (Orders the team takes on the phone or at a table follow the cash switch alone.)"""
        return bool(self.menu.restaurant.cash and self.rules["limits"].get("cash_online"))

    def live_sale(self) -> dict | None:
        """The discount, while it's on (None before its first day and after its last)."""
        s = self.sale
        return s if R.sale_live(s, time.time(), self.cfg.tz_offset_hours) else None

    def sale_info(self, staff: bool = False) -> dict | None:
        """The discount for the screens: customers see it only while it's on; the owner sees it before too."""
        s = self.sale
        w = R.sale_window(s, self.cfg.tz_offset_hours)
        if not w:
            return None
        now = time.time()
        if now >= w[1] or (now < w[0] and not staff):
            return None
        out = {"kind": s["kind"], "value": s["value"], "scope": s["scope"], "cats": s["cats"], "items": s["items"],
               "from": s["from"], "to": s["to"], "title": s.get("title", ""), "until": w[1], "starts": w[0],
               "live": w[0] <= now < w[1], "pack": R.sale_on_pack(s), "fee": R.sale_on_fee(s)}
        return out

    # ---- the pop-up announcement in the app (holiday offers, new dishes, news) ----
    @property
    def announcement(self) -> dict:
        return self._json_setting("announcement", {})

    def save_announcement(self, data: dict, by: int) -> dict:
        """Check and save what an owner or admin wrote. A new id each time, so customers see it again."""
        if not isinstance(data, dict):
            raise ValueError("Check the announcement.")
        old = self.announcement
        if data.get("on") is False and set(data) <= {"on"}:   # just switching it off
            if old:
                old["on"] = False
                self._save_json("announcement", old)
            return old
        line = lambda v, n: re.sub(r"\s+", " ", v if isinstance(v, str) else "").strip()[:n]
        title, text = line(data.get("title"), 60), (data.get("text") if isinstance(data.get("text"), str) else "").strip()[:240]
        if not title:
            raise ValueError("Write a title.")
        theme = data.get("theme") if data.get("theme") in ANN_THEMES else "hot"
        emoji = line(data.get("emoji"), 8) or ANN_THEMES[theme]
        code = R.clean_code(data.get("code") if isinstance(data.get("code"), str) else "")
        if code and code not in self.promos:
            raise ValueError(f"There is no promo code {code}. Make it first (below), or leave the code empty.")
        action = data.get("action") if isinstance(data.get("action"), str) else "menu"
        if action.startswith("cat:") and not any(c.id == action[4:] for c in self.menu.categories):
            action = "menu"
        if action not in ("menu", "code") and not action.startswith("cat:"):
            action = "menu"
        if action == "code" and not code:
            action = "menu"
        try:
            days = max(0, min(60, int(data.get("days") or 0)))
        except (TypeError, ValueError):
            days = 0
        starts, until = None, None
        if data.get("from") or data.get("to"):   # chosen days: from the first day's morning to the last day's night
            w = R.sale_window({"on": True, "from": data.get("from"), "to": data.get("to")}, self.cfg.tz_offset_hours)
            if not w or w[1] <= w[0]:
                raise ValueError("Choose the first and the last day (the last on or after the first).")
            if w[1] <= time.time():
                raise ValueError("Those days are over already.")
            if (w[1] - w[0]) / 86400 > 92:
                raise ValueError("A pop-up shows for 92 days at most.")
            starts, until = w
        image = data.get("image")
        if image == "keep":
            image = self.store.get_setting("announcement_image", "")
        elif image:
            from webapp import decode_upload
            got = decode_upload(image)
            if not got or got[1] != "photo" or len(got[0]) > 1 << 20:
                raise ValueError("That photo didn't work. Try a JPG or PNG under 1 MB.")
            import base64
            image = base64.b64encode(got[0]).decode()
        self.store.set_setting("announcement_image", image or "")
        now = time.time()
        ann = {"id": int(now * 1000), "on": bool(data.get("on", True)), "theme": theme, "emoji": emoji,
               "title": title, "text": text, "code": code, "action": action,
               "until": until or (now + days * 86400 if days else None), "starts": starts,
               "image": bool(image), "by": by, "at": now}
        self._save_json("announcement", ann)
        log.info("announcement %s by %s", "posted" if ann["on"] else "saved (off)", by)
        return ann

    def public_announcement(self) -> dict | None:
        a = self.announcement
        if not a or not a.get("on") or (a.get("until") and time.time() > a["until"]) \
                or (a.get("starts") and time.time() < a["starts"]):
            return None
        promo = self.promos.get(a.get("code") or "")
        offer = ""
        if promo and promo.get("active", True) and not (promo.get("until") and time.time() > promo["until"]):
            offer = f"{promo['value']}%" if promo["kind"] == "percent" else f"{promo['value'] // 100} birr"
        code = a.get("code") if offer else ""
        return {"id": a["id"], "theme": a["theme"], "emoji": a["emoji"], "title": a["title"], "text": a["text"],
                "code": code, "offer": offer, "action": a["action"] if code or a["action"] != "code" else "menu",
                "until": a.get("until"), "image": f"/app/banner.jpg?v={a['id']}" if a.get("image") else ""}

    def announcement_image(self) -> bytes:
        import base64
        raw = self.store.get_setting("announcement_image", "")
        try:
            return base64.b64decode(raw) if raw else b""
        except ValueError:
            return b""

    # ---- sending the pop-up to customers as a Telegram message ----
    @property
    def broadcast_info(self) -> dict:
        return self._json_setting("broadcast", {})

    def offer_reach(self) -> int:
        return max(0, self.store.count_offer_chats() - len(self.blocked))

    def broadcast_ready(self) -> str:
        """Why the pop-up can't be sent now ("" when it can)."""
        a = self.public_announcement()
        if not a:
            return "Post the pop-up first: nothing is showing right now."
        b = self.broadcast_info
        if b.get("ann_id") == a["id"]:
            return "This pop-up was already sent. Post a new one to send again."
        if b and not b.get("done") and time.time() - b.get("touched", b.get("at", 0)) < 600:
            return "Still sending the last one. Try again when it's done."
        if b and time.time() - b.get("at", 0) < BROADCAST_GAP:
            left = BROADCAST_GAP - (time.time() - b["at"])
            return (f"You sent one {int((time.time() - b['at']) // 3600)} h ago. One a day at most, or people block "
                    f"the bot: try again in {int(left // 3600)} h {int(left % 3600 // 60)} min.")
        return ""

    def start_broadcast(self, by: int) -> dict:
        why = self.broadcast_ready()
        if why:
            raise ValueError(why)
        a = self.public_announcement()
        now = time.time()
        info = {"ann_id": a["id"], "title": a["title"], "by": by, "at": now, "touched": now,
                "total": self.offer_reach(), "sent": 0, "failed": 0, "after": 0, "done": False}
        self._save_json("broadcast", info)
        log.info("offer message to %s customers started by %s", info["total"], by)
        self.__dict__["_broadcast_task"] = self.app.create_task(self.run_broadcast(), name="broadcast")
        return info

    def offer_message(self, a: dict, lang: str) -> tuple[str, Kb]:
        text = f"{escape(a['emoji'])} <b>{escape(a['title'])}</b>"
        if a.get("text"):
            text += "\n\n" + escape(a["text"])
        if a.get("code"):
            text += "\n\n" + tr(lang, "offer_code", code=escape(a["code"]), offer=escape(a["offer"]))
        if a.get("until"):
            day = time.strftime("%d %b", R.local(a["until"], self.cfg.tz_offset_hours))
            text += "\n<i>" + tr(lang, "offer_until", d=day) + "</i>"
        rows = []
        if self.cfg.webapp_url:
            rows.append([Btn(tr(lang, "offer_open"), web_app=WebAppInfo(self.cfg.webapp_url))])
        rows.append([Btn(tr(lang, "offer_stop"), callback_data="of:off")])
        return text, Kb(rows)

    async def run_broadcast(self, *_args) -> None:
        """Send the live pop-up to every customer who hasn't turned offers off, a batch at a time, saving where
        it got to (a restart carries on from there). The bot's rate limiter keeps the pace Telegram allows."""
        from bot import tg_retry
        from telegram.error import Forbidden
        info = self.broadcast_info
        a = self.public_announcement()
        if not info or info.get("done"):
            return
        if not a or a["id"] != info.get("ann_id"):   # turned off or replaced meanwhile: stop here
            info.update(done=True, stopped=True)
            self._save_json("broadcast", info)
            return
        photo = self.announcement_image() if a.get("image") else b""
        photo_id = None
        blocked = self.blocked
        while True:
            chats = self.store.offer_chats(info["after"], 100)
            if not chats:
                break
            for user_id, chat_id, lang in chats:
                if self.stopping:   # shutting down: the next instance carries on from here
                    break
                info["after"] = user_id
                if str(user_id) in blocked:
                    continue
                text, kb = self.offer_message(a, lang_of(lang) if lang else "en")
                try:
                    if photo:
                        m = await tg_retry(self.app.bot.send_photo, chat_id, photo_id or photo, caption=text,
                                           reply_markup=kb)
                        photo_id = photo_id or (m.photo[-1].file_id if m and m.photo else None)
                    else:
                        await tg_retry(self.app.bot.send_message, chat_id, text, reply_markup=kb)
                    info["sent"] += 1
                except Forbidden:
                    info["failed"] += 1
                except TelegramError as e:
                    info["failed"] += 1
                    log.warning("offer message to chat %s failed: %s", chat_id, e)
            info["touched"] = time.time()
            self._save_json("broadcast", info)
            if self.stopping:
                return
            if self.public_announcement() is None or self.announcement.get("id") != info["ann_id"]:
                info["stopped"] = True
                break
        info.update(done=True, touched=time.time())
        self._save_json("broadcast", info)
        log.info("offer message done: %s sent, %s failed", info["sent"], info["failed"])
        note = (f"📨 Your offer <b>{escape(info.get('title', ''))}</b> reached {info['sent']} customer(s)."
                + (f"\n{info['failed']} couldn't get it (they blocked the bot)." if info["failed"] else "")
                + ("\nIt stopped early because the pop-up was turned off or changed." if info.get("stopped") else ""))
        try:
            await tg_retry(self.app.bot.send_message, info["by"], note)
        except TelegramError:
            pass

    async def _watch_lost(self, ctx) -> None:
        """Tell the owners when Turso refused changes the app had already confirmed (it should never happen)."""
        lost, seen = self.store.lost_writes(), self.__dict__.get("_lost_seen", 0)
        if lost > seen:
            self.__dict__["_lost_seen"] = lost
            await self.dm(ctx, self.ids_with_role(OWNER),
                          f"⚠️ {lost - seen} change(s) could not be saved in the database (it refused them). "
                          "Please check the latest orders and payments in the app.")

    async def _resume_broadcast(self, ctx) -> None:
        """A restart in the middle of sending an offer: carry on (on the instance that runs the jobs)."""
        task = self.__dict__.get("_broadcast_task")
        if (task is None or task.done()) and not self.stopping and self.resume_broadcast():
            self.__dict__["_broadcast_task"] = self.app.create_task(self.run_broadcast(), name="broadcast")

    def resume_broadcast(self) -> bool:
        info = self.broadcast_info
        return bool(info) and not info.get("done")

    async def on_offer_button(self, update: Update, ctx) -> None:
        q = update.callback_query
        off = q.data == "of:off"
        self.store.set_no_offers(q.from_user.id, off)
        lang = self.lang_for(q.from_user.id)
        await q.answer(tr(lang, "offer_stopped" if off else "offer_resumed"), show_alert=off)
        rows = [r for r in (q.message.reply_markup.inline_keyboard if q.message and q.message.reply_markup else [])
                if not any((b.callback_data or "").startswith("of:") for b in r)]
        rows.append([Btn(tr(lang, "offer_resume" if off else "offer_stop"), callback_data="of:on" if off else "of:off")])
        try:
            await q.edit_message_reply_markup(Kb(rows))
        except TelegramError:
            pass
        log.info("chat %s turned offers %s", q.from_user.id, "off" if off else "on")

    # ---- the daily message: a reminder at a set time, with today's dish ----
    @property
    def daily(self) -> dict:
        d = dict(DAILY_DEFAULT)
        d.update(self._json_setting("daily", {}))
        return d

    @property
    def daily_run(self) -> dict:
        return self._json_setting("daily_run", {})

    def save_daily(self, new: dict, by: int) -> dict:
        d = self.daily
        if "time" in new:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(new["time"])):
                raise ValueError("Pick a time like 11:30.")
            d["time"] = str(new["time"])
        if "days" in new:
            try:
                d["days"] = sorted({int(x) for x in new["days"] if 0 <= int(x) <= 6})
            except (TypeError, ValueError):
                raise ValueError("Pick the days again.") from None
        if "text" in new:
            d["text"] = str(new["text"] or "").strip()[:300]
        if "dish" in new:
            dish = str(new["dish"] or "")
            if dish not in ("auto", "") and not self.menu.item(dish):
                raise ValueError("That dish isn't on the menu any more.")
            d["dish"] = dish
        if "on" in new:
            d["on"] = bool(new["on"])
        if d["on"] and not d["days"]:
            raise ValueError("Pick at least one day.")
        d.update(by=by, updated=time.time())
        self._save_json("daily", d)
        log.info("daily message %s at %s by %s", "on" if d["on"] else "off", d["time"], by)
        return d

    def _local_day(self, ts: float) -> tuple[str, int, int]:
        """(date, weekday with 0 = Monday, minutes since midnight) in the shop's time."""
        lt = R.local(ts, self.cfg.tz_offset_hours)
        return time.strftime("%Y-%m-%d", lt), lt.tm_wday, lt.tm_hour * 60 + lt.tm_min

    def _has_card(self, item) -> bool:
        from cards import photo_key
        return bool(item.photo) and (self.cards.cutouts / f"{photo_key(item.photo)}.webp").exists()

    def daily_dish(self, day: str | None = None, d: dict | None = None):
        """Today's dish: the one the owner picked, or a different dish each day (one with a photo card)."""
        d, m, gone = d or self.daily, self.menu, self.sold_out
        if d["dish"] == "":
            return None
        if d["dish"] != "auto":
            it = m.item(d["dish"])
            if it and it.id not in gone:
                return it
        import hashlib
        pool = sorted((i for c in m.categories for i in c.items if i.id not in gone and self._has_card(i)),
                      key=lambda i: hashlib.sha1(i.id.encode()).hexdigest())   # mixed up, but the same every day
        if not pool:
            return None
        import datetime
        day = day or self._local_day(time.time())[0]
        try:
            n = datetime.date.fromisoformat(day).toordinal()
        except ValueError:
            n = 0
        return pool[n % len(pool)]   # tomorrow is the next dish in the list

    def daily_message(self, lang: str, item, d: dict | None = None) -> tuple[str, Kb]:
        d, m = d or self.daily, self.menu
        if item:
            price = min([v.price for v in item.variants] or [item.price])
            text = tr(lang, "daily_pick", name=escape(item.name), price=m.money(price))
        else:
            text = tr(lang, "daily_title")
        text += "\n\n" + (escape(d["text"]) if d["text"] else tr(lang, "daily_line"))
        rows = []
        if self.cfg.webapp_url:
            url = self.cfg.webapp_url + (f"#dish-{item.id}" if item else "")
            rows.append([Btn(tr(lang, "daily_order"), web_app=WebAppInfo(url))])
        rows.append([Btn(tr(lang, "offer_stop"), callback_data="of:off")])
        return text, Kb(rows)

    def daily_next(self, now: float | None = None) -> float | None:
        """When the next daily message goes out (or None when it's off)."""
        d = self.daily
        if not d["on"] or not d["days"]:
            return None
        now = now or time.time()
        day, _, _ = self._local_day(now)
        sent_today = self.daily_run.get("date") == day
        hh, mm = map(int, d["time"].split(":"))
        tz = self.cfg.tz_offset_hours * 3600
        midnight = (now + tz) // 86400 * 86400 - tz
        for k in range(8):
            at = midnight + k * 86400 + hh * 3600 + mm * 60
            if self._local_day(at)[1] in d["days"] and at + DAILY_WINDOW * 60 > now and not (k == 0 and sent_today):
                return max(at, now)
        return None

    async def daily_tick(self, *_args, now: float | None = None) -> None:
        """Every minute: send today's message once it's time (and the shop is taking orders)."""
        if not self.store.primary or self.stopping:
            return
        task = getattr(self, "_daily_task", None)
        if task and not task.done():
            return
        d, run, now = self.daily, self.daily_run, now or time.time()
        day, wday, mins = self._local_day(now)
        if run.get("date") == day and not run.get("done") and not run.get("skipped"):
            self._daily_task = self.app.create_task(self.run_daily(), name="daily")   # carry on after a restart
            return
        if not d["on"] or run.get("date") == day or wday not in d["days"]:
            return
        start = int(d["time"][:2]) * 60 + int(d["time"][3:])
        if not start <= mins < start + DAILY_WINDOW:
            return
        if not self.accepting(now):   # closed right now: try again next minute, inside the window
            return
        b = self.broadcast_info
        if b and now - b.get("at", 0) < DAILY_AFTER_OFFER:   # one message a day is plenty
            self._save_json("daily_run", {"date": day, "skipped": "offer", "at": now, "done": True})
            log.info("daily message skipped: an offer message went out today")
            return
        item = self.daily_dish(day)
        self._save_json("daily_run", {"date": day, "at": now, "touched": now, "total": self.offer_reach(),
                                      "sent": 0, "failed": 0, "after": 0, "done": False,
                                      "dish": item.id if item else "", "dish_name": item.name if item else ""})
        log.info("daily message started for %s customers", self.offer_reach())
        self._daily_task = self.app.create_task(self.run_daily(), name="daily")

    async def _send_offer(self, chat_id: int, text: str, kb: Kb, photo, cache: dict) -> None:
        from bot import tg_retry
        if photo:
            src = cache.get("id")
            if src is None:
                with open(photo, "rb") as f:
                    m = await tg_retry(self.app.bot.send_photo, chat_id, f.read(), caption=text, reply_markup=kb)
                cache["id"] = m.photo[-1].file_id if m and m.photo else None
                return
            await tg_retry(self.app.bot.send_photo, chat_id, src, caption=text, reply_markup=kb)
        else:
            await tg_retry(self.app.bot.send_message, chat_id, text, reply_markup=kb)

    async def run_daily(self) -> None:
        import asyncio
        from telegram.error import Forbidden
        info = self.daily_run
        if not info or info.get("done"):
            return
        item = self.menu.item(info.get("dish") or "") if info.get("dish") else None
        photo = await asyncio.to_thread(self.cards.card_for, self.menu, item) if item else ""
        cache: dict = {}
        blocked = self.blocked
        while True:
            chats = self.store.offer_chats(info["after"], 100)
            if not chats:
                break
            for user_id, chat_id, lang in chats:
                if self.stopping:   # shutting down: the next instance carries on from here
                    break
                info["after"] = user_id
                if str(user_id) in blocked:
                    continue
                text, kb = self.daily_message(lang_of(lang) if lang else "en", item)
                try:
                    await self._send_offer(chat_id, text, kb, photo, cache)
                    info["sent"] += 1
                except Forbidden:
                    info["failed"] += 1
                except (TelegramError, OSError) as e:
                    info["failed"] += 1
                    log.warning("daily message to chat %s failed: %s", chat_id, e)
            info["touched"] = time.time()
            self._save_json("daily_run", info)
            if self.stopping:
                return
            if not self.daily["on"]:   # turned off halfway: stop
                info["stopped"] = True
                break
        info.update(done=True, touched=time.time())
        self._save_json("daily_run", info)
        log.info("daily message done: %s sent, %s failed", info["sent"], info["failed"])

    def daily_draft(self, new: dict) -> dict:
        """The settings with unsaved changes from the form, checked like a save (for a test)."""
        d = self.daily
        dish = str(new.get("dish", d["dish"]) or "")
        d.update(text=str(new.get("text", d["text"]) or "").strip()[:300],
                 dish=dish if dish in ("auto", "") or self.menu.item(dish) else "auto")
        return d

    async def send_daily_test(self, user_id: int, draft: dict | None = None) -> None:
        """The daily message as it will look today, sent only to the person asking."""
        import asyncio
        d = self.daily_draft(draft or {})
        item = self.daily_dish(d=d)
        photo = await asyncio.to_thread(self.cards.card_for, self.menu, item) if item else ""
        text, kb = self.daily_message(self.lang_for(user_id), item, d)
        await self._send_offer(user_id, text, kb, photo, {})

    def daily_json(self) -> dict:
        d, run = self.daily, self.daily_run
        item = self.daily_dish()
        nxt = self.daily_next()
        return {"daily": {k: d[k] for k in ("on", "time", "days", "text", "dish")},
                "run": {k: run.get(k) for k in ("date", "at", "total", "sent", "failed", "done", "skipped",
                                                "dish_name", "stopped")} if run else None,
                "today": item.name if item else "", "next": nxt, "reach": self.offer_reach(),
                "tz": self.cfg.tz_offset_hours,
                "dishes": [{"id": i.id, "name": i.name, "card": self._has_card(i)}
                           for c in self.menu.categories for i in c.items]}

    @property
    def stopping(self) -> bool:
        """The process is shutting down (long jobs stop where they are and carry on after the restart)."""
        return bool(self.__dict__.get("_stopping"))

    @property
    def blocked(self) -> dict:
        return self._json_setting("blocked", {})

    def blocked_ids(self) -> frozenset:
        """The blocked customers' ids, read once per change of the list (the board asks for every order)."""
        raw = self.store.get_setting("blocked", "") or ""
        c = self.__dict__.get("_blocked_ids")
        if c is None or c[0] != raw:
            c = (raw, frozenset(self.blocked))
            self.__dict__["_blocked_ids"] = c
        return c[1]

    def set_blocked(self, user_id: int, block: bool, by: int, name: str = "") -> None:
        b = self.blocked
        if block:
            b[str(user_id)] = {"name": name, "by": by, "at": time.time()}
        else:
            b.pop(str(user_id), None)
        self._save_json("blocked", b)

    @property
    def menu_edits(self) -> dict:
        return self._json_setting("menu_edits", {"items": {}, "custom": []})

    # =========================================================================
    # open or closed
    # =========================================================================
    def accepting(self, at: float | None = None) -> bool:
        """Taking orders right now: the manual switch is on and the timetable says open."""
        return self.shop_open and R.within_hours(self.rules["hours"], at or time.time(), self.cfg.tz_offset_hours)

    def open_info(self) -> dict:
        hours = self.rules["hours"]
        now = time.time()
        nxt = R.next_opening(hours, now, self.cfg.tz_offset_hours) if self.shop_open else None
        return {"open": self.accepting(now), "manual": self.shop_open,
                "opens_at": R.day_and_clock(nxt, self.cfg.tz_offset_hours, now) if nxt and not self.accepting(now)
                else None,
                "hours": hours if hours["enabled"] else None}

    def closed_text(self, lang: str = "en") -> str:
        info = self.open_info()
        if info["opens_at"]:
            return t(lang, "closed_until", when=info["opens_at"])
        return t(lang, "closed_now")

    # =========================================================================
    # price of an order: delivery by distance, promo code, loyalty reward
    # =========================================================================
    def quote(self, cart: dict, fulfillment: str, pin=None, user_id: int | None = None,
              promo_code: str = "", lang: str | None = None) -> dict:
        m = self.menu
        r = self.rules
        if lang is None:
            lang = self.lang_for(user_id) if user_id else "en"
        subtotal = m.subtotal(cart)
        fee, km, error = 0, None, ""
        if fulfillment == "delivery":
            shop = self.shop_location
            if pin and shop:
                km = distance_km(shop, pin)
            fee, error = R.delivery_fee(r["delivery"], m.restaurant.delivery_fee, km, lang)
        sale = self.live_sale()
        fee_was = fee
        if fee and R.sale_on_fee(sale):
            fee = R.sale_price(sale, fee)   # the discount covers the delivery fee too
        discount, promo, promo_error = 0, "", ""
        code = R.clean_code(promo_code if isinstance(promo_code, str) else "")
        if code:
            p = self.promos.get(code)
            # unknown, switched off, expired or used up all look the same to the customer
            if not p or not p.get("active") or (p.get("until") and time.time() > p["until"]) \
                    or (p.get("max_uses") and self.store.count_promo_uses(code, skip_holds_of=user_id) >= p["max_uses"]):
                promo_error = t(lang, "promo_invalid")
            elif subtotal < p.get("min_total", 0):
                promo_error = t(lang, "promo_min", amount=m.money(p["min_total"]))
            elif user_id and p.get("once_per_customer") and self.store.count_promo_uses(code, user_id, skip_holds_of=user_id):
                promo_error = t(lang, "promo_mine")
            else:
                discount, promo = R.promo_discount(p, subtotal, fee), code
        loyalty = self.loyalty(user_id) if user_id else None
        if not promo and loyalty and loyalty["ready"]:
            discount, promo = min(r["loyalty"]["reward"], subtotal + fee), "LOYALTY"
        discount = min(discount, subtotal + fee)
        # a box per pizza, foil per other dish; nothing for food eaten here at a table
        pack = [] if fulfillment == db.DINEIN else R.packaging_lines(m, cart, R.menu_packaging(m, r["packaging"], sale)[0])
        packaging = R.packaging_total(pack)
        return {"subtotal": subtotal, "fee": fee, "fee_was": fee_was if fee_was != fee else None,
                "km": round(km, 1) if km is not None else None,
                "pack": pack, "packaging": packaging,
                "discount": discount, "promo": promo, "promo_error": promo_error,
                "total": subtotal + fee + packaging - discount, "error": error, "loyalty": loyalty}

    def loyalty(self, user_id: int) -> dict | None:
        cfg = self.rules["loyalty"]
        if not cfg["enabled"] or cfg["reward"] <= 0:
            return None
        done = self.store.count_orders(user_id, (db.DELIVERED,))
        used = self.store.count_promo_uses("LOYALTY", user_id, skip_holds_of=user_id)
        stamps = done - used * cfg["every"]
        return {"every": cfg["every"], "reward": cfg["reward"], "stamps": max(0, min(stamps, cfg["every"])),
                "ready": stamps >= cfg["every"]}

    # =========================================================================
    # who may order
    # =========================================================================
    def order_guard(self, s: Session, payment: str, lang: str | None = None) -> None:
        """Raises ValueError (NeedPhone for an unverified first cash order), in the customer's language."""
        lang = lang or s.lang or "en"
        if str(s.user_id) in self.blocked:
            raise ValueError(t(lang, "blocked", phone=self.menu.restaurant.phone))
        # no cap on how many orders a customer has going at once (the owner's choice); a burst of taps is
        # still slowed by the per-person rate limit, and a blocked account can't order at all
        limits = self.rules["limits"]
        if payment == "cash" and limits["verify_cash"] and not s.phone_verified \
                and not self.store.count_orders(s.user_id, (db.DELIVERED,)):
            raise NeedPhone(t(lang, "need_phone"))

    def check_schedule(self, when, lang: str = "en") -> float | None:
        """A scheduled time from the app, checked. None = as soon as possible."""
        if when in (None, "", 0):
            return None
        sched = self.rules["schedule"]
        if not sched["enabled"]:
            raise ValueError(t(lang, "sched_off"))
        try:
            when = float(when)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(t(lang, "sched_pick"))
        if not math.isfinite(when):
            raise ValueError(t(lang, "sched_pick"))
        now = time.time()
        if when < now + sched["min_ahead"] * 60 - 60:
            raise ValueError(t(lang, "sched_min", n=sched["min_ahead"]))
        if when > now + sched["max_days"] * 86400:
            raise ValueError(t(lang, "sched_max", n=sched["max_days"]))
        if not R.within_hours(self.rules["hours"], when, self.cfg.tz_offset_hours):
            raise ValueError(t(lang, "sched_closed"))
        return when

    def when_text(self, ts: float) -> str:
        return R.day_and_clock(ts, self.cfg.tz_offset_hours)

    # =========================================================================
    # rider sign-up
    # =========================================================================
    async def start_application(self, update: Update, ctx) -> None:
        user = update.effective_user
        msg = update.effective_message
        role = self.role_of(user.id)
        if role:
            await msg.reply_text(f"You're already on the team as <b>{role}</b> 💚", reply_markup=self.staff_app_button())
            return
        a = self.store.application(user.id)
        if a and a["status"] == "pending":
            await msg.reply_text("⏳ Your rider application is with the team. We'll message you here soon.")
            return
        if self.cfg.webapp_url.startswith("https://"):  # one form in the Mini App instead of a chat back-and-forth
            await msg.reply_text(
                "🛵 <b>Ride with GREEN HOUSE</b>\n\nTap below to fill in the short rider form: your phone, how you "
                "deliver, and a photo. It takes a minute.",
                reply_markup=Kb([[Btn("🛵 Open the rider form", web_app=WebAppInfo(self.cfg.webapp_url + "#rider"))]]))
            return
        name = " ".join(x for x in (user.first_name, user.last_name) if x) or "Rider"
        self.store.save_application(user.id, name=name, username=user.username or "", phone="", vehicle="",
                                    plate="", photo_file="", step="phone", status="draft", created_at=time.time())
        self._applying.add(user.id)
        await msg.reply_text(
            "🛵 <b>Ride with GREEN HOUSE</b>\n\nFour quick steps and the team will review your application.\n\n"
            "<b>1/4</b> Share your phone number with the button below 👇 (it must be the number of this "
            "Telegram account).",
            reply_markup=ReplyKeyboardMarkup([[KeyboardButton("📱 Share my phone number", request_contact=True)]],
                                             resize_keyboard=True, one_time_keyboard=True))

    async def on_application_message(self, update: Update, ctx) -> bool:
        """Contact, plate or photo while someone fills in their rider application. True if handled."""
        user = update.effective_user
        if not user or user.id not in self._applying:
            return False
        a = self.store.application(user.id)
        if not a or a["status"] != "draft":
            self._applying.discard(user.id)
            return False
        msg = update.effective_message
        step = a["step"]
        if (msg.text or "").strip().lower() in ("/cancel", "cancel"):
            self.store.save_application(user.id, status="cancelled")
            self._applying.discard(user.id)
            await msg.reply_text("OK, application cancelled.", reply_markup=ReplyKeyboardRemove())
            return True
        if step == "phone":
            if not msg.contact:
                await msg.reply_text("Please tap <b>📱 Share my phone number</b> below (or type /cancel).")
                return True
            if msg.contact.user_id != user.id:
                await msg.reply_text("That's someone else's number 🙂 Please share your own with the button.")
                return True
            phone = msg.contact.phone_number
            phone = phone if phone.startswith("+") else "+" + phone
            self.store.save_application(user.id, phone=phone, step="vehicle")
            s = self.store.get_session(user.id, user.id)
            s.phone, s.phone_verified = s.phone or phone, True
            self.store.save_session(s)
            await msg.reply_text("✅ Got it.", reply_markup=ReplyKeyboardRemove())
            await msg.reply_text("<b>2/4</b> How will you deliver?", reply_markup=Kb(
                [[Btn(label, callback_data=f"ap:veh:{key}")] for key, label in VEHICLES.items()]))
            return True
        if step == "plate":
            plate = (msg.text or "").strip().upper()[:15]
            if len(plate) < 3:
                await msg.reply_text("Please type the plate number, e.g. <code>3-A12345</code>.")
                return True
            self.store.save_application(user.id, plate=plate, step="photo")
            await self._ask_photo(msg)
            return True
        if step == "photo":
            if not msg.photo:
                await msg.reply_text("Please send a <b>photo</b> of yourself (a selfie is fine), or tap Skip.",
                                     reply_markup=Kb([[Btn("Skip", callback_data="ap:skip")]]))
                return True
            self.store.save_application(user.id, photo_file=msg.photo[-1].file_id, step="review")
            await self._review(msg, self.store.application(user.id))
            return True
        if step in ("vehicle", "review"):
            await msg.reply_text("Please use the buttons above 👆 (or type /cancel).")
            return True
        return False

    async def _ask_photo(self, msg) -> None:
        await msg.reply_text("<b>4/4</b> Send a clear <b>photo of yourself</b> so the team and customers know who's "
                             "coming 📸 (no ID cards needed).",
                             reply_markup=Kb([[Btn("Skip", callback_data="ap:skip")]]))

    async def _review(self, msg, a: dict) -> None:
        plate = f"\nPlate: <b>{escape(a['plate'])}</b>" if a["plate"] else ""
        await msg.reply_text(
            f"Please check:\n\n👤 <b>{escape(a['name'])}</b>\n📱 {escape(a['phone'])}\n"
            f"{VEHICLES.get(a['vehicle'], a['vehicle'])}{plate}\n📸 {'Photo added' if a['photo_file'] else 'No photo'}",
            reply_markup=Kb([[Btn("✅ Send application", callback_data="ap:send")],
                             [Btn("↩️ Start over", callback_data="ap:restart")]]))

    async def on_application_button(self, update: Update, ctx) -> None:
        """ap:veh:<kind> / ap:skip / ap:send / ap:restart (applicant) and ap:ok|no:<user> (admins)."""
        q = update.callback_query
        parts = (q.data or "").split(":")
        user = q.from_user
        if parts[1] in ("ok", "no"):
            if self.role_of(user.id) != OWNER:
                return await q.answer("Only the owner can add riders.", show_alert=True)
            try:
                result = await self.decide_application(int(parts[2]), parts[1] == "ok", user.id)
            except ValueError as e:
                return await q.answer(str(e), show_alert=True)
            await q.answer("Done ✅")
            try:
                if q.message.caption is not None:
                    await q.message.edit_caption((q.message.caption_html or "") + f"\n\n<b>{result}</b>")
                else:
                    await q.message.edit_text(q.message.text_html + f"\n\n<b>{result}</b>")
            except TelegramError:
                pass
            return
        a = self.store.application(user.id)
        if not a or a["status"] != "draft":
            return await q.answer("This application was already sent.", show_alert=True)
        await q.answer()
        msg = q.message
        if parts[1] == "veh" and a["step"] in ("vehicle", "plate", "photo", "review") and parts[2] in VEHICLES:
            needs_plate = parts[2] in ("moto", "car")
            self.store.save_application(user.id, vehicle=parts[2], plate="" if not needs_plate else a["plate"],
                                        step="plate" if needs_plate else "photo")
            await msg.edit_text(f"<b>2/4</b> {VEHICLES[parts[2]]} ✅")
            if needs_plate:
                await msg.reply_text("<b>3/4</b> Type your <b>plate number</b>:")
            else:
                await msg.reply_text("<b>3/4</b> No plate needed ✅")
                await self._ask_photo(msg)
        elif parts[1] == "skip" and a["step"] == "photo":
            self.store.save_application(user.id, step="review")
            await self._review(msg, self.store.application(user.id))
        elif parts[1] == "restart":
            await self.start_application(update, ctx)
        elif parts[1] == "send" and a["step"] == "review":
            self.store.save_application(user.id, status="pending", step="", created_at=time.time())
            self._applying.discard(user.id)
            await msg.edit_text("📨 <b>Application sent!</b> The GREEN HOUSE team will review it and message you "
                                "here.")
            await self.notify_application(ctx, self.store.application(user.id))

    def application_status(self, user_id: int) -> str:
        """"pending", "approved", "rejected" or "" (none sent), for the Mini App."""
        a = self.store.application(user_id)
        return a["status"] if a and a["status"] in ("pending", "approved", "rejected") else ""

    async def apply_from_app(self, user: dict, data: dict, photo: bytes | None) -> dict:
        """The rider form in the Mini App. The phone must be the one shared from Telegram (verified).
        Raises ValueError (NeedPhone for the phone) with a message for the applicant."""
        uid = user["id"]
        lang = self.lang_for(uid)
        if self.role_of(uid):
            raise ValueError(t(lang, "rider_already"))
        a = self.store.application(uid)
        if a and a["status"] == "pending":
            raise ValueError(t(lang, "rider_pending"))
        if a and a["status"] == "rejected" and time.time() - (a.get("decided_at") or 0) < RIDER_REAPPLY:
            # a week before trying again: each application sends a photo to every manager
            again = time.strftime("%d %b", R.local((a.get("decided_at") or 0) + RIDER_REAPPLY, self.cfg.tz_offset_hours))
            raise ValueError(t(lang, "rider_wait", date=again))
        s = self.store.get_session(uid, uid)
        if not (s.phone and s.phone_verified):
            raise NeedPhone(t(lang, "rider_phone"))
        vehicle = str(data.get("vehicle") or "")
        if vehicle not in VEHICLES:
            raise ValueError(t(lang, "rider_vehicle"))
        plate = ""
        if vehicle in ("moto", "car"):
            plate = re.sub(r"\s+", " ", str(data.get("plate") or "")).strip().upper()[:15]
            if len(plate) < 3:
                raise ValueError(t(lang, "rider_plate"))
        name = (" ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x) or "Rider")[:60]
        ctx = self.ctx
        photo_file = ""
        if photo:  # into their own chat: Telegram keeps the file, and they see what the team will see
            try:
                sent = await ctx.bot.send_photo(uid, photo, caption="📸 Your rider photo. The team will see it with "
                                                                     "your application.")
                photo_file = sent.photo[-1].file_id if sent and sent.photo else ""
            except TelegramError as e:
                log.warning("could not upload the rider photo of %s: %s", uid, e)
                raise ValueError(t(lang, "oops"))
        self._applying.discard(uid)
        a = self.store.save_application(uid, name=name, username=user.get("username") or "", phone=s.phone,
                                        vehicle=vehicle, plate=plate, photo_file=photo_file, step="",
                                        status="pending", created_at=time.time())
        try:
            await ctx.bot.send_message(uid, "📨 <b>Application sent!</b> The GREEN HOUSE team will review it and "
                                            "message you here.")
        except TelegramError:
            pass
        await self.notify_application(ctx, a)
        return {"status": "pending"}

    async def notify_application(self, ctx, a: dict) -> None:
        plate = f" · {escape(a['plate'])}" if a["plate"] else ""
        username = f" @{escape(a['username'])}" if a["username"] else ""
        text = (f"🛵 <b>New rider application</b>\n👤 <a href=\"tg://user?id={a['user_id']}\">{escape(a['name'])}"
                f"</a>{username}\n📱 {escape(a['phone'])} (verified)\n{VEHICLES.get(a['vehicle'], '')}{plate}")
        kb = Kb([[Btn("✅ Approve", callback_data=f"ap:ok:{a['user_id']}"),
                  Btn("❌ Reject", callback_data=f"ap:no:{a['user_id']}")]])
        for uid in self.ids_with_role(OWNER):   # adding people to the team is the owner's
            try:
                if a["photo_file"]:
                    await ctx.bot.send_photo(uid, a["photo_file"], caption=text, reply_markup=kb)
                else:
                    await ctx.bot.send_message(uid, text, reply_markup=kb)
            except TelegramError as e:
                log.info("could not send the application to %s: %s", uid, e)

    async def decide_application(self, user_id: int, approve: bool, by: int) -> str:
        a = self.store.application(user_id)
        if not a or a["status"] != "pending":
            raise ValueError("This application was already decided.")
        self.store.save_application(user_id, status="approved" if approve else "rejected", decided_by=by,
                                    decided_at=time.time())
        ctx = self.ctx
        if approve:
            if not self.role_of(user_id):
                self.store.add_staff(user_id, RIDER, a["name"], a["username"])
                # off duty until they switch on, as the welcome message says
                self.store.update_staff(user_id, phone=a["phone"], vehicle=a["vehicle"], plate=a["plate"], on_duty=0)
                self.forget_roles()
            await self.dm(ctx, [user_id], "🎉 <b>You're in!</b> Welcome to the GREEN HOUSE riders.\n\n"
                                          "Open the staff app and switch <b>On duty</b> when you're ready for jobs. "
                                          "New deliveries will come to you here.", self.staff_app_button())
            return f"✅ Approved by {escape(self.staff_name(by))}"
        await self.dm(ctx, [user_id], "Thank you for applying to ride with GREEN HOUSE 🙏 We can't take you on "
                                      "right now.")
        return f"❌ Rejected by {escape(self.staff_name(by))}"

    def applications_json(self) -> list[dict]:
        return [{"id": a["user_id"], "name": a["name"], "username": a["username"], "phone": a["phone"],
                 "vehicle": VEHICLES.get(a["vehicle"], a["vehicle"]), "plate": a["plate"],
                 "photo": bool(a["photo_file"]), "at": a["created_at"]} for a in self.store.applications("pending")]

    # =========================================================================
    # riders on duty
    # =========================================================================
    def riders_on_duty(self) -> list[int]:
        return [m["user_id"] for m in self.team() if m["role"] == RIDER and m.get("on_duty", 1)]

    def set_duty(self, user_id: int, on: bool) -> None:
        self.store.update_staff(user_id, on_duty=1 if on else 0)
        self.forget_board()

    async def cmd_cancel(self, update: Update, ctx) -> None:
        if await self.on_application_message(update, ctx):
            return
        await update.effective_message.reply_text("Nothing to cancel 🙂 To cancel an order that's still new, open "
                                                  "/track and tap “Cancel order”.")

    async def cmd_duty(self, update: Update, ctx) -> None:
        user = update.effective_user
        if self.role_of(user.id) != RIDER:
            return await update.effective_message.reply_text("This is for riders. Want to ride with us? /rider")
        member = self.store.staff_member(user.id) or {}
        on = not member.get("on_duty", 1)
        self.set_duty(user.id, on)
        await update.effective_message.reply_text(
            "🟢 You're <b>on duty</b>. New deliveries will come to you." if on else
            "⚪️ You're <b>off duty</b>. No new jobs until you switch back (/duty).", reply_markup=self.staff_app_button())

    # =========================================================================
    # watchdog: runs every minute
    # =========================================================================
    async def watchdog(self, ctx) -> None:
        if not self.store.primary:   # a deploy: the other instance still runs these
            return
        # each job on its own, so one failing doesn't stop the others
        for job in (self._watch_orders, self._daily_summary, self._recheck_chapa, self._clear_receipts,
                    self._watch_lost, self._resume_broadcast):
            try:
                await job(ctx)
            except Exception:
                log.exception("watchdog: %s failed", job.__name__)
        try:
            await self._keep_awake()
        except Exception:
            log.exception("watchdog: keep-awake failed")
        try:
            await self._watch_database(ctx)
        except Exception:
            log.exception("watchdog: database check failed")

    async def _clear_receipts(self, ctx) -> None:
        """Once a day (and after each start): receipts older than the keeping time are deleted."""
        if time.time() - self.__dict__.get("_receipts_cleared", 0) < 86400:
            return
        self._receipts_cleared = time.time()
        await asyncio.to_thread(self.store.clear_old_receipts)

    async def _watch_database(self, ctx) -> None:
        """Changes waiting long for Turso (it's down, or the token is wrong): tell the owners once.
        The bot keeps working from its copy meanwhile; only a restart now would lose those changes."""
        waiting, age = self.store.backlog()
        if waiting and age >= DB_ALARM_SECONDS and not self.__dict__.get("_db_alarm"):
            self._db_alarm = True
            await self.dm(ctx, self.ids_with_role(OWNER) or self.ids_with_role(ADMIN),
                          f"⚠️ <b>The database (Turso) hasn't answered for {int(age // 60)} min.</b>\n"
                          f"The bot keeps working, and {waiting} change(s) are waiting to be saved. "
                          "Please don't restart or redeploy it until this clears; check Turso's status page "
                          "and the TURSO_AUTH_TOKEN on Render.")
        elif not waiting and self.__dict__.pop("_db_alarm", None):
            await self.dm(ctx, self.ids_with_role(OWNER) or self.ids_with_role(ADMIN),
                          "✅ The database is answering again; every change is saved.")

    def _mark(self, o: Order, flag: str) -> Order:
        o = self.store.get_order(o.id) or o   # fresh: another alarm may have been marked meanwhile
        flags = [f for f in o.alarms.split(",") if f and f != flag]
        self.forget_board()
        return self.store.update_order(o.id, alarms=",".join(flags + [flag]))

    async def _watch_orders(self, ctx) -> None:
        for o in self.store.active_orders():
            try:  # one bad order must not stop the alarms for the rest
                await self._watch_order(ctx, o)
            except Exception:
                log.exception("watchdog: order %s failed", o.id)

    def promised_at(self, o: Order) -> float | None:
        """When the customer was told the food would be with them."""
        if o.scheduled_for:
            return o.scheduled_for
        if not o.accepted_at:
            return None
        at = o.accepted_at + (o.eta_min or 0) * 60
        if o.is_delivery:  # the ride comes on top of the kitchen time
            ride = self.trip(o, None).get("min")
            at += (ride or 15) * 60
        return at

    async def _watch_order(self, ctx, o: Order) -> None:
        now = time.time()
        a = self.rules["alarms"]
        r = self.menu.restaurant
        flags = set(o.alarms.split(","))
        start = o.created_at
        if o.scheduled_for:  # nobody needs to answer a scheduled order until an hour before
            start = max(start, o.scheduled_for - 3600)
        waited = (now - start) / 60
        # the cashier's wait for a transfer starts when its receipt is approved (until then it's the operator's)
        answer_wait = (now - max(start, o.receipt_ok_at or 0)) / 60
        if self.with_operator(o):
            # a reminder only: it stays the operator's until they approve it (the owner hears, and may step in)
            if (o.receipt_file or self.cash_to_pass(o)) and waited >= a.get("operator_min", 5) and "opwait" not in flags:
                o = self._mark(o, "opwait")
                cash = self.cash_to_pass(o)
                what = f"<b>{o.code}</b>" if cash else f"the receipt for <b>{o.code}</b>"
                await self.dm(ctx, self.operators(), f"⏰ {what[0].upper() + what[1:]} has waited "
                              f"{int(waited)} min. Please check it now.", self.staff_app_button("🧾 Check it"))
                await self.dm(ctx, self.ids_with_role(OWNER), f"⏰ The operator hasn't checked {what} for "
                              f"{int(waited)} min yet.\n{self._brief(o)}", self.staff_app_button("🧾 Open it"))
        elif o.status == db.NEW and not (self.unchecked(o) and not o.receipt_file):
            if answer_wait >= a["new_min"] and "new" not in flags:
                o = self._mark(o, "new")
                rows = list(self.kitchen_buttons_for(o).inline_keyboard)
                await self.dm(ctx, self.ids_with_role(*MANAGERS),
                              f"⏰ <b>Still waiting</b> for an answer: {int(answer_wait)} min\n{self._brief(o)}", Kb(rows))
        if o.status == db.NEW:
            if waited >= a["customer_min"] and "late" not in flags and o.has_chat:
                o = self._mark(o, "late")
                await self.send(ctx, o.chat_id, tr(self.lang_for(o.user_id), "waiting", code=o.code,
                                                   phone=escape(r.phone)))
                await self.dm(ctx, self.operators() + self.ids_with_role(OWNER) if self.with_operator(o)
                              else self.ids_with_role(*MANAGERS),
                              f"‼️ <b>{o.code}</b> has waited {int(waited)} min. The customer was told to call "
                              f"if they're in a hurry. Please answer it.")
        # a delivery waits at the counter: ready but not sent out, or sent out and no rider picked it up
        if o.status == db.READY and o.is_delivery and o.ready_at \
                and (now - o.ready_at) / 60 >= a["norider_min"] and "notout" not in flags:
            o = self._mark(o, "notout")
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"🛵❗ <b>{o.code}</b> has been ready for {int((now - o.ready_at) / 60)} min. "
                          "Send it out for delivery so a rider can pick it up.", self.staff_app_button("📋 Send it out"))
        if o.status == db.OUT_FOR_DELIVERY and o.is_delivery and not o.rider_id and o.out_at \
                and (now - o.out_at) / 60 >= a["norider_min"] and "norider" not in flags:
            o = self._mark(o, "norider")
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"🛵❗ <b>{o.code}</b> went out {int((now - o.out_at) / 60)} min ago and no rider "
                          f"has picked it up. {len(self.riders_on_duty())} rider(s) on duty. Choose one in the app.",
                          self.staff_app_button("📋 Choose a rider"))
        cook_at = self.cook_at(o)
        if cook_at and o.status in (db.NEW, db.ACCEPTED) and "cook" not in flags and now >= cook_at:
            o = self._mark(o, "cook")
            if o.status == db.NEW:  # not accepted yet: the kitchen can't start, the managers must answer first
                await self.dm(ctx, self.operators() if self.with_operator(o) else self.ids_with_role(*MANAGERS),
                              f"🗓 <b>{o.code}</b> is for {self.when_text(o.scheduled_for)} and still needs an "
                              f"answer.\n{self._brief(o)}", self.kitchen_buttons_for(o))
            else:
                start = f"🗓 <b>Start on {o.code}</b>, it's for {self.when_text(o.scheduled_for)}.\n"
                await self.dm(ctx, self.ids_with_role(*MANAGERS), start + self._brief(o), self.staff_app_button())
                await self.dm(ctx, self.ids_with_role(KITCHEN), start + self._brief(o, kitchen=True),
                              self.staff_app_button())
        promised = self.promised_at(o)
        if promised and o.status in (db.ACCEPTED, db.READY, db.OUT_FOR_DELIVERY) and "overdue" not in flags \
                and now > promised + OVERDUE_GRACE:
            o = self._mark(o, "overdue")
            late = int((now - promised) / 60)
            await self.send(ctx, o.chat_id, t(self.lang_for(o.user_id), "overdue", code=o.code,
                                              phone=escape(r.phone)))
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"⏰ <b>{o.code}</b> is {late} min past the time we promised "
                          f"({escape(o.status.replace('_', ' '))}). The customer got an apology.",
                          self.staff_app_button())

    def kitchen_buttons_for(self, o: Order) -> Kb:
        import screens
        kb = screens.kitchen_buttons(self.menu, o)
        app = self.staff_app_button("📋 Open the order board")
        return Kb(list(kb.inline_keyboard if kb else []) + list(app.inline_keyboard if app else []))

    async def check_near(self, rider_id: int) -> None:
        """Tell customers when their rider is about two minutes away (once)."""
        pos = self.rider_position(rider_id, max_age=120)
        if not pos:
            return
        for o in self.active_jobs(rider_id):
            if o.status != db.OUT_FOR_DELIVERY or o.lat is None or "near" in o.alarms.split(","):
                continue
            km = distance_km((pos["lat"], pos["lon"]), (o.lat, o.lon))
            if ride_minutes(km) <= NEAR_MINUTES:
                o = self._mark(o, "near")
                lang = self.lang_for(o.user_id)
                code = tr(lang, "code", code=o.drop_code) if o.drop_code else ""
                await self.send(self.ctx, o.chat_id, tr(lang, "near", code=code))

    async def _keep_awake(self) -> None:
        if not (self.cfg.keep_awake and self.cfg.webhook_url.startswith("https://")):
            return
        now = time.time()
        if now - getattr(self, "_last_ping", 0) < 10 * 60:
            return
        self._last_ping = now
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                await client.get(self.cfg.webhook_url.rstrip("/") + "/health")
        except httpx.HTTPError as e:
            log.info("keep-awake ping failed: %s", e)

    # =========================================================================
    # reports
    # =========================================================================
    def report(self, days: int, start: float | None = None, end: float | None = None) -> dict:
        """Sales by business day: an order counts once the shop accepted it, on the day it was for."""
        days = max(1, min(int(days), 90))
        if start is None:
            start = self.day_start() - (days - 1) * 86400
        end = end or time.time() + 60
        ahead = (self.rules["schedule"]["max_days"] + 1) * 86400  # orders placed earlier for this period
        orders = [o for o in self.store.orders_between(start - ahead, end)
                  if start <= (o.scheduled_for or o.created_at) < end]
        good = [o for o in orders if o.accepted_at and o.status not in (db.REJECTED, db.CANCELLED)]
        done = [o for o in good if o.status == db.DELIVERED]
        m = self.menu
        dishes: Counter = Counter()
        sales_by_dish: Counter = Counter()
        for o in good:
            for _, name, qty, total in order_lines(m, o, self.source.menu):
                dishes[name] += qty
                sales_by_dish[name] += total
        times = [(o.done_at - o.created_at) / 60 for o in done if o.is_delivery and o.done_at and not o.scheduled_for]
        riders: dict = defaultdict(lambda: {"deliveries": 0, "minutes": [], "cash": 0, "ratings": []})
        for o in done:
            if o.is_delivery and o.rider_id:
                d = riders[o.rider_id]
                d["name"] = o.rider_name or "Rider"
                d["deliveries"] += 1
                if o.out_at and o.done_at:
                    d["minutes"].append((o.done_at - o.out_at) / 60)
                if o.payment == "cash":
                    d["cash"] += o.total
                if o.rider_rating:
                    d["ratings"].append(o.rider_rating)
        per_day: dict = defaultdict(lambda: {"orders": 0, "sales": 0})
        for o in good:
            day = time.strftime("%Y-%m-%d", R.local(o.scheduled_for or o.created_at, self.cfg.tz_offset_hours))
            per_day[day]["orders"] += 1
            per_day[day]["sales"] += o.total
        ratings = [o.rating for o in orders if o.rating]
        pay: Counter = Counter()
        for o in good:
            pay[o.payment.partition(":")[2] or o.payment] += o.total
        return {
            "days": days, "from": start,
            "orders": len(good), "sales": sum(o.total for o in good),
            "avg_order": int(round(sum(o.total for o in good) / len(good) / 100.0)) * 100 if good else 0,
            "deliveries": sum(1 for o in good if o.is_delivery),
            "pickups": sum(1 for o in good if not o.is_delivery and not o.is_dinein),
            "dinein": sum(1 for o in good if o.is_dinein),
            # where the orders came from: the customers themselves online, phone calls, the tables
            "sources": {k: {"orders": sum(1 for o in good if o.source == k), "sales": sum(o.total for o in good if o.source == k)}
                        for k in ("", "operator", "waiter")},
            "avg_delivery_min": round(sum(times) / len(times)) if times else None,
            "rejected": sum(1 for o in orders if o.status == db.REJECTED),
            "cancelled": sum(1 for o in orders if o.status == db.CANCELLED),
            "waiting": sum(1 for o in orders if o.status == db.NEW),
            "discounts": sum(o.discount for o in good),
            "rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
            "top": [{"name": n, "qty": q, "sales": sales_by_dish[n]} for n, q in dishes.most_common(8)],
            "riders": sorted(({"id": rid, "name": d["name"], "deliveries": d["deliveries"],
                               "avg_min": round(sum(d["minutes"]) / len(d["minutes"])) if d["minutes"] else None,
                               "cash": d["cash"],
                               "rating": round(sum(d["ratings"]) / len(d["ratings"]), 1) if d["ratings"] else None}
                              for rid, d in riders.items()), key=lambda x: -x["deliveries"]),
            "per_day": [{"day": k, **v} for k, v in sorted(per_day.items())],
            "payments": [{"method": k, "total": v} for k, v in pay.most_common()],
        }

    def day_sheet(self, back: int = 0, rider_id: int | None = None) -> dict:
        """One business day, order by order. For the cashier and the owner: every order, its money and who
        did what (the rider, who took it, who checked the receipt), and a line per rider. With rider_id:
        only that rider's deliveries finished that day, and the cash they collected and handed in."""
        back = max(0, min(int(back), 60))
        start = self.day_start() - back * 86400
        end = start + 86400
        day = time.strftime("%Y-%m-%d", R.local(start + 3600, self.cfg.tz_offset_hours))
        m = self.menu

        def items(o: Order) -> str:
            return ", ".join(f"{qty}× {name}" for _, name, qty, _ in order_lines(m, o, self.source.menu))

        def cash_with_rider(o: Order) -> bool:
            return o.payment == "cash" and o.is_delivery and o.status == db.DELIVERED

        if rider_id is not None:
            mine = sorted((o for o in self.store.orders_between(start - 3 * 86400, end)
                           if o.rider_id == rider_id and o.status == db.DELIVERED and o.done_at
                           and start <= o.done_at < end), key=lambda o: -o.done_at)
            cash = [o for o in mine if o.payment == "cash"]
            mins = [(o.done_at - o.out_at) / 60 for o in mine if o.out_at]
            return {"day": day, "back": back, "rider": True,
                    "deliveries": len(mine), "cash": sum(o.total for o in cash),
                    "handed": sum(o.total for o in cash if o.cash_handover is not None),
                    "avg_min": round(sum(mins) / len(mins)) if mins else None,
                    "orders": [{"id": o.id, "code": o.code, "done": o.done_at, "out": o.out_at,
                                "customer": (o.customer_name or "").split(" ")[0], "address": o.address,
                                "items": items(o), "total": o.total, "cash": o.payment == "cash",
                                "handed": o.cash_handover is not None, "rating": o.rider_rating} for o in mine]}

        ahead = (self.rules["schedule"]["max_days"] + 1) * 86400   # orders placed earlier for this day
        orders = sorted((o for o in self.store.orders_between(start - ahead, end)
                         if start <= (o.scheduled_for or o.created_at) < end),
                        key=lambda o: -(o.scheduled_for or o.created_at))
        good = [o for o in orders if o.accepted_at and o.status not in (db.REJECTED, db.CANCELLED)]
        counted = {o.id for o in good}
        riders: dict = {}
        for o in good:
            if o.is_delivery and o.rider_id and o.status == db.DELIVERED:
                r = riders.setdefault(o.rider_id, {"id": o.rider_id, "name": o.rider_name or "Rider",
                                                   "deliveries": 0, "sales": 0, "cash": 0, "handed": 0})
                r["deliveries"] += 1
                r["sales"] += o.total
                if cash_with_rider(o):
                    r["cash"] += o.total
                    if o.cash_handover is not None:
                        r["handed"] += o.total
        cash_total = sum(o.total for o in good if o.payment == "cash")
        return {
            "day": day, "back": back,
            "orders_count": len(good), "sales": sum(o.total for o in good),
            "cash": cash_total, "online": sum(o.total for o in good) - cash_total,
            "delivered": sum(1 for o in good if o.status == db.DELIVERED),
            "open": sum(1 for o in good if o.status in db.ACTIVE_STATUSES),
            "deliveries": sum(1 for o in good if o.is_delivery), "pickups": sum(1 for o in good if not o.is_delivery and not o.is_dinein),
            "dinein": sum(1 for o in good if o.is_dinein),
            "rejected": sum(1 for o in orders if o.status == db.REJECTED),
            "cancelled": sum(1 for o in orders if o.status == db.CANCELLED),
            "riders": sorted(riders.values(), key=lambda r: -r["deliveries"]),
            "orders": [{"id": o.id, "code": o.code, "at": o.scheduled_for or o.created_at, "done": o.done_at,
                        "kind": o.fulfillment, "table": o.table_no, "customer": o.customer_name,
                        "items": items(o), "total": o.total, "payment": o.payment, "paid": bool(o.paid),
                        "status": o.status, "counted": o.id in counted,
                        "rider": o.rider_name if o.rider_id else "", "source": o.source,
                        "taken_by": o.taken_by_name, "checked_by": o.receipt_ok_by,
                        "handed": o.cash_handover is not None if cash_with_rider(o) else None} for o in orders],
        }

    def summary_text(self, rep: dict) -> str:
        m = self.menu
        top = ", ".join(f"{t['qty']}× {escape(t['name'])}" for t in rep["top"][:3]) or "none"
        riders = "\n".join(f"  🛵 {escape(r['name'])}: {r['deliveries']} · cash {m.money(r['cash'])}"
                           for r in rep["riders"]) or "  none"
        avg = f"{rep['avg_delivery_min']} min" if rep["avg_delivery_min"] else "-"
        return (f"📊 <b>{'Today' if rep['days'] == 1 else str(rep['days']) + ' days'} at "
                f"{escape(m.restaurant.name)}</b>\n\n"
                f"🧾 {rep['orders']} orders · <b>{m.money(rep['sales'])}</b>\n"
                f"🛵 {rep['deliveries']} deliveries (avg {avg}) · 🏃 {rep['pickups']} pickups"
                + (f" · 🍽 {rep['dinein']} at tables" if rep.get("dinein") else "") + "\n"
                f"📱 {rep['sources']['']['orders']} online · 📞 {rep['sources']['operator']['orders']} by phone · "
                f"🍽 {rep['sources']['waiter']['orders']} by waiters\n"
                f"❌ {rep['rejected']} rejected · {rep['cancelled']} cancelled\n"
                f"⭐ {rep['rating'] or '-'} rating\n🔥 Top: {top}\n\nRiders:\n{riders}")

    def csv_bytes(self, days: int) -> bytes:
        start = self.day_start() - (max(1, min(days, 90)) - 1) * 86400
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["code", "date", "time", "status", "customer", "phone", "type", "address", "items", "subtotal",
                    "delivery_fee", "packaging", "discount", "promo", "total", "payment", "paid", "rider", "scheduled_for",
                    "minutes_to_deliver", "rating", "rider_rating", "feedback", "source", "taken_by", "table",
                    "receipt_checked_by"])
        m = self.menu
        for o in self.store.orders_between(start):
            t_ = R.local(o.created_at, self.cfg.tz_offset_hours)
            lines = order_lines(m, o, self.source.menu)
            row = [o.code, time.strftime("%Y-%m-%d", t_), time.strftime("%H:%M", t_), o.status, o.customer_name,
                   o.phone, o.fulfillment, o.address, "; ".join(f"{q}x {n}" for _, n, q, _ in lines),
                   o.subtotal / 100, o.delivery_fee / 100, o.packaging / 100, o.discount / 100, o.promo, o.total / 100,
                   o.payment, "yes" if o.paid else "no", o.rider_name,
                   self.when_text(o.scheduled_for) if o.scheduled_for else "",
                   round((o.done_at - o.created_at) / 60) if o.done_at else "", o.rating or "",
                   o.rider_rating or "", o.feedback, {"": "online"}.get(o.source, o.source), o.taken_by_name,
                   o.table_no, o.receipt_ok_by]
            w.writerow([csv_safe(x) for x in row])
        return ("\ufeff" + out.getvalue()).encode("utf-8")  # the BOM makes Excel read Amharic names right

    async def send_csv(self, user_id: int, days: int) -> None:
        data = self.csv_bytes(days)
        day = time.strftime("%Y-%m-%d", R.local(time.time(), self.cfg.tz_offset_hours))
        await self.app.bot.send_document(user_id, InputFile(io.BytesIO(data), filename=f"greenhouse-orders-{day}.csv"),
                                         caption=f"🧾 Orders, last {days} day(s)")

    def summary_window(self, now: float) -> tuple[bool, str, float, float]:
        """(due, business day, from, to) for the nightly summary: 15 minutes to 4 hours after closing time,
        covering the day since that opening (closing after midnight counts for the evening before)."""
        hours = self.rules["hours"]
        tz = self.cfg.tz_offset_hours
        t_ = R.local(now, tz)
        now_min = t_.tm_hour * 60 + t_.tm_min
        if not hours["enabled"]:   # the 24 hours up to 23:30, so a late-night order is in the next one
            return now_min >= 23 * 60 + 30, time.strftime("%Y-%m-%d", t_), now - 86400, now + 60
        open_min, close_min = R._minutes(hours["open"]), R._minutes(hours["close"])
        if open_min == close_min:  # open around the clock: the last 24 hours, at 23:30
            return now_min >= 23 * 60 + 30, time.strftime("%Y-%m-%d", t_), now - 86400, now + 60
        since_close = (now_min - close_min) % 1440
        close_ts = now - since_close * 60 - t_.tm_sec
        open_ts = close_ts - ((close_min - open_min) % 1440) * 60
        # one closing per calendar date, so the closing date is the key that marks "sent" (no repeats)
        day = time.strftime("%Y-%m-%d", R.local(close_ts, tz))
        return 15 <= since_close <= 240, day, open_ts, close_ts + 60

    async def _daily_summary(self, ctx) -> None:
        due, day, start, end = self.summary_window(time.time())
        if not due or self.store.get_setting("summary_sent", "") == day:
            return
        rep = self.report(1, start=start, end=end)
        if rep["orders"] or rep["rejected"] or rep["cancelled"]:
            who = self.ids_with_role(OWNER) or self.ids_with_role(ADMIN)
            sent = await self.dm(ctx, who, self.summary_text(rep), self.staff_app_button("📊 Open reports"))
            if who and not sent:
                return  # nobody got it (Telegram down?): try again next minute
        self.store.set_setting("summary_sent", day)

    async def audit_prices(self, by: int, role: str, changes: list) -> None:
        """Keep the last 100 price changes, and tell the owners when someone else changed a price."""
        log_ = self._json_setting("menu_audit", [])
        now = time.time()
        for dish, size, old, new in changes:
            log_.append({"at": now, "by": by, "role": role, "dish": dish, "size": size, "old": old, "new": new})
        self._save_json("menu_audit", log_[-100:])
        m = self.menu
        lines = "\n".join(f"• {escape(dish)}{' (' + escape(size) + ')' if size else ''}: "
                          f"{m.money(old) if old else '-'} → {m.money(new) if new else 'website price'}"
                          for dish, size, old, new in changes)
        await self._quietly(self.dm(self.ctx, self.ids_with_role(OWNER), f"🏷 {escape(self.staff_name(by))} changed "
                                    f"the menu prices:\n{lines}", skip=by), "price change note")

    # =========================================================================
    # cash the riders carry
    # =========================================================================
    def cash_in_hand(self, rider_id: int) -> dict:
        orders = self.store.unsettled_cash(rider_id)
        return {"amount": sum(o.total for o in orders), "orders": len(orders)}

    async def settle_cash(self, rider_id: int, by: int, order_ids: list[int] | None = None) -> dict | None:
        done = self.store.settle_cash(rider_id, by, order_ids=order_ids)
        if done:
            await self.dm(self.ctx, [rider_id], f"💵 {escape(self.staff_name(by))} confirmed you handed over "
                                                f"<b>{self.menu.money(done['amount'])}</b> ({done['orders']} orders). "
                                                "Thank you!")
        return done

    # =========================================================================
    # customers
    # =========================================================================
    def lang_for(self, user_id: int) -> str:
        return self.store.get_session(user_id, user_id).lang or "en"

    def history(self, user_id: int) -> list[dict]:
        m = self.menu
        out = []
        sold_out = self.sold_out
        for o in self.store.orders_for_user(user_id, limit=20):
            lines = [{"key": k, "name": n, "qty": q, "available": m.is_valid_key(k)
                      and k.partition(":")[0] not in sold_out} for k, n, q, _ in order_lines(m, o, self.source.menu)]
            gone = [k for k in o.cart if not m.is_valid_key(k)]
            out.append({"id": o.id, "code": o.code, "status": o.status, "created": o.created_at, "total": o.total,
                        "fulfillment": o.fulfillment, "lines": lines, "missing": len(gone),
                        "rating": o.rating, "rider_rating": o.rider_rating, "rider_name": o.rider_name})
        return out

    def save_place(self, user_id: int, key: str, place: dict | None) -> dict:
        s = self.store.get_session(user_id, user_id)
        if key not in ("home", "work", "other"):
            raise ValueError(t(s.lang, "place_unknown"))
        if place is not None and not isinstance(place, dict):
            raise ValueError(t(s.lang, "place_empty"))
        if place is None:
            s.places.pop(key, None)
        else:
            point = valid_point(place.get("lat"), place.get("lon"))
            address = str(place.get("address") or "").strip()[:200]
            if not point and not address:
                raise ValueError(t(s.lang, "place_empty"))
            s.places[key] = {"address": address, "lat": point[0] if point else None,
                             "lon": point[1] if point else None}
        self.store.save_session(s)
        return s.places

    async def customer_cancel(self, user_id: int, order_id: int) -> Order:
        from staff import ActionError
        o = self.store.get_order(order_id)
        if not o or o.user_id != user_id:
            raise ActionError(t(self.lang_for(user_id), "order_not_found"))
        return await self.change_order(order_id, "cancel", {"id": user_id, "role": "customer", "name": o.customer_name})

    def to_rate(self, user_id: int) -> dict | None:
        """The customer's last delivered order, while they can still say how it was (a day and a half),
        for the app's "how was it?" pop-up. `due`: they've likely finished eating, so it may pop up."""
        now = time.time()
        for o in self.store.orders_for_user(user_id, limit=3):
            if o.status != db.DELIVERED or not o.done_at or now - o.done_at > 36 * 3600 or o.feedback:
                continue
            lines = order_lines(self.menu, o, self.source.menu)
            return {"id": o.id, "code": o.code, "fulfillment": o.fulfillment, "rating": o.rating,
                    "rider_rating": o.rider_rating, "rider_name": o.rider_name if o.rider_id else "",
                    "lines": [{"name": n, "qty": q} for _, n, q, _ in lines],
                    "due": now >= o.done_at + eating_minutes(self.menu, o) * 60}
        return None

    async def rate(self, user_id: int, order_id: int, food: int | None, rider: int | None,
                   feedback: str | None = None, tags: list | None = None) -> Order:
        o = self.store.get_order(order_id)
        if not o or o.user_id != user_id or o.status != db.DELIVERED:
            raise ValueError(t(self.lang_for(user_id), "rate_later"))
        food, rider = _stars(food), _stars(rider)
        fields = {}
        if food and not o.rating:
            fields["rating"] = max(1, min(5, int(food)))
        if rider and o.rider_id and not o.rider_rating:
            fields["rider_rating"] = max(1, min(5, int(rider)))
        words = clean_feedback(feedback, tags)
        if words and not o.feedback:   # once per order: it goes to the team as it is
            fields["feedback"] = words
        if fields:
            o = self.store.update_order(o.id, **fields)
            self.forget_board()
            if "feedback" in fields:
                rider_part = f", rider {escape(o.rider_name)} {o.rider_rating or '-'}⭐" if o.rider_id else ""
                await self.notify_support(self.ctx, f"💬 <b>{escape(o.customer_name)}</b> on {o.code} (food "
                                                    f"{o.rating or '-'}⭐{rider_part}):\n<i>{escape(words)}</i>"
                                                    "\n\nReply to this message to answer them.",
                                          user_chat_id=o.chat_id)
            elif fields.get("rating", 5) <= 3 or fields.get("rider_rating", 5) <= 2:
                await self.notify_support(self.ctx, f"⚠️ {escape(o.customer_name)} rated {o.code}: food "
                                                    f"{o.rating or '-'}⭐, rider {o.rider_rating or '-'}⭐. Please follow up.",
                                          user_chat_id=o.chat_id)
        return o

    async def on_rider_rating(self, update: Update, ctx) -> None:
        q = update.callback_query
        _, order_id, stars = (q.data or "rr:0:0").split(":")
        await q.answer()
        try:
            await self.rate(q.from_user.id, int(order_id), None, int(stars))
        except ValueError:
            return
        lang = self.lang_for(q.from_user.id)
        url = self.cfg.webapp_url
        kb = Kb([[Btn(tr(lang, "write_feedback"), web_app=WebAppInfo(url + "#rate"))]]) if url.startswith("https://") else None
        try:
            await q.message.edit_text(f"{'⭐' * max(1, min(5, int(stars)))} " + tr(lang, "thanks"), reply_markup=kb)
        except TelegramError:
            pass

    async def ask_rider_rating(self, ctx, o: Order) -> None:
        if not (o.is_delivery and o.rider_id) or o.rider_rating:
            return
        await self.send(ctx, o.chat_id, tr(self.lang_for(o.user_id), "rate_rider", name=escape(o.rider_name or "Rider")),
                        Kb([[Btn(f"{n}⭐", callback_data=f"rr:{o.id}:{n}") for n in range(1, 6)]]))

    # =========================================================================
    # Chapa
    # =========================================================================
    @property
    def chapa(self) -> Chapa | None:
        if not self.cfg.chapa_secret_key:
            return None
        return Chapa(self.cfg.chapa_secret_key, self.cfg.chapa_api_base, self.cfg.chapa_webhook_secret)

    async def start_chapa(self, s: Session, q: dict, scheduled_for: float | None) -> dict:
        chapa = self.chapa
        m = self.menu
        # one open online payment per customer: an older checkout is finished (if it was paid) or cancelled
        for old in self.store.pending_payments(s.user_id, time.time() - 24 * 3600):
            res = await self.complete_chapa(old["tx_ref"])
            if res.get("status") != "paid":
                self.store.set_payment(old["tx_ref"], status="cancelled")
        tx_ref = Chapa.new_tx_ref(m.restaurant.order_prefix)
        base = self.cfg.webhook_url.rstrip("/")
        snapshot = {"cart": s.cart, "notes": s.notes, "fulfillment": s.fulfillment, "address": s.address,
                    "phone": s.phone, "name": s.name, "chat_id": s.chat_id, "fee": q["fee"], "discount": q["discount"],
                    "promo": q["promo"], "subtotal": q["subtotal"], "total": q["total"], "pack": q.get("pack") or [],
                    "scheduled_for": scheduled_for, "items": m.snapshot(s.cart)}
        self.store.create_payment(tx_ref, s.user_id, q["total"], snapshot)
        p = self.promos.get(q["promo"]) if q["promo"] and q["promo"] != "LOYALTY" else None
        if p and p.get("max_uses") and self.store.count_promo_uses(q["promo"]) > p["max_uses"]:
            # someone else took the last use while this checkout was starting
            self.store.set_payment(tx_ref, status="cancelled")
            raise ValueError(t(self.lang_for(s.user_id), "promo_invalid"))
        username = self.app.bot.username
        # the payment's record must be on Turso before the customer can pay: a restart in between must not
        # leave a payment nobody knows about
        import asyncio
        await asyncio.to_thread(self.store.flush, 10)
        url = await chapa.initialize(
            tx_ref=tx_ref, amount_cents=q["total"], currency=self.cfg.currency_code, first_name=s.name.split(" ")[0],
            phone=s.phone, callback_url=f"{base}/chapa/callback", return_url=f"https://t.me/{username}?start=paid",
            title=m.restaurant.name, description=f"Order {len(s.cart)} item(s)")
        return {"ok": True, "next": "chapa", "checkout_url": url, "tx_ref": tx_ref, "total": q["total"],
                "test": chapa.test_mode}

    def _paid_result(self, p: dict | None) -> dict:
        if not p:
            return {"status": "unknown"}
        o = self.store.get_order(p["order_id"]) if p.get("order_id") else None
        if p["status"] == "paid":
            return {"status": "paid", "code": o.code if o else "", "order_id": p.get("order_id")}
        return {"status": p["status"]}

    async def complete_chapa(self, tx_ref: str) -> dict:
        """Check a payment with Chapa and, the first time it succeeds, turn it into an order."""
        p = self.store.payment(tx_ref)
        if not p or p["status"] in ("paid", "orphan"):
            return self._paid_result(p)
        chapa = self.chapa
        if not chapa:
            return {"status": p["status"]}
        record = await chapa.verify(tx_ref)
        if not paid_enough(record, p["amount"], self.cfg.currency_code):
            failed = record and str(record.get("status", "")).lower() in ("failed", "cancelled")
            if failed and p["status"] == "pending":
                self.store.set_payment(tx_ref, status="failed")
            if p["status"] == "cancelled":
                return {"status": "cancelled"}
            return {"status": "failed" if failed else "pending"}
        if p["status"] == "cancelled":
            # money came in for a checkout the customer had given up on: no order, a person must sort it out
            self.store.set_payment(tx_ref, status="orphan")
            await self._chapa_alert(f"💳⚠️ Chapa payment <code>{escape(tx_ref)}</code> "
                                    f"({self.menu.money(p['amount'])}) was paid after the customer cancelled it. "
                                    "No order was made: please call them, then refund or take the order by hand.")
            return {"status": "cancelled"}
        if not self.store.claim_payment(tx_ref):
            return self._paid_result(self.store.payment(tx_ref))  # someone else is turning it into an order
        d = p["data"]
        try:
            o = self._order_from_payment(tx_ref, p)
        except Exception:
            log.exception("Chapa payment %s: could not create the order", tx_ref)
            self.store.release_payment(tx_ref)
            await self._chapa_alert(f"💳⚠️ Chapa payment <code>{escape(tx_ref)}</code> "
                                    f"({self.menu.money(p['amount'])}) went through but the order could not be "
                                    "saved. I'll keep trying; please check the board.")
            return {"status": "pending"}
        s = self.store.get_session(p["user_id"], d.get("chat_id") or p["user_id"])
        if s.cart == d.get("cart"):  # still the same cart: it's been ordered now
            s.reset_order()
            self.store.save_session(s)
        ctx = self.ctx
        import screens
        await self.later(("chat", o.id), ("Chapa confirmation", self.send(ctx, o.chat_id, screens.confirmed(self.menu, o))))
        await self.later(("group", o.id), ("Chapa kitchen ticket", self.post_to_kitchen(ctx, o)))
        return {"status": "paid", "code": o.code, "order_id": o.id}

    def _order_from_payment(self, tx_ref: str, p: dict) -> Order:
        d = p["data"]
        s = self.store.get_session(p["user_id"], d.get("chat_id") or p["user_id"])
        snap = Session(user_id=s.user_id, chat_id=d.get("chat_id") or s.chat_id, name=d.get("name") or s.name,
                       cart=d["cart"], notes=d.get("notes", ""), fulfillment=d["fulfillment"],
                       address=d.get("address", ""), phone=d.get("phone") or s.phone, lang=s.lang)
        if self.chapa and self.chapa.test_mode:   # a test key: Chapa says "paid" but no money moved
            snap.notes = ("⚠️ TEST PAYMENT (Chapa test key): no real money. " + snap.notes).strip()
            log.warning("order paid with a Chapa TEST key: switch to the live key before real customers pay")
        o = self.store.create_order(snap, self.menu.restaurant.order_prefix, d["subtotal"], d["fee"], "chapa", True,
                                    discount=d.get("discount", 0), promo=d.get("promo", ""),
                                    scheduled_for=d.get("scheduled_for"), order_key="chapa:" + tx_ref,
                                    items=d.get("items") or self.menu.snapshot(d["cart"]), pack=d.get("pack"))
        o = self.pin_order(o)
        self.store.set_payment(tx_ref, order_id=o.id)
        return o

    async def _chapa_alert(self, text: str) -> None:
        try:
            await self.dm(self.ctx, self.ids_with_role(*MANAGERS), text, self.staff_app_button())
        except Exception:
            log.exception("could not alert the managers about a payment")

    async def cancel_chapa(self, user_id: int, tx_ref: str) -> dict:
        """The customer chose another way to pay: their open checkout is cancelled (unless it was paid)."""
        p = self.store.payment(tx_ref)
        if not p or p["user_id"] != user_id:
            raise ValueError(t(self.lang_for(user_id), "payment_not_found"))
        if p["status"] in ("pending", "failed"):
            res = await self.complete_chapa(tx_ref)
            if res.get("status") == "paid":
                return res
            self.store.set_payment(tx_ref, status="cancelled")
        return self._paid_result(self.store.payment(tx_ref))

    async def _recheck_chapa(self, ctx) -> None:
        """Payments whose callback never came: ask Chapa ourselves, every few minutes, for a day."""
        now = time.time()
        if not self.chapa or now - getattr(self, "_last_chapa_check", 0) < CHAPA_RECHECK:
            return
        self._last_chapa_check = now
        for p in self.store.pending_payments(None, now - 24 * 3600):
            if now - (p.get("created_at") or now) < 120:
                continue  # the customer is probably still on the checkout page
            try:
                await self.complete_chapa(p["tx_ref"])
            except Exception:
                log.exception("Chapa re-check of %s failed", p["tx_ref"])

    # convenience for screens / APIs
    def check_quote(self, q: dict, lang: str = "en") -> None:
        """Raises the quote's problem; quote() already wrote it in the customer's language."""
        if q["error"]:
            raise ValueError(q["error"])
        if q["promo_error"]:
            raise ValueError(q["promo_error"])

    def team_extra(self) -> dict:
        return {"applications": self.applications_json(),
                "blocked": [{"id": int(k), **v} for k, v in self.blocked.items()]}

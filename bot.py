"""GREEN HOUSE ordering bot for Telegram.

Customer flow (private chat):
  "Hi" → branded welcome → menu by category (live from the website, with photos) → dish (size,
  quantity) → cart → drink suggestion (the AI understands "mango juice please, and no onions") →
  delivery or pickup → address + phone → pay cash / telebirr / CBE (receipt screenshot) / card →
  order confirmed → live status updates → star rating.

Team flow (staff.py): owner, admins, kitchen and riders each get their own screen in the same Mini
App and private messages from the bot: admin accepts (prep time) → kitchen marks ready → a rider
takes the delivery → picked up → delivered. Every order is also posted to the staff group (if set)
as a backup log whose buttons work too. "Talk to us" chats are relayed to the group.

Run:  python bot.py
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import inspect
import json
import logging
import re
import threading
import time
import weakref
from dataclasses import dataclass, replace
from html import escape, unescape
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LabeledPrice,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardRemove,
    Update,
    WebAppInfo,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, ChatMigrated, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackContext,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    TypeHandler,
    Defaults,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

import db
import receipt_check
import rules as R
import screens
from ai import Interpretation, Waiter
from cards import CardMaker
from config import Config, load_config

STAFF_GROUP_KEY = "staff_group"  # setting: the group chosen with /setgroup (wins over STAFF_CHAT_ID)
from db import Order, Session, Store
from menu import Menu, load_restaurant
from menu_source import MenuSource
from screens import Screen
from i18n import lang_of, tr
from i18n_extra import t
from ops import NeedPhone, OpsMixin, ask_rating_at
from watch import ANY_ORDER, Watch
from rules import apply_menu_edits
from staff import (MANAGERS, OWNER, ActionError, StaffMixin, order_lines, pin_from_address, reject_reason_text,
                   valid_point)

log = logging.getLogger("greenhouse-bot")

Ctx = ContextTypes.DEFAULT_TYPE
CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096
MAX_PER_DISH = 50     # more of one dish than this from the app: please call us
MAX_LINES = 100       # different dishes in one app order
DB_REFRESH = 30 * 60  # seconds between background reloads of the in-memory database copy
TG_PER_SECOND = 25        # messages a second, all chats (Telegram allows 30)
TG_GROUP_PER_MINUTE = 18  # messages a minute into the staff group (Telegram allows 20)
RECEIPT_HOURS = 3     # a transfer receipt is taken this long after the payment step
RETRY_PAUSE = 1.0     # seconds before trying a Telegram call again after a network error
MAX_RETRY_WAIT = 5.0  # longest we wait when Telegram says "too many requests"


def _seconds(value) -> float:
    return value.total_seconds() if hasattr(value, "total_seconds") else float(value)


async def tg_retry(call, *args, **kw):
    """One Telegram call, tried again once after flood control (waiting up to 5 s) or a network hiccup.
    BadRequest / Forbidden are raised at once: trying again won't change the answer."""
    for attempt in (0, 1):
        try:
            return await call(*args, **kw)
        except (BadRequest, Forbidden):
            raise
        except RetryAfter as e:
            if attempt:
                raise
            await asyncio.sleep(min(_seconds(e.retry_after), MAX_RETRY_WAIT))
        except (TimedOut, NetworkError):
            if attempt:
                raise
            await asyncio.sleep(RETRY_PAUSE)


def _with_lang(fn, *args, lang: str = "en", **kw):
    """Call a shop helper (ops.py) in the customer's language when it takes one."""
    try:
        takes = "lang" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    return fn(*args, lang=lang, **kw) if takes else fn(*args, **kw)


def _to_int(value, default: int | None = None) -> int | None:
    """A whole number from a button or the app, or `default` (never raises)."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d{1,15}\s*", value):
        return int(value)
    return default


def _same_phone(a: str, b: str) -> bool:
    da, db_ = re.sub(r"\D", "", a or ""), re.sub(r"\D", "", b or "")
    return bool(da) and da[-9:] == db_[-9:]


@dataclass
class AppReceipt:
    """A payment receipt uploaded in the Mini App. It goes straight into our database, never through a chat."""
    data: bytes
    kind: str        # "photo" or "pdf"
    check: str = ""  # what receipt_check saw: "telebirr", "cbe", "awash", "dashen", "ussd" or "pdf" ("" when the check is off)
    fp: str = ""     # its fingerprint (receipt_check), to spot the same screenshot sent for another order


class RestaurantBot(StaffMixin, OpsMixin):
    def __init__(self, cfg: Config, source: MenuSource, store: Store, waiter: Waiter) -> None:
        saved = store.get_setting(STAFF_GROUP_KEY)
        if saved.lstrip("-").isdigit():  # the group an owner picked with /setgroup
            cfg = replace(cfg, kitchen_chat_id=int(saved), support_chat_id=int(saved))
        self.cfg = cfg
        self._album: receipt_check.Album | None = None   # fingerprints of kept receipts (duplicate check)
        self._album_lock = threading.Lock()
        self._staff_chats = filters.Chat(chat_id=[c for c in {cfg.kitchen_chat_id, cfg.support_chat_id} if c])
        self.source = source
        self.store = store
        self.watch = Watch()   # apps waiting for an order to change get their answer the moment it does
        store.on_order_change = self._order_changed
        # the team, the menu or a shop setting changed: every open screen hears it at once
        self.config_v = int(time.time() * 1000)
        store.on_config_change = self._config_changed
        self.waiter = waiter
        self._file_ids: dict[str, str] = {}  # local photo path -> Telegram file_id (upload once)
        self.cards = CardMaker(cfg.banner_path.parent, cfg.db_path.parent / "cards")
        self._applying = {a["user_id"] for a in store.applications("draft")}  # filling in a rider application
        self._menu_key: tuple | None = None
        self._menu: Menu | None = None
        self._waiter_key: tuple | None = None
        # per customer: their updates and app orders, one at a time (a lock nobody holds or waits for is dropped)
        self._locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()
        from webapp import RateLimiter
        # per customer: messages passed to the team, and messages read by the AI (each one costs money)
        self.chat_limits = RateLimiter({"support": (8, 8 / 60), "support_ping": (1, 1 / 600), "support_warn": (1, 1 / 600),
                                        "join": (5, 5 / 600), "ai": (12, 12 / 60), "ai_day": (200, 200 / 86400), "default": (60, 6.0)})
        self.text_block = True  # build_app turns this off in production (see register)
        screens.TZ_HOURS = cfg.tz_offset_hours
        self._sync_waiter()

    @property
    def menu(self) -> Menu:
        """The website menu, with the owner's edits from the staff app (prices, hidden dishes, extras)."""
        base = self.source.menu
        sale = self.sale
        live = R.sale_live(sale, time.time(), self.cfg.tz_offset_hours)   # a discount starts and ends by itself
        key = (id(base), self.store.get_setting("menu_edits", ""), self.store.get_setting("payments", ""),
               self.store.get_setting("builder", ""), self.store.get_setting("sale", "") if live else "")
        if key != self._menu_key:
            m = R.apply_payments(apply_menu_edits(base, self.menu_edits), self.payments if key[2] else None)
            b = self.builder
            if b["on"] or m.builder:
                m = copy.copy(m)
                m.builder = b if b["on"] else None
            if live:
                m = R.apply_sale(m, sale)
            self._menu = m
            self._menu_key = key
        return self._menu

    # =========================================================================
    # helpers
    # =========================================================================
    @property
    def card_available(self) -> bool:
        return bool(self.cfg.payment_provider_token) or self.cfg.demo_payments

    @property
    def banner(self) -> str:
        return str(self.cfg.banner_path) if self.cfg.banner_path.exists() else ""

    def with_cover(self, screen: Screen, name: str) -> Screen:
        """Use the designed cover assets/covers/<name>.jpg when there is one, else the website photo."""
        cover = self.cfg.banner_path.parent / "covers" / f"{name}.jpg"
        return screen._replace(photo=str(cover)) if cover.exists() else screen

    @property
    def base_delivery_fee(self) -> int:
        """The delivery fee before any distance extra, from the shop rules."""
        fee = R.delivery_fee(self.rules["delivery"], self.menu.restaurant.delivery_fee, None)[0]
        sale = self.live_sale()
        return R.sale_price(sale, fee) if fee and R.sale_on_fee(sale) else fee

    @property
    def pin_required(self) -> bool:
        """Deliveries need a map pin when the shop only delivers up to some distance (and knows where it is)."""
        return float(self.rules["delivery"].get("max_km") or 0) > 0 and self.shop_location is not None

    def _sync_waiter(self) -> None:
        """Give the AI waiter the menu customers see (owner edits included) and today's delivery fee."""
        key = (id(self.menu), self.base_delivery_fee)
        if key != self._waiter_key:
            self.waiter.set_menu(self.menu, delivery_fee=key[1])
            self._waiter_key = key

    def _user_lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = self._locks[user_id] = asyncio.Lock()
        return lock

    @staticmethod
    async def _safely(what: str, coro) -> None:
        """Run a step that comes after an order is saved: a failure is logged, and the next steps still run."""
        try:
            await coro
        except Exception:
            log.exception("%s failed (carrying on)", what)

    def _set_phone(self, s: Session, phone: str, verified: bool = False) -> None:
        """A new number is only verified when shared from the customer's own Telegram account."""
        if not _same_phone(phone, s.phone):
            s.phone_verified = verified
        elif verified:
            s.phone_verified = True
        s.phone = phone

    def session(self, update: Update) -> Session:
        u = update.effective_user
        s = self.store.get_session(u.id, update.effective_chat.id, u.full_name)
        if not s.lang:
            s.lang = lang_of(u.language_code)
            self.store.save_session(s)
        return s

    def session_quote(self, s: Session) -> dict:
        return self.quote(s.cart, s.fulfillment, pin_from_address(s.address), s.user_id)

    def _photo_input(self, photo: str):
        """URL as-is; local files are uploaded once, then re-used by file_id."""
        if photo.startswith(("http://", "https://")):
            return photo
        return self._file_ids.get(photo) or Path(photo).read_bytes()

    def _remember_file_id(self, photo: str, sent: Message | None) -> None:
        if sent is not None and sent.photo and not photo.startswith(("http://", "https://")):
            self._file_ids[photo] = sent.photo[-1].file_id

    async def render(self, update: Update, ctx: Ctx, screen: Screen | str) -> None:
        """Show a screen: edit the message the tapped button was on, or send a new message."""
        if isinstance(screen, str):
            screen = Screen(screen)
        text, kb, photo = screen
        if photo and len(text) > CAPTION_LIMIT:
            photo = ""
        q = update.callback_query
        chat_id = update.effective_chat.id
        msg = q.message if q else None
        if isinstance(msg, Message):  # (very old messages come back as InaccessibleMessage)
            try:
                if photo and msg.photo:
                    sent = await msg.edit_media(
                        InputMediaPhoto(self._photo_input(photo), caption=text, parse_mode=ParseMode.HTML),
                        reply_markup=kb)
                    if isinstance(sent, Message):
                        self._remember_file_id(photo, sent)
                    return
                if not photo and not msg.photo:
                    await msg.edit_text(text, reply_markup=kb)
                    return
                await msg.delete()
            except BadRequest as e:
                if "not modified" in str(e).lower():
                    return
                log.debug("edit failed (%s); sending a new message", e)
            except TelegramError as e:  # network trouble, flood control, blocked: try a fresh message
                log.info("edit in chat %s failed (%s); sending a new message", chat_id, e)
            except OSError as e:  # a local photo file went missing
                log.warning("photo %s unreadable (%s)", photo, e)
                photo = ""
        await self.send_screen(ctx, chat_id, Screen(text, kb, photo))

    async def send_screen(self, ctx: Ctx, chat_id: int, screen: Screen) -> Message | None:
        """Send a screen (photo + caption, or text). Never raises: a failure is logged and gives None."""
        text, kb, photo = screen
        if photo and len(text) <= CAPTION_LIMIT:
            try:
                sent = await tg_retry(ctx.bot.send_photo, chat_id, self._photo_input(photo), caption=text,
                                      reply_markup=kb)
                self._remember_file_id(photo, sent)
                return sent
            except Forbidden:
                log.warning("chat %s blocked the bot", chat_id)
                return None
            except (TelegramError, OSError) as e:  # e.g. Telegram couldn't fetch the photo: show the screen without it
                log.warning("photo %s failed (%s); sending text only", photo, e)
        return await self.send(ctx, chat_id, text, kb)

    async def send(self, ctx: Ctx, chat_id: int, text: str, kb=None) -> Message | None:
        """Send a message. Never raises (callers often run right after an order is saved): flood control and
        network hiccups are retried once, then the failure is logged and None returned."""
        if not chat_id:   # an order taken by phone or at a table: the customer has no chat with us
            return None
        try:
            return await tg_retry(ctx.bot.send_message, chat_id, text, reply_markup=kb)
        except ChatMigrated as e:  # the group became a supergroup and has a new id
            if self._follow_staff_group(chat_id, e.new_chat_id):
                return await self.send(ctx, e.new_chat_id, text, kb)
            log.warning("chat %s moved to %s", chat_id, e.new_chat_id)
        except Forbidden:
            log.warning("chat %s blocked the bot", chat_id)
        except BadRequest as e:
            if len(text) > TEXT_LIMIT or "too long" in str(e).lower() or "parse entities" in str(e).lower():
                short = _plain(text)
                short = short if len(short) <= TEXT_LIMIT - 10 else short[:TEXT_LIMIT - 10] + "…"
                try:  # too long, or broken HTML: plain text still gets the message through
                    return await tg_retry(ctx.bot.send_message, chat_id, short, reply_markup=kb, parse_mode=None)
                except TelegramError as e2:
                    log.warning("could not message chat %s: %s", chat_id, e2)
            else:
                log.warning("could not message chat %s: %s", chat_id, e)
        except TelegramError as e:
            log.warning("could not message chat %s: %s", chat_id, e)
        return None

    def welcome(self, first_name: str = "") -> Screen:
        return screens.welcome(self.menu, first_name, self.banner, self.cfg.webapp_url)

    # =========================================================================
    # menu sync
    # =========================================================================
    async def refresh_menu(self, ctx: Ctx | None = None) -> None:
        await self.source.refresh()
        self._sync_waiter()

    # =========================================================================
    # customer: commands
    # =========================================================================
    async def cmd_start(self, update: Update, ctx: Ctx) -> None:
        s = self.session(update)
        if s.stage != "idle":  # restarting mid-checkout goes back to browsing; the cart is kept
            s.stage = "idle"
            self.store.save_session(s)
        if ctx.args and ctx.args[0].startswith("join-"):  # a team invite link
            return await self.join_team(update, ctx, ctx.args[0][5:])
        if ctx.args and ctx.args[0] == "staff" and self.role_of(update.effective_user.id):
            return await self.cmd_staff(update, ctx)
        if ctx.args and ctx.args[0] == "rider":  # t.me/<bot>?start=rider
            return await self.start_application(update, ctx)
        if ctx.args and ctx.args[0] == "paid":  # back from the Chapa payment page
            return await self.send(ctx, s.chat_id, tr(s.lang, "paid_back"))
        if ctx.args and ctx.args[0] == "menu":  # deep link: t.me/<bot>?start=menu
            return await self.render(update, ctx, screens.categories(self.menu, s.cart, self.banner))
        if self.role_of(update.effective_user.id) and self.staff_app_button():  # the team: their own dashboard
            return await self.cmd_staff(update, ctx)
        await self.render(update, ctx, self.welcome(update.effective_user.first_name))

    async def cmd_menu(self, update: Update, ctx: Ctx) -> None:
        s = self.session(update)
        await self.render(update, ctx, screens.categories(self.menu, s.cart, self.banner))

    async def cmd_cart(self, update: Update, ctx: Ctx) -> None:
        s = self.session(update)
        await self.render(update, ctx, screens.cart(self.menu, s.cart, s.notes))

    async def cmd_track(self, update: Update, ctx: Ctx) -> None:
        o = self.store.latest_order(update.effective_user.id)
        await self.render(update, ctx, screens.tracking(self.menu, o))

    async def cmd_help(self, update: Update, ctx: Ctx) -> None:
        r = self.menu.restaurant
        lines = [f"<b>{escape(r.name)}</b> · <i>{escape(r.tagline)}</i>"]
        if r.address:
            lines.append(f"📍 {escape(r.address)}")
        if r.hours:
            lines.append(f"🕒 {escape(r.hours)}")
        if r.phones:
            lines.append("📞 " + " · ".join(escape(p) for p in r.phones))
        if r.delivery_note:
            lines.append(f"🛵 {escape(r.delivery_note)}")
        lines.append("\n/menu – the menu\n/cart – your cart\n/track – track your order\n/team – talk to a person\n"
                     "/rider – become a GREEN HOUSE rider\n\n"
                     "Or just type what you'd like, e.g. “2 cheese burgers and a mango juice, no onions”.")
        await update.effective_message.reply_text("\n".join(lines))

    async def cmd_team(self, update: Update, ctx: Ctx) -> None:
        await self.start_human(update, ctx, self.session(update))

    # =========================================================================
    # customer: buttons
    # =========================================================================
    async def on_button(self, update: Update, ctx: Ctx) -> None:
        q = update.callback_query
        data = q.data or ""
        s = self.session(update)
        if not (q.data or "").startswith("add:"):
            await q.answer()
        m = self.menu

        if data == "noop":
            return
        if data.startswith(("payok:", "payno:")):   # the owner confirming new payment accounts
            said = await self.confirm_payments(data[6:], update.effective_user.id, data.startswith("payok:"))
            self.waiter.set_menu(self.menu)
            if not self.__dict__.get("_pay_pending"):   # settled: take the buttons away
                try:
                    await q.edit_message_reply_markup(None)
                except TelegramError:
                    pass
            return await self.send(ctx, q.message.chat_id, escape(said))
        if data == "home":
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, self.welcome(update.effective_user.first_name))
        if data == "menu":
            if s.stage != "idle":
                s.stage = "idle"
                self.store.save_session(s)
            return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
        if data == "best":
            if not m.best_sellers:
                return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
            return await self.render(update, ctx, self.with_cover(screens.best_sellers(m, s.cart), "best"))
        if data.startswith("cat:"):
            if not m.category(data[4:]):
                return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
            return await self.render(update, ctx, self.with_cover(screens.category(m, data[4:], s.cart), data[4:]))
        if data.startswith("item:"):
            parts = data.split(":", 3)
            if len(parts) != 4 or not m.item(parts[1]):  # menu changed since this button was shown
                return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
            _, item_id, variant_id, qty = parts
            screen = screens.item(m, item_id, variant_id, _to_int(qty, 1))
            card = await asyncio.to_thread(self.cards.card_for, m, m.item(item_id))
            return await self.render(update, ctx, screen._replace(photo=card) if card else screen)
        if data.startswith("add:"):
            parts = data.split(":", 3)
            if len(parts) != 4:
                await q.answer()
                return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
            _, item_id, variant_id, qty = parts
            if item_id in self.sold_out:
                await q.answer(tr(s.lang, "sold_out_one"), show_alert=True)
                return
            await q.answer()
            key = m.line_key(item_id, variant_id or None)
            if m.is_valid_key(key):
                s.cart[key] = min(screens.MAX_QTY, s.cart.get(key, 0) + max(1, _to_int(qty, 1)))
                s.stage = "idle"
                self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart, s.notes))
        if data == "cart":
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart, s.notes))
        if data.startswith(("inc:", "dec:", "inc#", "dec#")):
            key = data[4:]
            if data[3] == "#":   # a line whose key is too long for a button (a built burger): by position
                keys = list(s.cart)
                key = keys[int(key)] if key.isdigit() and int(key) < len(keys) else ""
            if key in s.cart:
                s.cart[key] = min(s.cart[key] + (1 if data.startswith("inc:") else -1), screens.MAX_QTY)
                if s.cart[key] <= 0:
                    del s.cart[key]
                self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart, s.notes))
        if data == "clear":
            s.reset_order()
            self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart))
        if data == "checkout":
            return await self.advance(update, ctx, s)
        if data.startswith("up:"):
            if s.stage != "upsell":
                return await self.advance(update, ctx, s)
            if data.startswith("up:add:"):
                drink = m.item(data[7:])
                if drink and m.is_valid_key(drink.id):
                    s.cart[drink.id] = s.cart.get(drink.id, 0) + 1
                    s.upsell_done = True
                    self.store.save_session(s)
                    await self.render(update, ctx, f"Done ✅ {escape(drink.name)} added.")
                    return await self.advance(_without_query(update), ctx, s)
            s.upsell_done = True
            self.store.save_session(s)
            return await self.advance(update, ctx, s)
        if data.startswith("ful:"):
            if s.stage not in ("fulfillment", "address", "phone", "payment"):
                return await self.advance(update, ctx, s)
            s.fulfillment = data[4:]
            self.store.save_session(s)
            return await self.advance(update, ctx, s)
        if data == "addr:last":
            if s.stage == "address" and s.last_address:
                s.address = s.last_address
                self.store.save_session(s)
            return await self.advance(update, ctx, s)
        if data.startswith("pay:"):
            return await self.on_pay(update, ctx, s, data[4:])
        if data == "track":
            return await self.cmd_track(update, ctx)
        if data == "human":
            return await self.start_human(update, ctx, s)
        if data == "bot":
            return await self.end_human(ctx, s, by_staff=False, update=update)
        if data.startswith("rate:"):
            return await self.on_rating(update, ctx, s, data)
        if data.startswith("cancel:") and data[7:].isdigit():
            try:
                await self.customer_cancel(s.user_id, int(data[7:]))
            except (ActionError, ValueError) as e:
                return await self.send(ctx, s.chat_id, escape(str(e)))
            return await self.cmd_track(update, ctx)

    # =========================================================================
    # checkout state machine
    # =========================================================================
    async def advance(self, update: Update, ctx: Ctx, s: Session) -> None:
        """Move the customer to the next missing step of checkout."""
        m = self.menu
        lang = s.lang or "en"
        removed = [k for k in s.cart if not m.is_valid_key(k)]
        if removed:  # dishes taken off the menu since they were added: drop them, and say so
            s.cart = {k: v for k, v in s.cart.items() if m.is_valid_key(k)}
            self.store.save_session(s)
            names = dict.fromkeys(escape(m.item(k.partition(":")[0]).name) if m.item(k.partition(":")[0])
                                  else tr(lang, "a_dish") for k in removed)
            await self.send(ctx, s.chat_id, tr(lang, "menu_removed", items=", ".join(names)))
            update = _without_query(update)
        if not m.cart_lines(s.cart):
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart))
        if not self.accepting():
            s.stage = "idle"
            self.store.save_session(s)
            later = (self.shop_open and self.rules["schedule"]["enabled"]
                     and self.cfg.webapp_url.startswith("https://"))
            return await self.render(update, ctx, Screen(
                self.closed_msg(lang) + tr(lang, "closed_cart_saved") + (tr(lang, "closed_app_later") if later else ""),
                screens.cart(m, s.cart, s.notes)[1]))
        gone = self.unavailable_lines(s.cart)
        if gone:
            out = self.sold_out
            s.cart = {k: v for k, v in s.cart.items() if k.partition(":")[0] not in out}
            s.stage = "idle"
            self.store.save_session(s)
            await self.send(ctx, s.chat_id, tr(lang, "sold_out_removed", items=", ".join(escape(n) for n in gone)))
            return await self.render(_without_query(update), ctx, screens.cart(m, s.cart, s.notes))
        if not s.upsell_done and m.should_offer_upsell(s.cart):
            s.stage = "upsell"
            self.store.save_session(s)
            return await self.render(update, ctx, self.with_cover(screens.upsell(m, s.cart), "drinks"))
        s.upsell_done = True
        if s.fulfillment not in ("delivery", "pickup"):
            s.stage = "fulfillment"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.fulfillment(m, self.base_delivery_fee))
        if s.fulfillment == "delivery" and not s.address:
            s.stage = "address"
            self.store.save_session(s)
            last = s.last_address if not self.pin_required or pin_from_address(s.last_address) else ""
            return await self.render(update, ctx, screens.ask_address(last, self.pin_required))
        if s.fulfillment == "delivery" and self.pin_required and not pin_from_address(s.address):
            # the shop delivers only so far: a typed address alone can't be checked
            s.stage = "address"
            self.store.save_session(s)
            return await self.render(update, ctx, Screen(tr(lang, "share_location")))
        if s.fulfillment == "delivery" and not s.phone:
            s.stage = "phone"
            self.store.save_session(s)
            text, kb = screens.ask_phone()
            if update.callback_query and isinstance(update.callback_query.message, Message):
                try:
                    await update.callback_query.message.edit_reply_markup(None)
                except BadRequest:
                    pass
            await self.send(ctx, s.chat_id, text, kb)  # reply keyboard needs a new message
            return
        q = self.session_quote(s)
        if q["error"]:  # outside the delivery zone
            s.stage, s.address = "address", ""
            self.store.save_session(s)
            await self.send(ctx, s.chat_id, tr(lang, "zone_error", error=escape(q["error"])))
            return await self.render(_without_query(update), ctx, screens.fulfillment(m, self.base_delivery_fee))
        s.stage = "payment"
        self.store.save_session(s)
        await self.render(update, ctx, screens.summary(m, s.cart, s.notes, s.fulfillment, s.address, s.phone,
                                                       self.card_available, q, cash=self.customer_cash))

    async def on_contact(self, update: Update, ctx: Ctx) -> None:
        if await self.on_application_message(update, ctx):
            return
        s = self.session(update)
        contact = update.effective_message.contact
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        phone = contact.phone_number if contact.phone_number.startswith("+") else "+" + contact.phone_number
        self._set_phone(s, phone, verified=contact.user_id == update.effective_user.id)
        self.store.save_session(s)
        await self.send(ctx, s.chat_id, tr(s.lang, "phone_saved", phone=escape(s.phone)), ReplyKeyboardRemove())
        if s.stage == "phone":
            await self.advance(update, ctx, s)

    # =========================================================================
    # paying and placing the order
    # =========================================================================
    def closed_msg(self, lang: str) -> str:
        return _with_lang(self.closed_text, lang=lang)

    def order_problem(self, s: Session, lang: str, q: dict | None = None,
                      scheduled_for: float | None = None) -> str | None:
        """Why this chat order can't be placed right now (closed, sold out, outside the delivery zone),
        translated; None when it can."""
        if not self.shop_open or (scheduled_for is None and not self.accepting()):
            return self.closed_msg(lang)
        gone = self.unavailable_lines(s.cart)
        if gone:
            return tr(lang, "sold_out_app", items=", ".join(escape(n) for n in gone))
        q = q or self.session_quote(s)
        if q["error"]:
            return tr(lang, "zone_error", error=escape(q["error"]))
        return None

    def bill_of(self, s: Session, q: dict) -> dict:
        """The whole bill the customer was shown (dishes, boxes and foil, delivery, discount, total), kept
        with a transfer so the receipt screen can show what the money is for."""
        return {"lines": [{"name": n, "qty": qty, "total": t} for _, n, qty, t in self.menu.cart_lines(s.cart)],
                "subtotal": q["subtotal"], "pack": q.get("pack") or [], "delivery": s.fulfillment == "delivery",
                "fee": q["fee"], "km": q.get("km"), "discount": q["discount"], "promo": q["promo"], "total": q["total"]}

    def _set_pending(self, user_id: int, value: dict | None) -> None:
        """What the customer was shown for a transfer (total, promo, later time). Every payment choice
        rewrites it, so an old promo or time can never reach a later receipt."""
        self.store.set_setting(f"pending:{user_id}", json.dumps(value) if value else "")

    async def on_pay(self, update: Update, ctx: Ctx, s: Session, method: str) -> None:
        m = self.menu
        lang = s.lang or "en"
        if s.stage not in ("payment", "receipt") or not m.cart_lines(s.cart):
            return await self.render(update, ctx, Screen(tr(lang, "already_placed"), self.welcome()[1]))
        self._set_pending(s.user_id, None)
        if self.order_problem(s, lang):  # closed, sold out or out of the zone since the summary: advance explains
            return await self.advance(update, ctx, s)
        q = self.session_quote(s)
        total = q["total"]
        try:
            _with_lang(self.order_guard, s, "cash" if method == "cash" else "transfer", lang=lang)
        except NeedPhone as e:
            s.stage = "phone"
            self.store.save_session(s)
            text, kb = screens.ask_phone()
            return await self.send(ctx, s.chat_id, "📱 " + escape(str(e)), kb)
        except ValueError as e:
            return await self.send(ctx, s.chat_id, escape(str(e)))
        if method == "cash" and self.customer_cash:
            return await self.finalize(update, ctx, s, payment="cash", paid=False)
        if method.startswith("tr:"):
            accounts = m.restaurant.active_transfer_accounts
            n = _to_int(method[3:], -1)
            if 0 <= n < len(accounts):
                s.stage = "receipt"
                s.pay_method = accounts[n]["name"]
                self.store.save_session(s)
                bill = self.bill_of(s, q)
                self._set_pending(s.user_id, {"at": time.time(), "total": total, "promo": "", "scheduled_for": None,
                                              "bill": bill})
                return await self.render(update, ctx, screens.transfer_instructions(m, accounts[n], total, lang, bill))
        if method == "card" and self.cfg.payment_provider_token:
            prices = [LabeledPrice(f"{n_} × {n}"[:32], t) for _, n, n_, t in m.cart_lines(s.cart)]
            if s.fulfillment == "delivery" and q["fee"]:
                prices.append(LabeledPrice("Delivery", q["fee"]))
            for x in q.get("pack") or []:
                prices.append(LabeledPrice(f"{x['qty']} × {tr(lang, 'pack_' + x['kind'])}"[:32], x["total"]))
            if q["discount"]:
                prices.append(LabeledPrice("Discount", -q["discount"]))
            items = ", ".join(f"{n_}× {n}" for _, n, n_, _ in m.cart_lines(s.cart))
            try:
                await tg_retry(ctx.bot.send_invoice,
                               chat_id=s.chat_id,
                               title=f"{m.restaurant.name} order"[:32],
                               description=items[:255],
                               payload=f"{s.user_id}:{total}:{int(time.time())}",
                               provider_token=self.cfg.payment_provider_token,
                               currency=self.cfg.currency_code,
                               prices=prices)
            except TelegramError as e:
                log.warning("could not send the card invoice: %s", e)
                await self.send(ctx, s.chat_id, tr(lang, "oops"))
            return
        if method == "card" and self.cfg.demo_payments:
            return await self.render(update, ctx, screens.demo_pay(m, total))
        if method == "demo" and self.cfg.demo_payments and not self.cfg.payment_provider_token:
            return await self.finalize(update, ctx, s, payment="card_demo", paid=True)
        await self.advance(update, ctx, s)

    async def on_precheckout(self, update: Update, ctx: Ctx) -> None:
        q = update.pre_checkout_query
        s = self.store.get_session(q.from_user.id, q.from_user.id)
        lang = s.lang or lang_of(q.from_user.language_code)
        problem = None
        try:
            user_id, total, _ = q.invoice_payload.split(":")
            ok = (int(user_id) == s.user_id and s.stage == "payment"
                  and int(total) == self.session_quote(s)["total"]
                  and q.total_amount == int(total))
        except ValueError:
            ok = False
        if ok:  # last chance to say no before the money is taken
            problem = self.order_problem(s, lang)
        if ok and not problem:
            await q.answer(ok=True)
        else:
            await q.answer(ok=False, error_message=_plain(problem or tr(lang, "invoice_changed"))[:200])

    async def on_successful_payment(self, update: Update, ctx: Ctx) -> None:
        s = self.session(update)
        if s.stage != "payment" or not s.cart:
            pay = update.effective_message.successful_payment
            log.error("card payment from user %s with no pending order (charge %s, %s %s)", s.user_id,
                      pay.telegram_payment_charge_id, pay.total_amount, pay.currency)
            await self.send(ctx, s.chat_id, tr(s.lang, "payment_no_order"))
            alert = (f"⚠️ Card payment of {self.menu.money(pay.total_amount)} received from "
                     f'<a href="tg://user?id={s.user_id}">{escape(s.name or "a customer")}</a> but no pending order '
                     f"was found. Please check manually (charge {escape(pay.telegram_payment_charge_id)}).")
            if not await self.notify_support(ctx, alert):  # no team chat (or it failed): tell the managers
                await self._safely("payment alert", self.dm(ctx, self.ids_with_role(*MANAGERS), alert))
            return
        pay = update.effective_message.successful_payment
        try:
            expected = self.session_quote(s)["total"]
        except Exception:   # noqa: BLE001 - the order still goes through: the money is taken
            expected = None
        currency = self.cfg.currency_code or pay.currency
        await self.finalize(update, ctx, s, payment="card", paid=True)
        # checked before payment too (pre-checkout); the cart could still change in the seconds between
        if expected is not None and (pay.total_amount != expected or pay.currency != currency):
            log.error("card payment from user %s: paid %s %s, order total %s %s", s.user_id, pay.total_amount,
                      pay.currency, expected, currency)
            alert = (f"⚠️ Check this card payment: {escape(s.name or 'a customer')} paid "
                     f"{pay.total_amount / 100:.2f} {escape(pay.currency)} but the order came to "
                     f"{self.menu.money(expected)}. Charge {escape(pay.telegram_payment_charge_id)}.")
            if not await self.notify_support(ctx, alert):
                await self._safely("payment alert", self.dm(ctx, self.ids_with_role(*MANAGERS), alert))

    async def on_receipt(self, update: Update, ctx: Ctx, s: Session) -> None:
        """A screenshot sent while we wait for a telebirr / bank transfer receipt."""
        msg = update.effective_message
        if not self.menu.cart_lines(s.cart):
            return await self.advance(update, ctx, s)
        pending = self._json_setting(f"pending:{s.user_id}", {})
        at = pending.get("at")
        if not isinstance(at, (int, float)) or time.time() - at > RECEIPT_HOURS * 3600:
            self._set_pending(s.user_id, None)
            return await self._refuse_receipt(update, ctx, s, tr(s.lang, "receipt_expired"), msg)
        await self.finalize(update, ctx, s, payment=f"transfer:{s.pay_method}", paid=False, receipt=msg)

    async def _refuse_receipt(self, update: Update | None, ctx: Ctx, s: Session, reason: str,
                              receipt: Message | AppReceipt) -> None:
        """A receipt we can't turn into an order: the customer may already have paid, so the team gets it.
        From the app, the app shows the customer why; from the chat, the chat does."""
        lang = s.lang or "en"
        r = self.menu.restaurant
        s.stage = "idle"
        self.store.save_session(s)
        if not isinstance(receipt, AppReceipt):
            await self.send(ctx, s.chat_id, tr(lang, "receipt_refused", reason=reason, phone=escape(r.phone)))
            await self.render(_without_query(update), ctx, screens.cart(self.menu, s.cart, s.notes))
        note = (f'⚠️ <a href="tg://user?id={s.user_id}">{escape(s.name or "A customer")}</a> sent a payment receipt, '
                f"but the order could not be placed:\n{reason}\nPlease check it and refund if they paid."
                + (f" 📞 {escape(s.phone)}" if s.phone else ""))
        targets = [self.cfg.support_chat_id] if self.cfg.support_chat_id else self.ids_with_role(*MANAGERS)
        for chat in targets:
            if await self.send(ctx, chat, note):
                try:
                    if isinstance(receipt, AppReceipt):
                        send = ctx.bot.send_document if receipt.kind == "pdf" else ctx.bot.send_photo
                        await tg_retry(send, chat, receipt.data)
                    else:
                        await tg_retry(ctx.bot.copy_message, chat, receipt.chat_id, receipt.message_id)
                except TelegramError as e:
                    log.warning("could not copy the receipt to %s: %s", chat, e)

    async def finalize(self, update: Update | None, ctx: Ctx, s: Session, payment: str, paid: bool,
                       receipt: Message | AppReceipt | None = None) -> Order | str | None:
        """Place the order. Gives the order, or the reason (HTML) a receipt was refused, or None."""
        lang = s.lang or "en"
        m = self.menu
        q, scheduled_for, warning = self.session_quote(s), None, ""
        if payment.startswith("transfer"):  # a promo code or a later time chosen in the app, and the total shown
            extra = self._json_setting(f"pending:{s.user_id}", {})
            code = extra.get("promo") if extra.get("promo") != "LOYALTY" else ""
            q = self.quote(s.cart, s.fulfillment, pin_from_address(s.address), s.user_id, code or "")
            scheduled_for = extra.get("scheduled_for") if isinstance(extra.get("scheduled_for"), (int, float)) else None
            if scheduled_for and scheduled_for < time.time() + 10 * 60:
                scheduled_for = None   # the receipt came late: the time has passed, so it's an order for now (if open)
            shown = extra.get("total")
            if isinstance(shown, int) and shown != q["total"]:
                warning = (f"⚠️ The customer was asked to pay <b>{m.money(shown)}</b>, but the order total is now "
                           f"<b>{m.money(q['total'])}</b>. Check the amount on the receipt.")
        problem = self.order_problem(s, lang, q, scheduled_for)
        if problem is None and payment.startswith("transfer"):
            try:  # e.g. the open-order limit, reached while they were paying
                _with_lang(self.order_guard, s, "transfer", lang=lang)
            except ValueError as e:
                problem = escape(str(e))
        if problem:
            if payment == "card" and paid:  # the money is already taken: place it, the team decides
                warning = (warning + "\n" if warning else "") + f"⚠️ Paid by card, but: {problem}"
            elif receipt is not None:
                await self._refuse_receipt(update, ctx, s, problem, receipt)
                return problem
            else:
                await self.advance(update, ctx, s)
                return None
        if payment.startswith("transfer"):
            self._set_pending(s.user_id, None)
        order = await self.create_order_from(s, payment, paid, q, scheduled_for)
        if isinstance(receipt, AppReceipt):
            try:
                note = await asyncio.to_thread(self._keep_receipt, order.id, receipt)
                order = self.store.update_order(order.id, receipt_file=db.APP_RECEIPT, receipt_check=note)
                self.receipt_replaced(order.id)
            except Exception:  # the order stands; the team is told to ask for the receipt
                log.exception("could not save the receipt of %s", order.code)
                warning = (warning + "\n" if warning else "") + "⚠️ The receipt could not be saved: ask the customer for it."
        elif receipt is not None:
            file_id = (receipt.photo[-1].file_id if receipt.photo else
                       receipt.document.file_id if receipt.document else "")
            if file_id:
                order = self.store.update_order(order.id, receipt_file=file_id)
                self.receipt_replaced(order.id)
        s.reset_order()
        self.store.save_session(s)
        # the order is saved: from here on, one failing message must not stop the next
        confirm = screens.confirmed(m, order, lang)
        await self.later(("chat", order.id), ("order confirmation", self.send(ctx, s.chat_id, confirm) if update is None
                                               else self.render(update, ctx, confirm)))
        await self.later(("group", order.id), ("kitchen ticket", self.post_to_kitchen(ctx, order, receipt, warning)))
        return order

    def awaiting_receipt(self, user_id: int) -> dict | None:
        """The transfer a customer was asked to make and hasn't sent the receipt for yet (for the Mini App)."""
        s = self.store.get_session(user_id, user_id)
        pending = self._json_setting(f"pending:{user_id}", {})
        at, total = pending.get("at"), pending.get("total")
        if (s.stage != "receipt" or not self.menu.cart_lines(s.cart) or not isinstance(at, (int, float))
                or time.time() - at > RECEIPT_HOURS * 3600 or not isinstance(total, int)):
            return None
        for n, a in enumerate(self.menu.restaurant.active_transfer_accounts):
            if a["name"] == s.pay_method:
                bill = pending.get("bill")
                return {"total": total, "bill": bill if isinstance(bill, dict) else None,
                        "account": {"index": n, "name": a["name"], "account": a["account"],
                                    "holder": a.get("holder", ""), "kind": R.account_kind(a["name"])}}
        return None

    def _keep_receipt(self, order_id: int, receipt: AppReceipt) -> str:
        """Save an app receipt; return the note the cashier sees: the check's verdict, and the order that
        already sent the same screenshot, if one did (a hint for the cashier, never a refusal: the same
        payment can honestly come back after a rejected order)."""
        note, fp = receipt.check, ""
        if receipt.kind == "photo":
            fp = receipt.fp or receipt_check.fingerprint(receipt.data)
            with self._album_lock:
                if self._album is None:   # once per start: later receipts are added as they come
                    self._album = receipt_check.Album(self.store.receipt_fingerprints())
                other = self._album.find(fp, order_id)
                # in the album at once, in the same step: two copies uploaded at the same moment still meet
                self._album.add(order_id, fp)
            if other is not None:
                note += f"|same:{other}"
        try:
            self.store.save_receipt(order_id, receipt.kind, receipt.data, fp)
        except Exception:
            if fp:
                with self._album_lock:
                    self._album.drop(order_id)
            raise
        return note

    async def receipt_from_app(self, user: dict, data: bytes, kind: str, check: str = "", fp: str = "") -> dict:
        """A transfer receipt uploaded in the Mini App. It is saved with the order in our database (nothing is
        posted in any chat) and the cashier checks it on the order board before accepting.
        `kind` is "photo" or "pdf". Raises ValueError with a message for the customer."""
        async with self._user_lock(user["id"]):
            s = self.store.get_session(user["id"], user["id"])
            lang = s.lang or lang_of(user.get("language_code"))
            if s.stage != "receipt" or not self.menu.cart_lines(s.cart):
                raise ValueError(tr(lang, "receipt_none"))
            ctx = self.ctx
            sent = AppReceipt(data, "pdf" if kind == "pdf" else "photo", check, fp)   # kept in our database, not a chat
            update = None
            pending = self._json_setting(f"pending:{s.user_id}", {})
            at = pending.get("at")
            if not isinstance(at, (int, float)) or time.time() - at > RECEIPT_HOURS * 3600:
                self._set_pending(s.user_id, None)
                reason = tr(lang, "receipt_expired")
                await self._refuse_receipt(update, ctx, s, reason, sent)
                raise ValueError(self._refused_text(lang, reason))
            got = await self.finalize(update, ctx, s, payment=f"transfer:{s.pay_method}", paid=False, receipt=sent)
            if isinstance(got, Order):
                return {**self._placed(got), "fulfillment": got.fulfillment}
            if isinstance(got, str):  # refused: they may have paid, and the team has the receipt
                raise ValueError(self._refused_text(lang, got))
            raise ValueError(tr(lang, "oops"))

    def _refused_text(self, lang: str, reason: str) -> str:
        return _plain(tr(lang, "receipt_refused", reason=reason, phone=escape(self.menu.restaurant.phone)))

    async def create_order_from(self, s: Session, payment: str, paid: bool, q: dict,
                                scheduled_for: float | None = None, order_key: str | None = None) -> Order:
        """Save the order with a snapshot of its lines (names, sizes, prices as the customer saw them)."""
        o = self.store.create_order(s, self.menu.restaurant.order_prefix, q["subtotal"], q["fee"], payment, paid,
                                    discount=q["discount"], promo=q["promo"], scheduled_for=scheduled_for,
                                    order_key=order_key, items=self.menu.snapshot(s.cart), pack=q.get("pack"))
        return self.pin_order(o)

    async def place_staff_order(self, actor: dict, data: dict) -> Order:
        """An order an operator took on the phone, or a waiter at a table. It goes to the cashier like any
        other, marked with who took it. Raises ValueError with a message for the team member."""
        from staff import OPERATOR, OWNER, TAKERS, WAITER
        m = self.menu
        data = data if isinstance(data, dict) else {}
        role = actor["role"]
        kind = data.get("kind") if role == OWNER else ("table" if role == WAITER else "phone")
        if kind not in ("phone", "table") or role not in (OWNER, OPERATOR, WAITER):
            raise ValueError("This isn't part of your job here.")
        source = TAKERS[WAITER] if kind == "table" else TAKERS[OPERATOR]
        raw_key = data.get("order_key")
        order_key = str(raw_key).strip()[:64] if isinstance(raw_key, (str, int)) and str(raw_key).strip() else None
        if order_key:   # sent again after a timeout: the same order
            old = self.store.order_by_key(0, order_key)
            if old and old.taken_by == actor["id"]:
                return old
            if old:   # someone else's key: never hand back their order
                raise ValueError("Please send the order again.")
        cart = self._app_cart(data.get("cart"), "en")
        if not self.shop_open or not self.accepting():
            raise ValueError("The shop is closed right now, so no orders can go in.")
        gone = self.unavailable_lines(cart)
        if gone:
            raise ValueError("Sold out: " + ", ".join(gone) + ". Take it off the order.")
        name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:60]
        phone = str(data.get("phone") or "").strip()[:30]
        notes = str(data.get("notes") or "").strip()[:300]
        address, pin, table = "", None, ""
        if kind == "table":
            fulfillment = db.DINEIN
            table = re.sub(r"\s+", " ", str(data.get("table") or "")).strip()[:12]
            if not table:
                raise ValueError("Which table? Enter the table number.")
            name = name or f"Table {table}"
            method = "cash"   # paid at the counter
        else:
            fulfillment = data.get("fulfillment")
            if fulfillment not in ("delivery", "pickup"):
                raise ValueError("Delivery or pickup?")
            if len(re.sub(r"\D", "", phone)) < 9:
                raise ValueError("Enter the caller's phone number, so the rider and cashier can call them.")
            if fulfillment == "delivery":
                address = str(data.get("address") or "").strip()[:300]
                pin = valid_point(data.get("lat"), data.get("lon"))
                if not address and not pin:
                    raise ValueError("Where should it go? Write the address (or pin it on the map).")
                if not address:   # a pin alone isn't enough: the cashier and the rider need the place in words
                    raise ValueError("Write the place as the caller tells it (area, landmarks), as well as the pin.")
                if pin:
                    address = (address or "Pinned on the map") + f" · 📍 https://maps.google.com/?q={pin[0]:.6f},{pin[1]:.6f}"
            name = name or "Phone customer"
            method = str(data.get("payment") or "cash")
            accounts = m.restaurant.active_transfer_accounts
            n = _to_int(method[3:], -1) if method.startswith("tr:") else -1
            if method == "cash":
                if not m.restaurant.cash:
                    raise ValueError("Cash isn't switched on: choose a transfer account.")
            elif not 0 <= n < len(accounts):
                raise ValueError("Choose how the customer pays.")
            else:
                method = f"transfer:{accounts[n]['name']}"
        q = self.quote(cart, fulfillment, pin, None, "", lang="en")
        if q["error"]:
            raise ValueError(q["error"])
        expect = data.get("expect_total")   # what the team member read out to the caller
        if expect not in (None, "") and _to_int(expect) != q["total"]:
            raise ValueError(f"The total is now {m.money(q['total'])}. Check it with the customer, then send it again.")
        s = Session(user_id=0, chat_id=0, name=name, cart=cart, notes=notes, fulfillment=fulfillment,
                    address=address, phone=phone)
        o = self.store.create_order(s, m.restaurant.order_prefix, q["subtotal"], q["fee"], method, False,
                                    discount=0, order_key=order_key, items=m.snapshot(cart), pack=q.get("pack"),
                                    source=source, taken_by=actor["id"], taken_by_name=actor.get("name") or "",
                                    table_no=table)
        o = self.pin_order(o)
        log.info("%s order %s taken by %s", source, o.code, actor["id"])
        await self.later(("group", o.id), ("kitchen ticket", self.post_to_kitchen(self.ctx, o)))
        return o

    async def attach_receipt(self, actor: dict, order_id: int, data: bytes, kind: str, check: str = "",
                             fp: str = "") -> Order:
        """The operator adds the payment screenshot a phone customer sent them."""
        o = self.store.get_order(order_id)
        if not o or o.source != "operator" or not o.payment.startswith("transfer"):
            raise ValueError("You can add a receipt only to a phone order paid by transfer.")
        if o.paid or o.status not in (db.NEW, db.ACCEPTED):
            raise ValueError(f"{o.code} doesn't need a receipt any more.")
        # like a customer's upload: spot a screenshot already used for another order; off the event loop
        note = await asyncio.to_thread(self._keep_receipt, o.id, AppReceipt(data, kind, check, fp))
        o = self.store.update_order(o.id, receipt_file=db.APP_RECEIPT, receipt_check=note or "")
        self.receipt_replaced(o.id)
        self._order_changed(None)
        who = ([u for u in self.operators() if u != actor["id"]] if self.with_operator(o)
               else self.ids_with_role("operator", "owner", "admin"))   # (the cashier only once it's theirs)
        await self.later(("group", o.id), ("receipt alert", self._quietly(self.dm(
            self.ctx, who,
            f"🧾 A receipt was added to <b>{o.code}</b> ({self.menu.money(o.total)}). Please check it.",
            self.staff_app_button("🧾 Check the receipt"), skip=actor["id"]), "receipt alert")))
        return o

    def _placed(self, o: Order) -> dict:
        """What the app shows once an order is in, with the bill as it was saved: dishes, boxes and foil,
        delivery, discount, total (the server's copy, so the screen always matches what is charged)."""
        lines = screens.lines_of(self.menu, o)
        bill = {"lines": [{"name": n, "qty": q, "total": t} for _, n, q, t in lines],
                "subtotal": o.subtotal, "pack": o.pack, "delivery": o.is_delivery, "fee": o.delivery_fee,
                "discount": o.discount, "promo": o.promo, "total": o.total}
        return {"ok": True, "next": "done", "code": o.code, "total": o.total, "drop_code": o.drop_code, "bill": bill}

    def _app_cart(self, raw, lang: str) -> dict[str, int]:
        m = self.menu
        too_many = tr(lang, "too_many", n=MAX_PER_DISH, phone=escape(m.restaurant.phone))
        if not isinstance(raw, dict):
            raise ValueError(tr(lang, "cart_empty"))
        if len(raw) > MAX_LINES:
            raise ValueError(too_many)
        cart: dict[str, int] = {}
        for key, qty in raw.items():
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                continue
            if qty > MAX_PER_DISH:
                raise ValueError(too_many)
            if m.is_valid_key(str(key)):
                cart[str(key)] = qty
        if not m.cart_lines(cart):
            raise ValueError(tr(lang, "cart_empty"))
        return cart

    async def place_app_order(self, user: dict, data: dict) -> dict:
        """An order from the Mini App. Raises ValueError with a message for the customer, in their language.
        One at a time per customer, so a double tap can't slip two orders past the checks."""
        lock = self._user_lock(user["id"])
        overlapped = lock.locked()  # sent while their previous order was still being placed: a double tap
        async with lock:
            return await self._place_app_order(user, data if isinstance(data, dict) else {}, overlapped)

    async def _place_app_order(self, user: dict, data: dict, overlapped: bool = False) -> dict:
        m = self.menu
        s = self.store.get_session(user["id"], user["id"], " ".join(
            x for x in (user.get("first_name", ""), user.get("last_name", "")) if x))
        lang = s.lang or lang_of(user.get("language_code"))
        raw_key = data.get("order_key")
        order_key = str(raw_key).strip()[:64] if isinstance(raw_key, (str, int)) and str(raw_key).strip() else None
        if order_key:  # the app sent this order before (a retry after a timeout): same answer, no second order
            old = self.store.order_by_key(s.user_id, order_key)
            if old:
                return self._placed(old)
        cart = self._app_cart(data.get("cart"), lang)
        scheduled_for = _with_lang(self.check_schedule, data.get("scheduled_for"), lang=lang)
        if not self.shop_open or (scheduled_for is None and not self.accepting()):
            raise ValueError(self.closed_msg(lang) + (tr(lang, "order_later") if self.shop_open and
                                                      self.rules["schedule"]["enabled"] else ""))
        gone = self.unavailable_lines(cart)
        if gone:
            raise ValueError(tr(lang, "sold_out_app", items=", ".join(gone)))
        fulfillment = data.get("fulfillment")
        if fulfillment not in ("delivery", "pickup"):
            raise ValueError(tr(lang, "choose_fulfillment"))
        address = str(data.get("address") or "").strip()[:300]
        phone = str(data.get("phone") or "").strip()[:30]
        pin = valid_point(data.get("lat"), data.get("lon")) if fulfillment == "delivery" else None
        if fulfillment == "delivery" and not address and not pin:
            raise ValueError(tr(lang, "need_address"))
        if fulfillment == "delivery" and not pin and self.pin_required:
            raise ValueError(tr(lang, "need_pin"))
        if pin:  # kept in the address like a location shared in the chat, so every payment path keeps it
            address = (address or "Pinned on the map") + f" · 📍 https://maps.google.com/?q={pin[0]:.6f},{pin[1]:.6f}"
        if fulfillment == "delivery" and len(re.sub(r"\D", "", phone)) < 9:
            raise ValueError(tr(lang, "need_rider_phone"))
        method = str(data.get("payment") or "")

        if s.human_mode:
            await self._safely("ending the team chat", self.end_human(self.ctx, s, by_staff=False))
            s = self.store.get_session(user["id"], user["id"])
        q = _with_lang(self.quote, cart, fulfillment, pin, s.user_id, str(data.get("promo") or ""), lang=lang)
        _with_lang(self.check_quote, q, lang=lang)
        expect = data.get("expect_total")
        if expect not in (None, ""):
            expected = _to_int(expect)
            if expected is None:
                raise ValueError(tr(lang, "check_order"))
            if expected != q["total"]:
                raise ValueError(tr(lang, "price_changed", total=m.money(q["total"])))
        notes = str(data.get("notes") or "").strip()[:300]
        if method == "cash" and not order_key and overlapped:  # a double tap from an app without order keys
            last = self.store.latest_order(s.user_id)
            if (last and last.status == db.NEW and time.time() - last.created_at < 30 and last.cart == cart
                    and last.fulfillment == fulfillment and last.payment == "cash" and last.total == q["total"]
                    and last.notes == notes):
                return self._placed(last)
        _with_lang(self.order_guard, s, method if method == "cash" else "online", lang=lang)
        s.cart, s.fulfillment, s.upsell_done = cart, fulfillment, True
        s.notes = notes
        s.address = address if fulfillment == "delivery" else ""
        if phone:
            self._set_phone(s, phone)
        total = q["total"]
        ctx = self.ctx

        if method == "cash" and self.customer_cash:
            self._set_pending(s.user_id, None)
            order = await self.create_order_from(s, "cash", False, q, scheduled_for, order_key)
            s.reset_order()
            self.store.save_session(s)
            # saved: the app must get its answer even if Telegram is having a bad moment
            await self.later(("chat", order.id), ("order confirmation", self.send(ctx, s.chat_id, screens.confirmed(m, order, lang))))
            await self.later(("group", order.id), ("kitchen ticket", self.post_to_kitchen(ctx, order)))
            return self._placed(order)
        if method == "chapa" and self.chapa:
            self._set_pending(s.user_id, None)
            self.store.save_session(s)
            from chapa import ChapaError
            try:
                return await self.start_chapa(s, q, scheduled_for)
            except ChapaError as e:
                log.warning("Chapa checkout failed: %s", e)
                raise ValueError(tr(lang, "chapa_failed"))
        accounts = m.restaurant.active_transfer_accounts
        n = _to_int(method[3:], -1) if method.startswith("tr:") else -1
        if 0 <= n < len(accounts):
            # the chat that takes the receipt can't carry these; keep them for when it arrives
            self._set_pending(s.user_id, {"scheduled_for": scheduled_for, "promo": q["promo"], "at": time.time(),
                                          "total": total, "bill": self.bill_of(s, q)})
            account = accounts[n]
            s.stage, s.pay_method = "receipt", account["name"]
            self.store.save_session(s)   # the app shows where to pay and takes the receipt: nothing in the chat
            return {"ok": True, "next": "receipt", "total": total, "account": account, "bill": self.bill_of(s, q)}
        if method == "card" and self.cfg.payment_provider_token:
            if scheduled_for or (q["discount"] and q["promo"] != "LOYALTY"):
                raise ValueError(tr(lang, "card_no_promo"))
            self._set_pending(s.user_id, None)
            s.stage = "payment"
            self.store.save_session(s)
            prices = [LabeledPrice(f"{n_} × {n}"[:32], t) for _, n, n_, t in m.cart_lines(cart)]
            if q["fee"]:
                prices.append(LabeledPrice("Delivery", q["fee"]))
            for x in q.get("pack") or []:
                prices.append(LabeledPrice(f"{x['qty']} × {tr(lang, 'pack_' + x['kind'])}"[:32], x["total"]))
            if q["discount"]:  # the loyalty reward
                prices.append(LabeledPrice("Discount", -q["discount"]))
            try:
                link = await tg_retry(
                    ctx.bot.create_invoice_link,
                    title=f"{m.restaurant.name} order"[:32],
                    description=", ".join(f"{n_}× {n}" for _, n, n_, _ in m.cart_lines(cart))[:255],
                    payload=f"{s.user_id}:{total}:{int(time.time())}",
                    provider_token=self.cfg.payment_provider_token,
                    currency=self.cfg.currency_code, prices=prices)
            except TelegramError as e:
                log.warning("could not create the card invoice: %s", e)
                raise ValueError(tr(lang, "oops"))
            return {"ok": True, "next": "invoice", "invoice_url": link, "total": total}
        raise ValueError(tr(lang, "choose_payment"))

    def pin_order(self, order: Order) -> Order:
        """Save the customer's map spot on a delivery order, if they shared one."""
        pin = pin_from_address(order.address) if order.is_delivery else None
        return self.store.update_order(order.id, lat=pin[0], lon=pin[1]) if pin else order

    @property
    def ctx(self) -> Ctx:
        """A handler context for work that doesn't start from a Telegram update (the Mini App)."""
        return CallbackContext(self.app)

    # =========================================================================
    # customer: free text (the AI waiter)
    # =========================================================================
    async def on_text(self, update: Update, ctx: Ctx) -> None:
        """Runs beside other updates (the AI can take seconds), but one at a time per customer."""
        async with self._user_lock(update.effective_user.id):
            await self._on_text(update, ctx)

    async def _on_text(self, update: Update, ctx: Ctx) -> None:
        if await self.on_application_message(update, ctx):
            return
        s = self.session(update)
        msg = update.effective_message
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        text = (msg.text or "").strip()
        if not text:
            return
        if s.stage == "receipt":
            return await self.send(ctx, s.chat_id, tr(s.lang, "send_receipt"))
        try:
            await ctx.bot.send_chat_action(s.chat_id, ChatAction.TYPING)
        except TelegramError:
            pass
        self._sync_waiter()
        # past the limits the AI rests and the simple word-matching waiter answers (no cost)
        use_ai = self.chat_limits.allow(s.user_id, "ai") and self.chat_limits.allow(s.user_id, "ai_day")
        it = await self.waiter.interpret(text, s.stage, dict(s.cart), s.notes, use_ai=use_ai)
        log.debug("user %s stage=%s text of %d chars -> %s via %s", s.user_id, s.stage, len(text), it.action,
                  it.source)
        # the app, a payment or a team member may have changed the session while the AI was thinking
        s = self.session(update)
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        await self.apply(update, ctx, s, it, text)

    async def apply(self, update: Update, ctx: Ctx, s: Session, it: Interpretation, text: str) -> None:
        m = self.menu
        if it.action == "talk_to_human":
            return await self.start_human(update, ctx, s)

        stage = s.stage
        changed_items = False
        for ln in it.remove_items:
            key = m.line_key(ln.item_id, ln.variant_id or None)
            if key in s.cart:
                s.cart[key] -= ln.qty
                if s.cart[key] <= 0:
                    del s.cart[key]
                changed_items = True
        added_names = []
        for ln in it.add_items:
            key = m.line_key(ln.item_id, ln.variant_id or None)
            s.cart[key] = min(screens.MAX_QTY, s.cart.get(key, 0) + ln.qty)
            added_names.append(m.resolve(key)[0])
            changed_items = True
        if it.notes:
            s.notes = it.notes
        if stage == "upsell" and (it.upsell != "none" or it.add_items):  # naming a drink = yes
            if it.upsell == "accept" and not it.add_items:
                offers = m.upsell_offers()
                if offers:  # a plain "yes": add our first suggestion
                    s.cart[offers[0].id] = s.cart.get(offers[0].id, 0) + 1
                    added_names.append(offers[0].name)
            s.upsell_done = True
            changed_items = False  # stay in checkout
        if it.fulfillment != "none":
            s.fulfillment = it.fulfillment
        if it.address:
            s.address = it.address
        elif stage == "address" and not changed_items and it.action == "none" and len(text) >= 5:
            s.address = text  # they answered the address question
        if it.phone and len(re.sub(r"\D", "", it.phone)) >= 9:   # a real number, like the app asks for
            self._set_phone(s, it.phone)
        self.store.save_session(s)

        reply = it.reply
        if not reply and stage == "upsell" and added_names:
            reply = "Done ✅ " + ", ".join(added_names) + " added."
        if reply:
            await self.send(ctx, s.chat_id, escape(reply),
                            ReplyKeyboardRemove() if stage == "phone" and s.phone else None)
        elif stage == "phone" and s.phone:
            await self.send(ctx, s.chat_id, tr(s.lang, "phone_saved", phone=escape(s.phone)), ReplyKeyboardRemove())

        if it.action == "track_order":
            return await self.cmd_track(update, ctx)
        if it.action == "show_menu":
            s.stage = "idle"
            self.store.save_session(s)
            return await self.cmd_menu(update, ctx)
        if it.action == "place_order" or (stage != "idle" and not changed_items):
            return await self.advance(update, ctx, s)
        if changed_items or it.action == "show_cart" or (it.notes and s.cart):
            s.stage = "idle"
            self.store.save_session(s)
            return await self.cmd_cart(update, ctx)
        if it.action == "greeting":
            return await self.cmd_start(update, ctx)
        if not reply:
            await self.send(ctx, s.chat_id, tr(s.lang, "not_understood"))
            return await self.cmd_start(update, ctx)
        # Otherwise the AI answered a question; the reply above is enough.

    async def on_location(self, update: Update, ctx: Ctx) -> None:
        if await self.on_rider_location(update, ctx):
            return
        if update.edited_message:  # a customer's live location moving: the first one is enough
            return
        s = self.session(update)
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        loc = update.effective_message.location
        if s.stage in ("address", "fulfillment", "payment", "phone") or s.fulfillment == "delivery":
            spot = f"📍 https://maps.google.com/?q={loc.latitude:.6f},{loc.longitude:.6f}"
            typed = s.address if s.stage == "address" and s.address and not pin_from_address(s.address) else ""
            s.address = f"{typed} · {spot}" if typed else spot  # keep the landmarks they typed for the rider
            s.fulfillment = "delivery"
            self.store.save_session(s)
            return await self.advance(update, ctx, s)
        await self.send(ctx, s.chat_id, tr(s.lang, "location_later"))

    async def on_other_message(self, update: Update, ctx: Ctx) -> None:
        if await self.on_application_message(update, ctx):
            return
        s = self.session(update)
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        msg = update.effective_message
        is_image = bool(msg.photo) or bool(msg.document and (msg.document.mime_type or "").startswith(("image/",
                                                                                                         "application/pdf")))
        if s.stage == "receipt" and is_image:
            return await self.on_receipt(update, ctx, s)
        await self.send(ctx, s.chat_id, tr(s.lang, "only_text"))

    # =========================================================================
    # kitchen
    # =========================================================================
    async def post_to_kitchen(self, ctx: Ctx, o: Order, receipt: Message | None = None, warning: str = "") -> None:
        """A new order: to the admins in private (staff.py) and to the staff group as a log. Each step on its
        own, so one failing doesn't keep the order from the others. `warning`: a note for the team (HTML)."""
        o = self.store.get_order(o.id) or o   # sent a moment later: show it as it is now
        await self._safely("new-order DMs", self.notify_new_order(ctx, o))
        if warning:
            await self._safely("order warning", self.dm(ctx, self.ids_with_role(*MANAGERS), f"<b>{o.code}</b>: {warning}"))
        if not self.cfg.kitchen_chat_id:
            if not self.ids_with_role("owner", "admin"):
                log.warning("No staff group and no admins yet; order %s reached nobody", o.code)
            return
        text, kb, _ = screens.kitchen_card(self.menu, o)
        if warning:
            text += f"\n\n{warning}"
        sent = await self.send(ctx, self.cfg.kitchen_chat_id, text, kb)
        if sent:
            try:
                self.store.update_order(o.id, kitchen_msg_id=sent.message_id)
            except Exception:
                log.exception("could not save the staff group card id of %s", o.code)
            if receipt is not None and not isinstance(receipt, AppReceipt):   # an app receipt stays in the app
                try:
                    await tg_retry(ctx.bot.copy_message, self.cfg.kitchen_chat_id, receipt.chat_id,
                                   receipt.message_id, reply_to_message_id=sent.message_id,
                                   caption=f"🧾 Payment receipt for {o.code}")
                except TelegramError as e:
                    log.warning("could not copy receipt: %s", e)
        elif not self.ids_with_role("owner", "admin"):
            await self.send(ctx, o.chat_id, tr(self.lang_for(o.user_id), "kitchen_unreachable",
                                               phone=escape(self.menu.restaurant.phone)))

    async def refresh_kitchen_card(self, message: Message, o: Order) -> None:
        text, kb, _ = screens.kitchen_card(self.menu, o)
        try:
            await message.edit_text(text, reply_markup=kb)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                log.warning("could not update kitchen card: %s", e)

    async def tell_payment_checked(self, ctx: Ctx, o: Order) -> None:
        """The operator (or cashier) confirmed a transfer: the customer hears it before the order is accepted."""
        if not o.has_chat:
            return
        lang = self.lang_for(o.user_id)
        track = InlineKeyboardMarkup([[InlineKeyboardButton(tr(lang, "track"), callback_data="track")]])
        if await self.send(ctx, o.chat_id, tr(lang, "pay_checked", code=o.code), track):
            self._mark(o, "paytold")

    async def tell_rider_coming(self, ctx: Ctx, o: Order) -> None:
        """A rider picked up the customer's delivery (it went out before anyone had it): who, and their number."""
        lang = self.lang_for(o.user_id)
        rider = self.store.staff_member(o.rider_id) if o.rider_id else None
        who = escape((rider or {}).get("name") or o.rider_name or tr(lang, "your_rider"))
        call = f"\n📞 {escape(rider['phone'])}" if rider and rider.get("phone") else ""
        track = InlineKeyboardMarkup([[InlineKeyboardButton(tr(lang, "track"), callback_data="track")]])
        await self.send(ctx, o.chat_id, tr(lang, "rider_took", who=who, code=o.code, call=call), track)

    async def notify_customer(self, ctx: Ctx, o: Order) -> None:
        if not o.has_chat:
            return
        lang = self.lang_for(o.user_id)
        track = InlineKeyboardMarkup([[InlineKeyboardButton(tr(lang, "track"), callback_data="track")]])
        r = self.menu.restaurant
        paid_before = o.paid or o.payment in ("card", "chapa")   # an unchecked transfer may never have arrived
        if o.status == db.ACCEPTED:
            # (not again if the operator's check already told them)
            told = "paytold" in (self.store.get_order(o.id) or o).alarms.split(",")   # (read now: sent just before)
            paid = tr(lang, "paid_ok") if o.payment.startswith("transfer") and not told else ""
            if o.scheduled_for and o.scheduled_for - time.time() > (o.eta_min or 0) * 60 + 15 * 60:
                text = tr(lang, "accepted_later", paid=paid, code=o.code, when=screens.when(o.scheduled_for))
            else:
                text = tr(lang, "accepted", paid=paid, code=o.code, eta=o.eta_min)
            await self.send(ctx, o.chat_id, text, track)
        elif o.status == db.READY:
            if o.is_delivery:
                await self.send(ctx, o.chat_id, tr(lang, "ready_delivery"), track)
            else:
                await self.send(ctx, o.chat_id, tr(lang, "ready_pickup", code=o.code,
                                                   place=f"{escape(r.name)}, {escape(r.address)}"), track)
        elif o.status == db.OUT_FOR_DELIVERY:
            rider = self.store.staff_member(o.rider_id) if o.rider_id else None
            who = f" <b>{escape(rider['name'])}</b>" if rider and rider.get("name") else ""
            call = f"\n📞 {escape(rider['phone'])}" if rider and rider.get("phone") else ""
            code = tr(lang, "code", code=o.drop_code) if o.drop_code else ""
            await self.send(ctx, o.chat_id, tr(lang, "out", who=who, call=call) + code, track)
        elif o.status == db.DELIVERED:
            await self.send(ctx, o.chat_id, tr(lang, "delivered" if o.is_delivery else "picked_up"))
            self.schedule_rating(ctx, o)
        elif o.status == db.CANCELLED:
            await self.send(ctx, o.chat_id, tr(lang, "cancelled", code=o.code,
                                               refund=tr(lang, "refund") if paid_before else ""))
        elif o.status == db.REJECTED:
            extra = tr(lang, "refund") if paid_before else ""
            why = reject_reason_text(o.reject_reason, lang)
            await self.send(ctx, o.chat_id, tr(lang, "rejected", code=o.code, refund=extra, phone=escape(r.phone))
                            + (tr(lang, "reject_reason", reason=escape(why)) if why else ""))
            await self.notify_support(ctx, f"❌ Order {o.code} was rejected"
                                           f"{' — payment was sent, please refund' if extra else ''}. "
                                           f"Customer: {escape(o.customer_name)} {escape(o.phone)}")

    def schedule_rating(self, ctx: Ctx, o: Order) -> None:
        if ctx.job_queue is None:
            log.warning("job queue unavailable; rating request not scheduled")
            return
        wait = self.rating_wait(o)
        ctx.job_queue.run_once(self.send_rating_request, when=wait, data={"order_id": o.id}, name=f"rating-{o.id}")
        log.info("asking how %s was in %d min", o.code, round(wait / 60))

    def rating_wait(self, o: Order) -> float:
        """Seconds until "how was it?": REVIEW_DELAY_SECONDS after the hand-over when it is set, else a
        guess at when they've finished eating (see ops.ask_rating_at)."""
        if self.cfg.review_delay_seconds >= 0:
            due = (o.done_at or time.time()) + self.cfg.review_delay_seconds
        else:
            due = ask_rating_at(self.menu, o, self.cfg.tz_offset_hours)
        return max(0.0, due - time.time())

    async def send_rating_request(self, ctx: Ctx) -> None:
        o = self.store.get_order(ctx.job.data["order_id"])
        if o and o.rating is None:
            self.store.update_order(o.id, rating_asked=1)
            lines = order_lines(self.menu, o, self.source.menu)
            top = max(lines, key=lambda line: line[3], default=None)   # the dish they paid most for
            dish = top[1] if top else ""
            text, kb, _ = screens.rating_request(self.menu, o, self.lang_for(o.user_id), self.cfg.webapp_url, dish)
            await self.send(ctx, o.chat_id, text, kb)

    async def resume_ratings(self, ctx: Ctx) -> None:
        """After a restart (deploy, server sleep), re-plan rating requests that never went out."""
        for o in self.store.ratings_to_send(since=time.time() - 24 * 3600):
            ctx.job_queue.run_once(self.send_rating_request, when=max(5, self.rating_wait(o)),
                                   data={"order_id": o.id}, name=f"rating-{o.id}")

    async def on_rating(self, update: Update, ctx: Ctx, s: Session, data: str) -> None:
        parts = data.split(":")
        order_id, stars = (_to_int(parts[1]), _to_int(parts[2])) if len(parts) == 3 else (None, None)
        if order_id is None or stars is None:
            return
        o = self.store.get_order(order_id)
        stars = max(1, min(5, stars))
        if o is None or o.user_id != s.user_id or o.status != db.DELIVERED:
            return
        if o.rating:
            return await self.render(update, ctx, screens.rating_thanks(self.menu, o.rating, s.lang))
        o = self.store.update_order(o.id, rating=stars)
        await self.render(update, ctx, screens.rating_thanks(self.menu, stars, s.lang))
        await self.ask_rider_rating(ctx, o)
        flag = " ⚠️ please follow up" if stars <= 3 else ""
        await self.notify_support(ctx, f"{'⭐' * stars} {escape(o.customer_name)} rated order {o.code}{flag}",
                                  user_chat_id=o.chat_id if stars <= 3 else None)

    async def cmd_orders(self, update: Update, ctx: Ctx) -> None:
        """Kitchen chat: re-post cards for all open orders."""
        if update.effective_chat.id != self.cfg.kitchen_chat_id:
            return
        orders = self.store.active_orders()
        if not orders:
            return await update.effective_message.reply_text("No open orders 🎉")
        for o in orders:
            text, kb, _ = screens.kitchen_card(self.menu, o)
            sent = await self.send(ctx, update.effective_chat.id, text, kb)
            if sent:
                self.store.update_order(o.id, kitchen_msg_id=sent.message_id)

    async def cmd_syncmenu(self, update: Update, ctx: Ctx) -> None:
        """Staff chat: pull the menu from the website right now."""
        if update.effective_chat.id not in (self.cfg.kitchen_chat_id, self.cfg.support_chat_id):
            return
        changed = await self.source.refresh()
        self._sync_waiter()
        await update.effective_message.reply_text(
            f"{'✅ Menu updated' if changed else 'Menu is up to date'}: {len(self.menu.categories)} categories, "
            f"{len(self.menu.items)} dishes.")

    # =========================================================================
    # human hand-off
    # =========================================================================
    async def notify_support(self, ctx: Ctx, text: str, kb: InlineKeyboardMarkup | None = None,
                             user_chat_id: int | None = None) -> Message | None:
        if not self.cfg.support_chat_id:
            return None
        sent = await self.send(ctx, self.cfg.support_chat_id, text, kb)
        if sent and user_chat_id:
            self.store.link_support_message(sent.message_id, user_chat_id)
        return sent

    async def start_human(self, update: Update, ctx: Ctx, s: Session) -> None:
        if not self.cfg.support_chat_id:
            phones = " · ".join(escape(p) for p in self.menu.restaurant.phones)
            return await self.render(update, ctx, Screen(f"Our team is happy to help! Call us: {phones} 📞",
                                                         self.welcome()[1]))
        already = s.human_mode
        s.human_mode = True
        self.store.save_session(s)
        await self.render(update, ctx, screens.human_started(self.menu))
        # one "wants to talk" note per chat (and at most one per 10 minutes): /team over and over can't
        # bury the kitchen's order tickets, which go to the same group
        if already or not self.chat_limits.allow(s.user_id, "support_ping"):
            return
        u = update.effective_user
        who = f'<a href="tg://user?id={u.id}">{escape(u.full_name)}</a>' + (f" (@{u.username})" if u.username else "")
        context = ""
        if s.cart:
            context += f"\n🛒 Cart: {escape(', '.join(f'{q}× {n}' for _, n, q, _ in self.menu.cart_lines(s.cart)))}"
        last = self.store.latest_order(s.user_id)
        if last:
            context += f"\n📦 Last order: {last.code} ({last.status.replace('_', ' ')})"
        if s.phone:
            context += f"\n📞 {escape(s.phone)}"
        end = InlineKeyboardMarkup([[InlineKeyboardButton("✅ End chat, back to bot",
                                                          callback_data=f"s:end:{s.chat_id}")]])
        await self.notify_support(ctx, f"💬 {who} wants to talk to the team.{context}\n\n"
                                       "<i>Reply to this message (or any of theirs) to answer.</i>",
                                  end, user_chat_id=s.chat_id)

    async def relay_to_staff(self, update: Update, ctx: Ctx, s: Session) -> None:
        msg = update.effective_message
        if not self.cfg.support_chat_id:
            return
        if not self.chat_limits.allow(s.user_id, "support"):   # a flood would delay the kitchen's tickets
            if self.chat_limits.allow(s.user_id, "support_warn"):
                await self.send(ctx, s.chat_id, t(s.lang, "slow_down"))
            return
        if msg.text:
            await self.notify_support(ctx, f"💬 <b>{escape(s.name)}</b>: {escape(msg.text)}", user_chat_id=s.chat_id)
        else:
            await self.notify_support(ctx, f"💬 <b>{escape(s.name)}</b> sent:", user_chat_id=s.chat_id)
            try:
                copied = await tg_retry(ctx.bot.copy_message, self.cfg.support_chat_id, msg.chat_id, msg.message_id)
            except TelegramError as e:
                log.warning("could not pass a customer's message to the team: %s", e)
                return
            self.store.link_support_message(copied.message_id, s.chat_id)

    async def on_staff_reply(self, update: Update, ctx: Ctx) -> None:
        msg = update.effective_message
        if msg.reply_to_message is None:
            return
        user_chat = self.store.user_for_support_message(msg.reply_to_message.message_id)
        if user_chat is None:
            return
        s = self.store.session_by_chat(user_chat)
        if s and not s.human_mode:
            s.human_mode = True
            self.store.save_session(s)
        staff = escape(update.effective_user.first_name or "Our team")
        back = InlineKeyboardMarkup([[InlineKeyboardButton("🤖 Back to the assistant", callback_data="bot")]])
        team = escape(self.menu.restaurant.name)
        try:
            if msg.text:
                await ctx.bot.send_message(user_chat, f"👩‍🍳 <b>{staff}</b> · {team}\n{escape(msg.text)}",
                                           reply_markup=back)
            else:
                await ctx.bot.send_message(user_chat, f"👩‍🍳 <b>{staff}</b> · {team}")
                await ctx.bot.copy_message(user_chat, msg.chat_id, msg.message_id, reply_markup=back)
            self.store.link_support_message(msg.message_id, user_chat)
        except TelegramError as e:
            try:
                await msg.reply_text(f"⚠️ Couldn't deliver: {escape(str(e))}")
            except TelegramError:
                log.warning("could not deliver a team reply: %s", e)

    async def on_support_button(self, update: Update, ctx: Ctx) -> None:
        q = update.callback_query
        if not isinstance(q.message, Message) or q.message.chat.id != self.cfg.support_chat_id:
            return await q.answer("Only the team chat can do that.", show_alert=True)
        user_chat = _to_int(q.data.split(":")[2] if q.data.count(":") >= 2 else "")
        if user_chat is None:
            return await q.answer()
        s = self.store.session_by_chat(user_chat)
        await q.answer("Chat ended")
        if s and s.human_mode:
            await self.end_human(ctx, s, by_staff=True)
        try:
            await q.message.edit_reply_markup(None)
            await q.message.reply_text(f"✅ Chat ended by {escape(update.effective_user.first_name)}.")
        except BadRequest:
            pass

    async def end_human(self, ctx: Ctx, s: Session, by_staff: bool, update: Update | None = None) -> None:
        s.human_mode = False
        s.stage = "idle"
        self.store.save_session(s)
        text, kb, photo = self.welcome()
        intro = "Thanks for chatting with our team 💚 " if by_staff else ""
        screen = Screen(f"{intro}You're back with the assistant 🤖\n\n{text}", kb, photo)
        if update is not None:
            await self.render(update, ctx, screen)
            await self.notify_support(ctx, f"ℹ️ {escape(s.name)} went back to the assistant.")
        else:
            await self.send_screen(ctx, s.chat_id, screen)

    # =========================================================================
    # misc
    # =========================================================================
    async def cmd_share(self, update: Update, ctx: Ctx) -> None:
        """/share: a card with a real button that opens the app. Forward it to anyone: unlike a pasted link,
        the button always works (a link copied with formatting can arrive as plain, unclickable text)."""
        link = f"https://t.me/{ctx.bot.username}?startapp"
        card = (f"🍔 <b>{escape(self.menu.restaurant.name)}</b>\nOrder from our menu with photos, right here in "
                f"Telegram. Delivery in Jimma.\n\n👉 <a href=\"{link}\">Open the menu</a>")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🍔 Order now", url=link)]])
        await update.effective_message.reply_text(card, reply_markup=kb)
        await update.effective_message.reply_text(
            "☝️ <b>Forward the message above</b> to anyone, or to a group or channel: the button opens the "
            f"menu app straight away.\n\nThe link on its own, for Instagram or a QR code:\n{link}",
            disable_web_page_preview=True)

    async def cmd_chatid(self, update: Update, ctx: Ctx) -> None:
        await update.effective_message.reply_text(f"This chat's id is <code>{update.effective_chat.id}</code>")

    def _use_staff_group(self, chat_id: int) -> None:
        old = {c for c in (self.cfg.kitchen_chat_id, self.cfg.support_chat_id) if c}
        self.store.set_setting(STAFF_GROUP_KEY, str(chat_id))
        self.cfg = replace(self.cfg, kitchen_chat_id=chat_id, support_chat_id=chat_id)
        self._staff_chats.remove_chat_ids(list(old))
        self._staff_chats.add_chat_ids(chat_id)

    def _follow_staff_group(self, old_id: int, new_id: int | None) -> bool:
        """Telegram gives a group a new id when it becomes a supergroup (an admin added, history made visible,
        and so on). If that group is the staff group, keep using it under its new id."""
        if not new_id or old_id not in (self.cfg.kitchen_chat_id, self.cfg.support_chat_id):
            return False
        self._use_staff_group(new_id)
        log.info("Staff group %s became a supergroup; now using %s", old_id, new_id)
        return True

    async def cmd_setgroup(self, update: Update, ctx: Ctx) -> None:
        """/setgroup in a group, by an owner: new orders, alarms and customer hand-offs go to this group."""
        chat, user, msg = update.effective_chat, update.effective_user, update.effective_message
        if chat.type == "private":
            await msg.reply_text("Send /setgroup inside your staff group (add me to the group first).")
            return
        if not user or self.role_of(user.id) != OWNER:
            await msg.reply_text("Only the owner can choose the staff group.")
            return
        self._use_staff_group(chat.id)
        log.info("Staff group set to %s by an owner", chat.id)
        await msg.reply_text("✅ This is now the <b>GREEN HOUSE staff group</b>. New orders, alarms and customer "
                             "messages come here. Team members can use the order buttons; others can't.")

    async def note_group_update(self, update: Update, ctx: Ctx) -> None:
        """Log commands sent in groups, and the bot joining or leaving a group (the group's number and the
        command only, never what people write), so "the bot didn't answer in the group" can be traced."""
        change = update.my_chat_member
        if change and change.chat.type != "private":
            log.info("bot is now %s in %s %s (%s)", change.new_chat_member.status, change.chat.type,
                     change.chat.id, "the staff group" if change.chat.id == self.cfg.kitchen_chat_id else "not the staff group")
            return
        msg, chat = update.effective_message, update.effective_chat
        if msg and chat and msg.migrate_to_chat_id:
            self._follow_staff_group(chat.id, msg.migrate_to_chat_id)
            return
        if msg and chat and chat.type != "private" and (msg.text or "").startswith("/"):
            log.info("command %s in %s %s", msg.text.split()[0][:40], chat.type, chat.id)

    async def on_error(self, update: object, ctx: Ctx) -> None:
        # the update id only: the update itself holds customers' messages, phones and addresses
        uid = update.update_id if isinstance(update, Update) else None
        log.error("Unhandled error while handling update %s", uid, exc_info=ctx.error)
        if isinstance(update, Update) and update.effective_chat and update.effective_chat.type == "private":
            lang = lang_of(update.effective_user.language_code if update.effective_user else None)
            await self.send(ctx, update.effective_chat.id, tr(lang, "oops"))

    # =========================================================================
    # wiring
    # =========================================================================
    def register(self, app: Application) -> None:
        self.app = app
        private = filters.ChatType.PRIVATE
        app.add_handler(TypeHandler(Update, self.note_group_update), group=-1)   # before everything else
        app.add_handler(CommandHandler("chatid", self.cmd_chatid))
        app.add_handler(CommandHandler("setgroup", self.cmd_setgroup))
        app.add_handler(CommandHandler("myid", self.cmd_myid))
        app.add_handler(CommandHandler("share", self.cmd_share, filters=private))
        app.add_handler(CommandHandler("rider", self.start_application, filters=private))
        app.add_handler(CommandHandler("duty", self.cmd_duty, filters=private))
        app.add_handler(CommandHandler("cancel", self.cmd_cancel, filters=private))
        app.add_handler(CommandHandler("staff", self.cmd_staff, filters=private))
        app.add_handler(CommandHandler("orders", self.cmd_orders, filters=~private))
        app.add_handler(CommandHandler("syncmenu", self.cmd_syncmenu, filters=~private))
        app.add_handler(CommandHandler("start", self.cmd_start, filters=private))
        app.add_handler(CommandHandler("menu", self.cmd_menu, filters=private))
        app.add_handler(CommandHandler("cart", self.cmd_cart, filters=private))
        app.add_handler(CommandHandler("track", self.cmd_track, filters=private))
        app.add_handler(CommandHandler("team", self.cmd_team, filters=private))
        app.add_handler(CommandHandler("help", self.cmd_help, filters=private))

        app.add_handler(CallbackQueryHandler(self.on_staff_button, pattern=r"^(k|r):"))
        app.add_handler(CallbackQueryHandler(self.on_application_button, pattern=r"^ap:"))
        app.add_handler(CallbackQueryHandler(self.on_rider_rating, pattern=r"^rr:\d+:\d$"))
        app.add_handler(CallbackQueryHandler(self.on_support_button, pattern=r"^s:end:"))
        app.add_handler(CallbackQueryHandler(self.on_offer_button, pattern=r"^of:(on|off)$"))
        app.add_handler(CallbackQueryHandler(self.on_button))

        app.add_handler(PreCheckoutQueryHandler(self.on_precheckout))
        app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT & private, self.on_successful_payment))

        # the staff group can change at runtime (/setgroup), so this filter is kept and updated
        app.add_handler(MessageHandler(self._staff_chats & filters.REPLY & ~filters.COMMAND, self.on_staff_reply))
        # free text may wait seconds for the AI: it runs beside other updates (on_text keeps each customer's in
        # order). Tests check replies right after each update, so build_app leaves it blocking there.
        app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, self.on_text,
                                       block=self.text_block))
        app.add_handler(MessageHandler(private & filters.LOCATION, self.on_location))
        app.add_handler(MessageHandler(private & filters.CONTACT, self.on_contact))
        app.add_handler(MessageHandler(private & ~filters.COMMAND & ~filters.TEXT & ~filters.SUCCESSFUL_PAYMENT,
                                       self.on_other_message))
        app.add_error_handler(self.on_error)

        if app.job_queue is not None:
            minutes = max(1, self.menu.restaurant.menu_refresh_minutes)
            app.job_queue.run_repeating(self.refresh_menu, interval=minutes * 60, first=1, name="menu-sync")
            app.job_queue.run_once(self.resume_ratings, when=3, name="resume-ratings")
            # (an offer message cut short by a restart carries on from the watchdog)
            app.job_queue.run_repeating(self.watchdog, interval=60, first=20, name="watchdog")
            app.job_queue.run_repeating(self.daily_tick, interval=60, first=30, name="daily-message")
            if hasattr(self.store.conn, "refresh"):   # Turso with a copy in memory: check it against Turso now and then
                app.job_queue.run_repeating(self.refresh_db_copy, interval=DB_REFRESH, first=DB_REFRESH,
                                            name="db-copy")

    async def refresh_db_copy(self, ctx: Ctx) -> None:
        """Reload the in-memory database copy from Turso, in a thread so nothing waits for it."""
        try:
            await asyncio.to_thread(self.store.refresh_copy)
        except Exception as e:
            log.warning("could not refresh the database copy: %s", e)


def _plain(html: str) -> str:
    """Chat text (HTML) for the Mini App, which shows plain text."""
    return unescape(re.sub(r"<[^>]+>", "", html)).strip()


def _without_query(update: Update) -> Update:
    """Same update, but screens render as new messages instead of editing the button's message."""
    return Update(update.update_id, message=update.callback_query.message) if update.callback_query else update


def build_app(cfg: Config | None = None, request=None, sync_menu: bool = True) -> Application:
    """`request` lets tests swap in a fake Telegram transport."""
    cfg = cfg or load_config()
    if not cfg.bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and fill it in.")
    restaurant = load_restaurant(cfg.restaurant_path)
    if not sync_menu:
        restaurant.menu_api = ""
    source = MenuSource(restaurant, cfg.menu_snapshot_path)
    store = Store(str(cfg.db_path), cfg.database_url, cfg.database_token)
    waiter = Waiter(source.menu, use_claude=cfg.ai_enabled)
    bot = RestaurantBot(cfg, source, store, waiter)

    builder = ApplicationBuilder().token(cfg.bot_token).defaults(Defaults(parse_mode=ParseMode.HTML))
    if cfg.background_messages:
        # Queue messages within Telegram's limits (30 a second, 20 a minute into one group) instead of
        # having them refused at a rush; they go out in the background, so nobody waits for the queue.
        # Evenly spaced, a little under the limits: a burst allowance would let a rush through at twice
        # the rate, and a "too many requests" answer pauses every message the bot sends, chats included.
        from telegram.ext import AIORateLimiter
        builder = builder.rate_limiter(AIORateLimiter(
            overall_max_rate=1, overall_time_period=1 / TG_PER_SECOND,
            group_max_rate=1, group_time_period=60 / TG_GROUP_PER_MINUTE, max_retries=6))
    if cfg.telegram_api_base:
        builder = builder.base_url(cfg.telegram_api_base)
    if request is not None:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()
    app.bot_data["restaurant_bot"] = bot
    bot.text_block = request is not None  # a fake transport means tests
    bot.register(app)
    return app


def webhook_secret(token: str) -> str:
    """Telegram sends this back with every update, so strangers can't post fake ones."""
    return hashlib.sha256(f"webhook:{token}".encode()).hexdigest()[:48]


def web_app(app: Application):
    """The small web server used on hosts like Render: Telegram posts updates to /telegram,
    and / and /health answer "ok" for health checks and keep-awake pings."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import PlainTextResponse, Response
    from starlette.routing import Route

    secret = webhook_secret(app.bot.token)

    store = app.bot_data["restaurant_bot"].store
    checked = {"at": 0.0, "ok": True}

    async def telegram(request: Request) -> Response:
        got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(got.encode(), secret.encode()):
            return Response(status_code=403)
        try:
            update = Update.de_json(await request.json(), app.bot)
        except Exception:  # not JSON, or not an update
            return Response(status_code=400)
        await app.update_queue.put(update)
        return Response()

    async def health(_: Request) -> PlainTextResponse:
        """ok while the database answers (checked at most every 30 s)."""
        now = time.time()
        if now - checked["at"] > 30 and not checked.get("busy"):
            # ask the database in the background: Turso can take seconds to answer, and the uptime check
            # shouldn't wait for it (the last answer is used meanwhile)
            checked["at"], checked["busy"] = now, True

            async def look():
                ping = getattr(store, "ping", None)
                try:
                    checked["ok"] = bool(await asyncio.to_thread(ping)) if ping else True
                except Exception:
                    checked["ok"] = False
                finally:
                    checked["busy"] = False
            task = asyncio.get_running_loop().create_task(look())
            checked["task"] = task   # keep a reference until it's done
            if checked.get("first", True):   # the very first check waits, so a broken start shows at once
                checked["first"] = False
                await task
        if checked["ok"]:
            return PlainTextResponse("ok")
        waiting, age = store.backlog() if hasattr(store, "backlog") else (0, 0)
        if getattr(getattr(store, "conn", None), "local", None) is not None:
            # Turso is away but the copy in memory keeps the bot working: a restart now would lose the
            # changes still waiting, so don't ask Render for one
            return PlainTextResponse(f"ok (Turso unreachable; {waiting} change(s) waiting {age:.0f}s)")
        return PlainTextResponse("database unreachable", 503)

    import webapp
    return Starlette(routes=[Route("/telegram", telegram, methods=["POST"]),
                             Route("/", health, methods=["GET", "HEAD"]),
                             Route("/health", health, methods=["GET", "HEAD"]),
                             *webapp.routes(app)])


async def _with_retries(what: str, call, tries: int = 3):
    """A start-up call to Telegram, tried up to 3 times (1 s, 2 s apart). None if it never worked."""
    for n in range(tries):
        try:
            return await call()
        except Exception as e:  # Telegram errors, network trouble, odd answers: never stop the start-up
            if n == tries - 1:
                log.error("%s failed: %s", what, e)
                return None
            log.warning("%s failed (%s); trying again", what, e)
            await asyncio.sleep(2 ** n)


async def run_webhook(app: Application, cfg: Config) -> None:
    import uvicorn

    # timeout_graceful_shutdown: Render allows 30 s from "please stop" to the end. Open long polls (up to 25 s)
    # are cut after 2 s (the phones simply ask the next instance), so that time goes to saving everything.
    server = uvicorn.Server(uvicorn.Config(web_app(app), host="0.0.0.0", port=cfg.port, log_level="warning",
                                           timeout_graceful_shutdown=2))
    # uvicorn stops the web server on SIGTERM (Render's "please stop"), then sends the signal again to
    # whatever handler was there before: Python's default one would end the process on the spot, before
    # the last messages and database changes below are sent. With this one, the clean-up runs.
    import signal
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: log.info("stopping: sending what's left first"))
    async with app:
        await app.start()
        me = app.bot.bot  # from getMe: which bot this is, and whether BotFather's "Main Mini App" is on
        # Telegram user ids only (no names): lets the owner check that OWNER_IDS holds the numbers they meant
        log.info("owners from OWNER_IDS: %s", ", ".join(map(str, cfg.owner_ids)) or "none")
        log.info("bot @%s; main Mini App (t.me/%s?startapp) is %s", me.username, me.username,
                 "ON" if me.has_main_web_app else "OFF: turn it on in BotFather, Bot Settings, Configure Mini App")
        try:
            await _serve(app, cfg, server)
        finally:
            rb = app.bot_data["restaurant_bot"]
            rb.__dict__["_stopping"] = True   # the offer and daily messages stop and carry on after the restart
            # start saving the waiting changes on Turso now, while the last messages go out
            early = asyncio.ensure_future(asyncio.to_thread(rb.store.flush, 12))
            await rb.settle(timeout=10)
            try:   # (Telegram updates still queued, running jobs; never longer than this)
                await asyncio.wait_for(app.stop(), 6)
            except Exception as e:
                log.warning("stopping the bot took too long (%s); going on", e.__class__.__name__)
            await rb.settle(timeout=2)   # messages from the updates handled just now
            await early
            # save the last changes on Turso and hand the database copy to the next instance
            saved = await asyncio.to_thread(rb.store.close, 8)   # Render waits 30 s in all
            log.info("stopped%s", "" if saved else " (some changes could not be saved on Turso)")


async def _serve(app: Application, cfg: Config, server) -> None:
    """Point Telegram at us (best effort), then serve HTTP until stopped."""
    url = cfg.webhook_url.rstrip("/") + "/telegram"
    info = await _with_retries("getWebhookInfo", app.bot.get_webhook_info)
    if info is not None and info.url == url and sorted(info.allowed_updates or ()) == sorted(Update.ALL_TYPES):
        log.info("Webhook already set: Telegram sends updates to %s (port %s)", url, cfg.port)
    elif await _with_retries("setWebhook", lambda: app.bot.set_webhook(
            url, allowed_updates=Update.ALL_TYPES, secret_token=webhook_secret(cfg.bot_token))):
        log.info("Webhook mode: Telegram sends updates to %s (port %s)", url, cfg.port)
    else:
        log.error("Could not set the webhook; Telegram may still use the old one. Restart to try again.")
    if cfg.webapp_url.startswith("https://"):
        # the "Order" button next to the message box opens the Mini App
        await _with_retries("setChatMenuButton", lambda: app.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp("Order", WebAppInfo(cfg.webapp_url))))
        log.info("Mini App: %s", cfg.webapp_url)
    # the "/" command list in the chat: kept in step with setup_telegram.COMMANDS on every start
    from setup_telegram import COMMANDS
    now = await _with_retries("getMyCommands", app.bot.get_my_commands)
    if now is not None and [(c.command, c.description) for c in now] != [(c.command, c.description) for c in COMMANDS]:
        if await _with_retries("setMyCommands", lambda: app.bot.set_my_commands(COMMANDS)):
            log.info("Command list updated: %s", " ".join("/" + c.command for c in COMMANDS))
    async def answer_waiting_phones() -> None:
        # the moment shutdown starts, phones waiting for an order update get their answer and ask again,
        # which reaches the new instance (otherwise they'd be cut off after the 2 s grace)
        while not server.should_exit:
            await asyncio.sleep(0.2)
        app.bot_data["restaurant_bot"].watch.stop()
    watcher = asyncio.ensure_future(answer_waiting_phones())
    try:
        await server.serve()  # until Render (or Ctrl+C) stops it
    finally:
        watcher.cancel()
        app.bot_data["restaurant_bot"].watch.stop()


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config()
    try:   # every open app holds one waiting request (an open socket): allow plenty
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        want = 8192 if hard == resource.RLIM_INFINITY else min(8192, hard)
        if soft != resource.RLIM_INFINITY and soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    except (ImportError, ValueError, OSError):
        pass
    app = build_app(cfg)
    store = app.bot_data["restaurant_bot"].store
    log.info("Storage: %s", store.kind if store.kind != "SQLite file" else f"local file {cfg.db_path}"
             " (wiped on restart on Render: set TURSO_DATABASE_URL)")
    if cfg.webhook_url:
        asyncio.run(run_webhook(app, cfg))
    else:
        log.info("Polling mode. Press Ctrl+C to stop.")
        app.run_polling(allowed_updates=Update.ALL_TYPES)  # also removes any old webhook
        store.close()  # save the last changes on Turso


if __name__ == "__main__":
    main()

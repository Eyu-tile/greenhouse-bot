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
import hashlib
import json
import logging
import re
import time
from html import escape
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
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackContext,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    Defaults,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

import db
import screens
from ai import Interpretation, Waiter
from cards import CardMaker
from config import Config, load_config
from db import Order, Session, Store
from menu import Menu, load_restaurant
from menu_source import MenuSource
from screens import Screen
from i18n import lang_of, tr
from ops import NeedPhone, OpsMixin
from rules import apply_menu_edits
from staff import ActionError, StaffMixin, pin_from_address, valid_point

log = logging.getLogger("greenhouse-bot")

Ctx = ContextTypes.DEFAULT_TYPE
CAPTION_LIMIT = 1024


class RestaurantBot(StaffMixin, OpsMixin):
    def __init__(self, cfg: Config, source: MenuSource, store: Store, waiter: Waiter) -> None:
        self.cfg = cfg
        self.source = source
        self.store = store
        self.waiter = waiter
        self._file_ids: dict[str, str] = {}  # local photo path -> Telegram file_id (upload once)
        self.cards = CardMaker(cfg.banner_path.parent, cfg.db_path.parent / "cards")
        self._applying = {a["user_id"] for a in store.applications("draft")}  # filling in a rider application
        self._menu_key: tuple | None = None
        self._menu: Menu | None = None
        screens.TZ_HOURS = cfg.tz_offset_hours

    @property
    def menu(self) -> Menu:
        """The website menu, with the owner's edits from the staff app (prices, hidden dishes, extras)."""
        base = self.source.menu
        key = (id(base), self.store.get_setting("menu_edits", ""))
        if key != self._menu_key:
            self._menu = apply_menu_edits(base, self.menu_edits)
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
        await self.send_screen(ctx, chat_id, Screen(text, kb, photo))

    async def send_screen(self, ctx: Ctx, chat_id: int, screen: Screen) -> Message | None:
        text, kb, photo = screen
        if photo and len(text) <= CAPTION_LIMIT:
            try:
                sent = await ctx.bot.send_photo(chat_id, self._photo_input(photo), caption=text, reply_markup=kb)
                self._remember_file_id(photo, sent)
                return sent
            except BadRequest as e:  # Telegram couldn't fetch the photo: show the screen without it
                log.warning("photo %s failed (%s); sending text only", photo, e)
        return await self.send(ctx, chat_id, text, kb)

    async def send(self, ctx: Ctx, chat_id: int, text: str, kb=None) -> Message | None:
        try:
            return await ctx.bot.send_message(chat_id, text, reply_markup=kb)
        except Forbidden:
            log.warning("chat %s blocked the bot", chat_id)
        except BadRequest as e:
            log.warning("could not message chat %s: %s", chat_id, e)
        return None

    def welcome(self, first_name: str = "") -> Screen:
        text, kb, photo = screens.welcome(self.menu, first_name, self.banner)
        if self.cfg.webapp_url.startswith("https://"):
            app_row = [InlineKeyboardButton("✨ Open the GREEN HOUSE app", web_app=WebAppInfo(self.cfg.webapp_url))]
            kb = InlineKeyboardMarkup([app_row, *kb.inline_keyboard])
        return Screen(text, kb, photo)

    # =========================================================================
    # menu sync
    # =========================================================================
    async def refresh_menu(self, ctx: Ctx | None = None) -> None:
        if await self.source.refresh():
            self.waiter.set_menu(self.menu)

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
        if ctx.args and ctx.args[0] == "staff":
            return await self.cmd_staff(update, ctx)
        if ctx.args and ctx.args[0] == "rider":  # t.me/<bot>?start=rider
            return await self.start_application(update, ctx)
        if ctx.args and ctx.args[0] == "paid":  # back from the Chapa payment page
            return await update.effective_message.reply_text(
                "🙏 Thanks! We're checking your payment; you'll get the confirmation here in a moment.")
        if ctx.args and ctx.args[0] == "menu":  # deep link: t.me/<bot>?start=menu
            return await self.render(update, ctx, screens.categories(self.menu, s.cart, self.banner))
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
            _, item_id, variant_id, qty = data.split(":", 3)
            if not m.item(item_id):  # menu changed since this button was shown
                return await self.render(update, ctx, screens.categories(m, s.cart, self.banner))
            screen = screens.item(m, item_id, variant_id, int(qty))
            card = await asyncio.to_thread(self.cards.card_for, m, m.item(item_id))
            return await self.render(update, ctx, screen._replace(photo=card) if card else screen)
        if data.startswith("add:"):
            _, item_id, variant_id, qty = data.split(":", 3)
            if item_id not in self.sold_out:
                await q.answer()
            key = m.line_key(item_id, variant_id or None)
            if item_id in self.sold_out:
                await q.answer("Sorry, that one is sold out today 😔", show_alert=True)
                return
            if m.is_valid_key(key):
                s.cart[key] = min(screens.MAX_QTY, s.cart.get(key, 0) + int(qty))
                s.stage = "idle"
                self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart, s.notes))
        if data == "cart":
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart, s.notes))
        if data.startswith(("inc:", "dec:")):
            key = data[4:]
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
            except ActionError as e:
                return await self.send(ctx, s.chat_id, escape(str(e)))
            return await self.cmd_track(update, ctx)

    # =========================================================================
    # checkout state machine
    # =========================================================================
    async def advance(self, update: Update, ctx: Ctx, s: Session) -> None:
        """Move the customer to the next missing step of checkout."""
        m = self.menu
        s.cart = {k: v for k, v in s.cart.items() if m.is_valid_key(k)}  # drop dishes removed from the menu
        if not m.cart_lines(s.cart):
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.cart(m, s.cart))
        if not self.accepting():
            s.stage = "idle"
            self.store.save_session(s)
            return await self.render(update, ctx, Screen(
                self.closed_text() + "\nYour cart is saved. (In the app you can also order for later.)",
                screens.cart(m, s.cart, s.notes)[1]))
        gone = self.unavailable_lines(s.cart)
        if gone:
            out = self.sold_out
            s.cart = {k: v for k, v in s.cart.items() if k.partition(":")[0] not in out}
            s.stage = "idle"
            self.store.save_session(s)
            await self.send(ctx, s.chat_id, "😔 Sold out today, so I took it out of your cart: "
                                            + ", ".join(escape(n) for n in gone))
            return await self.render(_without_query(update), ctx, screens.cart(m, s.cart, s.notes))
        if not s.upsell_done and m.should_offer_upsell(s.cart):
            s.stage = "upsell"
            self.store.save_session(s)
            return await self.render(update, ctx, self.with_cover(screens.upsell(m, s.cart), "drinks"))
        s.upsell_done = True
        if s.fulfillment not in ("delivery", "pickup"):
            s.stage = "fulfillment"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.fulfillment(m))
        if s.fulfillment == "delivery" and not s.address:
            s.stage = "address"
            self.store.save_session(s)
            return await self.render(update, ctx, screens.ask_address(s.last_address))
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
            await self.send(ctx, s.chat_id, "📍 " + escape(q["error"]) + " Please send another address, or choose "
                                                                          "pickup.")
            return await self.render(_without_query(update), ctx, screens.fulfillment(m))
        s.stage = "payment"
        self.store.save_session(s)
        await self.render(update, ctx, screens.summary(m, s.cart, s.notes, s.fulfillment, s.address, s.phone,
                                                       self.card_available, q))

    async def on_contact(self, update: Update, ctx: Ctx) -> None:
        if await self.on_application_message(update, ctx):
            return
        s = self.session(update)
        contact = update.effective_message.contact
        if s.human_mode:
            return await self.relay_to_staff(update, ctx, s)
        s.phone = contact.phone_number if contact.phone_number.startswith("+") else "+" + contact.phone_number
        if contact.user_id == update.effective_user.id:
            s.phone_verified = True
        self.store.save_session(s)
        await ctx.bot.send_message(s.chat_id, f"Thanks! 📱 {escape(s.phone)} saved.", reply_markup=ReplyKeyboardRemove())
        if s.stage == "phone":
            await self.advance(update, ctx, s)

    async def on_pay(self, update: Update, ctx: Ctx, s: Session, method: str) -> None:
        m = self.menu
        if s.stage not in ("payment", "receipt") or not m.cart_lines(s.cart):
            return await self.render(update, ctx, Screen("This order was already placed or changed 🙂",
                                                         self.welcome()[1]))
        q = self.session_quote(s)
        total = q["total"]
        try:
            self.order_guard(s, "cash" if method == "cash" else "transfer")
        except NeedPhone as e:
            s.stage = "phone"
            self.store.save_session(s)
            text, kb = screens.ask_phone()
            return await self.send(ctx, s.chat_id, "📱 " + escape(str(e)), kb)
        except ValueError as e:
            return await self.send(ctx, s.chat_id, escape(str(e)))
        if method == "cash" and m.restaurant.cash:
            return await self.finalize(update, ctx, s, payment="cash", paid=False)
        if method.startswith("tr:"):
            accounts = m.restaurant.active_transfer_accounts
            n = int(method[3:])
            if n < len(accounts):
                s.stage = "receipt"
                s.pay_method = accounts[n]["name"]
                self.store.save_session(s)
                return await self.render(update, ctx, screens.transfer_instructions(m, accounts[n], total))
        if method == "card" and self.cfg.payment_provider_token:
            prices = [LabeledPrice(f"{n_} × {n}"[:32], t) for _, n, n_, t in m.cart_lines(s.cart)]
            if s.fulfillment == "delivery" and q["fee"]:
                prices.append(LabeledPrice("Delivery", q["fee"]))
            if q["discount"]:
                prices.append(LabeledPrice("Discount", -q["discount"]))
            items = ", ".join(f"{n_}× {n}" for _, n, n_, _ in m.cart_lines(s.cart))
            await ctx.bot.send_invoice(
                chat_id=s.chat_id,
                title=f"{m.restaurant.name} order"[:32],
                description=items[:255],
                payload=f"{s.user_id}:{total}:{int(time.time())}",
                provider_token=self.cfg.payment_provider_token,
                currency=self.cfg.currency_code,
                prices=prices,
            )
            return
        if method == "card" and self.cfg.demo_payments:
            return await self.render(update, ctx, screens.demo_pay(m, total))
        if method == "demo" and self.cfg.demo_payments and not self.cfg.payment_provider_token:
            return await self.finalize(update, ctx, s, payment="card_demo", paid=True)
        await self.advance(update, ctx, s)

    async def on_precheckout(self, update: Update, ctx: Ctx) -> None:
        q = update.pre_checkout_query
        s = self.store.get_session(q.from_user.id, q.from_user.id)
        try:
            user_id, total, _ = q.invoice_payload.split(":")
            ok = (int(user_id) == s.user_id and s.stage == "payment"
                  and int(total) == self.session_quote(s)["total"]
                  and q.total_amount == int(total))
        except ValueError:
            ok = False
        if ok:
            await q.answer(ok=True)
        else:
            await q.answer(ok=False, error_message="Your order changed since this invoice was created. "
                                                   "Please review it and tap Pay again.")

    async def on_successful_payment(self, update: Update, ctx: Ctx) -> None:
        s = self.session(update)
        if s.stage != "payment" or not s.cart:
            log.error("payment received for user %s with no pending order: %s", s.user_id,
                      update.effective_message.successful_payment)
            await self.send(ctx, s.chat_id, "✅ Payment received. Our team will confirm your order shortly.")
            await self.notify_support(ctx, f"⚠️ Payment received from {escape(s.name)} but no pending order was "
                                           "found. Please check manually.")
            return
        await self.finalize(update, ctx, s, payment="card", paid=True)

    async def on_receipt(self, update: Update, ctx: Ctx, s: Session) -> None:
        """A screenshot sent while we wait for a telebirr / bank transfer receipt."""
        msg = update.effective_message
        if not self.menu.cart_lines(s.cart):
            return await self.advance(update, ctx, s)
        await self.finalize(update, ctx, s, payment=f"transfer:{s.pay_method}", paid=False, receipt=msg)

    async def finalize(self, update: Update, ctx: Ctx, s: Session, payment: str, paid: bool,
                       receipt: Message | None = None) -> None:
        q, scheduled_for = self.session_quote(s), None
        if payment.startswith("transfer"):  # a promo code or a later time chosen in the app
            extra = self._json_setting(f"pending:{s.user_id}", {})
            if extra and time.time() - extra.get("at", 0) < 3 * 3600:
                code = extra.get("promo") if extra.get("promo") != "LOYALTY" else ""
                q = self.quote(s.cart, s.fulfillment, pin_from_address(s.address), s.user_id, code or "")
                scheduled_for = extra.get("scheduled_for")
            if extra:
                self.store.set_setting(f"pending:{s.user_id}", "")
        order = await self.place_order_from(s, payment, paid, q, scheduled_for)
        if receipt is not None:
            file_id = (receipt.photo[-1].file_id if receipt.photo else
                       receipt.document.file_id if receipt.document else "")
            if file_id:
                order = self.store.update_order(order.id, receipt_file=file_id)
        s.reset_order()
        self.store.save_session(s)
        await self.render(update, ctx, screens.confirmed(self.menu, order))
        await self.post_to_kitchen(ctx, order, receipt)

    async def place_app_order(self, user: dict, data: dict) -> dict:
        """An order from the Mini App. Raises ValueError with a message for the customer."""
        m = self.menu
        cart: dict[str, int] = {}
        for key, qty in (data.get("cart") or {}).items() if isinstance(data.get("cart"), dict) else []:
            if isinstance(qty, int) and 0 < qty <= 99 and m.is_valid_key(str(key)):
                cart[str(key)] = qty
        if not m.cart_lines(cart):
            raise ValueError("Your cart is empty, or those dishes are no longer on the menu.")
        scheduled_for = self.check_schedule(data.get("scheduled_for"))
        if not self.shop_open or (scheduled_for is None and not self.accepting()):
            raise ValueError(self.closed_text() + (" You can order for later instead." if self.shop_open and
                                                   self.rules["schedule"]["enabled"] else ""))
        gone = self.unavailable_lines(cart)
        if gone:
            raise ValueError("Sorry, sold out today: " + ", ".join(gone) + ". Please remove it from your cart.")
        fulfillment = data.get("fulfillment")
        if fulfillment not in ("delivery", "pickup"):
            raise ValueError("Please choose delivery or pickup.")
        address = str(data.get("address") or "").strip()[:300]
        phone = str(data.get("phone") or "").strip()[:30]
        pin = valid_point(data.get("lat"), data.get("lon")) if fulfillment == "delivery" else None
        if fulfillment == "delivery" and not address and not pin:
            raise ValueError("Please tell us where to deliver, or pin it on the map.")
        if pin:  # kept in the address like a location shared in the chat, so every payment path keeps it
            address = (address or "Pinned on the map") + f" · 📍 https://maps.google.com/?q={pin[0]:.6f},{pin[1]:.6f}"
        if fulfillment == "delivery" and len(re.sub(r"\D", "", phone)) < 9:
            raise ValueError("Please add a phone number the rider can call.")
        method = str(data.get("payment") or "")

        s = self.store.get_session(user["id"], user["id"], " ".join(
            x for x in (user.get("first_name", ""), user.get("last_name", "")) if x))
        if s.human_mode:
            await self.end_human(self.ctx, s, by_staff=False)
            s = self.store.get_session(user["id"], user["id"])
        q = self.quote(cart, fulfillment, pin, s.user_id, str(data.get("promo") or ""))
        self.check_quote(q)
        if data.get("expect_total") not in (None, "") and int(data["expect_total"]) != q["total"]:
            raise ValueError(f"The price changed to {m.money(q['total'])}. Please check your order and try again.")
        self.order_guard(s, method if method == "cash" else "online")
        s.cart, s.fulfillment, s.upsell_done = cart, fulfillment, True
        s.notes = str(data.get("notes") or "").strip()[:300]
        s.address = address if fulfillment == "delivery" else ""
        if phone:
            s.phone = phone
        total = q["total"]
        ctx = self.ctx

        if method == "cash" and m.restaurant.cash:
            order = await self.place_order_from(s, "cash", False, q, scheduled_for)
            s.reset_order()
            self.store.save_session(s)
            await self.send(ctx, s.chat_id, screens.confirmed(m, order))
            await self.post_to_kitchen(ctx, order)
            return {"ok": True, "next": "done", "code": order.code, "total": total, "drop_code": order.drop_code}
        if method == "chapa" and self.chapa:
            self.store.save_session(s)
            from chapa import ChapaError
            try:
                return await self.start_chapa(s, q, scheduled_for)
            except ChapaError as e:
                raise ValueError(str(e))
        accounts = m.restaurant.active_transfer_accounts
        if method.startswith("tr:") and method[3:].isdigit() and int(method[3:]) < len(accounts):
            if scheduled_for or q["discount"]:
                # the chat that takes the receipt can't carry these; keep them for when it arrives
                self.store.set_setting(f"pending:{s.user_id}", json.dumps(
                    {"scheduled_for": scheduled_for, "promo": q["promo"], "at": time.time()}))
            account = accounts[int(method[3:])]
            s.stage, s.pay_method = "receipt", account["name"]
            self.store.save_session(s)
            await self.send_screen(ctx, s.chat_id, screens.transfer_instructions(m, account, total))
            return {"ok": True, "next": "receipt", "total": total, "account": account}
        if method == "card" and self.cfg.payment_provider_token:
            if scheduled_for or q["discount"]:
                raise ValueError("Card payment can't be used with a promo code or a later time yet. "
                                 "Please choose another way to pay.")
            s.stage = "payment"
            self.store.save_session(s)
            prices = [LabeledPrice(f"{n_} × {n}"[:32], t) for _, n, n_, t in m.cart_lines(cart)]
            if q["fee"]:
                prices.append(LabeledPrice("Delivery", q["fee"]))
            link = await ctx.bot.create_invoice_link(
                title=f"{m.restaurant.name} order"[:32],
                description=", ".join(f"{n_}× {n}" for _, n, n_, _ in m.cart_lines(cart))[:255],
                payload=f"{s.user_id}:{total}:{int(time.time())}",
                provider_token=self.cfg.payment_provider_token,
                currency=self.cfg.currency_code, prices=prices)
            return {"ok": True, "next": "invoice", "invoice_url": link, "total": total}
        raise ValueError("Please choose how you'd like to pay.")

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
            return await self.send(ctx, s.chat_id, "Please send a <b>screenshot</b> of the payment receipt 📸, "
                                                   "or tap “Other payment options”.")
        await ctx.bot.send_chat_action(s.chat_id, ChatAction.TYPING)
        it = await self.waiter.interpret(text, s.stage, s.cart, s.notes)
        log.info("user %s stage=%s text=%r -> %s", s.user_id, s.stage, text, it.model_dump(exclude_defaults=True))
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
        if it.phone:
            s.phone = it.phone
        self.store.save_session(s)

        reply = it.reply
        if not reply and stage == "upsell" and added_names:
            reply = "Done ✅ " + ", ".join(added_names) + " added."
        if reply:
            await self.send(ctx, s.chat_id, escape(reply),
                            ReplyKeyboardRemove() if stage == "phone" and s.phone else None)
        elif stage == "phone" and s.phone:
            await ctx.bot.send_message(s.chat_id, f"Thanks! 📱 {escape(s.phone)} saved.",
                                       reply_markup=ReplyKeyboardRemove())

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
            await self.send(ctx, s.chat_id, "Sorry, I didn't quite get that 🙈 Tap a button below, "
                                            "or tell me what you'd like to eat.")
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
            s.address = f"📍 https://maps.google.com/?q={loc.latitude:.6f},{loc.longitude:.6f}"
            s.fulfillment = "delivery"
            self.store.save_session(s)
            return await self.advance(update, ctx, s)
        await self.send(ctx, s.chat_id, "Thanks! I'll use that when you check out 📍")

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
        await self.send(ctx, s.chat_id, "I can read text messages 🙂 Tap a button or tell me what you'd like.")

    # =========================================================================
    # kitchen
    # =========================================================================
    async def post_to_kitchen(self, ctx: Ctx, o: Order, receipt: Message | None = None) -> None:
        """A new order: to the admins in private (staff.py) and to the staff group as a log."""
        await self.notify_new_order(ctx, o)
        if not self.cfg.kitchen_chat_id:
            if not self.ids_with_role("owner", "admin"):
                log.warning("No staff group and no admins yet; order %s reached nobody", o.code)
            return
        text, kb, _ = screens.kitchen_card(self.menu, o)
        sent = await self.send(ctx, self.cfg.kitchen_chat_id, text, kb)
        if sent:
            self.store.update_order(o.id, kitchen_msg_id=sent.message_id)
            if receipt is not None:
                try:
                    await ctx.bot.copy_message(self.cfg.kitchen_chat_id, receipt.chat_id, receipt.message_id,
                                               reply_to_message_id=sent.message_id,
                                               caption=f"🧾 Payment receipt for {o.code}")
                except TelegramError as e:
                    log.warning("could not copy receipt: %s", e)
        elif not self.ids_with_role("owner", "admin"):
            await self.send(ctx, o.chat_id, "⚠️ We couldn't reach the kitchen automatically. "
                                            f"Please call us at {escape(self.menu.restaurant.phone)}.")

    async def refresh_kitchen_card(self, message: Message, o: Order) -> None:
        text, kb, _ = screens.kitchen_card(self.menu, o)
        try:
            await message.edit_text(text, reply_markup=kb)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                log.warning("could not update kitchen card: %s", e)

    async def notify_customer(self, ctx: Ctx, o: Order) -> None:
        lang = self.lang_for(o.user_id)
        track = InlineKeyboardMarkup([[InlineKeyboardButton(tr(lang, "track"), callback_data="track")]])
        r = self.menu.restaurant
        paid_before = o.paid or o.payment.startswith("transfer") or o.payment == "chapa"
        if o.status == db.ACCEPTED:
            paid = tr(lang, "paid_ok") if o.payment.startswith("transfer") else ""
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
            await self.send(ctx, o.chat_id, tr(lang, "rejected", code=o.code, refund=extra, phone=escape(r.phone)))
            await self.notify_support(ctx, f"❌ Order {o.code} was rejected"
                                           f"{' — payment was sent, please refund' if extra else ''}. "
                                           f"Customer: {escape(o.customer_name)} {escape(o.phone)}")

    def schedule_rating(self, ctx: Ctx, o: Order) -> None:
        if ctx.job_queue is None:
            log.warning("job queue unavailable; rating request not scheduled")
            return
        ctx.job_queue.run_once(self.send_rating_request, when=max(0, self.cfg.review_delay_seconds),
                               data={"order_id": o.id}, name=f"rating-{o.id}")

    async def send_rating_request(self, ctx: Ctx) -> None:
        o = self.store.get_order(ctx.job.data["order_id"])
        if o and o.rating is None:
            self.store.update_order(o.id, rating_asked=1)
            text, kb, _ = screens.rating_request(self.menu, o)
            await self.send(ctx, o.chat_id, text, kb)

    async def resume_ratings(self, ctx: Ctx) -> None:
        """After a restart (deploy, server sleep), re-plan rating requests that never went out."""
        for o in self.store.ratings_to_send(since=time.time() - 24 * 3600):
            wait = self.cfg.review_delay_seconds - (time.time() - (o.updated_at or 0))
            ctx.job_queue.run_once(self.send_rating_request, when=max(5, wait),
                                   data={"order_id": o.id}, name=f"rating-{o.id}")

    async def on_rating(self, update: Update, ctx: Ctx, s: Session, data: str) -> None:
        _, order_id, stars = data.split(":")
        o = self.store.get_order(int(order_id))
        stars = max(1, min(5, int(stars)))
        if o is None or o.user_id != s.user_id:
            return
        if o.rating:
            return await self.render(update, ctx, screens.rating_thanks(self.menu, o.rating))
        o = self.store.update_order(o.id, rating=stars)
        await self.render(update, ctx, screens.rating_thanks(self.menu, stars))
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
        if changed:
            self.waiter.set_menu(self.menu)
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
        s.human_mode = True
        self.store.save_session(s)
        await self.render(update, ctx, screens.human_started(self.menu))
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
        if msg.text:
            await self.notify_support(ctx, f"💬 <b>{escape(s.name)}</b>: {escape(msg.text)}", user_chat_id=s.chat_id)
        else:
            await self.notify_support(ctx, f"💬 <b>{escape(s.name)}</b> sent:", user_chat_id=s.chat_id)
            copied = await ctx.bot.copy_message(self.cfg.support_chat_id, msg.chat_id, msg.message_id)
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
        except (Forbidden, BadRequest) as e:
            await msg.reply_text(f"⚠️ Couldn't deliver: {escape(str(e))}")

    async def on_support_button(self, update: Update, ctx: Ctx) -> None:
        q = update.callback_query
        if not isinstance(q.message, Message) or q.message.chat.id != self.cfg.support_chat_id:
            return await q.answer("Only the team chat can do that.", show_alert=True)
        user_chat = int(q.data.split(":")[2])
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
    async def cmd_chatid(self, update: Update, ctx: Ctx) -> None:
        await update.effective_message.reply_text(f"This chat's id is <code>{update.effective_chat.id}</code>")

    async def on_error(self, update: object, ctx: Ctx) -> None:
        log.exception("Unhandled error while handling %s", update, exc_info=ctx.error)
        if isinstance(update, Update) and update.effective_chat and update.effective_chat.type == "private":
            await self.send(ctx, update.effective_chat.id, "Oops, something went wrong on our side. Please try again.")

    # =========================================================================
    # wiring
    # =========================================================================
    def register(self, app: Application) -> None:
        self.app = app
        private = filters.ChatType.PRIVATE
        staff_chats = [c for c in {self.cfg.kitchen_chat_id, self.cfg.support_chat_id} if c]

        app.add_handler(CommandHandler("chatid", self.cmd_chatid))
        app.add_handler(CommandHandler("myid", self.cmd_myid))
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
        app.add_handler(CallbackQueryHandler(self.on_button))

        app.add_handler(PreCheckoutQueryHandler(self.on_precheckout))
        app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT & private, self.on_successful_payment))

        if staff_chats:
            app.add_handler(MessageHandler(filters.Chat(staff_chats) & filters.REPLY & ~filters.COMMAND,
                                           self.on_staff_reply))
        app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, self.on_text))
        app.add_handler(MessageHandler(private & filters.LOCATION, self.on_location))
        app.add_handler(MessageHandler(private & filters.CONTACT, self.on_contact))
        app.add_handler(MessageHandler(private & ~filters.COMMAND & ~filters.TEXT & ~filters.SUCCESSFUL_PAYMENT,
                                       self.on_other_message))
        app.add_error_handler(self.on_error)

        if app.job_queue is not None:
            minutes = max(1, self.menu.restaurant.menu_refresh_minutes)
            app.job_queue.run_repeating(self.refresh_menu, interval=minutes * 60, first=1, name="menu-sync")
            app.job_queue.run_once(self.resume_ratings, when=3, name="resume-ratings")
            app.job_queue.run_repeating(self.watchdog, interval=60, first=20, name="watchdog")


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
    if cfg.telegram_api_base:
        builder = builder.base_url(cfg.telegram_api_base)
    if request is not None:
        builder = builder.request(request).get_updates_request(request)
    app = builder.build()
    app.bot_data["restaurant_bot"] = bot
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

    async def telegram(request: Request) -> Response:
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
            return Response(status_code=403)
        await app.update_queue.put(Update.de_json(await request.json(), app.bot))
        return Response()

    async def health(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    import webapp
    return Starlette(routes=[Route("/telegram", telegram, methods=["POST"]),
                             Route("/", health, methods=["GET", "HEAD"]),
                             Route("/health", health, methods=["GET", "HEAD"]),
                             *webapp.routes(app)])


async def run_webhook(app: Application, cfg: Config) -> None:
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(web_app(app), host="0.0.0.0", port=cfg.port, log_level="warning"))
    async with app:
        await app.start()
        url = cfg.webhook_url.rstrip("/") + "/telegram"
        await app.bot.set_webhook(url, allowed_updates=Update.ALL_TYPES, secret_token=webhook_secret(cfg.bot_token))
        log.info("Webhook mode: Telegram sends updates to %s (port %s)", url, cfg.port)
        if cfg.webapp_url.startswith("https://"):
            # the "Order" button next to the message box opens the Mini App
            await app.bot.set_chat_menu_button(menu_button=MenuButtonWebApp("Order", WebAppInfo(cfg.webapp_url)))
            log.info("Mini App: %s", cfg.webapp_url)
        await server.serve()  # until Render (or Ctrl+C) stops it
        await app.stop()


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config()
    app = build_app(cfg)
    store = app.bot_data["restaurant_bot"].store
    log.info("Storage: %s", store.kind if store.kind != "SQLite file" else f"local file {cfg.db_path}"
             " (wiped on restart on Render: set TURSO_DATABASE_URL)")
    if cfg.webhook_url:
        asyncio.run(run_webhook(app, cfg))
    else:
        log.info("Polling mode. Press Ctrl+C to stop.")
        app.run_polling(allowed_updates=Update.ALL_TYPES)  # also removes any old webhook


if __name__ == "__main__":
    main()

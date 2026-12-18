"""Running the shop day to day, on top of staff.py:

  rider sign-up    "Become a rider" in the bot: own phone (shared from Telegram), vehicle, plate, a
                   photo → the admins approve or reject (in the chat or the staff app)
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

import csv
import io
import json
import logging
import time
from collections import Counter, defaultdict
from html import escape

import httpx
from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Kb
from telegram import InputFile, KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.error import TelegramError

import db
import rules as R
from chapa import Chapa, ChapaError, paid_enough
from db import Order, Session
from i18n import lang_of, tr
from staff import ADMIN, KITCHEN, MANAGERS, OWNER, RIDER, distance_km, ride_minutes, valid_point

log = logging.getLogger("greenhouse-bot")

VEHICLES = {"moto": "🏍 Motorbike", "bike": "🚲 Bicycle", "foot": "🚶 On foot", "car": "🚗 Car"}
NEAR_MINUTES = 2.5


class NeedPhone(ValueError):
    """The first cash order needs the customer's own phone number, shared from Telegram."""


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

    @property
    def promos(self) -> dict:
        return self._json_setting("promos", {})

    @property
    def blocked(self) -> dict:
        return self._json_setting("blocked", {})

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

    def closed_text(self) -> str:
        info = self.open_info()
        if info["opens_at"]:
            return f"😴 We're closed right now. We open again {info['opens_at']}."
        return "😴 We're not taking orders right now. Please try again a bit later!"

    # =========================================================================
    # price of an order: delivery by distance, promo code, loyalty reward
    # =========================================================================
    def quote(self, cart: dict, fulfillment: str, pin=None, user_id: int | None = None,
              promo_code: str = "") -> dict:
        m = self.menu
        r = self.rules
        subtotal = m.subtotal(cart)
        fee, km, error = 0, None, ""
        if fulfillment == "delivery":
            shop = self.shop_location
            if pin and shop:
                km = distance_km(shop, pin)
            fee, error = R.delivery_fee(r["delivery"], m.restaurant.delivery_fee, km)
        discount, promo, promo_error = 0, "", ""
        code = R.clean_code(promo_code)
        if code:
            p = self.promos.get(code)
            if not p or not p.get("active") or (p.get("until") and time.time() > p["until"]):
                promo_error = "That promo code isn't valid."
            elif subtotal < p.get("min_total", 0):
                promo_error = f"That code needs an order of at least {m.money(p['min_total'])}."
            elif p.get("max_uses") and self.store.count_promo_uses(code) >= p["max_uses"]:
                promo_error = "That promo code has been used up."
            elif user_id and p.get("once_per_customer") and self.store.count_promo_uses(code, user_id):
                promo_error = "You've already used that code."
            else:
                discount, promo = R.promo_discount(p, subtotal, fee), code
        loyalty = self.loyalty(user_id) if user_id else None
        if not promo and loyalty and loyalty["ready"]:
            discount, promo = min(r["loyalty"]["reward"], subtotal + fee), "LOYALTY"
        discount = min(discount, subtotal + fee)
        return {"subtotal": subtotal, "fee": fee, "km": round(km, 1) if km is not None else None,
                "discount": discount, "promo": promo, "promo_error": promo_error,
                "total": subtotal + fee - discount, "error": error, "loyalty": loyalty}

    def loyalty(self, user_id: int) -> dict | None:
        cfg = self.rules["loyalty"]
        if not cfg["enabled"] or cfg["reward"] <= 0:
            return None
        done = self.store.count_orders(user_id, (db.DELIVERED,))
        used = self.store.count_promo_uses("LOYALTY", user_id)
        stamps = done - used * cfg["every"]
        return {"every": cfg["every"], "reward": cfg["reward"], "stamps": max(0, min(stamps, cfg["every"])),
                "ready": stamps >= cfg["every"]}

    # =========================================================================
    # who may order
    # =========================================================================
    def order_guard(self, s: Session, payment: str) -> None:
        """Raises ValueError (NeedPhone for an unverified first cash order)."""
        if str(s.user_id) in self.blocked:
            raise ValueError(f"Sorry, we can't take orders from this account. Please call us at "
                             f"{self.menu.restaurant.phone}.")
        limits = self.rules["limits"]
        open_now = self.store.count_orders(s.user_id, db.ACTIVE_STATUSES)
        if open_now >= limits["max_open"]:
            raise ValueError(f"You already have {open_now} orders in progress. Please wait until one arrives, "
                             "or call us.")
        if payment == "cash" and limits["verify_cash"] and not s.phone_verified \
                and not self.store.count_orders(s.user_id, (db.DELIVERED,)):
            raise NeedPhone("For your first cash order, please share your phone number from Telegram (one tap).")

    def check_schedule(self, when) -> float | None:
        """A scheduled time from the app, checked. None = as soon as possible."""
        if when in (None, "", 0):
            return None
        sched = self.rules["schedule"]
        if not sched["enabled"]:
            raise ValueError("Ordering for later is switched off.")
        try:
            when = float(when)
        except (TypeError, ValueError):
            raise ValueError("Please choose a time.")
        now = time.time()
        if when < now + sched["min_ahead"] * 60 - 60:
            raise ValueError(f"Please choose a time at least {sched['min_ahead']} minutes from now.")
        if when > now + sched["max_days"] * 86400:
            raise ValueError(f"You can order up to {sched['max_days']} days ahead.")
        if not R.within_hours(self.rules["hours"], when, self.cfg.tz_offset_hours):
            raise ValueError("We're closed at that time. Please choose another time.")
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
            if self.role_of(user.id) not in MANAGERS:
                return await q.answer("Only an admin can decide.", show_alert=True)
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

    async def notify_application(self, ctx, a: dict) -> None:
        plate = f" · {escape(a['plate'])}" if a["plate"] else ""
        username = f" @{escape(a['username'])}" if a["username"] else ""
        text = (f"🛵 <b>New rider application</b>\n👤 <a href=\"tg://user?id={a['user_id']}\">{escape(a['name'])}"
                f"</a>{username}\n📱 {escape(a['phone'])} (verified)\n{VEHICLES.get(a['vehicle'], '')}{plate}")
        kb = Kb([[Btn("✅ Approve", callback_data=f"ap:ok:{a['user_id']}"),
                  Btn("❌ Reject", callback_data=f"ap:no:{a['user_id']}")]])
        for uid in self.ids_with_role(*MANAGERS):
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
                self.store.update_staff(user_id, phone=a["phone"], vehicle=a["vehicle"], plate=a["plate"], on_duty=1)
            await self.dm(ctx, [user_id], "🎉 <b>You're in!</b> Welcome to the GREEN HOUSE riders.\n\n"
                                          "Open the staff app and switch <b>On duty</b> when you're ready for jobs. "
                                          "New deliveries will come to you here.", self.staff_app_button())
            return f"✅ Approved by {self.staff_name(by)}"
        await self.dm(ctx, [user_id], "Thank you for applying to ride with GREEN HOUSE 🙏 We can't take you on "
                                      "right now.")
        return f"❌ Rejected by {self.staff_name(by)}"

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
        try:
            await self._watch_orders(ctx)
            await self._daily_summary(ctx)
            await self._keep_awake()
        except Exception:  # never let one bad order stop the loop
            log.exception("watchdog failed")

    def _mark(self, o: Order, flag: str) -> Order:
        flags = [f for f in o.alarms.split(",") if f]
        return self.store.update_order(o.id, alarms=",".join(flags + [flag]))

    async def _watch_orders(self, ctx) -> None:
        now = time.time()
        a = self.rules["alarms"]
        r = self.menu.restaurant
        for o in self.store.active_orders():
            flags = set(o.alarms.split(","))
            start = o.created_at
            if o.scheduled_for:  # nobody needs to answer a scheduled order until an hour before
                start = max(start, o.scheduled_for - 3600)
            waited = (now - start) / 60
            if o.status == db.NEW:
                if waited >= a["new_min"] and "new" not in flags:
                    o = self._mark(o, "new")
                    rows = list(self.kitchen_buttons_for(o).inline_keyboard)
                    await self.dm(ctx, self.ids_with_role(*MANAGERS),
                                  f"⏰ <b>Still waiting</b> for an answer: {int(waited)} min\n{self._brief(o)}", Kb(rows))
                if waited >= a["customer_min"] and "late" not in flags:
                    o = self._mark(o, "late")
                    await self.send(ctx, o.chat_id, tr(self.lang_for(o.user_id), "waiting", code=o.code,
                                                       phone=escape(r.phone)))
                    await self.dm(ctx, self.ids_with_role(*MANAGERS),
                                  f"‼️ <b>{o.code}</b> has waited {int(waited)} min. The customer was told to call "
                                  f"if they're in a hurry. Please answer it.")
            if o.status == db.READY and o.is_delivery and not o.rider_id and o.ready_at \
                    and (now - o.ready_at) / 60 >= a["norider_min"] and "norider" not in flags:
                o = self._mark(o, "norider")
                await self.dm(ctx, self.ids_with_role(*MANAGERS),
                              f"🛵❗ <b>{o.code}</b> has been ready for {int((now - o.ready_at) / 60)} min and no rider "
                              f"has taken it. {len(self.riders_on_duty())} rider(s) on duty. Assign one in the app.",
                              self.staff_app_button("📋 Assign a rider"))
            if o.scheduled_for and o.status in (db.NEW, db.ACCEPTED) and "cook" not in flags \
                    and now >= o.scheduled_for - ((o.eta_min or r.prep_times[-1]) + 20) * 60:
                o = self._mark(o, "cook")
                await self.dm(ctx, self.ids_with_role(*MANAGERS, KITCHEN),
                              f"🗓 <b>Start on {o.code}</b>, it's for {self.when_text(o.scheduled_for)}.\n"
                              f"{self._brief(o)}", self.staff_app_button())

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
    def report(self, days: int) -> dict:
        days = max(1, min(int(days), 90))
        start = self.day_start() - (days - 1) * 86400
        orders = self.store.orders_between(start)
        good = [o for o in orders if o.status not in (db.REJECTED, db.CANCELLED)]
        done = [o for o in good if o.status == db.DELIVERED]
        m = self.menu
        dishes: Counter = Counter()
        sales_by_dish: Counter = Counter()
        for o in good:
            for _, name, qty, total in m.cart_lines(o.cart):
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
            day = time.strftime("%Y-%m-%d", R.local(o.created_at, self.cfg.tz_offset_hours))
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
            "deliveries": sum(1 for o in good if o.is_delivery), "pickups": sum(1 for o in good if not o.is_delivery),
            "avg_delivery_min": round(sum(times) / len(times)) if times else None,
            "rejected": sum(1 for o in orders if o.status == db.REJECTED),
            "cancelled": sum(1 for o in orders if o.status == db.CANCELLED),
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

    def summary_text(self, rep: dict) -> str:
        m = self.menu
        top = ", ".join(f"{t['qty']}× {escape(t['name'])}" for t in rep["top"][:3]) or "none"
        riders = "\n".join(f"  🛵 {escape(r['name'])}: {r['deliveries']} · cash {m.money(r['cash'])}"
                           for r in rep["riders"]) or "  none"
        avg = f"{rep['avg_delivery_min']} min" if rep["avg_delivery_min"] else "-"
        return (f"📊 <b>{'Today' if rep['days'] == 1 else str(rep['days']) + ' days'} at "
                f"{escape(m.restaurant.name)}</b>\n\n"
                f"🧾 {rep['orders']} orders · <b>{m.money(rep['sales'])}</b>\n"
                f"🛵 {rep['deliveries']} deliveries (avg {avg}) · 🏃 {rep['pickups']} pickups\n"
                f"❌ {rep['rejected']} rejected · {rep['cancelled']} cancelled\n"
                f"⭐ {rep['rating'] or '-'} rating\n🔥 Top: {top}\n\nRiders:\n{riders}")

    def csv_bytes(self, days: int) -> bytes:
        start = self.day_start() - (max(1, min(days, 90)) - 1) * 86400
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["code", "date", "time", "status", "customer", "phone", "type", "address", "items", "subtotal",
                    "delivery_fee", "discount", "promo", "total", "payment", "paid", "rider", "scheduled_for",
                    "minutes_to_deliver", "rating", "rider_rating"])
        m = self.menu
        for o in self.store.orders_between(start):
            t = R.local(o.created_at, self.cfg.tz_offset_hours)
            sub = sum(x[3] for x in m.cart_lines(o.cart))
            w.writerow([o.code, time.strftime("%Y-%m-%d", t), time.strftime("%H:%M", t), o.status, o.customer_name,
                        o.phone, o.fulfillment, o.address,
                        "; ".join(f"{q}x {n}" for _, n, q, _ in m.cart_lines(o.cart)),
                        sub / 100, o.delivery_fee / 100, o.discount / 100, o.promo, o.total / 100,
                        o.payment, "yes" if o.paid else "no", o.rider_name,
                        self.when_text(o.scheduled_for) if o.scheduled_for else "",
                        round((o.done_at - o.created_at) / 60) if o.done_at else "", o.rating or "",
                        o.rider_rating or ""])
        return ("\ufeff" + out.getvalue()).encode("utf-8")  # the BOM makes Excel read Amharic names right

    async def send_csv(self, user_id: int, days: int) -> None:
        data = self.csv_bytes(days)
        day = time.strftime("%Y-%m-%d", R.local(time.time(), self.cfg.tz_offset_hours))
        await self.app.bot.send_document(user_id, InputFile(io.BytesIO(data), filename=f"greenhouse-orders-{day}.csv"),
                                         caption=f"🧾 Orders, last {days} day(s)")

    async def _daily_summary(self, ctx) -> None:
        hours = self.rules["hours"]
        tz = self.cfg.tz_offset_hours
        now = time.time()
        t = R.local(now, tz)
        if hours["enabled"]:
            close = R._minutes(hours["close"])
            due = t.tm_hour * 60 + t.tm_min >= close + 15 if close > R._minutes(hours["open"]) else \
                close + 15 <= t.tm_hour * 60 + t.tm_min < R._minutes(hours["open"])
        else:
            due = t.tm_hour * 60 + t.tm_min >= 23 * 60 + 30
        if not due:
            return
        day = time.strftime("%Y-%m-%d", R.local(now - 6 * 3600, tz))  # after midnight still counts as yesterday
        if self.store.get_setting("summary_sent", "") == day:
            return
        self.store.set_setting("summary_sent", day)
        rep = self.report(1)
        if rep["orders"] or rep["rejected"] or rep["cancelled"]:
            await self.dm(ctx, self.ids_with_role(OWNER) or self.ids_with_role(ADMIN), self.summary_text(rep),
                          self.staff_app_button("📊 Open reports"))

    # =========================================================================
    # cash the riders carry
    # =========================================================================
    def cash_in_hand(self, rider_id: int) -> dict:
        orders = self.store.unsettled_cash(rider_id)
        return {"amount": sum(o.total for o in orders), "orders": len(orders)}

    async def settle_cash(self, rider_id: int, by: int) -> dict | None:
        done = self.store.settle_cash(rider_id, by)
        if done:
            await self.dm(self.ctx, [rider_id], f"💵 {self.staff_name(by)} confirmed you handed over "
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
        for o in self.store.orders_for_user(user_id, limit=20):
            lines = [{"key": k, "name": n, "qty": q, "available": m.is_valid_key(k)
                      and k.partition(":")[0] not in self.sold_out} for k, n, q, _ in m.cart_lines(o.cart)]
            gone = [k for k in o.cart if not m.is_valid_key(k)]
            out.append({"id": o.id, "code": o.code, "status": o.status, "created": o.created_at, "total": o.total,
                        "fulfillment": o.fulfillment, "lines": lines, "missing": len(gone),
                        "rating": o.rating, "rider_rating": o.rider_rating, "rider_name": o.rider_name})
        return out

    def save_place(self, user_id: int, key: str, place: dict | None) -> dict:
        if key not in ("home", "work", "other"):
            raise ValueError("Unknown place.")
        s = self.store.get_session(user_id, user_id)
        if place is None:
            s.places.pop(key, None)
        else:
            point = valid_point(place.get("lat"), place.get("lon"))
            address = str(place.get("address") or "").strip()[:200]
            if not point and not address:
                raise ValueError("Add an address or pin the spot.")
            s.places[key] = {"address": address, "lat": point[0] if point else None,
                             "lon": point[1] if point else None}
        self.store.save_session(s)
        return s.places

    async def customer_cancel(self, user_id: int, order_id: int) -> Order:
        from staff import ActionError
        o = self.store.get_order(order_id)
        if not o or o.user_id != user_id:
            raise ActionError("Order not found.")
        return await self.change_order(order_id, "cancel", {"id": user_id, "role": "customer", "name": o.customer_name})

    async def rate(self, user_id: int, order_id: int, food: int | None, rider: int | None) -> Order:
        o = self.store.get_order(order_id)
        if not o or o.user_id != user_id or o.status != db.DELIVERED:
            raise ValueError("You can rate an order once it has arrived.")
        fields = {}
        if food and not o.rating:
            fields["rating"] = max(1, min(5, int(food)))
        if rider and o.rider_id and not o.rider_rating:
            fields["rider_rating"] = max(1, min(5, int(rider)))
        if fields:
            o = self.store.update_order(o.id, **fields)
            if fields.get("rating", 5) <= 3 or fields.get("rider_rating", 5) <= 2:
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
        try:
            await q.message.edit_text(f"{'⭐' * max(1, min(5, int(stars)))} " + tr(self.lang_for(q.from_user.id), "thanks"))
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
        tx_ref = Chapa.new_tx_ref(m.restaurant.order_prefix)
        base = self.cfg.webhook_url.rstrip("/")
        snapshot = {"cart": s.cart, "notes": s.notes, "fulfillment": s.fulfillment, "address": s.address,
                    "phone": s.phone, "name": s.name, "chat_id": s.chat_id, "fee": q["fee"], "discount": q["discount"],
                    "promo": q["promo"], "subtotal": q["subtotal"], "scheduled_for": scheduled_for}
        self.store.create_payment(tx_ref, s.user_id, q["total"], snapshot)
        username = self.app.bot.username
        url = await chapa.initialize(
            tx_ref=tx_ref, amount_cents=q["total"], currency=self.cfg.currency_code, first_name=s.name.split(" ")[0],
            phone=s.phone, callback_url=f"{base}/chapa/callback", return_url=f"https://t.me/{username}?start=paid",
            title=m.restaurant.name, description=f"Order {len(s.cart)} item(s)")
        return {"ok": True, "next": "chapa", "checkout_url": url, "tx_ref": tx_ref, "total": q["total"],
                "test": chapa.test_mode}

    async def complete_chapa(self, tx_ref: str) -> dict:
        """Check a payment with Chapa and, the first time it succeeds, turn it into an order."""
        p = self.store.payment(tx_ref)
        if not p:
            return {"status": "unknown"}
        if p["status"] == "paid":
            o = self.store.get_order(p["order_id"]) if p["order_id"] else None
            return {"status": "paid", "code": o.code if o else "", "order_id": p["order_id"]}
        chapa = self.chapa
        if not chapa:
            return {"status": p["status"]}
        record = await chapa.verify(tx_ref)
        if not paid_enough(record, p["amount"], self.cfg.currency_code):
            failed = record and str(record.get("status", "")).lower() in ("failed", "cancelled")
            if failed:
                self.store.set_payment(tx_ref, status="failed")
            return {"status": "failed" if failed else "pending"}
        if not self.store.claim_payment(tx_ref):
            return await self.complete_chapa(tx_ref)
        d = p["data"]
        s = self.store.get_session(p["user_id"], d.get("chat_id") or p["user_id"])
        s.cart, s.notes, s.fulfillment = d["cart"], d.get("notes", ""), d["fulfillment"]
        s.address, s.name = d.get("address", ""), d.get("name") or s.name
        if d.get("phone"):
            s.phone = d["phone"]
        o = self.store.create_order(s, self.menu.restaurant.order_prefix, d["subtotal"], d["fee"], "chapa", True,
                                    discount=d.get("discount", 0), promo=d.get("promo", ""),
                                    scheduled_for=d.get("scheduled_for"))
        o = self.pin_order(o)
        self.store.set_payment(tx_ref, order_id=o.id)
        s.reset_order()
        self.store.save_session(s)
        ctx = self.ctx
        import screens
        await self.send(ctx, s.chat_id, screens.confirmed(self.menu, o))
        await self.post_to_kitchen(ctx, o)
        return {"status": "paid", "code": o.code, "order_id": o.id}

    async def place_order_from(self, s: Session, payment: str, paid: bool, q: dict,
                               scheduled_for: float | None = None) -> Order:
        o = self.store.create_order(s, self.menu.restaurant.order_prefix, q["subtotal"], q["fee"], payment, paid,
                                    discount=q["discount"], promo=q["promo"], scheduled_for=scheduled_for)
        return self.pin_order(o)

    # convenience for screens / APIs
    def check_quote(self, q: dict) -> None:
        if q["error"]:
            raise ValueError(q["error"])
        if q["promo_error"]:
            raise ValueError(q["promo_error"])

    def team_extra(self) -> dict:
        return {"applications": self.applications_json(),
                "blocked": [{"id": int(k), **v} for k, v in self.blocked.items()]}

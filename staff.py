"""The GREEN HOUSE team: owner, admins (cashiers), kitchen and riders.

Everyone works from the same Mini App, which shows each person the screen for their role:
  owner / admin  the live order board: accept (with a prep time) or reject, check transfer receipts,
                 assign riders, mark dishes sold out, open or close the shop, invite the team
  kitchen        tickets to cook, with the notes in red, and a "Ready" button
  rider          delivery jobs: take one (first tap wins), call the customer, picked up, delivered

The bot also messages each of them privately when something needs them, and keeps posting every
order to the staff group (if there is one) as a backup log whose buttons still work.

Every change of an order goes through `RestaurantBot.change_order`, so the app, the private
messages and the staff group all follow the same rules.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from html import escape

from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Kb
from telegram import Message, Update, WebAppInfo
from telegram.error import BadRequest, TelegramError

import db
import screens
from db import Order

log = logging.getLogger("greenhouse-bot")

OWNER, ADMIN, KITCHEN, RIDER = "owner", "admin", "kitchen", "rider"
ROLES = (OWNER, ADMIN, KITCHEN, RIDER)
ROLE_LABEL = {OWNER: "Owner", ADMIN: "Admin / cashier", KITCHEN: "Kitchen", RIDER: "Rider"}
MANAGERS = (OWNER, ADMIN)

# action -> (statuses it can start from, new status or None to keep it, roles allowed)
ACTIONS = {
    "accept": ({db.NEW}, db.ACCEPTED, MANAGERS),
    "reject": ({db.NEW, db.ACCEPTED}, db.REJECTED, MANAGERS),
    "ready": ({db.ACCEPTED}, db.READY, (*MANAGERS, KITCHEN)),
    "assign": ({db.NEW, db.ACCEPTED, db.READY}, None, MANAGERS),
    "take": ({db.ACCEPTED, db.READY}, None, (RIDER,)),
    "out": ({db.READY}, db.OUT_FOR_DELIVERY, (*MANAGERS, RIDER)),
    "done": ({db.READY, db.OUT_FOR_DELIVERY}, db.DELIVERED, (*MANAGERS, RIDER)),
    "cancel": ({db.NEW}, db.CANCELLED, ("customer",)),
}
# the old staff-group button names
GROUP_ACTIONS = {"acc": "accept", "rej": "reject", "ready": "ready", "out": "out", "done": "done"}


# ---- maps ------------------------------------------------------------------
FRESH_SECONDS = 15 * 60        # a rider position older than this isn't shown to customers
TOWN_SPEED_KMH = 18            # a scooter in town, stops included
ROAD_FACTOR = 1.3              # roads are longer than a straight line
_PIN = re.compile(r"[?&]q=(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)")


def valid_point(lat, lon) -> tuple[float, float] | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0) or math.isnan(lat + lon):
        return None
    return round(lat, 6), round(lon, 6)


def pin_from_address(address: str) -> tuple[float, float] | None:
    """The spot from a location shared in the chat ("📍 https://maps.google.com/?q=7.67,36.83")."""
    m = _PIN.search(address or "")
    return valid_point(m.group(1), m.group(2)) if m else None


def distance_km(a, b) -> float:
    (lat1, lon1), (lat2, lon2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def ride_minutes(km: float) -> int:
    return max(1, round(km * ROAD_FACTOR / TOWN_SPEED_KMH * 60))


class ActionError(ValueError):
    """A staff action that can't be done; the message is shown to the staff member."""


class StaffMixin:
    """Mixed into RestaurantBot (bot.py)."""

    # =========================================================================
    # who is who
    # =========================================================================
    def role_of(self, user_id: int) -> str | None:
        if user_id in self.cfg.owner_ids:
            return OWNER
        member = self.store.staff_member(user_id)
        return member["role"] if member and member["role"] in ROLES else None

    def team(self) -> list[dict]:
        """Everyone on the team, owners from OWNER_IDS included."""
        people = {m["user_id"]: m for m in self.store.list_staff()}
        for uid in self.cfg.owner_ids:
            people.setdefault(uid, {"user_id": uid, "role": OWNER, "name": "", "username": "", "phone": ""})
            people[uid]["role"] = OWNER
        return sorted(people.values(), key=lambda m: (ROLES.index(m["role"]) if m["role"] in ROLES else 9,
                                                      m.get("added_at") or 0))

    def ids_with_role(self, *roles: str) -> list[int]:
        return [m["user_id"] for m in self.team() if m["role"] in roles]

    def staff_app_button(self, label: str = "📋 Open the staff app") -> Kb | None:
        if not self.cfg.webapp_url.startswith("https://"):
            return None
        return Kb([[Btn(label, web_app=WebAppInfo(self.cfg.webapp_url + "#staff"))]])

    # =========================================================================
    # shop settings
    # =========================================================================
    @property
    def shop_open(self) -> bool:
        return self.store.get_setting("shop_open", "1") != "0"

    @property
    def sold_out(self) -> set[str]:
        try:
            return set(json.loads(self.store.get_setting("sold_out", "[]")))
        except ValueError:
            return set()

    @property
    def shop_location(self) -> tuple[float, float] | None:
        lat, _, lon = self.store.get_setting("shop_location", "").partition(",")
        return valid_point(lat, lon) if lon else None

    def set_sold_out(self, item_id: str, out: bool) -> None:
        ids = self.sold_out
        (ids.add if out else ids.discard)(item_id)
        self.store.set_setting("sold_out", json.dumps(sorted(ids)))

    def unavailable_lines(self, cart: dict[str, int]) -> list[str]:
        """Names of sold-out dishes in a cart."""
        out = self.sold_out
        return [n for key, n, _, _ in self.menu.cart_lines(cart) if key.partition(":")[0] in out]

    # =========================================================================
    # the one place an order changes
    # =========================================================================
    async def change_order(self, order_id: int, action: str, actor: dict, *, eta: int | None = None,
                           rider_id: int | None = None, from_group: bool = False, code: str | None = None) -> Order:
        """Apply a staff action and tell everyone who needs to know. Raises ActionError."""
        if action not in ACTIONS:
            raise ActionError("Unknown action.")
        o = self.store.get_order(order_id)
        if o is None:
            raise ActionError("Order not found.")
        allowed_from, new_status, roles = ACTIONS[action]
        role = actor.get("role")
        if not from_group and role not in roles:
            raise ActionError("Your role can't do that.")
        if role == "customer" and o.user_id != actor["id"]:
            raise ActionError("Order not found.")
        if o.status not in allowed_from:
            if action == "cancel":
                raise ActionError("The kitchen has already started on it, so it can't be cancelled here. "
                                  f"Please call us at {self.menu.restaurant.phone}.")
            raise ActionError(f"Order {o.code} is already {screens.STATUS_LABEL[o.status].lower()}.")
        if action in ("assign", "take", "out") and not o.is_delivery:
            raise ActionError("That's a pickup order.")
        if role == RIDER and not from_group and action in ("out", "done") and o.rider_id != actor["id"]:
            raise ActionError("This delivery belongs to another rider.")
        if action == "done" and role == RIDER and not from_group and o.is_delivery and o.drop_code \
                and (code or "").strip() != o.drop_code:
            raise ActionError("Ask the customer for the 4-digit code from their app or chat." if not code else
                              "That code doesn't match. Ask the customer to check it, or call the admin.")

        now = time.time()
        fields: dict = {}
        if new_status:
            fields["status"] = new_status
        if action == "accept":
            fields["eta_min"] = eta if eta and 0 < eta <= 240 else self.menu.restaurant.prep_times[0]
            fields["accepted_at"] = now
            if o.payment.startswith("transfer"):
                fields["paid"] = 1  # accepting a transfer order means the receipt was checked
        elif action == "ready":
            fields["ready_at"] = now
        elif action == "out":
            fields["out_at"] = now
        elif action == "done":
            fields["done_at"] = now
        elif action == "take":
            if o.rider_id and o.rider_id != actor["id"]:
                raise ActionError(f"Too late, {o.rider_name or 'another rider'} took {o.code}.")
            fields.update(rider_id=actor["id"], rider_name=actor.get("name") or "Rider")
        elif action == "assign":
            if rider_id is None:
                fields.update(rider_id=None, rider_name="")
            else:
                member = self.store.staff_member(rider_id)
                if not member or member["role"] != RIDER:
                    raise ActionError("That person isn't a rider.")
                fields.update(rider_id=rider_id, rider_name=member["name"] or "Rider")
        if action == "out" and not o.rider_id and role == RIDER:
            fields.update(rider_id=actor["id"], rider_name=actor.get("name") or "Rider")

        previous_rider = o.rider_id
        o = self.store.update_order(o.id, **fields)
        ctx = self.ctx
        await self.refresh_group_card(ctx, o)
        if new_status:
            await self.notify_customer(ctx, o)
        await self.notify_team(ctx, o, action, actor, previous_rider)
        return o

    async def offer_job(self, ctx, o: Order, head: str, skip: int | None = None) -> None:
        """A delivery that needs a rider: to everyone on duty, or a warning to the admins if nobody is."""
        riders = self.riders_on_duty()
        if riders:
            await self.dm(ctx, riders, f"{head}\n{self._brief(o)}", self.rider_job_buttons(o), skip=skip)
        else:
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"⚠️ No rider is on duty for <b>{o.code}</b>. Assign one in the app, or deliver it yourself.",
                          self.staff_app_button("📋 Assign a rider"), skip=skip)

    async def refresh_group_card(self, ctx, o: Order) -> None:
        if not (self.cfg.kitchen_chat_id and o.kitchen_msg_id):
            return
        text, kb, _ = screens.kitchen_card(self.menu, o)
        try:
            await ctx.bot.edit_message_text(text, chat_id=self.cfg.kitchen_chat_id, message_id=o.kitchen_msg_id,
                                            reply_markup=kb)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                log.warning("could not update the staff group card: %s", e)
        except TelegramError as e:
            log.warning("could not update the staff group card: %s", e)

    async def dm(self, ctx, user_ids, text: str, kb: Kb | None = None, skip: int | None = None) -> None:
        for uid in dict.fromkeys(user_ids):
            if uid == skip:
                continue
            try:
                await ctx.bot.send_message(uid, text, reply_markup=kb)
            except TelegramError as e:  # they never opened the bot, or blocked it
                log.info("could not message team member %s: %s", uid, e)

    def _brief(self, o: Order) -> str:
        items = ", ".join(f"{q}× {escape(n)}" for _, n, q, _ in self.menu.cart_lines(o.cart))
        where = f"🛵 {escape(o.address)}" if o.is_delivery else "🏃 Pickup"
        notes = f"\n🔴 <b>{escape(o.notes.upper())}</b>" if o.notes else ""
        return f"<b>{o.code}</b> · {self.menu.money(o.total)}\n{items}{notes}\n{where}"

    def rider_job_buttons(self, o: Order) -> Kb:
        rows = [[Btn("🛵 Take this delivery", callback_data=f"r:take:{o.id}")]]
        app = self.staff_app_button("📋 Open my jobs")
        return Kb(rows + (app.inline_keyboard if app else []))

    async def notify_new_order(self, ctx, o: Order) -> None:
        """A new order: the admins get it in private, with quick accept buttons."""
        managers = self.ids_with_role(*MANAGERS)
        if not managers:
            return
        pay = "💵 Cash" if o.payment == "cash" else (
            f"📱 {escape(o.payment.partition(':')[2] or 'Transfer')} — check the receipt" if
            o.payment.startswith("transfer") else "💳 Paid")
        rows = list(screens.kitchen_buttons(self.menu, o).inline_keyboard)
        app = self.staff_app_button("📋 Open the order board")
        if app:
            rows += app.inline_keyboard
        await self.dm(ctx, managers, f"🔔 <b>New order</b> {self._brief(o)}\n{pay}", Kb(rows))

    async def notify_team(self, ctx, o: Order, action: str, actor: dict, previous_rider: int | None) -> None:
        me = actor.get("id")
        if action == "accept":
            await self.dm(ctx, self.ids_with_role(KITCHEN),
                          f"👨‍🍳 <b>New ticket</b> · ready in {o.eta_min} min\n{self._brief(o)}",
                          self.staff_app_button("🍳 Open kitchen tickets"), skip=me)
            if o.is_delivery and not o.rider_id:
                await self.offer_job(ctx, o, f"🛵 <b>Delivery coming up</b> in about {o.eta_min} min", skip=me)
        elif action == "ready" and o.is_delivery:
            if o.rider_id:
                await self.dm(ctx, [o.rider_id], f"✅ <b>{o.code} is ready</b> — come pick it up!\n{self._brief(o)}",
                              self.staff_app_button("📋 Open my jobs"), skip=me)
            else:
                await self.offer_job(ctx, o, "🍔 <b>Ready, no rider yet!</b>", skip=me)
        elif action == "ready":
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🍔 <b>{o.code}</b> is ready for pickup.", skip=me)
        if action == "out" and o.rider_id:
            loc = self.store.rider_location(o.rider_id)
            if not loc or loc.get("source") != "telegram" or time.time() - loc["at"] > 120:
                await self.dm(ctx, [o.rider_id],
                              f"🛵 <b>{o.code}</b>: on your way!\n\n📍 So the customer can follow you on the map, share "
                              "your <b>live location</b> with me: tap 📎 → <b>Location</b> → <b>Share My Live Location</b> "
                              "→ 1 hour. It keeps working while your phone is in your pocket.",
                              self.staff_app_button("📋 Open my jobs"))
        elif action == "take":
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🛵 {escape(o.rider_name)} took <b>{o.code}</b>.",
                          skip=me)
        elif action == "cancel":
            paid = o.paid or o.payment.startswith("transfer")
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"🚫 The customer cancelled <b>{o.code}</b> ({self.menu.money(o.total)})."
                          + (" ⚠️ They already paid: please refund." if paid else ""))
        elif action == "assign":
            if o.rider_id and o.rider_id != previous_rider:
                await self.dm(ctx, [o.rider_id], f"🛵 <b>You have a delivery</b>\n{self._brief(o)}",
                              self.staff_app_button("📋 Open my jobs"), skip=me)
            if previous_rider and previous_rider != o.rider_id:
                await self.dm(ctx, [previous_rider], f"↩️ {o.code} was given to another rider.", skip=me)

    # =========================================================================
    # buttons in private messages and in the staff group
    # =========================================================================
    async def on_staff_button(self, update: Update, ctx) -> None:
        """k:<action>:<order>[:<minutes>] (staff group or admin DM) and r:take:<order> (rider DM)."""
        q = update.callback_query
        parts = (q.data or "").split(":")
        if len(parts) < 3 or not parts[2].isdigit():
            return await q.answer()
        user = q.from_user
        in_group = isinstance(q.message, Message) and q.message.chat.id == self.cfg.kitchen_chat_id \
            and q.message.chat.type != "private"
        role = self.role_of(user.id)
        if not in_group and role is None:
            return await q.answer("Only the GREEN HOUSE team can do that.", show_alert=True)
        action = "take" if parts[0] == "r" else GROUP_ACTIONS.get(parts[1])
        if action is None:
            return await q.answer()
        actor = {"id": user.id, "role": role or ADMIN, "name": self.staff_name(user.id, user.first_name)}
        if in_group and role == RIDER and action not in ("out", "done"):
            actor["role"] = ADMIN  # the group's buttons work for anyone in the group, as before
        eta = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else None
        try:
            o = await self.change_order(int(parts[2]), action, actor, eta=eta, from_group=in_group)
        except ActionError as e:
            await q.answer(str(e), show_alert=True)
            o = self.store.get_order(int(parts[2]))
            if o and in_group:
                await self.refresh_kitchen_card(q.message, o)
            elif isinstance(q.message, Message):
                try:
                    await q.message.edit_reply_markup(self.staff_app_button())
                except BadRequest:
                    pass
            return
        await q.answer("Done ✅")
        if in_group:
            return  # change_order already refreshed the group card
        if isinstance(q.message, Message):
            done = {"accept": f"✅ Accepted · {o.eta_min} min", "reject": "❌ Rejected",
                    "take": "🛵 It's yours! Pick it up when it's ready.", "ready": "🍔 Marked ready",
                    "out": "🛵 On the way", "done": "✅ Delivered"}[action]
            try:
                await q.message.edit_text(q.message.text_html + f"\n\n<b>{done}</b>",
                                          reply_markup=self.staff_app_button())
            except BadRequest:
                pass

    async def on_rider_location(self, update: Update, ctx) -> bool:
        """A location from a rider (a live location keeps updating). True if it was handled here."""
        msg = update.effective_message
        user = update.effective_user
        if not msg or not msg.location or not user or self.role_of(user.id) not in (RIDER, OWNER, ADMIN):
            return False
        if self.role_of(user.id) != RIDER and not self.active_jobs(user.id):
            return False  # an owner or admin ordering for themselves
        loc = msg.location
        point = valid_point(loc.latitude, loc.longitude)
        if point:
            self.store.set_rider_location(user.id, *point, accuracy=loc.horizontal_accuracy, heading=loc.heading,
                                          source="telegram" if loc.live_period else "telegram-once")
        if point:
            await self.check_near(user.id)
        if update.message:  # the first message, not the updates of a live location
            if loc.live_period:
                await msg.reply_text("📍 Got it! Customers on your deliveries can follow you on the map until you "
                                     "stop sharing.")
            else:
                await msg.reply_text("📍 Saved. For live tracking, share a <b>live</b> location instead: 📎 → Location "
                                     "→ Share My Live Location.")
        return True

    def active_jobs(self, rider_id: int) -> list[Order]:
        return [o for o in self.store.active_orders() if o.rider_id == rider_id]

    def rider_position(self, rider_id: int | None, max_age: float = FRESH_SECONDS) -> dict | None:
        loc = self.store.rider_location(rider_id) if rider_id else None
        if not loc or time.time() - loc["at"] > max_age:
            return None
        return {"lat": loc["lat"], "lon": loc["lon"], "at": loc["at"], "heading": loc.get("heading"),
                "accuracy": loc.get("accuracy")}

    def trip(self, o: Order, rider_pos: dict | None) -> dict:
        """Distance and minutes from the rider (or the shop) to the customer, when both are known."""
        if o.lat is None or o.lon is None:
            return {}
        start = (rider_pos["lat"], rider_pos["lon"]) if rider_pos else self.shop_location
        if not start:
            return {}
        km = distance_km(start, (o.lat, o.lon))
        return {"km": round(km, 2), "min": ride_minutes(km)}

    def staff_name(self, user_id: int, fallback: str = "") -> str:
        member = self.store.staff_member(user_id)
        return (member and member["name"]) or fallback or "Team"

    # =========================================================================
    # joining the team
    # =========================================================================
    def invite_link(self, code: str) -> str:
        return f"https://t.me/{self.app.bot.username}?start=join-{code}"

    async def join_team(self, update: Update, ctx, code: str) -> None:
        user = update.effective_user
        role = self.store.use_invite(code, user.id)
        if role is None:
            await update.effective_message.reply_text(
                "That invite link has expired or was already used. Ask the manager for a new one.")
            return
        name = " ".join(x for x in (user.first_name, user.last_name) if x) or "Team member"
        if self.role_of(user.id) == OWNER:
            role = OWNER
        s = self.session(update)
        self.store.add_staff(user.id, role, name, user.username or "")
        if s.phone:
            self.store.set_staff_phone(user.id, s.phone)
        jobs = {ADMIN: "You'll get every new order here, and you can run the whole board from the app.",
                KITCHEN: "Accepted orders come to you as tickets. Tap Ready when the food is done.",
                RIDER: "Deliveries come to you here. Tap “Take” to grab one, then mark it picked up and delivered.",
                OWNER: "You can run everything from the app."}[role]
        await update.effective_message.reply_text(
            f"💚 Welcome to the GREEN HOUSE team, {escape(user.first_name)}!\n"
            f"Your role: <b>{ROLE_LABEL[role]}</b>.\n\n{jobs}",
            reply_markup=self.staff_app_button())
        await self.dm(ctx, self.ids_with_role(*MANAGERS),
                      f"👋 {escape(name)} joined the team as <b>{ROLE_LABEL[role]}</b>.", skip=user.id)

    async def cmd_myid(self, update: Update, ctx) -> None:
        user = update.effective_user
        role = self.role_of(user.id)
        extra = (f"\nYou're on the team as <b>{ROLE_LABEL[role]}</b>." if role else
                 "\nTo become the owner, put this number in OWNER_IDS in the hosting settings (Render → "
                 "Environment) and restart.")
        await update.effective_message.reply_text(f"Your Telegram id is <code>{user.id}</code>{extra}",
                                                  reply_markup=self.staff_app_button() if role else None)

    async def cmd_staff(self, update: Update, ctx) -> None:
        if not self.role_of(update.effective_user.id):
            return await self.cmd_start(update, ctx)
        kb = self.staff_app_button()
        await update.effective_message.reply_text(
            "📋 Your GREEN HOUSE staff app:" if kb else "The staff app needs the bot to run on its https address.",
            reply_markup=kb)

    # =========================================================================
    # data for the staff app
    # =========================================================================
    def order_json(self, o: Order, role: str) -> dict:
        m = self.menu
        lines = []
        for key, name, qty, line_total in m.cart_lines(o.cart):
            item = m.item(key.partition(":")[0])
            lines.append({"name": name, "qty": qty, "total": line_total,
                          "category": item.category_id if item else ""})
        out = {
            "id": o.id, "code": o.code, "status": o.status, "lines": lines, "notes": o.notes,
            "fulfillment": o.fulfillment, "eta": o.eta_min, "created": o.created_at,
            "accepted": o.accepted_at, "ready": o.ready_at, "out": o.out_at, "done": o.done_at,
            "rider_id": o.rider_id, "rider_name": o.rider_name, "rating": o.rating,
            "scheduled_for": o.scheduled_for,
        }
        if role == KITCHEN:
            return out
        out.update(customer=o.customer_name, user_id=o.user_id, address=o.address, phone=o.phone,
                   total=o.total, delivery_fee=o.delivery_fee, payment=o.payment, paid=o.paid,
                   has_receipt=bool(o.receipt_file), lat=o.lat, lon=o.lon, discount=o.discount, promo=o.promo,
                   rider_rating=o.rider_rating, blocked=str(o.user_id) in self.blocked)
        if role in MANAGERS:
            out["drop_code"] = o.drop_code
        if o.lat is not None and self.shop_location:
            out["km_from_shop"] = round(distance_km(self.shop_location, (o.lat, o.lon)), 1)
        return out

    def day_start(self) -> float:
        offset = self.cfg.tz_offset_hours * 3600
        return (time.time() + offset) // 86400 * 86400 - offset

    def board(self, user_id: int, role: str) -> dict:
        orders = self.store.board_orders(since=self.day_start())
        today = [o for o in orders if o.created_at >= self.day_start()]
        if role == RIDER:
            orders = [o for o in orders if o.is_delivery and (
                o.rider_id == user_id or (o.rider_id is None and o.status in (db.ACCEPTED, db.READY)))]
        elif role == KITCHEN:
            orders = [o for o in orders if o.status in (db.ACCEPTED, db.READY) or
                      (o.status in (db.OUT_FOR_DELIVERY, db.DELIVERED) and o.ready_at
                       and time.time() - o.ready_at < 3600)]
        shop = self.shop_location
        data = {"role": role, "orders": [self.order_json(o, role) for o in orders],
                "shop_open": self.shop_open, "now": time.time(),
                "shop": {"lat": shop[0], "lon": shop[1]} if shop else None}
        good = [o for o in today if o.status != db.REJECTED]
        if role in MANAGERS:
            data["stats"] = {
                "orders": len(good), "sales": sum(o.total for o in good),
                "cash_open": sum(o.total for o in good if o.payment == "cash" and o.status != db.DELIVERED),
                "new": sum(1 for o in orders if o.status == db.NEW),
            }
            data["riders"] = [{"id": m["user_id"], "name": m["name"] or "Rider", "phone": m.get("phone") or "",
                               "busy": sum(1 for o in orders if o.rider_id == m["user_id"]
                                           and o.status in db.ACTIVE_STATUSES),
                               "pos": self.rider_position(m["user_id"], max_age=6 * 3600),
                               "on_duty": bool(m.get("on_duty", 1)), "cash": self.cash_in_hand(m["user_id"]),
                               "vehicle": m.get("vehicle") or "", "plate": m.get("plate") or ""}
                              for m in self.team() if m["role"] == RIDER]
            data["sold_out"] = sorted(self.sold_out)
            data["applications"] = len(self.store.applications("pending"))
            data["open_info"] = self.open_info()
        if role == RIDER:
            mine = [o for o in today if o.rider_id == user_id and o.status == db.DELIVERED]
            data["stats"] = {"delivered": len(mine),
                             "cash": sum(o.total for o in mine if o.payment == "cash")}
            member = self.store.staff_member(user_id)
            data["phone"] = (member or {}).get("phone", "")
            data["on_duty"] = bool((member or {}).get("on_duty", 1))
            data["cash"] = self.cash_in_hand(user_id)
            me = self.rider_position(user_id, max_age=6 * 3600)
            data["me"] = me
            if me:
                for j in data["orders"]:
                    if j.get("lat") is not None:
                        km = distance_km((me["lat"], me["lon"]), (j["lat"], j["lon"]))
                        j["km_from_me"] = round(km, 1)
        return data

    def team_json(self, viewer_role: str) -> dict:
        return {"members": [{"id": m["user_id"], "role": m["role"], "name": m.get("name") or "",
                             "username": m.get("username") or "", "phone": m.get("phone") or "",
                             "fixed": m["user_id"] in self.cfg.owner_ids, "on_duty": bool(m.get("on_duty", 1)),
                             "vehicle": m.get("vehicle") or "", "plate": m.get("plate") or ""} for m in self.team()],
                "can_invite": [r for r in (ADMIN, KITCHEN, RIDER) if viewer_role == OWNER or r != ADMIN],
                **self.team_extra()}

    def customer_orders(self, user_id: int) -> list[dict]:
        out = []
        for o in self.store.orders_for_user(user_id, limit=3):
            if o.status in db.CLOSED_STATUSES and time.time() - (o.updated_at or o.created_at) > 3 * 3600:
                continue
            j = self.order_json(o, KITCHEN)
            j.update(total=o.total, payment=o.payment, paid=o.paid, lat=o.lat, lon=o.lon, discount=o.discount,
                     delivery_fee=o.delivery_fee, rider_rating=o.rider_rating, can_cancel=o.status == db.NEW,
                     drop_code=o.drop_code if o.status in db.ACTIVE_STATUSES else "")
            shop = self.shop_location
            j["shop"] = {"lat": shop[0], "lon": shop[1]} if shop else None
            if o.rider_id and o.status == db.OUT_FOR_DELIVERY:
                member = self.store.staff_member(o.rider_id)
                j["rider_phone"] = (member or {}).get("phone", "")
                pos = self.rider_position(o.rider_id)  # only while it's on the way to this customer
                j["rider_pos"] = pos
                j["trip"] = self.trip(o, pos)
            out.append(j)
        return out

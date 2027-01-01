"""The GREEN HOUSE team: the owner, cashiers (stored as the "admin" role), kitchen and riders.

The owner runs everything: the team, the shop settings, the menu, the map, reports. A cashier works the
orders only: accept or reject, assign riders, check receipts, move orders on, take riders' cash.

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

import asyncio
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
import rules as R
import screens
from db import Order
from i18n import tr
from watch import ANY_ORDER
from i18n_extra import t

log = logging.getLogger("greenhouse-bot")

OWNER, ADMIN, KITCHEN, RIDER = "owner", "admin", "kitchen", "rider"
OPERATOR, WAITER = "operator", "waiter"
ROLES = (OWNER, ADMIN, OPERATOR, WAITER, KITCHEN, RIDER)
ROLE_LABEL = {OWNER: "Owner", ADMIN: "Cashier", OPERATOR: "Operator", WAITER: "Waiter", KITCHEN: "Kitchen",
              RIDER: "Rider"}   # "admin" is the cashier's stored role name
MANAGERS = (OWNER, ADMIN)
CHECKERS = (*MANAGERS, OPERATOR)          # may check a transfer receipt
TAKERS = {OPERATOR: "operator", WAITER: "waiter"}   # who puts orders in for customers, and what it's called
SOURCE_LABEL = {"": "Online", "operator": "Operator", "waiter": "Waiter"}

# action -> (statuses it can start from, new status or None to keep it, roles allowed)
ACTIONS = {
    "accept": ({db.NEW}, db.ACCEPTED, MANAGERS),
    "receipt_ok": ({db.NEW, db.ACCEPTED}, None, CHECKERS),   # the transfer receipt is good: marks it paid
    # the operator opened the receipt and says it's right (inside the receipt viewer); then APPROVE passes it on
    "verify": ({db.NEW}, None, CHECKERS),
    "pass": ({db.NEW}, None, CHECKERS),   # a customer's cash order is real: the operator passes it to the cashier
    "reject": ({db.NEW, db.ACCEPTED}, db.REJECTED, CHECKERS),   # an operator only for a bad receipt
    "ready": ({db.ACCEPTED}, db.READY, (*MANAGERS, KITCHEN)),
    # once it's out and nobody picked it up, the cashier may give it to a rider by name (or free it again)
    "assign": ({db.OUT_FOR_DELIVERY}, None, MANAGERS),
    # the cashier sends a delivery out; riders see it from then on and one picks it up
    "out": ({db.READY}, db.OUT_FOR_DELIVERY, MANAGERS),
    "take": ({db.OUT_FOR_DELIVERY}, None, (RIDER,)),
    # a delivery: only its rider (with the customer's code); pickups and tables: the cashier, a waiter
    "done": ({db.READY, db.OUT_FOR_DELIVERY}, db.DELIVERED, (*MANAGERS, RIDER, WAITER)),
    "confirm": ({db.DELIVERED}, None, MANAGERS),   # the cashier confirms a delivery the rider marked delivered
    # the customer, or the operator for a phone order when the caller asks: only before the kitchen has it
    "cancel": ({db.NEW}, db.CANCELLED, ("customer", OPERATOR)),
}
# the old staff-group button names
# why an order was rejected: quick picks (translated for the customer) or the admin's own words
REJECT_REASONS = ("pay_none", "pay_amount", "receipt_bad", "sold_out", "too_far", "busy", "closing")
REJECT_REASON_MAX = 200


def clean_reject_reason(raw) -> str:
    """'rr:<key>' for a preset, the admin's words (one line, trimmed), or ''."""
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    if raw.startswith("rr:"):
        return raw if raw[3:] in REJECT_REASONS else ""
    return R.hide_numbers(re.sub(r"\s+", " ", raw))[:REJECT_REASON_MAX]   # no "pay to 09..." in a reason


def reject_reason_text(reason: str, lang: str = "en") -> str:
    """The reason as the customer (or the team, in English) reads it. Plain text: escape it for HTML."""
    if reason.startswith("rr:"):
        return tr(lang, "rr_" + reason[3:]) if reason[3:] in REJECT_REASONS else ""
    return reason


GROUP_ACTIONS = {"acc": "accept", "rej": "reject", "ready": "ready", "out": "out", "done": "done"}
MAX_CODE_FAILS = 5        # wrong handover codes before the delivery is locked for the rider
ROLE_CACHE_SECONDS = 30
BOARD_CACHE_SECONDS = 2


def order_lines(menu, o: Order, base=None) -> list[tuple[str, str, int, int]]:
    """[(key, name, qty, line_total)] as the customer ordered it: the snapshot stored on the order, or for
    older orders the menu (the website menu `base` too, for dishes hidden since)."""
    items = getattr(o, "items", None)
    if items:
        out = []
        for line in items:
            try:
                out.append((str(line.get("key", "")), str(line.get("name", "")), int(line.get("qty", 0)),
                            int(line.get("total", 0))))
            except (AttributeError, TypeError, ValueError):
                continue
        if out:
            return out
    out = []
    for key, qty in o.cart.items():
        r = menu.resolve(key) or (base.resolve(key) if base is not None else None)
        if qty > 0:
            out.append((key, r[0], qty, r[1] * qty) if r else (key, key, qty, 0))
    return out


def source_line(o: Order) -> str:
    """Who put an order in, for the team: a phone order by the operator, a table order by the waiter."""
    who = escape(o.taken_by_name or SOURCE_LABEL.get(o.source, ""))
    if o.source == "operator":
        return f"📞 Phone order · taken by {who} (Operator)"
    if o.source == "waiter":
        return f"🍽 Table {escape(o.table_no)} · taken by {who} (Waiter)"
    return "📱 Online order"


def area_of(address: str) -> str:
    """Just the neighbourhood of an address (the first part), for riders who haven't taken the job."""
    first = re.split(r"[,·\n]", address or "")[0]
    first = re.sub(r"📍?\s*https?://\S+", "", first).strip()
    return first[:40] or "Pinned on the map"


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


class NeedRider(ActionError):
    """A delivery marked ready with no rider: the app asks who takes it."""


class StaffMixin:
    """Mixed into RestaurantBot (bot.py)."""

    # =========================================================================
    # who is who
    # =========================================================================
    def role_of(self, user_id: int) -> str | None:
        """Owners come only from the hosting settings (OWNER_IDS), never from the database: someone who got
        into the database, or an owner taken off OWNER_IDS, is not an owner."""
        if user_id in self.cfg.owner_ids:
            return OWNER
        cache = self.__dict__.setdefault("_roles", {})
        hit = cache.get(user_id)
        if hit and time.time() - hit[1] < ROLE_CACHE_SECONDS:
            return hit[0]
        member = self.store.staff_member(user_id)
        role = member["role"] if member and member["role"] in ROLES and member["role"] != OWNER else None
        cache[user_id] = (role, time.time())
        return role

    def forget_roles(self) -> None:
        """Call after anyone joins, leaves or changes role."""
        self.__dict__.pop("_roles", None)

    def _order_changed(self, user_id: int | None) -> None:
        """An order was saved (by anyone, anywhere): fresh boards, and wake the apps that wait for it."""
        self.forget_board()
        watch = self.__dict__.get("watch")
        if watch is not None:
            watch.changed(ANY_ORDER, *((user_id,) if user_id else ()))

    def _config_changed(self, what: str) -> None:
        """The team or a shop setting was saved (by anyone: another owner's phone, a Telegram button):
        open staff screens hear it at once and reload what they show. Customers' apps aren't woken (hundreds
        reloading in the same second would be a stampede): their next look, within half a minute, carries
        the news and they fetch the menu again, each at its own moment. An order is checked against the
        menu as it is anyway."""
        self.config_v = max(self.__dict__.get("config_v", 0) + 1, int(time.time() * 1000))
        if what == "staff":
            self.forget_roles()
        self.forget_board()
        watch = self.__dict__.get("watch")
        if watch is not None:
            watch.changed(ANY_ORDER)

    def forget_board(self) -> None:
        """Call after an order changes, so the next board shows it."""
        self.__dict__.pop("_board_cache", None)

    def _board_orders(self, since: float) -> list[Order]:
        c = self.__dict__.get("_board_cache")
        if c and c[1] == since and time.time() - c[0] < BOARD_CACHE_SECONDS:
            return c[2]
        orders = self.store.board_orders(since=since)
        self.__dict__["_board_cache"] = (time.time(), since, orders)
        return orders

    async def later(self, key, *steps) -> None:
        """Messages that follow a saved change: `steps` are (what, coroutine), sent in order.

        In the background (cfg.background_messages) this returns at once, so the customer's app or the
        staff screen gets its answer without waiting for Telegram. Steps with the same `key` (e.g.
        ("chat", order id)) still go out one after another, in the order they were asked for; different
        keys go side by side. A failing step is logged and the next one still runs."""
        if not self.cfg.background_messages:
            for what, coro in steps:
                await self._quietly(coro, what)
            return
        chains = self.__dict__.setdefault("_chains", {})
        before = chains.get(key)

        async def run():
            if before is not None:
                await asyncio.wait([before])
            for what, coro in steps:
                await self._quietly(coro, what)
        task = asyncio.get_running_loop().create_task(run())
        chains[key] = task
        task.add_done_callback(lambda t: chains.pop(key, None) if chains.get(key) is t else None)

    async def settle(self, timeout: float = 30) -> None:
        """Wait until the background messages have gone out (at shutdown, and in tests)."""
        chains = self.__dict__.get("_chains", {})
        end = asyncio.get_running_loop().time() + timeout
        while chains and asyncio.get_running_loop().time() < end:
            await asyncio.wait(list(chains.values()), timeout=max(0.1, end - asyncio.get_running_loop().time()))

    async def _quietly(self, coro, what: str) -> None:
        """A message after the change is saved: if it fails, log it and carry on with the next one."""
        try:
            await coro
        except Exception:
            log.exception("could not send the %s", what)

    def cook_at(self, o: Order) -> float | None:
        """When the kitchen should start on an order for later."""
        if not o.scheduled_for:
            return None
        prep = o.eta_min or (self.menu.restaurant.prep_times[-1] if self.menu.restaurant.prep_times else 30)
        return o.scheduled_for - (prep + 20) * 60

    def waiting_to_cook(self, o: Order, now: float | None = None) -> bool:
        at = self.cook_at(o)
        return bool(at) and (now or time.time()) < at

    def team(self) -> list[dict]:
        """Everyone on the team, owners from OWNER_IDS included."""
        people = {m["user_id"]: m for m in self.store.list_staff()
                  if m["role"] != OWNER or m["user_id"] in self.cfg.owner_ids}
        for uid in self.cfg.owner_ids:
            people.setdefault(uid, {"user_id": uid, "role": OWNER, "name": "", "username": "", "phone": ""})
            people[uid]["role"] = OWNER
        return sorted(people.values(), key=lambda m: (ROLES.index(m["role"]) if m["role"] in ROLES else 9,
                                                      m.get("added_at") or 0))

    def ids_with_role(self, *roles: str) -> list[int]:
        return [m["user_id"] for m in self.team() if m["role"] in roles]

    def operators(self) -> list[int]:
        return self.ids_with_role(OPERATOR)

    @staticmethod
    def unchecked(o: Order) -> bool:
        """A transfer order whose payment nobody has confirmed yet."""
        return o.status == db.NEW and o.payment.startswith("transfer") and not o.paid

    @staticmethod
    def cash_to_pass(o: Order) -> bool:
        """A cash order a customer placed themselves, that the operator hasn't passed on yet. (Orders the team
        takes, on the phone or at a table, need no second look.)"""
        return o.status == db.NEW and o.payment == "cash" and o.source == "" and not o.receipt_ok_at

    def to_check(self, o: Order) -> bool:
        """The operator looks at it before the cashier: a transfer's receipt, a customer's cash order."""
        return self.unchecked(o) or self.cash_to_pass(o)

    def with_operator(self, o: Order) -> bool:
        """The operator checks it first, always: the cashier gets it only once it's approved. (Only a team with
        no operator at all leaves it to the cashier.)"""
        return self.to_check(o) and bool(self.operators())

    # ---- who has opened / verified which receipt (in memory: after a restart the operator verifies again) ----
    @property
    def _receipt_marks(self) -> dict[int, dict[int, str]]:
        return self.__dict__.setdefault("_receipt_marks_d", {})

    def receipt_mark(self, order_id: int, user_id: int) -> str:
        """"" (not opened), "opened" (the receipt was shown to them) or "verified" (they tapped VERIFIED)."""
        return self._receipt_marks.get(order_id, {}).get(user_id, "")

    def _mark_receipt(self, order_id: int, user_id: int, mark: str) -> None:
        marks = self._receipt_marks
        if order_id not in marks and len(marks) >= 2000:
            marks.pop(next(iter(marks)))   # the oldest: long since checked
        if mark == "opened" and marks.get(order_id, {}).get(user_id) == "verified":
            return
        marks.setdefault(order_id, {})[user_id] = mark

    def receipt_opened(self, order_id: int, user_id: int) -> None:
        """The receipt was sent to this staff member's screen."""
        self._mark_receipt(order_id, user_id, "opened")

    def receipt_replaced(self, order_id: int) -> None:
        """A new receipt on the order: whoever looked at the old one looks again."""
        self._receipt_marks.pop(order_id, None)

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
                           rider_id: int | None = None, from_group: bool = False, code: str | None = None,
                           reason: str | None = None, from_chat: bool = False) -> Order:
        """Apply a staff action and tell everyone who needs to know. Raises ActionError.
        `from_chat`: a button in a Telegram chat (group or DM), where an app receipt isn't shown."""
        role = actor.get("role")
        lang = self.lang_for(actor["id"]) if role == "customer" else "en"
        if action not in ACTIONS:
            raise ActionError("Unknown action.")
        o = self.store.get_order(order_id)
        if o is None or (role == "customer" and o.user_id != actor["id"]):
            raise ActionError(t(lang, "order_not_found") if role == "customer" else "Order not found.")
        allowed_from, new_status, roles = ACTIONS[action]
        if role not in roles:
            raise ActionError("Your role can't do that.")
        if action == "cancel" and role == OPERATOR and o.source != "operator":
            raise ActionError("Operators cancel only phone orders. Ask the cashier.")
        if o.status not in allowed_from:
            if action == "cancel" and role == OPERATOR:
                raise ActionError(f"{o.code} is in the kitchen already: ask the cashier to stop it.")
            if action == "cancel":
                raise ActionError(t(lang, "cant_cancel", phone=self.menu.restaurant.phone))
            raise ActionError(f"Order {o.code} is already {screens.STATUS_LABEL[o.status].lower()}.")
        if action in ("assign", "take", "out", "confirm") and not o.is_delivery:
            raise ActionError("That's a pickup order." if not o.is_dinein else "That's a table order.")
        transfer = o.payment.startswith("transfer")
        if action == "verify":
            if not (transfer and not o.paid and o.receipt_file):
                raise ActionError(f"{o.code} has no receipt to verify.")
            if not self.receipt_mark(o.id, actor["id"]):
                raise ActionError("Open the receipt first, check it, then tap VERIFIED.")
            self._mark_receipt(o.id, actor["id"], "verified")
            self._order_changed(None)   # their board shows it verified (boards are kept until something changes)
            return o
        if action == "receipt_ok" and role == OPERATOR and self.receipt_mark(o.id, actor["id"]) != "verified":
            # the operator must look at the receipt before the cashier gets the order
            raise ActionError("Verify the receipt first: open it, check it, and tap VERIFIED.")
        if action == "receipt_ok":
            if not transfer:
                raise ActionError("This order isn't paid by transfer.")
            if o.paid:
                raise ActionError(f"The receipt for {o.code} was already checked"
                                  + (f" by {o.receipt_ok_by}." if o.receipt_ok_by else "."))
            if not o.receipt_file:
                raise ActionError("There's no receipt on this order yet.")
        if action == "pass" and not self.cash_to_pass(o):
            if o.payment != "cash" or o.source:
                raise ActionError("Only a customer's cash order is passed on like this.")
            raise ActionError(f"{o.code} was already passed to the cashier"
                              + (f" by {o.receipt_ok_by}." if o.receipt_ok_by else "."))
        if action == "reject" and role == OPERATOR and not self.to_check(o):
            raise ActionError("Operators reject only orders they're checking. Ask the cashier.")
        if action == "done" and role == WAITER and not (o.is_dinein and o.source == "waiter"):
            raise ActionError("Waiters only mark table orders as served.")
        if action == "done" and role in MANAGERS and o.is_delivery and not self.may_finish_delivery(o, role):
            raise ActionError(f"Only the rider marks {o.code} delivered, with the customer's code. "
                              "You confirm it once they have.")
        if action == "confirm" and o.confirmed_by:
            raise ActionError(f"{o.code} was already confirmed by {o.confirmed_by}.")
        if role == ADMIN and action in ("accept", "receipt_ok", "pass") and self.with_operator(o):
            # the operator checks every transfer receipt and customer cash order first; then it's the cashier's
            raise ActionError(f"The operator is checking {o.code}. It comes to you once it's approved.")
        if action == "accept" and transfer and not o.paid and not o.receipt_file:
            # a phone order paid by transfer: accepting would mark it paid with nothing to check
            raise ActionError(f"{o.code} has no receipt yet. Add the caller's screenshot first, then check it.")
        if (action == "accept" and from_chat and (not o.receipt_file or o.receipt_file == db.APP_RECEIPT)
                and not o.paid and o.payment.startswith("transfer")):
            # accepting marks it paid: only on the board, where the receipt is shown
            raise ActionError("Check the receipt on the order board first, and accept it there.")
        if role == RIDER:
            await self._rider_may(o, action, actor, from_group, code)

        now = time.time()
        fields: dict = {}
        if new_status:
            fields["status"] = new_status
        if action == "accept":
            fields["eta_min"] = eta if eta and 0 < eta <= 240 else self.menu.restaurant.prep_times[0]
            fields["accepted_at"] = now
            if transfer and not o.paid:
                fields["paid"] = 1  # accepting a transfer order means the receipt was checked
                fields["receipt_ok_by"] = actor.get("name") or ROLE_LABEL.get(role, "")
                fields["receipt_ok_at"] = now
        elif action == "receipt_ok":
            fields.update(paid=1, receipt_ok_by=actor.get("name") or ROLE_LABEL.get(role, ""), receipt_ok_at=now)
        elif action == "pass":   # (not paid: the cash comes with the rider or at the counter)
            fields.update(receipt_ok_by=actor.get("name") or ROLE_LABEL.get(role, ""), receipt_ok_at=now)
        elif action == "reject":
            fields["reject_reason"] = clean_reject_reason(reason)
        elif action == "ready":
            fields["ready_at"] = now
        elif action == "out":
            fields["out_at"] = now
            if o.rider_id:   # (one set earlier) out means open: every rider on duty sees it and one picks it
                fields.update(rider_id=None, rider_name="")
        elif action == "done":
            fields["done_at"] = now
            if role in MANAGERS and o.is_delivery:   # the manager finished it themselves: nothing to confirm
                fields.update(confirmed_by=actor.get("name") or ROLE_LABEL.get(role, ""), confirmed_at=now)
        elif action == "confirm":
            fields.update(confirmed_by=actor.get("name") or ROLE_LABEL.get(role, ""), confirmed_at=now)
        elif action == "take":
            fields.update(rider_id=actor["id"], rider_name=actor.get("name") or "Rider")
        elif action == "assign":
            if rider_id is None:
                fields.update(rider_id=None, rider_name="")
            else:
                member = self.store.staff_member(rider_id)
                if not member or member["role"] != RIDER:
                    raise ActionError("That person isn't a rider.")
                fields.update(rider_id=rider_id, rider_name=member["name"] or "Rider")

        previous_rider = o.rider_id
        # only if nobody changed it meanwhile (two taps, two riders, two admins): first one wins.
        # With rider_id the store also checks the order is free or already this rider's.
        statuses = (o.status,)
        if "rider_id" in fields:
            new_rider = fields.pop("rider_id")
            if action == "assign" and previous_rider and new_rider != previous_rider:
                if self.store.update_order_if(o.id, statuses, rider_id=None) is None:  # off the old rider first
                    raise ActionError("Someone else already did that. The board is up to date now.")
            fields["rider_id"] = new_rider
        changed = self.store.update_order_if(o.id, statuses, **fields)
        if changed is None:
            now_o = self.store.get_order(o.id)
            if action == "take" and now_o and now_o.rider_id and now_o.rider_id != actor["id"]:
                raise ActionError(f"Too late, {now_o.rider_name or 'another rider'} took {o.code}.")
            raise ActionError("Someone else already did that. The board is up to date now.")
        o = changed
        self.forget_board()
        ctx = self.ctx
        # the change is saved: from here on, one message failing must not stop the others
        # people first (the customer, the team), each order's messages in order; the group log on its own
        # line, since Telegram lets a bot post only 20 messages a minute into a group
        steps = [("customer update", self.notify_customer(ctx, o))] if new_status and o.has_chat else []
        if action == "receipt_ok" and o.has_chat and o.status == db.NEW:
            steps.append(("payment confirmed", self.tell_payment_checked(ctx, o)))
        steps.append(("team messages", self.notify_team(ctx, o, action, actor, previous_rider)))
        await self.later(("chat", o.id), *steps)
        await self.later_card(ctx, o)
        return o

    def may_finish_delivery(self, o: Order, role: str | None) -> bool:
        """The cashier or owner may mark a delivery delivered themselves only when its rider can't: the
        customer's code got locked after wrong tries, nobody on the team is a rider (the shop delivers), or
        (the owner only) a delivery nobody picked up."""
        if (o.code_fails or 0) >= MAX_CODE_FAILS or not self.ids_with_role(RIDER):
            return True
        return role == OWNER and o.rider_id is None and o.status == db.OUT_FOR_DELIVERY

    async def _rider_may(self, o: Order, action: str, actor: dict, from_group: bool, code: str | None) -> None:
        """A rider only works their own deliveries, on duty, and finishes them with the customer's code."""
        me = actor["id"]
        if action == "take":
            member = self.store.staff_member(me) or {}
            if not member.get("on_duty", 1):
                raise ActionError("Switch On duty first, then take the job.")
            if o.rider_id and o.rider_id != me:
                raise ActionError(f"Too late, {o.rider_name or 'another rider'} took {o.code}.")
        if action == "done":
            if from_group:
                raise ActionError("Enter the customer's code in the staff app to finish the delivery.")
            if o.rider_id != me:
                raise ActionError("This delivery belongs to another rider.")
            if o.is_delivery and o.drop_code:
                await self._check_code(o, actor, code)

    async def _check_code(self, o: Order, actor: dict, code: str | None) -> None:
        if (getattr(o, "code_fails", 0) or 0) >= MAX_CODE_FAILS:
            raise ActionError("Too many wrong codes. Call the manager: they can finish this delivery.")
        if not code:
            raise ActionError("Ask the customer for the 4-digit code from their app or chat.")
        if code.strip() == o.drop_code:
            return
        fails = self.store.bump_code_fail(o.id)
        if fails >= MAX_CODE_FAILS:
            if fails == MAX_CODE_FAILS:  # tell the managers once
                await self._quietly(self.dm(
                    self.ctx, self.ids_with_role(*MANAGERS),
                    f"🔐⚠️ {escape(actor.get('name') or 'A rider')} typed a wrong handover code {fails} times for "
                    f"<b>{o.code}</b>. The code is locked: call them and the customer, then mark it delivered "
                    "in the app.", self.staff_app_button()), "code lock alert")
            raise ActionError("That code doesn't match, and that was the last try. Call the manager to finish "
                              "this delivery.")
        raise ActionError("That code doesn't match. Ask the customer to check it, or call the cashier.")

    async def offer_job(self, ctx, o: Order, head: str, skip: int | None = None) -> None:
        """A delivery that needs a rider: to everyone on duty, or a warning to the admins if nobody is."""
        riders = self.riders_on_duty()
        if riders:  # just the area until someone takes it
            await self.dm(ctx, riders, f"{head}\n{self._brief(o, area_only=True)}", self.rider_job_buttons(o),
                          skip=skip)
        else:
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"⚠️ No rider is on duty for <b>{o.code}</b>. Assign one in the app, or deliver it yourself.",
                          self.staff_app_button("📋 Assign a rider"), skip=skip)

    async def later_card(self, ctx, o: Order) -> None:
        """Update the order's card in the staff group soon. Only the newest update of a card is sent:
        at a rush, older ones still waiting for their turn are skipped."""
        cards = self.__dict__.setdefault("_card_gen", {})
        cards[o.id] = gen = cards.get(o.id, 0) + 1
        await self.later(("group", o.id), ("staff group card", self.refresh_group_card(ctx, o, gen)))

    async def refresh_group_card(self, ctx, o: Order, gen: int | None = None) -> None:
        cards = self.__dict__.get("_card_gen", {})
        if gen is not None:
            if cards.get(o.id) != gen:
                return                      # a newer update of this card is on its way
            cards.pop(o.id, None)
        o = self.store.get_order(o.id) or o   # as it is now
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

    async def dm(self, ctx, user_ids, text: str, kb: Kb | None = None, skip: int | None = None) -> int:
        """Message team members privately; returns how many got it."""
        sent = 0
        for uid in dict.fromkeys(user_ids):
            if uid == skip:
                continue
            try:
                await ctx.bot.send_message(uid, text, reply_markup=kb)
                sent += 1
            except TelegramError as e:  # they never opened the bot, or blocked it
                log.info("could not message team member %s: %s", uid, e)
        return sent

    def _brief(self, o: Order, area_only: bool = False, kitchen: bool = False) -> str:
        """One order in a message. For the kitchen: no money and no address (only how it leaves)."""
        items = ", ".join(f"{q}× {escape(n)}" for _, n, q, _ in order_lines(self.menu, o, self.source.menu))
        if len(items) > 1500:
            items = items[:1500] + "…"
        address = area_of(o.address) if area_only else o.address
        where = ("🛵 Delivery" if kitchen and o.is_delivery else f"🛵 {escape(address)}" if o.is_delivery else
                 f"🍽 Table {escape(o.table_no)}" if o.is_dinein else "🏃 Pickup")
        notes = f"\n🔴 <b>{escape(o.notes.upper())}</b>" if o.notes else ""
        by = f"\n{source_line(o)}" if o.source else ""
        head = f"<b>{o.code}</b>" if kitchen else f"<b>{o.code}</b> · {self.menu.money(o.total)}"
        return f"{head}\n{items}{notes}\n{where}{by}"

    def rider_job_buttons(self, o: Order) -> Kb:
        rows = [[Btn("🛵 Take this delivery", callback_data=f"r:take:{o.id}")]]
        app = self.staff_app_button("📋 Open my jobs")
        return Kb(rows + (app.inline_keyboard if app else []))

    async def notify_new_order(self, ctx, o: Order) -> None:
        """A new order: the admins get it in private, with quick accept buttons. A transfer order goes to the
        operators first: the cashier hears about it once it is approved."""
        self.forget_board()
        if self.with_operator(o):
            if self.cash_to_pass(o):
                await self.dm(ctx, self.operators(), f"💵 <b>New cash order to check</b> · {o.code} · "
                              f"{self.menu.money(o.total)}\n{self._brief(o)}\nCheck it (call the customer if it looks "
                              "wrong), then pass it to the cashier.", self.staff_app_button("📋 Check the order"))
            elif o.receipt_file:
                await self.dm(ctx, self.operators(), f"🧾 <b>New order to check</b> · {o.code} · "
                              f"{self.menu.money(o.total)} ({escape(o.payment.partition(':')[2] or 'transfer')})\n"
                              "Check the receipt, then approve it for the cashier.",
                              self.staff_app_button("🧾 Check the receipt"), skip=o.taken_by)
            return
        managers = self.ids_with_role(*MANAGERS)
        if not managers:
            return
        check_receipt = o.payment.startswith("transfer") and not o.paid
        pay = "💵 Cash" if o.payment == "cash" else (
            f"📱 {escape(o.payment.partition(':')[2] or 'Transfer')} — check the receipt" if
            o.payment.startswith("transfer") else "💳 Paid")
        app = self.staff_app_button("🧾 Check the receipt and accept" if check_receipt else "📋 Open the order board")
        # an unpaid transfer is accepted on the board, where the receipt is: no quick accept without seeing it
        rows = [] if check_receipt and app else list(screens.kitchen_buttons(self.menu, o).inline_keyboard)
        if app:
            rows += app.inline_keyboard
        # (an order to check gets here only when the team has no operator: then the cashier checks it)
        await self.dm(ctx, managers, f"🔔 <b>New order</b> {self._brief(o)}\n{pay}", Kb(rows))

    async def notify_team(self, ctx, o: Order, action: str, actor: dict, previous_rider: int | None) -> None:
        me = actor.get("id")
        jobs = self.staff_app_button("📋 Open my jobs")
        await self._quietly(self._tell_taker(ctx, o, action, me), "taker update")
        if action == "pass":
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"✅ <b>Passed</b> by {escape(actor.get('name') or 'the operator')}"
                          f": cash order checked.\n🔔 {self._brief(o)}\n💵 Cash: collect {self.menu.money(o.total)}\n"
                          "Accept it now.", self.kitchen_buttons_for(o), skip=me)
            return
        if action == "receipt_ok":
            if o.status == db.NEW:   # approved: now it's the cashier's, with the quick accept buttons
                await self.dm(ctx, self.ids_with_role(*MANAGERS), f"✅ <b>Approved</b> by {escape(actor.get('name') or 'the operator')}"
                              f": payment received.\n🔔 {self._brief(o)}\nAccept it now.", self.kitchen_buttons_for(o), skip=me)
            else:
                await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🧾✅ {escape(actor.get('name') or 'The operator')} "
                              f"checked the receipt for <b>{o.code}</b> ({self.menu.money(o.total)}).",
                              self.staff_app_button(), skip=me)
            return
        if action == "accept":
            later = self.waiting_to_cook(o)
            when = f"for <b>{self.when_text(o.scheduled_for)}</b>" if later else f"ready in {o.eta_min} min"
            await self._quietly(self.dm(ctx, self.ids_with_role(KITCHEN), f"👨‍🍳 <b>New ticket</b> · {when}\n"
                                        f"{self._brief(o, kitchen=True)}", self.staff_app_button("🍳 Open kitchen tickets"),
                                        skip=me), "kitchen ticket")
        elif action == "ready" and o.is_delivery:
            pass   # the cashier sends it out; the riders hear of it then
        elif action == "ready" and o.is_dinein:
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🍽 <b>{o.code}</b> for table {escape(o.table_no)} "
                          "is ready to serve.", skip=me)
        elif action == "ready":
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🍔 <b>{o.code}</b> is ready for pickup.", skip=me)
        if action == "done":
            await self._quietly(self._tell_done(ctx, o, actor, me), "delivered note")
        if action == "out":   # open to every rider on duty: the first to tap takes it
            await self._quietly(self.offer_job(ctx, o, "🛵 <b>Out for delivery: who takes it?</b>", skip=me), "job offer")
        elif action == "take":
            await self.dm(ctx, self.ids_with_role(*MANAGERS), f"🛵 {escape(o.rider_name)} took <b>{o.code}</b>.",
                          skip=me)
            if o.has_chat:   # the customer: who is bringing it, and their number
                await self._quietly(self.tell_rider_coming(ctx, o), "rider coming")
            await self._ask_live_location(ctx, o, jobs)
        elif action in ("reject", "cancel"):
            await self._tell_stop(ctx, o, action, me)
        elif action == "assign":
            if o.rider_id and o.rider_id != previous_rider:
                await self.dm(ctx, [o.rider_id], f"🛵 <b>You have a delivery</b>\n{self._brief(o)}", jobs, skip=me)
            if previous_rider and previous_rider != o.rider_id:
                if o.rider_id:
                    await self.dm(ctx, [previous_rider], f"↩️ {o.code} was given to another rider.", skip=me)
                else:
                    await self.dm(ctx, [previous_rider], f"↩️ You were taken off <b>{o.code}</b>. "
                                                         "Please don't pick it up.", skip=me)
                    if o.status == db.OUT_FOR_DELIVERY:   # sent out already: the riders on duty pick it up
                        await self.offer_job(ctx, o, "🛵 <b>Out for delivery: who takes it?</b>", skip=previous_rider)

    async def _ask_live_location(self, ctx, o: Order, jobs) -> None:
        loc = self.store.rider_location(o.rider_id)
        if not self.live_until(o.rider_id) and (not loc or loc.get("source") != "telegram"
                                                 or time.time() - loc["at"] > 120):
            await self.dm(ctx, [o.rider_id],
                          f"🛵 <b>{o.code}</b>: on your way!\n\n📍 So the customer can follow you on the map, share "
                          "your <b>live location</b> with me: tap 📎 → <b>Location</b> → <b>Share My Live Location</b> "
                          "→ <b>8 hours</b> (once covers your whole shift). It keeps working while your phone is in your pocket.", jobs)

    async def _tell_done(self, ctx, o: Order, actor: dict, me: int | None) -> None:
        """Finished (delivered, picked up, served): the cashier and the owner hear it, with who did it and the
        money, so the order is closed for everyone at once (the customer has their own message)."""
        who = escape(actor.get("name") or ROLE_LABEL.get(self.role_of(me) or "", "") or "the team")
        money = self.menu.money(o.total)
        if o.is_delivery:
            rider = escape(o.rider_name or actor.get("name") or "the rider")
            pay = f"💵 {money} cash: {rider} brings it in" if o.payment == "cash" and not o.paid else f"💳 {money}, paid"
            text = f"✅ <b>{o.code}</b> delivered by {rider}.\n{pay}"
        elif o.is_dinein:
            text = f"🍽 <b>{o.code}</b> for table {escape(o.table_no)} was served by {who}. {money}"
        else:
            text = f"✅ <b>{o.code}</b> was picked up. {money}"
        await self.dm(ctx, self.ids_with_role(*MANAGERS), text, skip=me)

    async def _tell_taker(self, ctx, o: Order, action: str, me: int | None) -> None:
        """The operator or waiter who took an order hears when it's ready or turned down."""
        if not o.taken_by or o.taken_by == me or self.role_of(o.taken_by) not in (*TAKERS, *MANAGERS):
            return   # (not to someone who has left the team)
        if action == "ready":
            text = (f"🍽 <b>{o.code}</b> for table {escape(o.table_no)} is ready. Please serve it." if o.is_dinein else
                    f"🍔 <b>{o.code}</b> ({escape(o.customer_name)}) is ready"
                    + ((f", {escape(o.rider_name or 'the rider')} is on it." if o.rider_id else ", waiting for a rider.")
                       if o.is_delivery else " for pickup."))
        elif action == "reject":
            why = reject_reason_text(o.reject_reason)
            text = (f"❌ <b>{o.code}</b> ({escape(o.customer_name)}) was rejected"
                    + (f": {escape(why)}" if why else ".") + " Please tell the customer.")
        elif action == "done":
            text = f"✅ <b>{o.code}</b> ({escape(o.customer_name)}) was " + (
                f"delivered by {escape(o.rider_name or 'the rider')}." if o.is_delivery else
                "served." if o.is_dinein else "picked up.")
        elif action == "receipt_ok" and o.source == "operator":
            return
        else:
            return
        await self.dm(ctx, [o.taken_by], text, self.staff_app_button("📋 Open my orders"))

    async def _tell_stop(self, ctx, o: Order, action: str, me: int | None) -> None:
        """A rejected or cancelled order: stop the kitchen and the rider; a paid one needs a refund."""
        phone = o.source == "operator"
        word = "rejected" if action == "reject" else "cancelled (the caller asked)" if phone else "cancelled by the customer"
        if o.accepted_at:
            await self._quietly(self.dm(ctx, self.ids_with_role(KITCHEN), f"❌ <b>{o.code}</b> was {word}. "
                                        "Stop cooking it.", skip=me), "kitchen stop")
        if o.rider_id:
            await self._quietly(self.dm(ctx, [o.rider_id], f"❌ <b>{o.code}</b> was {word}. Don't pick it up.",
                                        skip=me), "rider stop")
        paid = o.paid or o.payment in ("card", "chapa")   # a transfer is paid only once its receipt was checked
        if action == "cancel" and phone:
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"🚫 Phone order <b>{o.code}</b> ({self.menu.money(o.total)}) was cancelled by the operator: "
                          "the caller asked." + (" ⚠️ It was paid: please refund." if paid else ""), skip=me)
        elif action == "cancel":
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"🚫 The customer cancelled <b>{o.code}</b> ({self.menu.money(o.total)})."
                          + (" ⚠️ They already paid: please refund." if paid else ""))
        elif paid:
            await self.dm(ctx, self.ids_with_role(*MANAGERS),
                          f"💸 <b>{o.code}</b> was rejected, but the customer already paid "
                          f"({self.menu.money(o.total)}, {escape(o.payment.partition(':')[2] or o.payment)}). "
                          "Please refund them.")

    # =========================================================================
    # buttons in private messages and in the staff group
    # =========================================================================
    async def on_staff_button(self, update: Update, ctx) -> None:
        """k:<action>:<order>[:<minutes>] (staff group or admin DM) and r:take:<order> (rider DM)."""
        q = update.callback_query
        parts = (q.data or "").split(":")
        if len(parts) < 3 or not parts[2].isdigit() or len(parts[2]) > 12:
            return await q.answer()
        user = q.from_user
        in_group = isinstance(q.message, Message) and q.message.chat.id == self.cfg.kitchen_chat_id \
            and q.message.chat.type != "private"
        role = self.role_of(user.id)
        if role is None:  # in the staff group too: being in the group isn't being on the team
            return await q.answer("Only the GREEN HOUSE team can do this.", show_alert=True)
        action = "take" if parts[0] == "r" else GROUP_ACTIONS.get(parts[1])
        if action is None:
            return await q.answer()
        actor = {"id": user.id, "role": role, "name": self.staff_name(user.id, user.first_name)}
        eta = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() and len(parts[3]) < 4 else None
        try:
            o = await self.change_order(int(parts[2]), action, actor, eta=eta, from_group=in_group, from_chat=True)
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
        # how long the rider's Telegram live location lasts (it keeps going with the phone in a pocket);
        # an update without live_period means they stopped sharing
        live = self.live_locations
        if loc.live_period and msg.date:
            period = loc.live_period
            until = msg.date.timestamp() + (period.total_seconds() if hasattr(period, "total_seconds") else period)
            if live.get(str(user.id)) != until:
                live[str(user.id)] = until
                self._save_json("rider_live", live)
        elif update.edited_message and str(user.id) in live:
            live.pop(str(user.id))
            self._save_json("rider_live", live)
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

    @property
    def live_locations(self) -> dict:
        return self._json_setting("rider_live", {})

    def live_until(self, rider_id: int) -> float | None:
        """When the rider's Telegram live location stops (None: not sharing one)."""
        until = self.live_locations.get(str(rider_id))
        return until if until and until > time.time() else None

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

    def rider_leave_problem(self, rider_id: int) -> str | None:
        """Why a rider can't be taken off the team right now, or None."""
        name = self.staff_name(rider_id, "This rider")
        out = [o.code for o in self.active_jobs(rider_id) if o.status == db.OUT_FOR_DELIVERY]
        if out:
            return f"{name} is out delivering {', '.join(out)}. Remove them once it's delivered."
        cash = self.cash_in_hand(rider_id)
        if cash["amount"]:
            return (f"{name} still holds {self.menu.money(cash['amount'])} in cash ({cash['orders']} orders). "
                    "Confirm the handover first.")
        return None

    async def release_rider_jobs(self, rider_id: int) -> None:
        """A rider left the team: their jobs that haven't left the shop are nobody's again (the riders on duty
        see them once the cashier sends them out)."""
        ctx = self.ctx
        for o in self.active_jobs(rider_id):
            if o.status not in (db.NEW, db.ACCEPTED, db.READY):
                continue
            now_o = self.store.get_order(o.id)   # (fresh: the cashier may have given it to someone else meanwhile)
            if now_o is None or now_o.rider_id != rider_id:
                continue
            o = self.store.update_order_if(o.id, (now_o.status,), rider_id=None, rider_name="")
            if o is None:
                continue
            self.forget_board()
            await self.later_card(ctx, o)

    def staff_name(self, user_id: int, fallback: str = "") -> str:
        member = self.store.staff_member(user_id)
        return (member and member["name"]) or fallback or "Team"

    # =========================================================================
    # joining the team
    # =========================================================================
    def invite_link(self, code: str) -> str:
        # opens the Mini App straight away (the bot's main Mini App); the app redeems the code and shows the
        # new member their own dashboard. Older t.me/<bot>?start=join-<code> links still work in the chat.
        return f"https://t.me/{self.app.bot.username}?startapp=join-{code}"

    JOBS = {ADMIN: "You'll get every new order here. Run the orders from the app: accept, assign riders, check receipts.",
            OPERATOR: "You take orders on the phone: open the app, add the dishes, enter the caller's details and "
                      "send it to the cashier. You also check the payment receipts of every order.",
            WAITER: "You take orders at the tables: open the app, pick the table, add the dishes and send it. "
                    "You'll hear here when it's ready to serve.",
            KITCHEN: "Accepted orders come to you as tickets. Tap Ready when the food is done.",
            RIDER: "When the cashier sends an order out for delivery, it comes to you here. Tap “Take” to pick it "
                   "up, then mark it delivered with the customer's code.",
            OWNER: "You can run everything from the app."}

    def redeem_invite(self, user: dict, code: str, phone: str = "") -> str | None:
        """Put this Telegram user on the team with the invite's role, once. None if the link is no good."""
        code = (code or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{6,40}", code):
            return None
        uid = int(user["id"])
        current = self.role_of(uid)
        problem = self.rider_leave_problem(uid) if current == RIDER else None
        if problem:   # a rider changing job: finish the delivery and hand over the cash first
            raise ValueError(problem.replace("Remove them once", "Open the link again once").replace(
                "Confirm the handover first.", "Hand it over to the cashier, then open the link again."))
        role = self.store.use_invite(code, uid)
        if role is None:
            return None
        if current == OWNER:
            role = OWNER
        name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or "Team member"
        self.store.add_staff(uid, role, name, user.get("username") or "")
        self.forget_roles()
        if current == RIDER and role != RIDER:   # their deliveries that haven't left go to the other riders
            self.app.create_task(self._quietly(self.release_rider_jobs(uid), "release jobs"))
        if phone:
            self.store.set_staff_phone(uid, phone)
        return role

    async def welcome_member(self, ctx, user: dict, role: str, chat_id: int | None = None) -> None:
        name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or "Team member"
        text = (f"💚 Welcome to the GREEN HOUSE team, {escape(user.get('first_name') or name)}!\n"
                f"Your role: <b>{ROLE_LABEL[role]}</b>.\n\n{self.JOBS[role]}")
        try:
            await ctx.bot.send_message(chat_id or user["id"], text, parse_mode="HTML",
                                       reply_markup=self.staff_app_button("📋 Open my dashboard"))
        except Exception:  # noqa: BLE001 - joined from the app before ever writing to the bot: nothing to send to
            log.info("team welcome not delivered to %s", user["id"])
        await self.dm(ctx, self.ids_with_role(*MANAGERS),
                      f"👋 {escape(name)} joined the team as <b>{ROLE_LABEL[role]}</b>.", skip=user["id"])

    async def join_team(self, update: Update, ctx, code: str) -> None:
        user = update.effective_user
        s = self.session(update)
        try:
            role = self.redeem_invite(user.to_dict(), code, s.phone)
        except ValueError as e:
            await update.effective_message.reply_text(str(e))
            return
        if role is None:
            await update.effective_message.reply_text(
                "That invite link has expired or was already used. Ask the manager for a new one.")
            return
        await self.welcome_member(ctx, user.to_dict(), role, update.effective_chat.id)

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
        kb = self.staff_app_button("📋 Open my dashboard")
        role = self.role_of(update.effective_user.id)
        await update.effective_message.reply_text(
            f"📋 Your GREEN HOUSE dashboard ({ROLE_LABEL[role]}). Tap 🍔 inside it for the customer menu."
            if kb else "The staff app needs the bot to run on its https address.",
            reply_markup=kb)

    # =========================================================================
    # data for the staff app
    # =========================================================================
    def _receipt_note(self, o: Order) -> str:
        """What the app's receipt check made of the screenshot, for the cashier next to "View receipt"."""
        if not o.receipt_check:
            # a picture the check couldn't read (or the check is off): say so, so it gets a real look
            return "⚠️ not checked" if o.receipt_file else ""
        kind, _, same = o.receipt_check.partition("|same:")
        note = {"telebirr": "✓ telebirr screen", "cbe": "✓ CBE screen", "awash": "✓ Awash receipt", "dashen": "✓ Dashen screen", "ussd": "✓ USSD message", "pdf": "PDF",
                "other": "👀 other bank: check it by eye"}.get(kind, "⚠️ not checked")
        other = self.store.get_order(int(same)) if same.isdigit() else None
        if other:
            note += f" · ⚠️ same screenshot as {other.code}"
        return note

    def order_json(self, o: Order, role: str, viewer: int | None = None, prices: bool = False,
                   ctx: tuple | None = None) -> dict:
        """One order for a screen. `ctx` (from board_context) lets an order that hasn't changed be built once:
        every staff screen asks for the same orders every few seconds."""
        if ctx is None:
            out = self._order_json(o, role, viewer, prices)
            if role == OPERATOR and viewer is not None and out.get("has_receipt"):
                out["verified"] = self.receipt_mark(o.id, viewer) == "verified"
            return out
        key = (o.id, role, viewer if role == RIDER else None, prices)
        hit = self._oj_cache.get(key)
        if hit is not None and hit[0] is o and hit[1] == ctx:
            out = dict(hit[2])
        else:
            out = self._order_json(o, role, viewer, prices)
            if len(self._oj_cache) > 4000:
                self._oj_cache.clear()
            self._oj_cache[key] = (o, ctx, dict(out))
        out["later"] = self.waiting_to_cook(o)   # (changes with the clock alone)
        if role == OPERATOR and viewer is not None and out.get("has_receipt"):
            out["verified"] = self.receipt_mark(o.id, viewer) == "verified"   # (theirs alone: not cached)
        return out

    @property
    def _oj_cache(self) -> dict:
        return self.__dict__.setdefault("_order_json_cache", {})

    def board_context(self) -> tuple:
        """Everything outside an order that its screen data depends on."""
        return (id(self.menu), id(self.source.menu), self.shop_location, self.blocked_ids(), tuple(self.operators()))

    def _order_json(self, o: Order, role: str, viewer: int | None, prices: bool) -> dict:
        m = self.menu
        lines = []
        for key, name, qty, line_total in order_lines(m, o, self.source.menu):
            item = m.item(key.partition(":")[0])
            lines.append({"name": name, "qty": qty, "total": line_total,
                          "category": item.category_id if item else ("burger" if key.startswith("build:") else "")})
        cook_at = self.cook_at(o)
        out = {
            "id": o.id, "code": o.code, "status": o.status, "lines": lines, "notes": o.notes,
            "fulfillment": o.fulfillment, "eta": o.eta_min, "created": o.created_at,
            "accepted": o.accepted_at, "ready": o.ready_at, "out": o.out_at, "done": o.done_at,
            "rider_id": o.rider_id, "rider_name": o.rider_name, "rating": o.rating,
            "scheduled_for": o.scheduled_for, "later": self.waiting_to_cook(o), "cook_at": cook_at,
            "source": o.source, "taken_by": o.taken_by, "taken_by_name": o.taken_by_name, "table": o.table_no,
            "needs_code": bool(o.is_delivery and o.drop_code),   # phone orders: the rider just marks it delivered
        }
        if role == KITCHEN:   # dishes and notes only: no money (the customer's own tracker keeps its prices)
            if not prices:
                for x in lines:
                    x.pop("total", None)
            return out
        shop = self.shop_location
        if o.lat is not None and shop:
            out["km_from_shop"] = round(distance_km(shop, (o.lat, o.lon)), 1)
        if role == RIDER and o.rider_id != viewer:
            # a job nobody has taken yet: the area and the money, not who or exactly where
            out.update(address=area_of(o.address) if o.is_delivery else "", total=o.total,
                       delivery_fee=o.delivery_fee, payment=o.payment, paid=o.paid)
            return out
        out.update(customer=o.customer_name, user_id=o.user_id, address=o.address, phone=o.phone,
                   total=o.total, delivery_fee=o.delivery_fee, pack=o.pack, payment=o.payment, paid=o.paid,
                   has_receipt=bool(o.receipt_file), receipt_note=self._receipt_note(o), lat=o.lat, lon=o.lon, discount=o.discount, promo=o.promo,
                   rider_rating=o.rider_rating, feedback=o.feedback, blocked=str(o.user_id) in self.blocked_ids(),
                   reject_reason=reject_reason_text(o.reject_reason), receipt_ok_by=o.receipt_ok_by,
                   to_pass=self.cash_to_pass(o))
        if role in MANAGERS:
            out["drop_code"] = o.drop_code
            out["with_operator"] = self.with_operator(o)
            out["confirmed_by"] = o.confirmed_by
            out["may_finish"] = o.is_delivery and self.may_finish_delivery(o, role)
        return out

    def day_start(self) -> float:
        offset = self.cfg.tz_offset_hours * 3600
        return (time.time() + offset) // 86400 * 86400 - offset

    def board(self, user_id: int, role: str) -> dict:
        since = self.day_start()
        orders = self._board_orders(since)
        today = [o for o in orders if o.created_at >= since]
        now = time.time()
        if role == RIDER:
            member = self.store.staff_member(user_id) or {}
            on_duty = bool(member.get("on_duty", 1))
            # only deliveries the cashier has sent out: their own, and open ones while on duty (to pick up)
            orders = [o for o in orders if o.is_delivery and o.status == db.OUT_FOR_DELIVERY
                      and (o.rider_id == user_id or (on_duty and o.rider_id is None))]
        elif role == OPERATOR:
            # every receipt still to check (whoever placed the order), and the phone orders taken today
            orders = [o for o in orders if self.to_check(o)
                      or (o.source == "operator" and (o.created_at >= since or o.status in db.ACTIVE_STATUSES))]
        elif role == WAITER:
            # the tables: every dine-in order still open, and today's
            orders = [o for o in orders if o.source == "waiter" and (o.created_at >= since or o.status in db.ACTIVE_STATUSES)]
        elif role == KITCHEN:
            # coming in (not accepted yet: a heads-up, no button), to cook, ready, and the last hour's
            later = [o for o in orders if o.status in (db.NEW, db.ACCEPTED) and self.waiting_to_cook(o, now)]
            # (a transfer whose payment isn't confirmed yet may never become an order: not a heads-up)
            orders = [o for o in orders if (o.status in (db.NEW, db.ACCEPTED, db.READY) and not self.waiting_to_cook(o, now)
                                            and not self.unchecked(o) and not self.with_operator(o))
                      or (o.status in (db.OUT_FOR_DELIVERY, db.DELIVERED) and o.ready_at
                          and now - o.ready_at < 3600)]
        shop = self.shop_location
        ctx = self.board_context()
        data = {"role": role, "orders": [self.order_json(o, role, user_id, ctx=ctx) for o in orders],
                "shop_open": self.shop_open, "now": now, "cfg": self.__dict__.get("config_v", 0),
                "shop": {"lat": shop[0], "lon": shop[1]} if shop else None}
        good = [o for o in today if o.status not in (db.REJECTED, db.CANCELLED)]
        if role in MANAGERS:
            data["stats"] = {
                # like the report: an order counts once it's accepted (not while it waits for an answer)
                "orders": len(good), "sales": sum(o.total for o in good if o.accepted_at),
                "cash_open": sum(o.total for o in good if o.payment == "cash" and o.status != db.DELIVERED),
                "new": sum(1 for o in orders if o.status == db.NEW and not self.with_operator(o)),
                "with_operator": sum(1 for o in orders if self.with_operator(o)),
            }
            data["riders"] = self._riders_json(orders)
            data["sold_out"] = sorted(self.sold_out)
            data["applications"] = len(self.store.applications("pending"))
            data["open_info"] = self.open_info()
        if role in (OPERATOR, WAITER):
            mine = [o for o in today if o.taken_by == user_id and o.status not in (db.REJECTED, db.CANCELLED)]
            data["stats"] = {"taken": len(mine), "sales": sum(o.total for o in mine if o.accepted_at),
                             "to_check": sum(1 for o in orders if self.to_check(o)
                                             and (o.receipt_file or self.cash_to_pass(o)))}
            data["payments"] = [{"id": f"tr:{n}", "name": a["name"]}
                                for n, a in enumerate(self.menu.restaurant.active_transfer_accounts)]
            data["cash"] = bool(self.menu.restaurant.cash)
        if role == KITCHEN:
            cooked = [o for o in today if o.ready_at and o.accepted_at and o.ready_at >= o.accepted_at]
            minutes = sorted((o.ready_at - o.accepted_at) / 60 for o in cooked)
            data["stats"] = {"cooked": len(cooked), "later": len(later),
                             "typical_minutes": round(minutes[len(minutes) // 2]) if minutes else None}
        if role == RIDER:
            mine = [o for o in today if o.rider_id == user_id and o.status == db.DELIVERED]
            data["stats"] = {"delivered": len(mine),
                             "cash": sum(o.total for o in mine if o.payment == "cash")}
            data["phone"] = member.get("phone", "")
            data["on_duty"] = on_duty
            data["cash"] = self.cash_in_hand(user_id)
            me = self.rider_position(user_id, max_age=6 * 3600)
            data["me"] = me
            data["live_until"] = self.live_until(user_id)
            for j, o in zip(data["orders"], orders):
                if me and o.lat is not None:
                    j["km_from_me"] = round(distance_km((me["lat"], me["lon"]), (o.lat, o.lon)), 1)
        return data

    def _riders_json(self, orders: list[Order]) -> list[dict]:
        """Every rider for the managers (one query for the cash, one for the positions), plus anyone
        no longer on the team who still holds cash."""
        cash = self.store.rider_cash_totals()
        now = time.time()
        spots = {p["user_id"]: p for p in self.store.rider_locations()}

        def pos(uid):
            p = spots.get(uid)
            if not p or now - p["at"] > 6 * 3600:
                return None
            return {"lat": p["lat"], "lon": p["lon"], "at": p["at"], "heading": p.get("heading"),
                    "accuracy": p.get("accuracy")}

        none = {"amount": 0, "orders": 0}
        out = [{"id": m["user_id"], "name": m["name"] or "Rider", "phone": m.get("phone") or "",
                "busy": sum(1 for o in orders if o.rider_id == m["user_id"] and o.status in db.ACTIVE_STATUSES),
                "pos": pos(m["user_id"]), "on_duty": bool(m.get("on_duty", 1)),
                "cash": cash.get(m["user_id"], none),
                "vehicle": m.get("vehicle") or "", "plate": m.get("plate") or ""}
               for m in self.team() if m["role"] == RIDER]
        listed = {r["id"] for r in out}
        for uid, c in cash.items():
            if uid not in listed:
                name = next((o.rider_name for o in orders if o.rider_id == uid and o.rider_name), "") or \
                    next((o.rider_name for o in self.store.unsettled_cash(uid) if o.rider_name), "")
                out.append({"id": uid, "name": (name or "Rider") + " (left the team)", "phone": "", "busy": 0,
                            "pos": None, "on_duty": False, "cash": c, "vehicle": "", "plate": "", "former": True})
        return out

    def team_json(self, viewer_role: str) -> dict:
        return {"members": [{"id": m["user_id"], "role": m["role"], "name": m.get("name") or "",
                             "username": m.get("username") or "", "phone": m.get("phone") or "",
                             "fixed": m["user_id"] in self.cfg.owner_ids, "on_duty": bool(m.get("on_duty", 1)),
                             "vehicle": m.get("vehicle") or "", "plate": m.get("plate") or ""} for m in self.team()],
                "can_invite": [ADMIN, OPERATOR, WAITER, KITCHEN, RIDER] if viewer_role == OWNER else [],
                **self.team_extra()}

    def customer_orders(self, user_id: int) -> list[dict]:
        out = []
        for o in self.store.orders_for_user(user_id, limit=3):
            if o.status in db.CLOSED_STATUSES and time.time() - (o.updated_at or o.created_at) > 3 * 3600:
                continue
            j = self.order_json(o, KITCHEN, prices=True)
            j.update(total=o.total, payment=o.payment, paid=o.paid, lat=o.lat, lon=o.lon, discount=o.discount,
                     delivery_fee=o.delivery_fee, pack=o.pack, rider_rating=o.rider_rating, feedback=o.feedback,
                     can_cancel=o.status == db.NEW,
                     reject_reason=reject_reason_text(o.reject_reason, self.lang_for(user_id))
                     if o.status == db.REJECTED else "",
                     drop_code=o.drop_code if o.status in db.ACTIVE_STATUSES else "")
            shop = self.shop_location
            j["shop"] = {"lat": shop[0], "lon": shop[1]} if shop else None
            if o.rider_id and o.is_delivery and o.status in (db.ACCEPTED, db.READY, db.OUT_FOR_DELIVERY):
                # from the moment a rider takes the order: who is bringing it, and their number to call
                member = self.store.staff_member(o.rider_id)
                j["rider_name"] = o.rider_name or (member or {}).get("name", "")
                j["rider_phone"] = (member or {}).get("phone", "")
            if o.rider_id and o.status == db.OUT_FOR_DELIVERY:
                pos = self.rider_position(o.rider_id)  # only while it's on the way to this customer
                j["rider_pos"] = pos
                j["trip"] = self.trip(o, pos)
            out.append(j)
        return out

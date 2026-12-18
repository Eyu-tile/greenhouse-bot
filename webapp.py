"""The GREEN HOUSE Mini App: the ordering screen that opens inside Telegram.

The page itself is static (webapp/); this module serves it, plus a small JSON API:
  GET  /api/menu   the live menu, prices, drink suggestions and payment options
  POST /api/me     the customer's saved phone and address (to fill the form in)
  POST /api/order  place the order
  POST /api/my-orders       the customer's live order tracker
  POST /api/staff/board     the team's view of today's orders (what each role sees differs)
  POST /api/staff/action    accept / reject / ready / assign / take / out / done
  POST /api/staff/receipt   a transfer receipt screenshot (admins)
  POST /api/staff/team, /invite, /remove, /menu, /profile   team and shop settings

Telegram signs the data it hands to a Mini App (initData) with the bot's token, so the API
knows which Telegram user is ordering and nobody can order in someone else's name.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl

from cards import photo_key
from menu import slug

HERE = Path(__file__).resolve().parent
WEBAPP_DIR = HERE / "webapp"
MAX_AGE = 24 * 3600  # how long a Mini App session stays valid


def verify_init_data(init_data: str, bot_token: str, max_age: int = MAX_AGE) -> dict | None:
    """The Telegram user from a Mini App's initData, or None if the signature is wrong or too old."""
    try:
        fields = dict(parse_qsl(init_data or "", keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = fields.pop("hash", "")
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    if max_age and time.time() - int(fields.get("auth_date", "0") or 0) > max_age:
        return None
    try:
        user = json.loads(fields.get("user", "{}"))
    except ValueError:
        return None
    return user if isinstance(user, dict) and isinstance(user.get("id"), int) else None


def sign_init_data(user: dict, bot_token: str, auth_date: int | None = None) -> str:
    """Build initData the way Telegram does (for tests and local previews)."""
    from urllib.parse import urlencode
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAH-test",
              "user": json.dumps(user, separators=(",", ":"))}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def _image(assets: Path, photo: str) -> str:
    if photo and (assets / "cutouts" / f"{photo_key(photo)}.webp").exists():
        return f"/assets/cutouts/{photo_key(photo)}.webp"
    return photo or ""


def menu_payload(bot) -> dict:
    m = bot.menu
    r = m.restaurant
    assets = bot.cfg.banner_path.parent
    cats, items = [], []
    sold_out = bot.sold_out
    for c in m.categories:
        cats.append({"id": c.id, "name": c.name, "emoji": c.emoji})
        for i in c.items:
            img = _image(assets, i.photo)
            items.append({
                "id": i.id, "name": i.name, "desc": i.desc, "category": c.id,
                "price": i.price, "variants": [{"id": v.id, "name": v.name, "price": v.price} for v in i.variants],
                "best_seller": i.best_seller, "chef_special": i.chef_special,
                "image": img, "cutout": img.startswith("/assets/"),
                "sold_out": i.id in sold_out,
            })
    return {
        "open": bot.shop_open,
        "restaurant": {
            "name": r.name, "tagline": r.tagline,
            "location": ({"lat": bot.shop_location[0], "lon": bot.shop_location[1]} if bot.shop_location else None), "subtitle": r.subtitle, "currency": r.currency,
            "address": r.address, "hours": r.hours, "phones": r.phones,
            "delivery_fee": r.delivery_fee, "prep_times": list(r.prep_times), "delivery_note": r.delivery_note, "links": r.links,
        },
        "categories": cats,
        "items": items,
        "upsell": {
            "title": r.upsell_title,
            "items": [i.id for i in m.upsell_offers()],
            "trigger": [slug(c) for c in r.upsell_trigger_categories],
            "skip": [slug(c) for c in r.upsell_skip_categories],
        },
        "payments": {
            "cash": r.cash,
            "transfers": [{"index": n, "name": a["name"], "account": a["account"], "holder": a.get("holder", "")}
                          for n, a in enumerate(r.active_transfer_accounts)],
            "card": bool(bot.cfg.payment_provider_token),
        },
    }


def _version() -> str:
    h = hashlib.sha1()
    for p in sorted(WEBAPP_DIR.rglob("*")):
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


def routes(app) -> list:
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
    from telegram.error import TelegramError

    from staff import ADMIN, OWNER, ActionError, pin_from_address, valid_point
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles

    bot = app.bot_data["restaurant_bot"]
    token = app.bot.token
    version = _version()
    index = (WEBAPP_DIR / "index.html").read_text(encoding="utf-8").replace("{{V}}", version)

    async def page(_: Request):
        return HTMLResponse(index, headers={"Cache-Control": "no-cache"})

    async def menu(_: Request):
        return JSONResponse(menu_payload(bot), headers={"Cache-Control": "no-cache"})

    async def _user(request: Request) -> tuple[dict | None, dict]:
        try:
            body = await request.json()
        except ValueError:
            return None, {}
        if not isinstance(body, dict):
            return None, {}
        return verify_init_data(str(body.get("initData", "")), token), body

    async def me(request: Request):
        user, _ = await _user(request)
        if not user:
            return JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        s = bot.store.get_session(user["id"], user["id"], _full_name(user))
        role = bot.role_of(user["id"])
        if role == OWNER and bot.store.staff_member(user["id"]) is None:  # so the team list shows their name
            bot.store.add_staff(user["id"], OWNER, _full_name(user), user.get("username", ""))
        address = s.address or s.last_address
        pin = pin_from_address(address)
        address = re.sub(r"\s*(·\s*)?📍\s*https://maps\.google\.com/\?q=[-\d.,]+", "", address).strip()
        if address in ("Pinned on the map", "📍"):
            address = ""
        return JSONResponse({"name": user.get("first_name", ""), "phone": s.phone, "address": address,
                             "pin": {"lat": pin[0], "lon": pin[1]} if pin else None, "role": role,
                             "open": bot.shop_open})

    async def order(request: Request):
        user, body = await _user(request)
        if not user:
            return JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        try:
            result = await bot.place_app_order(user, body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse(result)

    async def my_orders(request: Request):
        user, _ = await _user(request)
        if not user:
            return JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        return JSONResponse({"orders": bot.customer_orders(user["id"])})

    async def _staff(request: Request, *roles: str):
        """(user, role, body) for a team member, or a JSON error response."""
        user, body = await _user(request)
        if not user:
            return None, None, body, JSONResponse({"error": "Please open this from the bot in Telegram."}, 401)
        role = bot.role_of(user["id"])
        if role is None or (roles and role not in roles):
            return user, role, body, JSONResponse({"error": "This screen is for the GREEN HOUSE team."}, 403)
        return user, role, body, None

    async def board(request: Request):
        user, role, _, err = await _staff(request)
        return err or JSONResponse(bot.board(user["id"], role))

    async def action(request: Request):
        user, role, body, err = await _staff(request)
        if err:
            return err
        try:
            order_id = int(body.get("id"))
            eta = int(body["eta"]) if body.get("eta") not in (None, "") else None
            rider = int(body["rider"]) if body.get("rider") not in (None, "") else None
        except (TypeError, ValueError):
            return JSONResponse({"error": "Bad request."}, 400)
        actor = {"id": user["id"], "role": role, "name": bot.staff_name(user["id"], user.get("first_name", ""))}
        try:
            o = await bot.change_order(order_id, str(body.get("action", "")), actor, eta=eta, rider_id=rider)
        except ActionError as e:
            return JSONResponse({"error": str(e), "board": bot.board(user["id"], role)}, 409)
        return JSONResponse({"ok": True, "order": bot.order_json(o, role), "board": bot.board(user["id"], role)})

    async def receipt(request: Request):
        _, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        o = bot.store.get_order(int(body.get("id") or 0))
        if not o or not o.receipt_file:
            return JSONResponse({"error": "No receipt for this order."}, 404)
        try:
            f = await app.bot.get_file(o.receipt_file)
            data = bytes(await f.download_as_bytearray())
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't load the receipt: {e}"}, 502)
        kind = "application/pdf" if data[:4] == b"%PDF" else "image/jpeg"
        return Response(data, media_type=kind, headers={"Cache-Control": "private, max-age=3600"})

    async def team(request: Request):
        _, role, _, err = await _staff(request, OWNER, ADMIN)
        return err or JSONResponse(bot.team_json(role))

    async def invite(request: Request):
        user, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        new_role = str(body.get("role", ""))
        if new_role not in bot.team_json(role)["can_invite"]:
            return JSONResponse({"error": "You can't invite that role."}, 403)
        code = bot.store.create_invite(new_role, user["id"])
        return JSONResponse({"link": bot.invite_link(code), "role": new_role})

    async def remove(request: Request):
        user, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        try:
            target = int(body.get("id"))
        except (TypeError, ValueError):
            return JSONResponse({"error": "Bad request."}, 400)
        their_role = bot.role_of(target)
        if target in bot.cfg.owner_ids:
            return JSONResponse({"error": "Owners are set in the hosting settings (OWNER_IDS)."}, 403)
        if target == user["id"] or (their_role in (OWNER, ADMIN) and role != OWNER):
            return JSONResponse({"error": "Only the owner can remove an admin."}, 403)
        bot.store.remove_staff(target)
        return JSONResponse(bot.team_json(role))

    async def shop(request: Request):
        _, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        if body.get("shop_location"):
            point = valid_point(*(list(body["shop_location"]) + [None, None])[:2])
            if not point:
                return JSONResponse({"error": "That location doesn't look right."}, 400)
            bot.store.set_setting("shop_location", f"{point[0]},{point[1]}")
        if "open" in body:
            bot.store.set_setting("shop_open", "1" if body["open"] else "0")
        if body.get("item"):
            if not bot.menu.item(str(body["item"])):
                return JSONResponse({"error": "No such dish."}, 404)
            bot.set_sold_out(str(body["item"]), bool(body.get("sold_out")))
        shop = bot.shop_location
        return JSONResponse({"open": bot.shop_open, "sold_out": sorted(bot.sold_out),
                             "shop": {"lat": shop[0], "lon": shop[1]} if shop else None})

    async def location(request: Request):
        """A rider's phone reporting where it is, while the app is open."""
        user, role, body, err = await _staff(request)
        if err:
            return err
        point = valid_point(body.get("lat"), body.get("lon"))
        if not point:
            return JSONResponse({"error": "Bad location."}, 400)
        def num(k):
            try:
                return float(body[k]) if body.get(k) is not None else None
            except (TypeError, ValueError):
                return None
        bot.store.set_rider_location(user["id"], *point, accuracy=num("accuracy"), heading=num("heading"), source="app")
        return JSONResponse({"ok": True})

    async def profile(request: Request):
        user, role, body, err = await _staff(request)
        if err:
            return err
        phone = str(body.get("phone", "")).strip()[:30]
        if phone and len("".join(c for c in phone if c.isdigit())) < 9:
            return JSONResponse({"error": "That phone number looks too short."}, 400)
        if bot.store.staff_member(user["id"]) is None:  # an owner from OWNER_IDS
            bot.store.add_staff(user["id"], role, _full_name(user), user.get("username", ""))
        bot.store.set_staff_phone(user["id"], phone)
        return JSONResponse({"phone": phone})

    return [
        Route("/app", page, methods=["GET", "HEAD"]),
        Route("/app/", lambda r: RedirectResponse("/app"), methods=["GET"]),
        Mount("/app/static", StaticFiles(directory=WEBAPP_DIR), name="webapp"),
        Mount("/assets", StaticFiles(directory=bot.cfg.banner_path.parent), name="assets"),
        Route("/api/menu", menu, methods=["GET"]),
        Route("/api/me", me, methods=["POST"]),
        Route("/api/order", order, methods=["POST"]),
        Route("/api/my-orders", my_orders, methods=["POST"]),
        Route("/api/staff/board", board, methods=["POST"]),
        Route("/api/staff/action", action, methods=["POST"]),
        Route("/api/staff/receipt", receipt, methods=["POST"]),
        Route("/api/staff/team", team, methods=["POST"]),
        Route("/api/staff/invite", invite, methods=["POST"]),
        Route("/api/staff/remove", remove, methods=["POST"]),
        Route("/api/staff/menu", shop, methods=["POST"]),
        Route("/api/staff/profile", profile, methods=["POST"]),
        Route("/api/staff/location", location, methods=["POST"]),
    ]


def _full_name(user: dict) -> str:
    return " ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x)

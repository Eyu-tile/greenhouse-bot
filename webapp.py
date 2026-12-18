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
  POST /api/quote, /history, /places, /lang, /cancel, /rate, /verify-phone, /pay-status   customer extras
  POST /api/staff/duty, /applications, /application, /photo, /rules, /promos, /block, /cash, /report,
       /csv, /menu-edit   running the shop (ops.py, rules.py)
  GET  /chapa/callback, POST /chapa/webhook   online payments (chapa.py)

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


def verify_signed(data: str, bot_token: str, max_age: int = 3600) -> dict | None:
    """The contact from Telegram.WebApp.requestContact (signed like initData), or None."""
    try:
        fields = dict(parse_qsl(data or "", keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = fields.pop("hash", "")
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), received):
        return None
    if max_age and time.time() - int(fields.get("auth_date", "0") or 0) > max_age:
        return None
    try:
        contact = json.loads(fields.get("contact", "{}"))
    except ValueError:
        return None
    return contact if isinstance(contact, dict) else None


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
    rules = bot.rules
    d = rules["delivery"]
    info = bot.open_info()
    return {
        "open": info["open"],
        "open_info": info,
        "bot_username": _bot_username(bot),
        "delivery": {"base_fee": r.delivery_fee if d["base_fee"] is None else d["base_fee"], "per_km": d["per_km"],
                     "free_km": d["free_km"], "max_km": d["max_km"]},
        "schedule": rules["schedule"] if rules["schedule"]["enabled"] else None,
        "hours": rules["hours"] if rules["hours"]["enabled"] else None,
        "tz": bot.cfg.tz_offset_hours,
        "loyalty": ({"every": rules["loyalty"]["every"], "reward": rules["loyalty"]["reward"]}
                    if rules["loyalty"]["enabled"] else None),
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
            "chapa": bool(bot.chapa),
        },
    }


def _bot_username(bot) -> str:
    try:
        return bot.app.bot.username or ""
    except (AttributeError, RuntimeError):
        return ""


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

    from ops import NeedPhone
    from staff import ADMIN, OWNER, RIDER, ActionError, pin_from_address, valid_point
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
        if not s.lang:
            from i18n import lang_of
            s.lang = lang_of(user.get("language_code"))
            bot.store.save_session(s)
        return JSONResponse({"name": user.get("first_name", ""), "phone": s.phone, "address": address,
                             "pin": {"lat": pin[0], "lon": pin[1]} if pin else None, "role": role,
                             "open": bot.accepting(), "verified": s.phone_verified, "places": s.places,
                             "lang": s.lang, "loyalty": bot.loyalty(user["id"]),
                             "trusted": bool(s.phone_verified or bot.store.count_orders(user["id"], ("delivered",)))})

    async def order(request: Request):
        user, body = await _user(request)
        if not user:
            return JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        try:
            result = await bot.place_app_order(user, body)
        except NeedPhone as e:
            return JSONResponse({"error": str(e), "need": "phone"}, 400)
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
            o = await bot.change_order(order_id, str(body.get("action", "")), actor, eta=eta, rider_id=rider,
                                       code=str(body.get("code") or "") or None)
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
        await bot.check_near(user["id"])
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

    # ---- customer extras -----------------------------------------------------
    async def _customer(request: Request):
        user, body = await _user(request)
        if not user:
            return None, body, JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        return user, body, None

    async def quote(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        m = bot.menu
        cart = {str(k): v for k, v in (body.get("cart") or {}).items()
                if isinstance(v, int) and 0 < v <= 99 and m.is_valid_key(str(k))} \
            if isinstance(body.get("cart"), dict) else {}
        pin = valid_point(body.get("lat"), body.get("lon"))
        q = bot.quote(cart, str(body.get("fulfillment") or "pickup"), pin, user["id"], str(body.get("promo") or ""))
        return JSONResponse(q)

    async def history(request: Request):
        user, _, err = await _customer(request)
        return err or JSONResponse({"orders": bot.history(user["id"])})

    async def places(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        try:
            result = bot.save_place(user["id"], str(body.get("key", "")),
                                    None if body.get("delete") else (body.get("place") or {}))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"places": result})

    async def lang(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        from i18n import LANGS
        if body.get("lang") not in LANGS:
            return JSONResponse({"error": "Unknown language."}, 400)
        s = bot.store.get_session(user["id"], user["id"])
        s.lang = body["lang"]
        bot.store.save_session(s)
        return JSONResponse({"lang": s.lang})

    async def cancel(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        try:
            await bot.customer_cancel(user["id"], int(body.get("id") or 0))
        except (ActionError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 409)
        return JSONResponse({"orders": bot.customer_orders(user["id"])})

    async def rate(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        try:
            o = await bot.rate(user["id"], int(body.get("id") or 0), body.get("food"), body.get("rider"))
        except (TypeError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"rating": o.rating, "rider_rating": o.rider_rating})

    async def verify_phone(request: Request):
        """The contact a customer shared with Telegram.WebApp.requestContact, signed by Telegram."""
        user, body, err = await _customer(request)
        if err:
            return err
        contact = verify_signed(str(body.get("response", "")), token)
        if not contact or contact.get("user_id") != user["id"] or not contact.get("phone_number"):
            return JSONResponse({"error": "We couldn't read that phone number. Please try again."}, 400)
        s = bot.store.get_session(user["id"], user["id"])
        phone = str(contact["phone_number"])
        s.phone = phone if phone.startswith("+") else "+" + phone
        s.phone_verified = True
        bot.store.save_session(s)
        return JSONResponse({"phone": s.phone, "verified": True})

    async def pay_status(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        p = bot.store.payment(str(body.get("tx_ref", "")))
        if not p or p["user_id"] != user["id"]:
            return JSONResponse({"error": "Payment not found."}, 404)
        return JSONResponse(await bot.complete_chapa(p["tx_ref"]))

    async def chapa_callback(request: Request):
        ref = request.query_params.get("trx_ref") or request.query_params.get("tx_ref") or ""
        if not ref:
            try:
                data = await request.json()
                ref = data.get("trx_ref") or data.get("tx_ref") or ""
            except ValueError:
                pass
        if ref:
            await bot.complete_chapa(str(ref))  # never trusted as is: complete_chapa asks Chapa itself
        return JSONResponse({"ok": True})

    async def chapa_webhook(request: Request):
        raw = await request.body()
        chapa = bot.chapa
        if not chapa or not chapa.signature_ok(raw, request.headers):
            return JSONResponse({"error": "bad signature"}, 401)
        try:
            data = json.loads(raw)
        except ValueError:
            return JSONResponse({"ok": True})
        ref = data.get("tx_ref") or data.get("trx_ref")
        if ref:
            await bot.complete_chapa(str(ref))
        return JSONResponse({"ok": True})

    # ---- running the shop ------------------------------------------------------
    async def duty(request: Request):
        user, role, body, err = await _staff(request, RIDER)
        if err:
            return err
        bot.set_duty(user["id"], bool(body.get("on")))
        return JSONResponse(bot.board(user["id"], role))

    async def applications(request: Request):
        _, _, _, err = await _staff(request, OWNER, ADMIN)
        return err or JSONResponse({"applications": bot.applications_json()})

    async def application(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        try:
            await bot.decide_application(int(body.get("id") or 0), bool(body.get("approve")), user["id"])
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 409)
        return JSONResponse({"applications": bot.applications_json()})

    async def photo(request: Request):
        _, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        a = bot.store.application(int(body.get("id") or 0))
        if not a or not a["photo_file"]:
            return JSONResponse({"error": "No photo."}, 404)
        try:
            f = await app.bot.get_file(a["photo_file"])
            data = bytes(await f.download_as_bytearray())
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't load the photo: {e}"}, 502)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    async def rules_(request: Request):
        _, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        if isinstance(body.get("rules"), dict):
            if role != OWNER:
                return JSONResponse({"error": "Only the owner can change the shop rules."}, 403)
            try:
                bot.save_rules(body["rules"])
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"rules": bot.rules, "open_info": bot.open_info(),
                             "restaurant_fee": bot.menu.restaurant.delivery_fee})

    async def promos(request: Request):
        _, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        from rules import clean_code, clean_promo
        all_ = bot.promos
        if body.get("code"):
            if role != OWNER:
                return JSONResponse({"error": "Only the owner can change promo codes."}, 403)
            code = clean_code(body["code"])
            if len(code) < 3:
                return JSONResponse({"error": "A code needs at least 3 letters or numbers."}, 400)
            if code == "LOYALTY":
                return JSONResponse({"error": "That name is taken by the loyalty reward."}, 400)
            if body.get("delete"):
                all_.pop(code, None)
            else:
                try:
                    all_[code] = clean_promo(body.get("promo") or {})
                except ValueError as e:
                    return JSONResponse({"error": str(e)}, 400)
            bot._save_json("promos", all_)
        return JSONResponse({"promos": [{"code": c, **p, "used": bot.store.count_promo_uses(c)}
                                        for c, p in sorted(all_.items())]})

    async def block(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        try:
            target = int(body.get("id"))
        except (TypeError, ValueError):
            return JSONResponse({"error": "Bad request."}, 400)
        if bot.role_of(target):
            return JSONResponse({"error": "That's someone on the team."}, 400)
        bot.set_blocked(target, bool(body.get("block")), user["id"], str(body.get("name") or "")[:60])
        return JSONResponse(bot.team_extra())

    async def cash(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        done = await bot.settle_cash(int(body.get("rider") or 0), user["id"])
        if not done:
            return JSONResponse({"error": "That rider holds no cash."}, 409)
        return JSONResponse({"settled": done, "board": bot.board(user["id"], _role(user))})

    def _role(user):
        return bot.role_of(user["id"])

    async def report(request: Request):
        _, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        days = int(body.get("days") or 1) if str(body.get("days") or "1").isdigit() else 1
        rep = bot.report(days)
        rep["handovers"] = bot.store.handovers_since(rep["from"])
        return JSONResponse(rep)

    async def csv_(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        days = int(body.get("days") or 1) if str(body.get("days") or "1").isdigit() else 1
        try:
            await bot.send_csv(user["id"], days)
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't send the file: {e}"}, 502)
        return JSONResponse({"ok": True})

    async def menu_edit(request: Request):
        """Change a price, hide a dish, or add / remove an extra dish (on top of the website menu)."""
        _, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        from menu import to_cents
        from rules import new_custom_id
        edits = bot.menu_edits
        edits.setdefault("items", {})
        edits.setdefault("custom", [])
        base = bot.source.menu
        changed = False
        if body.get("item"):
            item_id = str(body["item"])
            custom = next((d for d in edits["custom"] if d["id"] == item_id), None)
            item = base.item(item_id)
            if not item and not custom:
                return JSONResponse({"error": "No such dish."}, 404)
            if custom is not None:
                if body.get("delete"):
                    edits["custom"].remove(custom)
                else:
                    if "hidden" in body:
                        custom["hidden"] = bool(body["hidden"])
                    if body.get("price") not in (None, ""):
                        custom["price"] = to_cents(float(body["price"]))
            else:
                e = edits["items"].setdefault(item_id, {})
                if "hidden" in body:
                    e["hidden"] = bool(body["hidden"])
                if "price" in body:
                    try:
                        price = to_cents(float(body["price"])) if body["price"] not in (None, "") else None
                    except (TypeError, ValueError):
                        return JSONResponse({"error": "That price isn't a number."}, 400)
                    if price is not None and price <= 0:
                        return JSONResponse({"error": "The price must be more than 0."}, 400)
                    if item.variants:
                        if price is None:
                            e.pop("prices", None)
                        else:
                            e.setdefault("prices", {})[str(body.get("variant") or item.variants[0].id)] = price
                    elif price is None:
                        e.pop("price", None)
                    else:
                        e["price"] = price
                if not any(e.values()):
                    edits["items"].pop(item_id, None)
            changed = True
        elif body.get("add"):
            d = body["add"]
            try:
                price = to_cents(float(d.get("price")))
            except (TypeError, ValueError):
                return JSONResponse({"error": "That price isn't a number."}, 400)
            name = str(d.get("name") or "").strip()
            if not name or price <= 0:
                return JSONResponse({"error": "A new dish needs a name and a price."}, 400)
            photo = str(d.get("photo") or "").strip()
            if photo and not photo.startswith("https://"):
                return JSONResponse({"error": "The photo must be an https:// link."}, 400)
            edits["custom"].append({"id": new_custom_id(name), "name": name[:60], "desc": str(d.get("desc") or "")[:200],
                                    "price": price, "category": str(d.get("category") or ""), "photo": photo})
            changed = True
        if changed:
            bot._save_json("menu_edits", edits)
            bot.waiter.set_menu(bot.menu)
        return JSONResponse(_menu_edits_json(bot, edits))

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
        Route("/api/quote", quote, methods=["POST"]),
        Route("/api/history", history, methods=["POST"]),
        Route("/api/places", places, methods=["POST"]),
        Route("/api/lang", lang, methods=["POST"]),
        Route("/api/cancel", cancel, methods=["POST"]),
        Route("/api/rate", rate, methods=["POST"]),
        Route("/api/verify-phone", verify_phone, methods=["POST"]),
        Route("/api/pay-status", pay_status, methods=["POST"]),
        Route("/chapa/callback", chapa_callback, methods=["GET", "POST"]),
        Route("/chapa/webhook", chapa_webhook, methods=["POST"]),
        Route("/api/staff/duty", duty, methods=["POST"]),
        Route("/api/staff/applications", applications, methods=["POST"]),
        Route("/api/staff/application", application, methods=["POST"]),
        Route("/api/staff/photo", photo, methods=["POST"]),
        Route("/api/staff/rules", rules_, methods=["POST"]),
        Route("/api/staff/promos", promos, methods=["POST"]),
        Route("/api/staff/block", block, methods=["POST"]),
        Route("/api/staff/cash", cash, methods=["POST"]),
        Route("/api/staff/report", report, methods=["POST"]),
        Route("/api/staff/csv", csv_, methods=["POST"]),
        Route("/api/staff/menu-edit", menu_edit, methods=["POST"]),
    ]


def _menu_edits_json(bot, edits: dict) -> dict:
    base = bot.source.menu
    items = []
    for c in base.categories:
        for i in c.items:
            e = (edits.get("items") or {}).get(i.id, {})
            items.append({"id": i.id, "name": i.name, "category": c.name, "price": i.from_price,
                          "variants": [{"id": v.id, "name": v.name, "price": v.price,
                                        "new_price": (e.get("prices") or {}).get(v.id)} for v in i.variants],
                          "new_price": e.get("price"), "hidden": bool(e.get("hidden")), "custom": False})
    for d in edits.get("custom") or []:
        items.append({"id": d["id"], "name": d["name"], "category": "Extra: " + (d.get("category") or "Specials"),
                      "price": d["price"], "variants": [], "new_price": None, "hidden": bool(d.get("hidden")),
                      "custom": True})
    return {"items": items, "categories": [{"id": c.id, "name": c.name} for c in base.categories]}


def _full_name(user: dict) -> str:
    return " ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x)

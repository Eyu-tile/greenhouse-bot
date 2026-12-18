"""The GREEN HOUSE Mini App: the ordering screen that opens inside Telegram.

The page itself is static (webapp/); this module serves it, plus a small JSON API:
  GET  /api/menu   the live menu, prices, drink suggestions and payment options
  POST /api/me     the customer's saved phone and address (to fill the form in)
  POST /api/order  place the order

Telegram signs the data it hands to a Mini App (initData) with the bot's token, so the API
knows which Telegram user is ordering and nobody can order in someone else's name.
"""
from __future__ import annotations

import hashlib
import hmac
import json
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
    for c in m.categories:
        cats.append({"id": c.id, "name": c.name, "emoji": c.emoji})
        for i in c.items:
            img = _image(assets, i.photo)
            items.append({
                "id": i.id, "name": i.name, "desc": i.desc, "category": c.id,
                "price": i.price, "variants": [{"id": v.id, "name": v.name, "price": v.price} for v in i.variants],
                "best_seller": i.best_seller, "chef_special": i.chef_special,
                "image": img, "cutout": img.startswith("/assets/"),
            })
    return {
        "restaurant": {
            "name": r.name, "tagline": r.tagline, "subtitle": r.subtitle, "currency": r.currency,
            "address": r.address, "hours": r.hours, "phones": r.phones,
            "delivery_fee": r.delivery_fee, "delivery_note": r.delivery_note, "links": r.links,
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
    for p in sorted(WEBAPP_DIR.glob("*")):
        h.update(p.read_bytes())
    return h.hexdigest()[:10]


def routes(app) -> list:
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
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
        return JSONResponse({"name": user.get("first_name", ""), "phone": s.phone,
                             "address": s.address or s.last_address})

    async def order(request: Request):
        user, body = await _user(request)
        if not user:
            return JSONResponse({"error": "Please open this from the GREEN HOUSE bot in Telegram."}, 401)
        try:
            result = await bot.place_app_order(user, body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse(result)

    return [
        Route("/app", page, methods=["GET", "HEAD"]),
        Route("/app/", lambda r: RedirectResponse("/app"), methods=["GET"]),
        Mount("/app/static", StaticFiles(directory=WEBAPP_DIR), name="webapp"),
        Mount("/assets", StaticFiles(directory=bot.cfg.banner_path.parent), name="assets"),
        Route("/api/menu", menu, methods=["GET"]),
        Route("/api/me", me, methods=["POST"]),
        Route("/api/order", order, methods=["POST"]),
    ]


def _full_name(user: dict) -> str:
    return " ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x)

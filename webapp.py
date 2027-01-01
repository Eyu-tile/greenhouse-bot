"""The GREEN HOUSE Mini App: the ordering screen that opens inside Telegram.

The page itself is static (webapp/); this module serves it, plus a small JSON API:
  GET  /api/menu   the live menu, prices, drink suggestions and payment options
  POST /api/me     the customer's saved phone and address (to fill the form in)
  POST /api/order  place the order
  POST /api/my-orders       the customer's live order tracker
  POST /api/staff/board     the team's view of today's orders (what each role sees differs)
  POST /api/staff/action    accept / reject / ready / assign / take / out / done
  POST /api/staff/receipt   a transfer receipt screenshot (owner and cashier)
  POST /api/staff/team, /invite, /remove, /menu, /profile   team and shop settings
  POST /api/quote, /history, /places, /lang, /cancel, /rate, /verify-phone, /pay-status   customer extras
  POST /api/staff/duty, /applications, /application, /photo, /rules, /promos, /block, /cash, /report,
       /csv, /menu-edit   running the shop (ops.py, rules.py)
  GET  /chapa/callback, POST /chapa/webhook   online payments (chapa.py)

Telegram signs the data it hands to a Mini App (initData) with the bot's token, so the API
knows which Telegram user is ordering and nobody can order in someone else's name.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
from gzip import compress as gzip_bytes
import inspect
import json
import logging
import math
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl

import db
import builder as B
import receipt_check
import rules as R
from cards import photo_key
from watch import ANY_ORDER, MAX_WAIT
from i18n_extra import t
from menu import slug

log = logging.getLogger("greenhouse-bot")

HERE = Path(__file__).resolve().parent
WEBAPP_DIR = HERE / "webapp"
ASSETS_DIR = HERE / "assets"   # the only other folder served (never the project root)
MAX_AGE = 24 * 3600  # how long a Mini App session stays valid
STAFF_MAX_AGE = 12 * 3600  # staff sessions last one shift; reopen the app after that
MAX_JSON = 1 << 20    # 1 MB is plenty for any request the apps send
PRE_AUTH_JSON = 64 << 10   # read before knowing who sent it (no sign-in header): small requests only
MAX_FILE = 5 << 20    # a receipt or rider photo uploaded in the app
# RECEIPT_CHECK=off in the server's settings lets any picture through again (if an app update changes
# its payment screen before we update the check); the cashier still sees what the check made of it
HOLD_EACH, HOLD_ALL = 2, 2000  # long polls held per person, and in all (a held one is an idle socket: cheap)
RECEIPT_CHECK = os.environ.get("RECEIPT_CHECK", "on").strip().lower() not in ("off", "0", "no", "false")
MAX_RECEIPT = 3 << 20  # a receipt is kept in the database: a phone photo is ~0.3 MB once the app shrinks it
MAX_UPLOAD_JSON = MAX_FILE * 4 // 3 + (64 << 10)   # that file as base64, plus the rest of the request
MAX_RECEIPT_JSON = MAX_RECEIPT * 4 // 3 + (64 << 10)   # a receipt: refused while reading, not after unpacking
SLOW_REQUEST = 1.0    # seconds; slower requests are logged
UPLOAD_READ_SECONDS = 45    # a photo must arrive within this (a slow phone line sends 3 MB in well under that)
UPLOAD_QUEUE_SECONDS = 15   # how long a photo waits for its turn before "busy, try again"
BODY_READ_SECONDS = 20      # any other request body
BOARD_SHARE_SECONDS = 1.5  # a board made for one person is given to others in the same job for this long
MAX_PRICE = 10_000_000_00  # cents
# requests per user: (bucket size, refills per second)
LIMITS = {"order": (10, 10 / 60), "quote": (30, 30 / 60), "upload": (10, 10 / 60), "default": (60, 6.0),
          "payments": (6, 6 / 600)}
PAY_FRESH = 3600   # payment accounts change only from an app opened in the last hour (a copied old sign-in won't do)
CSP = ("default-src 'self'; script-src 'self' https://telegram.org; img-src 'self' data: blob: https:; "
       "style-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self'; "
       "frame-ancestors https://web.telegram.org https://*.telegram.org; "
       "object-src 'none'; base-uri 'none'; form-action 'self'")
# the app needs location (delivery pin) and nothing else from the phone
PERMISSIONS = "camera=(), microphone=(), payment=(), usb=(), serial=(), bluetooth=(), interest-cohort=(), geolocation=(self)"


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


def _signed_at(request, body: dict) -> int:
    """When Telegram signed this app session (its signature is checked before this is read)."""
    raw = request.headers.get("x-init-data") or (body.get("initData") if isinstance(body.get("initData"), str) else "")
    try:
        return int(dict(parse_qsl(raw or "", keep_blank_values=True)).get("auth_date", "0") or 0)
    except ValueError:
        return 0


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


_IMAGES: dict[tuple[str, str], tuple[str, str, str]] = {}   # the files only change with a deploy


def _images(assets: Path, photo: str) -> tuple[str, str, str]:
    """(full, tile, hero) pictures for a dish: our cut-out in three sizes, or the website photo."""
    key = (str(assets), photo or "")
    got = _IMAGES.get(key)
    if got is None:
        got = (photo or "",) * 3
        if photo and (assets / "cutouts" / f"{photo_key(photo)}.webp").exists():
            name = f"{photo_key(photo)}.webp"
            pick = lambda d: f"/assets/cutouts/{d}/{name}" if (assets / "cutouts" / d / name).exists() \
                else f"/assets/cutouts/{name}"
            got = (f"/assets/cutouts/{name}", pick("s"), pick("m"))
        _IMAGES[key] = got
    return got


def menu_payload(bot) -> dict:
    m = bot.menu
    r = m.restaurant
    assets = ASSETS_DIR
    cats, items = [], []
    sold_out = bot.sold_out
    for c in m.categories:
        cats.append({"id": c.id, "name": c.name, "emoji": c.emoji})
        for i in c.items:
            img, thumb, hero = _images(assets, i.photo)
            items.append({
                "id": i.id, "name": i.name, "desc": i.desc, "category": c.id,
                "price": i.price, "was": i.was,
                "variants": [{"id": v.id, "name": v.name, "price": v.price, "was": v.was} for v in i.variants],
                "best_seller": i.best_seller, "chef_special": i.chef_special,
                "image": img, "thumb": thumb, "hero": hero, "cutout": img.startswith("/assets/"),
                "sold_out": i.id in sold_out,
            })
    rules = bot.rules
    d = rules["delivery"]
    info = bot.open_info()
    sale = bot.live_sale()
    base_fee = r.delivery_fee if d["base_fee"] is None else d["base_fee"]
    pack = R.sale_packaging(rules["packaging"], sale)
    return {
        "open": info["open"],
        "open_info": info,
        "bot_username": _bot_username(bot),
        "announcement": bot.public_announcement(),
        "sale": bot.sale_info(),
        "delivery": {"base_fee": R.sale_price(sale, base_fee) if base_fee and R.sale_on_fee(sale) else base_fee,
                     "was": base_fee if base_fee and R.sale_on_fee(sale) else None, "per_km": d["per_km"],
                     "free_km": d["free_km"], "max_km": d["max_km"]},
        "schedule": rules["schedule"] if rules["schedule"]["enabled"] else None,
        "hours": rules["hours"] if rules["hours"]["enabled"] else None,
        "tz": bot.cfg.tz_offset_hours,
        "app_v": _version(),   # an app left open since an older update sees this and reloads itself
        "loyalty": ({"every": rules["loyalty"]["every"], "reward": rules["loyalty"]["reward"]}
                    if rules["loyalty"]["enabled"] else None),
        # take-away packing: what each menu section goes in, and the price of each box / foil (cents)
        "packaging": {"box": pack["box"], "foil": pack["foil"],
                      "was": ({"box": rules["packaging"]["box"], "foil": rules["packaging"]["foil"]} if pack is not rules["packaging"] else None),
                      "kinds": {c.id: R.pack_kind(rules["packaging"], c.id, c.name) for c in m.categories}},
        "restaurant": {
            "name": r.name, "tagline": r.tagline,
            "location": ({"lat": bot.shop_location[0], "lon": bot.shop_location[1]} if bot.shop_location else None), "subtitle": r.subtitle, "currency": r.currency,
            "address": r.address, "hours": r.hours, "phones": r.phones,
            "delivery_fee": r.delivery_fee, "prep_times": list(r.prep_times), "delivery_note": r.delivery_note, "links": r.links,
        },
        "categories": cats,
        "items": items,
        "builder": B.public(m.builder),
        "upsell": {
            "title": r.upsell_title,
            "items": [i.id for i in m.upsell_offers()],
            "trigger": [slug(c) for c in r.upsell_trigger_categories],
            "skip": [slug(c) for c in r.upsell_skip_categories],
        },
        "payments": {
            "cash": bot.customer_cash,   # the customer app (phone and table orders use the cash switch alone)
            "transfers": [{"index": n, "name": a["name"], "account": a["account"], "holder": a.get("holder", ""),
                           "kind": R.account_kind(a["name"])}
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
    """A fingerprint of the app's files: it changes with every update that touches them."""
    global _APP_VERSION
    if _APP_VERSION is None:
        h = hashlib.sha1()
        for p in sorted(WEBAPP_DIR.rglob("*")):
            if p.is_file():
                h.update(p.read_bytes())
        _APP_VERSION = h.hexdigest()[:10]
    return _APP_VERSION


_APP_VERSION: str | None = None


# ---- guards shared by every route -------------------------------------------------
class HttpError(Exception):
    """Ends a request with {"error": message} and this status."""

    def __init__(self, status: int, message: str, **extra) -> None:
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def guarded(handler):
    """Turn HttpError into a JSON answer instead of a crash."""
    @functools.wraps(handler)
    async def run(request):
        from starlette.responses import JSONResponse
        try:
            return await handler(request)
        except HttpError as e:
            return JSONResponse({"error": e.message, **e.extra}, e.status)
    return run


async def read_body(request, limit: int = MAX_JSON) -> bytes:
    """The request body, refusing anything over `limit` bytes before reading it all."""
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > limit:
        raise HttpError(413, t("en", "too_big"))
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HttpError(413, t("en", "too_big"))
        chunks.append(chunk)
    return b"".join(chunks)


def as_int(value, lang: str = "en", lo: int = -(2 ** 62), hi: int = 2 ** 62) -> int:
    """A whole number from a JSON body (or digits in a string), else a 400."""
    if isinstance(value, bool):
        raise HttpError(400, t(lang, "bad_request"))
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,18}", value.strip()):
        value = int(value.strip())
    if not isinstance(value, int) or not lo <= value <= hi:
        raise HttpError(400, t(lang, "bad_request"))
    return value


def as_price(value, lang: str = "en") -> int:
    """A price typed in birr (e.g. 180 or "179.5") -> cents, more than 0, else a 400."""
    from menu import to_cents
    try:
        cents = to_cents(float(value))
    except (TypeError, ValueError, OverflowError):
        raise HttpError(400, "That price isn't a number.")
    if not 0 < cents <= MAX_PRICE:
        raise HttpError(400, "The price must be more than 0.")
    return cents


class RateLimiter:
    """A small token bucket per user and kind of request, kept in memory."""

    def __init__(self, limits: dict | None = None) -> None:
        self.limits = limits or LIMITS
        self.buckets: dict = {}

    def allow(self, user_id: int, kind: str, now: float | None = None) -> bool:
        size, rate = self.limits.get(kind) or self.limits["default"]
        now = now or time.monotonic()
        tokens, at = self.buckets.get((user_id, kind), (size, now))
        tokens = min(size, tokens + (now - at) * rate)
        ok = tokens >= 1
        self.buckets[(user_id, kind)] = (tokens - 1 if ok else tokens, now)
        if len(self.buckets) > 20000:  # forget people who stopped tapping
            self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 600}
        return ok


def _kind(path: str) -> str:
    return {"/api/order": "order", "/api/quote": "quote", "/api/receipt": "upload",
            "/api/rider/apply": "upload", "/api/staff/order": "order", "/api/staff/quote": "quote",
            "/api/staff/attach": "upload"}.get(path, "default")


def _wait_of(body: dict) -> float:
    """How long an app is willing to wait for a change (0: answer now)."""
    w = body.get("wait") if isinstance(body, dict) else None
    if isinstance(w, bool) or not isinstance(w, (int, float)) or w != w:
        return 0.0
    return max(0.0, min(float(w), MAX_WAIT))


def decode_upload(value) -> tuple[bytes, str] | None:
    """A file sent by the app as a data: URL (or bare base64) -> (bytes, "photo" | "pdf"), or None if it
    isn't a JPEG, PNG, WebP or PDF under MAX_FILE. The bytes are checked, not the name the phone gave it."""
    import base64
    import binascii
    if not isinstance(value, str) or not value:
        return None
    raw = value.split(",", 1)[1] if value.startswith("data:") else value
    if len(raw) > MAX_FILE * 4 // 3 + 8:
        return None
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not data or len(data) > MAX_FILE:
        return None
    if data[:4] == b"%PDF":
        return data, "pdf"
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return data, "photo"
    return None


class Guard:
    """Security headers, cache rules for static files, and a log line for slow requests."""

    def __init__(self, app, page: bool = False, cache: str = "") -> None:
        self.app, self.page, self.cache = app, page, cache

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.monotonic()
        status = [0]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                status[0] = message["status"]
                headers = [(k, v) for k, v in message.get("headers", [])
                           if not (self.cache and k.lower() == b"cache-control")]
                headers += [(b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy", b"strict-origin-when-cross-origin"),
                            (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
                            (b"permissions-policy", PERMISSIONS.encode()),
                            (b"x-permitted-cross-domain-policies", b"none")]
                # answers with people's details (phone, address, orders) are never kept by a browser or proxy
                if (not self.cache and scope.get("path", "").startswith("/api/")
                        and not any(k.lower() == b"cache-control" for k, _ in headers)):
                    headers.append((b"cache-control", b"no-store"))
                if self.page:
                    headers.append((b"content-security-policy", CSP.encode()))
                if self.cache == "static":  # app files carry ?v=<version>: a new version is a new URL
                    versioned = b"v=" in scope.get("query_string", b"")
                    headers.append((b"cache-control",
                                    b"public, max-age=31536000, immutable" if versioned else b"no-cache"))
                elif self.cache:
                    headers.append((b"cache-control", self.cache.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            # a long poll waits on purpose: only the time spent working counts
            took = time.monotonic() - start - (scope.get("state") or {}).get("waited", 0.0)
            if took > SLOW_REQUEST:
                log.warning("slow request: %s %s -> %s in %d ms", scope.get("method"), scope.get("path"),
                            status[0], took * 1000)


def routes(app) -> list:
    from starlette.middleware import Middleware
    from starlette.middleware.gzip import GZipMiddleware
    # gzip level 5: JSON comes out the same size as at 9 in a fifth of the time; PDFs and pictures are
    # already packed, so they go as they are (older Starlette has no such option: then only the level)
    gzip = {"minimum_size": 1000, "compresslevel": 5}
    if "exclude_content_types" in inspect.signature(GZipMiddleware.__init__).parameters:
        gzip["exclude_content_types"] = ("application/pdf", "image/jpeg", "image/png", "image/webp", "image/gif",
                                         "font/woff", "font/woff2", "application/zip", "application/gzip")
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
    from telegram.error import TelegramError

    from ops import NeedPhone
    from staff import ADMIN, KITCHEN, OPERATOR, OWNER, RIDER, WAITER, ActionError, NeedRider, pin_from_address, valid_point
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles

    bot = app.bot_data["restaurant_bot"]
    token = app.bot.token
    version = _version()
    index = (WEBAPP_DIR / "index.html").read_text(encoding="utf-8").replace("{{V}}", version)
    limiter = RateLimiter()

    def lang_of_user(user: dict | None) -> str:
        if not user:
            return "en"
        try:
            return bot.lang_for(user["id"])
        except Exception:
            return "en"

    async def page(_: Request):
        # the menu comes inside the page: the app can draw it without waiting for a second request
        try:
            data = json.dumps(menu_payload(bot), separators=(",", ":"), ensure_ascii=False)
            data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            html = index.replace("<!--MENU-->", f'<script type="application/json" id="menu-data">{data}</script>', 1)
        except Exception:   # noqa: BLE001 - the app fetches /api/menu itself
            log.exception("menu for the page")
            html = index
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    async def menu(request: Request):
        body = json.dumps(menu_payload(bot), separators=(",", ":"), ensure_ascii=False).encode()
        etag = '"' + hashlib.sha1(body).hexdigest()[:20] + '"'
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if etag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    uploads = asyncio.Semaphore(4)   # big bodies (photos) read at once: memory stays small on a small server
    uploading: set[int] = set()      # people sending a photo right now

    async def _user(request: Request, max_age: int = MAX_AGE, limit: int = MAX_JSON) -> tuple[dict | None, dict]:
        # The app sends its Telegram sign-in in a header too: checked before the body is read, so a stranger
        # can't make the server read and parse megabytes. Without it (an app page opened before this
        # version) only a small body is accepted.
        head = request.headers.get("x-init-data", "")
        user = None
        if head:
            user = verify_init_data(head, token, max_age)
            if not user:
                return None, {}
        else:
            limit = min(limit, PRE_AUTH_JSON)
        try:
            if limit > MAX_JSON:
                # a photo: one at a time per person, a few at once in all, and sent within a time limit, so
                # someone sending very slowly can't keep everyone else's receipts waiting
                if user["id"] in uploading:
                    raise HttpError(429, t(lang_of_user(user), "slow_down"))
                uploading.add(user["id"])
                try:
                    try:
                        await asyncio.wait_for(uploads.acquire(), UPLOAD_QUEUE_SECONDS)
                    except asyncio.TimeoutError:
                        raise HttpError(503, "Busy right now. Please try again in a moment.") from None
                    try:
                        raw = await asyncio.wait_for(read_body(request, limit), UPLOAD_READ_SECONDS)
                    finally:
                        uploads.release()
                finally:
                    uploading.discard(user["id"])
            else:
                raw = await asyncio.wait_for(read_body(request, limit), BODY_READ_SECONDS)
            body = json.loads(raw or b"null")
        except asyncio.TimeoutError:
            raise HttpError(408, "That took too long to arrive. Please try again.") from None
        except (ValueError, RecursionError):
            return None, {}
        if not isinstance(body, dict):
            return None, {}
        if user is None:
            user = verify_init_data(str(body.get("initData", "")), token, max_age)
        if user and not limiter.allow(user["id"], _kind(request.url.path)):
            raise HttpError(429, t(lang_of_user(user), "slow_down"))
        return user, body

    def _no_user() -> JSONResponse:
        return JSONResponse({"error": t("en", "open_in_telegram")}, 401)

    async def me(request: Request):
        user, _ = await _user(request)
        if not user:
            return _no_user()
        s = bot.store.get_session(user["id"], user["id"], _full_name(user))
        role = bot.role_of(user["id"])
        if role == OWNER and bot.store.staff_member(user["id"]) is None:  # so the team list shows their name
            bot.store.add_staff(user["id"], OWNER, _full_name(user), user.get("username", ""))
            bot.forget_roles()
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
                             "awaiting_receipt": bot.awaiting_receipt(user["id"]),
                             "rider_app": bot.application_status(user["id"]),
                             "to_rate": bot.to_rate(user["id"]),
                             "trusted": bool(s.phone_verified or bot.store.count_orders(user["id"], ("delivered",)))})

    async def join(request: Request):
        """A team invite opened in the app (t.me/<bot>?startapp=join-<code>): join, then the app shows the dashboard."""
        user, body = await _user(request, limit=PRE_AUTH_JSON)
        if not user:
            return _no_user()
        if not bot.chat_limits.allow(user["id"], "join"):
            return JSONResponse({"error": "Too many tries. Wait a little and open the link again."}, 429)
        s = bot.store.get_session(user["id"], user["id"], _full_name(user))
        try:
            role = bot.redeem_invite(user, str(body.get("code", ""))[:64], s.phone)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 409)
        if role is None:
            current = bot.role_of(user["id"])
            if current:   # opened their own link again: they're already in
                return JSONResponse({"ok": True, "role": current, "already": True})
            return JSONResponse({"error": "That invite link has expired or was already used. "
                                          "Ask the manager for a new one."}, 410)
        bot.app.create_task(bot.welcome_member(bot.app, user, role))
        return JSONResponse({"ok": True, "role": role})

    async def order(request: Request):
        user, body = await _user(request)
        if not user:
            return _no_user()
        try:
            result = await bot.place_app_order(user, body)
        except NeedPhone as e:
            return JSONResponse({"error": str(e), "need": "phone"}, 400)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse(result)

    async def receipt_upload(request: Request):
        """The telebirr / bank receipt, uploaded in the app instead of sent in the chat."""
        user, body = await _user(request, limit=MAX_RECEIPT_JSON)
        if not user:
            return _no_user()
        lang = lang_of_user(user)
        got = await asyncio.to_thread(decode_upload, body.get("file"))   # megabytes of base64: off the loop
        if not got or len(got[0]) > MAX_RECEIPT:
            return JSONResponse({"error": t(lang, "bad_file")}, 400)
        # Only a payment screen the check knows (telebirr, CBE, Awash, Dashen, USSD) gets in: selfies, food photos and the like are turned away
        # here, in a few milliseconds and without keeping them. PDFs (the bank's receipt) go to the cashier.
        # Other banks and wallets the owner added have screens the check doesn't know: those go to the cashier.
        check, fp = "pdf", ""
        if got[1] == "photo":
            seen = await asyncio.to_thread(receipt_check.look, got[0])   # one decode: the check and the fingerprint
            check, fp = seen.kind or "", seen.fp
            wait = bot.awaiting_receipt(user["id"])
            known = not wait or R.account_kind(wait["account"]["name"]) != "other"
            if not check and not known:
                check = "other"
            if not check and RECEIPT_CHECK:
                log.info("receipt refused by the check (chat %s)", user["id"])
                return JSONResponse({"error": t(lang, "not_receipt")}, 400)
        try:
            return JSONResponse(await bot.receipt_from_app(user, *got, check=check, fp=fp))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)

    async def rider_apply(request: Request):
        """The rider form: phone (shared from Telegram), vehicle, plate, and an optional photo."""
        user, body = await _user(request, limit=MAX_UPLOAD_JSON)
        if not user:
            return _no_user()
        lang = lang_of_user(user)
        photo = None
        if body.get("photo"):
            got = decode_upload(body.get("photo"))
            if not got or got[1] != "photo":
                return JSONResponse({"error": t(lang, "bad_photo")}, 400)
            photo = got[0]
        try:
            return JSONResponse(await bot.apply_from_app(user, body, photo))
        except NeedPhone as e:
            return JSONResponse({"error": str(e), "need": "phone"}, 400)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)

    held: dict[int, int] = {}   # long polls each person holds right now
    # Boards already turned into JSON: when an order changes, every staff phone asks at the same moment, and
    # the people with the same job get the same board. (role, person or 0) -> (when, what it was made from, JSON)
    boards: dict[tuple, tuple] = {}

    async def _waiting(request: Request, key: int, body: dict, who: int) -> bool:
        """Hold a long poll; note how long, so the slow-request log leaves the waiting out. At most
        HOLD_EACH per person and HOLD_ALL in all (a held request is an open socket): past that, no wait.
        False when the phone went away meanwhile (it gave up on this request): nothing left to build."""
        if held.get(who, 0) >= HOLD_EACH or sum(held.values()) >= HOLD_ALL:
            return True
        held[who] = held.get(who, 0) + 1
        t0 = time.monotonic()
        try:
            await bot.watch.wait(key, body.get("since"), _wait_of(body))
        finally:
            held[who] -= 1
            if not held[who]:
                del held[who]
        request.state.waited = time.monotonic() - t0
        return request.state.waited < 0.5 or not await request.is_disconnected()

    async def my_orders(request: Request):
        """The customer's recent orders. With since + wait: held until one of them changes (long poll)."""
        user, body = await _user(request)
        if not user:
            return _no_user()
        uid = user["id"]
        if not await _waiting(request, uid, body, uid):
            return Response(status_code=204)
        v = bot.watch.version(uid)   # read before the orders: a change in between only means one more poll
        cfg = bot.__dict__.get("config_v", 0)
        if v == body.get("since") and _wait_of(body) >= 20 and getattr(request.state, "waited", 0) >= 15:
            # the usual answer of an app left open: nothing happened. Say so in a few bytes, no database.
            # (A short wait is a tracker following the rider's dot, which moves without a new version.)
            return JSONResponse({"same": True, "v": v, "cfg": cfg})
        return JSONResponse({"orders": await asyncio.to_thread(bot.customer_orders, uid), "v": v, "cfg": cfg})

    async def _staff(request: Request, *roles: str, limit: int | None = None):
        """(user, role, body) for a team member, or a JSON error response."""
        user, body = await (_user(request, STAFF_MAX_AGE, limit=limit) if limit else _user(request, STAFF_MAX_AGE))
        if not user:
            return None, None, body, JSONResponse({"error": "Please open this from the bot in Telegram."}, 401)
        role = bot.role_of(user["id"])
        if role is None:
            return user, role, body, JSONResponse({"error": "This screen is for the GREEN HOUSE team."}, 403)
        if roles and role not in roles:
            return user, role, body, JSONResponse({"error": "Only the owner can do this." if roles == (OWNER,) else "This isn't part of your job here."}, 403)
        return user, role, body, None

    async def board(request: Request):
        """The team's board. With since + wait: held until an order changes, or `wait` seconds pass."""
        user, role, body, err = await _staff(request)
        if err:
            return err
        if not await _waiting(request, ANY_ORDER, body, user["id"]):
            return Response(status_code=204)
        if role == OWNER and body.get("as") in (ADMIN, OPERATOR, KITCHEN, RIDER, WAITER):
            role = body["as"]   # the owner looks at what that job's screen shows (look only: actions use their real role)
        v = bot.watch.version(ANY_ORDER)
        now = time.time()
        # riders, operators and waiters see their own orders; everyone else in a job sees the same board
        key = (role, user["id"] if role in (RIDER, OPERATOR, WAITER) else 0)
        made = (v, bot.store.changes)
        hit = boards.get(key)
        if not (hit and hit[1] == made and now - hit[0] < BOARD_SHARE_SECONDS):
            # ("now" is when it was made: the screens count minutes and seconds, so 1.5 s older is fine)
            body = json.dumps({**bot.board(user["id"], role), "v": v}, ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode()
            if len(boards) > 200:
                boards.clear()
            hit = boards[key] = [now, made, body, None]
        if len(hit[2]) >= 1000 and "gzip" in request.headers.get("accept-encoding", ""):
            if hit[3] is None:   # compressed once for everyone who gets it
                hit[3] = gzip_bytes(hit[2], 5)
            return Response(hit[3], media_type="application/json",
                            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return Response(hit[2], media_type="application/json", headers={"Vary": "Accept-Encoding"})

    async def action(request: Request):
        user, role, body, err = await _staff(request)
        if err:
            return err
        order_id = as_int(body.get("id"))
        eta = as_int(body["eta"], lo=0, hi=10_000) if body.get("eta") not in (None, "") else None
        rider = as_int(body["rider"]) if body.get("rider") not in (None, "") else None
        actor = {"id": user["id"], "role": role, "name": bot.staff_name(user["id"], user.get("first_name", ""))}
        code = body.get("code")
        code = str(code)[:12] if isinstance(code, (str, int)) and not isinstance(code, bool) else None
        try:
            o = await bot.change_order(order_id, str(body.get("action", "")), actor, eta=eta, rider_id=rider,
                                       code=code or None, reason=body.get("reason"))
        except ActionError as e:
            return JSONResponse({"error": str(e), "need_rider": isinstance(e, NeedRider),
                                 "board": bot.board(user["id"], role), "v": bot.watch.version(ANY_ORDER)}, 409)
        v = bot.watch.version(ANY_ORDER)   # the board below already has this change: the app waits past it
        return JSONResponse({"ok": True, "order": bot.order_json(o, role, user["id"]),
                             "board": bot.board(user["id"], role), "v": v})

    def _staff_cart(body) -> dict:
        m = bot.menu
        raw = body.get("cart")
        return {str(k): v for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 99
                and m.is_valid_key(str(k))} if isinstance(raw, dict) else {}

    async def staff_quote(request: Request):
        """The price of an order taken by phone or at a table (no promo, no customer's loyalty stamps)."""
        _, _, body, err = await _staff(request, OWNER, OPERATOR, WAITER)
        if err:
            return err
        ful = str(body.get("fulfillment") or "pickup")
        ful = ful if ful in ("delivery", "pickup", db.DINEIN) else "pickup"
        pin = valid_point(body.get("lat"), body.get("lon")) if ful == "delivery" else None
        return JSONResponse(bot.quote(_staff_cart(body), ful, pin, None, "", lang="en"))

    async def staff_order(request: Request):
        """An order the operator took on the phone, or a waiter at a table."""
        user, role, body, err = await _staff(request, OWNER, OPERATOR, WAITER)
        if err:
            return err
        actor = {"id": user["id"], "role": role, "name": bot.staff_name(user["id"], user.get("first_name", ""))}
        try:
            o = await bot.place_staff_order(actor, body)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"ok": True, "order": bot.order_json(o, role, user["id"]),
                             "board": bot.board(user["id"], role), "v": bot.watch.version(ANY_ORDER)})

    async def attach_receipt(request: Request):
        """The operator adds the payment screenshot a phone customer sent them."""
        user, role, body, err = await _staff(request, OWNER, OPERATOR, limit=MAX_RECEIPT_JSON)
        if err:
            return err
        got = await asyncio.to_thread(decode_upload, body.get("file"))
        if not got or len(got[0]) > MAX_RECEIPT:
            return JSONResponse({"error": "That file can't be used. Send a photo or a PDF under 3 MB."}, 400)
        check, fp = "pdf", ""
        if got[1] == "photo":
            seen = await asyncio.to_thread(receipt_check.look, got[0])
            check, fp = seen.kind or "", seen.fp   # unknown: shown as not checked, not as "another bank"
        actor = {"id": user["id"], "role": role, "name": bot.staff_name(user["id"], user.get("first_name", ""))}
        try:
            await bot.attach_receipt(actor, as_int(body.get("id") or 0), got[0], got[1], check, fp)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"ok": True, "board": bot.board(user["id"], role), "v": bot.watch.version(ANY_ORDER)})

    async def receipt(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN, OPERATOR)
        if err:
            return err
        o = bot.store.get_order(as_int(body.get("id") or 0))
        if not o or not o.receipt_file:
            return JSONResponse({"error": "No receipt for this order."}, 404)
        if o.receipt_file == db.APP_RECEIPT:   # uploaded in the app: kept in our database
            got = await asyncio.to_thread(bot.store.get_receipt, o.id)
            if not got:
                return JSONResponse({"error": "No receipt for this order."}, 404)
            kind, data = got
            media = ("application/pdf" if kind == "pdf" else "image/png" if data[:4] == b"\x89PNG"
                     else "image/webp" if data[:4] == b"RIFF" else "image/jpeg")
            bot.receipt_opened(o.id, user["id"])   # shown on their screen: they may now tap VERIFIED
            return Response(data, media_type=media, headers={"Cache-Control": "private, max-age=3600"})
        try:
            f = await app.bot.get_file(o.receipt_file)
            data = bytes(await f.download_as_bytearray())
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't load the receipt: {e}"}, 502)
        kind = "application/pdf" if data[:4] == b"%PDF" else "image/jpeg"
        bot.receipt_opened(o.id, user["id"])
        return Response(data, media_type=kind, headers={"Cache-Control": "private, max-age=3600"})

    async def team(request: Request):
        _, role, _, err = await _staff(request, OWNER)
        return err or JSONResponse(bot.team_json(role))

    async def invite(request: Request):
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        new_role = str(body.get("role", ""))
        if new_role not in bot.team_json(role)["can_invite"]:
            return JSONResponse({"error": "You can't invite that role."}, 403)
        code = bot.store.create_invite(new_role, user["id"])
        return JSONResponse({"link": bot.invite_link(code), "role": new_role})

    async def remove(request: Request):
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        target = as_int(body.get("id"))
        their_role = bot.role_of(target)
        if target in bot.cfg.owner_ids:
            return JSONResponse({"error": "Owners are set in the hosting settings (OWNER_IDS)."}, 403)
        if target == user["id"]:
            return JSONResponse({"error": "You can't remove yourself."}, 403)
        if their_role == RIDER:
            problem = bot.rider_leave_problem(target)
            if problem:
                return JSONResponse({"error": problem}, 409)
        bot.store.remove_staff(target)
        bot.forget_roles()
        if their_role == RIDER:
            await bot.release_rider_jobs(target)
        return JSONResponse(bot.team_json(role))

    async def shop(request: Request):
        """The shop's open/closed switch (owner and cashier); its map location and sold-out dishes (owner only)."""
        _, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        if role != OWNER and (body.get("shop_location") or body.get("item")):
            return JSONResponse({"error": "Only the owner can change this."}, 403)
        if body.get("shop_location"):
            where = body["shop_location"]
            point = valid_point(*(list(where) + [None, None])[:2]) if isinstance(where, (list, tuple)) else None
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
                v = float(body[k]) if body.get(k) is not None else None
            except (TypeError, ValueError, OverflowError):
                return None
            return v if v is None or math.isfinite(v) else None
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
            bot.forget_roles()
        bot.store.set_staff_phone(user["id"], phone)
        return JSONResponse({"phone": phone})

    # ---- customer extras -----------------------------------------------------
    async def _customer(request: Request):
        user, body = await _user(request)
        if not user:
            return None, body, _no_user()
        return user, body, None

    async def quote(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        m = bot.menu
        cart = {str(k): v for k, v in (body.get("cart") or {}).items()
                if isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 99 and m.is_valid_key(str(k))} \
            if isinstance(body.get("cart"), dict) else {}
        pin = valid_point(body.get("lat"), body.get("lon"))
        promo = body.get("promo")
        q = bot.quote(cart, str(body.get("fulfillment") or "pickup"), pin, user["id"],
                      promo if isinstance(promo, str) else "")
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
        if not isinstance(body.get("lang"), str) or body["lang"] not in LANGS:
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
            await bot.customer_cancel(user["id"], as_int(body.get("id") or 0, lang_of_user(user)))
        except (ActionError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 409)
        return JSONResponse({"orders": bot.customer_orders(user["id"])})

    async def rate(request: Request):
        user, body, err = await _customer(request)
        if err:
            return err
        try:
            o = await bot.rate(user["id"], as_int(body.get("id") or 0, lang_of_user(user)), body.get("food"),
                               body.get("rider"), body.get("feedback"), body.get("tags"))
        except (TypeError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        return JSONResponse({"rating": o.rating, "rider_rating": o.rider_rating, "feedback": o.feedback})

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
            return JSONResponse({"error": t(lang_of_user(user), "payment_not_found")}, 404)
        return JSONResponse(await bot.complete_chapa(p["tx_ref"]))

    async def pay_cancel(request: Request):
        """"Pay another way": the customer's open Chapa checkout is cancelled."""
        user, body, err = await _customer(request)
        if err:
            return err
        try:
            res = await bot.cancel_chapa(user["id"], str(body.get("tx_ref", "")))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 404)
        return JSONResponse(res)

    async def chapa_callback(request: Request):
        ref = request.query_params.get("trx_ref") or request.query_params.get("tx_ref") or ""
        if not ref:
            try:
                data = json.loads(await read_body(request) or b"{}")
                ref = (data.get("trx_ref") or data.get("tx_ref") or "") if isinstance(data, dict) else ""
            except ValueError:
                pass
        if ref:
            await bot.complete_chapa(str(ref)[:100])  # never trusted as is: complete_chapa asks Chapa itself
        return JSONResponse({"ok": True})

    async def chapa_webhook(request: Request):
        raw = await read_body(request)
        chapa = bot.chapa
        if not chapa or not chapa.signature_ok(raw, request.headers):
            return JSONResponse({"error": "bad signature"}, 401)
        try:
            data = json.loads(raw)
        except ValueError:
            return JSONResponse({"ok": True})
        ref = (data.get("tx_ref") or data.get("trx_ref")) if isinstance(data, dict) else None
        if ref:
            await bot.complete_chapa(str(ref)[:100])
        return JSONResponse({"ok": True})

    # ---- running the shop ------------------------------------------------------
    async def duty(request: Request):
        user, role, body, err = await _staff(request, RIDER)
        if err:
            return err
        bot.set_duty(user["id"], bool(body.get("on")))
        return JSONResponse(bot.board(user["id"], role))

    async def applications(request: Request):
        _, _, _, err = await _staff(request, OWNER)
        return err or JSONResponse({"applications": bot.applications_json()})

    async def application(request: Request):
        user, _, body, err = await _staff(request, OWNER)
        if err:
            return err
        try:
            await bot.decide_application(as_int(body.get("id") or 0), bool(body.get("approve")), user["id"])
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 409)
        return JSONResponse({"applications": bot.applications_json()})

    async def photo(request: Request):
        _, _, body, err = await _staff(request, OWNER)
        if err:
            return err
        a = bot.store.application(as_int(body.get("id") or 0))
        if not a or not a["photo_file"]:
            return JSONResponse({"error": "No photo."}, 404)
        try:
            f = await app.bot.get_file(a["photo_file"])
            data = bytes(await f.download_as_bytearray())
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't load the photo: {e}"}, 502)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    async def announcement(request: Request):
        """The pop-up in the customer app: the owner reads it, and changes it with `save`."""
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        if body.get("save") is not None and role != OWNER and R.has_account_number(body["save"]):
            return JSONResponse({"error": R.ACCOUNT_IN_TEXT}, 400)
        if body.get("save") is not None:
            try:
                bot.save_announcement(body["save"], user["id"])
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 400)
        if body.get("broadcast"):
            try:
                bot.start_broadcast(user["id"])
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 400)
        a = dict(bot.announcement)
        b = bot.broadcast_info
        return JSONResponse({"announcement": a or None, "live": bot.public_announcement(),
                             "reach": bot.offer_reach(), "can_send": bot.broadcast_ready(),
                             "broadcast": {k: b.get(k) for k in ("ann_id", "at", "total", "sent", "failed", "done",
                                                                  "stopped")} if b else None,
                             "codes": sorted(bot.promos), "categories": [{"id": c.id, "name": c.name, "emoji": c.emoji}
                                                                        for c in bot.menu.categories]})

    async def daily(request: Request):
        """The daily message to customers: the owner reads it, changes it with `save`, tries it with `test`."""
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        if body.get("save") is not None and role != OWNER and R.has_account_number(body["save"]):
            return JSONResponse({"error": R.ACCOUNT_IN_TEXT}, 400)
        if body.get("save") is not None:
            try:
                bot.save_daily(dict(body["save"]), user["id"])
            except (ValueError, TypeError) as e:
                return JSONResponse({"error": str(e)}, 400)
        if body.get("test"):
            try:
                draft = body.get("draft") if isinstance(body.get("draft"), dict) else None
                await bot.send_daily_test(user["id"], draft)
            except Exception as e:  # noqa: BLE001 - shown to the manager
                log.warning("daily test to %s failed: %s", user["id"], type(e).__name__)
                return JSONResponse({"error": "Couldn't send it to you. Open the bot chat, press Start, and try "
                                              "again."}, 400)
        return JSONResponse(bot.daily_json())

    shown = {}   # the pop-up's picture, decoded once per announcement (not on every request)

    async def banner(request: Request):
        key = bot.announcement.get("id")
        if shown.get("key") != key:
            data = bot.announcement_image()
            kind = ("image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else
                    "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else "image/jpeg")
            shown.update(key=key, data=data, kind=kind)
        if not shown["data"]:
            return Response(status_code=404)
        return Response(shown["data"], media_type=shown["kind"],
                        headers={"Cache-Control": "public, max-age=604800, immutable"})

    async def rules_(request: Request):
        _, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        if body.get("rules") is not None:
            if role != OWNER:
                return JSONResponse({"error": "Only the owner can change the shop rules."}, 403)
            try:
                bot.save_rules(body["rules"])
            except (TypeError, ValueError) as e:
                return JSONResponse({"error": str(e) or "Check the rules."}, 400)
        pack = bot.rules["packaging"]
        return JSONResponse({"rules": bot.rules, "open_info": bot.open_info(),
                             "restaurant_fee": bot.menu.restaurant.delivery_fee,
                             "sections": [{"id": c.id, "name": c.name, "kind": R.pack_kind(pack, c.id, c.name)}
                                          for c in bot.menu.categories]})

    async def promos(request: Request):
        _, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        from rules import clean_code, clean_promo
        all_ = bot.promos
        if body.get("code"):
            if role != OWNER:
                return JSONResponse({"error": "Only the owner can change promo codes."}, 403)
            code = clean_code(body["code"] if isinstance(body["code"], str) else "")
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

    async def sale(request: Request):
        """The discount on the menu for some days. Managers see it; only the owner sets or ends it."""
        user, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        from rules import clean_sale
        if body.get("off") or body.get("sale"):
            if role != OWNER:
                return JSONResponse({"error": "Only the owner can change the discount."}, 403)
            if body.get("off"):
                bot.store.delete_setting("sale")
                log.info("menu discount ended by %s", user["id"])
            else:
                try:
                    s = clean_sale(body["sale"] if isinstance(body["sale"], dict) else {}, bot.menu,
                                   bot.cfg.tz_offset_hours)
                except ValueError as e:
                    return JSONResponse({"error": str(e)}, 400)
                bot._save_json("sale", s)
                log.info("menu discount set by %s", user["id"])
        base = bot.menu
        return JSONResponse({"sale": bot.sale_info(staff=True), "tz": bot.cfg.tz_offset_hours,
                             "categories": [{"id": c.id, "name": c.name, "emoji": c.emoji} for c in base.categories],
                             "items": [{"id": i.id, "name": i.name, "category": i.category_id} for i in base.items]})

    async def payments(request: Request):
        """Cash on/off and the accounts customers transfer to. Managers see them; only the owner changes them,
        because a changed account number sends customers' money somewhere else."""
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        live = True
        if "save" in body:
            if role != OWNER:
                log.warning("SECURITY: %s (%s) tried to change the payment accounts", user["id"], role)
                return JSONResponse({"error": "Only the owner can change the payment accounts."}, 403)
            if time.time() - _signed_at(request, body) > PAY_FRESH:
                return JSONResponse({"error": "For safety, close the app and open it again from the bot, then save."}, 401)
            if not limiter.allow(user["id"], "payments"):
                return JSONResponse({"error": "Too many changes: wait a few minutes."}, 429)
            try:
                live = (await bot.save_payments(body["save"], user["id"]))["live"]
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 400)
            bot.waiter.set_menu(bot.menu)
        p = bot.payments
        wait = bot.pending_payments(user["id"]) if role == OWNER else None
        return JSONResponse({"cash": p["cash"], "accounts": p["accounts"], "can_edit": role == OWNER, "max": R.MAX_ACCOUNTS,
                             "live": live, "waiting": {"cash": wait["data"]["cash"], "accounts": wait["data"]["accounts"]}
                             if wait else None})

    async def builder_settings(request: Request):
        """Build your own burger: the owner sets the pieces and their prices, and switches it on."""
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        if body.get("save") is not None:
            if role != OWNER and R.has_account_number(body["save"]):
                return JSONResponse({"error": R.ACCOUNT_IN_TEXT}, 400)
            try:
                await bot.save_builder(body["save"], user["id"], role)
            except ValueError as e:
                return JSONResponse({"error": str(e)}, 400)
            bot.waiter.set_menu(bot.menu)
        b = bot.builder
        return JSONResponse({**b, "looks": B.LOOKS, "groups_order": B.GROUPS, "limits": B.GROUP_LIMITS})

    async def block(request: Request):
        user, _, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        target = as_int(body.get("id"))
        if not target:
            return JSONResponse({"error": "This order was taken by phone or at a table: there's no account to block."}, 400)
        if bot.role_of(target):
            return JSONResponse({"error": "That's someone on the team."}, 400)
        bot.set_blocked(target, bool(body.get("block")), user["id"], str(body.get("name") or "")[:60])
        return JSONResponse(bot.team_extra())

    async def cash(request: Request):
        user, role, body, err = await _staff(request, OWNER, ADMIN)
        if err:
            return err
        ids = body.get("order_ids")
        if ids is not None:
            if not isinstance(ids, list) or len(ids) > 500:
                raise HttpError(400, "Bad request.")
            ids = [as_int(i) for i in ids]
        done = await bot.settle_cash(as_int(body.get("rider") or 0), user["id"], order_ids=ids)
        if not done:
            return JSONResponse({"error": "That rider holds no cash."}, 409)
        return JSONResponse({"settled": done, "board": bot.board(user["id"], role)})

    def _days(body) -> int:
        d = body.get("days")
        try:
            return max(1, min(90, as_int(d))) if d not in (None, "") else 1
        except HttpError:
            return 1

    async def report(request: Request):
        _, _, body, err = await _staff(request, OWNER)
        if err:
            return err
        rep = bot.report(_days(body))
        rep["handovers"] = bot.store.handovers_since(rep["from"])
        return JSONResponse(rep)

    async def day_sheet(request: Request):
        """A day order by order: every order and who did what for the cashier and the owner, a rider's own
        deliveries for a rider. back = how many days ago (0 today)."""
        user, role, body, err = await _staff(request, OWNER, ADMIN, RIDER)
        if err:
            return err
        try:
            back = max(0, min(60, as_int(body.get("back") or 0)))
        except HttpError:
            back = 0
        sheet = await asyncio.to_thread(bot.day_sheet, back, user["id"] if role == RIDER else None)
        return JSONResponse(sheet)

    async def csv_(request: Request):
        user, _, body, err = await _staff(request, OWNER)
        if err:
            return err
        try:
            await bot.send_csv(user["id"], _days(body))
        except TelegramError as e:
            return JSONResponse({"error": f"Couldn't send the file: {e}"}, 502)
        return JSONResponse({"ok": True})

    async def dish_photo_upload(request: Request):
        """A dish photo straight from the owner's phone: made into a plain JPEG (no hidden data), kept in the
        database, and given back as a link the menu can use."""
        _, _, body, err = await _staff(request, OWNER, limit=MAX_RECEIPT_JSON)
        if err:
            return err
        got = await asyncio.to_thread(decode_upload, body.get("file"))
        if not got or got[1] != "photo":
            return JSONResponse({"error": "Pick a photo (JPEG, PNG or WebP)."}, 400)
        data = await asyncio.to_thread(dish_jpeg, got[0])
        if not data:
            return JSONResponse({"error": "That photo couldn't be read. Try another one."}, 400)
        pid = hashlib.sha256(data).hexdigest()[:20]
        await asyncio.to_thread(bot.store.save_dish_photo, pid, data)
        origin = bot.cfg.webapp_url.rsplit("/app", 1)[0] if bot.cfg.webapp_url.startswith("https://") else ""
        return JSONResponse({"ok": True, "url": f"{origin}/app/dish/{pid}.jpg"})

    async def dish_photo(request: Request):
        pid = request.path_params["pid"]
        if not re.fullmatch(r"[0-9a-f]{20}", pid):
            return Response(status_code=404)
        data = await asyncio.to_thread(bot.store.get_dish_photo, pid)
        if not data:
            return Response(status_code=404)
        # the name is the photo's own fingerprint: a new photo gets a new name, so phones keep it a long time
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=2592000, immutable"})

    async def menu_edit(request: Request):
        """Change a price, hide a dish, or add / remove an extra dish (on top of the website menu)."""
        user, role, body, err = await _staff(request, OWNER)
        if err:
            return err
        if role != OWNER and R.has_account_number({k: v for k, v in body.items() if k not in ("item", "price")}):
            return JSONResponse({"error": R.ACCOUNT_IN_TEXT}, 400)
        from rules import new_custom_id
        edits = bot.menu_edits
        edits.setdefault("items", {})
        edits.setdefault("custom", [])
        base = bot.source.menu
        changed = False
        price_changes = []  # (dish, size, old, new) for the audit log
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
                        price = as_price(body["price"])
                        price_changes.append((custom["name"], "", custom.get("price"), price))
                        custom["price"] = price
                    if "photo" in body:
                        photo = str(body.get("photo") or "").strip()
                        if photo and not photo.startswith("https://"):
                            return JSONResponse({"error": "The photo must be an https:// link."}, 400)
                        custom["photo"] = photo[:500]
            else:
                e = edits["items"].setdefault(item_id, {})
                if "hidden" in body:
                    e["hidden"] = bool(body["hidden"])
                if "photo" in body:   # a photo of our own for a website dish ("" = the website's again)
                    photo = str(body.get("photo") or "").strip()
                    if photo and not photo.startswith("https://"):
                        return JSONResponse({"error": "The photo must be an https:// link."}, 400)
                    if photo:
                        e["photo"] = photo[:500]
                    else:
                        e.pop("photo", None)
                if "price" in body:
                    price = as_price(body["price"]) if body["price"] not in (None, "") else None
                    if item.variants:
                        variant = str(body.get("variant") or item.variants[0].id)
                        added = variant == "s" and not item.variant("s")   # a small size added here
                        if not item.variant(variant) and not added:
                            return JSONResponse({"error": "No such size."}, 400)
                        old = (e.get("prices") or {}).get(variant) or (None if added else item.variant(variant).price)
                        if price is None:
                            (e.get("prices") or {}).pop(variant, None)
                            if not e.get("prices"):
                                e.pop("prices", None)
                        else:
                            e.setdefault("prices", {})[variant] = price
                        if price is not None or old is not None:
                            price_changes.append((item.name, "Small" if added else item.variant(variant).name, old, price))
                    else:
                        old = e.get("price") or item.price
                        if price is None:
                            e.pop("price", None)
                        else:
                            e["price"] = price
                        price_changes.append((item.name, "", old, price))
                if not any(e.values()):
                    edits["items"].pop(item_id, None)
            changed = True
        elif body.get("add"):
            d = body["add"]
            if not isinstance(d, dict):
                return JSONResponse({"error": "A new dish needs a name and a price."}, 400)
            name = str(d.get("name") or "").strip()
            if not name:
                return JSONResponse({"error": "A new dish needs a name and a price."}, 400)
            price = as_price(d.get("price"))
            photo = str(d.get("photo") or "").strip()
            if photo and not photo.startswith("https://"):
                return JSONResponse({"error": "The photo must be an https:// link."}, 400)
            taken = {x["id"] for x in edits["custom"]}
            edits["custom"].append({"id": new_custom_id(name, taken), "name": name[:60],
                                    "desc": str(d.get("desc") or "")[:200], "price": price,
                                    "category": str(d.get("category") or ""), "photo": photo[:500]})
            price_changes.append((name[:60], "new dish", None, price))
            changed = True
        if changed:
            bot._save_json("menu_edits", edits)
            bot.waiter.set_menu(bot.menu)
            if price_changes:
                await bot.audit_prices(user["id"], role, price_changes)
        return JSONResponse(_menu_edits_json(bot, edits))

    def r(path, endpoint, methods, **guard):
        return Route(path, guarded(endpoint), methods=methods,
                     middleware=[Middleware(Guard, **guard), Middleware(GZipMiddleware, **gzip)])

    post = ["POST"]
    return [
        r("/app", page, ["GET", "HEAD"], page=True),
        Route("/app/", lambda _: RedirectResponse("/app"), methods=["GET"]),
        Route("/app/banner.jpg", guarded(banner), methods=["GET", "HEAD"], middleware=[Middleware(Guard)]),
        Route("/app/dish/{pid}.jpg", guarded(dish_photo), methods=["GET", "HEAD"], middleware=[Middleware(Guard)]),
        Mount("/app/static", StaticFiles(directory=WEBAPP_DIR), name="webapp",
              middleware=[Middleware(Guard, cache="static"), Middleware(GZipMiddleware, **gzip)]),
        # a dish's cut-out is named after its photo: a new photo is a new name, so phones keep them a month
        Mount("/assets/cutouts", StaticFiles(directory=ASSETS_DIR / "cutouts", check_dir=False), name="cutouts",
              middleware=[Middleware(Guard, cache="public, max-age=2592000, immutable")]),
        Mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets",
              middleware=[Middleware(Guard, cache="public, max-age=604800, stale-while-revalidate=2592000")]),
        r("/api/menu", menu, ["GET"]),
        r("/api/me", me, post),
        r("/api/join", join, post),
        r("/api/order", order, post),
        r("/api/receipt", receipt_upload, post),
        r("/api/rider/apply", rider_apply, post),
        r("/api/my-orders", my_orders, post),
        r("/api/staff/board", board, post),
        r("/api/staff/action", action, post),
        r("/api/staff/receipt", receipt, post),
        r("/api/staff/order", staff_order, post),
        r("/api/staff/quote", staff_quote, post),
        r("/api/staff/attach", attach_receipt, post),
        r("/api/staff/dish-photo", dish_photo_upload, post),
        r("/api/staff/team", team, post),
        r("/api/staff/invite", invite, post),
        r("/api/staff/remove", remove, post),
        r("/api/staff/menu", shop, post),
        r("/api/staff/profile", profile, post),
        r("/api/staff/location", location, post),
        r("/api/quote", quote, post),
        r("/api/history", history, post),
        r("/api/places", places, post),
        r("/api/lang", lang, post),
        r("/api/cancel", cancel, post),
        r("/api/rate", rate, post),
        r("/api/verify-phone", verify_phone, post),
        r("/api/pay-status", pay_status, post),
        r("/api/pay-cancel", pay_cancel, post),
        r("/chapa/callback", chapa_callback, ["GET", "POST"]),
        r("/chapa/webhook", chapa_webhook, post),
        r("/api/staff/duty", duty, post),
        r("/api/staff/applications", applications, post),
        r("/api/staff/application", application, post),
        r("/api/staff/photo", photo, post),
        r("/api/staff/rules", rules_, post),
        r("/api/staff/promos", promos, post),
        r("/api/staff/sale", sale, post),
        r("/api/staff/payments", payments, post),
        r("/api/staff/builder", builder_settings, post),
        r("/api/staff/announcement", announcement, post),
        r("/api/staff/daily", daily, post),
        r("/api/staff/block", block, post),
        r("/api/staff/cash", cash, post),
        r("/api/staff/report", report, post),
        r("/api/staff/day", day_sheet, post),
        r("/api/staff/csv", csv_, post),
        r("/api/staff/menu-edit", menu_edit, post),
    ]

def _menu_edits_json(bot, edits: dict) -> dict:
    base = bot.source.menu
    items = []
    for c in base.categories:
        for i in c.items:
            e = (edits.get("items") or {}).get(i.id, {})
            small = ([{"id": "s", "name": "Small", "price": None, "new_price": (e.get("prices") or {}).get("s"),
                       "added": True}] if i.variants and not i.variant("s") else [])
            items.append({"id": i.id, "name": i.name, "category": c.name, "price": i.from_price,
                          "variants": small + [{"id": v.id, "name": v.name, "price": v.price,
                                                "new_price": (e.get("prices") or {}).get(v.id)} for v in i.variants],
                          "new_price": e.get("price"), "hidden": bool(e.get("hidden")), "custom": False,
                          "photo": e.get("photo") or i.photo, "own_photo": bool(e.get("photo"))})
    for d in edits.get("custom") or []:
        items.append({"id": d["id"], "name": d["name"], "category": "Extra: " + (d.get("category") or "Specials"),
                      "price": d["price"], "variants": [], "new_price": None, "hidden": bool(d.get("hidden")),
                      "custom": True, "photo": d.get("photo") or ""})
    return {"items": items, "categories": [{"id": c.id, "name": c.name} for c in base.categories]}


DISH_SIDE = 1000   # a dish photo is kept at most this wide or tall


def dish_jpeg(data: bytes) -> bytes | None:
    """A phone photo as a plain JPEG at most DISH_SIDE px: turned upright, without its hidden data (place,
    phone model). None if it isn't a picture we can read (or is too big to be a photo: a decompression bomb)."""
    import io
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))
        if img.width * img.height > 40_000_000:
            return None
        img.draft("RGB", (DISH_SIDE, DISH_SIDE))
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((DISH_SIDE, DISH_SIDE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=84, optimize=True)
        return out.getvalue()
    except Exception:   # noqa: BLE001 - not a picture we can read
        return None


def _full_name(user: dict) -> str:
    return " ".join(x for x in (user.get("first_name", ""), user.get("last_name", "")) if x)

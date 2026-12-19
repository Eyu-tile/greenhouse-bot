"""Settings, read from environment variables (or a .env file next to this one)."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

log = logging.getLogger("greenhouse-bot")
DB_SCHEMES = ("libsql://", "https://", "http://", "postgres://", "postgresql://")  # what db.Store understands


class ConfigError(SystemExit):
    """A setting that can't be used; the message says which and how to fix it."""


def _int_or_none(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value.lstrip("-").isdigit() else None


def _int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number (it is {raw!r}). Fix it in .env or the hosting settings.")


def _owner_ids(raw: str) -> tuple[int, ...]:
    ids = []
    for x in raw.replace(" ", "").split(","):
        if not x:
            continue
        if x.lstrip("-").isdigit():
            ids.append(int(x))
        else:
            log.warning("OWNER_IDS: %r is not a Telegram user id (send /myid to the bot to get yours); ignored", x)
    return tuple(ids)


def _database_url() -> str:
    url = (os.getenv("TURSO_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
    if url and not url.startswith(DB_SCHEMES):
        raise ConfigError("The database address must start with libsql:// (Turso) or postgresql:// (Postgres); "
                          f"got one starting with {url.split(':', 1)[0]!r}. Check TURSO_DATABASE_URL / DATABASE_URL.")
    return url


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    bot_token: str
    kitchen_chat_id: int | None
    support_chat_id: int | None
    payment_provider_token: str
    currency_code: str
    demo_payments: bool
    restaurant_path: Path
    menu_snapshot_path: Path
    banner_path: Path
    db_path: Path
    review_delay_seconds: int
    ai_enabled: bool
    telegram_api_base: str  # only for tests against a fake Bot API server
    database_url: str = ""  # libsql://... (Turso) or postgresql://... ; empty = local SQLite file
    database_token: str = ""  # Turso auth token
    webhook_url: str = ""   # public https address; empty = polling (fine on your own computer)
    port: int = 10000       # where the webhook server listens
    webapp_url: str = ""    # the Mini App page; by default <webhook_url>/app
    owner_ids: tuple[int, ...] = ()  # Telegram user ids of the owner(s): full access to the staff app
    tz_offset_hours: int = 3         # for "today" in the staff app (Ethiopia = UTC+3)
    # Telegram messages that follow a change (order placed, accepted...) go out after the app has its answer,
    # paced to Telegram's limits. Tests turn it off to check the messages right after each step.
    background_messages: bool = True
    keep_awake: bool = False         # ping our own address every 10 min so a free server doesn't sleep
    chapa_secret_key: str = ""       # online payments (chapa.py); empty = off
    chapa_webhook_secret: str = ""
    chapa_api_base: str = "https://api.chapa.co"


def load_config() -> Config:
    cfg = _load()
    if os.getenv("RENDER") and not cfg.database_url:
        log.warning("!!! Running on Render with no online database: every order, customer and team member is LOST "
                    "on the next deploy or restart. Set TURSO_DATABASE_URL (and TURSO_AUTH_TOKEN) !!!")
    if not cfg.webapp_url and cfg.webhook_url:
        from dataclasses import replace
        cfg = replace(cfg, webapp_url=cfg.webhook_url.rstrip("/") + "/app")
    return cfg


def _load() -> Config:
    staff = _int_or_none(os.getenv("STAFF_CHAT_ID"))
    return Config(
        bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        kitchen_chat_id=_int_or_none(os.getenv("KITCHEN_CHAT_ID")) or staff,
        support_chat_id=_int_or_none(os.getenv("SUPPORT_CHAT_ID")) or staff,
        payment_provider_token=os.getenv("PAYMENT_PROVIDER_TOKEN", "").strip(),
        currency_code=os.getenv("CURRENCY_CODE", "ETB").strip().upper(),
        demo_payments=_flag("DEMO_PAYMENTS", False),
        restaurant_path=Path(os.getenv("RESTAURANT_PATH", HERE / "restaurant.json")),
        menu_snapshot_path=Path(os.getenv("MENU_SNAPSHOT_PATH", HERE / "menu_snapshot.json")),
        banner_path=Path(os.getenv("BANNER_PATH", HERE / "assets" / "banner.jpg")),
        db_path=Path(os.getenv("DB_PATH", HERE / "bot.db")),
        review_delay_seconds=_int("REVIEW_DELAY_SECONDS", -1),   # -1: guess when they've finished eating
        ai_enabled=_flag("AI_ENABLED", True),
        telegram_api_base=os.getenv("TELEGRAM_API_BASE", "").strip(),
        database_url=_database_url(),
        database_token=os.getenv("TURSO_AUTH_TOKEN", "").strip(),
        # Render sets RENDER_EXTERNAL_URL on every web service by itself
        webhook_url=(os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip(),
        port=_int("PORT", 10000),
        webapp_url=os.getenv("WEBAPP_URL", "").strip(),
        owner_ids=_owner_ids(os.getenv("OWNER_IDS", "")),
        tz_offset_hours=_int("TZ_OFFSET_HOURS", 3),
        # on by default on Render's free plan, which sleeps after 15 minutes without visitors
        keep_awake=_flag("KEEP_AWAKE", bool(os.getenv("RENDER_EXTERNAL_URL"))),
        chapa_secret_key=os.getenv("CHAPA_SECRET_KEY", "").strip(),
        chapa_webhook_secret=os.getenv("CHAPA_WEBHOOK_SECRET", "").strip(),
        chapa_api_base=os.getenv("CHAPA_API_BASE", "https://api.chapa.co").strip(),
    )

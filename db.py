"""Storage: customer sessions (cart + where they are in the flow), orders,
and the map that lets staff replies in the team group reach the right customer.

Uses a local SQLite file by default. For hosts like Render, whose disk is wiped on restart,
use an online database instead: Turso (TURSO_DATABASE_URL + TURSO_AUTH_TOKEN) or Postgres
(DATABASE_URL=postgresql://...)."""
from __future__ import annotations

import collections
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

# Order statuses, in the order they normally happen.
NEW, ACCEPTED, READY, OUT_FOR_DELIVERY, DELIVERED, REJECTED, CANCELLED = (
    "new", "accepted", "ready", "out_for_delivery", "delivered", "rejected", "cancelled",
)
CLOSED_STATUSES = (DELIVERED, REJECTED, CANCELLED)
ACTIVE_STATUSES = (NEW, ACCEPTED, READY, OUT_FOR_DELIVERY)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    user_id      INTEGER PRIMARY KEY,
    chat_id      INTEGER NOT NULL,
    name         TEXT DEFAULT '',
    stage        TEXT DEFAULT 'idle',
    cart         TEXT DEFAULT '{}',
    notes        TEXT DEFAULT '',
    fulfillment  TEXT DEFAULT '',
    address      TEXT DEFAULT '',
    upsell_done  INTEGER DEFAULT 0,
    human_mode   INTEGER DEFAULT 0,
    phone        TEXT DEFAULT '',
    last_address TEXT DEFAULT '',
    pay_method   TEXT DEFAULT '',
    updated_at   REAL
);
CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT,
    user_id         INTEGER NOT NULL,
    chat_id         INTEGER NOT NULL,
    customer_name   TEXT DEFAULT '',
    cart            TEXT NOT NULL,
    notes           TEXT DEFAULT '',
    fulfillment     TEXT NOT NULL,
    address         TEXT DEFAULT '',
    phone           TEXT DEFAULT '',
    subtotal        INTEGER NOT NULL,
    delivery_fee    INTEGER NOT NULL,
    total           INTEGER NOT NULL,
    payment         TEXT NOT NULL,
    paid            INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'new',
    eta_min         INTEGER,
    kitchen_msg_id  INTEGER,
    rating          INTEGER,
    rating_asked    INTEGER DEFAULT 0,
    created_at      REAL,
    updated_at      REAL
);
CREATE TABLE IF NOT EXISTS support_links (
    staff_msg_id  INTEGER PRIMARY KEY,
    user_chat_id  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS staff (
    user_id   INTEGER PRIMARY KEY,
    role      TEXT NOT NULL,
    name      TEXT DEFAULT '',
    username  TEXT DEFAULT '',
    added_at  REAL
);
CREATE TABLE IF NOT EXISTS invites (
    code        TEXT PRIMARY KEY,
    role        TEXT NOT NULL,
    created_by  INTEGER,
    created_at  REAL,
    used_by     INTEGER
);
CREATE TABLE IF NOT EXISTS rider_locations (
    user_id   INTEGER PRIMARY KEY,
    lat       REAL NOT NULL,
    lon       REAL NOT NULL,
    accuracy  REAL,
    heading   REAL,
    source    TEXT DEFAULT '',
    at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    user_id     INTEGER PRIMARY KEY,
    name        TEXT DEFAULT '',
    username    TEXT DEFAULT '',
    phone       TEXT DEFAULT '',
    vehicle     TEXT DEFAULT '',
    plate       TEXT DEFAULT '',
    photo_file  TEXT DEFAULT '',
    step        TEXT DEFAULT '',
    status      TEXT DEFAULT 'draft',
    created_at  REAL,
    decided_by  INTEGER,
    decided_at  REAL
);
CREATE TABLE IF NOT EXISTS cash_handovers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    rider_id   INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    order_ids  TEXT DEFAULT '[]',
    by_id      INTEGER,
    at         REAL
);
CREATE TABLE IF NOT EXISTS receipts (
    order_id    INTEGER PRIMARY KEY,
    kind        TEXT DEFAULT 'photo',
    data        BLOB,
    created_at  REAL
);
CREATE TABLE IF NOT EXISTS dish_photos (
    id          TEXT PRIMARY KEY,
    data        BLOB,
    created_at  REAL
);
CREATE TABLE IF NOT EXISTS payments (
    tx_ref      TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    amount      INTEGER NOT NULL,
    data        TEXT DEFAULT '{}',
    status      TEXT DEFAULT 'pending',
    order_id    INTEGER,
    created_at  REAL
);
"""
# Same tables for Postgres: Telegram ids need 64-bit columns.
PG_SCHEMA = (SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
             .replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION").replace("BLOB", "BYTEA"))
# columns added after the first version
LATER_COLUMNS = (("orders", "rating", "INTEGER"), ("orders", "phone", "TEXT DEFAULT ''"),
                 ("orders", "rating_asked", "INTEGER DEFAULT 0"),
                 ("orders", "rider_id", "INTEGER"),
                 ("orders", "rider_name", "TEXT DEFAULT ''"),
                 ("orders", "receipt_file", "TEXT DEFAULT ''"),
                 ("orders", "accepted_at", "REAL"),
                 ("orders", "ready_at", "REAL"),
                 ("orders", "out_at", "REAL"),
                 ("orders", "done_at", "REAL"),
                 ("orders", "lat", "REAL"),
                 ("orders", "lon", "REAL"),
                 ("orders", "alarms", "TEXT DEFAULT ''"),
                 ("orders", "drop_code", "TEXT DEFAULT ''"),
                 ("orders", "discount", "INTEGER DEFAULT 0"),
                 ("orders", "promo", "TEXT DEFAULT ''"),
                 ("orders", "scheduled_for", "REAL"),
                 ("orders", "rider_rating", "INTEGER"),
                 ("orders", "cash_handover", "INTEGER"),
                 ("orders", "items", "TEXT"),            # what was ordered, frozen at order time (JSON)
                 ("orders", "pack", "TEXT"),             # pizza boxes and foil charged, at order time (JSON)
                 ("orders", "order_key", "TEXT"),        # the app's retry key: one order per key
                 ("orders", "code_fails", "INTEGER DEFAULT 0"),
                 ("orders", "feedback", "TEXT DEFAULT ''"),     # the customer's words after the order
                 ("orders", "reject_reason", "TEXT DEFAULT ''"),  # "rr:<key>" (a preset) or what the admin wrote
                 ("orders", "receipt_check", "TEXT DEFAULT ''"),  # "telebirr" / "cbe" / "pdf", "|same:<order id>"
                 ("orders", "source", "TEXT DEFAULT ''"),         # who put it in: '' the customer online, operator, waiter
                 ("orders", "taken_by", "INTEGER"),               # the operator or waiter who took it
                 ("orders", "taken_by_name", "TEXT DEFAULT ''"),
                 ("orders", "table_no", "TEXT DEFAULT ''"),       # dine-in: the table
                 ("orders", "receipt_ok_by", "TEXT DEFAULT ''"),  # who checked the payment receipt
                 ("orders", "receipt_ok_at", "REAL"),             # and when (the cashier's wait starts there)
                 ("orders", "confirmed_by", "TEXT DEFAULT ''"),   # the cashier who confirmed the rider's delivery
                 ("orders", "confirmed_at", "REAL"),
                 ("receipts", "fp", "TEXT DEFAULT ''"),           # a tiny thumbnail, to spot the same screenshot twice
                 ("staff", "phone", "TEXT DEFAULT ''"),
                 ("staff", "on_duty", "INTEGER DEFAULT 1"),
                 ("staff", "vehicle", "TEXT DEFAULT ''"),
                 ("staff", "plate", "TEXT DEFAULT ''"),
                 ("sessions", "phone_verified", "INTEGER DEFAULT 0"),
                 ("sessions", "places", "TEXT DEFAULT '{}'"),
                 ("sessions", "lang", "TEXT DEFAULT ''"),
                 ("sessions", "phone", "TEXT DEFAULT ''"),
                 ("sessions", "last_address", "TEXT DEFAULT ''"),
                 ("sessions", "pay_method", "TEXT DEFAULT ''"),
                 ("sessions", "no_offers", "INTEGER DEFAULT 0"))   # 1: the customer turned offer messages off

# made after the columns above exist (order_key is one of them)
# order fields no board or app shows: saving only these wakes no one (the staff-group message id, alarm and
# rating flags)
QUIET_FIELDS = frozenset({"kitchen_msg_id", "rating_asked", "alarms"})

INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_orders_user ON orders(user_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status)",
    "CREATE INDEX IF NOT EXISTS ix_orders_created ON orders(created_at)",
    "CREATE INDEX IF NOT EXISTS ix_orders_rider ON orders(rider_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_orders_promo ON orders(promo)",
    "CREATE INDEX IF NOT EXISTS ix_sessions_chat ON sessions(chat_id)",
    "CREATE INDEX IF NOT EXISTS ix_payments_status ON payments(status, created_at)",
    # receipts: the pictures sit in the rows; this lets the age cleanup and the fingerprint list skip them
    "CREATE INDEX IF NOT EXISTS ix_receipts_created ON receipts(created_at, fp)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_orders_key ON orders(user_id, order_key) WHERE order_key IS NOT NULL",
)
PROMO_HOLD = 3 * 3600  # a pending online payment keeps its promo code reserved this long
_UNSET = object()


ORDER_FIELDS = {"status", "eta_min", "kitchen_msg_id", "paid", "rating", "rating_asked", "rider_id", "rider_name",
                "receipt_file", "accepted_at", "ready_at", "out_at", "done_at", "lat", "lon", "alarms", "drop_code",
                "discount", "promo", "scheduled_for", "rider_rating", "cash_handover", "payment", "items", "pack",
                "code_fails", "feedback", "reject_reason", "receipt_check", "receipt_ok_by", "receipt_ok_at",
                "source", "taken_by", "taken_by_name", "table_no", "confirmed_by", "confirmed_at"}


def _check(fields, allowed, what: str) -> None:
    bad = set(fields) - set(allowed)
    if bad:
        raise ValueError(f"unknown {what} field(s): {', '.join(sorted(bad))}")


def _order_values(fields: dict) -> dict:
    """items and pack are stored as JSON text."""
    for key in ("items", "pack"):
        if key in fields and not isinstance(fields[key], (str, type(None))):
            fields = {**fields, key: json.dumps(fields[key])}
    return fields


# settings that change all the time and matter to no screen: saving them wakes nobody
QUIET_SETTINGS = ("pending:", "summary_sent")

class _Rows:
    """Rows read while the lock is held, so another thread can't interleave on the connection."""

    def __init__(self, cur) -> None:
        self.rows = cur.fetchall() if cur.description else []
        self.rowcount = cur.rowcount
        self.lastrowid = getattr(cur, "lastrowid", None)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return iter(self.rows)


# Orders built from rows, newest use last (see Store._order)
_ORDERS: "collections.OrderedDict[tuple, Order]" = collections.OrderedDict()
_ORDERS_LOCK = threading.Lock()
_ORDERS_MAX = 3000


def _json(raw, default):
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


@dataclass
class Session:
    user_id: int
    chat_id: int
    name: str = ""
    stage: str = "idle"
    cart: dict[str, int] = field(default_factory=dict)
    notes: str = ""
    fulfillment: str = ""
    address: str = ""
    upsell_done: bool = False
    human_mode: bool = False
    phone: str = ""          # kept between orders
    last_address: str = ""   # kept between orders
    pay_method: str = ""
    phone_verified: bool = False  # shared their own Telegram contact
    places: dict = field(default_factory=dict)  # saved spots: {"home": {"address", "lat", "lon"}}
    lang: str = ""           # en / am / om

    def reset_order(self) -> None:
        self.stage = "idle"
        self.cart = {}
        self.notes = ""
        self.fulfillment = ""
        if self.address:
            self.last_address = self.address
        self.address = ""
        self.upsell_done = False
        self.pay_method = ""


@dataclass
class Order:
    id: int
    code: str
    user_id: int
    chat_id: int
    customer_name: str
    cart: dict[str, int]
    notes: str
    fulfillment: str
    address: str
    phone: str
    subtotal: int
    delivery_fee: int
    total: int
    payment: str
    paid: bool
    status: str
    eta_min: int | None
    kitchen_msg_id: int | None
    created_at: float
    rating: int | None = None
    updated_at: float | None = None
    rider_id: int | None = None
    rider_name: str = ""
    receipt_file: str = ""
    accepted_at: float | None = None
    ready_at: float | None = None
    out_at: float | None = None
    done_at: float | None = None
    lat: float | None = None   # the customer's pinned spot, if they shared one
    lon: float | None = None
    alarms: str = ""           # reminders already sent, comma separated
    drop_code: str = ""        # 4 digits the customer gives the rider
    discount: int = 0
    promo: str = ""
    scheduled_for: float | None = None
    rider_rating: int | None = None
    cash_handover: int | None = None
    items: list = field(default_factory=list)  # [{"key","name","qty","unit","total","note"?}], cents
    pack: list = field(default_factory=list)   # [{"kind": "box"|"foil", "qty", "unit", "total"}], cents
    order_key: str = ""
    code_fails: int = 0
    feedback: str = ""         # what the customer wrote after the order (quick tags, then their words)
    reject_reason: str = ""    # why the team rejected it: "rr:<key>" for a preset, or their own words
    receipt_check: str = ""    # what the app's receipt check saw: "telebirr" / "cbe" / "pdf", "|same:<order id>"
    source: str = ""           # "" the customer online, "operator" a phone order, "waiter" a table order
    taken_by: int | None = None
    taken_by_name: str = ""
    table_no: str = ""
    receipt_ok_by: str = ""    # the team member who checked the transfer receipt
    receipt_ok_at: float | None = None
    confirmed_by: str = ""     # a delivery: the cashier who confirmed it after the rider marked it delivered
    confirmed_at: float | None = None

    @property
    def is_delivery(self) -> bool:
        return self.fulfillment == "delivery"

    @property
    def is_dinein(self) -> bool:
        return self.fulfillment == DINEIN

    @property
    def has_chat(self) -> bool:
        """Placed by the customer in Telegram (not taken by phone or at a table): messages can reach them."""
        return bool(self.chat_id) and not self.source

    @property
    def packaging(self) -> int:
        """Pizza boxes and foil, cents."""
        return sum(int(x.get("total") or 0) for x in self.pack or [])


DINEIN = "dinein"   # eaten at the restaurant, taken by a waiter
RECEIPT_KEEP_DAYS = 90   # payment receipts uploaded in the app are kept this long
APP_RECEIPT = "app"   # orders.receipt_file when the receipt is in the receipts table (uploaded in the app)


class Store:
    def __init__(self, path: str = "bot.db", url: str = "", token: str = "") -> None:
        self.path = path
        self.url = url.strip()
        self.token = token
        self.pg = self.url.startswith(("postgres://", "postgresql://"))
        self.turso = self.url.startswith(("libsql://", "https://", "http://"))
        self._lock = threading.RLock()
        self.on_order_change = None   # called with the customer's id (or None) after an order is saved
        self.on_config_change = None  # called with "staff" or "settings" after the team or a shop setting is saved
        self._depth = 0  # > 0 inside _atomic(): no per-statement commits, no reconnects
        self.changes = 0  # goes up with every statement that may change something (screens cached on it)
        self._connect()
        if self.turso:
            self._migrate_turso()
            if hasattr(self.conn, "start"):
                self.conn.start()   # now the copy can be loaded
        elif self.pg:
            self._migrate_pg()
        else:
            self._migrate_sqlite()

    # ---- schema ----------------------------------------------------------
    def _missing_columns(self, existing: dict[str, set]) -> list[tuple[str, str, str]]:
        return [(t, c, d) for t, c, d in LATER_COLUMNS if c not in existing.get(t, set())]

    def _migrate_turso(self) -> None:
        self.conn.execute_many([(stmt, ()) for stmt in SCHEMA.split(";") if stmt.strip()])
        tables = sorted({t for t, _, _ in LATER_COLUMNS})
        infos = self.conn.execute_many([(f"PRAGMA table_info({t})", ()) for t in tables])
        existing = {t: {r["name"] for r in info} for t, info in zip(tables, infos)}
        missing = self._missing_columns(existing)
        if missing:  # two instances starting together may both add a column: that's fine
            self.conn.execute_many([(f"ALTER TABLE {t} ADD COLUMN {c} {d}", ()) for t, c, d in missing],
                                   tolerate=("duplicate column",))
        self.conn.execute_many([(stmt, ()) for stmt in INDEXES])

    def _migrate_pg(self) -> None:
        import psycopg
        for stmt in PG_SCHEMA.split(";"):
            if stmt.strip():
                self._q(stmt)
        by_table: dict[str, list[str]] = {}
        for table, col, decl in LATER_COLUMNS:
            decl = decl.replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION")
            by_table.setdefault(table, []).append(f"ADD COLUMN IF NOT EXISTS {col} {decl}")
        for table, adds in by_table.items():
            try:
                self._q(f"ALTER TABLE {table} " + ", ".join(adds))
            except (psycopg.errors.DuplicateColumn, psycopg.errors.UniqueViolation):
                pass  # another instance added it at the same moment
        for stmt in INDEXES:
            try:
                self._q(stmt)
            except (psycopg.errors.UniqueViolation, psycopg.errors.DuplicateTable):
                pass  # another instance created it at the same moment

    def _migrate_sqlite(self) -> None:
        with self._lock:
            self.conn.executescript(SCHEMA)
            existing = {t: {r["name"] for r in self.conn.execute(f"PRAGMA table_info({t})")}
                        for t in {t for t, _, _ in LATER_COLUMNS}}
            for table, col, decl in self._missing_columns(existing):
                try:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):
                        raise
            for stmt in INDEXES:
                self.conn.execute(stmt)
            self.conn.commit()

    @property
    def kind(self) -> str:
        return "Turso" if self.turso else "Postgres" if self.pg else "SQLite file"

    def _connect(self) -> None:
        if self.turso:
            from turso import Replica, Turso
            # a copy in memory answers reads and writes (see turso.Replica); DB_MEMORY_COPY=sync makes
            # every write wait for Turso, DB_MEMORY_COPY=0 asks Turso every time
            mode = os.getenv("DB_MEMORY_COPY", "1").strip().lower()
            copy = mode != "0"
            self.conn = Replica(self.url, self.token, behind=mode != "sync") if copy else Turso(self.url, self.token)
            if copy:  # a fresh copy may hold changes made elsewhere: forget the settings kept here
                self.conn.on_reload = lambda: self.__dict__.pop("_settings", None)
        elif self.pg:
            import psycopg
            from psycopg.rows import dict_row
            # autocommit: every statement is saved at once; no prepared statements, so
            # connection poolers (Neon, Supabase) work too.
            self.conn = psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                                        prepare_threshold=None, connect_timeout=20)
        else:
            self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
            self.conn.row_factory = sqlite3.Row

    def _q(self, sql: str, params: tuple = ()):
        """Run one statement. SQL is written with ? placeholders; Postgres gets %s."""
        if not sql.lstrip()[:6].upper().startswith("SELECT"):
            self.changes += 1
        if self.turso:  # stateless HTTP requests: nothing shared to guard
            return self.conn.execute(sql, params)
        with self._lock:
            if not self.pg:
                return _Rows(self.conn.execute(sql, params))
            import psycopg
            sql = sql.replace("?", "%s")
            try:
                return _Rows(self.conn.execute(sql, params))
            except psycopg.OperationalError:
                if self._depth:
                    raise  # inside a transaction: let it roll back
                # free databases close idle connections; reconnect once and retry
                self._reconnect()
                return _Rows(self.conn.execute(sql, params))

    def _reconnect(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self._connect()

    def _commit(self) -> None:
        if not self.pg and not self.turso and not self._depth:
            with self._lock:
                self.conn.commit()

    @contextmanager
    def _atomic(self):
        """SQLite / Postgres: everything inside is saved together or not at all (not for Turso)."""
        with self._lock:
            if self._depth:  # already inside one
                yield
                return
            if self.pg:
                if self.conn.closed or getattr(self.conn, "broken", False):
                    self._reconnect()
                self._depth += 1
                try:
                    with self.conn.transaction():
                        yield
                finally:
                    self._depth -= 1
                return
            self._depth += 1
            try:
                yield
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise
            finally:
                self._depth -= 1

    def _write_all(self, statements: list[tuple[str, tuple]]) -> list:
        """Several writes as one transaction on every backend."""
        if self.turso:
            return self.conn.transaction(statements)
        with self._atomic():
            return [self._q(sql, params) for sql, params in statements]

    def backlog(self) -> tuple[int, float]:
        """Changes not yet saved on Turso, and how many seconds the oldest has waited (0, 0 if none)."""
        return self.conn.backlog() if hasattr(self.conn, "backlog") else (0, 0.0)

    @property
    def primary(self) -> bool:
        """This instance runs the timed jobs (alarms, offer and daily messages). During a deploy two instances
        run for a while; only the one holding Turso's lease (it keeps the copy) does them, so nobody gets
        every message twice."""
        return bool(getattr(self.conn, "primary", True))

    def lost_writes(self) -> int:
        """Changes Turso refused after the app had already said they were saved."""
        return int(getattr(self.conn, "lost", 0) or 0)

    def flush(self, timeout: float = 20) -> bool:
        """Wait until every change made so far is saved on Turso. True if it is."""
        return self.conn.flush(timeout) if hasattr(self.conn, "backlog") else True

    def close(self, timeout: float = 20) -> bool:
        """At shutdown: save what's still waiting. True if nothing is left unsaved."""
        return self.conn.close(timeout) if hasattr(self.conn, "backlog") else True

    def refresh_copy(self) -> bool:
        """Reload the in-memory copy of a Turso database from Turso (call it from a thread)."""
        return bool(getattr(self.conn, "refresh", None) and self.conn.refresh())

    def ping(self) -> bool:
        """Cheap health check (of the database itself, not the copy in memory)."""
        if hasattr(self.conn, "ping"):
            return self.conn.ping()
        try:
            return self._q("SELECT 1 AS ok").fetchone() is not None
        except Exception:
            return False

    # ---- sessions ------------------------------------------------------
    def get_session(self, user_id: int, chat_id: int, name: str = "") -> Session:
        row = self._q("SELECT * FROM sessions WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            s = Session(user_id=user_id, chat_id=chat_id, name=name)
            self.save_session(s)
            return s
        s = Session(
            user_id=row["user_id"],
            chat_id=row["chat_id"],
            name=row["name"] or name,
            stage=row["stage"],
            cart=_json(row["cart"], {}),
            notes=row["notes"] or "",
            fulfillment=row["fulfillment"] or "",
            address=row["address"] or "",
            upsell_done=bool(row["upsell_done"]),
            human_mode=bool(row["human_mode"]),
            phone=row["phone"] or "",
            last_address=row["last_address"] or "",
            pay_method=row["pay_method"] or "",
            phone_verified=bool(row["phone_verified"]),
            places=_json(row["places"], {}),
            lang=row["lang"] or "",
        )
        if name and s.name != name:
            s.name = name
        return s

    def save_session(self, s: Session) -> None:
        self._q(
            """INSERT INTO sessions (user_id, chat_id, name, stage, cart, notes, fulfillment, address,
                                     upsell_done, human_mode, phone, last_address, pay_method, phone_verified,
                                     places, lang, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 chat_id=excluded.chat_id, name=excluded.name, stage=excluded.stage, cart=excluded.cart,
                 notes=excluded.notes, fulfillment=excluded.fulfillment, address=excluded.address,
                 upsell_done=excluded.upsell_done, human_mode=excluded.human_mode,
                 phone=excluded.phone, last_address=excluded.last_address, pay_method=excluded.pay_method,
                 phone_verified=excluded.phone_verified, places=excluded.places, lang=excluded.lang,
                 updated_at=excluded.updated_at""",
            (s.user_id, s.chat_id, s.name, s.stage, json.dumps(s.cart), s.notes, s.fulfillment,
             s.address, int(s.upsell_done), int(s.human_mode), s.phone, s.last_address, s.pay_method,
             int(s.phone_verified), json.dumps(s.places), s.lang, time.time()),
        )
        self._commit()

    def offer_chats(self, after_user: int = 0, limit: int = 200) -> list[tuple[int, int, str]]:
        """Private chats that may get an offer message, by user id (a cursor, so a restart can carry on)."""
        rows = self._q("SELECT user_id, chat_id, lang FROM sessions WHERE user_id > ? AND chat_id > 0 "
                       "AND COALESCE(no_offers, 0) = 0 ORDER BY user_id LIMIT ?", (after_user, limit)).fetchall()
        return [(r["user_id"], r["chat_id"], r["lang"] or "") for r in rows]

    def count_offer_chats(self) -> int:
        row = self._q("SELECT COUNT(*) AS n FROM sessions WHERE chat_id > 0 AND COALESCE(no_offers, 0) = 0").fetchone()
        return int(row["n"] or 0)

    def set_no_offers(self, user_id: int, off: bool) -> None:
        self._q("UPDATE sessions SET no_offers = ? WHERE user_id = ?", (1 if off else 0, user_id))
        self._commit()

    def session_by_chat(self, chat_id: int) -> Session | None:
        row = self._q("SELECT user_id FROM sessions WHERE chat_id = ?", (chat_id,)).fetchone()
        return self.get_session(row["user_id"], chat_id) if row else None

    # ---- orders --------------------------------------------------------
    def create_order(self, s: Session, prefix: str, subtotal: int, delivery_fee: int, payment: str,
                     paid: bool, discount: int = 0, order_key: str | None = None, items: list | None = None,
                     pack: list | None = None, **extra) -> Order:
        """Save a new order. With an order_key, the same key again gives back the first order."""
        order_key = order_key or None
        if order_key:
            old = self.order_by_key(s.user_id, order_key)
            if old:
                return old
        now = time.time()
        discount = max(0, min(discount, subtotal + delivery_fee))
        extra = {k: v for k, v in extra.items() if v not in (None, "")}
        _check(extra, ORDER_FIELDS, "order")
        if discount:
            extra["discount"] = discount
        if s.fulfillment == "delivery" and extra.get("source") != "operator":
            # (a phone order has no customer app to show a code in: its rider just marks it delivered)
            extra["drop_code"] = f"{secrets.randbelow(9000) + 1000}"
        if items is not None:
            extra["items"] = items
        packaging = sum(int(x.get("total") or 0) for x in pack or [])
        if pack:
            extra["pack"] = pack
        row = {"user_id": s.user_id, "chat_id": s.chat_id, "customer_name": s.name, "cart": json.dumps(s.cart),
               "notes": s.notes, "fulfillment": s.fulfillment, "address": s.address, "phone": s.phone,
               "subtotal": subtotal, "delivery_fee": delivery_fee, "total": subtotal + delivery_fee + packaging - discount,
               "payment": payment, "paid": int(paid), "status": NEW, "created_at": now, "updated_at": now,
               "order_key": order_key, **_order_values(extra)}
        insert = (f"INSERT INTO orders ({', '.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        try:
            if self.turso:
                # one request: insert, number it from its own id, read it back
                res = self.conn.transaction([
                    insert,
                    ("UPDATE orders SET code = '#' || ? || '-' || (200 + id) WHERE id = last_insert_rowid()",
                     (prefix,)),
                    ("SELECT * FROM orders WHERE id = last_insert_rowid()", ()),
                ])
                return self._order_changed(self._order(res[-1].fetchone()))
            with self._atomic():
                cur = self._q(insert[0] + (" RETURNING id" if self.pg else ""), insert[1])
                order_id = cur.fetchone()["id"] if self.pg else cur.lastrowid
                self._q("UPDATE orders SET code = ? WHERE id = ?", (f"#{prefix}-{200 + order_id}", order_id))
            return self._order_changed(self.get_order(order_id))
        except Exception:
            # same key saved by a parallel request, or the reply got lost after the save: return that order
            if order_key:
                old = self.order_by_key(s.user_id, order_key)
                if old:
                    return old
            raise

    def order_by_key(self, user_id: int, order_key: str) -> Order | None:
        if not order_key:
            return None
        row = self._q("SELECT * FROM orders WHERE user_id = ? AND order_key = ?", (user_id, order_key)).fetchone()
        return self._order(row) if row else None

    def get_order(self, order_id: int) -> Order | None:
        row = self._q("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return self._order(row) if row else None

    def _order_changed(self, o: Order | None, user_id: int | None = None) -> Order | None:
        """Tell the app layer (instant updates); never let that break a save."""
        hook = self.on_order_change
        if hook is not None:
            try:
                hook(o.user_id if o is not None else user_id)
            except Exception:
                pass
        return o

    def _on_turso(self):
        """Turso itself, past the in-memory copy (for the tables the copy leaves out), or None."""
        return getattr(self.conn, "remote", self.conn) if self.turso else None

    def save_receipt(self, order_id: int, kind: str, data: bytes, fp: str = "") -> None:
        """A payment receipt uploaded in the app, kept here so it never has to pass through a chat.
        Receipts older than RECEIPT_KEEP_DAYS are cleared on the way."""
        stmts = [("DELETE FROM receipts WHERE order_id = ?", (order_id,)),
                 ("DELETE FROM receipts WHERE created_at < ?", (time.time() - RECEIPT_KEEP_DAYS * 86400,)),
                 ("INSERT INTO receipts (order_id, kind, data, created_at, fp) VALUES (?, ?, ?, ?, ?)",
                  (order_id, kind, data, time.time(), fp or ""))]
        remote = self._on_turso()
        if remote is not None:
            remote.transaction(stmts)
        else:
            self._write_all(stmts)
            self._commit()

    def receipt_fingerprints(self, limit: int = 2000) -> list[tuple[int, str]]:
        """(order id, fingerprint) of the newest kept receipts: small, the pictures stay put (the index has both)."""
        remote = self._on_turso()
        sql = ("SELECT order_id, fp FROM receipts WHERE created_at IS NOT NULL AND fp != '' "
               "ORDER BY created_at DESC LIMIT ?")
        rows = (remote.execute(sql, (limit,)) if remote is not None else self._q(sql, (limit,))).fetchall()
        return [(row["order_id"], row["fp"]) for row in rows]

    def clear_old_receipts(self) -> None:
        """Receipts past RECEIPT_KEEP_DAYS go, even on days nobody uploads one (payment data kept no longer)."""
        stmt = [("DELETE FROM receipts WHERE created_at < ?", (time.time() - RECEIPT_KEEP_DAYS * 86400,))]
        remote = self._on_turso()
        if remote is not None:
            remote.transaction(stmt)
        else:
            self._write_all(stmt)
            self._commit()

    def save_dish_photo(self, photo_id: str, data: bytes) -> None:
        """A dish photo the owner took or picked on their phone (kept on Turso, not in the memory copy)."""
        stmts = [("INSERT OR REPLACE INTO dish_photos (id, data, created_at) VALUES (?, ?, ?)",
                  (photo_id, data, time.time()))]
        remote = self._on_turso()
        if remote is not None:
            remote.transaction(stmts)
        else:
            self._write_all(stmts)
            self._commit()

    def get_dish_photo(self, photo_id: str) -> bytes | None:
        remote = self._on_turso()
        sql, args = "SELECT data FROM dish_photos WHERE id = ?", (photo_id,)
        row = (remote.execute(sql, args) if remote is not None else self._q(sql, args)).fetchone()
        return bytes(row["data"]) if row and row["data"] is not None else None

    def get_receipt(self, order_id: int) -> tuple[str, bytes] | None:
        remote = self._on_turso()
        sql, args = "SELECT kind, data FROM receipts WHERE order_id = ?", (order_id,)
        row = (remote.execute(sql, args) if remote is not None else self._q(sql, args)).fetchone()
        if not row or row["data"] is None:
            return None
        return row["kind"] or "photo", bytes(row["data"])

    def latest_order(self, user_id: int) -> Order | None:
        row = self._q(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 1", (user_id,)
        ).fetchone()
        return self._order(row) if row else None

    def active_orders(self) -> list[Order]:
        q = f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))}) ORDER BY id"
        return [self._order(r) for r in self._q(q, ACTIVE_STATUSES).fetchall()]

    def update_order(self, order_id: int, **fields) -> Order:
        _check(fields, ORDER_FIELDS, "order")
        quiet = fields.keys() <= QUIET_FIELDS
        fields = _order_values(fields)
        sets = "".join(f"{k} = ?, " for k in fields)
        self._q(
            f"UPDATE orders SET {sets}updated_at = ? WHERE id = ?",
            (*fields.values(), time.time(), order_id),
        )
        self._commit()
        if quiet:   # bookkeeping no screen shows: no need to wake every phone
            return self.get_order(order_id)
        return self._order_changed(self.get_order(order_id))

    def update_order_if(self, order_id: int, statuses: tuple, rider_id=_UNSET, **fields) -> Order | None:
        """Change an order only while its status is one of `statuses`; None if it wasn't (someone else
        got there first). With rider_id, also only if the order has no rider yet or already this one,
        and it becomes this rider's (rider_id=None just clears the rider, no rider check)."""
        _check(fields, ORDER_FIELDS - {"rider_id"}, "order")
        fields = _order_values(fields)
        statuses = tuple(statuses)
        if not statuses:
            return None
        where = f"id = ? AND status IN ({','.join('?' * len(statuses))})"
        args: tuple = (order_id, *statuses)
        if rider_id is not _UNSET:
            fields = {**fields, "rider_id": rider_id}
            if rider_id is not None:
                where += " AND (rider_id IS NULL OR rider_id = ?)"
                args += (rider_id,)
        sets = "".join(f"{k} = ?, " for k in fields)
        cur = self._q(f"UPDATE orders SET {sets}updated_at = ? WHERE {where}",
                      (*fields.values(), time.time(), *args))
        self._commit()
        return self._order_changed(self.get_order(order_id)) if cur.rowcount == 1 else None

    def bump_code_fail(self, order_id: int) -> int:
        """One more wrong drop-code try; returns how many there have been."""
        row = self._q("UPDATE orders SET code_fails = COALESCE(code_fails, 0) + 1 WHERE id = ? RETURNING code_fails",
                      (order_id,)).fetchone()
        self._commit()
        return int(row["code_fails"]) if row else 0

    def ratings_to_send(self, since: float) -> list[Order]:
        """Finished orders whose star-rating request has not gone out yet (e.g. the bot restarted)."""
        rows = self._q(
            "SELECT * FROM orders WHERE status = ? AND rating IS NULL AND COALESCE(rating_asked, 0) = 0 "
            "AND updated_at >= ? ORDER BY id", (DELIVERED, since),
        ).fetchall()
        return [self._order(r) for r in rows]

    @staticmethod
    def _order(row) -> Order:
        """An Order from a row. The staff screens read the same few hundred rows every few seconds, so an
        order whose row hasn't changed (every value the same) is built only once. Code never edits an
        Order in place (it saves a change and reads the order again), so sharing one is safe."""
        key = tuple(row.values()) if isinstance(row, dict) else tuple(row)
        try:
            with _ORDERS_LOCK:
                hit = _ORDERS.get(key)
                if hit is not None:
                    _ORDERS.move_to_end(key)
                    return hit
        except TypeError:   # (a value that can't be a key: build it every time)
            return Store._build_order(row)
        o = Store._build_order(row)
        with _ORDERS_LOCK:
            _ORDERS[key] = o
            while len(_ORDERS) > _ORDERS_MAX:
                _ORDERS.popitem(last=False)
        return o

    @staticmethod
    def _build_order(row) -> Order:
        return Order(
            id=row["id"], code=row["code"], user_id=row["user_id"], chat_id=row["chat_id"],
            customer_name=row["customer_name"], cart=_json(row["cart"], {}), notes=row["notes"] or "",
            fulfillment=row["fulfillment"], address=row["address"] or "", phone=row["phone"] or "", subtotal=row["subtotal"],
            delivery_fee=row["delivery_fee"], total=row["total"], payment=row["payment"],
            paid=bool(row["paid"]), status=row["status"], eta_min=row["eta_min"],
            kitchen_msg_id=row["kitchen_msg_id"], created_at=row["created_at"], rating=row["rating"],
            updated_at=row["updated_at"], rider_id=row["rider_id"], rider_name=row["rider_name"] or "",
            receipt_file=row["receipt_file"] or "", accepted_at=row["accepted_at"], ready_at=row["ready_at"],
            out_at=row["out_at"], done_at=row["done_at"], lat=row["lat"], lon=row["lon"],
            alarms=row["alarms"] or "", drop_code=row["drop_code"] or "", discount=row["discount"] or 0,
            promo=row["promo"] or "", scheduled_for=row["scheduled_for"], rider_rating=row["rider_rating"],
            cash_handover=row["cash_handover"], items=_json(row["items"], []), pack=_json(row["pack"], []),
            order_key=row["order_key"] or "",
            code_fails=row["code_fails"] or 0, feedback=row["feedback"] or "",
            reject_reason=row["reject_reason"] or "", receipt_check=row["receipt_check"] or "",
            source=row["source"] or "", taken_by=row["taken_by"], taken_by_name=row["taken_by_name"] or "",
            table_no=row["table_no"] or "", receipt_ok_by=row["receipt_ok_by"] or "",
            receipt_ok_at=row["receipt_ok_at"],
            confirmed_by=row["confirmed_by"] or "", confirmed_at=row["confirmed_at"],
        )

    def board_orders(self, since: float) -> list[Order]:
        """Orders still in progress, plus ones finished since `since` (newest first)."""
        q = (f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))}) "
             "OR created_at >= ? ORDER BY id DESC LIMIT 300")
        return [self._order(r) for r in self._q(q, (*ACTIVE_STATUSES, since)).fetchall()]

    def orders_for_user(self, user_id: int, limit: int = 5) -> list[Order]:
        rows = self._q("SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
        return [self._order(r) for r in rows]

    # ---- staff, invites, settings ---------------------------------------
    def staff_member(self, user_id: int) -> dict | None:
        row = self._q("SELECT * FROM staff WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def list_staff(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM staff ORDER BY role, added_at").fetchall()]

    def add_staff(self, user_id: int, role: str, name: str = "", username: str = "") -> None:
        self._q("INSERT INTO staff (user_id, role, name, username, added_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET role = excluded.role, name = excluded.name, "
                "username = excluded.username", (user_id, role, name, username, time.time()))
        self._commit()
        self._config_changed("staff")

    def set_staff_phone(self, user_id: int, phone: str) -> None:
        self._q("UPDATE staff SET phone = ? WHERE user_id = ?", (phone, user_id))
        self._commit()
        self._config_changed("staff")

    def remove_staff(self, user_id: int) -> None:
        self._q("DELETE FROM staff WHERE user_id = ?", (user_id,))
        self._commit()
        self._config_changed("staff")

    def create_invite(self, role: str, created_by: int) -> str:
        code = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
        self._q("INSERT INTO invites (code, role, created_by, created_at) VALUES (?,?,?,?)",
                (code, role, created_by, time.time()))
        self._commit()
        return code

    def use_invite(self, code: str, user_id: int, max_age: float = 7 * 24 * 3600) -> str | None:
        """The role an invite gives, once; None if it is unknown, used or older than a week."""
        # one conditional update: two people tapping the same link can't both get in
        cur = self._q("UPDATE invites SET used_by = ? WHERE code = ? AND used_by IS NULL AND created_at >= ?",
                      (user_id, code, time.time() - max_age))
        self._commit()
        if cur.rowcount != 1:
            return None
        row = self._q("SELECT role FROM invites WHERE code = ?", (code,)).fetchone()
        return row["role"] if row else None

    # ---- where the riders are ----------------------------------------------
    def set_rider_location(self, user_id: int, lat: float, lon: float, accuracy: float | None = None,
                           heading: float | None = None, source: str = "") -> None:
        self._q("INSERT INTO rider_locations (user_id, lat, lon, accuracy, heading, source, at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET lat = excluded.lat, lon = excluded.lon, "
                "accuracy = excluded.accuracy, heading = excluded.heading, source = excluded.source, at = excluded.at",
                (user_id, lat, lon, accuracy, heading, source, time.time()))
        self._commit()

    def rider_location(self, user_id: int) -> dict | None:
        row = self._q("SELECT * FROM rider_locations WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def rider_locations(self) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM rider_locations").fetchall()]

    def get_setting(self, key: str, default: str = "") -> str:
        # Settings are read on almost every request, and only this process writes them: keep a copy.
        cache = self.__dict__.setdefault("_settings", {})
        if key not in cache:
            row = self._q("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            cache[key] = row["value"] if row else None
        return cache[key] if cache[key] is not None else default

    def _config_changed(self, what: str, key: str = "") -> None:
        # a customer's half-finished step or a "sent today" stamp is nobody else's business
        if key.startswith(QUIET_SETTINGS):
            return
        hook = self.on_config_change
        if hook is not None:
            hook(what)

    def set_setting(self, key: str, value: str) -> None:
        try:
            self._q("INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        except Exception:
            self.__dict__.get("_settings", {}).pop(key, None)   # maybe saved, maybe not: ask the database next time
            raise
        self._commit()
        self.__dict__.setdefault("_settings", {})[key] = value
        self._config_changed("settings", key)

    def delete_setting(self, key: str) -> None:
        try:
            self._q("DELETE FROM settings WHERE key = ?", (key,))
        except Exception:
            self.__dict__.get("_settings", {}).pop(key, None)
            raise
        self._commit()
        self.__dict__.setdefault("_settings", {})[key] = None
        self._config_changed("settings", key)

    # ---- reports and history ------------------------------------------------
    def orders_between(self, start: float, end: float | None = None) -> list[Order]:
        rows = self._q("SELECT * FROM orders WHERE created_at >= ? AND created_at < ? ORDER BY id",
                       (start, end or time.time() + 60)).fetchall()
        return [self._order(r) for r in rows]

    def count_orders(self, user_id: int, statuses: tuple[str, ...]) -> int:
        row = self._q(f"SELECT COUNT(*) AS n FROM orders WHERE user_id = ? AND status IN "
                      f"({','.join('?' * len(statuses))})", (user_id, *statuses)).fetchone()
        return int(row["n"] or 0)

    def count_promo_uses(self, promo: str, user_id: int | None = None, skip_holds_of: int | None = None) -> int:
        """Orders that used the code, plus checkouts still open with it: online payments and transfers
        waiting for their receipt (so parallel checkouts can't go past a code's limit). skip_holds_of leaves
        out one customer's own open checkout, which their new checkout replaces."""
        q = "SELECT COUNT(*) AS n FROM orders WHERE promo = ? AND status NOT IN (?, ?)"
        args: tuple = (promo, REJECTED, CANCELLED)
        pq = "SELECT data FROM payments WHERE status = 'pending' AND created_at >= ? AND data LIKE ?"
        pargs: tuple = (time.time() - PROMO_HOLD, '%"promo"%')
        if user_id is not None:
            q += " AND user_id = ?"
            args += (user_id,)
            pq += " AND user_id = ?"
            pargs += (user_id,)
        if skip_holds_of is not None:
            pq += " AND user_id != ?"
            pargs += (skip_holds_of,)
        used = int(self._q(q, args).fetchone()["n"] or 0)
        held = sum(1 for r in self._q(pq, pargs).fetchall() if _json(r["data"], {}).get("promo") == promo)
        # transfers: what the customer was shown waits in the setting pending:<user id> until the receipt
        keys = [f"pending:{user_id}"] if user_id is not None else None
        sq = "SELECT key, value FROM settings WHERE key LIKE 'pending:%' AND value LIKE ?"
        for r in self._q(sq, ('%"promo"%',)).fetchall():
            if keys is not None and r["key"] not in keys:
                continue
            if skip_holds_of is not None and r["key"] == f"pending:{skip_holds_of}":
                continue
            v = _json(r["value"], {})
            if isinstance(v, dict) and v.get("promo") == promo and time.time() - (v.get("at") or 0) < PROMO_HOLD:
                held += 1
        return used + held

    # ---- rider sign-up ---------------------------------------------------------
    def application(self, user_id: int) -> dict | None:
        row = self._q("SELECT * FROM applications WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def applications(self, status: str = "pending") -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM applications WHERE status = ? ORDER BY created_at",
                                         (status,)).fetchall()]

    def save_application(self, user_id: int, **fields) -> dict:
        allowed = {"name", "username", "phone", "vehicle", "plate", "photo_file", "step", "status",
                   "created_at", "decided_by", "decided_at"}
        _check(fields, allowed, "application")
        steps = [("INSERT INTO applications (user_id, created_at) VALUES (?, ?) ON CONFLICT(user_id) DO NOTHING",
                  (user_id, time.time()))]
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            steps.append((f"UPDATE applications SET {sets} WHERE user_id = ?", (*fields.values(), user_id)))
        self._write_all(steps)
        if "status" in fields:   # sent in, approved or turned down (not each step of filling it in)
            self._config_changed("staff")
        return self.application(user_id)

    def update_staff(self, user_id: int, **fields) -> None:
        _check(fields, {"on_duty", "vehicle", "plate", "phone", "name"}, "staff")
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._q(f"UPDATE staff SET {sets} WHERE user_id = ?", (*fields.values(), user_id))
        self._commit()
        self._config_changed("staff")

    # ---- cash the riders hand over --------------------------------------------
    def unsettled_cash(self, rider_id: int) -> list[Order]:
        rows = self._q("SELECT * FROM orders WHERE rider_id = ? AND status = ? AND payment = 'cash' "
                       "AND cash_handover IS NULL ORDER BY id", (rider_id, DELIVERED)).fetchall()
        return [self._order(r) for r in rows]

    def settle_cash(self, rider_id: int, by_id: int, order_ids: list[int] | None = None) -> dict | None:
        """Record the cash a rider handed over: all their unsettled cash orders, or only `order_ids`
        (those still unsettled). None if there was nothing to settle."""
        if order_ids is not None:
            order_ids = sorted({int(i) for i in order_ids})
            if not order_ids:
                return None
        cond = "rider_id = ? AND status = ? AND payment = 'cash' AND cash_handover IS NULL"
        args: tuple = (rider_id, DELIVERED)
        if order_ids:
            cond += f" AND id IN ({','.join('?' * len(order_ids))})"
            args += tuple(order_ids)
        now = time.time()
        if self.turso:
            # one transaction worked out in SQL, so nothing can change between reading and writing
            res = self.conn.transaction([
                ("INSERT INTO cash_handovers (rider_id, amount, order_ids, by_id, at) "
                 "SELECT ?, amount, ids, ?, ? FROM (SELECT SUM(total) AS amount, json_group_array(id) AS ids, "
                 f"COUNT(*) AS n FROM (SELECT id, total FROM orders WHERE {cond} ORDER BY id)) WHERE n > 0",
                 (rider_id, by_id, now, *args)),
                (f"UPDATE orders SET cash_handover = last_insert_rowid() WHERE {cond}", args),
                ("SELECT * FROM cash_handovers WHERE id = last_insert_rowid() AND changes() > 0", ()),
            ])
            row = res[-1].fetchone()
            if not row:
                return None
            return {"id": row["id"], "amount": row["amount"], "orders": len(_json(row["order_ids"], []))}
        with self._atomic():
            rows = self._q(f"SELECT id, total FROM orders WHERE {cond} ORDER BY id"
                           + (" FOR UPDATE" if self.pg else ""), args).fetchall()
            if not rows:
                return None
            ids = [r["id"] for r in rows]
            amount = sum(r["total"] for r in rows)
            cur = self._q("INSERT INTO cash_handovers (rider_id, amount, order_ids, by_id, at) VALUES (?,?,?,?,?)"
                          + (" RETURNING id" if self.pg else ""), (rider_id, amount, json.dumps(ids), by_id, now))
            hid = cur.fetchone()["id"] if self.pg else cur.lastrowid
            self._q(f"UPDATE orders SET cash_handover = ? WHERE id IN ({','.join('?' * len(ids))})", (hid, *ids))
        return {"id": hid, "amount": amount, "orders": len(ids)}

    def rider_cash_totals(self) -> dict[int, dict]:
        """Unsettled cash per rider: {rider_id: {"amount": cents, "orders": n}}."""
        rows = self._q("SELECT rider_id, SUM(total) AS amount, COUNT(*) AS n FROM orders "
                       "WHERE rider_id IS NOT NULL AND status = ? AND payment = 'cash' AND cash_handover IS NULL "
                       "GROUP BY rider_id", (DELIVERED,)).fetchall()
        return {int(r["rider_id"]): {"amount": int(r["amount"] or 0), "orders": int(r["n"])} for r in rows}

    def handovers_since(self, since: float) -> list[dict]:
        return [dict(r) for r in self._q("SELECT * FROM cash_handovers WHERE at >= ? ORDER BY at DESC",
                                         (since,)).fetchall()]

    # ---- online payments (Chapa) -----------------------------------------------
    def create_payment(self, tx_ref: str, user_id: int, amount: int, data: dict) -> None:
        self._q("INSERT INTO payments (tx_ref, user_id, amount, data, status, created_at) VALUES (?,?,?,?,?,?)",
                (tx_ref, user_id, amount, json.dumps(data), "pending", time.time()))
        self._commit()

    def payment(self, tx_ref: str) -> dict | None:
        row = self._q("SELECT * FROM payments WHERE tx_ref = ?", (tx_ref,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["data"] = _json(out["data"], {})
        return out

    def claim_payment(self, tx_ref: str) -> bool:
        """Mark a pending (or earlier failed) payment as being turned into an order; False if someone
        else got there first."""
        cur = self._q("UPDATE payments SET status = 'paid' WHERE tx_ref = ? AND status IN ('pending', 'failed')",
                      (tx_ref,))
        self._commit()
        return cur.rowcount == 1

    def release_payment(self, tx_ref: str) -> bool:
        """Undo a claim whose order could not be made, so it can be tried again."""
        cur = self._q("UPDATE payments SET status = 'pending' WHERE tx_ref = ? AND status = 'paid' "
                      "AND order_id IS NULL", (tx_ref,))
        self._commit()
        return cur.rowcount == 1

    def pending_payments(self, user_id: int | None, since: float, until: float | None = None) -> list[dict]:
        """Online payments still waiting, created since `since` (user_id None: everyone's), oldest first."""
        q = "SELECT * FROM payments WHERE status = 'pending' AND created_at >= ?"
        args: tuple = (since,)
        if user_id is not None:
            q += " AND user_id = ?"
            args += (user_id,)
        if until is not None:
            q += " AND created_at < ?"
            args += (until,)
        out = []
        for row in self._q(q + " ORDER BY created_at", args).fetchall():
            row = dict(row)
            row["data"] = _json(row["data"], {})
            out.append(row)
        return out

    def set_payment(self, tx_ref: str, **fields) -> None:
        _check(fields, {"status", "order_id"}, "payment")
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._q(f"UPDATE payments SET {sets} WHERE tx_ref = ?", (*fields.values(), tx_ref))
        self._commit()

    # ---- human hand-off ------------------------------------------------
    def link_support_message(self, staff_msg_id: int, user_chat_id: int) -> None:
        self._q(
            "INSERT INTO support_links (staff_msg_id, user_chat_id) VALUES (?, ?) "
            "ON CONFLICT(staff_msg_id) DO UPDATE SET user_chat_id = excluded.user_chat_id",
            (staff_msg_id, user_chat_id),
        )
        self._commit()

    def user_for_support_message(self, staff_msg_id: int) -> int | None:
        row = self._q(
            "SELECT user_chat_id FROM support_links WHERE staff_msg_id = ?", (staff_msg_id,)
        ).fetchone()
        return row["user_chat_id"] if row else None

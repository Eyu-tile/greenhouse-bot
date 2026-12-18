"""Storage: customer sessions (cart + where they are in the flow), orders,
and the map that lets staff replies in the team group reach the right customer.

Uses a local SQLite file by default. For hosts like Render, whose disk is wiped on restart,
use an online database instead: Turso (TURSO_DATABASE_URL + TURSO_AUTH_TOKEN) or Postgres
(DATABASE_URL=postgresql://...)."""
from __future__ import annotations

import json
import sqlite3
import time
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
             .replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION"))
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
                 ("staff", "phone", "TEXT DEFAULT ''"),
                 ("staff", "on_duty", "INTEGER DEFAULT 1"),
                 ("staff", "vehicle", "TEXT DEFAULT ''"),
                 ("staff", "plate", "TEXT DEFAULT ''"),
                 ("sessions", "phone_verified", "INTEGER DEFAULT 0"),
                 ("sessions", "places", "TEXT DEFAULT '{}'"),
                 ("sessions", "lang", "TEXT DEFAULT ''"),
                 ("sessions", "phone", "TEXT DEFAULT ''"),
                 ("sessions", "last_address", "TEXT DEFAULT ''"),
                 ("sessions", "pay_method", "TEXT DEFAULT ''"))


ORDER_FIELDS = {"status", "eta_min", "kitchen_msg_id", "paid", "rating", "rating_asked", "rider_id", "rider_name",
                "receipt_file", "accepted_at", "ready_at", "out_at", "done_at", "lat", "lon", "alarms", "drop_code",
                "discount", "promo", "scheduled_for", "rider_rating", "cash_handover", "payment"}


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

    @property
    def is_delivery(self) -> bool:
        return self.fulfillment == "delivery"


class Store:
    def __init__(self, path: str = "bot.db", url: str = "", token: str = "") -> None:
        self.path = path
        self.url = url.strip()
        self.token = token
        self.pg = self.url.startswith(("postgres://", "postgresql://"))
        self.turso = self.url.startswith(("libsql://", "https://", "http://"))
        self._connect()
        if self.turso:
            self.conn.execute_many([(stmt, ()) for stmt in SCHEMA.split(";") if stmt.strip()])
            for table, col, decl in LATER_COLUMNS:
                cols = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        elif self.pg:
            for stmt in PG_SCHEMA.split(";"):
                if stmt.strip():
                    self._q(stmt)
            for table, col, decl in LATER_COLUMNS:
                self._q(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} "
                        + decl.replace("INTEGER", "BIGINT").replace("REAL", "DOUBLE PRECISION"))
        else:
            self.conn.executescript(SCHEMA)
            for table, col, decl in LATER_COLUMNS:
                cols = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            self.conn.commit()

    @property
    def kind(self) -> str:
        return "Turso" if self.turso else "Postgres" if self.pg else "SQLite file"

    def _connect(self) -> None:
        if self.turso:
            from turso import Turso
            self.conn = Turso(self.url, self.token)
        elif self.pg:
            import psycopg
            from psycopg.rows import dict_row
            # autocommit: every statement is saved at once; no prepared statements, so
            # connection poolers (Neon, Supabase) work too.
            self.conn = psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                                        prepare_threshold=None, connect_timeout=20)
        else:
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row

    def _q(self, sql: str, params: tuple = ()):
        """Run one statement. SQL is written with ? placeholders; Postgres gets %s."""
        if not self.pg:  # SQLite file or Turso
            return self.conn.execute(sql, params)
        import psycopg
        sql = sql.replace("?", "%s")
        try:
            return self.conn.execute(sql, params)
        except psycopg.OperationalError:
            # free databases close idle connections; reconnect once and retry
            try:
                self.conn.close()
            except Exception:
                pass
            self._connect()
            return self.conn.execute(sql, params)

    def _commit(self) -> None:
        if not self.pg and not self.turso:
            self.conn.commit()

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
            cart=json.loads(row["cart"] or "{}"),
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

    def session_by_chat(self, chat_id: int) -> Session | None:
        row = self._q("SELECT user_id FROM sessions WHERE chat_id = ?", (chat_id,)).fetchone()
        return self.get_session(row["user_id"], chat_id) if row else None

    # ---- orders --------------------------------------------------------
    def create_order(self, s: Session, prefix: str, subtotal: int, delivery_fee: int, payment: str,
                     paid: bool, discount: int = 0, **extra) -> Order:
        now = time.time()
        discount = max(0, min(discount, subtotal + delivery_fee))
        cur = self._q(
            """INSERT INTO orders (user_id, chat_id, customer_name, cart, notes, fulfillment, address, phone,
                                   subtotal, delivery_fee, total, payment, paid, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""" + (" RETURNING id" if self.pg else ""),
            (s.user_id, s.chat_id, s.name, json.dumps(s.cart), s.notes, s.fulfillment, s.address, s.phone,
             subtotal, delivery_fee, subtotal + delivery_fee - discount, payment, int(paid), NEW, now, now),
        )
        order_id = cur.fetchone()["id"] if self.pg else cur.lastrowid
        code = f"#{prefix}-{200 + order_id}"
        extra = {k: v for k, v in extra.items() if v not in (None, "")}
        if discount:
            extra["discount"] = discount
        if s.fulfillment == "delivery":
            import secrets
            extra["drop_code"] = f"{secrets.randbelow(9000) + 1000}"
        assert set(extra) <= ORDER_FIELDS, extra
        sets = "".join(f", {k} = ?" for k in extra)
        self._q(f"UPDATE orders SET code = ?{sets} WHERE id = ?", (code, *extra.values(), order_id))
        self._commit()
        return self.get_order(order_id)

    def get_order(self, order_id: int) -> Order | None:
        row = self._q("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return self._order(row) if row else None

    def latest_order(self, user_id: int) -> Order | None:
        row = self._q(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 1", (user_id,)
        ).fetchone()
        return self._order(row) if row else None

    def active_orders(self) -> list[Order]:
        q = f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))}) ORDER BY id"
        return [self._order(r) for r in self._q(q, ACTIVE_STATUSES).fetchall()]

    def update_order(self, order_id: int, **fields) -> Order:
        assert set(fields) <= ORDER_FIELDS, fields
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._q(
            f"UPDATE orders SET {sets}, updated_at = ? WHERE id = ?",
            (*fields.values(), time.time(), order_id),
        )
        self._commit()
        return self.get_order(order_id)

    def ratings_to_send(self, since: float) -> list[Order]:
        """Finished orders whose star-rating request has not gone out yet (e.g. the bot restarted)."""
        rows = self._q(
            "SELECT * FROM orders WHERE status = ? AND rating IS NULL AND COALESCE(rating_asked, 0) = 0 "
            "AND updated_at >= ? ORDER BY id", (DELIVERED, since),
        ).fetchall()
        return [self._order(r) for r in rows]

    @staticmethod
    def _order(row) -> Order:
        return Order(
            id=row["id"], code=row["code"], user_id=row["user_id"], chat_id=row["chat_id"],
            customer_name=row["customer_name"], cart=json.loads(row["cart"]), notes=row["notes"] or "",
            fulfillment=row["fulfillment"], address=row["address"] or "", phone=row["phone"] or "", subtotal=row["subtotal"],
            delivery_fee=row["delivery_fee"], total=row["total"], payment=row["payment"],
            paid=bool(row["paid"]), status=row["status"], eta_min=row["eta_min"],
            kitchen_msg_id=row["kitchen_msg_id"], created_at=row["created_at"], rating=row["rating"],
            updated_at=row["updated_at"], rider_id=row["rider_id"], rider_name=row["rider_name"] or "",
            receipt_file=row["receipt_file"] or "", accepted_at=row["accepted_at"], ready_at=row["ready_at"],
            out_at=row["out_at"], done_at=row["done_at"], lat=row["lat"], lon=row["lon"],
            alarms=row["alarms"] or "", drop_code=row["drop_code"] or "", discount=row["discount"] or 0,
            promo=row["promo"] or "", scheduled_for=row["scheduled_for"], rider_rating=row["rider_rating"],
            cash_handover=row["cash_handover"],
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

    def set_staff_phone(self, user_id: int, phone: str) -> None:
        self._q("UPDATE staff SET phone = ? WHERE user_id = ?", (phone, user_id))
        self._commit()

    def remove_staff(self, user_id: int) -> None:
        self._q("DELETE FROM staff WHERE user_id = ?", (user_id,))
        self._commit()

    def create_invite(self, role: str, created_by: int) -> str:
        import secrets
        code = secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
        self._q("INSERT INTO invites (code, role, created_by, created_at) VALUES (?,?,?,?)",
                (code, role, created_by, time.time()))
        self._commit()
        return code

    def use_invite(self, code: str, user_id: int, max_age: float = 7 * 24 * 3600) -> str | None:
        """The role an invite gives, once; None if it is unknown, used or older than a week."""
        row = self._q("SELECT * FROM invites WHERE code = ?", (code,)).fetchone()
        if not row or row["used_by"] or time.time() - (row["created_at"] or 0) > max_age:
            return None
        self._q("UPDATE invites SET used_by = ? WHERE code = ?", (user_id, code))
        self._commit()
        return row["role"]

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

    def set_setting(self, key: str, value: str) -> None:
        self._q("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self._commit()
        self.__dict__.setdefault("_settings", {})[key] = value

    # ---- reports and history ------------------------------------------------
    def orders_between(self, start: float, end: float | None = None) -> list[Order]:
        rows = self._q("SELECT * FROM orders WHERE created_at >= ? AND created_at < ? ORDER BY id",
                       (start, end or time.time() + 60)).fetchall()
        return [self._order(r) for r in rows]

    def count_orders(self, user_id: int, statuses: tuple[str, ...]) -> int:
        row = self._q(f"SELECT COUNT(*) AS n FROM orders WHERE user_id = ? AND status IN "
                      f"({','.join('?' * len(statuses))})", (user_id, *statuses)).fetchone()
        return int(row["n"] or 0)

    def count_promo_uses(self, promo: str, user_id: int | None = None) -> int:
        q = "SELECT COUNT(*) AS n FROM orders WHERE promo = ? AND status NOT IN (?, ?)"
        args: tuple = (promo, REJECTED, CANCELLED)
        if user_id is not None:
            q += " AND user_id = ?"
            args += (user_id,)
        return int(self._q(q, args).fetchone()["n"] or 0)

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
        assert set(fields) <= allowed, fields
        if self.application(user_id) is None:
            self._q("INSERT INTO applications (user_id, created_at) VALUES (?, ?)", (user_id, time.time()))
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            self._q(f"UPDATE applications SET {sets} WHERE user_id = ?", (*fields.values(), user_id))
        self._commit()
        return self.application(user_id)

    def update_staff(self, user_id: int, **fields) -> None:
        assert set(fields) <= {"on_duty", "vehicle", "plate", "phone", "name"}, fields
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._q(f"UPDATE staff SET {sets} WHERE user_id = ?", (*fields.values(), user_id))
        self._commit()

    # ---- cash the riders hand over --------------------------------------------
    def unsettled_cash(self, rider_id: int) -> list[Order]:
        rows = self._q("SELECT * FROM orders WHERE rider_id = ? AND status = ? AND payment = 'cash' "
                       "AND cash_handover IS NULL ORDER BY id", (rider_id, DELIVERED)).fetchall()
        return [self._order(r) for r in rows]

    def settle_cash(self, rider_id: int, by_id: int) -> dict | None:
        orders = self.unsettled_cash(rider_id)
        if not orders:
            return None
        amount = sum(o.total for o in orders)
        cur = self._q("INSERT INTO cash_handovers (rider_id, amount, order_ids, by_id, at) VALUES (?,?,?,?,?)"
                      + (" RETURNING id" if self.pg else ""),
                      (rider_id, amount, json.dumps([o.id for o in orders]), by_id, time.time()))
        hid = cur.fetchone()["id"] if self.pg else cur.lastrowid
        ids = [o.id for o in orders]
        self._q(f"UPDATE orders SET cash_handover = ? WHERE id IN ({','.join('?' * len(ids))})", (hid, *ids))
        self._commit()
        return {"id": hid, "amount": amount, "orders": len(ids)}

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
        """Mark a pending payment as being turned into an order; False if someone else got there first."""
        cur = self._q("UPDATE payments SET status = 'paid' WHERE tx_ref = ? AND status = 'pending'", (tx_ref,))
        self._commit()
        return cur.rowcount == 1

    def set_payment(self, tx_ref: str, **fields) -> None:
        assert set(fields) <= {"status", "order_id"}, fields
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

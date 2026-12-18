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
NEW, ACCEPTED, READY, OUT_FOR_DELIVERY, DELIVERED, REJECTED = (
    "new", "accepted", "ready", "out_for_delivery", "delivered", "rejected",
)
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
                 ("staff", "phone", "TEXT DEFAULT ''"),
                 ("sessions", "phone", "TEXT DEFAULT ''"),
                 ("sessions", "last_address", "TEXT DEFAULT ''"),
                 ("sessions", "pay_method", "TEXT DEFAULT ''"))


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
        )
        if name and s.name != name:
            s.name = name
        return s

    def save_session(self, s: Session) -> None:
        self._q(
            """INSERT INTO sessions (user_id, chat_id, name, stage, cart, notes, fulfillment, address,
                                     upsell_done, human_mode, phone, last_address, pay_method, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET
                 chat_id=excluded.chat_id, name=excluded.name, stage=excluded.stage, cart=excluded.cart,
                 notes=excluded.notes, fulfillment=excluded.fulfillment, address=excluded.address,
                 upsell_done=excluded.upsell_done, human_mode=excluded.human_mode,
                 phone=excluded.phone, last_address=excluded.last_address, pay_method=excluded.pay_method,
                 updated_at=excluded.updated_at""",
            (s.user_id, s.chat_id, s.name, s.stage, json.dumps(s.cart), s.notes, s.fulfillment,
             s.address, int(s.upsell_done), int(s.human_mode), s.phone, s.last_address, s.pay_method,
             time.time()),
        )
        self._commit()

    def session_by_chat(self, chat_id: int) -> Session | None:
        row = self._q("SELECT user_id FROM sessions WHERE chat_id = ?", (chat_id,)).fetchone()
        return self.get_session(row["user_id"], chat_id) if row else None

    # ---- orders --------------------------------------------------------
    def create_order(self, s: Session, prefix: str, subtotal: int, delivery_fee: int, payment: str,
                     paid: bool) -> Order:
        now = time.time()
        cur = self._q(
            """INSERT INTO orders (user_id, chat_id, customer_name, cart, notes, fulfillment, address, phone,
                                   subtotal, delivery_fee, total, payment, paid, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""" + (" RETURNING id" if self.pg else ""),
            (s.user_id, s.chat_id, s.name, json.dumps(s.cart), s.notes, s.fulfillment, s.address, s.phone,
             subtotal, delivery_fee, subtotal + delivery_fee, payment, int(paid), NEW, now, now),
        )
        order_id = cur.fetchone()["id"] if self.pg else cur.lastrowid
        code = f"#{prefix}-{200 + order_id}"
        self._q("UPDATE orders SET code = ? WHERE id = ?", (code, order_id))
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
        allowed = {"status", "eta_min", "kitchen_msg_id", "paid", "rating", "rating_asked", "rider_id",
                   "rider_name", "receipt_file", "accepted_at", "ready_at", "out_at", "done_at", "lat", "lon"}
        assert set(fields) <= allowed, fields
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
        row = self._q("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._q("INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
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

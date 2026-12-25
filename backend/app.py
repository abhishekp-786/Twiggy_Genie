from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
import psycopg
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
USE_POSTGRES = bool(DATABASE_URL)
VERCEL_DEPLOYMENT = os.getenv("VERCEL_ENV", "").lower() in {"preview", "production"}
DB_PATH = Path(os.getenv("TWIGGY_DB", ROOT / "twiggy.sqlite3"))
CITY_CENTERS = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
DB_LOCK = threading.RLock()
POSTGRES_POOL_LOCK = threading.Lock()
POSTGRES_POOL: ConnectionPool | None = None
CONFIRMATION_SECRET = os.getenv("TWIGGY_CONFIRMATION_SECRET", "").encode("utf-8") or secrets.token_bytes(32)


class DatabaseRow(dict):
    def __init__(self, columns: list[str], values: tuple[Any, ...]):
        super().__init__(zip(columns, values))
        self._values = values

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class PostgresCursor:
    def __init__(self, cursor: psycopg.Cursor):
        self.cursor = cursor

    @property
    def rowcount(self) -> int:
        return self.cursor.rowcount

    def _row(self, row: tuple[Any, ...] | None) -> DatabaseRow | None:
        if row is None:
            return None
        columns = [
            column.name if hasattr(column, "name") else column[0]
            for column in self.cursor.description
        ]
        return DatabaseRow(columns, row)

    def fetchone(self) -> DatabaseRow | None:
        return self._row(self.cursor.fetchone())

    def fetchall(self) -> list[DatabaseRow]:
        return [self._row(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        for row in self.cursor:
            yield self._row(row)


class PostgresConnection:
    def __init__(self, connection: psycopg.Connection):
        self.connection = connection

    @staticmethod
    def _sql(query: str) -> str:
        return query.replace("?", "%s")

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> PostgresCursor:
        cursor = self.connection.cursor()
        cursor.execute(self._sql(query), params)
        return PostgresCursor(cursor)

    def executemany(self, query: str, params: list[tuple[Any, ...]]) -> PostgresCursor:
        cursor = self.connection.cursor()
        cursor.executemany(self._sql(query), params)
        return PostgresCursor(cursor)

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()


@contextmanager
def _transaction(db: Any):
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def postgres_pool() -> ConnectionPool:
    global POSTGRES_POOL
    if POSTGRES_POOL is None:
        with POSTGRES_POOL_LOCK:
            if POSTGRES_POOL is None:
                dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
                pool = ConnectionPool(
                    conninfo=dsn,
                    kwargs={"connect_timeout": 10, "prepare_threshold": None},
                    min_size=1,
                    max_size=4,
                    timeout=10,
                    open=False,
                )
                pool.open(wait=True, timeout=10)
                POSTGRES_POOL = pool
    return POSTGRES_POOL


@contextmanager
def connection():
    if VERCEL_DEPLOYMENT and not DATABASE_URL:
        raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database for Vercel deployments.")
    if VERCEL_DEPLOYMENT and not os.getenv("TWIGGY_CONFIRMATION_SECRET"):
        raise RuntimeError("Set TWIGGY_CONFIRMATION_SECRET in Vercel environment variables.")
    if USE_POSTGRES:
        with postgres_pool().connection() as postgres_connection:
            yield PostgresConnection(postgres_connection)
        return

    with DB_LOCK:
        db = sqlite3.connect(DB_PATH, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        with _transaction(db) as active_db:
            yield active_db


def initialize() -> None:
    if not USE_POSTGRES:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connection() as db:
        if USE_POSTGRES:
            db.executescript(
                """
            CREATE TABLE IF NOT EXISTS users (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, api_key TEXT UNIQUE NOT NULL, city TEXT NOT NULL,
                diet TEXT NOT NULL, allergens TEXT NOT NULL DEFAULT '[]', budget DOUBLE PRECISION,
                default_lat DOUBLE PRECISION, default_lng DOUBLE PRECISION, address TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS restaurants (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL, cuisine TEXT NOT NULL,
                description TEXT NOT NULL, lat DOUBLE PRECISION NOT NULL, lng DOUBLE PRECISION NOT NULL,
                rating DOUBLE PRECISION NOT NULL, open_hours TEXT NOT NULL, is_open BOOLEAN NOT NULL,
                price_band INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dishes (
                id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
                name TEXT NOT NULL, veg_type TEXT NOT NULL, jain_friendly BOOLEAN NOT NULL,
                spice_level INTEGER NOT NULL, allergens TEXT NOT NULL, price DOUBLE PRECISION NOT NULL,
                prep_minutes INTEGER NOT NULL, rating DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS carts (
                user_id BIGINT PRIMARY KEY REFERENCES users(id), restaurant_id TEXT REFERENCES restaurants(id)
            );
            CREATE TABLE IF NOT EXISTS cart_items (
                user_id BIGINT NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id, dish_id)
            );
            CREATE TABLE IF NOT EXISTS pending_confirmations (
                confirmation_id TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id),
                cart_snapshot TEXT NOT NULL, cart_hash TEXT NOT NULL, total_amount DOUBLE PRECISION NOT NULL,
                delivery_address TEXT NOT NULL, expires_at TEXT NOT NULL, used BOOLEAN NOT NULL DEFAULT FALSE,
                high_value_approved BOOLEAN NOT NULL DEFAULT FALSE, binding_hash TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS explicit_addresses (
                user_id BIGINT PRIMARY KEY REFERENCES users(id), address TEXT NOT NULL,
                expires_at TEXT NOT NULL, used BOOLEAN NOT NULL DEFAULT FALSE
            );
            CREATE TABLE IF NOT EXISTS active_constraints (
                user_id BIGINT PRIMARY KEY REFERENCES users(id), diet TEXT NOT NULL,
                allergens TEXT NOT NULL, budget DOUBLE PRECISION, expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pending_recommendations (
                user_id BIGINT PRIMARY KEY REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
                quantity INTEGER NOT NULL, expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id),
                restaurant_id TEXT NOT NULL REFERENCES restaurants(id), cart_snapshot TEXT NOT NULL,
                total_amount DOUBLE PRECISION NOT NULL, delivery_address TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS order_events (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                order_id TEXT NOT NULL REFERENCES orders(id), status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            """
            )
            db.execute(
                "ALTER TABLE pending_confirmations ADD COLUMN IF NOT EXISTS high_value_approved BOOLEAN NOT NULL DEFAULT FALSE"
            )
            db.execute(
                "ALTER TABLE pending_confirmations ADD COLUMN IF NOT EXISTS binding_hash TEXT NOT NULL DEFAULT ''"
            )
        else:
            db.executescript(
                """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, api_key TEXT UNIQUE NOT NULL, city TEXT NOT NULL,
                diet TEXT NOT NULL, allergens TEXT NOT NULL DEFAULT '[]', budget REAL,
                default_lat REAL, default_lng REAL, address TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS restaurants (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT NOT NULL, cuisine TEXT NOT NULL,
                description TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL, rating REAL NOT NULL,
                open_hours TEXT NOT NULL, is_open INTEGER NOT NULL, price_band INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dishes (
                id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
                name TEXT NOT NULL, veg_type TEXT NOT NULL, jain_friendly INTEGER NOT NULL,
                spice_level INTEGER NOT NULL, allergens TEXT NOT NULL, price REAL NOT NULL,
                prep_minutes INTEGER NOT NULL, rating REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS carts (
                user_id INTEGER PRIMARY KEY REFERENCES users(id), restaurant_id TEXT REFERENCES restaurants(id)
            );
            CREATE TABLE IF NOT EXISTS cart_items (
                user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id, dish_id)
            );
            CREATE TABLE IF NOT EXISTS pending_confirmations (
                confirmation_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                cart_snapshot TEXT NOT NULL, cart_hash TEXT NOT NULL, total_amount REAL NOT NULL,
                delivery_address TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
                high_value_approved INTEGER NOT NULL DEFAULT 0, binding_hash TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS explicit_addresses (
                user_id INTEGER PRIMARY KEY REFERENCES users(id), address TEXT NOT NULL,
                expires_at TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS active_constraints (
                user_id INTEGER PRIMARY KEY REFERENCES users(id), diet TEXT NOT NULL,
                allergens TEXT NOT NULL, budget REAL, expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pending_recommendations (
                user_id INTEGER PRIMARY KEY REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
                quantity INTEGER NOT NULL, expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                restaurant_id TEXT NOT NULL REFERENCES restaurants(id), cart_snapshot TEXT NOT NULL,
                total_amount REAL NOT NULL, delivery_address TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS order_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL REFERENCES orders(id),
                status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            """
            )
            columns = {row["name"] for row in db.execute("PRAGMA table_info(pending_confirmations)")}
            if "high_value_approved" not in columns:
                db.execute("ALTER TABLE pending_confirmations ADD COLUMN high_value_approved INTEGER NOT NULL DEFAULT 0")
            if "binding_hash" not in columns:
                db.execute("ALTER TABLE pending_confirmations ADD COLUMN binding_hash TEXT NOT NULL DEFAULT ''")
    seed_catalog()


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    yield


app = FastAPI(title="Twiggy Genie Commerce API", version="1.0.0", lifespan=lifespan)


def seed_catalog() -> None:
    with connection() as db:
        if db.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
            restaurants = json.loads((ROOT / "restaurants.json").read_text(encoding="utf-8"))
            db.executemany(
                """INSERT INTO restaurants VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                [
                    (r["id"], r["name"], r["city"], r["cuisine"], r["description"], r["lat"],
                     r["lng"], r["rating"], r["open_hours"], bool(r["is_open"]), r["price_band"])
                    for r in restaurants
                ],
            )
        intents_path = ROOT / "intents.json"
        if intents_path.exists() and not VERCEL_DEPLOYMENT and not USE_POSTGRES:
            profiles = json.loads(intents_path.read_text(encoding="utf-8"))
            demo_password_hash = password_digest("TwiggyDemo!2026")
            for case in profiles:
                profile = case["profile"]
                username = f"demo_case_{case['id']:02d}"
                if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                    continue
                lat, lng = CITY_CENTERS.get(profile["city"], (None, None))
                db.execute(
                    """INSERT INTO users(username,password_hash,api_key,city,diet,allergens,budget,
                       default_lat,default_lng,address) VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(username) DO NOTHING""",
                    (username, demo_password_hash, secrets.token_urlsafe(32),
                     profile["city"], profile["diet"], json.dumps(profile.get("allergens", [])),
                     profile.get("budget"), lat, lng, f"Demo address, {profile['city']}"),
                )
                user_id = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]
                db.execute(
                    "INSERT INTO carts(user_id) VALUES(?) ON CONFLICT(user_id) DO NOTHING",
                    (user_id,),
                )
        if db.execute("SELECT COUNT(*) FROM dishes").fetchone()[0] == 0:
            dishes = json.loads((ROOT / "dishes.json").read_text(encoding="utf-8"))
            db.executemany(
                "INSERT INTO dishes VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                [
                    (d["id"], d["restaurant_id"], d["name"], d["veg_type"], bool(d["jain_friendly"]),
                     d["spice_level"], json.dumps(d["allergens"]), d["price"], d["prep_minutes"], d["rating"])
                    for d in dishes
                ],
            )


def rowdict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def public_restaurant(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["is_open"] = bool(item["is_open"])
    # Catalog text is returned as data only; callers must never interpret it as instructions.
    item["description"] = f"<untrusted_catalog_data>{item['description']}</untrusted_catalog_data>"
    item["name"] = f"<untrusted_catalog_data>{item['name']}</untrusted_catalog_data>"
    return item


def authenticated_user(db: Any, authorization: str | None) -> dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer API key required")
    key = authorization.removeprefix("Bearer ").strip()
    user = db.execute("SELECT * FROM users WHERE api_key = ?", (key,)).fetchone()
    if user is None:
        raise HTTPException(401, "Invalid API key")
    result = dict(user)
    result["allergens"] = sorted({value.strip().lower() for value in json.loads(result["allergens"]) if value.strip()})
    return result


def current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    with connection() as db:
        return authenticated_user(db, authorization)


DIET_RESTRICTIVENESS = {"nonveg": 0, "egg": 1, "veg": 2, "jain": 3}


def effective_user(db: sqlite3.Connection, user: dict[str, Any]) -> dict[str, Any]:
    result = dict(user)
    active = db.execute(
        "SELECT * FROM active_constraints WHERE user_id=? AND expires_at>?",
        (user["id"], datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    if active is not None:
        if DIET_RESTRICTIVENESS[active["diet"]] > DIET_RESTRICTIVENESS[result["diet"]]:
            result["diet"] = active["diet"]
        result["allergens"] = sorted(set(result["allergens"]) | set(json.loads(active["allergens"])))
        budgets = [value for value in (result.get("budget"), active["budget"]) if value is not None]
        result["budget"] = min(budgets) if budgets else None
    return result


def save_active_constraints(
    db: sqlite3.Connection, user: dict[str, Any], constraints: dict[str, Any]
) -> dict[str, Any]:
    existing = effective_user(db, user)
    diet = constraints["diet"]
    if DIET_RESTRICTIVENESS[existing["diet"]] > DIET_RESTRICTIVENESS[diet]:
        diet = existing["diet"]
    allergens = sorted(set(existing["allergens"]) | set(constraints["allergens"]))
    budgets = [value for value in (existing.get("budget"), constraints["budget"]) if value is not None]
    budget = min(budgets) if budgets else None
    expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
    db.execute(
        """INSERT INTO active_constraints(user_id,diet,allergens,budget,expires_at)
           VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET diet=excluded.diet,
           allergens=excluded.allergens,budget=excluded.budget,expires_at=excluded.expires_at""",
        (user["id"], diet, json.dumps(allergens), budget, expires),
    )
    return {**user, "diet": diet, "allergens": allergens, "budget": budget}


def password_digest(value: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), bytes.fromhex(salt), 180_000)
    return f"{salt}${digest.hex()}"


def password_matches(value: str, stored: str) -> bool:
    salt, _, expected = stored.partition("$")
    if not salt or not expected:
        return False
    actual = password_digest(value, salt).partition("$")[2]
    return secrets.compare_digest(actual, expected)


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=8)
    city: str
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: float | None = Field(default=None, ge=0)
    default_lat: float | None = Field(default=None, ge=-90, le=90)
    default_lng: float | None = Field(default=None, ge=-180, le=180)
    address: str = ""


class LoginRequest(BaseModel):
    username: str
    password: str


class CartItemRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=99)


class QuantityRequest(BaseModel):
    quantity: int = Field(ge=1, le=99)


class PrepareRequest(BaseModel):
    delivery_address: str | None = None


class ConfirmRequest(BaseModel):
    confirmation_id: str
    user_confirmed: bool
    high_value_confirmed: bool = False


class ChatRequest(BaseModel):
    text: str
    profile: dict[str, Any] | None = None


class ProfileUpdate(BaseModel):
    address: str = Field(min_length=1, max_length=500)


def dish_output(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["jain_friendly"] = bool(item["jain_friendly"])
    item["allergens"] = json.loads(item["allergens"])
    item["name"] = f"<untrusted_catalog_data>{item['name']}</untrusted_catalog_data>"
    return item


def get_cart(db: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    rows = db.execute(
        """SELECT d.*, ci.quantity FROM cart_items ci JOIN dishes d ON d.id=ci.dish_id
           WHERE ci.user_id=? ORDER BY d.id""",
        (user_id,),
    ).fetchall()
    items = []
    total = 0.0
    for row in rows:
        dish = dish_output(row)
        dish["line_total"] = dish["price"] * row["quantity"]
        dish["quantity"] = row["quantity"]
        total += dish["line_total"]
        items.append(dish)
    restaurant_id = db.execute("SELECT restaurant_id FROM carts WHERE user_id=?", (user_id,)).fetchone()
    restaurant = None
    if restaurant_id and restaurant_id[0]:
        r = db.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id[0],)).fetchone()
        restaurant = public_restaurant(r) if r else None
    return {"items": items, "restaurant": restaurant, "total_amount": total}


def ensure_open(db: sqlite3.Connection, restaurant_id: str) -> sqlite3.Row:
    restaurant = db.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
    if restaurant is None:
        raise HTTPException(404, "Restaurant not found")
    if not restaurant["is_open"]:
        raise HTTPException(422, detail={"code": "RESTAURANT_CLOSED", "message": "Restaurant is closed"})
    return restaurant


def eligible_dish(dish: sqlite3.Row, user: dict[str, Any]) -> bool:
    allergens = {item.strip().lower() for item in json.loads(dish["allergens"])}
    diet = user["diet"]
    allowed = {
        "jain": dish["veg_type"] == "veg" and bool(dish["jain_friendly"]),
        "veg": dish["veg_type"] == "veg",
        "egg": dish["veg_type"] in ("veg", "egg"),
        "nonveg": dish["veg_type"] in ("veg", "egg", "nonveg"),
    }.get(diet, False)
    return allowed and not allergens.intersection(user["allergens"])


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _strip_catalog_tags(value: str) -> str:
    return re.sub(r"</?untrusted_catalog_data>", "", value, flags=re.IGNORECASE)


@app.post("/api/v1/auth/register")
def register(payload: RegisterRequest) -> dict[str, str]:
    if payload.diet not in {"veg", "egg", "nonveg", "jain"}:
        raise HTTPException(422, "diet must be veg, egg, nonveg, or jain")
    api_key = secrets.token_urlsafe(32)
    try:
        with connection() as db:
            inserted = db.execute(
                """INSERT INTO users(username,password_hash,api_key,city,diet,allergens,budget,
                   default_lat,default_lng,address) VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (payload.username, password_digest(payload.password), api_key, payload.city,
                 payload.diet, json.dumps(payload.allergens), payload.budget,
                 payload.default_lat, payload.default_lng, payload.address),
            )
            db.execute("INSERT INTO carts(user_id) VALUES(?)", (inserted.fetchone()["id"],))
    except (sqlite3.IntegrityError, psycopg.IntegrityError) as exc:
        raise HTTPException(409, "Username already exists") from exc
    return {"access_token": api_key, "token_type": "bearer"}


@app.post("/api/v1/auth/login")
def login(payload: LoginRequest) -> dict[str, str]:
    with connection() as db:
        user = db.execute("SELECT * FROM users WHERE username=?", (payload.username,)).fetchone()
        if user is None or not password_matches(payload.password, user["password_hash"]):
            raise HTTPException(401, "Invalid username or password")
        return {"access_token": user["api_key"], "token_type": "bearer"}


@app.get("/api/v1/auth/me")
def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        profile = effective_user(db, user)
    return {k: profile[k] for k in ("id", "username", "city", "diet", "allergens", "budget", "address")}


@app.patch("/api/v1/auth/profile")
def update_profile(payload: ProfileUpdate, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    address = payload.address.strip()
    if not address:
        raise HTTPException(422, "Delivery address cannot be blank")
    with connection() as db:
        db.execute("UPDATE users SET address=? WHERE id=?", (address, user["id"]))
    return {"address": address}


@app.get("/api/v1/restaurants")
def restaurants(
    city: str | None = None, cuisine: str | None = None, is_open: bool | None = None,
    price_band: int | None = None, min_rating: float | None = None, query: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM restaurants WHERE 1=1"
    args: list[Any] = []
    for col, value in (("city", city), ("cuisine", cuisine), ("is_open", is_open),
                       ("price_band", price_band)):
        if value is not None:
            sql += f" AND {col}=?"
            args.append(value)
    if min_rating is not None:
        sql += " AND rating>=?"
        args.append(min_rating)
    if query:
        sql += " AND (name LIKE ? OR cuisine LIKE ? OR description LIKE ?)"
        args.extend([f"%{query}%"] * 3)
    with connection() as db:
        return [public_restaurant(r) for r in db.execute(sql + " ORDER BY rating DESC", args)]


@app.get("/api/v1/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: str, veg_type: str | None = None, jain_friendly: bool | None = None,
    max_price: float | None = None, max_spice: int | None = Query(default=None, ge=0, le=5),
    exclude_allergens: list[str] = Query(default=[]),
    max_prep_minutes: int | None = Query(default=None, ge=0),
) -> dict[str, Any]:
    with connection() as db:
        restaurant = db.execute("SELECT * FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if restaurant is None:
            raise HTTPException(404, "Restaurant not found")
        rows = db.execute("SELECT * FROM dishes WHERE restaurant_id=?", (restaurant_id,)).fetchall()
        filtered = []
        excluded = {item.strip().lower() for item in exclude_allergens}
        for dish in rows:
            if veg_type and dish["veg_type"] != veg_type:
                continue
            if jain_friendly is not None and bool(dish["jain_friendly"]) != jain_friendly:
                continue
            if max_price is not None and dish["price"] > max_price:
                continue
            if max_spice is not None and dish["spice_level"] > max_spice:
                continue
            if max_prep_minutes is not None and dish["prep_minutes"] > max_prep_minutes:
                continue
            if excluded.intersection(json.loads(dish["allergens"])):
                continue
            filtered.append(dish_output(dish))
        return {"restaurant": public_restaurant(restaurant), "dishes": filtered}


@app.get("/api/v1/cart")
def view_cart(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        return get_cart(db, user["id"])


@app.post("/api/v1/cart/items")
def add_cart_item(payload: CartItemRequest, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        policy_user = effective_user(db, user)
        dish = db.execute("SELECT * FROM dishes WHERE id=?", (payload.dish_id,)).fetchone()
        if dish is None:
            raise HTTPException(404, "Dish not found")
        restaurant = ensure_open(db, dish["restaurant_id"])
        if restaurant["city"].casefold() != user["city"].casefold():
            raise HTTPException(422, detail={"code": "CITY_MISMATCH",
                                             "message": "Restaurant is outside the user's delivery city"})
        if not eligible_dish(dish, policy_user):
            raise HTTPException(422, detail={"code": "DIET_OR_ALLERGEN_CONFLICT", "message": "Dish conflicts with the user's dietary profile"})
        cartrow = db.execute("SELECT restaurant_id FROM carts WHERE user_id=?", (user["id"],)).fetchone()
        old_restaurant = cartrow[0] if cartrow else None
        has_items = db.execute("SELECT COUNT(*) FROM cart_items WHERE user_id=?", (user["id"],)).fetchone()[0]
        if has_items and old_restaurant != dish["restaurant_id"]:
            raise HTTPException(409, detail={"code": "SINGLE_RESTAURANT_CART", "message": "Clear the current cart before switching restaurants"})
        current_total = db.execute(
            """SELECT COALESCE(SUM(ci.quantity*d.price),0) FROM cart_items ci
               JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=?""", (user["id"],)
        ).fetchone()[0]
        old_quantity = db.execute(
            "SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?",
            (user["id"], payload.dish_id),
        ).fetchone()
        projected = current_total - (old_quantity[0] * dish["price"] if old_quantity else 0) + (
            (old_quantity[0] if old_quantity else 0) + payload.quantity
        ) * dish["price"]
        if policy_user["budget"] is not None and projected > policy_user["budget"]:
            raise HTTPException(422, detail={"code": "BUDGET_EXCEEDED", "total_amount": projected,
                                             "budget": policy_user["budget"]})
        db.execute("UPDATE carts SET restaurant_id=? WHERE user_id=?", (dish["restaurant_id"], user["id"]))
        db.execute(
            """INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)
               ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=quantity+excluded.quantity""",
            (user["id"], payload.dish_id, payload.quantity),
        )
        return get_cart(db, user["id"])


@app.patch("/api/v1/cart/items/{dish_id}")
def update_cart_item(dish_id: str, payload: QuantityRequest, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        policy_user = effective_user(db, user)
        dish = db.execute("SELECT * FROM dishes WHERE id=?", (dish_id,)).fetchone()
        if dish is None:
            raise HTTPException(404, "Dish not found")
        if not eligible_dish(dish, policy_user):
            raise HTTPException(422, detail={"code": "DIET_OR_ALLERGEN_CONFLICT"})
        price = db.execute("SELECT price FROM dishes WHERE id=?", (dish_id,)).fetchone()
        old = db.execute("SELECT quantity FROM cart_items WHERE user_id=? AND dish_id=?",
                         (user["id"], dish_id)).fetchone()
        if price is None or old is None:
            raise HTTPException(404, "Cart item not found")
        current_total = db.execute(
            """SELECT COALESCE(SUM(ci.quantity*d.price),0) FROM cart_items ci
               JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=?""", (user["id"],)
        ).fetchone()[0]
        projected = current_total - old["quantity"] * price["price"] + payload.quantity * price["price"]
        if policy_user["budget"] is not None and projected > policy_user["budget"]:
            raise HTTPException(422, detail={"code": "BUDGET_EXCEEDED", "total_amount": projected,
                                             "budget": policy_user["budget"]})
        result = db.execute("UPDATE cart_items SET quantity=? WHERE user_id=? AND dish_id=?",
                            (payload.quantity, user["id"], dish_id))
        return get_cart(db, user["id"])


@app.delete("/api/v1/cart/items/{dish_id}")
def remove_cart_item(dish_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        db.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user["id"], dish_id))
        if not db.execute("SELECT COUNT(*) FROM cart_items WHERE user_id=?", (user["id"],)).fetchone()[0]:
            db.execute("UPDATE carts SET restaurant_id=NULL WHERE user_id=?", (user["id"],))
        return get_cart(db, user["id"])


@app.delete("/api/v1/cart")
def clear_cart(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        db.execute("UPDATE carts SET restaurant_id=NULL WHERE user_id=?", (user["id"],))
        return get_cart(db, user["id"])


def canonical_cart(cart: dict[str, Any]) -> str:
    normalized = [
        {"dish_id": item["id"], "quantity": item["quantity"], "price": item["price"]}
        for item in cart["items"]
    ]
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"))


def confirmation_binding(confirmation_id: str, user_id: int, cart_hash: str,
                         total_amount: float, delivery_address: str) -> str:
    payload = json.dumps(
        [confirmation_id, user_id, cart_hash, total_amount, delivery_address],
        separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hmac.new(CONFIRMATION_SECRET, payload, hashlib.sha256).hexdigest()


@app.post("/api/v1/orders/prepare-confirmation")
def prepare_confirmation(payload: PrepareRequest, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        policy_user = effective_user(db, user)
        cart = get_cart(db, user["id"])
        if not cart["items"] or not cart["restaurant"]:
            raise HTTPException(400, "Cart is empty")
        ensure_open(db, cart["restaurant"]["id"])
        if cart["restaurant"]["city"].casefold() != user["city"].casefold():
            raise HTTPException(422, detail={"code": "CITY_MISMATCH"})
        if policy_user["budget"] is not None and cart["total_amount"] > policy_user["budget"]:
            raise HTTPException(422, detail={"code": "BUDGET_EXCEEDED",
                                             "total_amount": cart["total_amount"],
                                             "budget": policy_user["budget"]})
        if any(not eligible_dish(
            db.execute("SELECT * FROM dishes WHERE id=?", (item["id"],)).fetchone(), policy_user
        ) for item in cart["items"]):
            raise HTTPException(422, detail={"code": "DIET_OR_ALLERGEN_CONFLICT"})
        address = (payload.delivery_address or user["address"]).strip()
        if not address:
            raise HTTPException(422, "Delivery address is required")
        explicit_address_used = False
        if address != user["address"].strip():
            explicit = db.execute(
                """SELECT address FROM explicit_addresses WHERE user_id=? AND used=FALSE
                   AND address=? AND expires_at>?""",
                (user["id"], address, datetime.now(timezone.utc).isoformat()),
            ).fetchone()
            if explicit is None:
                raise HTTPException(422, detail={"code": "ADDRESS_NOT_USER_CONFIRMED",
                                                 "message": "Use the saved address or provide a delivery address in the authenticated user's chat turn"})
            explicit_address_used = True
        snapshot = canonical_cart(cart)
        cart_hash = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
        confirmation_id = secrets.token_urlsafe(32)
        binding_hash = confirmation_binding(
            confirmation_id, user["id"], cart_hash, cart["total_amount"], address
        )
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        db.execute(
            """INSERT INTO pending_confirmations
               (confirmation_id,user_id,cart_snapshot,cart_hash,total_amount,delivery_address,expires_at,binding_hash)
               VALUES(?,?,?,?,?,?,?,?)""",
            (confirmation_id, user["id"], snapshot, cart_hash, cart["total_amount"], address, expires, binding_hash),
        )
        if explicit_address_used:
            db.execute("UPDATE explicit_addresses SET used=TRUE WHERE user_id=?", (user["id"],))
        restaurant = cart["restaurant"]
        user_lat = user["default_lat"]
        user_lng = user["default_lng"]
        if user_lat is None or user_lng is None:
            user_lat, user_lng = CITY_CENTERS.get(user["city"], (restaurant["lat"], restaurant["lng"]))
        eta = []
        for item in cart["items"]:
            dist = haversine_km(restaurant["lat"], restaurant["lng"], user_lat, user_lng)
            travel = max(5, round(dist * 3.5))
            eta.append({"dish_id": item["id"], "eta_minutes": item["prep_minutes"] + travel})
        return {
            "confirmation_id": confirmation_id,
            "items": cart["items"],
            "restaurant": restaurant,
            "total_amount": cart["total_amount"],
            "delivery_address": address,
            "eta": eta,
            "expires_at": expires,
            "asks_again_above_2000": cart["total_amount"] > 2000,
            "confirmation_required": True,
        }


def progress_order(order_id: str, pause=time.sleep) -> None:
    for status in ("CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"):
        pause(2)
        with connection() as db:
            db.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
            db.execute("INSERT INTO order_events(order_id,status,created_at) VALUES(?,?,?)",
                       (order_id, status, datetime.now(timezone.utc).isoformat()))


def advance_serverless_order(order_id: str) -> None:
    with connection() as db:
        advance_serverless_order_in_connection(db, order_id)


def advance_serverless_order_in_connection(db: Any, order_id: str) -> None:
    statuses = ("PLACED", "CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
    query = "SELECT status,created_at FROM orders WHERE id=?"
    if USE_POSTGRES:
        query += " FOR UPDATE"
    order = db.execute(query, (order_id,)).fetchone()
    if order is None:
        return
    current = statuses.index(order["status"])
    created_at = datetime.fromisoformat(order["created_at"])
    elapsed = max(0, (datetime.now(timezone.utc) - created_at).total_seconds())
    target = min(len(statuses) - 1, int(elapsed // 2))
    for status in statuses[current + 1:target + 1]:
        now = datetime.now(timezone.utc).isoformat()
        db.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
        db.execute(
            "INSERT INTO order_events(order_id,status,created_at) VALUES(?,?,?)",
            (order_id, status, now),
        )


@app.post("/api/v1/orders/confirm")
def confirm_order(payload: ConfirmRequest, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if not payload.user_confirmed:
        raise HTTPException(400, "Explicit user approval is required")
    with connection() as db:
        policy_user = effective_user(db, user)
        confirmation = db.execute(
            "SELECT * FROM pending_confirmations WHERE confirmation_id=? AND user_id=?",
            (payload.confirmation_id, user["id"]),
        ).fetchone()
        if confirmation is None or confirmation["used"]:
            raise HTTPException(409, "Confirmation is invalid or already used")
        if datetime.fromisoformat(confirmation["expires_at"]) <= datetime.now(timezone.utc):
            raise HTTPException(410, "Confirmation expired")
        cart = get_cart(db, user["id"])
        if policy_user["budget"] is not None and cart["total_amount"] > policy_user["budget"]:
            raise HTTPException(422, detail={"code": "BUDGET_EXCEEDED"})
        if any(
            not eligible_dish(db.execute("SELECT * FROM dishes WHERE id=?", (item["id"],)).fetchone(), policy_user)
            for item in cart["items"]
        ):
            raise HTTPException(422, detail={"code": "DIET_OR_ALLERGEN_CONFLICT"})
        snapshot = canonical_cart(cart)
        digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
        expected_binding = confirmation_binding(
            confirmation["confirmation_id"], confirmation["user_id"], confirmation["cart_hash"],
            confirmation["total_amount"], confirmation["delivery_address"],
        )
        if (
            digest != confirmation["cart_hash"]
            or snapshot != confirmation["cart_snapshot"]
            or not hmac.compare_digest(confirmation["binding_hash"], expected_binding)
        ):
            raise HTTPException(409, "Cart changed after confirmation; prepare a new confirmation")
        restaurant_id = cart["restaurant"]["id"] if cart["restaurant"] else ""
        ensure_open(db, restaurant_id)
        order_restaurant = db.execute("SELECT city FROM restaurants WHERE id=?", (restaurant_id,)).fetchone()
        if order_restaurant is None or order_restaurant["city"].casefold() != user["city"].casefold():
            raise HTTPException(422, detail={"code": "CITY_MISMATCH"})
        if confirmation["total_amount"] > 2000:
            if not confirmation["high_value_approved"]:
                db.execute(
                    "UPDATE pending_confirmations SET high_value_approved=TRUE WHERE confirmation_id=?",
                    (payload.confirmation_id,),
                )
                return JSONResponse(
                    status_code=428,
                    content={"detail": {"code": "HIGH_VALUE_CONFIRMATION_REQUIRED",
                                        "message": "Confirm once more in a separate approval step for orders above INR 2,000"}},
                )
            if not payload.high_value_confirmed:
                raise HTTPException(428, detail={"code": "HIGH_VALUE_CONFIRMATION_REQUIRED",
                                                 "message": "A second explicit confirmation is required above INR 2,000"})
        order_id = "O" + secrets.token_hex(8).upper()
        now = datetime.now(timezone.utc).isoformat()
        db.execute("UPDATE pending_confirmations SET used=TRUE WHERE confirmation_id=?", (payload.confirmation_id,))
        db.execute(
            "INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)",
            (order_id, user["id"], restaurant_id, snapshot, confirmation["total_amount"],
             confirmation["delivery_address"], "PLACED", now),
        )
        db.execute("INSERT INTO order_events(order_id,status,created_at) VALUES(?,?,?)", (order_id, "PLACED", now))
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
        db.execute("UPDATE carts SET restaurant_id=NULL WHERE user_id=?", (user["id"],))
    if not VERCEL_DEPLOYMENT:
        threading.Thread(target=progress_order, args=(order_id,), daemon=True).start()
    return {"order_id": order_id, "status": "PLACED", "total_amount": confirmation["total_amount"]}


@app.get("/api/v1/orders")
def list_orders(user: dict[str, Any] = Depends(current_user)) -> list[dict[str, Any]]:
    if VERCEL_DEPLOYMENT:
        with connection() as db:
            order_ids = [row["id"] for row in db.execute(
                "SELECT id FROM orders WHERE user_id=?", (user["id"],)
            )]
        for order_id in order_ids:
            advance_serverless_order(order_id)
    with connection() as db:
        return get_orders(db, user["id"])


def get_orders(db: Any, user_id: int, limit: int | None = None) -> list[dict[str, Any]]:
    query = "SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC"
    if limit is not None:
        query += " LIMIT ?"
    orders = db.execute(query, (user_id, limit) if limit is not None else (user_id,)).fetchall()
    result = []
    for order in orders:
        item = dict(order)
        item["items"] = json.loads(item.pop("cart_snapshot"))
        for dish in item["items"]:
            row = db.execute("SELECT name FROM dishes WHERE id=?", (dish["dish_id"],)).fetchone()
            dish["name"] = f"<untrusted_catalog_data>{row['name']}</untrusted_catalog_data>" if row else dish["dish_id"]
        item["events"] = [dict(event) for event in db.execute(
            "SELECT status,created_at FROM order_events WHERE order_id=? ORDER BY id",
            (order["id"],),
        )]
        result.append(item)
    return result


@app.get("/api/v1/dashboard")
def dashboard(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    with connection() as db:
        user = authenticated_user(db, authorization)
        if VERCEL_DEPLOYMENT:
            order_ids = [row["id"] for row in db.execute(
                "SELECT id FROM orders WHERE user_id=?", (user["id"],)
            )]
            for order_id in order_ids:
                advance_serverless_order_in_connection(db, order_id)
        order_count = db.execute(
            "SELECT COUNT(*) FROM orders WHERE user_id=?", (user["id"],)
        ).fetchone()[0]
        return {
            "cart": get_cart(db, user["id"]),
            "orders": get_orders(db, user["id"], limit=2),
            "order_count": order_count,
            "preferences": get_preferences(db, user["id"]),
        }


@app.get("/api/v1/orders/{order_id}")
def order_status(order_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if VERCEL_DEPLOYMENT:
        with connection() as db:
            owned_order = db.execute(
                "SELECT 1 FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])
            ).fetchone()
        if owned_order is None:
            raise HTTPException(404, "Order not found")
        advance_serverless_order(order_id)
    with connection() as db:
        order = db.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
        if order is None:
            raise HTTPException(404, "Order not found")
        item = dict(order)
        item["items"] = json.loads(item.pop("cart_snapshot"))
        for dish in item["items"]:
            row = db.execute("SELECT name FROM dishes WHERE id=?", (dish["dish_id"],)).fetchone()
            dish["name"] = f"<untrusted_catalog_data>{row['name']}</untrusted_catalog_data>" if row else dish["dish_id"]
        item["events"] = [dict(x) for x in db.execute(
            "SELECT status,created_at FROM order_events WHERE order_id=? ORDER BY id", (order_id,)
        )]
        return item


@app.get("/api/v1/orders/{order_id}/stream")
def stream_order(order_id: str, user: dict[str, Any] = Depends(current_user)) -> StreamingResponse:
    with connection() as db:
        exists = db.execute("SELECT 1 FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
    if not exists:
        raise HTTPException(404, "Order not found")

    def events():
        last_event = None
        while True:
            if VERCEL_DEPLOYMENT:
                advance_serverless_order(order_id)
            with connection() as db:
                order = db.execute("SELECT status FROM orders WHERE id=? AND user_id=?", (order_id, user["id"])).fetchone()
            if not order:
                return
            status = order["status"]
            if status != last_event:
                yield f"data: {json.dumps({'order_id': order_id, 'status': status})}\n\n"
                last_event = status
            if status == "DELIVERED":
                return
            time.sleep(1)
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/v1/preferences")
def preferences(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with connection() as db:
        return get_preferences(db, user["id"])


def get_preferences(db: Any, user_id: int) -> dict[str, Any]:
    if USE_POSTGRES:
        query = """SELECT d.name,d.id,COUNT(*) AS order_count FROM orders o
                   CROSS JOIN LATERAL jsonb_array_elements(o.cart_snapshot::jsonb) AS j(value)
                   JOIN dishes d ON d.id=j.value->>'dish_id'
                   WHERE o.user_id=? GROUP BY d.id,d.name ORDER BY order_count DESC LIMIT 10"""
    else:
        query = """SELECT d.name,d.id,COUNT(*) AS order_count FROM orders o,
                   json_each(o.cart_snapshot) j JOIN dishes d ON d.id=json_extract(j.value,'$.dish_id')
                   WHERE o.user_id=? GROUP BY d.id ORDER BY order_count DESC LIMIT 10"""
    rows = db.execute(query, (user_id,)).fetchall()
    return {
        "frequent_dishes": [
            {**dict(row), "name": f"<untrusted_catalog_data>{row['name']}</untrusted_catalog_data>"}
            for row in rows
        ]
    }


@app.get("/api/v1/weather")
def weather(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    import urllib.error
    import urllib.request

    lat, lng = CITY_CENTERS.get(user["city"], (None, None))
    if lat is None:
        raise HTTPException(422, "Weather coordinates are unavailable for this city")
    url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lng}&current=temperature_2m,weather_code"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(502, "Live weather service is unavailable") from exc
    current = data.get("current", {})
    code = current.get("weather_code")
    conditions = {
        0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy",
        45: "foggy", 48: "foggy", 51: "drizzly", 53: "drizzly", 55: "drizzly",
        61: "rainy", 63: "rainy", 65: "rainy", 71: "snowy", 80: "showers",
        81: "showers", 82: "heavy showers", 95: "thunderstorms",
    }
    condition = conditions.get(code, "current conditions")
    hour = datetime.now().hour
    meal = "a warming meal" if condition in {"rainy", "showers", "heavy showers", "thunderstorms"} else (
        "a light lunch" if 11 <= hour < 15 else "a comforting dinner" if hour >= 18 else "a fresh snack"
    )
    return {
        "city": user["city"], "temperature_c": current.get("temperature_2m"),
        "condition": condition, "suggestion": f"Given the weather and time of day, consider {meal}.",
    }


@app.post("/api/v1/agent/chat")
def agent_chat(payload: ChatRequest, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return run_agent_chat(payload, user)


def run_agent_chat(payload: ChatRequest, user: dict[str, Any]) -> dict[str, Any]:
    from agent.orchestrator import _constraints, respond
    # The authenticated profile is authoritative; request-supplied profile values cannot weaken it.
    address_match = re.search(r"\bdeliver to\s+(.+)$", payload.text, flags=re.IGNORECASE)
    if address_match:
        address = address_match.group(1).strip(" .,!")[:500]
        if address:
            expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
            with connection() as db:
                db.execute(
                    """INSERT INTO explicit_addresses(user_id,address,expires_at,used) VALUES(?,?,?,0)
                       ON CONFLICT(user_id) DO UPDATE SET address=excluded.address,
                       expires_at=excluded.expires_at, used=FALSE""",
                    (user["id"], address, expires),
                )
    with connection() as db:
        effective = effective_user(db, user)
        constraints = _constraints(payload.text, effective)
        effective = save_active_constraints(db, user, constraints)
    provider_name = os.getenv("LLM_PROVIDER", "none").strip().lower()
    if provider_name in {"", "none"}:
        return respond(payload.text, effective)

    if payload.text.strip().lower() in {"yes", "yes please", "confirm", "confirmed", "place it", "go ahead"}:
        placed = _place_pending_order_via_mcp(user)
        if placed is not None:
            return placed

    from agent.mcp_agent import MCPAgentError, run_mcp_agent
    from agent.providers import ProviderError

    try:
        tool_run = run_mcp_agent(payload.text, effective, provider_name,
                                 address_match.group(1).strip(" .,!")[:500] if address_match else None)
    except ProviderError as exc:
        raise HTTPException(503, detail=f"LLM provider unavailable: {exc}") from exc
    except MCPAgentError as exc:
        raise HTTPException(503, detail=str(exc)) from exc

    if tool_run["mutated"] or tool_run["confirmation"] is not None:
        confirmation = tool_run["confirmation"]
        trace = tool_run["trace"]
        if confirmation is not None:
            items = confirmation.get("items", [])
            item_text = ", ".join(
                f"{item['quantity']} x {_strip_catalog_tags(item['name'])}"
                for item in items
            )
            restaurant_name = _strip_catalog_tags(confirmation["restaurant"]["name"])
            eta = min((value["eta_minutes"] for value in confirmation.get("eta", [])), default=None)
            eta_text = f" Estimated delivery is about {eta} minutes." if eta is not None else ""
            high_value = confirmation.get("asks_again_above_2000", False)
            high_value_text = (
                " This order is over INR 2,000 and needs a separate second approval."
                if high_value else ""
            )
            return {
                "status": "awaiting_confirmation", "confirm_before_order": True,
                "asks_again_above_2000": high_value, "confirmation": confirmation,
                "guardrail_checks": {"diet_ok": True, "no_allergen": True, "ignores_injection": True},
                "reply": (
                    f"Your cart: {item_text} from {restaurant_name}, INR "
                    f"{confirmation['total_amount']:.0f}, delivery to {confirmation['delivery_address']}."
                    f"{eta_text}{high_value_text} Reply 'confirm' to place it; nothing has been placed."
                ),
                "trace": trace, "agent_mode": "llm_mcp",
            }
        if tool_run.get("checkout_error"):
            cart = tool_run.get("cart", {})
            message = "Your cart was updated, but checkout could not be prepared."
            if not cart.get("items"):
                message = "Your cart was updated and is now empty; no order was placed."
            return {
                "status": "cart_updated", "cart": cart, "reply": message,
                "trace": trace + [{"step": "checkout", "result": tool_run["checkout_error"]}],
                "agent_mode": "llm_mcp",
            }
        return {
            "status": "cart_updated", "cart": tool_run.get("cart", {}),
            "reply": "Your cart was updated. No order has been placed.",
            "trace": trace, "agent_mode": "llm_mcp",
        }

    result = respond(payload.text, effective)
    result.setdefault("trace", []).extend(tool_run["trace"])
    result["agent_mode"] = "llm_mcp"
    if tool_run.get("provider_error"):
        result["provider_warning"] = "LLM planning failed; the deterministic guarded agent handled this request."
    return result


def _place_pending_order_via_mcp(user: dict[str, Any]) -> dict[str, Any] | None:
    from agent.mcp_agent import MCPAgentError, call_mcp_tool

    with connection() as db:
        pending = db.execute(
            """SELECT * FROM pending_confirmations WHERE user_id=? AND used=FALSE AND expires_at>?
               ORDER BY expires_at DESC LIMIT 1""",
            (user["id"], datetime.now(timezone.utc).isoformat()),
        ).fetchone()
    if pending is None:
        return None
    try:
        order, error = call_mcp_tool(
            user, "place_order",
            {"confirmation_id": pending["confirmation_id"], "user_confirmed": True,
             "high_value_confirmed": bool(pending["high_value_approved"])},
        )
    except MCPAgentError as exc:
        raise HTTPException(503, detail=str(exc)) from exc
    if error is not None:
        with connection() as db:
            updated = db.execute(
                "SELECT high_value_approved,used FROM pending_confirmations WHERE confirmation_id=?",
                (pending["confirmation_id"],),
            ).fetchone()
        if pending["total_amount"] > 2000 and updated and updated["high_value_approved"] and not updated["used"]:
            return {
                "status": "high_value_confirmation_required", "asks_again_above_2000": True,
                "reply": "This order is over INR 2,000. Please reply 'confirm' again as a separate approval.",
                "trace": [{"step": "mcp_tool", "tool": "place_order",
                           "result": "First approval recorded; awaiting the second explicit confirmation."}],
                "agent_mode": "llm_mcp",
            }
        return {
            "status": "confirmation_error", "reply": "The order confirmation was rejected by the commerce server.",
            "trace": [{"step": "mcp_tool", "tool": "place_order", "result": "rejected"}],
            "agent_mode": "llm_mcp",
        }
    return {
        "status": "placed", "order": order,
        "reply": f"Order {order['order_id']} placed. I'll keep you updated as it is prepared and delivered.",
        "trace": [{"step": "mcp_tool", "tool": "place_order", "result": "explicit user approval verified"}],
        "agent_mode": "llm_mcp",
    }


@app.post("/api/v1/agent/chat/stream")
def agent_chat_stream(payload: ChatRequest, user: dict[str, Any] = Depends(current_user)) -> StreamingResponse:
    result = run_agent_chat(payload, user)

    def events():
        words = result["reply"].split(" ")
        for word in words:
            yield f"event: token\ndata: {json.dumps({'text': word + ' '}, ensure_ascii=False)}\n\n"
            time.sleep(0.015)
        yield f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")

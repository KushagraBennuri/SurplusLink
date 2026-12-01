"""PostgreSQL / SQLite unified data access, 4-role scrypt auth, Mysuru coordinates & Haversine distance,
veg-only dietary matching, non-perishable & perishable safety gates, UCB cold-start exploration,
deterministic 4-tier NGO tie-breaking, interactive multi-NGO batch splitting, WhatsApp dispatch links,
4-digit handover PINs, driver fleet locking, and impact logic.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import base64
import csv
import hashlib
import hmac
import html
import io
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any
from urllib.parse import quote

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "surplus.db"

# Impact constants from Byte Crew pitch deck (Slide 8, FAO 2013 assumptions)
KG_PER_MEAL = 0.4
CO2E_KG_PER_KG_FOOD = 2.5

# Priority escalation rounds before automatic Broadcast-to-All (Slides 3 & 5: "next NGO, then all")
PRIORITY_ROUNDS_BEFORE_BROADCAST = 2
DRIVER_PRIORITY_ROUNDS_BEFORE_BROADCAST = 2
DRIVER_OFFER_TIMEOUT_MINUTES = 15

# Default pickup collection time limit once an NGO claims a batch (capped at safe_until)
PICKUP_WINDOW_MINUTES = 30

# Urgency threshold: perishable batches with <= 60 minutes left bypass sequential priority rounds to Broadcast-to-All
URGENCY_BROADCAST_MINUTES = 60

# Cold-start UCB exploration fairness for newly verified NGOs (< 3 decided offers)
COLD_START_MIN_OFFERS = 3
COLD_START_EXPLORATION_BONUS = 0.10
DEFAULT_COLD_START_ALPHA = 0.12
TIE_BREAK_SCORE_TOLERANCE = 0.02

# Minimum and large-order split thresholds (meals)
MIN_SURPLUS_PORTIONS = 5
LARGE_ORDER_SPLIT_THRESHOLD = 150

# Perishability categories & storage modes
PERISHABILITY_TYPES: tuple[str, ...] = ("perishable", "non_perishable")

# FSSAI food-holding storage modes (perishable cooked/fresh)
FSSAI_STORAGE_MODES: tuple[str, ...] = (
    "Hot Held (>60°C)",
    "Chilled (<5°C)",
    "Freshly Cooked (<2 hrs)",
    "Ambient / Room Temp (>2 hrs)",
)

# Storage modes for non-perishable packaged/dry goods
NON_PERISHABLE_STORAGE_MODES: tuple[str, ...] = (
    "Sealed Dry Goods (Ambient)",
    "Packaged Grains / Staples (Sealed)",
    "Canned / Tetra-Pack (Unopened)",
)

# Standardized FSSAI / Indian culinary allergen categories
FSSAI_ALLERGENS: tuple[str, ...] = (
    "Dairy / Milk",
    "Peanuts",
    "Tree Nuts",
    "Gluten / Wheat",
    "Soy",
    "Sesame",
    "Mustard",
    "Egg",
    "Fish & Shellfish",
)

ALLERGEN_ALIASES: dict[str, str] = {
    "dairy": "Dairy / Milk",
    "milk": "Dairy / Milk",
    "dairy / milk": "Dairy / Milk",
    "dairy/milk": "Dairy / Milk",
    "ghee": "Dairy / Milk",
    "paneer": "Dairy / Milk",
    "curd": "Dairy / Milk",
    "butter": "Dairy / Milk",
    "cheese": "Dairy / Milk",
    "cream": "Dairy / Milk",
    "lactose": "Dairy / Milk",
    "peanut": "Peanuts",
    "peanuts": "Peanuts",
    "groundnut": "Peanuts",
    "groundnuts": "Peanuts",
    "tree nut": "Tree Nuts",
    "tree nuts": "Tree Nuts",
    "nuts": "Tree Nuts",
    "nut": "Tree Nuts",
    "cashew": "Tree Nuts",
    "cashews": "Tree Nuts",
    "almond": "Tree Nuts",
    "almonds": "Tree Nuts",
    "pistachio": "Tree Nuts",
    "walnut": "Tree Nuts",
    "gluten": "Gluten / Wheat",
    "wheat": "Gluten / Wheat",
    "gluten / wheat": "Gluten / Wheat",
    "gluten/wheat": "Gluten / Wheat",
    "maida": "Gluten / Wheat",
    "atta": "Gluten / Wheat",
    "rava": "Gluten / Wheat",
    "sooji": "Gluten / Wheat",
    "soy": "Soy",
    "soya": "Soy",
    "soybean": "Soy",
    "soybeans": "Soy",
    "sesame": "Sesame",
    "til": "Sesame",
    "mustard": "Mustard",
    "rai": "Mustard",
    "egg": "Egg",
    "eggs": "Egg",
    "fish": "Fish & Shellfish",
    "shellfish": "Fish & Shellfish",
    "fish & shellfish": "Fish & Shellfish",
    "fish/shellfish": "Fish & Shellfish",
    "prawn": "Fish & Shellfish",
    "prawns": "Fish & Shellfish",
    "shrimp": "Fish & Shellfish",
    "crab": "Fish & Shellfish",
    "seafood": "Fish & Shellfish",
}


def normalize_allergens(
    allergens: list[str] | tuple[str, ...] | set[str] | str | None = None,
    allergen_notes: str | None = None,
) -> tuple[str, str]:
    """Canonicalize FSSAI/Indian allergen tags and clean optional custom allergen notes."""
    raw_items: list[str] = []
    if isinstance(allergens, str):
        raw_items = [part.strip() for part in re.split(r"[,;\n]+", allergens) if part.strip()]
    elif isinstance(allergens, (list, tuple, set)):
        for item in allergens:
            text = str(item or "").strip()
            if text:
                raw_items.extend(part.strip() for part in re.split(r"[,;\n]+", text) if part.strip())

    canonical_selected: list[str] = []
    extra_notes: list[str] = []
    for token in raw_items:
        low = token.lower()
        if low in ("none", "none declared", "no allergens", "allergen-free", "allergen free", "nil", "n/a"):
            continue
        mapped = ALLERGEN_ALIASES.get(low)
        if mapped is None:
            for canon in FSSAI_ALLERGENS:
                if low == canon.lower():
                    mapped = canon
                    break
        if mapped is not None:
            if mapped not in canonical_selected:
                canonical_selected.append(mapped)
        elif token not in extra_notes:
            extra_notes.append(token)

    order_index = {name: idx for idx, name in enumerate(FSSAI_ALLERGENS)}
    canonical_selected.sort(key=lambda name: order_index.get(name, 999))

    cleaned_note = " ".join((allergen_notes or "").split()).strip()
    if extra_notes:
        extra_str = ", ".join(extra_notes)
        cleaned_note = f"{cleaned_note}; {extra_str}".strip("; ").strip() if cleaned_note else extra_str

    return ", ".join(canonical_selected), cleaned_note[:240]


def format_allergen_display(
    allergens: str | list[str] | tuple[str, ...] | None = None,
    allergen_notes: str | None = None,
    empty_label: str = "None declared",
) -> str:
    """Format canonical allergens and custom notes into a concise display string."""
    allergen_csv, clean_note = normalize_allergens(allergens, allergen_notes)
    if allergen_csv and clean_note:
        return f"{allergen_csv} (Note: {clean_note})"
    if allergen_csv:
        return allergen_csv
    if clean_note:
        return f"Note: {clean_note}"
    return empty_label


# Delivery photo upload limits (defense-in-depth validation)
MAX_DELIVERY_PHOTO_BYTES = 2 * 1024 * 1024
ALLOWED_PHOTO_MIMES: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp")

# Urban road detour factor applied to straight-line Haversine distance in Mysuru
MYSURU_ROAD_FACTOR = 1.25

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

# Real Mysuru neighborhood coordinates for dynamic Donor <-> NGO Haversine distance & OpenStreetMap
MYSURU_LOCATIONS: dict[str, tuple[float, float]] = {
    "Sayyaji Rao Road, Mysuru": (12.3072, 76.6524),
    "Devaraja Mohalla, Mysuru": (12.3112, 76.6502),
    "Gokulam 3rd Stage, Mysuru": (12.3278, 76.6258),
    "Gokulam, Mysuru": (12.3264, 76.6285),
    "Saraswathipuram, Mysuru": (12.2998, 76.6291),
    "Vijayanagar 2nd Stage, Mysuru": (12.3324, 76.6122),
    "Vijayanagar, Mysuru": (12.3310, 76.6145),
    "Nazarbad, Mysuru": (12.3046, 76.6669),
    "Kuvempunagar, Mysuru": (12.2856, 76.6248),
    "Hebbal Industrial Area, Mysuru": (12.3526, 76.6094),
    "Vinoba Road, Mysuru": (12.3161, 76.6416),
    "Jayanagar, Mysuru": (12.2879, 76.6378),
    "Bannimantap, Mysuru": (12.3316, 76.6572),
    "Yadavagiri, Mysuru": (12.3248, 76.6435),
    "Jayalakshmipuram, Mysuru": (12.3204, 76.6279),
    "Central Mysuru": (12.3052, 76.6552),
    "Mysuru — All Zones": (12.3072, 76.6420),
}

MYSURU_NEIGHBORHOOD_OPTIONS: tuple[str, ...] = (
    "Gokulam 3rd Stage, Mysuru",
    "Sayyaji Rao Road, Mysuru",
    "Devaraja Mohalla, Mysuru",
    "Saraswathipuram, Mysuru",
    "Vijayanagar 2nd Stage, Mysuru",
    "Kuvempunagar, Mysuru",
    "Nazarbad, Mysuru",
    "Vinoba Road, Mysuru",
    "Jayanagar, Mysuru",
    "Bannimantap, Mysuru",
    "Yadavagiri, Mysuru",
    "Jayalakshmipuram, Mysuru",
    "Hebbal Industrial Area, Mysuru",
)

MYSURU_ZONES: dict[str, dict[str, Any]] = {
    "Mysuru — All Zones": {
        "default_radius_km": 10.0,
        "default_area": "Gokulam 3rd Stage, Mysuru",
        "center_lat": 12.3072,
        "center_lng": 76.6420,
    },
    "Central Heritage & Devaraja": {
        "default_radius_km": 6.0,
        "default_area": "Devaraja Mohalla, Mysuru",
        "center_lat": 12.3102,
        "center_lng": 76.6510,
    },
    "Vijayanagar & Gokulam": {
        "default_radius_km": 8.0,
        "default_area": "Vijayanagar 2nd Stage, Mysuru",
        "center_lat": 12.3296,
        "center_lng": 76.6195,
    },
    "Kuvempunagar & Saraswathipuram": {
        "default_radius_km": 8.0,
        "default_area": "Kuvempunagar, Mysuru",
        "center_lat": 12.2928,
        "center_lng": 76.6270,
    },
}

# Backward-compatible alias
CITY_PRESETS = MYSURU_ZONES

VOLUNTEER_DRIVERS = [
    {
        "name": "Kiran Gowda",
        "username": "kiran_driver",
        "vehicle": "Insulated Two-Wheeler Crate",
        "capacity_meals": 45,
        "area": "Gokulam & Vijayanagar, Mysuru",
    },
    {
        "name": "Meera Nayak",
        "username": "meera_driver",
        "vehicle": "Hatchback Carrier",
        "capacity_meals": 90,
        "area": "Sayyaji Rao Rd & Devaraja, Mysuru",
    },
    {
        "name": "Arjun Urs",
        "username": "arjun_driver",
        "vehicle": "Temperature-Safe Mini Van",
        "capacity_meals": 200,
        "area": "Kuvempunagar & Jayanagar, Mysuru",
    },
    {
        "name": "Rohan Shetty",
        "username": "rohan_driver",
        "vehicle": "Compact Utility Van",
        "capacity_meals": 150,
        "area": "Nazarbad & Bannimantap, Mysuru",
    },
]


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def _read_config_secret(key: str) -> str:
    env_val = os.getenv(key, "").strip()
    if env_val:
        return env_val
    try:
        import streamlit as st  # type: ignore

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return ""


def _get_postgres_dsn(db_path: str | Path | None = None) -> str | None:
    """Return a PostgreSQL DSN when configured AND caller is not targeting an explicit custom SQLite file."""
    if db_path is not None and Path(db_path).resolve() != DEFAULT_DB_PATH.resolve():
        return None
    dsn = _read_config_secret("DATABASE_URL")
    if dsn and (dsn.startswith("postgres://") or dsn.startswith("postgresql://")):
        return dsn
    pg_host = _read_config_secret("PGHOST")
    pg_db = _read_config_secret("PGDATABASE")
    pg_user = _read_config_secret("PGUSER")
    pg_pass = _read_config_secret("PGPASSWORD")
    pg_port = _read_config_secret("PGPORT") or "5432"
    if pg_host and pg_db and pg_user:
        return f"postgresql://{quote(pg_user, safe='')}:{quote(pg_pass, safe='')}@{pg_host}:{pg_port}/{pg_db}"
    return None


def translate_sql_to_postgres(sql: str) -> str:
    """Translate parameterized SQLite DDL/DML syntax cleanly into PostgreSQL syntax."""
    pg = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    pg = re.sub(r"\bDATE\(([^)]+)\)", r"SUBSTR(\1, 1, 10)", pg)

    # Replace ? placeholders outside single-quoted string literals with %s
    out: list[str] = []
    in_single = False
    i = 0
    while i < len(pg):
        ch = pg[i]
        if ch == "'":
            in_single = not in_single
            out.append(ch)
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PostgresCursorAdapter:
    """Thin DB-API wrapper exposing SQLite-compatible fetchone/fetchall/lastrowid over psycopg."""

    def __init__(self, raw_cursor: Any, lastrowid: int | None = None) -> None:
        self._cur = raw_cursor
        self.lastrowid = lastrowid

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return list(self._cur.fetchall())


class _PostgresConnectionAdapter:
    """Context-managed PostgreSQL connection exposing SQLite-compatible execute/executescript/commit."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn
        self.is_postgres = True

    def __enter__(self) -> "_PostgresConnectionAdapter":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            try:
                self._conn.rollback()
            except Exception:
                pass
        try:
            self._conn.close()
        except Exception:
            pass

    def execute(self, sql: str, params: Any = None) -> _PostgresCursorAdapter:
        pg_sql = translate_sql_to_postgres(sql).strip()
        is_insert_returning = (
            bool(re.match(r"^INSERT\s+INTO\s+(users|ngos|listings|offers|driver_offers)\b", pg_sql, flags=re.IGNORECASE))
            and "ON CONFLICT" not in pg_sql.upper()
            and "RETURNING" not in pg_sql.upper()
        )
        if is_insert_returning:
            pg_sql = pg_sql.rstrip(";") + " RETURNING id"

        cur = self._conn.cursor()
        if params is None:
            cur.execute(pg_sql)
        else:
            cur.execute(pg_sql, tuple(params))

        last_id: int | None = None
        if is_insert_returning:
            row = cur.fetchone()
            if row is not None:
                last_id = int(row["id"] if isinstance(row, dict) else row[0])
        return _PostgresCursorAdapter(cur, lastrowid=last_id)

    def executescript(self, script: str) -> None:
        pg_script = translate_sql_to_postgres(script)
        for stmt in pg_script.split(";"):
            cleaned = stmt.strip()
            if cleaned:
                self._conn.cursor().execute(cleaned)

    def commit(self) -> None:
        self._conn.commit()


def get_database_engine_info(db_path: str | Path | None = None) -> dict[str, Any]:
    """Report active database backend ('postgresql' when configured & driver installed, else 'sqlite')."""
    dsn = _get_postgres_dsn(db_path)
    if dsn:
        try:
            import psycopg  # type: ignore  # noqa: F401

            return {
                "engine": "postgresql",
                "driver": "psycopg",
                "configured": True,
                "label": "PostgreSQL (Production)",
                "target": "Configured via DATABASE_URL / PG*",
            }
        except ImportError:
            return {
                "engine": "sqlite",
                "driver": "sqlite3",
                "configured": False,
                "label": "SQLite Local Fallback (psycopg driver not installed)",
                "target": str(_resolve_db_path(db_path).name),
            }
    return {
        "engine": "sqlite",
        "driver": "sqlite3",
        "configured": False,
        "label": "SQLite Local Fallback (Set DATABASE_URL for PostgreSQL)",
        "target": str(_resolve_db_path(db_path).name),
    }


def get_connection(db_path: str | Path | None = None) -> Any:
    """Open a PostgreSQL connection (when DATABASE_URL / PG* is configured) or SQLite fallback connection."""
    dsn = _get_postgres_dsn(db_path)
    if dsn:
        try:
            import psycopg  # type: ignore
            from psycopg.rows import dict_row  # type: ignore

            raw_conn = psycopg.connect(dsn, row_factory=dict_row)
            return _PostgresConnectionAdapter(raw_conn)
        except ImportError:
            pass

    conn = sqlite3.connect(_resolve_db_path(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def resolve_mysuru_coords(location_text: str | None) -> tuple[float, float]:
    """Resolve a Mysuru neighborhood or address string to real (latitude, longitude) coordinates."""
    if not location_text:
        return MYSURU_LOCATIONS["Central Mysuru"]

    cleaned = location_text.strip()
    if cleaned in MYSURU_LOCATIONS:
        return MYSURU_LOCATIONS[cleaned]

    lower = cleaned.lower()
    # Match longest known neighborhood name first for precision
    for loc_name in sorted(MYSURU_LOCATIONS.keys(), key=len, reverse=True):
        base_token = loc_name.split(",")[0].strip().lower()
        if base_token and base_token in lower:
            return MYSURU_LOCATIONS[loc_name]

    keyword_map = {
        "gokulam": "Gokulam 3rd Stage, Mysuru",
        "vijayanagar": "Vijayanagar 2nd Stage, Mysuru",
        "sayyaji": "Sayyaji Rao Road, Mysuru",
        "devaraja": "Devaraja Mohalla, Mysuru",
        "saraswathi": "Saraswathipuram, Mysuru",
        "nazarbad": "Nazarbad, Mysuru",
        "kuvempu": "Kuvempunagar, Mysuru",
        "hebbal": "Hebbal Industrial Area, Mysuru",
        "vinoba": "Vinoba Road, Mysuru",
        "jayanagar": "Jayanagar, Mysuru",
        "bannimantap": "Bannimantap, Mysuru",
        "yadavagiri": "Yadavagiri, Mysuru",
        "jayalakshmi": "Jayalakshmipuram, Mysuru",
    }
    for kw, canonical in keyword_map.items():
        if kw in lower:
            return MYSURU_LOCATIONS[canonical]

    return MYSURU_LOCATIONS["Central Mysuru"]


def compute_mysuru_distance_km(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    """Compute road-adjusted Haversine distance (km) between two Mysuru coordinates."""
    r_km = 6371.0
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    d_phi = math.radians(float(lat2) - float(lat1))
    d_lam = math.radians(float(lng2) - float(lng1))

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    road_km = r_km * c * MYSURU_ROAD_FACTOR
    return round(max(0.3, road_km), 1)


# =============================================================================
# 4-ROLE LOCAL AUTHENTICATION (scrypt + constant-time verification)
# =============================================================================
def hash_passcode(passcode: str, salt_hex: str | None = None) -> tuple[str, str]:
    """Hash a passcode using per-user random salt and hashlib.scrypt."""
    salt = salt_hex or secrets.token_hex(16)
    derived = hashlib.scrypt(
        passcode.encode("utf-8"),
        salt=bytes.fromhex(salt),
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return salt, derived.hex()


def verify_passcode(passcode: str, salt_hex: str, expected_hash: str) -> bool:
    """Constant-time verification of a passcode against a stored scrypt hash."""
    if not passcode or not salt_hex or not expected_hash:
        return False
    _, computed = hash_passcode(passcode, salt_hex=salt_hex)
    return hmac.compare_digest(computed, expected_hash)


def _get_admin_passcode_override() -> str | None:
    """Read optional ADMIN_PASSCODE override from environment or Streamlit secrets."""
    env_val = os.getenv("ADMIN_PASSCODE", "").strip()
    if env_val and env_val != "YOUR_ADMIN_PASSCODE":
        return env_val
    try:
        import streamlit as st  # type: ignore

        secret_val = str(st.secrets.get("ADMIN_PASSCODE", "")).strip()
        if secret_val and secret_val != "YOUR_ADMIN_PASSCODE":
            return secret_val
    except Exception:
        pass
    return None


def _slugify_username(name: str, suffix: str = "ngo") -> str:
    tokens = re.findall(r"[a-z0-9]+", name.lower())
    base = "_".join(tokens[:2]) if tokens else "mysuru"
    return f"{base}_{suffix}"


def init_db(db_path: str | Path | None = None, reset: bool = False) -> Path:
    """Create core tables (PostgreSQL or SQLite): users, ngos, listings, offers, driver_offers, sessions, and system_settings."""
    target = _resolve_db_path(db_path)
    if get_database_engine_info(db_path)["engine"] == "sqlite":
        target.parent.mkdir(parents=True, exist_ok=True)

    with get_connection(db_path) as conn:
        if reset:
            conn.executescript(
                """
                DROP TABLE IF EXISTS driver_offers;
                DROP TABLE IF EXISTS sessions;
                DROP TABLE IF EXISTS offers;
                DROP TABLE IF EXISTS listings;
                DROP TABLE IF EXISTS ngos;
                DROP TABLE IF EXISTS users;
                DROP TABLE IF EXISTS system_settings;
                """
            )

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL CHECK (role IN ('admin', 'donor', 'ngo', 'driver')),
                display_name TEXT NOT NULL,
                entity_ref TEXT,
                passcode_salt TEXT NOT NULL,
                passcode_hash TEXT NOT NULL,
                account_status TEXT NOT NULL DEFAULT 'active'
                    CHECK (account_status IN ('active', 'pending', 'rejected')),
                applicant_location TEXT,
                applicant_notes TEXT,
                vehicle_type TEXT,
                vehicle_capacity INTEGER,
                veg_only_pref INTEGER NOT NULL DEFAULT 0 CHECK (veg_only_pref IN (0, 1)),
                contact_phone TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'donor', 'ngo', 'driver')),
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ngos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                distance_km REAL NOT NULL CHECK (distance_km >= 0),
                capacity INTEGER NOT NULL CHECK (capacity > 0),
                has_vehicle INTEGER NOT NULL DEFAULT 1 CHECK (has_vehicle IN (0, 1)),
                veg_only INTEGER NOT NULL DEFAULT 0 CHECK (veg_only IN (0, 1)),
                location TEXT NOT NULL DEFAULT 'Central Mysuru',
                latitude REAL NOT NULL DEFAULT 12.3072,
                longitude REAL NOT NULL DEFAULT 76.6420,
                is_verified INTEGER NOT NULL DEFAULT 1 CHECK (is_verified IN (0, 1)),
                registration_id TEXT NOT NULL DEFAULT 'NGO-MYS-PENDING',
                documents_note TEXT NOT NULL DEFAULT 'Trust Deed, FSSAI Permit, Pickup Contact',
                verification_status TEXT NOT NULL DEFAULT 'verified'
                    CHECK (verification_status IN ('verified', 'pending', 'suspended')),
                contact_phone TEXT NOT NULL DEFAULT '',
                last_received_at TEXT
            );

            CREATE TABLE IF NOT EXISTS listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                donor_name TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT 'Central Mysuru',
                latitude REAL NOT NULL DEFAULT 12.3072,
                longitude REAL NOT NULL DEFAULT 76.6420,
                food_item TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                is_veg INTEGER NOT NULL CHECK (is_veg IN (0, 1)),
                weekday TEXT NOT NULL,
                cooked_at TEXT NOT NULL,
                safe_until TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'claimed', 'delivered', 'expired', 'refused', 'cancelled', 'zero_surplus')),
                perishability_type TEXT NOT NULL DEFAULT 'perishable'
                    CHECK (perishability_type IN ('perishable', 'non_perishable')),
                urgency_tier TEXT NOT NULL DEFAULT 'standard'
                    CHECK (urgency_tier IN ('urgent', 'standard', 'flexible')),
                ai_suggested_expiry_hours REAL,
                expiry_approved INTEGER NOT NULL DEFAULT 1 CHECK (expiry_approved IN (0, 1)),
                portion_estimate_min INTEGER,
                portion_estimate_max INTEGER,
                portion_estimate_note TEXT,
                fssai_confirmed INTEGER NOT NULL DEFAULT 1 CHECK (fssai_confirmed IN (0, 1)),
                storage_mode TEXT NOT NULL DEFAULT 'Hot Held (>60°C)',
                temperature_c REAL,
                allergens TEXT NOT NULL DEFAULT '',
                allergen_notes TEXT NOT NULL DEFAULT '',
                parent_listing_id INTEGER,
                split_label TEXT,
                urgency_broadcast INTEGER NOT NULL DEFAULT 0 CHECK (urgency_broadcast IN (0, 1)),
                assigned_driver TEXT,
                broadcast_mode INTEGER NOT NULL DEFAULT 0 CHECK (broadcast_mode IN (0, 1)),
                pickup_deadline TEXT,
                handover_pin TEXT,
                delivery_photo_b64 TEXT,
                delivery_photo_name TEXT,
                delivery_photo_mime TEXT,
                delivered_at TEXT,
                cancel_reason TEXT
            );

            CREATE TABLE IF NOT EXISTS offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
                ngo_id INTEGER NOT NULL REFERENCES ngos(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK (
                    status IN (
                        'pending',
                        'accepted',
                        'declined',
                        'ignored',
                        'expired',
                        'ngo_cancelled',
                        'no_show',
                        'donor_cancelled'
                    )
                ),
                reply_minutes REAL,
                escalated_rank INTEGER NOT NULL DEFAULT 1 CHECK (escalated_rank >= 1),
                is_broadcast INTEGER NOT NULL DEFAULT 0 CHECK (is_broadcast IN (0, 1)),
                exploration_bonus REAL NOT NULL DEFAULT 0.0,
                tie_break_reason TEXT,
                cancel_reason TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS driver_offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
                driver_username TEXT NOT NULL,
                driver_name TEXT NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN (
                        'pending',
                        'accepted',
                        'declined',
                        'ignored',
                        'driver_released',
                        'expired',
                        'cancelled'
                    )
                ),
                reply_minutes REAL,
                escalated_rank INTEGER NOT NULL DEFAULT 1 CHECK (escalated_rank >= 1),
                is_broadcast INTEGER NOT NULL DEFAULT 0 CHECK (is_broadcast IN (0, 1)),
                distance_km REAL,
                exploration_bonus REAL NOT NULL DEFAULT 0.0,
                tie_break_reason TEXT,
                cancel_reason TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);
            CREATE INDEX IF NOT EXISTS idx_users_status ON users(account_status);
            CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
            CREATE INDEX IF NOT EXISTS idx_listings_weekday_status ON listings(weekday, status);
            CREATE INDEX IF NOT EXISTS idx_offers_listing_id ON offers(listing_id);
            CREATE INDEX IF NOT EXISTS idx_offers_ngo_id ON offers(ngo_id);
            CREATE INDEX IF NOT EXISTS idx_driver_offers_listing_id ON driver_offers(listing_id);
            CREATE INDEX IF NOT EXISTS idx_driver_offers_username ON driver_offers(driver_username);
            """
        )
        now_iso = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT INTO system_settings (key, value, updated_at)
            VALUES ('cold_start_alpha', ?, ?)
            ON CONFLICT(key) DO NOTHING
            """,
            (str(DEFAULT_COLD_START_ALPHA), now_iso),
        )
        conn.commit()
    return target


def ensure_schema_current(db_path: str | Path | None = None) -> bool:
    """Return True if database exists and has the latest upgraded schema (PostgreSQL or SQLite)."""
    engine_info = get_database_engine_info(db_path)
    target = _resolve_db_path(db_path)
    if engine_info["engine"] == "sqlite" and not target.exists():
        return False
    try:
        with get_connection(db_path) as conn:
            if engine_info["engine"] == "postgresql":
                tables = {
                    r["table_name"]
                    for r in conn.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
                    ).fetchall()
                }
                if not {"users", "ngos", "listings", "offers", "system_settings"}.issubset(tables):
                    return False

                def _pg_cols(tbl: str) -> set[str]:
                    return {
                        r["column_name"]
                        for r in conn.execute(
                            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ?",
                            (tbl,),
                        ).fetchall()
                    }

                user_cols = _pg_cols("users")
                ngo_cols = _pg_cols("ngos")
                listing_cols = _pg_cols("listings")
                offer_cols = _pg_cols("offers")
            else:
                tables = {
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if not {"users", "ngos", "listings", "offers", "system_settings"}.issubset(tables):
                    return False

                user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
                ngo_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ngos)").fetchall()}
                listing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
                offer_cols = {r["name"] for r in conn.execute("PRAGMA table_info(offers)").fetchall()}

            has_mysuru = (
                conn.execute("SELECT COUNT(*) AS c FROM ngos WHERE location LIKE '%Mysuru%'").fetchone()["c"] > 0
            )
            has_users = (
                conn.execute("SELECT COUNT(*) AS c FROM users WHERE role = 'admin'").fetchone()["c"] > 0
                and conn.execute("SELECT COUNT(*) AS c FROM users WHERE role = 'driver'").fetchone()["c"] > 0
            )
            schema_ok = (
                {"account_status", "applicant_location", "vehicle_type", "vehicle_capacity", "contact_phone"}.issubset(user_cols)
                and {
                    "registration_id",
                    "documents_note",
                    "verification_status",
                    "latitude",
                    "longitude",
                    "veg_only",
                    "contact_phone",
                    "last_received_at",
                }.issubset(ngo_cols)
                and {
                    "perishability_type",
                    "urgency_tier",
                    "ai_suggested_expiry_hours",
                    "expiry_approved",
                    "portion_estimate_min",
                    "portion_estimate_max",
                    "portion_estimate_note",
                    "fssai_confirmed",
                    "storage_mode",
                    "temperature_c",
                    "parent_listing_id",
                    "split_label",
                    "urgency_broadcast",
                    "assigned_driver",
                    "broadcast_mode",
                    "pickup_deadline",
                    "cancel_reason",
                    "latitude",
                    "longitude",
                    "handover_pin",
                    "delivery_photo_b64",
                    "delivery_photo_name",
                    "delivered_at",
                }.issubset(listing_cols)
                and {"is_broadcast", "cancel_reason", "exploration_bonus", "tie_break_reason"}.issubset(offer_cols)
                and has_mysuru
                and has_users
            )
            if not schema_ok:
                return False

            # Non-destructive additive upgrade for existing databases missing allergen columns
            missing_allergen_cols = [c for c in ("allergens", "allergen_notes") if c not in listing_cols]
            if missing_allergen_cols:
                for col_name in missing_allergen_cols:
                    conn.execute(f"ALTER TABLE listings ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")
                conn.commit()

            # Non-destructive additive upgrade for existing databases missing driver_offers or sessions
            if not {"driver_offers", "sessions"}.issubset(tables):
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        token TEXT PRIMARY KEY,
                        username TEXT NOT NULL,
                        role TEXT NOT NULL CHECK (role IN ('admin', 'donor', 'ngo', 'driver')),
                        expires_at TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS driver_offers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
                        driver_username TEXT NOT NULL,
                        driver_name TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN (
                                'pending',
                                'accepted',
                                'declined',
                                'ignored',
                                'driver_released',
                                'expired',
                                'cancelled'
                            )
                        ),
                        reply_minutes REAL,
                        escalated_rank INTEGER NOT NULL DEFAULT 1 CHECK (escalated_rank >= 1),
                        is_broadcast INTEGER NOT NULL DEFAULT 0 CHECK (is_broadcast IN (0, 1)),
                        distance_km REAL,
                        exploration_bonus REAL NOT NULL DEFAULT 0.0,
                        tie_break_reason TEXT,
                        cancel_reason TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
                    CREATE INDEX IF NOT EXISTS idx_driver_offers_listing_id ON driver_offers(listing_id);
                    CREATE INDEX IF NOT EXISTS idx_driver_offers_username ON driver_offers(driver_username);
                    """
                )
                conn.commit()
            return True
    except Exception:
        return False


def get_cold_start_alpha(db_path: str | Path | None = None) -> float:
    """Fetch configurable UCB cold-start exploration coefficient (default 0.12)."""
    try:
        with get_connection(db_path) as conn:
            row = conn.execute(
                "SELECT value FROM system_settings WHERE key = 'cold_start_alpha'"
            ).fetchone()
            if row is not None:
                return max(0.0, min(0.30, float(row["value"])))
    except Exception:
        pass
    return DEFAULT_COLD_START_ALPHA


def set_cold_start_alpha(alpha: float, db_path: str | Path | None = None) -> float:
    """Persist configurable UCB cold-start exploration coefficient for newly verified NGOs."""
    clamped = round(max(0.0, min(0.30, float(alpha))), 3)
    now_iso = datetime.now().isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO system_settings (key, value, updated_at)
            VALUES ('cold_start_alpha', ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (str(clamped), now_iso),
        )
        conn.commit()
    return clamped


def compute_ucb_exploration_bonus(
    decided_offers: int,
    total_network_offers: int,
    alpha: float = DEFAULT_COLD_START_ALPHA,
) -> float:
    """Compute bounded UCB-style cold-start exploration bonus for newly verified NGOs (< 3 offers)."""
    if decided_offers >= COLD_START_MIN_OFFERS or alpha <= 0.0:
        return 0.0
    n_total = max(1, int(total_network_offers))
    raw_ucb = (float(alpha) / 2.2) * math.sqrt(math.log(n_total + 2.0) / float(decided_offers + 1))
    return round(min(0.25, raw_ucb), 4)


def compute_composite_match_score(
    acceptance_prob: float,
    avg_reply_minutes: float,
    distance_km: float,
    decided_offers: int,
    total_network_offers: int,
    daily_load_meals: int = 0,
    daily_cap_meals: int = 200,
    perishability_type: str = "perishable",
    extra_bonus: float = 0.0,
    cold_start_alpha: float = DEFAULT_COLD_START_ALPHA,
) -> dict[str, float]:
    """Shared composite reliability/speed/distance/fairness score for NGOs and Volunteer Drivers."""
    perish = "non_perishable" if str(perishability_type or "").lower() == "non_perishable" else "perishable"
    cold_start_bonus = compute_ucb_exploration_bonus(
        decided_offers=int(decided_offers),
        total_network_offers=max(1, int(total_network_offers)),
        alpha=float(cold_start_alpha),
    )
    cap = int(daily_cap_meals)
    load_ratio = (int(daily_load_meals) / float(cap)) if cap > 0 else 0.0
    load_penalty = round(max(0.0, (load_ratio - 0.60) / 0.40) * 0.12, 4) if load_ratio > 0.60 else 0.0

    if perish == "non_perishable":
        waiting_penalty = (float(avg_reply_minutes) / 15.0) * 0.10
        distance_penalty = (float(distance_km) / 10.0) * 0.06
    else:
        waiting_penalty = (float(avg_reply_minutes) / 15.0) * 0.25
        distance_penalty = (float(distance_km) / 10.0) * 0.15

    score = float(acceptance_prob) + float(extra_bonus) + cold_start_bonus - waiting_penalty - distance_penalty - load_penalty
    return {
        "score": round(score, 4),
        "cold_start_bonus": cold_start_bonus,
        "load_penalty": load_penalty,
        "waiting_penalty": round(waiting_penalty, 4),
        "distance_penalty": round(distance_penalty, 4),
    }


def _resolve_next_escalation_stage(
    decided_priority_count: int,
    priority_rounds: int,
    was_broadcast: bool = False,
) -> str:
    """Shared escalation policy: sequential priority rounds first, then broadcast-to-all remaining."""
    if was_broadcast or int(decided_priority_count) >= int(priority_rounds):
        return "broadcast"
    return "priority"


def apply_deterministic_tie_breaker(
    ranked: list[dict[str, Any]],
    threshold: float = TIE_BREAK_SCORE_TOLERANCE,
) -> list[dict[str, Any]]:
    """Deterministically break near-ties (scores within 0.02) using 4 equity tiers:

    1. Lowest rolling 24h daily load ratio (daily_load / daily_cap)
    2. Longest wait since last_received_at (never-served wins first, then oldest timestamp)
    3. Own delivery vehicle / active vehicle readiness (has_vehicle = 1 before 0)
    4. Shorter Mysuru road distance (distance_km)
    """
    if not ranked:
        return ranked

    def _entity_id(item: dict[str, Any]) -> int:
        val = item.get("ngo_id")
        if val is not None:
            return int(val)
        return int(item.get("driver_rank_id") or 0)

    # Sort initially by descending raw composite score
    ordered = sorted(ranked, key=lambda item: (-float(item["score"]), float(item["distance_km"]), _entity_id(item)))
    for item in ordered:
        item["tie_break_reason"] = None

    def _load_ratio(n: dict[str, Any]) -> float:
        cap = max(1, int(n.get("daily_cap_meals", max(120, int(n.get("capacity", 100)) * 2))))
        return round(int(n.get("daily_load_meals", 0)) / float(cap), 4)

    def _last_received_key(n: dict[str, Any]) -> tuple[int, str]:
        ts = str(n.get("last_received_at") or "").strip()
        # Never served (0, "") beats any timestamp (1, ts) and older timestamps beat newer ones
        return (0, "") if not ts else (1, ts)

    def _tie_key(n: dict[str, Any]) -> tuple[float, tuple[int, str], int, float, int]:
        return (
            _load_ratio(n),
            _last_received_key(n),
            0 if bool(n.get("has_vehicle")) else 1,
            float(n.get("distance_km", 99.0)),
            _entity_id(n),
        )

    final_list: list[dict[str, Any]] = []
    idx = 0
    n_len = len(ordered)
    while idx < n_len:
        anchor_score = float(ordered[idx]["score"])
        cluster = [ordered[idx]]
        j = idx + 1
        while j < n_len and abs(anchor_score - float(ordered[j]["score"])) <= float(threshold):
            cluster.append(ordered[j])
            j += 1

        if len(cluster) > 1:
            cluster.sort(key=_tie_key)
            winner = cluster[0]
            runner_up = cluster[1]
            w_load = _load_ratio(winner)
            r_load = _load_ratio(runner_up)
            w_ts = _last_received_key(winner)
            r_ts = _last_received_key(runner_up)
            if w_load < r_load:
                reason = f"Tie broken (within {threshold:.2f}): lower 24h load ({w_load * 100:.0f}% vs {r_load * 100:.0f}%)"
            elif w_ts < r_ts:
                reason = f"Tie broken (within {threshold:.2f}): waited longer since last dispatch"
            elif bool(winner.get("has_vehicle")) and not bool(runner_up.get("has_vehicle")):
                reason = f"Tie broken (within {threshold:.2f}): operates own pickup vehicle"
            elif float(winner.get("distance_km", 0.0)) < float(runner_up.get("distance_km", 0.0)):
                reason = (
                    f"Tie broken (within {threshold:.2f}): shorter road route "
                    f"({float(winner['distance_km']):.1f} km vs {float(runner_up['distance_km']):.1f} km)"
                )
            else:
                reason = f"Tie broken (within {threshold:.2f}): deterministic partner ID order"
            winner["tie_break_reason"] = reason
            for other in cluster[1:]:
                other["tie_break_reason"] = f"Near-tie with {winner['name']} (within {threshold:.2f})"
        final_list.extend(cluster)
        idx = j

    return final_list


def build_whatsapp_dispatch_url(
    listing_id: int,
    food_item: str,
    quantity: int,
    donor_name: str,
    donor_location: str,
    is_veg: bool = True,
    perishability_type: str = "perishable",
    allergens: list[str] | tuple[str, ...] | str | None = None,
    allergen_notes: str | None = None,
    ngo_name: str = "",
    handover_pin: str | None = None,
    pickup_deadline: str | None = None,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    recipient_phone: str = "",
    stage: str = "Priority Offer",
    phone: str | None = None,
) -> str:
    """Build a 100% free 1-tap WhatsApp click-to-chat (wa.me) dispatch URL with bilingual details, allergens & OSM coordinates."""
    effective_phone = recipient_phone or phone or ""
    digits = re.sub(r"\D", "", effective_phone)
    if len(digits) == 10:
        wa_target = f"91{digits}"
    elif len(digits) >= 11:
        wa_target = digits
    else:
        wa_target = ""

    diet_txt = "Veg" if is_veg else "Non-Veg"
    cat_txt = "Non-Perishable (Flexible Window)" if perishability_type == "non_perishable" else "Perishable Cooked Food"
    allergen_txt = format_allergen_display(allergens, allergen_notes)
    lines = [
        f"SurplusLink Mysuru | {stage} (Batch #{listing_id})",
        f"Namaskara{' ' + ngo_name if ngo_name else ''} / ನಮಸ್ಕಾರ",
        f"Food: {food_item} ({quantity} portions, {diet_txt})",
        f"Type: {cat_txt}",
        f"Allergens: {allergen_txt}",
        f"Pickup: {donor_name}, {donor_location}",
    ]
    if handover_pin:
        lines.append(f"4-Digit Handover PIN: {handover_pin}")
    if pickup_deadline:
        dl_text = str(pickup_deadline).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", dl_text):
            dl_display = dl_text[:16].replace("T", " ")
        else:
            dl_display = dl_text
        lines.append(f"Collect Before: {dl_display}")
    if donor_lat is not None and donor_lng is not None:
        lines.append(
            f"Map Pin: https://www.openstreetmap.org/?mlat={float(donor_lat):.5f}&mlon={float(donor_lng):.5f}#map=16/{float(donor_lat):.5f}/{float(donor_lng):.5f}"
        )

    encoded = quote("\n".join(lines), safe="")
    if wa_target:
        return f"https://wa.me/{wa_target}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


def create_or_update_user(
    username: str,
    role: str,
    display_name: str,
    passcode: str,
    entity_ref: str | None = None,
    account_status: str = "active",
    applicant_location: str | None = None,
    applicant_notes: str | None = None,
    vehicle_type: str | None = None,
    vehicle_capacity: int | None = None,
    veg_only_pref: bool = False,
    db_path: str | Path | None = None,
) -> int:
    """Create or update a salted scrypt-hashed user account."""
    if role not in ("admin", "donor", "ngo", "driver"):
        raise ValueError(f"Unsupported user role: {role}")
    if account_status not in ("active", "pending", "rejected"):
        raise ValueError(f"Unsupported account status: {account_status}")
    clean_user = username.strip().lower()
    if not clean_user or not re.match(r"^[a-z0-9_.-]{3,40}$", clean_user):
        raise ValueError("Username must be 3–40 characters (letters, numbers, underscore, dot, or hyphen).")
    if not passcode or len(passcode) < 4:
        raise ValueError("Passcode must be at least 4 characters.")

    salt_hex, hash_hex = hash_passcode(passcode)
    created_at = datetime.now().isoformat(timespec="seconds")

    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO users (
                username, role, display_name, entity_ref, passcode_salt, passcode_hash,
                account_status, applicant_location, applicant_notes, vehicle_type,
                vehicle_capacity, veg_only_pref, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                role = excluded.role,
                display_name = excluded.display_name,
                entity_ref = excluded.entity_ref,
                passcode_salt = excluded.passcode_salt,
                passcode_hash = excluded.passcode_hash,
                account_status = excluded.account_status,
                applicant_location = excluded.applicant_location,
                applicant_notes = excluded.applicant_notes,
                vehicle_type = excluded.vehicle_type,
                vehicle_capacity = excluded.vehicle_capacity,
                veg_only_pref = excluded.veg_only_pref
            """,
            (
                clean_user,
                role,
                display_name.strip(),
                entity_ref,
                salt_hex,
                hash_hex,
                account_status,
                applicant_location.strip() if applicant_location else None,
                applicant_notes.strip() if applicant_notes else None,
                vehicle_type.strip() if vehicle_type else None,
                int(vehicle_capacity) if vehicle_capacity is not None else None,
                1 if veg_only_pref else 0,
                created_at,
            ),
        )
        row = conn.execute("SELECT id FROM users WHERE username = ?", (clean_user,)).fetchone()
        conn.commit()
        return int(row["id"])


def authenticate_user_detailed(
    username: str,
    passcode: str,
    expected_role: str | None = None,
    db_path: str | Path | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Verify credentials and account approval status, returning (user_dict_or_none, status_code)."""
    clean_user = (username or "").strip().lower()
    if not clean_user or not passcode:
        return None, "invalid"

    with get_connection(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (clean_user,)).fetchone()

    if row is None:
        return None, "invalid"
    if expected_role and row["role"] != expected_role:
        return None, "invalid"

    if row["role"] == "admin":
        override = _get_admin_passcode_override()
        if override is not None:
            if not hmac.compare_digest(passcode, override):
                return None, "invalid"
        elif not verify_passcode(passcode, row["passcode_salt"], row["passcode_hash"]):
            return None, "invalid"
    else:
        if not verify_passcode(passcode, row["passcode_salt"], row["passcode_hash"]):
            return None, "invalid"

    acct_status = str(row["account_status"] or "active")
    if acct_status == "pending":
        return None, "pending"
    if acct_status == "rejected":
        return None, "rejected"

    return (
        {
            "id": int(row["id"]),
            "username": str(row["username"]),
            "role": str(row["role"]),
            "display_name": str(row["display_name"]),
            "entity_ref": row["entity_ref"],
            "applicant_location": row["applicant_location"],
        },
        "ok",
    )


def authenticate_user(
    username: str,
    passcode: str,
    expected_role: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Verify username and passcode using scrypt (or ADMIN_PASSCODE override for admin); blocks pending accounts."""
    user, status = authenticate_user_detailed(
        username=username,
        passcode=passcode,
        expected_role=expected_role,
        db_path=db_path,
    )
    return user if status == "ok" else None


def _ensure_sessions_table(conn: Any) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin', 'donor', 'ngo', 'driver')),
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
        """
    )


def create_auth_session(
    username: str,
    role: str,
    ttl_hours: int = 24,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> str:
    """Persist an opaque session token so browser refreshes keep the signed-in role safely."""
    current = now or datetime.now()
    created_iso = current.isoformat(timespec="seconds")
    expires_iso = (current + timedelta(hours=max(1, int(ttl_hours)))).isoformat(timespec="seconds")
    token = secrets.token_urlsafe(24)
    clean_user = (username or "").strip().lower()
    if role not in ("admin", "donor", "ngo", "driver") or not clean_user:
        raise ValueError("Valid username and role are required to create a session.")

    with get_connection(db_path) as conn:
        _ensure_sessions_table(conn)
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (created_iso,))
        conn.execute(
            """
            INSERT INTO sessions (token, username, role, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (token, clean_user, role, expires_iso, created_iso),
        )
        conn.commit()
    return token


def get_auth_session(
    token: str,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Resolve an opaque session token to an active user dict (or None if missing/expired)."""
    clean_token = (token or "").strip()
    if not clean_token:
        return None
    current_iso = (now or datetime.now()).isoformat(timespec="seconds")
    try:
        with get_connection(db_path) as conn:
            _ensure_sessions_table(conn)
            row = conn.execute(
                """
                SELECT u.id, u.username, u.role, u.display_name, u.entity_ref, u.applicant_location
                FROM sessions s
                JOIN users u ON LOWER(u.username) = LOWER(s.username)
                WHERE s.token = ?
                  AND s.role = u.role
                  AND u.account_status = 'active'
                  AND s.expires_at > ?
                LIMIT 1
                """,
                (clean_token, current_iso),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "username": str(row["username"]),
            "role": str(row["role"]),
            "display_name": str(row["display_name"]),
            "entity_ref": row["entity_ref"],
            "applicant_location": row["applicant_location"],
        }
    except Exception:
        return None


def delete_auth_session(
    token: str,
    db_path: str | Path | None = None,
) -> None:
    """Revoke a persistent browser session token on sign-out."""
    clean_token = (token or "").strip()
    if not clean_token:
        return
    try:
        with get_connection(db_path) as conn:
            _ensure_sessions_table(conn)
            conn.execute("DELETE FROM sessions WHERE token = ?", (clean_token,))
            conn.commit()
    except Exception:
        pass


def register_pending_account(
    username: str,
    role: str,
    display_name: str,
    passcode: str,
    location: str,
    notes: str = "",
    capacity: int = 120,
    has_vehicle: bool = True,
    veg_only: bool = False,
    registration_id: str = "",
    vehicle_type: str = "Hatchback Carrier",
    vehicle_capacity: int = 80,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Submit a self-service Donor, NGO, or Volunteer Driver signup into the pending Admin approval queue."""
    if role not in ("donor", "ngo", "driver"):
        raise ValueError("Self-service signup is available for Donor, NGO, or Volunteer Driver roles only.")
    clean_user = (username or "").strip().lower()
    if not clean_user or not re.match(r"^[a-z0-9_.-]{3,40}$", clean_user):
        raise ValueError("Username must be 3–40 characters (letters, numbers, underscore, dot, or hyphen).")
    if not display_name or not display_name.strip():
        raise ValueError("Organization or full name is required.")
    if not passcode or len(passcode) < 4:
        raise ValueError("Passcode must be at least 4 characters.")

    with get_connection(db_path) as conn:
        exists = conn.execute("SELECT id FROM users WHERE username = ?", (clean_user,)).fetchone()
        if exists is not None:
            raise ValueError(f"Username '@{clean_user}' is already taken. Choose another handle.")

    clean_name = display_name.strip()
    clean_loc = (location or "Central Mysuru").strip()
    entity_ref = clean_name
    ngo_id: int | None = None

    if role == "ngo":
        lat, lng = resolve_mysuru_coords(clean_loc)
        ngo_id = add_ngo(
            name=clean_name,
            distance_km=None,
            capacity=max(20, int(capacity)),
            has_vehicle=bool(has_vehicle),
            veg_only=bool(veg_only),
            location=clean_loc,
            latitude=lat,
            longitude=lng,
            is_verified=False,
            registration_id=(registration_id or "").strip() or f"NGO-MYS-{secrets.randbelow(8999) + 1000}",
            documents_note=(notes or "").strip() or "Self-registered NGO awaiting Admin compliance review",
            verification_status="pending",
            db_path=db_path,
        )
        entity_ref = str(ngo_id)

    user_id = create_or_update_user(
        username=clean_user,
        role=role,
        display_name=clean_name,
        passcode=passcode,
        entity_ref=entity_ref,
        account_status="pending",
        applicant_location=clean_loc,
        applicant_notes=(notes or "").strip() or f"Applied via Self-Service Signup ({clean_loc})",
        vehicle_type=vehicle_type if role == "driver" else None,
        vehicle_capacity=max(15, int(vehicle_capacity)) if role == "driver" else None,
        veg_only_pref=bool(veg_only),
        db_path=db_path,
    )
    return {
        "user_id": user_id,
        "username": clean_user,
        "role": role,
        "display_name": clean_name,
        "account_status": "pending",
        "ngo_id": ngo_id,
    }


def get_pending_signups(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return all self-service registrations waiting for Admin approval."""
    with get_connection(db_path) as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    u.id AS user_id,
                    u.username,
                    u.role,
                    u.display_name,
                    u.entity_ref,
                    u.account_status,
                    u.applicant_location,
                    u.applicant_notes,
                    u.vehicle_type,
                    u.vehicle_capacity,
                    u.veg_only_pref,
                    u.created_at,
                    n.registration_id AS ngo_reg_id,
                    n.capacity AS ngo_capacity,
                    n.has_vehicle AS ngo_has_vehicle,
                    n.veg_only AS ngo_veg_only
                FROM users u
                LEFT JOIN ngos n ON u.role = 'ngo' AND CAST(n.id AS TEXT) = u.entity_ref
                WHERE u.account_status = 'pending'
                ORDER BY u.id DESC
                """
            ).fetchall()
        ]
    return rows


def review_pending_signup(
    user_id: int,
    approve: bool,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Admin action: approve or reject a pending self-service Donor, NGO, or Volunteer Driver account."""
    new_status = "active" if approve else "rejected"
    with get_connection(db_path) as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if user is None:
            raise ValueError(f"Applicant user #{user_id} not found.")
        if user["role"] == "admin":
            raise ValueError("Admin accounts cannot be modified through the signup queue.")

        conn.execute(
            "UPDATE users SET account_status = ? WHERE id = ?",
            (new_status, int(user_id)),
        )
        if user["role"] == "ngo" and user["entity_ref"] and str(user["entity_ref"]).isdigit():
            ngo_status = "verified" if approve else "suspended"
            conn.execute(
                "UPDATE ngos SET is_verified = ?, verification_status = ? WHERE id = ?",
                (1 if approve else 0, ngo_status, int(user["entity_ref"])),
            )
        conn.commit()
    return {
        "user_id": int(user_id),
        "username": str(user["username"]),
        "role": str(user["role"]),
        "display_name": str(user["display_name"]),
        "account_status": new_status,
        "approved": bool(approve),
    }


def get_demo_accounts(
    role: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return non-secret active account metadata for the login screen's 1-click demo autofill."""
    query = "SELECT id, username, role, display_name, entity_ref, applicant_location FROM users WHERE account_status = 'active'"
    params: list[Any] = []
    if role:
        query += " AND role = ?"
        params.append(role)
    query += " ORDER BY id ASC"

    with get_connection(db_path) as conn:
        rows = [dict(r) for r in conn.execute(query, params).fetchall()]
        ngo_status_map = {
            str(r["id"]): str(r["verification_status"])
            for r in conn.execute("SELECT id, verification_status FROM ngos").fetchall()
        }

    for item in rows:
        if item["role"] == "ngo" and item.get("entity_ref") in ngo_status_map:
            item["verification_status"] = ngo_status_map[str(item["entity_ref"])]
    return rows


# =============================================================================
# NGO MANAGEMENT (FULL CRUD + VERIFICATION + DIETARY POLICY + MYSURU COORDS)
# =============================================================================
def add_ngo(
    name: str,
    distance_km: float | None = None,
    capacity: int = 100,
    has_vehicle: bool = True,
    location: str = "Central Mysuru",
    is_verified: bool = True,
    registration_id: str = "NGO-MYS-000",
    documents_note: str = "Trust Deed, FSSAI Handler Permit, Pickup Contact",
    verification_status: str | None = None,
    veg_only: bool = False,
    latitude: float | None = None,
    longitude: float | None = None,
    contact_phone: str = "",
    db_path: str | Path | None = None,
) -> int:
    """Insert or update an NGO profile with Mysuru coordinates, dietary policy & WhatsApp phone, returning its ID."""
    resolved_status = verification_status or ("verified" if is_verified else "pending")
    verified_flag = 1 if resolved_status == "verified" else 0
    lat, lng = (
        (float(latitude), float(longitude))
        if (latitude is not None and longitude is not None)
        else resolve_mysuru_coords(location)
    )
    center_lat, center_lng = MYSURU_LOCATIONS["Mysuru — All Zones"]
    resolved_dist = (
        float(distance_km)
        if distance_km is not None
        else compute_mysuru_distance_km(center_lat, center_lng, lat, lng)
    )

    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ngos (
                name, distance_km, capacity, has_vehicle, veg_only, location,
                latitude, longitude, is_verified, registration_id, documents_note,
                verification_status, contact_phone
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                distance_km = excluded.distance_km,
                capacity = excluded.capacity,
                has_vehicle = excluded.has_vehicle,
                veg_only = excluded.veg_only,
                location = excluded.location,
                latitude = excluded.latitude,
                longitude = excluded.longitude,
                is_verified = excluded.is_verified,
                registration_id = excluded.registration_id,
                documents_note = excluded.documents_note,
                verification_status = excluded.verification_status,
                contact_phone = excluded.contact_phone
            """,
            (
                name.strip(),
                resolved_dist,
                int(capacity),
                1 if has_vehicle else 0,
                1 if veg_only else 0,
                location.strip(),
                lat,
                lng,
                verified_flag,
                registration_id.strip(),
                documents_note.strip(),
                resolved_status,
                (contact_phone or "").strip(),
            ),
        )
        row = conn.execute("SELECT id FROM ngos WHERE name = ?", (name.strip(),)).fetchone()
        conn.commit()
        return int(row["id"])


def create_ngo_with_account(
    name: str,
    location: str,
    capacity: int,
    has_vehicle: bool = True,
    veg_only: bool = False,
    registration_id: str = "NGO-MYS-NEW",
    documents_note: str = "Verified by Admin",
    verification_status: str = "verified",
    account_passcode: str = "ngo123",
    contact_phone: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Admin helper: create a new Mysuru NGO profile and provision its NGO Portal login account."""
    if not name or not name.strip():
        raise ValueError("NGO name is required.")
    if int(capacity) <= 0:
        raise ValueError("NGO capacity must be greater than zero.")

    lat, lng = resolve_mysuru_coords(location)
    ngo_id = add_ngo(
        name=name.strip(),
        distance_km=None,
        capacity=int(capacity),
        has_vehicle=has_vehicle,
        location=location.strip(),
        is_verified=(verification_status == "verified"),
        registration_id=registration_id.strip() or f"NGO-MYS-{secrets.randbelow(8999) + 1000}",
        documents_note=documents_note.strip() or "Admin onboarded",
        verification_status=verification_status,
        veg_only=veg_only,
        latitude=lat,
        longitude=lng,
        contact_phone=contact_phone,
        db_path=db_path,
    )

    base_username = _slugify_username(name.strip(), suffix="ngo")
    username = base_username
    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT id, entity_ref FROM users WHERE username = ?", (username,)).fetchone()
        if existing is not None and str(existing["entity_ref"]) != str(ngo_id):
            username = f"{base_username}_{ngo_id}"

    create_or_update_user(
        username=username,
        role="ngo",
        display_name=name.strip(),
        passcode=account_passcode,
        entity_ref=str(ngo_id),
        db_path=db_path,
    )
    return {
        "ngo_id": ngo_id,
        "name": name.strip(),
        "username": username,
        "latitude": lat,
        "longitude": lng,
        "verification_status": verification_status,
        "contact_phone": (contact_phone or "").strip(),
    }


def update_ngo_profile(
    ngo_id: int,
    name: str | None = None,
    location: str | None = None,
    capacity: int | None = None,
    has_vehicle: bool | None = None,
    veg_only: bool | None = None,
    registration_id: str | None = None,
    documents_note: str | None = None,
    verification_status: str | None = None,
    distance_km: float | None = None,
    contact_phone: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Admin CRUD action: edit an existing Mysuru NGO's details, coordinates, phone, dietary policy, or status."""
    with get_connection(db_path) as conn:
        existing = conn.execute("SELECT * FROM ngos WHERE id = ?", (int(ngo_id),)).fetchone()
        if existing is None:
            raise ValueError(f"NGO {ngo_id} not found.")

        new_name = name.strip() if name is not None and name.strip() else str(existing["name"])
        new_loc = location.strip() if location is not None and location.strip() else str(existing["location"])
        new_cap = int(capacity) if capacity is not None else int(existing["capacity"])
        if new_cap <= 0:
            raise ValueError("Capacity must be greater than zero.")
        new_veh = (1 if has_vehicle else 0) if has_vehicle is not None else int(existing["has_vehicle"])
        new_veg_only = (1 if veg_only else 0) if veg_only is not None else int(existing["veg_only"])
        new_reg = (
            registration_id.strip()
            if registration_id is not None and registration_id.strip()
            else str(existing["registration_id"])
        )
        new_docs = (
            documents_note.strip()
            if documents_note is not None
            else str(existing["documents_note"])
        )
        new_phone = (
            contact_phone.strip()
            if contact_phone is not None
            else str(existing["contact_phone"] or "")
        )

        new_status = verification_status or str(existing["verification_status"])
        if new_status not in ("verified", "pending", "suspended"):
            raise ValueError(f"Unsupported verification status: {new_status}")
        new_verified = 1 if new_status == "verified" else 0

        if location is not None and new_loc != str(existing["location"]):
            new_lat, new_lng = resolve_mysuru_coords(new_loc)
            center_lat, center_lng = MYSURU_LOCATIONS["Mysuru — All Zones"]
            new_dist = (
                float(distance_km)
                if distance_km is not None
                else compute_mysuru_distance_km(center_lat, center_lng, new_lat, new_lng)
            )
        else:
            new_lat = float(existing["latitude"])
            new_lng = float(existing["longitude"])
            new_dist = float(distance_km) if distance_km is not None else float(existing["distance_km"])

        conn.execute(
            """
            UPDATE ngos
            SET name = ?, distance_km = ?, capacity = ?, has_vehicle = ?, veg_only = ?,
                location = ?, latitude = ?, longitude = ?, is_verified = ?,
                registration_id = ?, documents_note = ?, verification_status = ?, contact_phone = ?
            WHERE id = ?
            """,
            (
                new_name,
                new_dist,
                new_cap,
                new_veh,
                new_veg_only,
                new_loc,
                new_lat,
                new_lng,
                new_verified,
                new_reg,
                new_docs,
                new_status,
                new_phone,
                int(ngo_id),
            ),
        )
        # Keep linked NGO login account display name synchronized
        conn.execute(
            "UPDATE users SET display_name = ? WHERE role = 'ngo' AND entity_ref = ?",
            (new_name, str(int(ngo_id))),
        )
        updated = dict(conn.execute("SELECT * FROM ngos WHERE id = ?", (int(ngo_id),)).fetchone())
        conn.commit()
    return updated


def get_ngos(
    verified_only: bool = True,
    min_capacity: int = 0,
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return NGO profiles filtered by verification status, capacity, and optional distance radius."""
    query = "SELECT * FROM ngos WHERE capacity >= ?"
    params: list[Any] = [int(min_capacity)]
    if verified_only:
        query += " AND is_verified = 1"
    if max_distance_km is not None:
        query += " AND distance_km <= ?"
        params.append(float(max_distance_km))
    query += " ORDER BY distance_km ASC, id ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def set_ngo_verification_status(
    ngo_id: int,
    status: str,
    db_path: str | Path | None = None,
) -> None:
    """Admin action: set an NGO to 'verified', 'pending', or 'suspended'."""
    if status not in ("verified", "pending", "suspended"):
        raise ValueError(f"Unsupported verification status: {status}")
    is_verified = 1 if status == "verified" else 0
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE ngos SET is_verified = ?, verification_status = ? WHERE id = ?",
            (is_verified, status, int(ngo_id)),
        )
        conn.commit()


def set_ngo_verified(
    ngo_id: int,
    is_verified: bool,
    db_path: str | Path | None = None,
) -> None:
    """Admin helper: approve or suspend an NGO's verification status."""
    set_ngo_verification_status(
        ngo_id=ngo_id,
        status="verified" if is_verified else "suspended",
        db_path=db_path,
    )


# =============================================================================
# FOOD SAFETY GATE & LISTINGS
# =============================================================================
def is_listing_safe(
    cooked_at: datetime | str,
    safe_until: datetime | str,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Check whether cooked food is still within its safe-until window."""
    current = now or datetime.now()
    cooked_dt = datetime.fromisoformat(cooked_at) if isinstance(cooked_at, str) else cooked_at
    safe_dt = datetime.fromisoformat(safe_until) if isinstance(safe_until, str) else safe_until

    if safe_dt <= cooked_dt:
        return False, "Refused: safe-until time must be later than cooked time."
    if safe_dt <= current:
        return False, "Refused: food has passed its safe-until window and cannot be circulated."
    remaining_minutes = (safe_dt - current).total_seconds() / 60.0
    if remaining_minutes < 15.0:
        return False, "Refused: less than 15 minutes remaining before safe-until expiry."
    return True, f"Safe to distribute ({remaining_minutes:.0f} min remaining)."


def validate_fssai_temperature(
    storage_mode: str,
    temperature_c: float | None,
    safe_hours: float = 4.0,
    perishability_type: str = "perishable",
) -> tuple[bool, str]:
    """Validate holding temperature against FSSAI thresholds (>60C hot, <5C chilled); bypassed for non-perishable dry goods."""
    if perishability_type == "non_perishable":
        mode = (storage_mode or NON_PERISHABLE_STORAGE_MODES[0]).strip()
        if float(safe_hours) > 168.0:
            return (
                False,
                "Refused: non-perishable pickup window cannot exceed 7 days (168 hours) in live dispatch.",
            )
        return True, f"Non-perishable sealed dry storage verified ({mode}); lower urgency tier applied."

    mode = (storage_mode or "Hot Held (>60°C)").strip()
    if mode == "Ambient / Room Temp (>2 hrs)":
        return (
            False,
            "Refused (FSSAI Danger Zone): Food held at ambient room temperature (5°C–60°C) for over 2 hours cannot be redistributed.",
        )

    if temperature_c is None:
        return True, f"FSSAI storage mode '{mode}' confirmed."

    temp = float(temperature_c)
    if mode == "Hot Held (>60°C)":
        if temp < 60.0:
            return (
                False,
                f"Refused (FSSAI Hot-Hold Check): Hot-held cooked food measured {temp:.1f}°C, below the 60°C FSSAI safe threshold.",
            )
        return True, f"FSSAI Hot-Hold verified ({temp:.1f}°C >= 60°C)."

    if mode == "Chilled (<5°C)":
        if temp > 5.0 or temp < -5.0:
            return (
                False,
                f"Refused (FSSAI Cold-Chain Check): Chilled food measured {temp:.1f}°C, outside the 0°C–5°C safe cold zone.",
            )
        return True, f"FSSAI Cold-Chain verified ({temp:.1f}°C <= 5°C)."

    if mode == "Freshly Cooked (<2 hrs)":
        if 5.0 < temp < 45.0:
            return (
                False,
                f"Refused (FSSAI Temperature Check): Measured {temp:.1f}°C falls inside the lukewarm microbial danger zone (5°C–45°C).",
            )
        if float(safe_hours) > 4.0:
            return (
                False,
                "Refused (FSSAI Freshly Cooked Limit): Unheated freshly cooked food cannot exceed a 4-hour safe window.",
            )
        return True, f"Freshly cooked temperature verified ({temp:.1f}°C)."

    return True, f"Storage mode '{mode}' logged ({temp:.1f}°C)."


def create_listing(
    donor_name: str,
    location: str,
    food_item: str,
    quantity: int,
    is_veg: bool,
    weekday: str | None = None,
    cooked_at: datetime | str | None = None,
    safe_hours: float = 4.0,
    fssai_confirmed: bool = True,
    storage_mode: str = "Hot Held (>60°C)",
    temperature_c: float | None = None,
    perishability_type: str = "perishable",
    ai_suggested_expiry_hours: float | None = None,
    expiry_approved: bool = True,
    portion_estimate_min: int | None = None,
    portion_estimate_max: int | None = None,
    portion_estimate_note: str | None = None,
    allergens: list[str] | tuple[str, ...] | set[str] | str | None = None,
    allergen_notes: str | None = None,
    parent_listing_id: int | None = None,
    split_label: str | None = None,
    urgency_broadcast: bool = False,
    latitude: float | None = None,
    longitude: float | None = None,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate safety window, perishability/FSSAI temperature, expiry approval, and attestation, then create listing."""
    if quantity <= 0:
        raise ValueError("Surplus listing quantity must be greater than zero.")
    if int(quantity) < MIN_SURPLUS_PORTIONS:
        raise ValueError(
            f"Insufficient portions: entered {int(quantity)} portion(s). Minimum {MIN_SURPLUS_PORTIONS} portions required for surplus dispatch."
        )

    allergen_csv, clean_allergen_notes = normalize_allergens(allergens, allergen_notes)
    perish = "non_perishable" if perishability_type == "non_perishable" else "perishable"
    effective_storage = (
        storage_mode
        if (perish == "perishable" or storage_mode in NON_PERISHABLE_STORAGE_MODES)
        else NON_PERISHABLE_STORAGE_MODES[0]
    )

    current = now or datetime.now()
    cooked_dt = (
        datetime.fromisoformat(cooked_at)
        if isinstance(cooked_at, str)
        else (cooked_at or current)
    )
    safe_dt = cooked_dt + timedelta(hours=float(safe_hours))
    resolved_weekday = weekday or cooked_dt.strftime("%A")
    lat, lng = (
        (float(latitude), float(longitude))
        if (latitude is not None and longitude is not None)
        else resolve_mysuru_coords(location)
    )

    remaining_minutes = max(0.0, (safe_dt - current).total_seconds() / 60.0)
    safe, reason = is_listing_safe(cooked_dt, safe_dt, now=current)
    if safe and not expiry_approved:
        safe = False
        reason = "Refused: donor must review and approve the suggested safe expiry window before posting."
    if safe and not fssai_confirmed:
        safe = False
        reason = "Refused: donor must confirm FSSAI hygiene and safe-handling attestation."
    if safe:
        temp_ok, temp_msg = validate_fssai_temperature(
            effective_storage,
            None if perish == "non_perishable" else temperature_c,
            safe_hours=safe_hours,
            perishability_type=perish,
        )
        if not temp_ok:
            safe = False
            reason = temp_msg

    status = "open" if safe else "refused"
    if perish == "non_perishable":
        urgency_tier = "flexible"
        auto_urgency = False
    elif safe and remaining_minutes <= float(URGENCY_BROADCAST_MINUTES):
        urgency_tier = "urgent"
        auto_urgency = True
    else:
        urgency_tier = "standard"
        auto_urgency = bool(urgency_broadcast)

    cancel_reason_val = None if safe else reason

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO listings (
                donor_name, location, latitude, longitude, food_item, quantity, is_veg,
                weekday, cooked_at, safe_until, status, perishability_type, urgency_tier,
                ai_suggested_expiry_hours, expiry_approved, portion_estimate_min,
                portion_estimate_max, portion_estimate_note, fssai_confirmed,
                storage_mode, temperature_c, allergens, allergen_notes,
                parent_listing_id, split_label, urgency_broadcast, broadcast_mode, cancel_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                donor_name,
                location,
                lat,
                lng,
                food_item,
                int(quantity),
                1 if is_veg else 0,
                resolved_weekday,
                cooked_dt.isoformat(timespec="seconds"),
                safe_dt.isoformat(timespec="seconds"),
                status,
                perish,
                urgency_tier,
                float(ai_suggested_expiry_hours) if ai_suggested_expiry_hours is not None else float(safe_hours),
                1 if expiry_approved else 0,
                int(portion_estimate_min) if portion_estimate_min is not None else None,
                int(portion_estimate_max) if portion_estimate_max is not None else None,
                portion_estimate_note,
                1 if fssai_confirmed else 0,
                effective_storage,
                None if perish == "non_perishable" else (float(temperature_c) if temperature_c is not None else None),
                allergen_csv,
                clean_allergen_notes,
                int(parent_listing_id) if parent_listing_id is not None else None,
                split_label,
                1 if auto_urgency else 0,
                cancel_reason_val,
            ),
        )
        listing_id = int(cursor.lastrowid)
        conn.commit()

    return {
        "listing_id": listing_id,
        "accepted": safe,
        "status": status,
        "reason": reason,
        "weekday": resolved_weekday,
        "latitude": lat,
        "longitude": lng,
        "safe_until": safe_dt.isoformat(timespec="seconds"),
        "cooked_at": cooked_dt.isoformat(timespec="seconds"),
        "remaining_minutes": round(remaining_minutes, 1),
        "perishability_type": perish,
        "urgency_tier": urgency_tier,
        "urgency_broadcast": auto_urgency,
        "storage_mode": effective_storage,
        "temperature_c": None if perish == "non_perishable" else (float(temperature_c) if temperature_c is not None else None),
        "allergens": allergen_csv,
        "allergen_notes": clean_allergen_notes,
        "split_label": split_label,
    }


def plan_multi_ngo_split(
    quantity: int,
    is_veg: bool = True,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    max_distance_km: float | None = None,
    perishability_type: str = "perishable",
    force_split: bool = False,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compute a recommended multi-NGO split preview for large orders (>150 meals or exceeding top NGO capacity)."""
    single_candidates = rank_ngos_for_listing(
        quantity=int(quantity),
        max_distance_km=max_distance_km,
        is_veg=bool(is_veg),
        donor_lat=donor_lat,
        donor_lng=donor_lng,
        perishability_type=perishability_type,
        db_path=db_path,
    )
    pool = rank_ngos_for_listing(
        quantity=1,
        max_distance_km=max_distance_km,
        is_veg=bool(is_veg),
        donor_lat=donor_lat,
        donor_lng=donor_lng,
        perishability_type=perishability_type,
        db_path=db_path,
    )

    should_split = force_split or (not single_candidates) or (int(quantity) > LARGE_ORDER_SPLIT_THRESHOLD and len(pool) >= 2)
    if not should_split or len(pool) < 2:
        if len(pool) < 2:
            early_reason = "Fewer than 2 eligible verified Mysuru NGOs are available in the active radius; dispatching to the top ranked NGO."
        else:
            early_reason = f"Batch of {int(quantity)} portions fits comfortably within a single verified NGO's capacity."
        return {
            "recommended": False,
            "reason": early_reason,
            "allocations": [],
            "unallocated_meals": 0 if single_candidates else int(quantity),
            "eligible_pool": pool,
        }

    allocations: list[dict[str, Any]] = []
    remaining_qty = int(quantity)

    # When splitting an order that fits >150 meals, cap each share evenly so multiple shelters share equitably
    target_cap_per_ngo = (
        max(60, int(math.ceil(int(quantity) / float(min(3, len(pool))))))
        if (force_split or (int(quantity) > LARGE_ORDER_SPLIT_THRESHOLD and single_candidates))
        else int(quantity)
    )

    for ngo in pool:
        max_take = min(int(ngo["capacity"]), int(ngo.get("remaining_daily_cap", ngo["capacity"])))
        if max_take < 10:
            continue
        take = min(remaining_qty, max_take, target_cap_per_ngo if len(allocations) < 2 else max_take)
        if take > 0:
            allocations.append(
                {
                    "ngo_id": int(ngo["ngo_id"]),
                    "ngo_name": str(ngo["name"]),
                    "quantity": int(take),
                    "max_capacity": int(max_take),
                    "max_assignable": int(max_take),
                    "distance_km": float(ngo["distance_km"]),
                    "score": float(ngo["score"]),
                    "tie_break_reason": ngo.get("tie_break_reason"),
                }
            )
            remaining_qty -= int(take)
        if remaining_qty <= 0:
            break

    # If remaining meals still exist due to even target_cap, top up existing allocations up to their real max_take
    if remaining_qty > 0 and allocations:
        for alloc in allocations:
            headroom = alloc["max_capacity"] - alloc["quantity"]
            if headroom > 0:
                add_qty = min(remaining_qty, headroom)
                alloc["quantity"] += add_qty
                remaining_qty -= add_qty
            if remaining_qty <= 0:
                break

    split_recommended = len(allocations) >= 2
    if split_recommended:
        if not single_candidates:
            split_reason = (
                f"Batch of {int(quantity)} portions exceeds any single NGO's available capacity — "
                f"split across {len(allocations)} verified Mysuru NGOs."
            )
        elif int(quantity) > LARGE_ORDER_SPLIT_THRESHOLD:
            split_reason = (
                f"Large batch ({int(quantity)} portions > {LARGE_ORDER_SPLIT_THRESHOLD}) — "
                f"equitably split across {len(allocations)} verified Mysuru NGOs."
            )
        else:
            split_reason = (
                f"Multi-NGO split preview prepared across {len(allocations)} verified Mysuru NGOs "
                f"({int(quantity)} portions total)."
            )
        if remaining_qty > 0:
            split_reason += f" ({remaining_qty} portions exceed combined current NGO headroom.)"
    else:
        split_reason = (
            "Fewer than 2 eligible verified NGOs have sufficient remaining capacity in the active radius; "
            "dispatching as a single batch."
        )

    return {
        "recommended": split_recommended,
        "reason": split_reason,
        "allocations": allocations if split_recommended else [],
        "unallocated_meals": max(0, remaining_qty),
        "eligible_pool": pool,
    }


def create_and_dispatch_surplus(
    donor_name: str,
    location: str,
    food_item: str,
    quantity: int,
    is_veg: bool,
    safe_hours: float = 4.0,
    fssai_confirmed: bool = True,
    storage_mode: str = "Hot Held (>60°C)",
    temperature_c: float | None = None,
    perishability_type: str = "perishable",
    ai_suggested_expiry_hours: float | None = None,
    expiry_approved: bool = True,
    portion_estimate_min: int | None = None,
    portion_estimate_max: int | None = None,
    portion_estimate_note: str | None = None,
    allergens: list[str] | tuple[str, ...] | set[str] | str | None = None,
    allergen_notes: str | None = None,
    custom_splits: list[dict[str, Any]] | None = None,
    max_distance_km: float | None = None,
    auto_split: bool = True,
    cooked_at: datetime | str | None = None,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create surplus batch(es) with minimum portion validation, perishability/FSSAI safety gate, Urgency Auto-Broadcast (<60m), and Interactive/Auto Multi-NGO Splitting."""
    try:
        qty_int = int(quantity)
    except (TypeError, ValueError):
        qty_int = 0
    if qty_int < MIN_SURPLUS_PORTIONS:
        return {
            "accepted": False,
            "reason": (
                f"Insufficient portions: entered {qty_int} portion(s). "
                f"Minimum {MIN_SURPLUS_PORTIONS} portions required for surplus dispatch."
            ),
            "was_split": False,
            "urgency_broadcast": False,
            "perishability_type": "non_perishable" if perishability_type == "non_perishable" else "perishable",
            "allergens": "",
            "allergen_notes": "",
            "listing_ids": [],
            "primary_listing_id": None,
            "dispatches": [],
        }

    allergen_csv, clean_allergen_notes = normalize_allergens(allergens, allergen_notes)
    perish = "non_perishable" if perishability_type == "non_perishable" else "perishable"
    effective_storage = (
        storage_mode
        if (perish == "perishable" or storage_mode in NON_PERISHABLE_STORAGE_MODES)
        else NON_PERISHABLE_STORAGE_MODES[0]
    )

    current = now or datetime.now()
    cooked_dt = (
        datetime.fromisoformat(cooked_at)
        if isinstance(cooked_at, str)
        else (cooked_at or current)
    )
    safe_dt = cooked_dt + timedelta(hours=float(safe_hours))
    remaining_minutes = max(0.0, (safe_dt - current).total_seconds() / 60.0)
    lat, lng = resolve_mysuru_coords(location)

    # Pre-check safety, expiry approval, and FSSAI temperature before attempting any split
    safe, reason = is_listing_safe(cooked_dt, safe_dt, now=current)
    if safe and not expiry_approved:
        safe = False
        reason = "Refused: donor must approve the suggested safe expiry window before posting."
    if safe and not fssai_confirmed:
        safe = False
        reason = "Refused: donor must confirm FSSAI hygiene and safe-handling attestation."
    if safe:
        temp_ok, temp_msg = validate_fssai_temperature(
            effective_storage,
            None if perish == "non_perishable" else temperature_c,
            safe_hours=safe_hours,
            perishability_type=perish,
        )
        if not temp_ok:
            safe = False
            reason = temp_msg

    if not safe:
        refused = create_listing(
            donor_name=donor_name,
            location=location,
            food_item=food_item,
            quantity=quantity,
            is_veg=is_veg,
            cooked_at=cooked_dt,
            safe_hours=safe_hours,
            fssai_confirmed=fssai_confirmed,
            storage_mode=effective_storage,
            temperature_c=temperature_c,
            perishability_type=perish,
            ai_suggested_expiry_hours=ai_suggested_expiry_hours,
            expiry_approved=expiry_approved,
            portion_estimate_min=portion_estimate_min,
            portion_estimate_max=portion_estimate_max,
            portion_estimate_note=portion_estimate_note,
            allergens=allergen_csv,
            allergen_notes=clean_allergen_notes,
            latitude=lat,
            longitude=lng,
            now=current,
            db_path=db_path,
        )
        return {
            "accepted": False,
            "reason": refused["reason"],
            "was_split": False,
            "urgency_broadcast": False,
            "perishability_type": perish,
            "allergens": allergen_csv,
            "allergen_notes": clean_allergen_notes,
            "listing_ids": [refused["listing_id"]],
            "primary_listing_id": refused["listing_id"],
            "dispatches": [],
        }

    urgency_mode = (perish == "perishable") and (remaining_minutes <= float(URGENCY_BROADCAST_MINUTES))

    # Build allocations: either explicit interactive custom_splits OR automatic multi-NGO split when needed
    resolved_allocations: list[tuple[int, str, int]] = []
    remaining_unalloc = 0

    if custom_splits and len(custom_splits) >= 2:
        cleaned_splits = [s for s in custom_splits if int(s.get("quantity", 0)) > 0]
        if len(cleaned_splits) >= 2:
            total_custom = sum(int(s["quantity"]) for s in cleaned_splits)
            if total_custom != int(quantity):
                return {
                    "accepted": False,
                    "reason": f"Custom NGO split total ({total_custom} meals) must equal batch quantity ({quantity} meals).",
                    "was_split": False,
                    "urgency_broadcast": False,
                    "perishability_type": perish,
                    "listing_ids": [],
                    "primary_listing_id": None,
                    "dispatches": [],
                }
            with get_connection(db_path) as conn:
                for sp in cleaned_splits:
                    nid = int(sp["ngo_id"])
                    ngo_r = conn.execute("SELECT id, name, is_verified, veg_only FROM ngos WHERE id = ?", (nid,)).fetchone()
                    if ngo_r is None or not bool(ngo_r["is_verified"]):
                        return {
                            "accepted": False,
                            "reason": f"Selected split partner NGO #{nid} is not verified.",
                            "was_split": False,
                            "urgency_broadcast": False,
                            "perishability_type": perish,
                            "listing_ids": [],
                            "primary_listing_id": None,
                            "dispatches": [],
                        }
                    if (not is_veg) and bool(ngo_r["veg_only"]):
                        return {
                            "accepted": False,
                            "reason": f"{ngo_r['name']} is Veg-Only and cannot receive a Non-Veg split.",
                            "was_split": False,
                            "urgency_broadcast": False,
                            "perishability_type": perish,
                            "listing_ids": [],
                            "primary_listing_id": None,
                            "dispatches": [],
                        }
                    resolved_allocations.append((nid, str(ngo_r["name"]), int(sp["quantity"])))
    elif auto_split:
        plan = plan_multi_ngo_split(
            quantity=int(quantity),
            is_veg=bool(is_veg),
            donor_lat=lat,
            donor_lng=lng,
            max_distance_km=max_distance_km,
            perishability_type=perish,
            force_split=False,
            db_path=db_path,
        )
        if plan["recommended"]:
            for alloc in plan["allocations"]:
                resolved_allocations.append((int(alloc["ngo_id"]), str(alloc["ngo_name"]), int(alloc["quantity"])))
            remaining_unalloc = int(plan["unallocated_meals"])

    if len(resolved_allocations) < 2:
        created = create_listing(
            donor_name=donor_name,
            location=location,
            food_item=food_item,
            quantity=int(quantity),
            is_veg=bool(is_veg),
            cooked_at=cooked_dt,
            safe_hours=safe_hours,
            fssai_confirmed=fssai_confirmed,
            storage_mode=effective_storage,
            temperature_c=temperature_c,
            perishability_type=perish,
            ai_suggested_expiry_hours=ai_suggested_expiry_hours,
            expiry_approved=expiry_approved,
            portion_estimate_min=portion_estimate_min,
            portion_estimate_max=portion_estimate_max,
            portion_estimate_note=portion_estimate_note,
            allergens=allergen_csv,
            allergen_notes=clean_allergen_notes,
            urgency_broadcast=urgency_mode,
            latitude=lat,
            longitude=lng,
            now=current,
            db_path=db_path,
        )
        lid = created["listing_id"]
        if urgency_mode:
            bcast = broadcast_to_remaining_ngos(
                listing_id=lid,
                created_at=current,
                max_distance_km=max_distance_km,
                db_path=db_path,
            )
            return {
                "accepted": True,
                "reason": created["reason"],
                "was_split": False,
                "urgency_broadcast": True,
                "perishability_type": perish,
                "allergens": allergen_csv,
                "allergen_notes": clean_allergen_notes,
                "urgency_tier": created["urgency_tier"],
                "remaining_minutes": created["remaining_minutes"],
                "listing_ids": [lid],
                "primary_listing_id": lid,
                "dispatches": [
                    {
                        "listing_id": lid,
                        "quantity": int(quantity),
                        "split_label": None,
                        "broadcasted": bool(bcast.get("broadcasted")),
                        "ngo_names": bcast.get("ngo_names", []),
                        "ngo_name": ", ".join(bcast.get("ngo_names", [])),
                    }
                ],
            }

        offer = create_priority_offer(
            listing_id=lid,
            created_at=current,
            max_distance_km=max_distance_km,
            db_path=db_path,
        )
        return {
            "accepted": True,
            "reason": created["reason"],
            "was_split": False,
            "urgency_broadcast": False,
            "perishability_type": perish,
            "allergens": allergen_csv,
            "allergen_notes": clean_allergen_notes,
            "urgency_tier": created["urgency_tier"],
            "remaining_minutes": created["remaining_minutes"],
            "listing_ids": [lid],
            "primary_listing_id": lid,
            "dispatches": [
                {
                    "listing_id": lid,
                    "quantity": int(quantity),
                    "split_label": None,
                    "broadcasted": False,
                    "created": bool(offer.get("created")),
                    "ngo_id": offer.get("ngo_id"),
                    "ngo_name": offer.get("ngo_name", ""),
                    "ngo_names": [offer["ngo_name"]] if offer.get("created") else [],
                    "tie_break_reason": offer.get("tie_break_reason"),
                }
            ],
        }

    total_parts = len(resolved_allocations)
    created_ids: list[int] = []
    dispatches: list[dict[str, Any]] = []
    parent_id: int | None = None

    for idx, (target_ngo_id, target_ngo_name, part_qty) in enumerate(resolved_allocations, start=1):
        split_tag = f"Split {idx}/{total_parts}"
        part_created = create_listing(
            donor_name=donor_name,
            location=location,
            food_item=food_item,
            quantity=part_qty,
            is_veg=bool(is_veg),
            cooked_at=cooked_dt,
            safe_hours=safe_hours,
            fssai_confirmed=fssai_confirmed,
            storage_mode=effective_storage,
            temperature_c=temperature_c,
            perishability_type=perish,
            ai_suggested_expiry_hours=ai_suggested_expiry_hours,
            expiry_approved=expiry_approved,
            portion_estimate_min=portion_estimate_min,
            portion_estimate_max=portion_estimate_max,
            portion_estimate_note=portion_estimate_note,
            allergens=allergen_csv,
            allergen_notes=clean_allergen_notes,
            parent_listing_id=parent_id,
            split_label=split_tag,
            urgency_broadcast=urgency_mode,
            latitude=lat,
            longitude=lng,
            now=current,
            db_path=db_path,
        )
        part_lid = part_created["listing_id"]
        if parent_id is None:
            parent_id = part_lid
            with get_connection(db_path) as conn:
                conn.execute("UPDATE listings SET parent_listing_id = ? WHERE id = ?", (parent_id, part_lid))
                conn.commit()
        created_ids.append(part_lid)

        if urgency_mode:
            bcast = broadcast_to_remaining_ngos(
                listing_id=part_lid,
                created_at=current,
                max_distance_km=max_distance_km,
                db_path=db_path,
            )
            dispatches.append(
                {
                    "listing_id": part_lid,
                    "quantity": part_qty,
                    "split_label": split_tag,
                    "broadcasted": bool(bcast.get("broadcasted")),
                    "ngo_name": ", ".join(bcast.get("ngo_names", [])),
                    "ngo_names": bcast.get("ngo_names", []),
                }
            )
        else:
            offer = create_priority_offer(
                listing_id=part_lid,
                ngo_id=int(target_ngo_id),
                created_at=current,
                max_distance_km=max_distance_km,
                db_path=db_path,
            )
            dispatches.append(
                {
                    "listing_id": part_lid,
                    "quantity": part_qty,
                    "split_label": split_tag,
                    "broadcasted": False,
                    "created": bool(offer.get("created")),
                    "ngo_id": int(target_ngo_id),
                    "ngo_name": offer.get("ngo_name", target_ngo_name),
                    "ngo_names": [offer.get("ngo_name", target_ngo_name)],
                }
            )

    return {
        "accepted": True,
        "reason": reason,
        "was_split": True,
        "split_count": total_parts,
        "unallocated_meals": max(0, remaining_unalloc),
        "perishability_type": perish,
        "allergens": allergen_csv,
        "allergen_notes": clean_allergen_notes,
        "urgency_tier": "flexible" if perish == "non_perishable" else ("urgent" if urgency_mode else "standard"),
        "urgency_broadcast": urgency_mode,
        "remaining_minutes": round(remaining_minutes, 1),
        "listing_ids": created_ids,
        "primary_listing_id": created_ids[0],
        "dispatches": dispatches,
    }


def get_listings(
    status: str | None = None,
    include_zero_surplus: bool = False,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Fetch food listings, optionally filtered by status."""
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    elif not include_zero_surplus:
        clauses.append("status != 'zero_surplus'")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM listings {where_sql} ORDER BY cooked_at DESC, id DESC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_donations_audit_log(
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return full donation & delivery audit log joined with claiming NGO, FSSAI temp, photo proof, and reply time."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                l.id,
                l.donor_name,
                l.location,
                l.latitude,
                l.longitude,
                l.food_item,
                l.quantity,
                l.is_veg,
                l.cooked_at,
                l.safe_until,
                l.status,
                l.fssai_confirmed,
                l.storage_mode,
                l.temperature_c,
                l.allergens,
                l.allergen_notes,
                l.perishability_type,
                l.urgency_tier,
                l.ai_suggested_expiry_hours,
                l.expiry_approved,
                l.portion_estimate_min,
                l.portion_estimate_max,
                l.portion_estimate_note,
                l.parent_listing_id,
                l.split_label,
                l.urgency_broadcast,
                l.assigned_driver,
                l.broadcast_mode,
                l.pickup_deadline,
                l.handover_pin,
                l.delivery_photo_b64,
                l.delivery_photo_name,
                l.delivery_photo_mime,
                l.delivered_at,
                l.cancel_reason,
                acc.ngo_name AS claimed_by_ngo,
                acc.ngo_reg_id AS ngo_registration_id,
                acc.ngo_contact_phone AS ngo_contact_phone,
                acc.reply_minutes AS claim_reply_minutes,
                acc.is_broadcast AS claimed_via_broadcast,
                acc.tie_break_reason AS claim_tie_break_reason,
                (SELECT COUNT(*) FROM offers o2 WHERE o2.listing_id = l.id) AS total_offers,
                (
                    SELECT COUNT(*) FROM offers o3
                    WHERE o3.listing_id = l.id AND o3.status IN ('ngo_cancelled', 'no_show')
                ) AS reassignment_count
            FROM listings l
            LEFT JOIN (
                SELECT
                    o.listing_id,
                    n.name AS ngo_name,
                    n.registration_id AS ngo_reg_id,
                    n.contact_phone AS ngo_contact_phone,
                    o.reply_minutes,
                    o.is_broadcast,
                    o.tie_break_reason
                FROM offers o
                JOIN ngos n ON n.id = o.ngo_id
                WHERE o.status = 'accepted'
                  AND o.id = (
                      SELECT MAX(o_s.id)
                      FROM offers o_s
                      WHERE o_s.listing_id = o.listing_id AND o_s.status = 'accepted'
                  )
            ) acc ON acc.listing_id = l.id
            WHERE l.status != 'zero_surplus'
            ORDER BY l.cooked_at DESC, l.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_offer_history(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return joined offer, listing, and NGO records for ML training and evidence views."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                o.id AS offer_id,
                o.listing_id,
                o.ngo_id,
                n.name AS ngo_name,
                n.distance_km,
                n.latitude AS ngo_lat,
                n.longitude AS ngo_lng,
                n.capacity,
                n.has_vehicle,
                n.veg_only,
                n.is_verified,
                l.donor_name,
                l.location AS donor_location,
                l.latitude AS donor_lat,
                l.longitude AS donor_lng,
                l.food_item,
                l.quantity,
                l.is_veg,
                l.weekday,
                l.cooked_at,
                l.safe_until,
                l.status AS listing_status,
                o.status AS offer_status,
                o.reply_minutes,
                o.escalated_rank,
                o.is_broadcast,
                o.created_at
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            JOIN listings l ON l.id = o.listing_id
            ORDER BY o.created_at ASC, o.id ASC
            """
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        cooked_dt = datetime.fromisoformat(item["cooked_at"])
        item["hour_of_day"] = cooked_dt.hour
        item["accepted"] = 1 if item["offer_status"] == "accepted" else 0
        if item.get("donor_lat") is not None and item.get("ngo_lat") is not None:
            item["distance_km"] = compute_mysuru_distance_km(
                item["donor_lat"], item["donor_lng"], item["ngo_lat"], item["ngo_lng"]
            )
        qty = max(1, int(item.get("quantity") or 1))
        cap = max(1, int(item.get("capacity") or 100))
        item["quantity"] = qty
        item["capacity"] = cap
        item["capacity_utilization"] = round(min(1.5, float(qty) / float(cap)), 4)
        item["has_vehicle"] = 1 if item.get("has_vehicle") else 0
        item["is_veg"] = 1 if item.get("is_veg", True) else 0
        item["escalated_rank"] = max(1, int(item.get("escalated_rank") or 1))
        item["is_broadcast"] = 1 if item.get("is_broadcast") else 0
        results.append(item)
    return results


def get_ngo_stats(
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Compute per-NGO acceptance rate, reply speed, and rolling 24-hour daily meal load stats."""
    cutoff_24h = ((now or datetime.now()) - timedelta(hours=24)).isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                n.id AS ngo_id,
                n.name,
                n.distance_km,
                n.capacity,
                n.has_vehicle,
                n.veg_only,
                n.location,
                n.latitude,
                n.longitude,
                n.is_verified,
                n.registration_id,
                n.documents_note,
                n.verification_status,
                n.contact_phone,
                COALESCE(
                    n.last_received_at,
                    MAX(CASE WHEN o.status = 'accepted' THEN o.created_at END)
                ) AS last_received_at,
                COUNT(
                    CASE
                        WHEN o.status IN ('accepted', 'declined', 'ignored', 'expired', 'ngo_cancelled', 'no_show')
                        THEN 1
                    END
                ) AS total_decided,
                COUNT(CASE WHEN o.status = 'accepted' THEN 1 END) AS accepted_count,
                COUNT(
                    CASE
                        WHEN o.status IN ('declined', 'ignored', 'expired', 'ngo_cancelled', 'no_show')
                        THEN 1
                    END
                ) AS ignored_count,
                COUNT(CASE WHEN o.status IN ('ngo_cancelled', 'no_show') THEN 1 END) AS no_show_cancel_count,
                AVG(
                    CASE
                        WHEN o.reply_minutes IS NOT NULL AND o.status != 'donor_cancelled'
                        THEN o.reply_minutes
                    END
                ) AS avg_reply_minutes,
                COALESCE(
                    (
                        SELECT SUM(l2.quantity)
                        FROM offers o2
                        JOIN listings l2 ON l2.id = o2.listing_id
                        WHERE o2.ngo_id = n.id
                          AND o2.status = 'accepted'
                          AND l2.status IN ('claimed', 'delivered')
                          AND l2.cooked_at >= ?
                    ),
                    0
                ) AS daily_load_meals
            FROM ngos n
            LEFT JOIN offers o ON o.ngo_id = n.id
            GROUP BY n.id
            ORDER BY n.distance_km ASC, n.id ASC
            """,
            (cutoff_24h,),
        ).fetchall()

    stats: list[dict[str, Any]] = []
    for r in rows:
        row_dict = dict(r)
        decided = int(row_dict["total_decided"] or 0)
        accepted = int(row_dict["accepted_count"] or 0)
        smoothed_acceptance = (accepted + 1.0) / (decided + 2.0)
        raw_acceptance = (accepted / decided) if decided > 0 else 0.5
        avg_reply = float(row_dict["avg_reply_minutes"]) if row_dict["avg_reply_minutes"] is not None else 8.0

        daily_load = int(row_dict.get("daily_load_meals") or 0)
        daily_cap = max(120, int(row_dict["capacity"]) * 2)
        remaining_daily = max(0, daily_cap - daily_load)
        daily_load_pct = round((daily_load / float(daily_cap)) * 100.0, 1) if daily_cap > 0 else 0.0

        row_dict["raw_acceptance_rate"] = round(raw_acceptance, 4)
        row_dict["smoothed_acceptance_rate"] = round(smoothed_acceptance, 4)
        row_dict["avg_reply_minutes"] = round(avg_reply, 2)
        row_dict["daily_load_meals"] = daily_load
        row_dict["daily_cap_meals"] = daily_cap
        row_dict["remaining_daily_cap"] = remaining_daily
        row_dict["daily_load_pct"] = daily_load_pct
        stats.append(row_dict)
    return stats


def rank_ngos_for_listing(
    quantity: int,
    exclude_ngo_ids: set[int] | None = None,
    require_verified: bool = True,
    max_distance_km: float | None = None,
    is_veg: bool = True,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    enforce_daily_cap: bool = True,
    perishability_type: str = "perishable",
    cold_start_alpha: float | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Rank eligible NGOs by reliability, reply speed, Mysuru road distance, 24h load cap, UCB cold-start, and deterministic tie-breaking."""
    excluded = exclude_ngo_ids or set()
    perish = "non_perishable" if str(perishability_type or "").lower() == "non_perishable" else "perishable"
    eff_alpha = (
        float(cold_start_alpha)
        if cold_start_alpha is not None
        else get_cold_start_alpha(db_path=db_path)
    )
    stats = get_ngo_stats(db_path=db_path)
    total_network_offers = max(1, sum(int(n.get("total_decided") or 0) for n in stats))
    ranked: list[dict[str, Any]] = []

    for ngo in stats:
        if ngo["ngo_id"] in excluded:
            continue
        if require_verified and not ngo["is_verified"]:
            continue
        if int(ngo["capacity"]) < int(quantity):
            continue
        if (not is_veg) and bool(ngo.get("veg_only")):
            continue
        if enforce_daily_cap and int(ngo.get("remaining_daily_cap", ngo["capacity"])) < int(quantity):
            continue

        if (
            donor_lat is not None
            and donor_lng is not None
            and ngo.get("latitude") is not None
            and ngo.get("longitude") is not None
        ):
            dist = compute_mysuru_distance_km(donor_lat, donor_lng, ngo["latitude"], ngo["longitude"])
        else:
            dist = float(ngo["distance_km"])

        if max_distance_km is not None and dist > float(max_distance_km):
            continue

        acc = float(ngo["smoothed_acceptance_rate"])
        wait_min = float(ngo["avg_reply_minutes"])
        vehicle_bonus = 0.05 if ngo["has_vehicle"] else -0.05
        decided = int(ngo["total_decided"])
        daily_cap = int(ngo.get("daily_cap_meals", max(120, int(ngo["capacity"]) * 2)))
        daily_load = int(ngo.get("daily_load_meals", 0))
        metrics = compute_composite_match_score(
            acceptance_prob=acc,
            avg_reply_minutes=wait_min,
            distance_km=dist,
            decided_offers=decided,
            total_network_offers=total_network_offers,
            daily_load_meals=daily_load,
            daily_cap_meals=daily_cap,
            perishability_type=perish,
            extra_bonus=vehicle_bonus,
            cold_start_alpha=eff_alpha,
        )
        cold_start_bonus = metrics["cold_start_bonus"]
        load_penalty = metrics["load_penalty"]
        score = metrics["score"]

        vehicle_note = "has pickup vehicle" if ngo["has_vehicle"] else "needs volunteer driver"
        diet_note = "Veg-Only policy" if ngo.get("veg_only") else "Veg & Non-Veg"
        ucb_note = f", +{cold_start_bonus:.3f} UCB exploration" if cold_start_bonus > 0 else ""
        explanation = (
            f"{ngo['name']} ({dist:.1f} km): {acc * 100:.0f}% smoothed acceptance "
            f"({ngo['accepted_count']}/{ngo['total_decided']} offers), "
            f"avg reply {wait_min:.1f} min, 24h load {daily_load}/{daily_cap}{ucb_note}, {vehicle_note}, {diet_note}."
        )

        ranked.append(
            {
                **ngo,
                "hub_distance_km": float(ngo["distance_km"]),
                "distance_km": dist,
                "cold_start_bonus": cold_start_bonus,
                "exploration_bonus": cold_start_bonus,
                "load_penalty": load_penalty,
                "perishability_type": perish,
                "score": round(score, 4),
                "predicted_acceptance_pct": round(acc * 100.0, 1),
                "explanation": explanation,
            }
        )

    return apply_deterministic_tie_breaker(ranked)


def create_priority_offer(
    listing_id: int,
    ngo_id: int | None = None,
    created_at: datetime | str | None = None,
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Assign the best-ranked eligible NGO (or a specific NGO) to a listing as a pending offer."""
    timestamp = (
        created_at
        if isinstance(created_at, str)
        else (created_at or datetime.now()).isoformat(timespec="seconds")
    )

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")
        if listing["status"] != "open":
            raise ValueError(f"Listing {listing_id} is '{listing['status']}' and cannot receive offers.")

        asked_rows = conn.execute(
            "SELECT MAX(escalated_rank) AS max_rank FROM offers WHERE listing_id = ?",
            (listing_id,),
        ).fetchone()
        asked_ids_rows = conn.execute(
            """
            SELECT ngo_id FROM offers
            WHERE listing_id = ?
              AND status IN ('pending', 'accepted', 'declined', 'ignored', 'ngo_cancelled', 'no_show')
            """,
            (listing_id,),
        ).fetchall()
        asked_ids = {int(r["ngo_id"]) for r in asked_ids_rows}
        next_rank = int(asked_rows["max_rank"] or 0) + 1 if asked_rows else 1

    perish = str(listing["perishability_type"] or "perishable")
    exploration_bonus = 0.0
    tie_break_reason: str | None = None

    if ngo_id is None:
        candidates = rank_ngos_for_listing(
            quantity=int(listing["quantity"]),
            exclude_ngo_ids=asked_ids,
            max_distance_km=max_distance_km,
            is_veg=bool(listing["is_veg"]),
            donor_lat=listing["latitude"],
            donor_lng=listing["longitude"],
            perishability_type=perish,
            db_path=db_path,
        )
        if not candidates:
            return {
                "created": False,
                "reason": "No remaining eligible verified NGOs matching dietary policy and capacity in radius.",
            }
        chosen = candidates[0]
        target_ngo_id = int(chosen["ngo_id"])
        target_ngo_name = str(chosen["name"])
        exploration_bonus = float(chosen.get("exploration_bonus") or chosen.get("cold_start_bonus") or 0.0)
        tie_break_reason = chosen.get("tie_break_reason")
    else:
        target_ngo_id = int(ngo_id)
        with get_connection(db_path) as conn:
            ngo_row = conn.execute("SELECT name, veg_only FROM ngos WHERE id = ?", (target_ngo_id,)).fetchone()
            if ngo_row is None:
                raise ValueError(f"NGO {target_ngo_id} not found.")
            if not bool(listing["is_veg"]) and bool(ngo_row["veg_only"]):
                raise ValueError(f"{ngo_row['name']} is Vegetarian-Only and cannot accept Non-Veg batches.")
            target_ngo_name = str(ngo_row["name"])

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO offers (
                listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast,
                exploration_bonus, tie_break_reason, created_at
            )
            VALUES (?, ?, 'pending', NULL, ?, 0, ?, ?, ?)
            """,
            (listing_id, target_ngo_id, next_rank, exploration_bonus, tie_break_reason, timestamp),
        )
        offer_id = int(cursor.lastrowid)
        conn.commit()

    return {
        "created": True,
        "offer_id": offer_id,
        "listing_id": listing_id,
        "ngo_id": target_ngo_id,
        "ngo_name": target_ngo_name,
        "escalated_rank": next_rank,
        "is_broadcast": False,
        "exploration_bonus": exploration_bonus,
        "tie_break_reason": tie_break_reason,
        "status": "pending",
    }


def broadcast_to_remaining_ngos(
    listing_id: int,
    created_at: datetime | str | None = None,
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Open parallel broadcast offers to all remaining eligible NGOs ('next NGO, then all')."""
    timestamp = (
        created_at
        if isinstance(created_at, str)
        else (created_at or datetime.now()).isoformat(timespec="seconds")
    )

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")
        if listing["status"] != "open":
            return {"broadcasted": False, "reason": f"Listing is '{listing['status']}'."}

        asked_rows = conn.execute(
            "SELECT MAX(escalated_rank) AS max_rank FROM offers WHERE listing_id = ?",
            (listing_id,),
        ).fetchone()
        asked_ids = {
            int(r["ngo_id"])
            for r in conn.execute(
                """
                SELECT ngo_id FROM offers
                WHERE listing_id = ?
                  AND status IN ('pending', 'accepted', 'declined', 'ignored', 'ngo_cancelled', 'no_show')
                """,
                (listing_id,),
            ).fetchall()
        }
        next_rank = int(asked_rows["max_rank"] or 0) + 1 if asked_rows else 1

    perish = str(listing["perishability_type"] or "perishable")
    candidates = rank_ngos_for_listing(
        quantity=int(listing["quantity"]),
        exclude_ngo_ids=asked_ids,
        max_distance_km=max_distance_km,
        is_veg=bool(listing["is_veg"]),
        donor_lat=listing["latitude"],
        donor_lng=listing["longitude"],
        perishability_type=perish,
        db_path=db_path,
    )
    if not candidates:
        return {
            "broadcasted": False,
            "ngo_names": [],
            "reason": "No remaining eligible verified NGOs matching dietary policy within the active distance radius.",
        }

    created_offers: list[dict[str, Any]] = []
    with get_connection(db_path) as conn:
        for cand in candidates:
            cursor = conn.execute(
                """
                INSERT INTO offers (
                    listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast,
                    exploration_bonus, tie_break_reason, created_at
                )
                VALUES (?, ?, 'pending', NULL, ?, 1, ?, ?, ?)
                """,
                (
                    listing_id,
                    int(cand["ngo_id"]),
                    next_rank,
                    float(cand.get("exploration_bonus") or cand.get("cold_start_bonus") or 0.0),
                    cand.get("tie_break_reason"),
                    timestamp,
                ),
            )
            created_offers.append(
                {
                    "offer_id": int(cursor.lastrowid),
                    "ngo_id": int(cand["ngo_id"]),
                    "ngo_name": str(cand["name"]),
                }
            )
        conn.execute("UPDATE listings SET broadcast_mode = 1 WHERE id = ?", (listing_id,))
        conn.commit()

    return {
        "broadcasted": True,
        "listing_id": listing_id,
        "escalated_rank": next_rank,
        "offers": created_offers,
        "ngo_names": [item["ngo_name"] for item in created_offers],
    }


def respond_to_offer(
    offer_id: int,
    accepted: bool,
    reply_minutes: float = 5.0,
    outcome: str | None = None,
    now: datetime | None = None,
    pickup_window_minutes: int = PICKUP_WINDOW_MINUTES,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record an NGO accepting, declining, or ignoring a pending offer.

    When accepted, sets pickup_deadline = min(now + pickup_window_minutes, safe_until)
    and generates a fresh 4-digit Handover PIN for physical pickup verification.
    """
    current = now or datetime.now()
    with get_connection(db_path) as conn:
        offer = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        if offer is None:
            raise ValueError(f"Offer {offer_id} not found.")
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (offer["listing_id"],)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {offer['listing_id']} not found.")

        if outcome in ("accepted", "declined", "ignored"):
            new_offer_status = outcome
        else:
            new_offer_status = "accepted" if accepted else "ignored"
        is_accepted = new_offer_status == "accepted"

        conn.execute(
            "UPDATE offers SET status = ?, reply_minutes = ? WHERE id = ?",
            (new_offer_status, float(reply_minutes), offer_id),
        )

        listing_status = "open"
        pickup_deadline_iso: str | None = None
        handover_pin: str | None = None
        ngo_needs_driver = False
        if is_accepted:
            safe_dt = datetime.fromisoformat(listing["safe_until"])
            target_deadline = current + timedelta(minutes=int(pickup_window_minutes))
            effective_deadline = min(target_deadline, safe_dt)
            pickup_deadline_iso = effective_deadline.isoformat(timespec="seconds")
            handover_pin = f"{secrets.randbelow(9000) + 1000}"

            conn.execute(
                """
                UPDATE listings
                SET status = 'claimed', pickup_deadline = ?, handover_pin = ?, cancel_reason = NULL
                WHERE id = ?
                """,
                (pickup_deadline_iso, handover_pin, offer["listing_id"]),
            )
            conn.execute(
                "UPDATE offers SET status = 'expired' WHERE listing_id = ? AND id != ? AND status = 'pending'",
                (offer["listing_id"], offer_id),
            )
            conn.execute(
                "UPDATE ngos SET last_received_at = ? WHERE id = ?",
                (current.isoformat(timespec="seconds"), int(offer["ngo_id"])),
            )
            ngo_row = conn.execute(
                "SELECT has_vehicle FROM ngos WHERE id = ?",
                (int(offer["ngo_id"]),),
            ).fetchone()
            ngo_needs_driver = bool(ngo_row is not None and not bool(ngo_row["has_vehicle"]))
            listing_status = "claimed"

        conn.commit()

    driver_offer_result: dict[str, Any] | None = None
    if is_accepted and ngo_needs_driver and not str(listing["assigned_driver"] or "").strip():
        driver_offer_result = create_priority_driver_offer(
            listing_id=int(offer["listing_id"]),
            created_at=current,
            db_path=db_path,
        )

    return {
        "offer_id": offer_id,
        "listing_id": int(offer["listing_id"]),
        "ngo_id": int(offer["ngo_id"]),
        "offer_status": new_offer_status,
        "listing_status": listing_status,
        "reply_minutes": float(reply_minutes),
        "pickup_deadline": pickup_deadline_iso,
        "handover_pin": handover_pin,
        "ngo_needs_driver": ngo_needs_driver,
        "driver_offer": driver_offer_result,
    }


def handle_claimed_pickup_failure(
    listing_id: int,
    outcome: str = "ngo_cancelled",
    reason: str = "",
    now: datetime | None = None,
    max_distance_km: float | None = None,
    priority_rounds: int = PRIORITY_ROUNDS_BEFORE_BROADCAST,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Handle NGO cancellation after accepting or a missed 30-min pickup deadline (no-show).

    Penalizes the failing NGO in offer history/ML stats, invalidates the old Handover PIN,
    releases any assigned volunteer driver, re-checks safety, and immediately alerts the next NGO.
    """
    if outcome not in ("ngo_cancelled", "no_show"):
        raise ValueError(f"Unsupported claimed pickup failure outcome: {outcome}")

    current = now or datetime.now()
    resolved_reason = (reason or "").strip() or (
        "NGO failed to arrive within the 30-minute pickup collection window."
        if outcome == "no_show"
        else "NGO cancelled pickup after accepting offer."
    )

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")
        if listing["status"] != "claimed":
            return {
                "reassigned": False,
                "broadcasted": False,
                "listing_status": listing["status"],
                "reason": f"Listing #{listing_id} is '{listing['status']}', not claimed.",
            }

        accepted_offer = conn.execute(
            """
            SELECT o.*, n.name AS ngo_name
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            WHERE o.listing_id = ? AND o.status = 'accepted'
            ORDER BY o.id DESC
            LIMIT 1
            """,
            (listing_id,),
        ).fetchone()
        if accepted_offer is None:
            return {
                "reassigned": False,
                "broadcasted": False,
                "listing_status": listing["status"],
                "reason": "No accepted offer found for this claimed listing.",
            }

        prev_ngo_name = str(accepted_offer["ngo_name"])
        prev_ngo_id = int(accepted_offer["ngo_id"])
        penalty_reply = (
            max(float(accepted_offer["reply_minutes"] or 0.0), float(PICKUP_WINDOW_MINUTES))
            if outcome == "no_show"
            else max(float(accepted_offer["reply_minutes"] or 10.0), 15.0)
        )

        conn.execute(
            "UPDATE offers SET status = ?, reply_minutes = ?, cancel_reason = ? WHERE id = ?",
            (outcome, penalty_reply, resolved_reason, int(accepted_offer["id"])),
        )
        conn.execute(
            """
            UPDATE driver_offers
            SET status = 'cancelled', cancel_reason = ?
            WHERE listing_id = ? AND status IN ('pending', 'accepted')
            """,
            (resolved_reason, int(listing_id)),
        )

        safe, safety_msg = is_listing_safe(listing["cooked_at"], listing["safe_until"], now=current)
        if not safe:
            conn.execute(
                """
                UPDATE listings
                SET status = 'expired', pickup_deadline = NULL, assigned_driver = NULL,
                    handover_pin = NULL, cancel_reason = ?
                WHERE id = ?
                """,
                (f"{prev_ngo_name} ({outcome.replace('_', ' ')}): {resolved_reason} | {safety_msg}", listing_id),
            )
            conn.commit()
            return {
                "reassigned": False,
                "broadcasted": False,
                "listing_id": int(listing_id),
                "listing_status": "expired",
                "previous_ngo": prev_ngo_name,
                "previous_ngo_id": prev_ngo_id,
                "outcome": outcome,
                "reason": f"{prev_ngo_name} marked {outcome.replace('_', ' ')}. {safety_msg}",
            }

        conn.execute(
            """
            UPDATE listings
            SET status = 'open', pickup_deadline = NULL, assigned_driver = NULL, handover_pin = NULL
            WHERE id = ?
            """,
            (listing_id,),
        )
        decided_priority_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM offers WHERE listing_id = ? AND is_broadcast = 0",
                (listing_id,),
            ).fetchone()["cnt"]
        )
        was_broadcast = bool(listing["broadcast_mode"])
        conn.commit()

    if _resolve_next_escalation_stage(decided_priority_count, priority_rounds, was_broadcast=was_broadcast) == "broadcast":
        bcast = broadcast_to_remaining_ngos(
            listing_id=listing_id,
            created_at=current,
            max_distance_km=max_distance_km,
            db_path=db_path,
        )
        if bcast.get("broadcasted"):
            return {
                "reassigned": True,
                "broadcasted": True,
                "listing_id": int(listing_id),
                "listing_status": "open",
                "previous_ngo": prev_ngo_name,
                "previous_ngo_id": prev_ngo_id,
                "outcome": outcome,
                "ngo_names": bcast["ngo_names"],
                "escalated_rank": bcast["escalated_rank"],
            }
        return {
            "reassigned": False,
            "broadcasted": False,
            "listing_id": int(listing_id),
            "listing_status": "open",
            "previous_ngo": prev_ngo_name,
            "previous_ngo_id": prev_ngo_id,
            "outcome": outcome,
            "reason": bcast.get("reason", "No remaining eligible verified NGOs in radius."),
        }

    next_offer = create_priority_offer(
        listing_id=listing_id,
        created_at=current,
        max_distance_km=max_distance_km,
        db_path=db_path,
    )
    if not next_offer.get("created"):
        return {
            "reassigned": False,
            "broadcasted": False,
            "listing_id": int(listing_id),
            "listing_status": "open",
            "previous_ngo": prev_ngo_name,
            "previous_ngo_id": prev_ngo_id,
            "outcome": outcome,
            "reason": next_offer.get("reason", "No remaining eligible verified NGOs in radius."),
        }

    return {
        "reassigned": True,
        "broadcasted": False,
        "listing_id": int(listing_id),
        "listing_status": "open",
        "previous_ngo": prev_ngo_name,
        "previous_ngo_id": prev_ngo_id,
        "outcome": outcome,
        "ngo_id": next_offer["ngo_id"],
        "ngo_name": next_offer["ngo_name"],
        "escalated_rank": next_offer["escalated_rank"],
        "offer_id": next_offer["offer_id"],
    }


def enforce_pickup_deadlines(
    now: datetime | None = None,
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Automatically detect claimed batches past their 30-min pickup deadline and reassign to next NGO."""
    current = now or datetime.now()
    current_iso = current.isoformat(timespec="seconds")

    with get_connection(db_path) as conn:
        overdue = conn.execute(
            """
            SELECT id FROM listings
            WHERE status = 'claimed'
              AND pickup_deadline IS NOT NULL
              AND pickup_deadline <= ?
            ORDER BY id ASC
            """,
            (current_iso,),
        ).fetchall()

    events: list[dict[str, Any]] = []
    for row in overdue:
        res = handle_claimed_pickup_failure(
            listing_id=int(row["id"]),
            outcome="no_show",
            reason="Automatic no-show: NGO did not collect within the 30-minute pickup window.",
            now=current,
            max_distance_km=max_distance_km,
            db_path=db_path,
        )
        events.append(res)
    return events


def rescind_listing_by_donor(
    listing_id: int,
    reason: str,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Allow a donor to withdraw an open or claimed listing before pickup without penalizing NGOs."""
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ValueError("A rescind reason is required when withdrawing a posted donation.")

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")
        if listing["status"] not in ("open", "claimed"):
            raise ValueError(
                f"Listing #{listing_id} is '{listing['status']}' and can only be rescinded before delivery."
            )

        previous_status = str(listing["status"])
        active_offers = conn.execute(
            """
            SELECT o.id, n.name AS ngo_name
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            WHERE o.listing_id = ? AND o.status IN ('pending', 'accepted')
            """,
            (listing_id,),
        ).fetchall()
        notified_ngos = [str(r["ngo_name"]) for r in active_offers]

        if active_offers:
            conn.execute(
                """
                UPDATE offers
                SET status = 'donor_cancelled', cancel_reason = ?
                WHERE listing_id = ? AND status IN ('pending', 'accepted')
                """,
                (cleaned_reason, listing_id),
            )

        conn.execute(
            """
            UPDATE driver_offers
            SET status = 'cancelled', cancel_reason = ?
            WHERE listing_id = ? AND status IN ('pending', 'accepted')
            """,
            (cleaned_reason, listing_id),
        )

        conn.execute(
            """
            UPDATE listings
            SET status = 'cancelled', pickup_deadline = NULL, assigned_driver = NULL,
                handover_pin = NULL, cancel_reason = ?
            WHERE id = ?
            """,
            (cleaned_reason, listing_id),
        )
        conn.commit()

    return {
        "cancelled": True,
        "listing_id": int(listing_id),
        "previous_status": previous_status,
        "notified_ngos": notified_ngos,
        "reason": cleaned_reason,
    }


def escalate_offer(
    listing_id: int,
    timeout_minutes: float = 15.0,
    now: datetime | None = None,
    max_distance_km: float | None = None,
    priority_rounds: int = PRIORITY_ROUNDS_BEFORE_BROADCAST,
    mark_outcome: str = "ignored",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Escalate an unanswered/declined offer: Priority #1 -> Priority #2 -> Broadcast to all remaining eligible NGOs."""
    current = now or datetime.now()
    resolved_outcome = mark_outcome if mark_outcome in ("ignored", "declined") else "ignored"

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")

        safe, reason = is_listing_safe(listing["cooked_at"], listing["safe_until"], now=current)
        if not safe:
            conn.execute("UPDATE listings SET status = 'expired', handover_pin = NULL WHERE id = ?", (listing_id,))
            conn.execute(
                "UPDATE offers SET status = 'expired' WHERE listing_id = ? AND status = 'pending'",
                (listing_id,),
            )
            conn.execute(
                "UPDATE driver_offers SET status = 'expired' WHERE listing_id = ? AND status = 'pending'",
                (listing_id,),
            )
            conn.commit()
            return {"escalated": False, "broadcasted": False, "listing_status": "expired", "reason": reason}

        pending = conn.execute(
            "SELECT * FROM offers WHERE listing_id = ? AND status = 'pending' AND is_broadcast = 0 ORDER BY id DESC LIMIT 1",
            (listing_id,),
        ).fetchone()
        if pending is not None:
            conn.execute(
                "UPDATE offers SET status = ?, reply_minutes = ? WHERE id = ?",
                (resolved_outcome, float(timeout_minutes), pending["id"]),
            )
            conn.commit()

        decided_priority_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM offers WHERE listing_id = ? AND is_broadcast = 0",
                (listing_id,),
            ).fetchone()["cnt"]
        )

    if _resolve_next_escalation_stage(decided_priority_count, priority_rounds) == "broadcast":
        bcast = broadcast_to_remaining_ngos(
            listing_id=listing_id,
            created_at=current,
            max_distance_km=max_distance_km,
            db_path=db_path,
        )
        if bcast.get("broadcasted"):
            return {
                "escalated": True,
                "broadcasted": True,
                "listing_id": listing_id,
                "escalated_rank": bcast["escalated_rank"],
                "ngo_names": bcast["ngo_names"],
                "offers": bcast["offers"],
            }
        return {
            "escalated": False,
            "broadcasted": False,
            "listing_status": "open",
            "reason": bcast.get("reason", "No further NGOs available."),
        }

    next_offer = create_priority_offer(
        listing_id=listing_id,
        created_at=current,
        max_distance_km=max_distance_km,
        db_path=db_path,
    )
    if not next_offer.get("created"):
        return {
            "escalated": False,
            "broadcasted": False,
            "listing_status": "open",
            "reason": next_offer.get("reason", "No further NGOs available."),
        }
    return {"escalated": True, "broadcasted": False, **next_offer}


def validate_delivery_photo(
    photo_bytes: bytes | None,
    photo_name: str | None = None,
    photo_mime: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Validate optional doorstep delivery photo (MIME, magic header, <= 2 MB) and return base64 tuple."""
    if not photo_bytes:
        return None, None, None
    if len(photo_bytes) > MAX_DELIVERY_PHOTO_BYTES:
        raise ValueError("Delivery proof photo exceeds the 2 MB size limit.")

    detected_mime: str | None = None
    if photo_bytes.startswith(b"\xff\xd8\xff"):
        detected_mime = "image/jpeg"
    elif photo_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_mime = "image/png"
    elif len(photo_bytes) >= 12 and photo_bytes[:4] == b"RIFF" and photo_bytes[8:12] == b"WEBP":
        detected_mime = "image/webp"

    if detected_mime is None or (photo_mime and photo_mime.lower() not in ALLOWED_PHOTO_MIMES):
        raise ValueError("Delivery photo must be a valid JPEG, PNG, or WebP image.")

    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", (photo_name or "delivery_proof.jpg").strip())[:80] or "delivery_proof.jpg"
    encoded = base64.b64encode(photo_bytes).decode("ascii")
    return encoded, safe_name, detected_mime


def mark_delivered(
    listing_id: int,
    assigned_driver: str | None = None,
    handover_pin: str | None = None,
    require_pin: bool = False,
    delivery_photo_bytes: bytes | None = None,
    delivery_photo_name: str | None = None,
    delivery_photo_mime: str | None = None,
    delivered_at: datetime | str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Mark a claimed listing as delivered after PIN verification and optional doorstep photo proof validation."""
    photo_b64, safe_photo_name, safe_photo_mime = validate_delivery_photo(
        delivery_photo_bytes,
        photo_name=delivery_photo_name,
        photo_mime=delivery_photo_mime,
    )
    delivered_iso = (
        delivered_at
        if isinstance(delivered_at, str)
        else (delivered_at or datetime.now()).isoformat(timespec="seconds")
    )

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {listing_id} not found.")

        expected_pin = listing["handover_pin"]
        if (require_pin or handover_pin is not None) and expected_pin:
            entered = str(handover_pin or "").strip()
            if not entered or not hmac.compare_digest(entered, str(expected_pin)):
                raise ValueError(
                    "Invalid 4-digit Pickup Handover PIN. Verify the batch PIN with the arriving NGO or volunteer driver."
                )

        if assigned_driver is not None:
            conn.execute(
                """
                UPDATE listings
                SET status = 'delivered', assigned_driver = ?, handover_pin = NULL,
                    delivery_photo_b64 = COALESCE(?, delivery_photo_b64),
                    delivery_photo_name = COALESCE(?, delivery_photo_name),
                    delivery_photo_mime = COALESCE(?, delivery_photo_mime),
                    delivered_at = ?
                WHERE id = ?
                """,
                (assigned_driver, photo_b64, safe_photo_name, safe_photo_mime, delivered_iso, int(listing_id)),
            )
        else:
            conn.execute(
                """
                UPDATE listings
                SET status = 'delivered', handover_pin = NULL,
                    delivery_photo_b64 = COALESCE(?, delivery_photo_b64),
                    delivery_photo_name = COALESCE(?, delivery_photo_name),
                    delivery_photo_mime = COALESCE(?, delivery_photo_mime),
                    delivered_at = ?
                WHERE id = ?
                """,
                (photo_b64, safe_photo_name, safe_photo_mime, delivered_iso, int(listing_id)),
            )
        conn.execute(
            """
            UPDATE ngos
            SET last_received_at = ?
            WHERE id IN (SELECT ngo_id FROM offers WHERE listing_id = ? AND status = 'accepted')
            """,
            (delivered_iso, int(listing_id)),
        )
        conn.commit()


def expire_stale_listings(
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> int:
    """Expire any open listings past safe_until and close their pending offers."""
    current_iso = (now or datetime.now()).isoformat(timespec="seconds")
    with get_connection(db_path) as conn:
        stale_rows = conn.execute(
            "SELECT id FROM listings WHERE status = 'open' AND safe_until <= ?",
            (current_iso,),
        ).fetchall()
        stale_ids = [int(r["id"]) for r in stale_rows]
        if not stale_ids:
            return 0

        placeholders = ",".join("?" for _ in stale_ids)
        conn.execute(
            f"UPDATE listings SET status = 'expired', handover_pin = NULL WHERE id IN ({placeholders})",
            stale_ids,
        )
        conn.execute(
            f"UPDATE offers SET status = 'expired' WHERE status = 'pending' AND listing_id IN ({placeholders})",
            stale_ids,
        )
        conn.execute(
            f"UPDATE driver_offers SET status = 'expired' WHERE status IN ('pending', 'accepted') AND listing_id IN ({placeholders})",
            stale_ids,
        )
        conn.commit()
    return len(stale_ids)


# =============================================================================
# VOLUNTEER DRIVER CAPACITY & BUSY-STATUS TRACKING
# =============================================================================
def get_volunteer_driver_statuses(
    quantity: int | None = None,
    exclude_listing_id: int | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return Mysuru volunteer fleet (seeded + approved self-signups) with live Busy/Available status & capacity."""
    fleet: list[dict[str, Any]] = [dict(d) for d in VOLUNTEER_DRIVERS]
    known_names = {d["name"].lower() for d in fleet}

    with get_connection(db_path) as conn:
        extra_drivers = conn.execute(
            """
            SELECT username, display_name, applicant_location, vehicle_type, vehicle_capacity
            FROM users
            WHERE role = 'driver' AND account_status = 'active'
            ORDER BY id ASC
            """
        ).fetchall()
        for row in extra_drivers:
            dname = str(row["display_name"]).strip()
            if dname.lower() not in known_names:
                known_names.add(dname.lower())
                fleet.append(
                    {
                        "name": dname,
                        "username": str(row["username"]),
                        "vehicle": str(row["vehicle_type"] or "Volunteer Carrier"),
                        "capacity_meals": int(row["vehicle_capacity"] or 75),
                        "area": str(row["applicant_location"] or "Central Mysuru"),
                    }
                )

        active_claimed = conn.execute(
            """
            SELECT id, donor_name, food_item, quantity, assigned_driver
            FROM listings
            WHERE status = 'claimed' AND assigned_driver IS NOT NULL AND assigned_driver != ''
            """
        ).fetchall()

    results: list[dict[str, Any]] = []
    for drv in fleet:
        busy_listing_id: int | None = None
        busy_summary = ""
        for row in active_claimed:
            if exclude_listing_id is not None and int(row["id"]) == int(exclude_listing_id):
                continue
            if drv["name"].lower() in str(row["assigned_driver"]).lower():
                busy_listing_id = int(row["id"])
                busy_summary = f"Batch #{row['id']} ({row['food_item']})"
                break

        is_busy = busy_listing_id is not None
        capacity_ok = True if quantity is None else int(drv["capacity_meals"]) >= int(quantity)
        if is_busy:
            status_label = f"On Active Pickup (#{busy_listing_id})"
        elif not capacity_ok:
            status_label = f"Over Capacity (Max {drv['capacity_meals']} meals)"
        else:
            status_label = "Available"

        results.append(
            {
                **drv,
                "is_busy": is_busy,
                "active_listing_id": busy_listing_id,
                "busy_summary": busy_summary,
                "capacity_ok": capacity_ok,
                "eligible": (not is_busy) and capacity_ok,
                "status_label": status_label,
                "option_label": f"{drv['name']} — {drv['vehicle']} (Cap {drv['capacity_meals']} · {drv['area']})",
            }
        )
    return results


def assign_pickup_driver(
    listing_id: int,
    driver_name: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Assign a volunteer driver to a claimed listing after enforcing vehicle capacity and non-busy lock."""
    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed":
            raise ValueError(f"Listing #{listing_id} is '{listing['status']}' and cannot be assigned to a driver.")

    statuses = get_volunteer_driver_statuses(
        quantity=int(listing["quantity"]),
        exclude_listing_id=int(listing_id),
        db_path=db_path,
    )
    driver = next((d for d in statuses if d["name"].lower() == driver_name.strip().lower()), None)
    if driver is None:
        raise ValueError(f"Volunteer driver '{driver_name}' not found in Mysuru fleet.")
    if driver["is_busy"]:
        raise ValueError(
            f"{driver['name']} is already on an active pickup (Batch #{driver['active_listing_id']}). Complete or release it first."
        )
    if not driver["capacity_ok"]:
        raise ValueError(
            f"{driver['name']}'s {driver['vehicle']} holds max {driver['capacity_meals']} meals, "
            f"which is smaller than this {listing['quantity']}-meal batch."
        )

    assigned_label = f"{driver['name']} — {driver['vehicle']} ({driver['area']})"
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE listings SET assigned_driver = ? WHERE id = ?",
            (assigned_label, int(listing_id)),
        )
        conn.commit()

    return {
        "assigned": True,
        "listing_id": int(listing_id),
        "driver_name": driver["name"],
        "assigned_driver": assigned_label,
    }


def opt_in_open_pickup_driver(
    listing_id: int,
    driver_name: str,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Attach a volunteer driver who opts into an open claimed pickup and keep driver_offers history consistent."""
    current = now or datetime.now()
    assign_res = assign_pickup_driver(
        listing_id=int(listing_id),
        driver_name=driver_name,
        db_path=db_path,
    )
    statuses = get_volunteer_driver_statuses(db_path=db_path)
    drv = next((d for d in statuses if d["name"].lower() == assign_res["driver_name"].lower()), None)
    drv_username = str(drv["username"]) if drv else assign_res["driver_name"].lower().replace(" ", "_")

    with get_connection(db_path) as conn:
        existing = conn.execute(
            """
            SELECT id, created_at FROM driver_offers
            WHERE listing_id = ? AND LOWER(driver_username) = ? AND status = 'pending'
            ORDER BY id DESC LIMIT 1
            """,
            (int(listing_id), drv_username.lower()),
        ).fetchone()

        if existing is not None:
            try:
                elapsed = max(
                    0.5,
                    min(15.0, (current - datetime.fromisoformat(existing["created_at"])).total_seconds() / 60.0),
                )
            except Exception:
                elapsed = 2.0
            conn.execute(
                "UPDATE driver_offers SET status = 'accepted', reply_minutes = ? WHERE id = ?",
                (round(elapsed, 1), int(existing["id"])),
            )
            conn.execute(
                "UPDATE driver_offers SET status = 'expired' WHERE listing_id = ? AND id != ? AND status = 'pending'",
                (int(listing_id), int(existing["id"])),
            )
        else:
            listing = conn.execute("SELECT latitude, longitude FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
            rank_row = conn.execute(
                "SELECT MAX(escalated_rank) AS max_rank FROM driver_offers WHERE listing_id = ?",
                (int(listing_id),),
            ).fetchone()
            next_rank = int(rank_row["max_rank"] or 0) + 1 if rank_row else 1
            dist_km = 0.0
            if listing is not None and listing["latitude"] is not None and listing["longitude"] is not None and drv:
                drv_lat, drv_lng = resolve_mysuru_coords(drv["area"])
                dist_km = compute_mysuru_distance_km(listing["latitude"], listing["longitude"], drv_lat, drv_lng)
            conn.execute(
                "UPDATE driver_offers SET status = 'expired' WHERE listing_id = ? AND status = 'pending'",
                (int(listing_id),),
            )
            conn.execute(
                """
                INSERT INTO driver_offers (
                    listing_id, driver_username, driver_name, status, reply_minutes,
                    escalated_rank, is_broadcast, distance_km, exploration_bonus, tie_break_reason, created_at
                )
                VALUES (?, ?, ?, 'accepted', 2.0, ?, 1, ?, 0.0, NULL, ?)
                """,
                (
                    int(listing_id),
                    drv_username,
                    assign_res["driver_name"],
                    next_rank,
                    float(dist_km),
                    current.isoformat(timespec="seconds"),
                ),
            )
        conn.commit()
    return assign_res


def release_pickup_driver(
    listing_id: int,
    driver_name: str,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Release a volunteer driver from a claimed pickup, log driver_released, and re-offer if NGO lacks vehicle."""
    current = now or datetime.now()
    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed":
            raise ValueError(f"Listing #{listing_id} is no longer active.")
        if not listing["assigned_driver"] or driver_name.lower() not in str(listing["assigned_driver"]).lower():
            raise ValueError(f"{driver_name} is not currently assigned to Batch #{listing_id}.")
        conn.execute("UPDATE listings SET assigned_driver = NULL WHERE id = ?", (int(listing_id),))
        conn.execute(
            """
            UPDATE driver_offers
            SET status = 'driver_released', cancel_reason = 'Driver released claimed pickup'
            WHERE listing_id = ? AND status = 'accepted' AND LOWER(driver_name) = ?
            """,
            (int(listing_id), driver_name.strip().lower()),
        )
        acc_ngo = conn.execute(
            """
            SELECT n.has_vehicle
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            WHERE o.listing_id = ? AND o.status = 'accepted'
            ORDER BY o.id DESC
            LIMIT 1
            """,
            (int(listing_id),),
        ).fetchone()
        ngo_needs_driver = bool(acc_ngo is not None and not bool(acc_ngo["has_vehicle"]))
        has_prior_driver_offer = (
            conn.execute(
                "SELECT COUNT(*) AS c FROM driver_offers WHERE listing_id = ?",
                (int(listing_id),),
            ).fetchone()["c"]
            > 0
        )
        conn.commit()

    next_driver_offer: dict[str, Any] | None = None
    if ngo_needs_driver and has_prior_driver_offer:
        next_driver_offer = create_priority_driver_offer(
            listing_id=int(listing_id),
            created_at=current,
            db_path=db_path,
        )

    return {
        "released": True,
        "listing_id": int(listing_id),
        "driver_name": driver_name,
        "next_driver_offer": next_driver_offer,
    }


# =============================================================================
# OPT-IN VOLUNTEER DRIVER OFFERS, COMPOSITE RANKING & 15-MIN ESCALATION
# =============================================================================
def get_driver_offer_history(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return joined driver_offers + listings records for ML acceptance training and evidence views."""
    statuses = get_volunteer_driver_statuses(db_path=db_path)
    cap_by_user = {d["username"].lower(): int(d["capacity_meals"]) for d in statuses}
    area_by_user = {d["username"].lower(): str(d["area"]) for d in statuses}

    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id AS driver_offer_id,
                d.listing_id,
                d.driver_username,
                d.driver_name,
                d.status AS offer_status,
                d.reply_minutes,
                d.escalated_rank,
                d.is_broadcast,
                d.distance_km,
                d.created_at,
                l.donor_name,
                l.location AS donor_location,
                l.latitude AS donor_lat,
                l.longitude AS donor_lng,
                l.food_item,
                l.quantity,
                l.is_veg,
                l.weekday,
                l.cooked_at,
                l.safe_until,
                l.status AS listing_status
            FROM driver_offers d
            JOIN listings l ON l.id = d.listing_id
            ORDER BY d.created_at ASC, d.id ASC
            """
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        cooked_dt = datetime.fromisoformat(item["cooked_at"])
        uname = str(item["driver_username"] or "").lower()
        drv_lat, drv_lng = resolve_mysuru_coords(area_by_user.get(uname, "Central Mysuru"))
        if item.get("distance_km") is None and item.get("donor_lat") is not None and item.get("donor_lng") is not None:
            item["distance_km"] = compute_mysuru_distance_km(
                item["donor_lat"], item["donor_lng"], drv_lat, drv_lng
            )
        qty = max(1, int(item.get("quantity") or 1))
        cap_meals = max(1, int(cap_by_user.get(uname, 80)))
        item["hour_of_day"] = cooked_dt.hour
        item["accepted"] = 1 if item["offer_status"] == "accepted" else 0
        item["quantity"] = qty
        item["capacity_meals"] = cap_meals
        item["capacity_utilization"] = round(min(1.5, float(qty) / float(cap_meals)), 4)
        item["has_vehicle"] = 1
        item["is_veg"] = 1 if item.get("is_veg", True) else 0
        item["escalated_rank"] = max(1, int(item.get("escalated_rank") or 1))
        item["is_broadcast"] = 1 if item.get("is_broadcast") else 0
        results.append(item)
    return results


def prepare_debias_feature_row(
    row: dict[str, Any],
    entity_col: str,
    neutral_inference: bool = False,
) -> dict[str, Any]:
    """Normalize contextual and counterfactual features for unbiased Logistic Regression training/inference."""
    qty = max(1, int(row.get("quantity") or 40))
    raw_cap = row.get("capacity") if entity_col == "ngo_name" else row.get("capacity_meals")
    if raw_cap is None:
        raw_cap = row.get("capacity") or row.get("capacity_meals") or 100
    cap = max(1.0, float(raw_cap))
    if row.get("capacity_utilization") is not None:
        cap_util = round(min(1.5, max(0.0, float(row["capacity_utilization"]))), 4)
    else:
        cap_util = round(min(1.5, float(qty) / cap), 4)

    raw_hour = row.get("hour_of_day")
    clamped_hour = max(0, min(23, int(12 if raw_hour is None else raw_hour)))
    weekday = str(row.get("weekday") or "Monday")
    if weekday not in WEEKDAYS:
        weekday = "Monday"

    default_vehicle = 1 if entity_col == "driver_name" else 0
    has_vehicle = 1 if (row.get("has_vehicle") if row.get("has_vehicle") is not None else default_vehicle) else 0
    is_veg = 1 if row.get("is_veg", True) else 0
    if neutral_inference:
        is_broadcast = 0
    else:
        is_broadcast = 1 if (row.get("is_broadcast") or int(row.get("escalated_rank") or 1) >= 2) else 0

    return {
        entity_col: str(row.get(entity_col) or ""),
        "weekday": weekday,
        "distance_km": round(max(0.0, float(row.get("distance_km") if row.get("distance_km") is not None else 4.0)), 4),
        "hour_of_day": clamped_hour,
        "quantity": qty,
        "capacity_utilization": cap_util,
        "has_vehicle": has_vehicle,
        "is_veg": is_veg,
        "is_broadcast": is_broadcast,
    }


def compute_exposure_sample_weights(
    records: list[dict[str, Any]],
    entity_col: str,
    min_weight: float = 0.45,
    max_weight: float = 2.4,
) -> list[float]:
    """Compute bounded inverse-exposure + escalation-stage + smoothed class sample weights."""
    if not records:
        return []

    entity_counts: dict[str, int] = {}
    pos_count = 0
    for row in records:
        key = str(row.get(entity_col) or "")
        entity_counts[key] = entity_counts.get(key, 0) + 1
        if int(row.get("accepted") or 0) == 1:
            pos_count += 1

    total = len(records)
    neg_count = max(1, total - pos_count)
    mean_entity_count = float(total) / float(max(1, len(entity_counts)))
    pos_factor = min(1.8, max(0.65, (float(total) / (2.0 * float(max(1, pos_count)))) ** 0.5))
    neg_factor = min(1.8, max(0.65, (float(total) / (2.0 * float(neg_count))) ** 0.5))

    raw_weights: list[float] = []
    for row in records:
        key = str(row.get(entity_col) or "")
        ent_freq = max(1, entity_counts[key])
        exposure_w = (mean_entity_count / float(ent_freq)) ** 0.5
        stage_w = 1.25 if (row.get("is_broadcast") or int(row.get("escalated_rank") or 1) >= 2) else 1.0
        class_w = pos_factor if int(row.get("accepted") or 0) == 1 else neg_factor
        raw_weights.append(exposure_w * stage_w * class_w)

    mean_raw = sum(raw_weights) / float(len(raw_weights))
    if mean_raw <= 0:
        return [1.0 for _ in records]

    return [
        round(min(max_weight, max(min_weight, w / mean_raw)), 6)
        for w in raw_weights
    ]


def get_driver_stats(
    quantity: int | None = None,
    exclude_listing_id: int | None = None,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return Mysuru volunteer fleet enriched with coordinates, reply speed, and driver_offers acceptance stats."""
    fleet = get_volunteer_driver_statuses(
        quantity=quantity,
        exclude_listing_id=exclude_listing_id,
        db_path=db_path,
    )
    cutoff_24h = ((now or datetime.now()) - timedelta(hours=24)).isoformat(timespec="seconds")

    with get_connection(db_path) as conn:
        agg_rows = conn.execute(
            """
            SELECT
                LOWER(d.driver_username) AS uname,
                MAX(CASE WHEN d.status = 'accepted' THEN d.created_at END) AS last_received_at,
                COUNT(
                    CASE
                        WHEN d.status IN ('accepted', 'declined', 'ignored', 'driver_released')
                        THEN 1
                    END
                ) AS total_decided,
                COUNT(CASE WHEN d.status = 'accepted' THEN 1 END) AS accepted_count,
                COUNT(CASE WHEN d.status IN ('declined', 'ignored', 'driver_released') THEN 1 END) AS declined_ignored_count,
                AVG(
                    CASE
                        WHEN d.reply_minutes IS NOT NULL AND d.status != 'cancelled'
                        THEN d.reply_minutes
                    END
                ) AS avg_reply_minutes,
                COALESCE(
                    SUM(
                        CASE
                            WHEN d.status = 'accepted'
                             AND l.status IN ('claimed', 'delivered')
                             AND l.cooked_at >= ?
                            THEN l.quantity
                            ELSE 0
                        END
                    ),
                    0
                ) AS daily_load_meals
            FROM driver_offers d
            JOIN listings l ON l.id = d.listing_id
            GROUP BY LOWER(d.driver_username)
            """,
            (cutoff_24h,),
        ).fetchall()

    agg_map = {str(r["uname"]): dict(r) for r in agg_rows}
    stats: list[dict[str, Any]] = []
    for idx, drv in enumerate(fleet, start=1):
        uname = str(drv["username"]).lower()
        agg = agg_map.get(uname, {})
        lat, lng = resolve_mysuru_coords(drv["area"])
        decided = int(agg.get("total_decided") or 0)
        accepted = int(agg.get("accepted_count") or 0)
        declined_ignored = int(agg.get("declined_ignored_count") or 0)
        smoothed_acceptance = (accepted + 1.0) / (decided + 2.0)
        raw_acceptance = (accepted / decided) if decided > 0 else 0.5
        avg_reply = float(agg["avg_reply_minutes"]) if agg.get("avg_reply_minutes") is not None else 8.0
        daily_load = int(agg.get("daily_load_meals") or 0)
        daily_cap = max(120, int(drv["capacity_meals"]) * 2)

        stats.append(
            {
                **drv,
                "driver_rank_id": idx,
                "latitude": lat,
                "longitude": lng,
                "has_vehicle": True,
                "capacity": int(drv["capacity_meals"]),
                "last_received_at": agg.get("last_received_at"),
                "total_decided": decided,
                "accepted_count": accepted,
                "declined_ignored_count": declined_ignored,
                "raw_acceptance_rate": round(raw_acceptance, 4),
                "smoothed_acceptance_rate": round(smoothed_acceptance, 4),
                "avg_reply_minutes": round(avg_reply, 2),
                "daily_load_meals": daily_load,
                "daily_cap_meals": daily_cap,
            }
        )
    return stats


def rank_drivers_for_listing(
    quantity: int,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    exclude_driver_usernames: set[str] | None = None,
    exclude_listing_id: int | None = None,
    perishability_type: str = "perishable",
    cold_start_alpha: float | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Rank eligible available volunteer drivers by acceptance reliability, reply speed, distance, and fairness."""
    excluded = {u.strip().lower() for u in (exclude_driver_usernames or set()) if u}
    perish = "non_perishable" if str(perishability_type or "").lower() == "non_perishable" else "perishable"
    eff_alpha = (
        float(cold_start_alpha)
        if cold_start_alpha is not None
        else get_cold_start_alpha(db_path=db_path)
    )
    ref_lat = float(donor_lat) if donor_lat is not None else MYSURU_LOCATIONS["Central Mysuru"][0]
    ref_lng = float(donor_lng) if donor_lng is not None else MYSURU_LOCATIONS["Central Mysuru"][1]

    stats = get_driver_stats(
        quantity=int(quantity),
        exclude_listing_id=exclude_listing_id,
        db_path=db_path,
    )
    total_network_offers = max(1, sum(int(d.get("total_decided") or 0) for d in stats))
    ranked: list[dict[str, Any]] = []

    for drv in stats:
        if str(drv["username"]).lower() in excluded:
            continue
        if not bool(drv["eligible"]):
            continue

        dist = compute_mysuru_distance_km(ref_lat, ref_lng, drv["latitude"], drv["longitude"])
        acc = float(drv["smoothed_acceptance_rate"])
        wait_min = float(drv["avg_reply_minutes"])
        decided = int(drv["total_decided"])
        availability_bonus = 0.05 if not drv["is_busy"] else -0.25

        metrics = compute_composite_match_score(
            acceptance_prob=acc,
            avg_reply_minutes=wait_min,
            distance_km=dist,
            decided_offers=decided,
            total_network_offers=total_network_offers,
            daily_load_meals=int(drv["daily_load_meals"]),
            daily_cap_meals=int(drv["daily_cap_meals"]),
            perishability_type=perish,
            extra_bonus=availability_bonus,
            cold_start_alpha=eff_alpha,
        )
        cold_start_bonus = metrics["cold_start_bonus"]
        ucb_note = f", +{cold_start_bonus:.3f} UCB exploration" if cold_start_bonus > 0 else ""
        explanation = (
            f"{drv['name']} ({dist:.1f} km · {drv['vehicle']}): {acc * 100:.0f}% smoothed acceptance "
            f"({drv['accepted_count']}/{decided} pickup offers), "
            f"avg reply {wait_min:.1f} min, capacity {drv['capacity_meals']} meals{ucb_note}, Available."
        )

        ranked.append(
            {
                **drv,
                "distance_km": dist,
                "cold_start_bonus": cold_start_bonus,
                "exploration_bonus": cold_start_bonus,
                "load_penalty": metrics["load_penalty"],
                "perishability_type": perish,
                "score": metrics["score"],
                "predicted_acceptance_pct": round(acc * 100.0, 1),
                "explanation": explanation,
            }
        )

    return apply_deterministic_tie_breaker(ranked)


def create_priority_driver_offer(
    listing_id: int,
    driver_username: str | None = None,
    created_at: datetime | str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create a pending opt-in pickup offer for the top-ranked (or specified) volunteer driver."""
    timestamp = (
        created_at
        if isinstance(created_at, str)
        else (created_at or datetime.now()).isoformat(timespec="seconds")
    )

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed":
            raise ValueError(f"Listing #{listing_id} is '{listing['status']}' and cannot send volunteer driver offers.")
        if str(listing["assigned_driver"] or "").strip():
            return {"created": False, "reason": "Listing already has an assigned volunteer driver."}

        existing_pending = conn.execute(
            "SELECT * FROM driver_offers WHERE listing_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (int(listing_id),),
        ).fetchone()
        if existing_pending is not None:
            return {
                "created": True,
                "already_pending": True,
                "driver_offer_id": int(existing_pending["id"]),
                "listing_id": int(listing_id),
                "driver_username": str(existing_pending["driver_username"]),
                "driver_name": str(existing_pending["driver_name"]),
                "escalated_rank": int(existing_pending["escalated_rank"]),
                "is_broadcast": bool(existing_pending["is_broadcast"]),
                "status": "pending",
            }

        rank_row = conn.execute(
            "SELECT MAX(escalated_rank) AS max_rank FROM driver_offers WHERE listing_id = ?",
            (int(listing_id),),
        ).fetchone()
        asked_rows = conn.execute(
            """
            SELECT driver_username FROM driver_offers
            WHERE listing_id = ?
              AND status IN ('pending', 'accepted', 'declined', 'ignored', 'driver_released')
            """,
            (int(listing_id),),
        ).fetchall()
        asked_usernames = {str(r["driver_username"]).lower() for r in asked_rows}
        next_rank = int(rank_row["max_rank"] or 0) + 1 if rank_row else 1

    perish = str(listing["perishability_type"] or "perishable")
    candidates = rank_drivers_for_listing(
        quantity=int(listing["quantity"]),
        donor_lat=listing["latitude"],
        donor_lng=listing["longitude"],
        exclude_driver_usernames=asked_usernames if driver_username is None else None,
        exclude_listing_id=int(listing_id),
        perishability_type=perish,
        db_path=db_path,
    )

    if driver_username is not None:
        target = driver_username.strip().lower()
        chosen = next((c for c in candidates if str(c["username"]).lower() == target), None)
        if chosen is None:
            raise ValueError(f"Volunteer driver '{driver_username}' is unavailable or lacks capacity for Batch #{listing_id}.")
    else:
        if not candidates:
            return {
                "created": False,
                "reason": "No eligible available volunteer drivers match the batch meal capacity.",
            }
        chosen = candidates[0]

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO driver_offers (
                listing_id, driver_username, driver_name, status, reply_minutes,
                escalated_rank, is_broadcast, distance_km, exploration_bonus, tie_break_reason, created_at
            )
            VALUES (?, ?, ?, 'pending', NULL, ?, 0, ?, ?, ?, ?)
            """,
            (
                int(listing_id),
                str(chosen["username"]),
                str(chosen["name"]),
                next_rank,
                float(chosen["distance_km"]),
                float(chosen.get("exploration_bonus") or chosen.get("cold_start_bonus") or 0.0),
                chosen.get("tie_break_reason"),
                timestamp,
            ),
        )
        offer_id = int(cursor.lastrowid)
        conn.commit()

    return {
        "created": True,
        "driver_offer_id": offer_id,
        "listing_id": int(listing_id),
        "driver_username": str(chosen["username"]),
        "driver_name": str(chosen["name"]),
        "distance_km": float(chosen["distance_km"]),
        "escalated_rank": next_rank,
        "is_broadcast": False,
        "exploration_bonus": float(chosen.get("exploration_bonus") or chosen.get("cold_start_bonus") or 0.0),
        "tie_break_reason": chosen.get("tie_break_reason"),
        "status": "pending",
    }


def broadcast_to_remaining_drivers(
    listing_id: int,
    created_at: datetime | str | None = None,
    include_previously_declined: bool = False,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Open parallel pickup offers to all remaining eligible volunteer drivers."""
    timestamp = (
        created_at
        if isinstance(created_at, str)
        else (created_at or datetime.now()).isoformat(timespec="seconds")
    )
    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed" or str(listing["assigned_driver"] or "").strip():
            return {"broadcasted": False, "driver_names": [], "reason": "Listing is no longer awaiting a volunteer driver."}

        rank_row = conn.execute(
            "SELECT MAX(escalated_rank) AS max_rank FROM driver_offers WHERE listing_id = ?",
            (int(listing_id),),
        ).fetchone()
        excluded_statuses = (
            "('pending', 'accepted')"
            if include_previously_declined
            else "('pending', 'accepted', 'declined', 'ignored', 'driver_released')"
        )
        asked_usernames = {
            str(r["driver_username"]).lower()
            for r in conn.execute(
                f"""
                SELECT driver_username FROM driver_offers
                WHERE listing_id = ?
                  AND status IN {excluded_statuses}
                """,
                (int(listing_id),),
            ).fetchall()
        }
        next_rank = int(rank_row["max_rank"] or 0) + 1 if rank_row else 1

    perish = str(listing["perishability_type"] or "perishable")
    candidates = rank_drivers_for_listing(
        quantity=int(listing["quantity"]),
        donor_lat=listing["latitude"],
        donor_lng=listing["longitude"],
        exclude_driver_usernames=asked_usernames,
        exclude_listing_id=int(listing_id),
        perishability_type=perish,
        db_path=db_path,
    )
    if not candidates:
        return {
            "broadcasted": False,
            "driver_names": [],
            "reason": "No remaining eligible available volunteer drivers in fleet.",
        }

    created_offers: list[dict[str, Any]] = []
    with get_connection(db_path) as conn:
        for cand in candidates:
            cursor = conn.execute(
                """
                INSERT INTO driver_offers (
                    listing_id, driver_username, driver_name, status, reply_minutes,
                    escalated_rank, is_broadcast, distance_km, exploration_bonus, tie_break_reason, created_at
                )
                VALUES (?, ?, ?, 'pending', NULL, ?, 1, ?, ?, ?, ?)
                """,
                (
                    int(listing_id),
                    str(cand["username"]),
                    str(cand["name"]),
                    next_rank,
                    float(cand["distance_km"]),
                    float(cand.get("exploration_bonus") or cand.get("cold_start_bonus") or 0.0),
                    cand.get("tie_break_reason"),
                    timestamp,
                ),
            )
            created_offers.append(
                {
                    "driver_offer_id": int(cursor.lastrowid),
                    "driver_username": str(cand["username"]),
                    "driver_name": str(cand["name"]),
                }
            )
        conn.commit()

    return {
        "broadcasted": True,
        "listing_id": int(listing_id),
        "escalated_rank": next_rank,
        "offers": created_offers,
        "driver_names": [o["driver_name"] for o in created_offers],
    }


def respond_to_driver_offer(
    driver_offer_id: int,
    accepted: bool,
    reply_minutes: float = 4.0,
    outcome: str | None = None,
    now: datetime | None = None,
    auto_escalate: bool = True,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record a volunteer driver accepting, declining, or ignoring a pickup offer.

    Only when a driver accepts is listings.assigned_driver updated.
    """
    current = now or datetime.now()
    with get_connection(db_path) as conn:
        offer = conn.execute("SELECT * FROM driver_offers WHERE id = ?", (int(driver_offer_id),)).fetchone()
        if offer is None:
            raise ValueError(f"Driver offer {driver_offer_id} not found.")
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(offer["listing_id"]),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing {offer['listing_id']} not found.")
        if listing["status"] != "claimed":
            raise ValueError(f"Batch #{offer['listing_id']} is '{listing['status']}' and no longer active.")

    if outcome in ("accepted", "declined", "ignored"):
        new_status = outcome
    else:
        new_status = "accepted" if accepted else "declined"

    assigned_label: str | None = None
    if new_status == "accepted":
        if str(listing["assigned_driver"] or "").strip():
            raise ValueError(f"Batch #{offer['listing_id']} was already picked up by {listing['assigned_driver']}.")
        assign_res = assign_pickup_driver(
            listing_id=int(offer["listing_id"]),
            driver_name=str(offer["driver_name"]),
            db_path=db_path,
        )
        assigned_label = str(assign_res["assigned_driver"])
        with get_connection(db_path) as conn:
            conn.execute(
                "UPDATE driver_offers SET status = 'accepted', reply_minutes = ? WHERE id = ?",
                (float(reply_minutes), int(driver_offer_id)),
            )
            conn.execute(
                "UPDATE driver_offers SET status = 'expired' WHERE listing_id = ? AND id != ? AND status = 'pending'",
                (int(offer["listing_id"]), int(driver_offer_id)),
            )
            conn.commit()
        return {
            "driver_offer_id": int(driver_offer_id),
            "listing_id": int(offer["listing_id"]),
            "driver_username": str(offer["driver_username"]),
            "driver_name": str(offer["driver_name"]),
            "offer_status": "accepted",
            "assigned_driver": assigned_label,
            "reply_minutes": float(reply_minutes),
            "escalation": None,
        }

    # Declined or ignored -> never attach assigned_driver; optionally escalate priority offer
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE driver_offers SET status = ?, reply_minutes = ? WHERE id = ?",
            (new_status, float(reply_minutes), int(driver_offer_id)),
        )
        conn.commit()

    escalation_res: dict[str, Any] | None = None
    if auto_escalate and not bool(offer["is_broadcast"]):
        escalation_res = escalate_driver_offer(
            listing_id=int(offer["listing_id"]),
            timeout_minutes=float(reply_minutes),
            now=current,
            mark_outcome=new_status,
            db_path=db_path,
        )

    return {
        "driver_offer_id": int(driver_offer_id),
        "listing_id": int(offer["listing_id"]),
        "driver_username": str(offer["driver_username"]),
        "driver_name": str(offer["driver_name"]),
        "offer_status": new_status,
        "assigned_driver": None,
        "reply_minutes": float(reply_minutes),
        "escalation": escalation_res,
    }


def escalate_driver_offer(
    listing_id: int,
    timeout_minutes: float = float(DRIVER_OFFER_TIMEOUT_MINUTES),
    now: datetime | None = None,
    priority_rounds: int = DRIVER_PRIORITY_ROUNDS_BEFORE_BROADCAST,
    mark_outcome: str = "ignored",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Escalate an unanswered/declined volunteer driver offer using the shared NGO escalation pattern."""
    current = now or datetime.now()
    resolved_outcome = mark_outcome if mark_outcome in ("ignored", "declined") else "ignored"

    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed" or str(listing["assigned_driver"] or "").strip():
            return {
                "escalated": False,
                "broadcasted": False,
                "listing_id": int(listing_id),
                "reason": "Listing already assigned or closed.",
            }

        pending = conn.execute(
            "SELECT * FROM driver_offers WHERE listing_id = ? AND status = 'pending' AND is_broadcast = 0 ORDER BY id DESC LIMIT 1",
            (int(listing_id),),
        ).fetchone()
        if pending is not None:
            conn.execute(
                "UPDATE driver_offers SET status = ?, reply_minutes = ? WHERE id = ?",
                (resolved_outcome, float(timeout_minutes), int(pending["id"])),
            )
            conn.commit()

        decided_priority_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM driver_offers WHERE listing_id = ? AND is_broadcast = 0",
                (int(listing_id),),
            ).fetchone()["cnt"]
        )

    if _resolve_next_escalation_stage(decided_priority_count, priority_rounds) == "broadcast":
        bcast = broadcast_to_remaining_drivers(
            listing_id=int(listing_id),
            created_at=current,
            db_path=db_path,
        )
        if bcast.get("broadcasted"):
            return {
                "escalated": True,
                "broadcasted": True,
                "listing_id": int(listing_id),
                "escalated_rank": bcast["escalated_rank"],
                "driver_names": bcast["driver_names"],
                "offers": bcast["offers"],
            }
        return {
            "escalated": False,
            "broadcasted": False,
            "listing_id": int(listing_id),
            "reason": bcast.get("reason", "No remaining volunteer drivers available."),
        }

    next_offer = create_priority_driver_offer(
        listing_id=int(listing_id),
        created_at=current,
        db_path=db_path,
    )
    if not next_offer.get("created"):
        return {
            "escalated": False,
            "broadcasted": False,
            "listing_id": int(listing_id),
            "reason": next_offer.get("reason", "No remaining volunteer drivers available."),
        }
    return {"escalated": True, "broadcasted": False, **next_offer}


def enforce_driver_offer_timeouts(
    now: datetime | None = None,
    timeout_minutes: float = float(DRIVER_OFFER_TIMEOUT_MINUTES),
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Escalate pending priority driver_offers that received no reply within 15 minutes."""
    current = now or datetime.now()
    cutoff_iso = (current - timedelta(minutes=float(timeout_minutes))).isoformat(timespec="seconds")

    with get_connection(db_path) as conn:
        timed_out = conn.execute(
            """
            SELECT DISTINCT d.listing_id
            FROM driver_offers d
            JOIN listings l ON l.id = d.listing_id
            WHERE d.status = 'pending'
              AND d.is_broadcast = 0
              AND d.created_at <= ?
              AND l.status = 'claimed'
              AND (l.assigned_driver IS NULL OR l.assigned_driver = '')
            ORDER BY d.id ASC
            """,
            (cutoff_iso,),
        ).fetchall()

    events: list[dict[str, Any]] = []
    for row in timed_out:
        res = escalate_driver_offer(
            listing_id=int(row["listing_id"]),
            timeout_minutes=float(timeout_minutes),
            now=current,
            mark_outcome="ignored",
            db_path=db_path,
        )
        events.append(res)
    return events


def get_driver_portal_data(
    driver_name: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return Volunteer Driver Portal state: active pickup, opt-in incoming driver_offers, open pickups, and history."""
    statuses = get_volunteer_driver_statuses(db_path=db_path)
    driver = next((d for d in statuses if d["name"].lower() == driver_name.strip().lower()), None)
    if driver is None:
        raise ValueError(f"Volunteer driver '{driver_name}' not found.")

    with get_connection(db_path) as conn:
        incoming_driver_offers = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    d.id AS driver_offer_id,
                    d.listing_id,
                    d.driver_username,
                    d.driver_name,
                    d.status AS driver_offer_status,
                    d.escalated_rank,
                    d.is_broadcast,
                    d.distance_km AS pickup_distance_km,
                    d.exploration_bonus,
                    d.tie_break_reason,
                    d.created_at AS offer_created_at,
                    l.donor_name,
                    l.location AS donor_location,
                    l.latitude AS donor_lat,
                    l.longitude AS donor_lng,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.pickup_deadline,
                    l.handover_pin,
                    l.storage_mode,
                    l.temperature_c,
                    l.allergens,
                    l.allergen_notes,
                    l.perishability_type,
                    l.urgency_tier,
                    l.split_label,
                    n.id AS ngo_id,
                    n.name AS ngo_name,
                    n.location AS ngo_location,
                    n.latitude AS ngo_lat,
                    n.longitude AS ngo_lng,
                    n.contact_phone AS ngo_contact_phone
                FROM driver_offers d
                JOIN listings l ON l.id = d.listing_id
                LEFT JOIN offers o ON o.listing_id = l.id AND o.status = 'accepted'
                LEFT JOIN ngos n ON n.id = o.ngo_id
                WHERE LOWER(d.driver_username) = ?
                  AND d.status = 'pending'
                  AND l.status = 'claimed'
                  AND (l.assigned_driver IS NULL OR l.assigned_driver = '')
                ORDER BY d.is_broadcast ASC, d.created_at DESC
                """,
                (str(driver["username"]).lower(),),
            ).fetchall()
        ]

        claimed_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    l.id AS listing_id,
                    l.donor_name,
                    l.location AS donor_location,
                    l.latitude AS donor_lat,
                    l.longitude AS donor_lng,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.pickup_deadline,
                    l.handover_pin,
                    l.assigned_driver,
                    l.storage_mode,
                    l.temperature_c,
                    l.allergens,
                    l.allergen_notes,
                    l.perishability_type,
                    l.urgency_tier,
                    l.split_label,
                    l.urgency_broadcast,
                    n.id AS ngo_id,
                    COALESCE(n.name, 'Verified Mysuru NGO') AS ngo_name,
                    COALESCE(n.location, 'Central Mysuru') AS ngo_location,
                    n.latitude AS ngo_lat,
                    n.longitude AS ngo_lng,
                    n.contact_phone AS ngo_contact_phone,
                    COALESCE(n.has_vehicle, 0) AS ngo_has_vehicle
                FROM listings l
                LEFT JOIN offers o ON o.listing_id = l.id AND o.status = 'accepted'
                LEFT JOIN ngos n ON n.id = o.ngo_id
                WHERE l.status = 'claimed'
                ORDER BY l.pickup_deadline ASC, l.id DESC
                """
            ).fetchall()
        ]

        completed_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    l.id AS listing_id,
                    l.donor_name,
                    l.location AS donor_location,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.delivered_at,
                    l.storage_mode,
                    l.temperature_c,
                    l.allergens,
                    l.allergen_notes,
                    l.delivery_photo_name,
                    l.assigned_driver,
                    n.name AS ngo_name,
                    n.location AS ngo_location
                FROM listings l
                LEFT JOIN offers o ON o.listing_id = l.id AND o.status = 'accepted'
                LEFT JOIN ngos n ON n.id = o.ngo_id
                WHERE l.status = 'delivered'
                  AND LOWER(COALESCE(l.assigned_driver, '')) LIKE ?
                ORDER BY l.cooked_at DESC, l.id DESC
                LIMIT 30
                """,
                (f"%{driver['name'].lower()}%",),
            ).fetchall()
        ]

    for row in incoming_driver_offers:
        if row.get("ngo_lat") is not None and row.get("ngo_lng") is not None:
            row["distance_km"] = compute_mysuru_distance_km(
                row["donor_lat"], row["donor_lng"], row["ngo_lat"], row["ngo_lng"]
            )
        else:
            row["distance_km"] = float(row.get("pickup_distance_km") or 0.0)

    active_pickup: dict[str, Any] | None = None
    available_pickups: list[dict[str, Any]] = []
    oversized_available_count = 0

    for item in claimed_rows:
        if item.get("ngo_lat") is not None and item.get("ngo_lng") is not None:
            item["distance_km"] = compute_mysuru_distance_km(
                item["donor_lat"], item["donor_lng"], item["ngo_lat"], item["ngo_lng"]
            )
        else:
            item["distance_km"] = 0.0
        assigned = str(item.get("assigned_driver") or "").strip()
        if assigned and driver["name"].lower() in assigned.lower():
            active_pickup = item
        elif not assigned:
            if int(item["quantity"]) <= int(driver["capacity_meals"]):
                available_pickups.append(item)
            else:
                oversized_available_count += 1

    total_meals = sum(int(r["quantity"]) for r in completed_rows)
    return {
        "driver": driver,
        "active_pickup": active_pickup,
        "incoming_driver_offers": incoming_driver_offers,
        "available_pickups": available_pickups,
        "oversized_available_count": oversized_available_count,
        "completed_deliveries": completed_rows,
        "total_trips": len(completed_rows),
        "total_meals_transported": total_meals,
    }


# =============================================================================
# FORECASTING, IMPACT, FEED, PORTAL SUMMARIES & MAP OVERLAY DATA
# =============================================================================
def get_weekday_surplus_average(
    weekday: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compute same-weekday surplus average counting zero-surplus days to avoid upward bias."""
    if weekday not in WEEKDAYS:
        raise ValueError(f"Invalid weekday '{weekday}'. Expected one of {WEEKDAYS}.")

    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT SUBSTR(cooked_at, 1, 10) AS day_date, SUM(quantity) AS day_total
            FROM listings
            WHERE weekday = ? AND status NOT IN ('refused', 'cancelled')
            GROUP BY SUBSTR(cooked_at, 1, 10)
            ORDER BY day_date ASC
            """,
            (weekday,),
        ).fetchall()

    if not rows:
        return {
            "weekday": weekday,
            "total_days": 0,
            "zero_surplus_days": 0,
            "total_meals": 0,
            "avg_meals": 0.0,
        }

    day_totals = [int(r["day_total"] or 0) for r in rows]
    total_days = len(day_totals)
    zero_days = sum(1 for val in day_totals if val == 0)
    total_meals = sum(day_totals)
    return {
        "weekday": weekday,
        "total_days": total_days,
        "zero_surplus_days": zero_days,
        "total_meals": total_meals,
        "avg_meals": round(total_meals / total_days, 2),
    }


def get_impact_summary(db_path: str | Path | None = None) -> dict[str, Any]:
    """Aggregate Slide 8 KPIs: meals delivered, kg rescued, CO2e avoided, avg time to claim, and share before expiry."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(CASE WHEN status IN ('claimed', 'delivered') THEN 1 END) AS deliveries,
                COALESCE(SUM(CASE WHEN status IN ('claimed', 'delivered') THEN quantity ELSE 0 END), 0) AS meals_delivered,
                COUNT(CASE WHEN status IN ('claimed', 'delivered', 'expired') THEN 1 END) AS resolved_total
            FROM listings
            """
        ).fetchone()

        claim_row = conn.execute(
            """
            SELECT
                AVG(
                    CASE
                        WHEN o.reply_minutes IS NOT NULL THEN ((o.escalated_rank - 1) * 15.0) + o.reply_minutes
                        ELSE NULL
                    END
                ) AS avg_claim_minutes
            FROM offers o
            WHERE o.status = 'accepted'
            """
        ).fetchone()

    deliveries = int(row["deliveries"] or 0)
    meals_delivered = int(row["meals_delivered"] or 0)
    resolved_total = int(row["resolved_total"] or 0)
    food_rescued_kg = round(meals_delivered * KG_PER_MEAL, 2)
    co2e_avoided_kg = round(food_rescued_kg * CO2E_KG_PER_KG_FOOD, 2)
    avg_time_to_claim_min = (
        round(float(claim_row["avg_claim_minutes"]), 1)
        if claim_row and claim_row["avg_claim_minutes"] is not None
        else 0.0
    )
    rescued_before_expiry_pct = (
        round((deliveries / resolved_total) * 100.0, 1) if resolved_total > 0 else 100.0
    )

    return {
        "deliveries": deliveries,
        "meals_delivered": meals_delivered,
        "food_rescued_kg": food_rescued_kg,
        "co2e_avoided_kg": co2e_avoided_kg,
        "avg_time_to_claim_min": avg_time_to_claim_min,
        "rescued_before_expiry_pct": rescued_before_expiry_pct,
    }


def get_last_30_days_meals(
    days: int = 30,
    reference_date: datetime | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return daily delivered/claimed meals across the last N calendar days for impact charts."""
    end_day = (reference_date or datetime.now()).date()
    start_day = end_day - timedelta(days=days - 1)

    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT SUBSTR(cooked_at, 1, 10) AS day_date, COALESCE(SUM(quantity), 0) AS meals
            FROM listings
            WHERE status IN ('claimed', 'delivered')
              AND SUBSTR(cooked_at, 1, 10) >= ?
              AND SUBSTR(cooked_at, 1, 10) <= ?
            GROUP BY SUBSTR(cooked_at, 1, 10)
            ORDER BY day_date ASC
            """,
            (start_day.isoformat(), end_day.isoformat()),
        ).fetchall()

    meals_by_day = {str(r["day_date"]): int(r["meals"] or 0) for r in rows}
    timeline: list[dict[str, Any]] = []
    for offset in range(days):
        day = start_day + timedelta(days=offset)
        iso = day.isoformat()
        timeline.append({"date": iso, "meals_delivered": meals_by_day.get(iso, 0)})
    return timeline


def get_recent_notifications(
    limit: int = 8,
    db_path: str | Path | None = None,
) -> list[dict[str, str]]:
    """Build a chronological, emoji-free activity feed from recent listings, NGO offers, and driver offers."""
    with get_connection(db_path) as conn:
        offer_rows = conn.execute(
            """
            SELECT
                o.id,
                o.status AS offer_status,
                o.escalated_rank,
                o.is_broadcast,
                o.reply_minutes,
                o.created_at,
                n.name AS ngo_name,
                l.food_item,
                l.quantity,
                l.status AS listing_status
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            JOIN listings l ON l.id = o.listing_id
            ORDER BY o.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

        driver_offer_rows = conn.execute(
            """
            SELECT
                d.id,
                d.driver_name,
                d.status AS driver_offer_status,
                d.escalated_rank,
                d.is_broadcast,
                d.reply_minutes,
                d.created_at,
                l.food_item,
                l.quantity
            FROM driver_offers d
            JOIN listings l ON l.id = d.listing_id
            ORDER BY d.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

        refused_rows = conn.execute(
            """
            SELECT id, donor_name, food_item, quantity, cooked_at
            FROM listings
            WHERE status = 'refused'
            ORDER BY id DESC
            LIMIT 3
            """
        ).fetchall()

    events: list[dict[str, str]] = []
    for r in refused_rows:
        dt = datetime.fromisoformat(r["cooked_at"]).strftime("%d %b, %H:%M")
        events.append(
            {
                "timestamp": dt,
                "kind": "warning",
                "tag": "REFUSED",
                "text": f"Safety check refused '{r['food_item']}' ({r['quantity']} meals) from {r['donor_name']}.",
            }
        )

    for r in driver_offer_rows:
        dt = datetime.fromisoformat(r["created_at"]).strftime("%d %b, %H:%M")
        dname = r["driver_name"]
        food = r["food_item"]
        qty = r["quantity"]
        dstatus = r["driver_offer_status"]
        if dstatus == "accepted":
            msg = f"Driver {dname} accepted pickup for '{food}' ({qty} meals)."
            kind, tag = "success", "DRIVER ACCEPTED"
        elif dstatus == "declined":
            msg = f"Driver {dname} declined '{food}' — escalated to next-ranked driver."
            kind, tag = "warning", "DRIVER DECLINED"
        elif dstatus == "ignored":
            msg = f"No reply from driver {dname} in 15 min for '{food}' — auto-escalated."
            kind, tag = "warning", "DRIVER ESCALATED"
        elif dstatus == "driver_released":
            msg = f"Driver {dname} released pickup for '{food}' — re-queued for next driver."
            kind, tag = "warning", "DRIVER RELEASED"
        elif dstatus == "pending" and bool(r["is_broadcast"]):
            msg = f"Broadcast pickup alert sent to driver {dname} for '{food}'."
            kind, tag = "warning", "DRIVER BROADCAST"
        elif dstatus == "pending":
            msg = f"Priority Pickup Offer #{r['escalated_rank']} sent to driver {dname} for '{food}'."
            kind, tag = "info", "DRIVER OFFER"
        else:
            msg = f"Driver pickup offer to {dname} for '{food}' closed ({dstatus})."
            kind, tag = "info", "DRIVER CLOSED"
        events.append({"timestamp": dt, "kind": kind, "tag": tag, "text": msg})

    for r in offer_rows:
        dt = datetime.fromisoformat(r["created_at"]).strftime("%d %b, %H:%M")
        food = r["food_item"]
        qty = r["quantity"]
        ngo = r["ngo_name"]
        ostatus = r["offer_status"]
        lstatus = r["listing_status"]
        is_bcast = bool(r["is_broadcast"])

        if ostatus == "accepted" and lstatus == "delivered":
            msg = f"'{food}' delivered via {ngo} ({qty} meals)."
            kind, tag = "success", "DELIVERED"
        elif ostatus == "accepted":
            reply = f"{r['reply_minutes']:.0f} min" if r["reply_minutes"] is not None else "under 5 min"
            via = " via Broadcast Pool" if is_bcast else ""
            msg = f"{ngo} claimed '{food}' ({qty} meals) in {reply}{via} (30m pickup window)."
            kind, tag = "success", "CLAIMED"
        elif ostatus == "ngo_cancelled":
            msg = f"{ngo} cancelled accepted pickup for '{food}' — reliability updated and reassigned."
            kind, tag = "warning", "NGO CANCEL"
        elif ostatus == "no_show":
            msg = f"{ngo} missed 30-min pickup deadline for '{food}' — penalized and reassigned."
            kind, tag = "warning", "NO-SHOW"
        elif ostatus == "donor_cancelled":
            msg = f"Donor rescinded '{food}' ({qty} meals) — {ngo} notified with no reliability penalty."
            kind, tag = "info", "DONOR RESCIND"
        elif ostatus == "pending" and is_bcast:
            msg = f"Broadcast sent to {ngo} for '{food}' ({qty} meals)."
            kind, tag = "warning", "BROADCAST"
        elif ostatus == "pending":
            msg = f"Priority Offer #{r['escalated_rank']} awaiting {ngo} for '{food}' ({qty} meals)."
            kind, tag = "info", "PENDING"
        elif ostatus == "declined":
            msg = f"{ngo} declined '{food}' — escalated to next candidate."
            kind, tag = "warning", "DECLINED"
        elif ostatus == "ignored":
            msg = f"No reply from {ngo} in 15 min for '{food}' — auto-escalated."
            kind, tag = "warning", "ESCALATED"
        else:
            msg = f"Offer to {ngo} for '{food}' closed."
            kind, tag = "info", "CLOSED"

        events.append({"timestamp": dt, "kind": kind, "tag": tag, "text": msg})

    return events[:limit]


def get_donor_summary(
    donor_name: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return Donor Portal KPIs, active open/claimed dispatches (with Haversine km & PIN), and audit history."""
    all_audit = get_donations_audit_log(db_path=db_path)
    donor_records = [row for row in all_audit if row["donor_name"] == donor_name]

    deliveries = sum(1 for r in donor_records if r["status"] in ("claimed", "delivered"))
    meals_delivered = sum(int(r["quantity"]) for r in donor_records if r["status"] in ("claimed", "delivered"))
    food_rescued_kg = round(meals_delivered * KG_PER_MEAL, 2)
    co2e_avoided_kg = round(food_rescued_kg * CO2E_KG_PER_KG_FOOD, 2)
    cancelled_batches = sum(1 for r in donor_records if r["status"] == "cancelled")

    with get_connection(db_path) as conn:
        active_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM listings
                WHERE donor_name = ? AND status IN ('open', 'claimed')
                ORDER BY cooked_at DESC, id DESC
                """,
                (donor_name,),
            ).fetchall()
        ]
        for item in active_rows:
            offer_rows = [
                dict(o)
                for o in conn.execute(
                    """
                    SELECT o.*, n.name AS ngo_name, n.has_vehicle, n.distance_km,
                           n.location AS ngo_location, n.latitude AS ngo_lat, n.longitude AS ngo_lng,
                           n.contact_phone AS ngo_contact_phone
                    FROM offers o
                    JOIN ngos n ON n.id = o.ngo_id
                    WHERE o.listing_id = ?
                    ORDER BY o.id DESC
                    """,
                    (item["id"],),
                ).fetchall()
            ]
            for o in offer_rows:
                o["distance_km"] = compute_mysuru_distance_km(
                    item["latitude"], item["longitude"], o["ngo_lat"], o["ngo_lng"]
                )
            driver_offer_rows = [
                dict(d)
                for d in conn.execute(
                    """
                    SELECT * FROM driver_offers
                    WHERE listing_id = ?
                    ORDER BY id DESC
                    """,
                    (item["id"],),
                ).fetchall()
            ]
            item["offers"] = offer_rows
            item["pending_priority"] = next(
                (o for o in offer_rows if o["status"] == "pending" and not o["is_broadcast"]),
                None,
            )
            item["pending_broadcasts"] = [
                o for o in offer_rows if o["status"] == "pending" and o["is_broadcast"]
            ]
            item["accepted_offer"] = next((o for o in offer_rows if o["status"] == "accepted"), None)
            item["driver_offers"] = driver_offer_rows
            item["pending_driver_offer"] = next(
                (d for d in driver_offer_rows if d["status"] == "pending" and not d["is_broadcast"]),
                None,
            )
            item["pending_driver_broadcasts"] = [
                d for d in driver_offer_rows if d["status"] == "pending" and d["is_broadcast"]
            ]

    return {
        "donor_name": donor_name,
        "deliveries": deliveries,
        "meals_delivered": meals_delivered,
        "food_rescued_kg": food_rescued_kg,
        "co2e_avoided_kg": co2e_avoided_kg,
        "active_batches": len(active_rows),
        "cancelled_batches": cancelled_batches,
        "active_listings": active_rows,
        "audit_records": donor_records,
    }


def get_ngo_portal_data(
    ngo_id: int,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return NGO Portal profile, incoming offers with live km, claimed pickups with PIN, and personal metrics."""
    stats_list = get_ngo_stats(db_path=db_path)
    ngo_profile = next((s for s in stats_list if int(s["ngo_id"]) == int(ngo_id)), None)
    if ngo_profile is None:
        raise ValueError(f"NGO {ngo_id} not found.")

    ngo_lat = float(ngo_profile["latitude"])
    ngo_lng = float(ngo_profile["longitude"])

    with get_connection(db_path) as conn:
        incoming_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    o.id AS offer_id,
                    o.listing_id,
                    o.status AS offer_status,
                    o.escalated_rank,
                    o.is_broadcast,
                    o.exploration_bonus,
                    o.tie_break_reason,
                    o.created_at AS offer_created_at,
                    l.donor_name,
                    l.location AS donor_location,
                    l.latitude AS donor_lat,
                    l.longitude AS donor_lng,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.fssai_confirmed,
                    l.storage_mode,
                    l.temperature_c,
                    l.allergens,
                    l.allergen_notes,
                    l.perishability_type,
                    l.urgency_tier,
                    l.split_label,
                    l.urgency_broadcast
                FROM offers o
                JOIN listings l ON l.id = o.listing_id
                WHERE o.ngo_id = ?
                  AND o.status = 'pending'
                  AND l.status = 'open'
                ORDER BY o.is_broadcast ASC, o.created_at DESC
                """,
                (int(ngo_id),),
            ).fetchall()
        ]

        claimed_pickups = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    o.id AS offer_id,
                    o.listing_id,
                    o.reply_minutes,
                    o.is_broadcast,
                    o.created_at AS offer_created_at,
                    l.donor_name,
                    l.location AS donor_location,
                    l.latitude AS donor_lat,
                    l.longitude AS donor_lng,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.pickup_deadline,
                    l.handover_pin,
                    l.storage_mode,
                    l.temperature_c,
                    l.allergens,
                    l.allergen_notes,
                    l.perishability_type,
                    l.urgency_tier,
                    l.split_label,
                    l.assigned_driver
                FROM offers o
                JOIN listings l ON l.id = o.listing_id
                WHERE o.ngo_id = ?
                  AND o.status = 'accepted'
                  AND l.status = 'claimed'
                ORDER BY l.pickup_deadline ASC, l.id DESC
                """,
                (int(ngo_id),),
            ).fetchall()
        ]
        for pickup in claimed_pickups:
            d_offers = [
                dict(d)
                for d in conn.execute(
                    "SELECT * FROM driver_offers WHERE listing_id = ? ORDER BY id DESC",
                    (int(pickup["listing_id"]),),
                ).fetchall()
            ]
            pickup["driver_offers"] = d_offers
            pickup["pending_driver_offer"] = next(
                (d for d in d_offers if d["status"] == "pending" and not d["is_broadcast"]),
                None,
            )
            pickup["pending_driver_broadcasts"] = [
                d for d in d_offers if d["status"] == "pending" and d["is_broadcast"]
            ]

        impact_row = conn.execute(
            """
            SELECT
                COUNT(DISTINCT l.id) AS deliveries_completed,
                COALESCE(SUM(l.quantity), 0) AS meals_rescued
            FROM offers o
            JOIN listings l ON l.id = o.listing_id
            WHERE o.ngo_id = ?
              AND o.status = 'accepted'
              AND l.status IN ('claimed', 'delivered')
            """,
            (int(ngo_id),),
        ).fetchone()

        recent_history = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    o.id AS offer_id,
                    o.listing_id,
                    o.status AS offer_status,
                    o.reply_minutes,
                    o.escalated_rank,
                    o.is_broadcast,
                    o.cancel_reason,
                    o.created_at,
                    l.donor_name,
                    l.food_item,
                    l.quantity,
                    l.allergens,
                    l.allergen_notes,
                    l.status AS listing_status,
                    l.assigned_driver
                FROM offers o
                JOIN listings l ON l.id = o.listing_id
                WHERE o.ngo_id = ?
                ORDER BY o.id DESC
                LIMIT 25
                """,
                (int(ngo_id),),
            ).fetchall()
        ]

    for row in incoming_rows:
        row["distance_km"] = compute_mysuru_distance_km(row["donor_lat"], row["donor_lng"], ngo_lat, ngo_lng)
    for row in claimed_pickups:
        row["distance_km"] = compute_mysuru_distance_km(row["donor_lat"], row["donor_lng"], ngo_lat, ngo_lng)

    priority_offers = [row for row in incoming_rows if not row["is_broadcast"]]
    broadcast_offers = [row for row in incoming_rows if row["is_broadcast"]]
    meals_rescued = int(impact_row["meals_rescued"] or 0) if impact_row else 0
    deliveries_completed = int(impact_row["deliveries_completed"] or 0) if impact_row else 0
    food_rescued_kg = round(meals_rescued * KG_PER_MEAL, 2)
    co2e_avoided_kg = round(food_rescued_kg * CO2E_KG_PER_KG_FOOD, 2)

    return {
        "ngo": ngo_profile,
        "is_verified": bool(ngo_profile["is_verified"]),
        "verification_status": ngo_profile.get("verification_status", "verified" if ngo_profile["is_verified"] else "pending"),
        "priority_offers": priority_offers,
        "broadcast_offers": broadcast_offers,
        "claimed_pickups": claimed_pickups,
        "meals_rescued": meals_rescued,
        "deliveries_completed": deliveries_completed,
        "food_rescued_kg": food_rescued_kg,
        "co2e_avoided_kg": co2e_avoided_kg,
        "recent_history": recent_history,
    }


def get_map_overlay_data(db_path: str | Path | None = None) -> dict[str, Any]:
    """Collect Mysuru NGOs, donor kitchens, and active Donor -> NGO routes for the OpenStreetMap map."""
    ngos = get_ngo_stats(db_path=db_path)

    with get_connection(db_path) as conn:
        kitchen_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    donor_name AS name,
                    MAX(location) AS location,
                    AVG(latitude) AS latitude,
                    AVG(longitude) AS longitude,
                    COUNT(CASE WHEN status IN ('open', 'claimed') THEN 1 END) AS active_count,
                    COALESCE(SUM(CASE WHEN status IN ('claimed', 'delivered') THEN quantity ELSE 0 END), 0) AS delivered_meals
                FROM listings
                WHERE status != 'zero_surplus' AND donor_name != 'Daily Summary'
                GROUP BY donor_name
                ORDER BY donor_name ASC
                """
            ).fetchall()
        ]

        route_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    l.id AS listing_id,
                    l.donor_name,
                    l.location AS donor_location,
                    l.latitude AS donor_lat,
                    l.longitude AS donor_lng,
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.status AS listing_status,
                    l.perishability_type,
                    l.allergens,
                    l.allergen_notes,
                    l.urgency_tier,
                    l.assigned_driver,
                    o.status AS offer_status,
                    o.is_broadcast,
                    n.name AS ngo_name,
                    n.location AS ngo_location,
                    n.latitude AS ngo_lat,
                    n.longitude AS ngo_lng
                FROM listings l
                JOIN offers o ON o.listing_id = l.id
                JOIN ngos n ON n.id = o.ngo_id
                WHERE (l.status = 'claimed' AND o.status = 'accepted')
                   OR (l.status = 'open' AND o.status = 'pending')
                ORDER BY l.id DESC, o.id DESC
                """
            ).fetchall()
        ]

    for rt in route_rows:
        rt["distance_km"] = compute_mysuru_distance_km(
            rt["donor_lat"], rt["donor_lng"], rt["ngo_lat"], rt["ngo_lng"]
        )

    return {
        "ngos": ngos,
        "kitchens": kitchen_rows,
        "active_routes": route_rows,
    }


# =============================================================================
# IMPACT LEADERBOARDS, SANITIZED CSR CSV EXPORT & FSSAI HANDOVER CERTIFICATE
# =============================================================================
def get_impact_leaderboards(db_path: str | Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Build Top Mysuru Donor Kitchens and Top Volunteer Drivers impact leaderboards."""
    with get_connection(db_path) as conn:
        donor_rows = conn.execute(
            """
            SELECT
                donor_name,
                MAX(location) AS location,
                COUNT(CASE WHEN status IN ('claimed', 'delivered') THEN 1 END) AS deliveries,
                COALESCE(SUM(CASE WHEN status IN ('claimed', 'delivered') THEN quantity ELSE 0 END), 0) AS meals_rescued,
                COUNT(CASE WHEN status != 'zero_surplus' THEN 1 END) AS total_posted,
                COUNT(CASE WHEN fssai_confirmed = 1 AND status != 'refused' THEN 1 END) AS safe_batches
            FROM listings
            WHERE status != 'zero_surplus' AND donor_name != 'Daily Summary'
            GROUP BY donor_name
            ORDER BY meals_rescued DESC, deliveries DESC, donor_name ASC
            """
        ).fetchall()

        delivered_rows = conn.execute(
            """
            SELECT quantity, assigned_driver, delivery_photo_name
            FROM listings
            WHERE status = 'delivered' AND assigned_driver IS NOT NULL AND assigned_driver != ''
            """
        ).fetchall()

    top_donors: list[dict[str, Any]] = []
    for idx, r in enumerate(donor_rows, start=1):
        meals = int(r["meals_rescued"] or 0)
        posted = max(1, int(r["total_posted"] or 1))
        fssai_pct = round((int(r["safe_batches"] or 0) / posted) * 100.0, 1)
        kg = round(meals * KG_PER_MEAL, 1)
        co2 = round(kg * CO2E_KG_PER_KG_FOOD, 1)
        tier = "Gold Rescuer" if meals >= 700 else ("Silver Partner" if meals >= 350 else "Active Kitchen")
        top_donors.append(
            {
                "Rank": f"#{idx}",
                "Donor Kitchen": str(r["donor_name"]),
                "Mysuru Area": str(r["location"]),
                "Deliveries": int(r["deliveries"] or 0),
                "Meals Rescued": meals,
                "Food Saved (kg)": kg,
                "CO2e Avoided (kg)": co2,
                "FSSAI Rate": f"{fssai_pct:.0f}%",
                "Badge": tier,
            }
        )

    fleet = get_volunteer_driver_statuses(db_path=db_path)
    driver_stats: dict[str, dict[str, Any]] = {
        drv["name"]: {
            "name": drv["name"],
            "vehicle": drv["vehicle"],
            "area": drv["area"],
            "trips": 0,
            "meals": 0,
            "photo_verified": 0,
        }
        for drv in fleet
    }
    for row in delivered_rows:
        assigned = str(row["assigned_driver"] or "")
        for dname, entry in driver_stats.items():
            if dname.lower() in assigned.lower():
                entry["trips"] += 1
                entry["meals"] += int(row["quantity"] or 0)
                if row["delivery_photo_name"]:
                    entry["photo_verified"] += 1
                break

    sorted_drivers = sorted(
        driver_stats.values(),
        key=lambda d: (-d["meals"], -d["trips"], d["name"]),
    )
    top_drivers: list[dict[str, Any]] = []
    for idx, d in enumerate(sorted_drivers, start=1):
        tier = (
            "Lead Rescue Driver"
            if d["meals"] >= 200
            else ("Verified Courier" if d["trips"] >= 1 else "Standby Volunteer")
        )
        top_drivers.append(
            {
                "Rank": f"#{idx}",
                "Volunteer Driver": d["name"],
                "Vehicle": d["vehicle"],
                "Corridor": d["area"],
                "Trips": d["trips"],
                "Meals Carried": d["meals"],
                "Photo Proofs": d["photo_verified"],
                "Badge": tier,
            }
        )

    return {"top_donors": top_donors, "top_drivers": top_drivers}


def _sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula prefixes (=, +, -, @, tab, CR) to prevent CSV formula injection."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def build_audit_csv(records: list[dict[str, Any]]) -> str:
    """Export donation & FSSAI safety audit records to an RFC-4180 CSV string with formula neutralization."""
    buf = io.StringIO()
    columns = [
        "Batch ID",
        "Split",
        "Cooked At",
        "Delivered At",
        "Donor Kitchen",
        "Mysuru Location",
        "Food Item",
        "Meals",
        "Food Saved (kg)",
        "CO2e Avoided (kg)",
        "Diet",
        "Allergens",
        "Allergen Notes",
        "Category",
        "Urgency Tier",
        "FSSAI Attestation",
        "Storage Mode",
        "Temperature (C)",
        "Urgency Broadcast",
        "Claiming NGO",
        "NGO Reg ID",
        "Transport / Driver",
        "Delivery Photo Proof",
        "Outcome",
        "Notes",
    ]
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in records:
        qty = int(row.get("quantity") or 0)
        rescued = row.get("status") in ("claimed", "delivered")
        kg = round(qty * KG_PER_MEAL, 2) if rescued else 0.0
        co2 = round(kg * CO2E_KG_PER_KG_FOOD, 2) if rescued else 0.0
        temp_val = f"{float(row['temperature_c']):.1f}" if row.get("temperature_c") is not None else "N/A"
        perish_label = "Non-Perishable" if str(row.get("perishability_type") or "") == "non_perishable" else "Perishable"
        urgency_label = str(row.get("urgency_tier") or ("flexible" if perish_label == "Non-Perishable" else "standard")).title()
        allergen_csv, allergen_notes_clean = normalize_allergens(row.get("allergens"), row.get("allergen_notes"))
        writer.writerow(
            [
                _sanitize_csv_cell(f"#{row.get('id', '')}"),
                _sanitize_csv_cell(row.get("split_label") or "Single"),
                _sanitize_csv_cell(row.get("cooked_at") or ""),
                _sanitize_csv_cell(row.get("delivered_at") or ""),
                _sanitize_csv_cell(row.get("donor_name") or ""),
                _sanitize_csv_cell(row.get("location") or ""),
                _sanitize_csv_cell(row.get("food_item") or ""),
                qty,
                kg,
                co2,
                "Veg" if row.get("is_veg") else "Non-Veg",
                _sanitize_csv_cell(allergen_csv or "None declared"),
                _sanitize_csv_cell(allergen_notes_clean or "—"),
                perish_label,
                urgency_label,
                "Confirmed" if row.get("fssai_confirmed") else "Refused",
                _sanitize_csv_cell(row.get("storage_mode") or "Hot Held (>60°C)"),
                temp_val,
                "Yes" if row.get("urgency_broadcast") else "No",
                _sanitize_csv_cell(row.get("claimed_by_ngo") or "Unclaimed"),
                _sanitize_csv_cell(row.get("ngo_registration_id") or "—"),
                _sanitize_csv_cell(row.get("assigned_driver") or "Pending"),
                "Verified Photo" if row.get("delivery_photo_name") else "PIN Only",
                _sanitize_csv_cell(str(row.get("status") or "").title()),
                _sanitize_csv_cell(row.get("cancel_reason") or "—"),
            ]
        )
    return buf.getvalue()


def build_fssai_handover_certificate_html(
    listing_id: int,
    db_path: str | Path | None = None,
) -> str:
    """Generate a printable, XSS-safe HTML FSSAI Chain-of-Custody & CSR Handover Certificate for a batch."""
    audit = get_donations_audit_log(db_path=db_path)
    record = next((r for r in audit if int(r["id"]) == int(listing_id)), None)
    if record is None:
        raise ValueError(f"Listing #{listing_id} not found for FSSAI handover certificate.")

    qty = int(record.get("quantity") or 0)
    kg = round(qty * KG_PER_MEAL, 2)
    co2 = round(kg * CO2E_KG_PER_KG_FOOD, 2)
    temp_str = (
        f"{float(record['temperature_c']):.1f} °C"
        if record.get("temperature_c") is not None
        else "Attested within safe range"
    )
    split_str = f" ({record['split_label']})" if record.get("split_label") else ""
    photo_status = (
        f"Verified ({record['delivery_photo_name']})"
        if record.get("delivery_photo_name")
        else "4-Digit Handover PIN Verified"
    )
    delivered_ts = record.get("delivered_at") or record.get("safe_until") or "Recorded"
    allergen_csv, allergen_notes_clean = normalize_allergens(record.get("allergens"), record.get("allergen_notes"))
    has_allergens = bool(allergen_csv or allergen_notes_clean)
    allergen_display = format_allergen_display(allergen_csv, allergen_notes_clean, empty_label="None declared by donor")

    def esc(val: Any) -> str:
        return html.escape("" if val is None else str(val))

    allergen_cell = (
        f'<span class="allergen-warn">ALLERGEN WARNING: {esc(allergen_display)}</span>'
        if has_allergens
        else esc(allergen_display)
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>FSSAI Chain-of-Custody Certificate — Batch #{esc(record['id'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #111827; background: #F8FAFC; margin: 0; padding: 24px; }}
  .cert {{ max-width: 760px; margin: 0 auto; background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 12px; padding: 32px; }}
  .head {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #059669; padding-bottom: 16px; margin-bottom: 20px; }}
  .title {{ font-size: 20px; font-weight: 700; margin: 0; color: #111827; }}
  .sub {{ font-size: 13px; color: #475569; margin-top: 4px; }}
  .badge {{ font-family: monospace; font-size: 12px; font-weight: 600; background: #ECFDF5; color: #047857; border: 1px solid #A7F3D0; padding: 6px 10px; border-radius: 6px; }}
  .allergen-warn {{ display: inline-block; background: #FFFBEB; color: #92400E; border: 1px solid #FDE68A; padding: 4px 8px; border-radius: 6px; font-weight: 600; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 14px; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid #E2E8F0; }}
  th {{ width: 34%; color: #475569; font-weight: 600; background: #F8FAFC; }}
  .impact {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-top: 20px; }}
  .kpi {{ background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px; text-align: center; }}
  .kpi-val {{ font-family: monospace; font-size: 18px; font-weight: 700; color: #059669; }}
  .kpi-lbl {{ font-size: 12px; color: #64748B; margin-top: 4px; }}
  .foot {{ margin-top: 24px; font-size: 12px; color: #64748B; border-top: 1px solid #E2E8F0; padding-top: 12px; }}
</style>
</head>
<body>
<div class="cert">
  <div class="head">
    <div>
      <h1 class="title">SurplusLink Mysuru — FSSAI Handover Certificate</h1>
      <div class="sub">Chain-of-Custody &amp; CSR Food Rescue Record · Byte Crew (26NGB20260)</div>
    </div>
    <div class="badge">BATCH #{esc(record['id'])}{esc(split_str)} · {esc(str(record['status']).upper())}</div>
  </div>
  <table>
    <tr><th>Donor Kitchen &amp; Location</th><td>{esc(record['donor_name'])} · {esc(record['location'])}</td></tr>
    <tr><th>Food Item &amp; Diet</th><td>{esc(record['food_item'])} ({'Vegetarian' if record.get('is_veg') else 'Non-Vegetarian'})</td></tr>
    <tr><th>Declared Allergens &amp; Notes</th><td>{allergen_cell}</td></tr>
    <tr><th>Perishability &amp; Urgency</th><td>{'Non-Perishable (Packaged / Dry Goods)' if str(record.get('perishability_type') or '') == 'non_perishable' else 'Perishable (Cooked / Fresh)'} · {esc(str(record.get('urgency_tier') or 'standard').title())}</td></tr>
    <tr><th>Portions Rescued</th><td>{esc(qty)} meals</td></tr>
    <tr><th>FSSAI Hygiene Attestation</th><td>{'Confirmed by Donor Kitchen' if record.get('fssai_confirmed') else 'Not Confirmed'}</td></tr>
    <tr><th>Holding Mode &amp; Temperature</th><td>{esc(record.get('storage_mode') or 'Hot Held (>60°C)')} · {esc(temp_str)}</td></tr>
    <tr><th>Cooked / Safe-Until Window</th><td>Cooked: {esc(record['cooked_at'])} · Safe Until: {esc(record['safe_until'])}</td></tr>
    <tr><th>Receiving Verified NGO</th><td>{esc(record.get('claimed_by_ngo') or 'Unclaimed')} (Reg ID: {esc(record.get('ngo_registration_id') or 'N/A')})</td></tr>
    <tr><th>Transport / Volunteer Driver</th><td>{esc(record.get('assigned_driver') or 'Pending')}</td></tr>
    <tr><th>Handover Verification</th><td>{esc(photo_status)} · Completed At: {esc(delivered_ts)}</td></tr>
  </table>
  <div class="impact">
    <div class="kpi"><div class="kpi-val">{esc(qty)}</div><div class="kpi-lbl">Meals Rescued</div></div>
    <div class="kpi"><div class="kpi-val">{esc(kg)} kg</div><div class="kpi-lbl">Food Saved (0.4 kg/meal)</div></div>
    <div class="kpi"><div class="kpi-val">{esc(co2)} kg</div><div class="kpi-lbl">CO2e Avoided (FAO 2013)</div></div>
  </div>
  <div class="foot">
    Generated by SurplusLink Mysuru. Impact calculations follow FAO 2013 assumptions (0.4 kg/meal; 2.5 kg CO2e/kg rescued food). Print this page to PDF for FSSAI &amp; CSR records.
  </div>
</div>
</body>
</html>"""


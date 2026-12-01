"""SQLite data access, 4-role scrypt auth, Mysuru coordinates & Haversine distance,
veg-only dietary matching, 4-digit handover PINs, driver fleet locking, and impact logic.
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

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "surplus.db"

# Impact constants from Byte Crew pitch deck (Slide 8, FAO 2013 assumptions)
KG_PER_MEAL = 0.4
CO2E_KG_PER_KG_FOOD = 2.5

# Priority escalation rounds before automatic Broadcast-to-All (Slides 3 & 5: "next NGO, then all")
PRIORITY_ROUNDS_BEFORE_BROADCAST = 2

# Default pickup collection time limit once an NGO claims a batch (capped at safe_until)
PICKUP_WINDOW_MINUTES = 30

# Urgency threshold: batches with <= 60 minutes left bypass sequential priority rounds to Broadcast-to-All
URGENCY_BROADCAST_MINUTES = 60

# Cold-start exploration fairness for newly verified NGOs (< 3 decided offers)
COLD_START_MIN_OFFERS = 3
COLD_START_EXPLORATION_BONUS = 0.10

# FSSAI food-holding storage modes
FSSAI_STORAGE_MODES: tuple[str, ...] = (
    "Hot Held (>60°C)",
    "Chilled (<5°C)",
    "Freshly Cooked (<2 hrs)",
    "Ambient / Room Temp (>2 hrs)",
)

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


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with Row access and foreign keys enabled."""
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
    """Create core SQLite tables: users, ngos, listings, and offers."""
    target = _resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    with get_connection(target) as conn:
        if reset:
            conn.executescript(
                """
                DROP TABLE IF EXISTS offers;
                DROP TABLE IF EXISTS listings;
                DROP TABLE IF EXISTS ngos;
                DROP TABLE IF EXISTS users;
                """
            )

        conn.executescript(
            """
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
                    CHECK (verification_status IN ('verified', 'pending', 'suspended'))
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
                fssai_confirmed INTEGER NOT NULL DEFAULT 1 CHECK (fssai_confirmed IN (0, 1)),
                storage_mode TEXT NOT NULL DEFAULT 'Hot Held (>60°C)',
                temperature_c REAL,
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
                cancel_reason TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);
            CREATE INDEX IF NOT EXISTS idx_users_status ON users(account_status);
            CREATE INDEX IF NOT EXISTS idx_listings_weekday_status ON listings(weekday, status);
            CREATE INDEX IF NOT EXISTS idx_offers_listing_id ON offers(listing_id);
            CREATE INDEX IF NOT EXISTS idx_offers_ngo_id ON offers(ngo_id);
            """
        )
        conn.commit()
    return target


def ensure_schema_current(db_path: str | Path | None = None) -> bool:
    """Return True if database exists and has the latest upgraded schema (safety, splitting, signups, photo proof)."""
    target = _resolve_db_path(db_path)
    if not target.exists():
        return False
    try:
        with get_connection(target) as conn:
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if not {"users", "ngos", "listings", "offers"}.issubset(tables):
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
        return (
            {"account_status", "applicant_location", "vehicle_type", "vehicle_capacity"}.issubset(user_cols)
            and {"registration_id", "documents_note", "verification_status", "latitude", "longitude", "veg_only"}.issubset(
                ngo_cols
            )
            and {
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
            and {"is_broadcast", "cancel_reason"}.issubset(offer_cols)
            and has_mysuru
            and has_users
        )
    except sqlite3.Error:
        return False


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
    db_path: str | Path | None = None,
) -> int:
    """Insert or update an NGO profile with Mysuru coordinates & dietary policy, returning its ID."""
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
                latitude, longitude, is_verified, registration_id, documents_note, verification_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                verification_status = excluded.verification_status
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
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Admin CRUD action: edit an existing Mysuru NGO's details, coordinates, dietary policy, or status."""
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
                registration_id = ?, documents_note = ?, verification_status = ?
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
) -> tuple[bool, str]:
    """Validate cooked food holding temperature against FSSAI safe-zone thresholds (>60C hot, <5C chilled)."""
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
    parent_listing_id: int | None = None,
    split_label: str | None = None,
    urgency_broadcast: bool = False,
    latitude: float | None = None,
    longitude: float | None = None,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate safety window, FSSAI holding temperature, and attestation, resolve Mysuru coords, then create listing."""
    if quantity <= 0:
        raise ValueError("Surplus listing quantity must be greater than zero.")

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
    if safe and not fssai_confirmed:
        safe = False
        reason = "Refused: donor must confirm FSSAI hygiene and safe-handling attestation."
    if safe:
        temp_ok, temp_msg = validate_fssai_temperature(storage_mode, temperature_c, safe_hours=safe_hours)
        if not temp_ok:
            safe = False
            reason = temp_msg

    status = "open" if safe else "refused"
    auto_urgency = bool(urgency_broadcast) or (safe and remaining_minutes <= float(URGENCY_BROADCAST_MINUTES))
    cancel_reason_val = None if safe else reason

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO listings (
                donor_name, location, latitude, longitude, food_item, quantity, is_veg,
                weekday, cooked_at, safe_until, status, fssai_confirmed,
                storage_mode, temperature_c, parent_listing_id, split_label,
                urgency_broadcast, broadcast_mode, cancel_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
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
                1 if fssai_confirmed else 0,
                storage_mode,
                float(temperature_c) if temperature_c is not None else None,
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
        "urgency_broadcast": auto_urgency,
        "storage_mode": storage_mode,
        "temperature_c": float(temperature_c) if temperature_c is not None else None,
        "split_label": split_label,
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
    max_distance_km: float | None = None,
    auto_split: bool = True,
    cooked_at: datetime | str | None = None,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create surplus batch(es) with FSSAI temp check, Urgency Auto-Broadcast (<60m), and Large-Event Multi-NGO Splitting."""
    current = now or datetime.now()
    cooked_dt = (
        datetime.fromisoformat(cooked_at)
        if isinstance(cooked_at, str)
        else (cooked_at or current)
    )
    safe_dt = cooked_dt + timedelta(hours=float(safe_hours))
    remaining_minutes = max(0.0, (safe_dt - current).total_seconds() / 60.0)
    lat, lng = resolve_mysuru_coords(location)

    # Pre-check safety & FSSAI temperature before attempting any split
    safe, reason = is_listing_safe(cooked_dt, safe_dt, now=current)
    if safe and not fssai_confirmed:
        safe = False
        reason = "Refused: donor must confirm FSSAI hygiene and safe-handling attestation."
    if safe:
        temp_ok, temp_msg = validate_fssai_temperature(storage_mode, temperature_c, safe_hours=safe_hours)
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
            storage_mode=storage_mode,
            temperature_c=temperature_c,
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
            "listing_ids": [refused["listing_id"]],
            "primary_listing_id": refused["listing_id"],
            "dispatches": [],
        }

    urgency_mode = remaining_minutes <= float(URGENCY_BROADCAST_MINUTES)

    # Check if any single eligible NGO can handle the full batch (respecting Veg-Only, radius, and 24h cap)
    single_candidates = rank_ngos_for_listing(
        quantity=int(quantity),
        max_distance_km=max_distance_km,
        is_veg=bool(is_veg),
        donor_lat=lat,
        donor_lng=lng,
        db_path=db_path,
    )

    if single_candidates or not auto_split:
        created = create_listing(
            donor_name=donor_name,
            location=location,
            food_item=food_item,
            quantity=int(quantity),
            is_veg=bool(is_veg),
            cooked_at=cooked_dt,
            safe_hours=safe_hours,
            fssai_confirmed=fssai_confirmed,
            storage_mode=storage_mode,
            temperature_c=temperature_c,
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
                    "ngo_name": offer.get("ngo_name", ""),
                    "ngo_names": [offer["ngo_name"]] if offer.get("created") else [],
                }
            ],
        }

    # Large-Event Multi-NGO Auto-Split: allocate greedily across top-ranked eligible NGOs (min 1 meal)
    pool = rank_ngos_for_listing(
        quantity=1,
        max_distance_km=max_distance_km,
        is_veg=bool(is_veg),
        donor_lat=lat,
        donor_lng=lng,
        db_path=db_path,
    )
    allocations: list[tuple[dict[str, Any], int]] = []
    remaining_qty = int(quantity)
    for ngo in pool:
        max_take = min(int(ngo["capacity"]), int(ngo.get("remaining_daily_cap", ngo["capacity"])))
        if max_take < 10:
            continue
        take = min(remaining_qty, max_take)
        if take > 0:
            allocations.append((ngo, take))
            remaining_qty -= take
        if remaining_qty <= 0:
            break

    # If fewer than 2 splits possible, fall back to creating single open listing (unassigned until capacity/radius changes)
    if len(allocations) < 2:
        created = create_listing(
            donor_name=donor_name,
            location=location,
            food_item=food_item,
            quantity=int(quantity),
            is_veg=bool(is_veg),
            cooked_at=cooked_dt,
            safe_hours=safe_hours,
            fssai_confirmed=fssai_confirmed,
            storage_mode=storage_mode,
            temperature_c=temperature_c,
            urgency_broadcast=urgency_mode,
            latitude=lat,
            longitude=lng,
            now=current,
            db_path=db_path,
        )
        return {
            "accepted": True,
            "reason": created["reason"],
            "was_split": False,
            "urgency_broadcast": urgency_mode,
            "remaining_minutes": created["remaining_minutes"],
            "listing_ids": [created["listing_id"]],
            "primary_listing_id": created["listing_id"],
            "dispatches": [],
            "unallocated_meals": int(quantity),
        }

    total_parts = len(allocations)
    created_ids: list[int] = []
    dispatches: list[dict[str, Any]] = []
    parent_id: int | None = None

    for idx, (target_ngo, part_qty) in enumerate(allocations, start=1):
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
            storage_mode=storage_mode,
            temperature_c=temperature_c,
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
                ngo_id=int(target_ngo["ngo_id"]),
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
                    "ngo_name": offer.get("ngo_name", target_ngo["name"]),
                    "ngo_names": [offer.get("ngo_name", target_ngo["name"])],
                }
            )

    return {
        "accepted": True,
        "reason": reason,
        "was_split": True,
        "split_count": total_parts,
        "unallocated_meals": max(0, remaining_qty),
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
                acc.reply_minutes AS claim_reply_minutes,
                acc.is_broadcast AS claimed_via_broadcast,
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
                    o.reply_minutes,
                    o.is_broadcast
                FROM offers o
                JOIN ngos n ON n.id = o.ngo_id
                WHERE o.status = 'accepted'
                GROUP BY o.listing_id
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
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Rank eligible NGOs by reliability, reply speed, Mysuru road distance, 24h daily load cap, and cold-start fairness."""
    excluded = exclude_ngo_ids or set()
    stats = get_ngo_stats(db_path=db_path)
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
        cold_start_bonus = (
            round(COLD_START_EXPLORATION_BONUS * ((COLD_START_MIN_OFFERS - decided) / float(COLD_START_MIN_OFFERS)), 4)
            if decided < COLD_START_MIN_OFFERS
            else 0.0
        )
        daily_cap = int(ngo.get("daily_cap_meals", max(120, int(ngo["capacity"]) * 2)))
        daily_load = int(ngo.get("daily_load_meals", 0))
        load_ratio = (daily_load / float(daily_cap)) if daily_cap > 0 else 0.0
        load_penalty = round(max(0.0, (load_ratio - 0.60) / 0.40) * 0.12, 4) if load_ratio > 0.60 else 0.0

        waiting_penalty = (wait_min / 15.0) * 0.25
        distance_penalty = (dist / 10.0) * 0.15
        score = acc + vehicle_bonus + cold_start_bonus - waiting_penalty - distance_penalty - load_penalty

        vehicle_note = "has pickup vehicle" if ngo["has_vehicle"] else "needs volunteer driver"
        diet_note = "Veg-Only policy" if ngo.get("veg_only") else "Veg & Non-Veg"
        explanation = (
            f"{ngo['name']} ({dist:.1f} km): {acc * 100:.0f}% smoothed acceptance "
            f"({ngo['accepted_count']}/{ngo['total_decided']} offers), "
            f"avg reply {wait_min:.1f} min, 24h load {daily_load}/{daily_cap}, {vehicle_note}, {diet_note}."
        )

        ranked.append(
            {
                **ngo,
                "hub_distance_km": float(ngo["distance_km"]),
                "distance_km": dist,
                "cold_start_bonus": cold_start_bonus,
                "load_penalty": load_penalty,
                "score": round(score, 4),
                "predicted_acceptance_pct": round(acc * 100.0, 1),
                "explanation": explanation,
            }
        )

    ranked.sort(key=lambda item: (-item["score"], item["distance_km"], item["ngo_id"]))
    return ranked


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

    if ngo_id is None:
        candidates = rank_ngos_for_listing(
            quantity=int(listing["quantity"]),
            exclude_ngo_ids=asked_ids,
            max_distance_km=max_distance_km,
            is_veg=bool(listing["is_veg"]),
            donor_lat=listing["latitude"],
            donor_lng=listing["longitude"],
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
            INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast, created_at)
            VALUES (?, ?, 'pending', NULL, ?, 0, ?)
            """,
            (listing_id, target_ngo_id, next_rank, timestamp),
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

    candidates = rank_ngos_for_listing(
        quantity=int(listing["quantity"]),
        exclude_ngo_ids=asked_ids,
        max_distance_km=max_distance_km,
        is_veg=bool(listing["is_veg"]),
        donor_lat=listing["latitude"],
        donor_lng=listing["longitude"],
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
                INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast, created_at)
                VALUES (?, ?, 'pending', NULL, ?, 1, ?)
                """,
                (listing_id, int(cand["ngo_id"]), next_rank, timestamp),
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
            listing_status = "claimed"

        conn.commit()

    return {
        "offer_id": offer_id,
        "listing_id": int(offer["listing_id"]),
        "ngo_id": int(offer["ngo_id"]),
        "offer_status": new_offer_status,
        "listing_status": listing_status,
        "reply_minutes": float(reply_minutes),
        "pickup_deadline": pickup_deadline_iso,
        "handover_pin": handover_pin,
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

    if was_broadcast or decided_priority_count >= int(priority_rounds):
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

    if decided_priority_count >= int(priority_rounds):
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


def release_pickup_driver(
    listing_id: int,
    driver_name: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Release a volunteer driver from a claimed pickup so another capacity-matched driver can accept it."""
    with get_connection(db_path) as conn:
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (int(listing_id),)).fetchone()
        if listing is None:
            raise ValueError(f"Listing #{listing_id} not found.")
        if listing["status"] != "claimed":
            raise ValueError(f"Listing #{listing_id} is no longer active.")
        if not listing["assigned_driver"] or driver_name.lower() not in str(listing["assigned_driver"]).lower():
            raise ValueError(f"{driver_name} is not currently assigned to Batch #{listing_id}.")
        conn.execute("UPDATE listings SET assigned_driver = NULL WHERE id = ?", (int(listing_id),))
        conn.commit()
    return {"released": True, "listing_id": int(listing_id), "driver_name": driver_name}


def get_driver_portal_data(
    driver_name: str,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return Volunteer Driver Portal state: active pickup, capacity-filtered available pickups, and history."""
    statuses = get_volunteer_driver_statuses(db_path=db_path)
    driver = next((d for d in statuses if d["name"].lower() == driver_name.strip().lower()), None)
    if driver is None:
        raise ValueError(f"Volunteer driver '{driver_name}' not found.")

    with get_connection(db_path) as conn:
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
                    l.split_label,
                    l.urgency_broadcast,
                    n.id AS ngo_id,
                    n.name AS ngo_name,
                    n.location AS ngo_location,
                    n.latitude AS ngo_lat,
                    n.longitude AS ngo_lng,
                    n.has_vehicle AS ngo_has_vehicle
                FROM listings l
                JOIN offers o ON o.listing_id = l.id AND o.status = 'accepted'
                JOIN ngos n ON n.id = o.ngo_id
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

    active_pickup: dict[str, Any] | None = None
    available_pickups: list[dict[str, Any]] = []
    oversized_available_count = 0

    for item in claimed_rows:
        item["distance_km"] = compute_mysuru_distance_km(
            item["donor_lat"], item["donor_lng"], item["ngo_lat"], item["ngo_lng"]
        )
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
            SELECT DATE(cooked_at) AS day_date, SUM(quantity) AS day_total
            FROM listings
            WHERE weekday = ? AND status NOT IN ('refused', 'cancelled')
            GROUP BY DATE(cooked_at)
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
            SELECT DATE(cooked_at) AS day_date, COALESCE(SUM(quantity), 0) AS meals
            FROM listings
            WHERE status IN ('claimed', 'delivered')
              AND DATE(cooked_at) >= ?
              AND DATE(cooked_at) <= ?
            GROUP BY DATE(cooked_at)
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
    """Build a chronological, emoji-free activity feed from recent listings and offer actions."""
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
                           n.location AS ngo_location, n.latitude AS ngo_lat, n.longitude AS ngo_lng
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
            item["offers"] = offer_rows
            item["pending_priority"] = next(
                (o for o in offer_rows if o["status"] == "pending" and not o["is_broadcast"]),
                None,
            )
            item["pending_broadcasts"] = [
                o for o in offer_rows if o["status"] == "pending" and o["is_broadcast"]
            ]
            item["accepted_offer"] = next((o for o in offer_rows if o["status"] == "accepted"), None)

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

    def esc(val: Any) -> str:
        return html.escape("" if val is None else str(val))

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


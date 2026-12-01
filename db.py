"""SQLite data access, safety checks, radius-filtered matching, two-stage broadcast escalation, and impact logic."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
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

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

MYSURU_ZONES: dict[str, dict[str, Any]] = {
    "Mysuru — All Zones": {"default_radius_km": 10.0, "default_area": "Gokulam, Mysuru"},
    "Central Heritage & Devaraja": {"default_radius_km": 6.0, "default_area": "Devaraja Mohalla, Mysuru"},
    "Vijayanagar & Gokulam": {"default_radius_km": 8.0, "default_area": "Vijayanagar 2nd Stage, Mysuru"},
    "Kuvempunagar & Saraswathipuram": {"default_radius_km": 8.0, "default_area": "Kuvempunagar, Mysuru"},
}

# Backward-compatible alias
CITY_PRESETS = MYSURU_ZONES

VOLUNTEER_DRIVERS = [
    {"name": "Kiran Gowda", "vehicle": "Insulated Two-Wheeler Crate", "capacity_meals": 45, "area": "Gokulam & Vijayanagar, Mysuru"},
    {"name": "Meera Nayak", "vehicle": "Hatchback Carrier", "capacity_meals": 90, "area": "Sayyaji Rao Rd & Devaraja, Mysuru"},
    {"name": "Arjun Urs", "vehicle": "Temperature-Safe Mini Van", "capacity_meals": 200, "area": "Kuvempunagar & Jayanagar, Mysuru"},
    {"name": "Rohan Shetty", "vehicle": "Compact Utility Van", "capacity_meals": 150, "area": "Nazarbad & Bannimantap, Mysuru"},
]


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with Row access and foreign keys enabled."""
    conn = sqlite3.connect(_resolve_db_path(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: str | Path | None = None, reset: bool = False) -> Path:
    """Create the 3 core SQLite tables: ngos, listings, and offers."""
    target = _resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    with get_connection(target) as conn:
        if reset:
            conn.executescript(
                """
                DROP TABLE IF EXISTS offers;
                DROP TABLE IF EXISTS listings;
                DROP TABLE IF EXISTS ngos;
                """
            )

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ngos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                distance_km REAL NOT NULL CHECK (distance_km >= 0),
                capacity INTEGER NOT NULL CHECK (capacity > 0),
                has_vehicle INTEGER NOT NULL DEFAULT 1 CHECK (has_vehicle IN (0, 1)),
                location TEXT NOT NULL DEFAULT 'Central Mysuru',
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
                food_item TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                is_veg INTEGER NOT NULL CHECK (is_veg IN (0, 1)),
                weekday TEXT NOT NULL,
                cooked_at TEXT NOT NULL,
                safe_until TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'claimed', 'delivered', 'expired', 'refused', 'cancelled', 'zero_surplus')),
                fssai_confirmed INTEGER NOT NULL DEFAULT 1 CHECK (fssai_confirmed IN (0, 1)),
                assigned_driver TEXT,
                broadcast_mode INTEGER NOT NULL DEFAULT 0 CHECK (broadcast_mode IN (0, 1)),
                pickup_deadline TEXT,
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

            CREATE INDEX IF NOT EXISTS idx_listings_weekday_status ON listings(weekday, status);
            CREATE INDEX IF NOT EXISTS idx_offers_listing_id ON offers(listing_id);
            CREATE INDEX IF NOT EXISTS idx_offers_ngo_id ON offers(ngo_id);
            """
        )
        conn.commit()
    return target


def ensure_schema_current(db_path: str | Path | None = None) -> bool:
    """Return True if database exists and has the upgraded Mysuru + pickup accountability schema."""
    target = _resolve_db_path(db_path)
    if not target.exists():
        return False
    try:
        with get_connection(target) as conn:
            ngo_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ngos)").fetchall()}
            listing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
            offer_cols = {r["name"] for r in conn.execute("PRAGMA table_info(offers)").fetchall()}
            has_mysuru = (
                conn.execute("SELECT COUNT(*) AS c FROM ngos WHERE location LIKE '%Mysuru%'").fetchone()["c"] > 0
            )
        return (
            {"registration_id", "documents_note", "verification_status"}.issubset(ngo_cols)
            and {"fssai_confirmed", "assigned_driver", "broadcast_mode", "pickup_deadline", "cancel_reason"}.issubset(
                listing_cols
            )
            and {"is_broadcast", "cancel_reason"}.issubset(offer_cols)
            and has_mysuru
        )
    except sqlite3.Error:
        return False


def add_ngo(
    name: str,
    distance_km: float,
    capacity: int,
    has_vehicle: bool = True,
    location: str = "Central Mysuru",
    is_verified: bool = True,
    registration_id: str = "NGO-MYS-000",
    documents_note: str = "Trust Deed, FSSAI Handler Permit, Pickup Contact",
    verification_status: str | None = None,
    db_path: str | Path | None = None,
) -> int:
    """Insert or update an NGO profile and return its ID."""
    resolved_status = verification_status or ("verified" if is_verified else "pending")
    verified_flag = 1 if resolved_status == "verified" else 0

    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ngos (
                name, distance_km, capacity, has_vehicle, location,
                is_verified, registration_id, documents_note, verification_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                distance_km = excluded.distance_km,
                capacity = excluded.capacity,
                has_vehicle = excluded.has_vehicle,
                location = excluded.location,
                is_verified = excluded.is_verified,
                registration_id = excluded.registration_id,
                documents_note = excluded.documents_note,
                verification_status = excluded.verification_status
            """,
            (
                name,
                float(distance_km),
                int(capacity),
                1 if has_vehicle else 0,
                location,
                verified_flag,
                registration_id,
                documents_note,
                resolved_status,
            ),
        )
        row = conn.execute("SELECT id FROM ngos WHERE name = ?", (name,)).fetchone()
        conn.commit()
        return int(row["id"])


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
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate safety window and FSSAI attestation, then create a surplus food listing."""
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

    safe, reason = is_listing_safe(cooked_dt, safe_dt, now=current)
    if safe and not fssai_confirmed:
        safe = False
        reason = "Refused: donor must confirm FSSAI hygiene and safe-handling attestation."
    status = "open" if safe else "refused"

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO listings (
                donor_name, location, food_item, quantity, is_veg,
                weekday, cooked_at, safe_until, status, fssai_confirmed, broadcast_mode
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                donor_name,
                location,
                food_item,
                int(quantity),
                1 if is_veg else 0,
                resolved_weekday,
                cooked_dt.isoformat(timespec="seconds"),
                safe_dt.isoformat(timespec="seconds"),
                status,
                1 if fssai_confirmed else 0,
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
        "safe_until": safe_dt.isoformat(timespec="seconds"),
        "cooked_at": cooked_dt.isoformat(timespec="seconds"),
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
    """Return full donation & delivery audit log joined with claiming NGO and reply time."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                l.id,
                l.donor_name,
                l.location,
                l.food_item,
                l.quantity,
                l.is_veg,
                l.cooked_at,
                l.safe_until,
                l.status,
                l.fssai_confirmed,
                l.assigned_driver,
                l.broadcast_mode,
                l.pickup_deadline,
                l.cancel_reason,
                acc.ngo_name AS claimed_by_ngo,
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
                n.capacity,
                n.has_vehicle,
                n.is_verified,
                l.donor_name,
                l.location AS donor_location,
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
        results.append(item)
    return results


def get_ngo_stats(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Compute per-NGO acceptance rate and waiting time statistics from offer history."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                n.id AS ngo_id,
                n.name,
                n.distance_km,
                n.capacity,
                n.has_vehicle,
                n.location,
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
                ) AS avg_reply_minutes
            FROM ngos n
            LEFT JOIN offers o ON o.ngo_id = n.id
            GROUP BY n.id
            ORDER BY n.distance_km ASC, n.id ASC
            """
        ).fetchall()

    stats: list[dict[str, Any]] = []
    for r in rows:
        row_dict = dict(r)
        decided = int(row_dict["total_decided"] or 0)
        accepted = int(row_dict["accepted_count"] or 0)
        smoothed_acceptance = (accepted + 1.0) / (decided + 2.0)
        raw_acceptance = (accepted / decided) if decided > 0 else 0.5
        avg_reply = float(row_dict["avg_reply_minutes"]) if row_dict["avg_reply_minutes"] is not None else 8.0

        row_dict["raw_acceptance_rate"] = round(raw_acceptance, 4)
        row_dict["smoothed_acceptance_rate"] = round(smoothed_acceptance, 4)
        row_dict["avg_reply_minutes"] = round(avg_reply, 2)
        stats.append(row_dict)
    return stats


def rank_ngos_for_listing(
    quantity: int,
    exclude_ngo_ids: set[int] | None = None,
    require_verified: bool = True,
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Rank eligible NGOs by reliability, smoothed waiting penalty, distance, radius, and vehicle readiness."""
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
        if max_distance_km is not None and float(ngo["distance_km"]) > float(max_distance_km):
            continue

        acc = float(ngo["smoothed_acceptance_rate"])
        wait_min = float(ngo["avg_reply_minutes"])
        dist = float(ngo["distance_km"])
        vehicle_bonus = 0.05 if ngo["has_vehicle"] else -0.05

        waiting_penalty = (wait_min / 15.0) * 0.25
        distance_penalty = (dist / 10.0) * 0.15
        score = acc + vehicle_bonus - waiting_penalty - distance_penalty

        vehicle_note = "has pickup vehicle" if ngo["has_vehicle"] else "needs volunteer driver"
        explanation = (
            f"{ngo['name']} ({dist:.1f} km): {acc * 100:.0f}% smoothed acceptance "
            f"({ngo['accepted_count']}/{ngo['total_decided']} offers), "
            f"avg reply {wait_min:.1f} min, {vehicle_note}."
        )

        ranked.append(
            {
                **ngo,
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
            db_path=db_path,
        )
        if not candidates:
            return {"created": False, "reason": "No remaining eligible NGOs with sufficient capacity in radius."}
        chosen = candidates[0]
        target_ngo_id = int(chosen["ngo_id"])
        target_ngo_name = str(chosen["name"])
    else:
        target_ngo_id = int(ngo_id)
        with get_connection(db_path) as conn:
            ngo_row = conn.execute("SELECT name FROM ngos WHERE id = ?", (target_ngo_id,)).fetchone()
            if ngo_row is None:
                raise ValueError(f"NGO {target_ngo_id} not found.")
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
        db_path=db_path,
    )
    if not candidates:
        return {
            "broadcasted": False,
            "ngo_names": [],
            "reason": "No remaining eligible verified NGOs within the configured distance radius.",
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

    When accepted, assigns a pickup_deadline = min(now + pickup_window_minutes, safe_until)
    so no-shows are automatically caught and reassigned before food spoils.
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
        if is_accepted:
            safe_dt = datetime.fromisoformat(listing["safe_until"])
            target_deadline = current + timedelta(minutes=int(pickup_window_minutes))
            effective_deadline = min(target_deadline, safe_dt)
            pickup_deadline_iso = effective_deadline.isoformat(timespec="seconds")

            conn.execute(
                "UPDATE listings SET status = 'claimed', pickup_deadline = ?, cancel_reason = NULL WHERE id = ?",
                (pickup_deadline_iso, offer["listing_id"]),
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

    Penalizes the failing NGO in offer history/ML stats, clears pickup assignment, re-runs
    the food-safety window check, and immediately alerts the next ranked eligible NGO
    (or opens Broadcast-to-All if priority rounds are exhausted).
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
                "UPDATE listings SET status = 'expired', pickup_deadline = NULL, assigned_driver = NULL, cancel_reason = ? WHERE id = ?",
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

        # Reopen listing safely and check whether to send next priority offer or Broadcast-to-All
        conn.execute(
            "UPDATE listings SET status = 'open', pickup_deadline = NULL, assigned_driver = NULL WHERE id = ?",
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
            SET status = 'cancelled', pickup_deadline = NULL, assigned_driver = NULL, cancel_reason = ?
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
            conn.execute("UPDATE listings SET status = 'expired' WHERE id = ?", (listing_id,))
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

    # After configured priority rounds (default 2: top NGO -> next NGO), broadcast to all remaining eligible NGOs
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


def mark_delivered(
    listing_id: int,
    assigned_driver: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Mark a claimed listing as delivered and record transport driver in the delivery log."""
    with get_connection(db_path) as conn:
        if assigned_driver is not None:
            conn.execute(
                "UPDATE listings SET status = 'delivered', assigned_driver = ? WHERE id = ?",
                (assigned_driver, int(listing_id)),
            )
        else:
            conn.execute(
                "UPDATE listings SET status = 'delivered' WHERE id = ?",
                (int(listing_id),),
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
            f"UPDATE listings SET status = 'expired' WHERE id IN ({placeholders})",
            stale_ids,
        )
        conn.execute(
            f"UPDATE offers SET status = 'expired' WHERE status = 'pending' AND listing_id IN ({placeholders})",
            stale_ids,
        )
        conn.commit()
    return len(stale_ids)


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
    """Aggregate Slide 8 KPIs: meals delivered, kg rescued, CO2e avoided, avg time to claim, and share collected before expiry."""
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

        # Total time to claim per accepted listing = prior escalation waits (15m * (rank - 1)) + accepted reply time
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
    """Return Donor Portal KPIs, active open/claimed dispatches, and audit history for one kitchen."""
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
                    SELECT o.*, n.name AS ngo_name, n.has_vehicle, n.distance_km, n.location AS ngo_location
                    FROM offers o
                    JOIN ngos n ON n.id = o.ngo_id
                    WHERE o.listing_id = ?
                    ORDER BY o.id DESC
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
    """Return NGO Portal profile, incoming Priority & Broadcast offers, claimed pickups, and personal metrics."""
    stats_list = get_ngo_stats(db_path=db_path)
    ngo_profile = next((s for s in stats_list if int(s["ngo_id"]) == int(ngo_id)), None)
    if ngo_profile is None:
        raise ValueError(f"NGO {ngo_id} not found.")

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
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.fssai_confirmed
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
                    l.food_item,
                    l.quantity,
                    l.is_veg,
                    l.cooked_at,
                    l.safe_until,
                    l.pickup_deadline,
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


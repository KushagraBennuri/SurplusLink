"""SQLite data access, safety checks, matching, escalation, and impact logic for Byte Crew."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "surplus.db"

# Impact constants from Byte Crew pitch deck (Slide 5 & Slide 6)
KG_PER_MEAL = 0.4
CO2E_KG_PER_KG_FOOD = 2.5

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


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
                location TEXT NOT NULL DEFAULT 'Mysuru',
                is_verified INTEGER NOT NULL DEFAULT 1 CHECK (is_verified IN (0, 1))
            );

            CREATE TABLE IF NOT EXISTS listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                donor_name TEXT NOT NULL,
                location TEXT NOT NULL DEFAULT 'Mysuru',
                food_item TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                is_veg INTEGER NOT NULL CHECK (is_veg IN (0, 1)),
                weekday TEXT NOT NULL,
                cooked_at TEXT NOT NULL,
                safe_until TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'claimed', 'delivered', 'expired', 'refused', 'zero_surplus'))
            );

            CREATE TABLE IF NOT EXISTS offers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
                ngo_id INTEGER NOT NULL REFERENCES ngos(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'declined', 'ignored', 'expired')),
                reply_minutes REAL,
                escalated_rank INTEGER NOT NULL DEFAULT 1 CHECK (escalated_rank >= 1),
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_listings_weekday_status ON listings(weekday, status);
            CREATE INDEX IF NOT EXISTS idx_offers_listing_id ON offers(listing_id);
            CREATE INDEX IF NOT EXISTS idx_offers_ngo_id ON offers(ngo_id);
            """
        )
        conn.commit()
    return target


def add_ngo(
    name: str,
    distance_km: float,
    capacity: int,
    has_vehicle: bool = True,
    location: str = "Mysuru",
    is_verified: bool = True,
    db_path: str | Path | None = None,
) -> int:
    """Insert or update an NGO profile and return its ID."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ngos (name, distance_km, capacity, has_vehicle, location, is_verified)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                distance_km = excluded.distance_km,
                capacity = excluded.capacity,
                has_vehicle = excluded.has_vehicle,
                location = excluded.location,
                is_verified = excluded.is_verified
            """,
            (
                name,
                float(distance_km),
                int(capacity),
                1 if has_vehicle else 0,
                location,
                1 if is_verified else 0,
            ),
        )
        row = conn.execute("SELECT id FROM ngos WHERE name = ?", (name,)).fetchone()
        conn.commit()
        return int(row["id"])


def get_ngos(
    verified_only: bool = True,
    min_capacity: int = 0,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return NGO profiles filtered by verification status and minimum capacity."""
    query = "SELECT * FROM ngos WHERE capacity >= ?"
    params: list[Any] = [int(min_capacity)]
    if verified_only:
        query += " AND is_verified = 1"
    query += " ORDER BY distance_km ASC, id ASC"

    with get_connection(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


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
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate safety window and create a surplus food listing."""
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
    status = "open" if safe else "refused"

    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO listings (donor_name, location, food_item, quantity, is_veg, weekday, cooked_at, safe_until, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                COUNT(CASE WHEN o.status IN ('accepted', 'declined', 'ignored', 'expired') THEN 1 END) AS total_decided,
                COUNT(CASE WHEN o.status = 'accepted' THEN 1 END) AS accepted_count,
                COUNT(CASE WHEN o.status IN ('declined', 'ignored', 'expired') THEN 1 END) AS ignored_count,
                AVG(CASE WHEN o.reply_minutes IS NOT NULL THEN o.reply_minutes END) AS avg_reply_minutes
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
        # Laplace smoothing avoids extreme 0%/100% swings on sparse history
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
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Rank eligible NGOs by reliability, smoothed waiting penalty, distance, and vehicle readiness."""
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

        acc = float(ngo["smoothed_acceptance_rate"])
        wait_min = float(ngo["avg_reply_minutes"])
        dist = float(ngo["distance_km"])
        vehicle_bonus = 0.05 if ngo["has_vehicle"] else -0.05

        # Transparent composite score: reliability dominates proximity so unreliable nearby NGOs drop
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
            "SELECT ngo_id, MAX(escalated_rank) AS max_rank FROM offers WHERE listing_id = ?",
            (listing_id,),
        ).fetchall()
        asked_ids_rows = conn.execute(
            "SELECT ngo_id FROM offers WHERE listing_id = ?",
            (listing_id,),
        ).fetchall()
        asked_ids = {int(r["ngo_id"]) for r in asked_ids_rows}
        next_rank = int(asked_rows[0]["max_rank"] or 0) + 1 if asked_rows else 1

    if ngo_id is None:
        candidates = rank_ngos_for_listing(
            quantity=int(listing["quantity"]),
            exclude_ngo_ids=asked_ids,
            db_path=db_path,
        )
        if not candidates:
            return {"created": False, "reason": "No remaining eligible NGOs with sufficient capacity."}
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
            INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, created_at)
            VALUES (?, ?, 'pending', NULL, ?, ?)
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
        "status": "pending",
    }


def respond_to_offer(
    offer_id: int,
    accepted: bool,
    reply_minutes: float = 5.0,
    outcome: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record an NGO accepting, declining, or ignoring a pending offer."""
    with get_connection(db_path) as conn:
        offer = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        if offer is None:
            raise ValueError(f"Offer {offer_id} not found.")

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
        if is_accepted:
            conn.execute(
                "UPDATE listings SET status = 'claimed' WHERE id = ?",
                (offer["listing_id"],),
            )
            # Close any other pending offers for the same listing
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
    }


def escalate_offer(
    listing_id: int,
    timeout_minutes: float = 15.0,
    now: datetime | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Escalate an unanswered offer after the 15-minute window to the next-best NGO."""
    current = now or datetime.now()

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
            return {"escalated": False, "listing_status": "expired", "reason": reason}

        pending = conn.execute(
            "SELECT * FROM offers WHERE listing_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (listing_id,),
        ).fetchone()
        if pending is not None:
            conn.execute(
                "UPDATE offers SET status = 'ignored', reply_minutes = ? WHERE id = ?",
                (float(timeout_minutes), pending["id"]),
            )
            conn.commit()

    next_offer = create_priority_offer(listing_id=listing_id, created_at=current, db_path=db_path)
    if not next_offer.get("created"):
        return {
            "escalated": False,
            "listing_status": "open",
            "reason": next_offer.get("reason", "No further NGOs available."),
        }
    return {"escalated": True, **next_offer}


def mark_delivered(listing_id: int, db_path: str | Path | None = None) -> None:
    """Mark a claimed listing as delivered so it counts toward confirmed impact."""
    with get_connection(db_path) as conn:
        conn.execute("UPDATE listings SET status = 'delivered' WHERE id = ?", (listing_id,))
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
            WHERE weekday = ? AND status != 'refused'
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
    """Aggregate rescued meals, food kg, and CO2e avoided using pitch deck formulas."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS deliveries,
                COALESCE(SUM(quantity), 0) AS meals_delivered
            FROM listings
            WHERE status IN ('claimed', 'delivered')
            """
        ).fetchone()

    deliveries = int(row["deliveries"] or 0)
    meals_delivered = int(row["meals_delivered"] or 0)
    food_rescued_kg = round(meals_delivered * KG_PER_MEAL, 2)
    co2e_avoided_kg = round(food_rescued_kg * CO2E_KG_PER_KG_FOOD, 2)
    return {
        "deliveries": deliveries,
        "meals_delivered": meals_delivered,
        "food_rescued_kg": food_rescued_kg,
        "co2e_avoided_kg": co2e_avoided_kg,
    }


MYSURU_VOLUNTEERS = [
    {"name": "Kiran Kumar", "vehicle": "Two-Wheeler Crate", "area": "Vijayanagar / Gokulam"},
    {"name": "Meena Rao", "vehicle": "Hatchback Car", "area": "Nazarbad / Siddhartha Nagar"},
    {"name": "Arjun Gowda", "vehicle": "Mini Van", "area": "Hebbal / Bannimantap"},
]


def set_ngo_verified(
    ngo_id: int,
    is_verified: bool,
    db_path: str | Path | None = None,
) -> None:
    """Admin action: approve or suspend an NGO's verification status."""
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE ngos SET is_verified = ? WHERE id = ?",
            (1 if is_verified else 0, int(ngo_id)),
        )
        conn.commit()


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
    """Build a chronological live notification feed from recent listings and offer actions."""
    with get_connection(db_path) as conn:
        offer_rows = conn.execute(
            """
            SELECT
                o.id,
                o.status AS offer_status,
                o.escalated_rank,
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

        if ostatus == "accepted" and lstatus == "delivered":
            msg = f"'{food}' reached people in need via {ngo} ({qty} meals)."
            kind = "success"
        elif ostatus == "accepted":
            msg = f"{ngo} claimed '{food}' ({qty} meals) in {r['reply_minutes']:.0f} min."
            kind = "success"
        elif ostatus == "pending":
            msg = f"Priority Offer #{r['escalated_rank']}: waiting on {ngo} for '{food}' ({qty} meals)."
            kind = "info"
        elif ostatus == "declined":
            msg = f"{ngo} declined '{food}' — moved to next-best NGO."
            kind = "warning"
        elif ostatus == "ignored":
            msg = f"No reply from {ngo} in 15 min for '{food}' — auto-escalated."
            kind = "warning"
        else:
            msg = f"Offer to {ngo} for '{food}' expired."
            kind = "warning"

        events.append({"timestamp": dt, "kind": kind, "text": msg})

    return events[:limit]


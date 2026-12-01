"""Deterministic Mysuru seed data for SurplusLink's surplus.db.

Populates 5 verified Mysuru NGOs (with Hope Kitchen at 1.0 km rarely answering so the ML
ranker demotes it below reliable farther NGOs), 2 pending-verification Mysuru NGOs awaiting
admin approval, 6 Mysuru kitchens/caterers, 8 weeks of weekday history including
zero-surplus days, and realistic historical offer trails.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import random

from db import DEFAULT_DB_PATH, VOLUNTEER_DRIVERS, WEEKDAYS, add_ngo, get_connection, init_db

VERIFIED_NGOS = [
    {
        "name": "Hope Kitchen",
        "distance_km": 1.0,
        "capacity": 120,
        "has_vehicle": True,
        "location": "Sayyaji Rao Road, Mysuru",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-4012",
        "documents_note": "Trust Deed verified · FSSAI Handler Permit #4012",
        "accept_prob": 0.12,
        "accept_reply_range": (9.0, 14.0),
    },
    {
        "name": "Annadata Foundation Mysuru",
        "distance_km": 2.4,
        "capacity": 220,
        "has_vehicle": True,
        "location": "Gokulam 3rd Stage, Mysuru",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-1108",
        "documents_note": "80G & Trust Deed verified · FSSAI Cold-Box Permit #1108",
        "accept_prob": 0.90,
        "accept_reply_range": (3.0, 7.0),
    },
    {
        "name": "Mysuru Seva Rasoi",
        "distance_km": 3.1,
        "capacity": 150,
        "has_vehicle": True,
        "location": "Saraswathipuram, Mysuru",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-2345",
        "documents_note": "Society Registration verified · FSSAI Permit #2345",
        "accept_prob": 0.84,
        "accept_reply_range": (4.0, 8.5),
    },
    {
        "name": "Chamundi Aahaar Relief",
        "distance_km": 4.2,
        "capacity": 110,
        "has_vehicle": True,
        "location": "Vijayanagar 2nd Stage, Mysuru",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-3190",
        "documents_note": "Trust Registration verified · Volunteer Fleet Audited",
        "accept_prob": 0.78,
        "accept_reply_range": (5.0, 10.0),
    },
    {
        "name": "Karuna Night Shelter Mysuru",
        "distance_km": 5.0,
        "capacity": 90,
        "has_vehicle": False,
        "location": "Nazarbad, Mysuru",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-5521",
        "documents_note": "Shelter License verified · Volunteer Pickup Required",
        "accept_prob": 0.72,
        "accept_reply_range": (6.5, 11.5),
    },
]

PENDING_NGOS = [
    {
        "name": "Jan Seva Kitchen Kuvempunagar",
        "distance_km": 2.9,
        "capacity": 140,
        "has_vehicle": True,
        "location": "Kuvempunagar, Mysuru",
        "is_verified": False,
        "verification_status": "pending",
        "registration_id": "NGO-MYS-7840",
        "documents_note": "Submitted: Trust Deed, FSSAI Form B, Vehicle RC (Awaiting Admin Review)",
    },
    {
        "name": "Udaan Youth Food Bank Hebbal",
        "distance_km": 6.4,
        "capacity": 100,
        "has_vehicle": False,
        "location": "Hebbal Industrial Area, Mysuru",
        "is_verified": False,
        "verification_status": "pending",
        "registration_id": "NGO-MYS-8192",
        "documents_note": "Submitted: Society Certificate, ID Proof, Volunteer Roster (Awaiting Admin Review)",
    },
]

SAMPLE_DONORS = [
    ("Gokulam Grand Banquet", "Gokulam 3rd Stage, Mysuru"),
    ("Vijayanagar Courtyard Kitchen", "Vijayanagar 2nd Stage, Mysuru"),
    ("Royal Pavilion Event Caterers", "Sayyaji Rao Road, Mysuru"),
    ("Green Leaf Veg Caterers", "Saraswathipuram, Mysuru"),
    ("Vinoba Road Residency Banquet", "Vinoba Road, Mysuru"),
    ("Devaraja Tiffin House", "Devaraja Mohalla, Mysuru"),
]

SAMPLE_FOODS = [
    ("Vegetable Pulao & Kurma", True),
    ("Bisi Bele Bath", True),
    ("Masala Dosa & Sambar", True),
    ("Idli Vada & Coconut Chutney", True),
    ("Paneer Butter Masala & Naan", True),
    ("Curd Rice & Pickle", True),
    ("Dal Tadka & Jeera Rice", True),
    ("Chicken Biryani", False),
    ("Egg Fried Rice & Manchurian", False),
]


def seed_database(
    db_path: str | Path | None = None,
    days: int = 56,
    reset: bool = True,
    seed: int = 42,
) -> dict[str, int]:
    """Initialize and seed surplus.db with Mysuru demo history."""
    rng = random.Random(seed)
    target = init_db(db_path=db_path, reset=reset)

    ngo_ids: dict[str, int] = {}
    ngo_profiles = {item["name"]: item for item in VERIFIED_NGOS}

    for ngo in VERIFIED_NGOS:
        ngo_ids[ngo["name"]] = add_ngo(
            name=ngo["name"],
            distance_km=ngo["distance_km"],
            capacity=ngo["capacity"],
            has_vehicle=ngo["has_vehicle"],
            location=ngo["location"],
            is_verified=True,
            registration_id=ngo["registration_id"],
            documents_note=ngo["documents_note"],
            verification_status="verified",
            db_path=target,
        )

    for ngo in PENDING_NGOS:
        ngo_ids[ngo["name"]] = add_ngo(
            name=ngo["name"],
            distance_km=ngo["distance_km"],
            capacity=ngo["capacity"],
            has_vehicle=ngo["has_vehicle"],
            location=ngo["location"],
            is_verified=False,
            registration_id=ngo["registration_id"],
            documents_note=ngo["documents_note"],
            verification_status="pending",
            db_path=target,
        )

    end_day = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    start_day = end_day - timedelta(days=days - 1)

    listings_count = 0
    offers_count = 0
    zero_surplus_count = 0

    with get_connection(target) as conn:
        for offset in range(days):
            day_dt = start_day + timedelta(days=offset)
            weekday = WEEKDAYS[day_dt.weekday()]
            is_weekend = weekday in ("Friday", "Saturday", "Sunday")

            # Include realistic zero-surplus quiet days (~30% on Mon-Thu, ~10% on weekends)
            zero_prob = 0.10 if is_weekend else 0.30
            if rng.random() < zero_prob:
                cooked_dt = day_dt.replace(hour=21, minute=0, second=0)
                safe_dt = cooked_dt + timedelta(hours=4)
                conn.execute(
                    """
                    INSERT INTO listings (
                        donor_name, location, food_item, quantity, is_veg,
                        weekday, cooked_at, safe_until, status, fssai_confirmed, broadcast_mode
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'zero_surplus', 1, 0)
                    """,
                    (
                        "Daily Summary",
                        "Mysuru — All Zones",
                        "No surplus",
                        0,
                        1,
                        weekday,
                        cooked_dt.isoformat(timespec="seconds"),
                        safe_dt.isoformat(timespec="seconds"),
                    ),
                )
                listings_count += 1
                zero_surplus_count += 1
                continue

            daily_events = 2 if (is_weekend or rng.random() < 0.45) else 1
            for event_idx in range(daily_events):
                donor_name, donor_loc = rng.choice(SAMPLE_DONORS)
                food_item, is_veg = rng.choice(SAMPLE_FOODS)
                if "Veg" in donor_name and not is_veg:
                    food_item, is_veg = "Bisi Bele Bath", True

                hour = rng.choice([14, 15, 20, 21, 22]) if event_idx == 0 else rng.choice([21, 22])
                minute = rng.choice([0, 15, 30, 45])
                cooked_dt = day_dt.replace(hour=hour, minute=minute, second=0)
                safe_hours = rng.choice([3.5, 4.0, 5.0])
                safe_dt = cooked_dt + timedelta(hours=safe_hours)

                base_qty = rng.randint(45, 95) if is_weekend else rng.randint(25, 65)
                cursor = conn.execute(
                    """
                    INSERT INTO listings (
                        donor_name, location, food_item, quantity, is_veg,
                        weekday, cooked_at, safe_until, status, fssai_confirmed, broadcast_mode
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', 1, 0)
                    """,
                    (
                        donor_name,
                        donor_loc,
                        food_item,
                        base_qty,
                        1 if is_veg else 0,
                        weekday,
                        cooked_dt.isoformat(timespec="seconds"),
                        safe_dt.isoformat(timespec="seconds"),
                    ),
                )
                listing_id = int(cursor.lastrowid)
                listings_count += 1

                eligible = [n for n in VERIFIED_NGOS if n["capacity"] >= base_qty]
                eligible.sort(key=lambda n: n["distance_km"])

                if rng.random() < 0.35 and len(eligible) > 1:
                    first = eligible.pop(0)
                    shift = rng.randint(1, len(eligible))
                    eligible = eligible[shift - 1 :] + [first] + eligible[: shift - 1]

                claimed = False
                offer_time = cooked_dt + timedelta(minutes=2)
                for rank, ngo in enumerate(eligible[:3], start=1):
                    profile = ngo_profiles[ngo["name"]]
                    eff_prob = profile["accept_prob"]
                    if hour >= 22 and not profile["has_vehicle"]:
                        eff_prob -= 0.15

                    is_bcast = 1 if rank >= 3 else 0
                    accepted = rng.random() < eff_prob
                    if accepted:
                        reply_min = round(rng.uniform(*profile["accept_reply_range"]), 1)
                        conn.execute(
                            """
                            INSERT INTO offers (
                                listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast, created_at
                            )
                            VALUES (?, ?, 'accepted', ?, ?, ?, ?)
                            """,
                            (
                                listing_id,
                                ngo_ids[ngo["name"]],
                                reply_min,
                                rank,
                                is_bcast,
                                offer_time.isoformat(timespec="seconds"),
                            ),
                        )
                        driver_label = (
                            "NGO Own Vehicle"
                            if profile["has_vehicle"]
                            else f"{rng.choice(VOLUNTEER_DRIVERS)['name']} (Volunteer)"
                        )
                        conn.execute(
                            "UPDATE listings SET status = 'delivered', assigned_driver = ?, broadcast_mode = ? WHERE id = ?",
                            (driver_label, is_bcast, listing_id),
                        )
                        offers_count += 1
                        claimed = True
                        break
                    else:
                        conn.execute(
                            """
                            INSERT INTO offers (
                                listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast, created_at
                            )
                            VALUES (?, ?, 'ignored', 15.0, ?, ?, ?)
                            """,
                            (
                                listing_id,
                                ngo_ids[ngo["name"]],
                                rank,
                                is_bcast,
                                offer_time.isoformat(timespec="seconds"),
                            ),
                        )
                        offers_count += 1
                        offer_time += timedelta(minutes=15)

                if not claimed:
                    conn.execute(
                        "UPDATE listings SET status = 'expired' WHERE id = ?",
                        (listing_id,),
                    )

        conn.commit()

    return {
        "ngos": len(VERIFIED_NGOS) + len(PENDING_NGOS),
        "verified_ngos": len(VERIFIED_NGOS),
        "pending_ngos": len(PENDING_NGOS),
        "listings": listings_count,
        "zero_surplus_days": zero_surplus_count,
        "offers": offers_count,
    }


if __name__ == "__main__":
    summary = seed_database(DEFAULT_DB_PATH, reset=True)
    print(f"Seeded {DEFAULT_DB_PATH.name}: {summary}")

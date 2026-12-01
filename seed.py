"""Deterministic Mysuru seed data for Byte Crew's surplus.db.

Populates 5 realistic Mysuru NGOs (with Hope Kitchen at 1.0 km rarely answering
so the learning/ranking model demotes it below reliable farther NGOs), realistic
Mysuru hotel/caterer donors, 8 weeks of weekday history including zero-surplus
days (preventing upward bias in weekday forecasts), and ~180 historical offers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import random

from db import DEFAULT_DB_PATH, WEEKDAYS, add_ngo, get_connection, init_db

MYSURU_NGOS = [
    {
        "name": "Hope Kitchen",
        "distance_km": 1.0,
        "capacity": 120,
        "has_vehicle": True,
        "location": "Vijayanagar, Mysuru",
        "is_verified": True,
        "accept_prob": 0.12,
        "accept_reply_range": (9.0, 14.0),
    },
    {
        "name": "Akshaya Patra Mysuru",
        "distance_km": 2.4,
        "capacity": 220,
        "has_vehicle": True,
        "location": "Hebbal, Mysuru",
        "is_verified": True,
        "accept_prob": 0.90,
        "accept_reply_range": (3.0, 7.0),
    },
    {
        "name": "Annapoorna Seva Trust",
        "distance_km": 3.1,
        "capacity": 150,
        "has_vehicle": True,
        "location": "Gokulam, Mysuru",
        "is_verified": True,
        "accept_prob": 0.84,
        "accept_reply_range": (4.0, 8.5),
    },
    {
        "name": "Mysuru Hunger Relief",
        "distance_km": 4.2,
        "capacity": 110,
        "has_vehicle": True,
        "location": "Kuvempunagar, Mysuru",
        "is_verified": True,
        "accept_prob": 0.78,
        "accept_reply_range": (5.0, 10.0),
    },
    {
        "name": "Chamundi Care Shelter",
        "distance_km": 5.0,
        "capacity": 90,
        "has_vehicle": False,
        "location": "Nazarbad, Mysuru",
        "is_verified": True,
        "accept_prob": 0.72,
        "accept_reply_range": (6.5, 11.5),
    },
]

MYSURU_DONORS = [
    ("Hotel Pai Vista", "Bannimantap, Mysuru"),
    ("Lalitha Mahal Palace Kitchen", "Siddhartha Nagar, Mysuru"),
    ("Mysuru Palace Event Caterers", "Sayyaji Rao Road, Mysuru"),
    ("Green Leaf Veg Caterers", "Vontikoppal, Mysuru"),
    ("Hotel Siddhartha Banquet", "Nazarbad, Mysuru"),
    ("Ruchi Veg Darshini", "Saraswathipuram, Mysuru"),
]

MYSURU_FOODS = [
    ("Vegetable Pulao & Kurma", True),
    ("Bisi Bele Bath", True),
    ("Masala Dosa Batter & Chutney", True),
    ("Idli Vada & Sambar", True),
    ("Paneer Butter Masala & Naan", True),
    ("Curd Rice & Pickle", True),
    ("Mysuru Pak & Sweets Tray", True),
    ("Chicken Biryani", False),
    ("Egg Fried Rice & Manchurian", False),
]


def seed_database(
    db_path: str | Path | None = None,
    days: int = 56,
    reset: bool = True,
    seed: int = 42,
) -> dict[str, int]:
    """Initialize and seed surplus.db with realistic Mysuru demo history."""
    rng = random.Random(seed)
    target = init_db(db_path=db_path, reset=reset)

    ngo_ids: dict[str, int] = {}
    ngo_profiles = {item["name"]: item for item in MYSURU_NGOS}
    for ngo in MYSURU_NGOS:
        ngo_ids[ngo["name"]] = add_ngo(
            name=ngo["name"],
            distance_km=ngo["distance_km"],
            capacity=ngo["capacity"],
            has_vehicle=ngo["has_vehicle"],
            location=ngo["location"],
            is_verified=ngo["is_verified"],
            db_path=target,
        )

    # Anchor history cleanly across `days` consecutive calendar days ending yesterday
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
                    INSERT INTO listings (donor_name, location, food_item, quantity, is_veg, weekday, cooked_at, safe_until, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'zero_surplus')
                    """,
                    (
                        "Mysuru Daily Summary",
                        "Mysuru",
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

            # Weekend banquets generate 2 surplus events; weekdays generate 1-2
            daily_events = 2 if (is_weekend or rng.random() < 0.45) else 1
            for event_idx in range(daily_events):
                donor_name, donor_loc = rng.choice(MYSURU_DONORS)
                food_item, is_veg = rng.choice(MYSURU_FOODS)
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
                    INSERT INTO listings (donor_name, location, food_item, quantity, is_veg, weekday, cooked_at, safe_until, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open')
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

                # Order candidates starting from distance proximity so Hope Kitchen (1 km) gets tested frequently
                eligible = [n for n in MYSURU_NGOS if n["capacity"] >= base_qty]
                eligible.sort(key=lambda n: n["distance_km"])

                # Rotate occasionally so all NGOs have rich ML training samples across distances & hours
                if rng.random() < 0.35 and len(eligible) > 1:
                    first = eligible.pop(0)
                    shift = rng.randint(1, len(eligible))
                    eligible = eligible[shift - 1 :] + [first] + eligible[: shift - 1]

                claimed = False
                offer_time = cooked_dt + timedelta(minutes=2)
                for rank, ngo in enumerate(eligible[:3], start=1):
                    profile = ngo_profiles[ngo["name"]]
                    # Late-night hours slightly lower acceptance for non-vehicle NGOs
                    eff_prob = profile["accept_prob"]
                    if hour >= 22 and not profile["has_vehicle"]:
                        eff_prob -= 0.15

                    accepted = rng.random() < eff_prob
                    if accepted:
                        reply_min = round(rng.uniform(*profile["accept_reply_range"]), 1)
                        conn.execute(
                            """
                            INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, created_at)
                            VALUES (?, ?, 'accepted', ?, ?, ?)
                            """,
                            (
                                listing_id,
                                ngo_ids[ngo["name"]],
                                reply_min,
                                rank,
                                offer_time.isoformat(timespec="seconds"),
                            ),
                        )
                        conn.execute(
                            "UPDATE listings SET status = 'delivered' WHERE id = ?",
                            (listing_id,),
                        )
                        offers_count += 1
                        claimed = True
                        break
                    else:
                        conn.execute(
                            """
                            INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, created_at)
                            VALUES (?, ?, 'ignored', 15.0, ?, ?)
                            """,
                            (
                                listing_id,
                                ngo_ids[ngo["name"]],
                                rank,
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
        "ngos": len(MYSURU_NGOS),
        "listings": listings_count,
        "zero_surplus_days": zero_surplus_count,
        "offers": offers_count,
    }


if __name__ == "__main__":
    summary = seed_database(DEFAULT_DB_PATH, reset=True)
    print(f"Seeded {DEFAULT_DB_PATH.name}: {summary}")

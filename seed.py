"""Deterministic Mysuru seed data for SurplusLink's surplus.db.

Populates 4-role scrypt-hashed demo accounts (Admin, Donor, NGO, Volunteer Driver),
5 verified Mysuru NGOs (with Hope Kitchen at 1.0 km rarely answering so the ML
ranker demotes it below reliable farther NGOs, and Mysuru Seva Rasoi marked Veg-Only),
2 pending-verification Mysuru NGOs awaiting admin approval, 6 Mysuru kitchens/caterers,
8 weeks of weekday history including zero-surplus days, and realistic historical offer trails.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import random

from db import (
    DEFAULT_DB_PATH,
    VOLUNTEER_DRIVERS,
    WEEKDAYS,
    add_ngo,
    compute_mysuru_distance_km,
    create_or_update_user,
    get_connection,
    init_db,
    normalize_allergens,
    register_pending_account,
    resolve_mysuru_coords,
)
from intake_ai import infer_allergens_from_food

# Demo passcodes used only for local hackathon seeding and 1-click Login Autofill
DEMO_PASSCODES: dict[str, str] = {
    "admin": "admin123",
    "donor": "donor123",
    "ngo": "ngo123",
    "driver": "driver123",
}

VERIFIED_NGOS = [
    {
        "name": "Hope Kitchen",
        "username": "hope_kitchen",
        "distance_km": 1.0,
        "capacity": 120,
        "has_vehicle": True,
        "veg_only": False,
        "location": "Sayyaji Rao Road, Mysuru",
        "contact_phone": "+919845011001",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-4012",
        "documents_note": "Trust Deed verified · FSSAI Handler Permit #4012",
        "accept_prob": 0.12,
        "accept_reply_range": (9.0, 14.0),
    },
    {
        "name": "Annadata Foundation Mysuru",
        "username": "annadata_ngo",
        "distance_km": 2.4,
        "capacity": 220,
        "has_vehicle": True,
        "veg_only": False,
        "location": "Gokulam 3rd Stage, Mysuru",
        "contact_phone": "+919845022002",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-1108",
        "documents_note": "80G & Trust Deed verified · FSSAI Cold-Box Permit #1108",
        "accept_prob": 0.90,
        "accept_reply_range": (3.0, 7.0),
    },
    {
        "name": "Mysuru Seva Rasoi",
        "username": "seva_rasoi",
        "distance_km": 3.1,
        "capacity": 150,
        "has_vehicle": True,
        "veg_only": True,
        "location": "Saraswathipuram, Mysuru",
        "contact_phone": "+919845033003",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-2345",
        "documents_note": "Society Registration verified · FSSAI Permit #2345 · Pure Veg Kitchen",
        "accept_prob": 0.84,
        "accept_reply_range": (4.0, 8.5),
    },
    {
        "name": "Chamundi Aahaar Relief",
        "username": "chamundi_ngo",
        "distance_km": 4.2,
        "capacity": 110,
        "has_vehicle": True,
        "veg_only": False,
        "location": "Vijayanagar 2nd Stage, Mysuru",
        "contact_phone": "+919845044004",
        "is_verified": True,
        "verification_status": "verified",
        "registration_id": "NGO-MYS-3190",
        "documents_note": "Trust Registration verified · Volunteer Fleet Audited",
        "accept_prob": 0.78,
        "accept_reply_range": (5.0, 10.0),
    },
    {
        "name": "Karuna Night Shelter Mysuru",
        "username": "karuna_ngo",
        "distance_km": 5.0,
        "capacity": 90,
        "has_vehicle": False,
        "veg_only": False,
        "location": "Nazarbad, Mysuru",
        "contact_phone": "+919845055005",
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
        "username": "janseva_pending",
        "distance_km": 2.9,
        "capacity": 140,
        "has_vehicle": True,
        "veg_only": True,
        "location": "Kuvempunagar, Mysuru",
        "contact_phone": "+919845066006",
        "is_verified": False,
        "verification_status": "pending",
        "registration_id": "NGO-MYS-7840",
        "documents_note": "Submitted: Trust Deed, FSSAI Form B, Vehicle RC (Awaiting Admin Review)",
    },
    {
        "name": "Udaan Youth Food Bank Hebbal",
        "username": "udaan_pending",
        "distance_km": 6.4,
        "capacity": 100,
        "has_vehicle": False,
        "veg_only": False,
        "location": "Hebbal Industrial Area, Mysuru",
        "contact_phone": "+919845077007",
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

DONOR_USERNAMES: dict[str, str] = {
    "Gokulam Grand Banquet": "gokulam_grand",
    "Vijayanagar Courtyard Kitchen": "vijayanagar_kitchen",
    "Royal Pavilion Event Caterers": "royal_pavilion",
    "Green Leaf Veg Caterers": "green_leaf",
    "Vinoba Road Residency Banquet": "vinoba_banquet",
    "Devaraja Tiffin House": "devaraja_tiffin",
}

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

SAMPLE_NON_PERISHABLES = [
    ("Sealed Rice & Toor Dal Dry Ration Packs", True),
    ("Packaged Whole Wheat Atta & Biscuits", True),
    ("Dry Poha, Rava & Sealed Spice Packets", True),
]


def seed_database(
    db_path: str | Path | None = None,
    days: int = 56,
    reset: bool = True,
    seed: int = 42,
) -> dict[str, int]:
    """Initialize and seed surplus.db with 4-role Mysuru demo accounts and realistic history."""
    rng = random.Random(seed)
    target = init_db(db_path=db_path, reset=reset)

    # Seed Admin account
    users_count = 0
    create_or_update_user(
        username="admin",
        role="admin",
        display_name="Mysuru Ops Coordinator",
        passcode=DEMO_PASSCODES["admin"],
        entity_ref="admin",
        db_path=target,
    )
    users_count += 1

    # Seed Mysuru Donor kitchen accounts
    for donor_name, _ in SAMPLE_DONORS:
        create_or_update_user(
            username=DONOR_USERNAMES[donor_name],
            role="donor",
            display_name=donor_name,
            passcode=DEMO_PASSCODES["donor"],
            entity_ref=donor_name,
            db_path=target,
        )
        users_count += 1

    # Seed Mysuru Volunteer Driver accounts
    for drv in VOLUNTEER_DRIVERS:
        create_or_update_user(
            username=drv["username"],
            role="driver",
            display_name=drv["name"],
            passcode=DEMO_PASSCODES["driver"],
            entity_ref=drv["name"],
            applicant_location=drv["area"],
            vehicle_type=drv["vehicle"],
            vehicle_capacity=drv["capacity_meals"],
            db_path=target,
        )
        users_count += 1

    # Seed 2 realistic pending self-service signups awaiting Admin approval
    register_pending_account(
        username="chamundi_caterers",
        role="donor",
        display_name="Chamundi Hills Event Caterers",
        passcode=DEMO_PASSCODES["donor"],
        location="Yadavagiri, Mysuru",
        notes="FSSAI Catering License #21226090001842 · Daily wedding & banquet surplus",
        db_path=target,
    )
    register_pending_account(
        username="deepak_driver",
        role="driver",
        display_name="Deepak Rao",
        passcode=DEMO_PASSCODES["driver"],
        location="Jayalakshmipuram, Mysuru",
        notes="Evening volunteer (6 PM–11 PM) · Insulated cargo crate verified",
        vehicle_type="Insulated E-Auto Carrier",
        vehicle_capacity=120,
        db_path=target,
    )
    users_count += 2

    ngo_ids: dict[str, int] = {}
    ngo_coords: dict[str, tuple[float, float]] = {}
    ngo_profiles = {item["name"]: item for item in VERIFIED_NGOS}

    for ngo in VERIFIED_NGOS:
        lat, lng = resolve_mysuru_coords(ngo["location"])
        ngo_coords[ngo["name"]] = (lat, lng)
        nid = add_ngo(
            name=ngo["name"],
            distance_km=ngo["distance_km"],
            capacity=ngo["capacity"],
            has_vehicle=ngo["has_vehicle"],
            veg_only=ngo["veg_only"],
            location=ngo["location"],
            latitude=lat,
            longitude=lng,
            is_verified=True,
            registration_id=ngo["registration_id"],
            documents_note=ngo["documents_note"],
            verification_status="verified",
            contact_phone=ngo.get("contact_phone", ""),
            db_path=target,
        )
        ngo_ids[ngo["name"]] = nid
        create_or_update_user(
            username=ngo["username"],
            role="ngo",
            display_name=ngo["name"],
            passcode=DEMO_PASSCODES["ngo"],
            entity_ref=str(nid),
            db_path=target,
        )
        users_count += 1

    for ngo in PENDING_NGOS:
        lat, lng = resolve_mysuru_coords(ngo["location"])
        ngo_coords[ngo["name"]] = (lat, lng)
        nid = add_ngo(
            name=ngo["name"],
            distance_km=ngo["distance_km"],
            capacity=ngo["capacity"],
            has_vehicle=ngo["has_vehicle"],
            veg_only=ngo["veg_only"],
            location=ngo["location"],
            latitude=lat,
            longitude=lng,
            is_verified=False,
            registration_id=ngo["registration_id"],
            documents_note=ngo["documents_note"],
            verification_status="pending",
            contact_phone=ngo.get("contact_phone", ""),
            db_path=target,
        )
        ngo_ids[ngo["name"]] = nid
        create_or_update_user(
            username=ngo["username"],
            role="ngo",
            display_name=ngo["name"],
            passcode=DEMO_PASSCODES["ngo"],
            entity_ref=str(nid),
            db_path=target,
        )
        users_count += 1

    end_day = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    start_day = end_day - timedelta(days=days - 1)

    listings_count = 0
    offers_count = 0
    driver_offers_count = 0
    zero_surplus_count = 0

    with get_connection(target) as conn:
        for offset in range(days):
            day_dt = start_day + timedelta(days=offset)
            weekday = WEEKDAYS[day_dt.weekday()]
            is_weekend = weekday in ("Friday", "Saturday", "Sunday")

            zero_prob = 0.10 if is_weekend else 0.30
            if rng.random() < zero_prob:
                cooked_dt = day_dt.replace(hour=21, minute=0, second=0)
                safe_dt = cooked_dt + timedelta(hours=4)
                z_lat, z_lng = resolve_mysuru_coords("Mysuru — All Zones")
                conn.execute(
                    """
                    INSERT INTO listings (
                        donor_name, location, latitude, longitude, food_item, quantity, is_veg,
                        weekday, cooked_at, safe_until, status, fssai_confirmed, broadcast_mode
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'zero_surplus', 1, 0)
                    """,
                    (
                        "Daily Summary",
                        "Mysuru — All Zones",
                        z_lat,
                        z_lng,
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
                d_lat, d_lng = resolve_mysuru_coords(donor_loc)
                is_dry_batch = rng.random() < 0.12
                if is_dry_batch:
                    food_item, is_veg = rng.choice(SAMPLE_NON_PERISHABLES)
                    perish_type = "non_perishable"
                    urgency_tier = "flexible"
                    safe_hours = float(rng.choice([36.0, 48.0, 72.0]))
                    s_mode, s_temp = "Sealed Dry Goods (Ambient)", None
                else:
                    food_item, is_veg = rng.choice(SAMPLE_FOODS)
                    if "Veg" in donor_name and not is_veg:
                        food_item, is_veg = "Bisi Bele Bath", True
                    perish_type = "perishable"
                    urgency_tier = "standard"
                    safe_hours = float(rng.choice([3.5, 4.0, 5.0]))
                    if "Curd" in food_item:
                        s_mode, s_temp = "Chilled (<5°C)", round(rng.uniform(2.5, 4.5), 1)
                    else:
                        s_mode, s_temp = "Hot Held (>60°C)", round(rng.uniform(63.0, 74.0), 1)

                hour = rng.choice([14, 15, 20, 21, 22]) if event_idx == 0 else rng.choice([21, 22])
                minute = rng.choice([0, 15, 30, 45])
                cooked_dt = day_dt.replace(hour=hour, minute=minute, second=0)
                safe_dt = cooked_dt + timedelta(hours=safe_hours)

                base_qty = rng.randint(45, 95) if is_weekend else rng.randint(25, 65)
                inferred_tags, inferred_note = infer_allergens_from_food(food_item)
                if not inferred_note and not is_dry_batch and rng.random() < 0.15:
                    inferred_note = "Prepared in shared kitchen handling dairy, cashews & mustard"
                allergen_csv, clean_allergen_note = normalize_allergens(inferred_tags, inferred_note)

                cursor = conn.execute(
                    """
                    INSERT INTO listings (
                        donor_name, location, latitude, longitude, food_item, quantity, is_veg,
                        allergens, allergen_notes,
                        weekday, cooked_at, safe_until, status, fssai_confirmed,
                        storage_mode, temperature_c, perishability_type, urgency_tier,
                        ai_suggested_expiry_hours, expiry_approved, broadcast_mode
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?, ?, ?, ?, 1, 0)
                    """,
                    (
                        donor_name,
                        donor_loc,
                        d_lat,
                        d_lng,
                        food_item,
                        base_qty,
                        1 if is_veg else 0,
                        allergen_csv,
                        clean_allergen_note,
                        weekday,
                        cooked_dt.isoformat(timespec="seconds"),
                        safe_dt.isoformat(timespec="seconds"),
                        s_mode,
                        s_temp,
                        perish_type,
                        urgency_tier,
                        safe_hours,
                    ),
                )
                listing_id = int(cursor.lastrowid)
                listings_count += 1

                # Respect capacity and Veg-Only NGO policy in seeded history
                eligible = [
                    n
                    for n in VERIFIED_NGOS
                    if n["capacity"] >= base_qty and (is_veg or not n["veg_only"])
                ]
                eligible.sort(
                    key=lambda n: compute_mysuru_distance_km(
                        d_lat, d_lng, ngo_coords[n["name"]][0], ngo_coords[n["name"]][1]
                    )
                )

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
                        deliv_time = (offer_time + timedelta(minutes=reply_min + 18.0)).isoformat(timespec="seconds")
                        if profile["has_vehicle"]:
                            driver_label = "NGO Own Vehicle"
                            # Also seed occasional volunteer transport backup trails (>48h old) so Driver LR trains live
                            seed_driver_trail = (offset < max(1, days - 2)) and (rng.random() < 0.25)
                        else:
                            driver_label = f"{VOLUNTEER_DRIVERS[-1]['name']} — {VOLUNTEER_DRIVERS[-1]['vehicle']} ({VOLUNTEER_DRIVERS[-1]['area']})"
                            seed_driver_trail = offset < max(1, days - 2)

                        if seed_driver_trail:
                            fit_drivers = [v for v in VOLUNTEER_DRIVERS if v["capacity_meals"] >= base_qty]
                            if not fit_drivers:
                                fit_drivers = list(VOLUNTEER_DRIVERS)
                            fit_with_dist = []
                            for v in fit_drivers:
                                v_lat, v_lng = resolve_mysuru_coords(v["area"])
                                v_dist = compute_mysuru_distance_km(d_lat, d_lng, v_lat, v_lng)
                                fit_with_dist.append((v, v_dist))
                            fit_with_dist.sort(key=lambda item: item[1])
                            if rng.random() < 0.45 and len(fit_with_dist) > 1:
                                shift_d = rng.randint(1, len(fit_with_dist) - 1)
                                fit_with_dist = fit_with_dist[shift_d:] + fit_with_dist[:shift_d]

                            drv_offer_dt = offer_time + timedelta(minutes=reply_min + 1.0)
                            drv_assigned = False
                            for d_rank, (drv_v, v_dist) in enumerate(fit_with_dist, start=1):
                                cap_util = min(1.0, base_qty / max(1.0, float(drv_v["capacity_meals"])))
                                drv_prob = max(
                                    0.32,
                                    min(
                                        0.92,
                                        0.84 - 0.03 * v_dist - (0.12 if hour >= 22 else 0.0) - (0.12 if cap_util > 0.85 else 0.0),
                                    ),
                                )
                                drv_bcast = 1 if d_rank >= 3 else 0
                                drv_acc = rng.random() < drv_prob
                                # Ensure Karuna (non-vehicle NGO) finishes with an accepted volunteer driver on fallback
                                if (not profile["has_vehicle"]) and (d_rank == len(fit_with_dist)) and not drv_assigned:
                                    drv_acc = True
                                if drv_acc:
                                    d_reply = round(rng.uniform(2.5, 9.0), 1)
                                    conn.execute(
                                        """
                                        INSERT INTO driver_offers (
                                            listing_id, driver_username, driver_name, status, reply_minutes,
                                            escalated_rank, is_broadcast, distance_km, exploration_bonus, tie_break_reason, created_at
                                        )
                                        VALUES (?, ?, ?, 'accepted', ?, ?, ?, ?, 0.0, NULL, ?)
                                        """,
                                        (
                                            listing_id,
                                            drv_v["username"],
                                            drv_v["name"],
                                            d_reply,
                                            d_rank,
                                            drv_bcast,
                                            round(float(v_dist), 2),
                                            drv_offer_dt.isoformat(timespec="seconds"),
                                        ),
                                    )
                                    driver_offers_count += 1
                                    driver_label = f"{drv_v['name']} — {drv_v['vehicle']} ({drv_v['area']})"
                                    deliv_time = (drv_offer_dt + timedelta(minutes=d_reply + 16.0)).isoformat(timespec="seconds")
                                    drv_assigned = True
                                    break
                                else:
                                    d_outcome = "declined" if rng.random() < 0.65 else "ignored"
                                    d_reply = round(rng.uniform(3.0, 8.0), 1) if d_outcome == "declined" else 15.0
                                    conn.execute(
                                        """
                                        INSERT INTO driver_offers (
                                            listing_id, driver_username, driver_name, status, reply_minutes,
                                            escalated_rank, is_broadcast, distance_km, exploration_bonus, tie_break_reason, created_at
                                        )
                                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, NULL, ?)
                                        """,
                                        (
                                            listing_id,
                                            drv_v["username"],
                                            drv_v["name"],
                                            d_outcome,
                                            d_reply,
                                            d_rank,
                                            drv_bcast,
                                            round(float(v_dist), 2),
                                            drv_offer_dt.isoformat(timespec="seconds"),
                                        ),
                                    )
                                    driver_offers_count += 1
                                    drv_offer_dt += timedelta(minutes=15 if d_outcome == "ignored" else 4)
                        elif not profile["has_vehicle"]:
                            fit_drivers = [v for v in VOLUNTEER_DRIVERS if v["capacity_meals"] >= base_qty]
                            chosen_v = rng.choice(fit_drivers or VOLUNTEER_DRIVERS)
                            driver_label = f"{chosen_v['name']} — {chosen_v['vehicle']} ({chosen_v['area']})"

                        conn.execute(
                            "UPDATE listings SET status = 'delivered', assigned_driver = ?, broadcast_mode = ?, delivered_at = ? WHERE id = ?",
                            (driver_label, is_bcast, deliv_time, listing_id),
                        )
                        conn.execute(
                            "UPDATE ngos SET last_received_at = ? WHERE id = ?",
                            (deliv_time, ngo_ids[ngo["name"]]),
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
        "users": users_count,
        "ngos": len(VERIFIED_NGOS) + len(PENDING_NGOS),
        "verified_ngos": len(VERIFIED_NGOS),
        "pending_ngos": len(PENDING_NGOS),
        "listings": listings_count,
        "zero_surplus_days": zero_surplus_count,
        "offers": offers_count,
        "driver_offers": driver_offers_count,
    }


if __name__ == "__main__":
    summary = seed_database(DEFAULT_DB_PATH, reset=True)
    print(f"Seeded {DEFAULT_DB_PATH.name}: {summary}")

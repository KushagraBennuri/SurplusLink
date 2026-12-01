"""Automated checks for SurplusLink SQLite core, safety gate, radius filter, broadcast escalation, and forecast bias fix."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db import (
    add_ngo,
    create_listing,
    create_priority_offer,
    escalate_offer,
    expire_stale_listings,
    get_connection,
    get_donations_audit_log,
    get_impact_summary,
    get_ngo_stats,
    get_ngos,
    get_weekday_surplus_average,
    init_db,
    mark_delivered,
    rank_ngos_for_listing,
    respond_to_offer,
    set_ngo_verification_status,
)
from intake_ai import parse_surplus_intake
from seed import seed_database


def _make_seeded_db(tmp_dir: Path) -> Path:
    db_path = tmp_dir / "test_surplus.db"
    seed_database(db_path=db_path, reset=True)
    return db_path


def test_schema_and_seed_integrity() -> None:
    """Verify the 3 SQLite tables, 5 verified + 2 pending NGOs, and Hope Kitchen low historical acceptance."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        with get_connection(db_path) as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        assert {"ngos", "listings", "offers"}.issubset(tables)

        verified_ngos = get_ngos(verified_only=True, db_path=db_path)
        all_ngos = get_ngos(verified_only=False, db_path=db_path)
        assert len(verified_ngos) == 5
        assert len(all_ngos) == 7

        # Verify zero legacy city coupling
        for ngo in all_ngos:
            assert "mysuru" not in ngo["name"].lower()
            assert "mysuru" not in ngo["location"].lower()

        stats = {item["name"]: item for item in get_ngo_stats(db_path=db_path)}
        hope = stats["Hope Kitchen"]
        annadata = stats["Annadata Foundation"]

        assert hope["distance_km"] == 1.0
        assert hope["raw_acceptance_rate"] < 0.25
        assert annadata["raw_acceptance_rate"] > 0.70


def test_safety_check_refuses_unsafe_or_unattested_food() -> None:
    """Verify listings past safe-until or without FSSAI attestation are refused."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 21, 0, 0)
        expired_cooked_time = now - timedelta(hours=5)

        result = create_listing(
            donor_name="Grand Spice Banquet",
            location="Indiranagar Sector",
            food_item="Vegetable Pulao",
            quantity=40,
            is_veg=True,
            cooked_at=expired_cooked_time,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        assert result["accepted"] is False
        assert result["status"] == "refused"

        no_fssai = create_listing(
            donor_name="Grand Spice Banquet",
            location="Indiranagar Sector",
            food_item="Vegetable Pulao",
            quantity=40,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            fssai_confirmed=False,
            now=now,
            db_path=db_path,
        )
        assert no_fssai["accepted"] is False
        assert no_fssai["status"] == "refused"

        try:
            create_priority_offer(listing_id=result["listing_id"], db_path=db_path)
            assert False, "Expected ValueError when creating an offer for a refused listing"
        except ValueError:
            pass


def test_ranking_demotes_unreliable_nearby_ngo_and_respects_radius() -> None:
    """Verify Hope Kitchen (1 km) is demoted and radius filtering excludes distant NGOs."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        ranked = rank_ngos_for_listing(quantity=40, max_distance_km=10.0, db_path=db_path)
        names_in_order = [item["name"] for item in ranked]

        assert "Hope Kitchen" in names_in_order
        assert "Annadata Foundation" in names_in_order
        assert names_in_order.index("Annadata Foundation") < names_in_order.index("Hope Kitchen")
        assert names_in_order.index("Seva Rasoi Collective") < names_in_order.index("Hope Kitchen")

        tight_radius = rank_ngos_for_listing(quantity=40, max_distance_km=3.0, db_path=db_path)
        assert all(item["distance_km"] <= 3.0 for item in tight_radius)
        assert len(tight_radius) < len(ranked)


def test_two_stage_escalation_broadcast_claim_and_audit_log() -> None:
    """Verify Priority #1 -> Priority #2 -> Broadcast to All -> Claim -> Delivery Audit Log."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        listing = create_listing(
            donor_name="Saffron Courtyard Kitchen",
            location="Central Ring Road",
            food_item="Bisi Bele Bath",
            quantity=50,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        assert listing["accepted"] is True

        # Round 1: Priority Offer #1
        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)
        assert offer1["created"] is True
        assert offer1["escalated_rank"] == 1

        # Timeout #1 -> Priority Offer #2
        esc1 = escalate_offer(
            listing_id=listing["listing_id"],
            timeout_minutes=15.0,
            now=now + timedelta(minutes=15),
            db_path=db_path,
        )
        assert esc1["escalated"] is True
        assert esc1["broadcasted"] is False
        assert esc1["escalated_rank"] == 2
        assert esc1["ngo_id"] != offer1["ngo_id"]

        # Timeout #2 -> Broadcast to all remaining eligible NGOs
        esc2 = escalate_offer(
            listing_id=listing["listing_id"],
            timeout_minutes=15.0,
            now=now + timedelta(minutes=30),
            db_path=db_path,
        )
        assert esc2["escalated"] is True
        assert esc2["broadcasted"] is True
        assert len(esc2["offers"]) >= 2

        # One NGO in broadcast pool claims; sibling broadcast offers expire
        claimed_offer_id = esc2["offers"][0]["offer_id"]
        claimed = respond_to_offer(
            offer_id=claimed_offer_id,
            accepted=True,
            reply_minutes=3.0,
            db_path=db_path,
        )
        assert claimed["offer_status"] == "accepted"
        assert claimed["listing_status"] == "claimed"

        mark_delivered(
            listing["listing_id"],
            assigned_driver="Meera Nair — Hatchback Carrier",
            db_path=db_path,
        )

        audit = get_donations_audit_log(db_path=db_path)
        entry = next(r for r in audit if r["id"] == listing["listing_id"])
        assert entry["status"] == "delivered"
        assert entry["assigned_driver"] == "Meera Nair — Hatchback Carrier"
        assert entry["fssai_confirmed"] == 1

        impact = get_impact_summary(db_path=db_path)
        assert impact["avg_time_to_claim_min"] > 0
        assert 0.0 <= impact["rescued_before_expiry_pct"] <= 100.0


def test_admin_approval_and_expire_stale() -> None:
    """Verify pending NGO cannot match until approved, and expired listings close offers."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        all_ngos = get_ngos(verified_only=False, db_path=db_path)
        pending = next(n for n in all_ngos if n["verification_status"] == "pending")
        ranked_before = {r["ngo_id"] for r in rank_ngos_for_listing(quantity=40, db_path=db_path)}
        assert pending["id"] not in ranked_before

        set_ngo_verification_status(pending["id"], "verified", db_path=db_path)
        ranked_after = {r["ngo_id"] for r in rank_ngos_for_listing(quantity=40, db_path=db_path)}
        assert pending["id"] in ranked_after

        now = datetime(2026, 11, 30, 19, 0, 0)
        stale = create_listing(
            donor_name="South Coast Tiffin House",
            location="Old Town Market",
            food_item="Idli Vada",
            quantity=30,
            is_veg=True,
            cooked_at=now,
            safe_hours=2.0,
            now=now,
            db_path=db_path,
        )
        create_priority_offer(listing_id=stale["listing_id"], created_at=now, db_path=db_path)
        expired_count = expire_stale_listings(now=now + timedelta(hours=3), db_path=db_path)
        assert expired_count == 1


def test_same_weekday_average_and_offline_intake() -> None:
    """Verify same-weekday averaging counts zero-surplus days and offline intake parses accurately."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = init_db(Path(tmp) / "bias_check.db", reset=True)
        add_ngo("Test NGO", distance_km=2.0, capacity=100, db_path=db_path)

        with get_connection(db_path) as conn:
            conn.execute(
                """
                INSERT INTO listings (donor_name, location, food_item, quantity, is_veg, weekday, cooked_at, safe_until, status)
                VALUES
                    ('Donor A', 'Zone A', 'Pulao', 60, 1, 'Monday', '2026-11-09T20:00:00', '2026-11-10T00:00:00', 'delivered'),
                    ('Summary', 'All Zones', 'No surplus', 0, 1, 'Monday', '2026-11-16T21:00:00', '2026-11-17T01:00:00', 'zero_surplus'),
                    ('Donor B', 'Zone B', 'Dosa', 30, 1, 'Monday', '2026-11-23T20:00:00', '2026-11-24T00:00:00', 'delivered')
                """
            )
            conn.commit()

        avg_info = get_weekday_surplus_average("Monday", db_path=db_path)
        assert avg_info["total_days"] == 3
        assert avg_info["zero_surplus_days"] == 1
        assert avg_info["avg_meals"] == 30.0

    parsed = parse_surplus_intake("30 boxes of veg biryani ready now")
    assert parsed["ok"] is True
    assert parsed["quantity"] == 30
    assert parsed["is_veg"] is True


if __name__ == "__main__":
    tests = [
        test_schema_and_seed_integrity,
        test_safety_check_refuses_unsafe_or_unattested_food,
        test_ranking_demotes_unreliable_nearby_ngo_and_respects_radius,
        test_two_stage_escalation_broadcast_claim_and_audit_log,
        test_admin_approval_and_expire_stale,
        test_same_weekday_average_and_offline_intake,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} core checks passed.")

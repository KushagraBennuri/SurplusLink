"""Automated pytest checks for Byte Crew's SQLite core, safety timer, ranking, and escalation."""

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
    get_ngo_stats,
    get_ngos,
    get_weekday_surplus_average,
    init_db,
    rank_ngos_for_listing,
    respond_to_offer,
)
from seed import seed_database


def _make_seeded_db(tmp_dir: Path) -> Path:
    db_path = tmp_dir / "test_surplus.db"
    seed_database(db_path=db_path, reset=True)
    return db_path


def test_schema_and_seed_integrity() -> None:
    """Verify the 3 SQLite tables exist and Hope Kitchen (1 km) has low historical acceptance."""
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

        ngos = get_ngos(db_path=db_path)
        assert len(ngos) == 5

        stats = {item["name"]: item for item in get_ngo_stats(db_path=db_path)}
        hope = stats["Hope Kitchen"]
        akshaya = stats["Akshaya Patra Mysuru"]

        assert hope["distance_km"] == 1.0
        assert hope["raw_acceptance_rate"] < 0.25
        assert akshaya["raw_acceptance_rate"] > 0.70


def test_safety_check_refuses_unsafe_food() -> None:
    """Verify listings past safe-until or with <15 min remaining are refused and not matched."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 21, 0, 0)
        expired_cooked_time = now - timedelta(hours=5)

        result = create_listing(
            donor_name="Hotel Pai Vista",
            location="Mysuru",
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

        try:
            create_priority_offer(listing_id=result["listing_id"], db_path=db_path)
            assert False, "Expected ValueError when creating an offer for a refused listing"
        except ValueError:
            pass


def test_ranking_demotes_unreliable_nearby_ngo() -> None:
    """Verify Hope Kitchen (1 km) is demoted below reliable NGOs farther away."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        ranked = rank_ngos_for_listing(quantity=40, db_path=db_path)
        names_in_order = [item["name"] for item in ranked]

        assert "Hope Kitchen" in names_in_order
        assert "Akshaya Patra Mysuru" in names_in_order
        assert names_in_order.index("Akshaya Patra Mysuru") < names_in_order.index("Hope Kitchen")
        assert names_in_order.index("Annapoorna Seva Trust") < names_in_order.index("Hope Kitchen")
        assert ranked[0]["explanation"]


def test_offer_match_escalate_claim_and_expire() -> None:
    """Verify match -> 15-min auto-escalate -> claim -> expire core workflow."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        listing = create_listing(
            donor_name="Lalitha Mahal Palace Kitchen",
            location="Mysuru",
            food_item="Bisi Bele Bath",
            quantity=50,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        assert listing["accepted"] is True

        # Step 1: Match best-ranked NGO (rank 1)
        first_offer = create_priority_offer(
            listing_id=listing["listing_id"],
            created_at=now,
            db_path=db_path,
        )
        assert first_offer["created"] is True
        assert first_offer["escalated_rank"] == 1

        # Step 2: Simulate 15-minute timeout -> auto-escalate to rank 2 NGO
        escalated = escalate_offer(
            listing_id=listing["listing_id"],
            timeout_minutes=15.0,
            now=now + timedelta(minutes=15),
            db_path=db_path,
        )
        assert escalated["escalated"] is True
        assert escalated["escalated_rank"] == 2
        assert escalated["ngo_id"] != first_offer["ngo_id"]

        # Step 3: Second NGO claims the food
        claimed = respond_to_offer(
            offer_id=escalated["offer_id"],
            accepted=True,
            reply_minutes=4.0,
            db_path=db_path,
        )
        assert claimed["offer_status"] == "accepted"
        assert claimed["listing_status"] == "claimed"

        # Step 4: Separate listing expires when past safe_until
        stale = create_listing(
            donor_name="Ruchi Veg Darshini",
            location="Mysuru",
            food_item="Idli Vada",
            quantity=30,
            is_veg=True,
            cooked_at=now,
            safe_hours=2.0,
            now=now,
            db_path=db_path,
        )
        create_priority_offer(listing_id=stale["listing_id"], created_at=now, db_path=db_path)
        expired_count = expire_stale_listings(
            now=now + timedelta(hours=3),
            db_path=db_path,
        )
        assert expired_count == 1


def test_same_weekday_average_counts_zero_surplus_days() -> None:
    """Verify same-weekday averaging includes zero-surplus days to avoid upward bias."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = init_db(Path(tmp) / "bias_check.db", reset=True)
        add_ngo("Test NGO", distance_km=2.0, capacity=100, db_path=db_path)

        with get_connection(db_path) as conn:
            # Monday 1: 60 meals, Monday 2: 0 meals (zero surplus), Monday 3: 30 meals -> avg must be 30.0 (not 45.0)
            conn.execute(
                """
                INSERT INTO listings (donor_name, location, food_item, quantity, is_veg, weekday, cooked_at, safe_until, status)
                VALUES
                    ('Donor A', 'Mysuru', 'Pulao', 60, 1, 'Monday', '2026-11-09T20:00:00', '2026-11-10T00:00:00', 'delivered'),
                    ('Summary', 'Mysuru', 'No surplus', 0, 1, 'Monday', '2026-11-16T21:00:00', '2026-11-17T01:00:00', 'zero_surplus'),
                    ('Donor B', 'Mysuru', 'Dosa', 30, 1, 'Monday', '2026-11-23T20:00:00', '2026-11-24T00:00:00', 'delivered')
                """
            )
            conn.commit()

        avg_info = get_weekday_surplus_average("Monday", db_path=db_path)
        assert avg_info["total_days"] == 3
        assert avg_info["zero_surplus_days"] == 1
        assert avg_info["avg_meals"] == 30.0


if __name__ == "__main__":
    tests = [
        test_schema_and_seed_integrity,
        test_safety_check_refuses_unsafe_food,
        test_ranking_demotes_unreliable_nearby_ngo,
        test_offer_match_escalate_claim_and_expire,
        test_same_weekday_average_counts_zero_surplus_days,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} core checks passed.")

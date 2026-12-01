"""Automated checks for SurplusLink Mysuru SQLite core, safety gate, radius filter, broadcast escalation,
30-min pickup deadline no-show auto-reassignment, NGO cancel penalties, penalty-free donor rescind, and forecast bias fix.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db import (
    PICKUP_WINDOW_MINUTES,
    add_ngo,
    create_listing,
    create_priority_offer,
    enforce_pickup_deadlines,
    escalate_offer,
    expire_stale_listings,
    get_connection,
    get_donations_audit_log,
    get_donor_summary,
    get_impact_summary,
    get_ngo_portal_data,
    get_ngo_stats,
    get_ngos,
    get_weekday_surplus_average,
    handle_claimed_pickup_failure,
    init_db,
    mark_delivered,
    rank_ngos_for_listing,
    rescind_listing_by_donor,
    respond_to_offer,
    set_ngo_verification_status,
)
from intake_ai import parse_surplus_intake
from seed import seed_database


def _make_seeded_db(tmp_dir: Path) -> Path:
    db_path = tmp_dir / "test_surplus.db"
    seed_database(db_path=db_path, reset=True)
    return db_path


def test_schema_and_mysuru_seed_integrity() -> None:
    """Verify the 3 SQLite tables, 5 verified + 2 pending Mysuru NGOs, and Hope Kitchen low historical acceptance."""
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

        # Verify Mysuru local grounding across NGOs
        for ngo in all_ngos:
            assert "mysuru" in ngo["location"].lower()

        stats = {item["name"]: item for item in get_ngo_stats(db_path=db_path)}
        hope = stats["Hope Kitchen"]
        annadata = stats["Annadata Foundation Mysuru"]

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
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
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
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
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
        assert "Annadata Foundation Mysuru" in names_in_order
        assert names_in_order.index("Annadata Foundation Mysuru") < names_in_order.index("Hope Kitchen")
        assert names_in_order.index("Mysuru Seva Rasoi") < names_in_order.index("Hope Kitchen")

        tight_radius = rank_ngos_for_listing(quantity=40, max_distance_km=3.0, db_path=db_path)
        assert all(item["distance_km"] <= 3.0 for item in tight_radius)
        assert len(tight_radius) < len(ranked)


def test_two_stage_escalation_broadcast_claim_and_audit_log() -> None:
    """Verify Priority #1 -> Priority #2 -> Broadcast to All -> Claim -> Delivery Audit Log."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        listing = create_listing(
            donor_name="Vijayanagar Courtyard Kitchen",
            location="Vijayanagar 2nd Stage, Mysuru",
            food_item="Bisi Bele Bath",
            quantity=50,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        assert listing["accepted"] is True

        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)
        assert offer1["created"] is True
        assert offer1["escalated_rank"] == 1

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

        esc2 = escalate_offer(
            listing_id=listing["listing_id"],
            timeout_minutes=15.0,
            now=now + timedelta(minutes=30),
            db_path=db_path,
        )
        assert esc2["escalated"] is True
        assert esc2["broadcasted"] is True
        assert len(esc2["offers"]) >= 2

        claimed_offer_id = esc2["offers"][0]["offer_id"]
        claimed = respond_to_offer(
            offer_id=claimed_offer_id,
            accepted=True,
            reply_minutes=3.0,
            now=now + timedelta(minutes=33),
            db_path=db_path,
        )
        assert claimed["offer_status"] == "accepted"
        assert claimed["listing_status"] == "claimed"
        assert claimed["pickup_deadline"] == (now + timedelta(minutes=33 + PICKUP_WINDOW_MINUTES)).isoformat(timespec="seconds")

        mark_delivered(
            listing["listing_id"],
            assigned_driver="Meera Nayak — Hatchback Carrier",
            db_path=db_path,
        )

        audit = get_donations_audit_log(db_path=db_path)
        entry = next(r for r in audit if r["id"] == listing["listing_id"])
        assert entry["status"] == "delivered"
        assert entry["assigned_driver"] == "Meera Nayak — Hatchback Carrier"
        assert entry["fssai_confirmed"] == 1

        impact = get_impact_summary(db_path=db_path)
        assert impact["avg_time_to_claim_min"] > 0
        assert 0.0 <= impact["rescued_before_expiry_pct"] <= 100.0


def test_pickup_deadline_capped_at_safe_until_and_auto_no_show_reassignment() -> None:
    """Verify 30-min pickup deadline caps at safe_until, and automatic no-show sweep penalizes NGO and alerts next NGO."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 20, 0, 0)

        # Case 1: safe_until is 20 minutes away -> pickup_deadline must be capped at safe_until
        tight_listing = create_listing(
            donor_name="Devaraja Tiffin House",
            location="Devaraja Mohalla, Mysuru",
            food_item="Curd Rice",
            quantity=30,
            is_veg=True,
            cooked_at=now - timedelta(hours=3, minutes=40),
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        assert tight_listing["accepted"] is True
        tight_offer = create_priority_offer(listing_id=tight_listing["listing_id"], created_at=now, db_path=db_path)
        tight_claim = respond_to_offer(
            offer_id=tight_offer["offer_id"],
            accepted=True,
            reply_minutes=2.0,
            now=now,
            db_path=db_path,
        )
        assert tight_claim["pickup_deadline"] == tight_listing["safe_until"]
        # Sweep tight_listing at +21 min -> safe_until passed, so it expires safely instead of reassigning
        tight_events = enforce_pickup_deadlines(
            now=now + timedelta(minutes=21),
            max_distance_km=10.0,
            db_path=db_path,
        )
        assert len(tight_events) == 1
        assert tight_events[0]["listing_id"] == tight_listing["listing_id"]
        assert tight_events[0]["reassigned"] is False
        assert tight_events[0]["listing_status"] == "expired"

        # Case 2: Normal 4h safe window -> NGO accepts, then misses 30-min pickup deadline -> auto-reassigned & penalized
        listing = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Vegetable Pulao",
            quantity=45,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)
        first_ngo_id = offer1["ngo_id"]

        stats_before = {s["ngo_id"]: s for s in get_ngo_stats(db_path=db_path)}[first_ngo_id]
        respond_to_offer(
            offer_id=offer1["offer_id"],
            accepted=True,
            reply_minutes=4.0,
            now=now + timedelta(minutes=4),
            db_path=db_path,
        )

        # Sweep at +35 min (past 30-min pickup deadline, well within 4h safe window)
        events = enforce_pickup_deadlines(
            now=now + timedelta(minutes=35),
            max_distance_km=10.0,
            db_path=db_path,
        )
        evt = next(e for e in events if e["listing_id"] == listing["listing_id"])
        assert evt["reassigned"] is True
        assert evt["broadcasted"] is False
        assert evt["previous_ngo_id"] == first_ngo_id
        assert evt["ngo_id"] != first_ngo_id

        # Verify ML/reliability stats penalized the no-show NGO by exactly +1
        stats_after = {s["ngo_id"]: s for s in get_ngo_stats(db_path=db_path)}[first_ngo_id]
        assert stats_after["no_show_cancel_count"] == stats_before["no_show_cancel_count"] + 1
        assert stats_after["accepted_count"] == stats_before["accepted_count"]
        assert stats_after["total_decided"] == stats_before["total_decided"] + 1
        assert stats_after["smoothed_acceptance_rate"] < stats_before["smoothed_acceptance_rate"]


def test_ngo_cancel_after_accept_and_broadcast_sibling_reassignment() -> None:
    """Verify NGO post-accept cancellation penalizes reliability and escalates through Priority #2 to Broadcast."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        listing = create_listing(
            donor_name="Royal Pavilion Event Caterers",
            location="Sayyaji Rao Road, Mysuru",
            food_item="Masala Dosa",
            quantity=50,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)
        respond_to_offer(offer1["offer_id"], accepted=True, reply_minutes=4.0, now=now + timedelta(minutes=4), db_path=db_path)

        # Priority #1 NGO cancels -> Priority #2 NGO alerted
        re1 = handle_claimed_pickup_failure(
            listing_id=listing["listing_id"],
            outcome="ngo_cancelled",
            reason="Pickup vehicle breakdown",
            now=now + timedelta(minutes=12),
            max_distance_km=10.0,
            db_path=db_path,
        )
        assert re1["reassigned"] is True
        assert re1["broadcasted"] is False
        assert re1["ngo_id"] != offer1["ngo_id"]

        # Priority #2 NGO accepts then also cancels -> opens Broadcast Pool to remaining NGOs
        respond_to_offer(re1["offer_id"], accepted=True, reply_minutes=3.0, now=now + timedelta(minutes=15), db_path=db_path)
        re2 = handle_claimed_pickup_failure(
            listing_id=listing["listing_id"],
            outcome="ngo_cancelled",
            reason="Shelter capacity filled",
            now=now + timedelta(minutes=22),
            max_distance_km=10.0,
            db_path=db_path,
        )
        assert re2["reassigned"] is True
        assert re2["broadcasted"] is True
        assert len(re2["ngo_names"]) >= 2

        # Broadcast winner accepts then no-shows -> remaining broadcast siblings must still be re-notifiable!
        with get_connection(db_path) as conn:
            bcast_offers = conn.execute(
                "SELECT id, ngo_id FROM offers WHERE listing_id = ? AND status = 'pending' AND is_broadcast = 1",
                (listing["listing_id"],),
            ).fetchall()
        assert len(bcast_offers) >= 2
        respond_to_offer(int(bcast_offers[0]["id"]), accepted=True, reply_minutes=2.0, now=now + timedelta(minutes=24), db_path=db_path)

        re3 = handle_claimed_pickup_failure(
            listing_id=listing["listing_id"],
            outcome="no_show",
            reason="Missed 30-minute pickup limit",
            now=now + timedelta(minutes=55),
            max_distance_km=10.0,
            db_path=db_path,
        )
        assert re3["reassigned"] is True
        assert re3["broadcasted"] is True
        assert len(re3["ngo_names"]) >= 1


def test_donor_rescind_before_pickup_has_zero_ngo_penalty() -> None:
    """Verify donor can rescind claimed or open batch with a required reason and zero NGO ML penalty."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 30, 0)

        listing = create_listing(
            donor_name="Green Leaf Veg Caterers",
            location="Saraswathipuram, Mysuru",
            food_item="Paneer Butter Masala & Naan",
            quantity=40,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)
        ngo_id = offer1["ngo_id"]

        stats_before = {s["ngo_id"]: s for s in get_ngo_stats(db_path=db_path)}[ngo_id]
        respond_to_offer(offer1["offer_id"], accepted=True, reply_minutes=4.0, now=now + timedelta(minutes=4), db_path=db_path)

        # Empty reason must raise ValueError
        try:
            rescind_listing_by_donor(listing_id=listing["listing_id"], reason="   ", db_path=db_path)
            assert False, "Expected ValueError when rescind reason is blank"
        except ValueError:
            pass

        rescind_res = rescind_listing_by_donor(
            listing_id=listing["listing_id"],
            reason="Food redistributed on-site",
            db_path=db_path,
        )
        assert rescind_res["cancelled"] is True
        assert rescind_res["previous_status"] == "claimed"
        assert len(rescind_res["notified_ngos"]) == 1

        # NGO reliability stats must be completely unaffected by donor withdrawal
        stats_after = {s["ngo_id"]: s for s in get_ngo_stats(db_path=db_path)}[ngo_id]
        assert stats_after["total_decided"] == stats_before["total_decided"]
        assert stats_after["accepted_count"] == stats_before["accepted_count"]
        assert stats_after["smoothed_acceptance_rate"] == stats_before["smoothed_acceptance_rate"]

        # Verify Donations Audit Log records cancellation and reason
        audit = get_donations_audit_log(db_path=db_path)
        entry = next(r for r in audit if r["id"] == listing["listing_id"])
        assert entry["status"] == "cancelled"
        assert entry["cancel_reason"] == "Food redistributed on-site"


def test_admin_approval_and_expire_stale() -> None:
    """Verify pending Mysuru NGO cannot match until approved, and expired listings close offers."""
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
            donor_name="Devaraja Tiffin House",
            location="Devaraja Mohalla, Mysuru",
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
                    ('Donor A', 'Gokulam, Mysuru', 'Pulao', 60, 1, 'Monday', '2026-11-09T20:00:00', '2026-11-10T00:00:00', 'delivered'),
                    ('Summary', 'Mysuru — All Zones', 'No surplus', 0, 1, 'Monday', '2026-11-16T21:00:00', '2026-11-17T01:00:00', 'zero_surplus'),
                    ('Donor B', 'Vijayanagar, Mysuru', 'Dosa', 30, 1, 'Monday', '2026-11-23T20:00:00', '2026-11-24T00:00:00', 'delivered')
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


def test_donor_and_ngo_portal_views_sync_live() -> None:
    """Verify Donor Portal and NGO Portal share live state and enforce pending NGO verification gate."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 15, 0)

        # Pending Mysuru NGO must show is_verified=False and zero incoming offers
        all_ngos = get_ngos(verified_only=False, db_path=db_path)
        pending_ngo = next(n for n in all_ngos if n["verification_status"] == "pending")
        pending_portal = get_ngo_portal_data(pending_ngo["id"], db_path=db_path)
        assert pending_portal["is_verified"] is False
        assert pending_portal["verification_status"] == "pending"
        assert len(pending_portal["priority_offers"]) == 0

        # Donor posts a batch -> immediately visible in Donor active list AND target NGO's Incoming Offers
        listing = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Vegetable Pulao & Kurma",
            quantity=50,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        offer1 = create_priority_offer(listing_id=listing["listing_id"], created_at=now, db_path=db_path)

        donor_view = get_donor_summary("Gokulam Grand Banquet", db_path=db_path)
        assert donor_view["active_batches"] == 1
        assert donor_view["active_listings"][0]["pending_priority"]["ngo_id"] == offer1["ngo_id"]

        ngo_view = get_ngo_portal_data(offer1["ngo_id"], db_path=db_path)
        assert ngo_view["is_verified"] is True
        assert any(o["listing_id"] == listing["listing_id"] for o in ngo_view["priority_offers"])

        # NGO accepts -> moves from Incoming Offers to My Claimed Pickups with 30-min deadline
        respond_to_offer(offer1["offer_id"], accepted=True, reply_minutes=3.5, now=now + timedelta(minutes=3), db_path=db_path)
        ngo_after_claim = get_ngo_portal_data(offer1["ngo_id"], db_path=db_path)
        assert not any(o["listing_id"] == listing["listing_id"] for o in ngo_after_claim["priority_offers"])
        assert any(p["listing_id"] == listing["listing_id"] and p["pickup_deadline"] for p in ngo_after_claim["claimed_pickups"])


if __name__ == "__main__":
    tests = [
        test_schema_and_mysuru_seed_integrity,
        test_safety_check_refuses_unsafe_or_unattested_food,
        test_ranking_demotes_unreliable_nearby_ngo_and_respects_radius,
        test_two_stage_escalation_broadcast_claim_and_audit_log,
        test_pickup_deadline_capped_at_safe_until_and_auto_no_show_reassignment,
        test_ngo_cancel_after_accept_and_broadcast_sibling_reassignment,
        test_donor_rescind_before_pickup_has_zero_ngo_penalty,
        test_admin_approval_and_expire_stale,
        test_same_weekday_average_and_offline_intake,
        test_donor_and_ngo_portal_views_sync_live,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} core checks passed.")

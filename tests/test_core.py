"""Automated checks for SurplusLink Mysuru SQLite core, 4-role scrypt auth, Admin NGO CRUD,
dynamic Mysuru Haversine distance, Veg-Only dietary filtering, 4-digit Handover PINs,
volunteer driver capacity & busy locks, OpenStreetMap safe HTML output, and broadcast/no-show flows.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db import (
    PICKUP_WINDOW_MINUTES,
    add_ngo,
    apply_deterministic_tie_breaker,
    assign_pickup_driver,
    authenticate_user,
    authenticate_user_detailed,
    build_audit_csv,
    build_fssai_handover_certificate_html,
    build_whatsapp_dispatch_url,
    compute_mysuru_distance_km,
    compute_ucb_exploration_bonus,
    create_and_dispatch_surplus,
    create_listing,
    create_ngo_with_account,
    create_priority_offer,
    enforce_pickup_deadlines,
    escalate_offer,
    expire_stale_listings,
    get_cold_start_alpha,
    get_connection,
    get_database_engine_info,
    get_demo_accounts,
    get_donations_audit_log,
    get_donor_summary,
    get_driver_portal_data,
    get_impact_leaderboards,
    get_impact_summary,
    get_map_overlay_data,
    get_ngo_portal_data,
    get_ngo_stats,
    get_ngos,
    get_pending_signups,
    get_volunteer_driver_statuses,
    get_weekday_surplus_average,
    handle_claimed_pickup_failure,
    init_db,
    mark_delivered,
    plan_multi_ngo_split,
    rank_ngos_for_listing,
    register_pending_account,
    release_pickup_driver,
    rescind_listing_by_donor,
    resolve_mysuru_coords,
    respond_to_offer,
    review_pending_signup,
    set_cold_start_alpha,
    set_ngo_verification_status,
    translate_sql_to_postgres,
    update_ngo_profile,
)
import intake_ai
from intake_ai import (
    HINDI_SAMPLE_NOTE,
    KANNADA_SAMPLE_NOTE,
    build_browser_voice_dictation_html,
    clear_gemini_cooldown,
    estimate_portions_from_input,
    get_active_gemini_model,
    get_gemini_cooldown_status,
    is_gemini_in_cooldown,
    parse_surplus_intake,
    reset_model_cache,
    suggest_expiry_window,
    transcribe_voice_intake,
    validate_food_name_and_suggest,
)
from osm_map import build_mysuru_osm_html, build_osm_directions_url
from seed import DEMO_PASSCODES, seed_database


def _make_seeded_db(tmp_dir: Path) -> Path:
    db_path = tmp_dir / "test_surplus.db"
    seed_database(db_path=db_path, reset=True)
    return db_path


def test_schema_and_mysuru_seed_integrity() -> None:
    """Verify the 4 SQLite tables, 5 verified + 2 pending Mysuru NGOs, and Hope Kitchen low historical acceptance."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        with get_connection(db_path) as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        assert {"users", "ngos", "listings", "offers"}.issubset(tables)

        verified_ngos = get_ngos(verified_only=True, db_path=db_path)
        all_ngos = get_ngos(verified_only=False, db_path=db_path)
        assert len(verified_ngos) == 5
        assert len(all_ngos) == 7

        for ngo in all_ngos:
            assert "mysuru" in ngo["location"].lower()
            assert 12.20 <= float(ngo["latitude"]) <= 12.40
            assert 76.55 <= float(ngo["longitude"]) <= 76.75

        stats = {item["name"]: item for item in get_ngo_stats(db_path=db_path)}
        hope = stats["Hope Kitchen"]
        annadata = stats["Annadata Foundation Mysuru"]

        assert hope["distance_km"] == 1.0
        assert hope["raw_acceptance_rate"] < 0.25
        assert annadata["raw_acceptance_rate"] > 0.70


def test_four_role_scrypt_auth_and_admin_override() -> None:
    """Verify scrypt authentication for Admin, Donor, NGO, Volunteer Driver and ADMIN_PASSCODE override."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        # Verify all 4 roles succeed with valid seeded demo credentials
        admin_u = authenticate_user("admin", DEMO_PASSCODES["admin"], expected_role="admin", db_path=db_path)
        donor_u = authenticate_user("gokulam_grand", DEMO_PASSCODES["donor"], expected_role="donor", db_path=db_path)
        ngo_u = authenticate_user("annadata_ngo", DEMO_PASSCODES["ngo"], expected_role="ngo", db_path=db_path)
        drv_u = authenticate_user("kiran_driver", DEMO_PASSCODES["driver"], expected_role="driver", db_path=db_path)

        assert admin_u is not None and admin_u["role"] == "admin"
        assert donor_u is not None and donor_u["entity_ref"] == "Gokulam Grand Banquet"
        assert ngo_u is not None and ngo_u["role"] == "ngo"
        assert drv_u is not None and drv_u["entity_ref"] == "Kiran Gowda"

        # Verify wrong passcode and role mismatch are strictly rejected
        assert authenticate_user("admin", "wrongpass", expected_role="admin", db_path=db_path) is None
        assert authenticate_user("gokulam_grand", DEMO_PASSCODES["donor"], expected_role="admin", db_path=db_path) is None
        assert "passcode_hash" not in admin_u and "passcode_salt" not in admin_u

        # Verify ADMIN_PASSCODE environment override takes precedence over seeded demo hash
        prev_env = os.environ.get("ADMIN_PASSCODE")
        try:
            os.environ["ADMIN_PASSCODE"] = "MysuruSecure#2026"
            assert authenticate_user("admin", DEMO_PASSCODES["admin"], expected_role="admin", db_path=db_path) is None
            override_u = authenticate_user("admin", "MysuruSecure#2026", expected_role="admin", db_path=db_path)
            assert override_u is not None and override_u["role"] == "admin"
        finally:
            if prev_env is None:
                os.environ.pop("ADMIN_PASSCODE", None)
            else:
                os.environ["ADMIN_PASSCODE"] = prev_env

        # Verify demo accounts list covers all 4 roles
        accounts = get_demo_accounts(db_path=db_path)
        roles_present = {a["role"] for a in accounts}
        assert roles_present == {"admin", "donor", "ngo", "driver"}


def test_admin_ngo_full_crud_and_auto_login() -> None:
    """Verify Admin can add a Mysuru NGO with auto login, edit its details/coords/diet, and approve/suspend."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        created = create_ngo_with_account(
            name="Brindavan Relief Kitchen",
            location="Jayalakshmipuram, Mysuru",
            capacity=160,
            has_vehicle=True,
            veg_only=True,
            registration_id="NGO-MYS-9901",
            documents_note="Trust Deed & FSSAI verified",
            verification_status="pending",
            db_path=db_path,
        )
        nid = created["ngo_id"]

        # Provisioned NGO account can immediately log in
        logged_in = authenticate_user(created["username"], "ngo123", expected_role="ngo", db_path=db_path)
        assert logged_in is not None
        assert logged_in["entity_ref"] == str(nid)

        # Pending NGO is blocked from matching until Admin edits/approves
        assert nid not in {r["ngo_id"] for r in rank_ngos_for_listing(quantity=50, db_path=db_path)}

        # Admin edits profile: moves neighborhood to Bannimantap, increases capacity, enables Non-Veg, approves
        updated = update_ngo_profile(
            ngo_id=nid,
            name="Brindavan Community Kitchen",
            location="Bannimantap, Mysuru",
            capacity=240,
            veg_only=False,
            verification_status="verified",
            db_path=db_path,
        )
        assert updated["name"] == "Brindavan Community Kitchen"
        assert updated["capacity"] == 240
        assert updated["veg_only"] == 0
        assert updated["verification_status"] == "verified"
        banni_lat, banni_lng = resolve_mysuru_coords("Bannimantap, Mysuru")
        assert abs(float(updated["latitude"]) - banni_lat) < 0.001
        assert abs(float(updated["longitude"]) - banni_lng) < 0.001

        # Linked user display_name stays synchronized
        re_login = authenticate_user(created["username"], "ngo123", expected_role="ngo", db_path=db_path)
        assert re_login is not None and re_login["display_name"] == "Brindavan Community Kitchen"

        # Now eligible in ranking, then blocked again when suspended
        assert nid in {r["ngo_id"] for r in rank_ngos_for_listing(quantity=50, is_veg=False, db_path=db_path)}
        set_ngo_verification_status(nid, "suspended", db_path=db_path)
        assert nid not in {r["ngo_id"] for r in rank_ngos_for_listing(quantity=50, is_veg=False, db_path=db_path)}


def test_mysuru_haversine_distance_and_veg_only_filter() -> None:
    """Verify dynamic Donor <-> NGO road distance varies by neighborhood and Veg-Only NGOs are skipped for Non-Veg."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        gok_lat, gok_lng = resolve_mysuru_coords("Gokulam 3rd Stage, Mysuru")
        naz_lat, naz_lng = resolve_mysuru_coords("Nazarbad, Mysuru")
        assert compute_mysuru_distance_km(gok_lat, gok_lng, naz_lat, naz_lng) > 3.0

        # Distance to Annadata Foundation (Gokulam) must be much shorter from Gokulam than from Nazarbad
        ranked_from_gokulam = {
            r["name"]: r["distance_km"]
            for r in rank_ngos_for_listing(quantity=40, is_veg=True, donor_lat=gok_lat, donor_lng=gok_lng, db_path=db_path)
        }
        ranked_from_nazarbad = {
            r["name"]: r["distance_km"]
            for r in rank_ngos_for_listing(quantity=40, is_veg=True, donor_lat=naz_lat, donor_lng=naz_lng, db_path=db_path)
        }
        assert ranked_from_gokulam["Annadata Foundation Mysuru"] < 1.0
        assert ranked_from_nazarbad["Annadata Foundation Mysuru"] > 4.0

        # Mysuru Seva Rasoi is Veg-Only: present for Veg, strictly excluded for Non-Veg
        veg_names = {r["name"] for r in rank_ngos_for_listing(quantity=40, is_veg=True, db_path=db_path)}
        non_veg_names = {r["name"] for r in rank_ngos_for_listing(quantity=40, is_veg=False, db_path=db_path)}
        assert "Mysuru Seva Rasoi" in veg_names
        assert "Mysuru Seva Rasoi" not in non_veg_names


def test_handover_pin_verification_and_rotation_on_no_show() -> None:
    """Verify 4-digit Handover PIN is generated on claim, rejects wrong PINs, clears on no-show, and completes on match."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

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
        claim1 = respond_to_offer(offer1["offer_id"], accepted=True, reply_minutes=4.0, now=now + timedelta(minutes=4), db_path=db_path)
        pin1 = claim1["handover_pin"]
        assert pin1 is not None and len(pin1) == 4 and pin1.isdigit()

        # Wrong PIN must raise ValueError
        wrong_pin = "0000" if pin1 != "0000" else "9999"
        try:
            mark_delivered(listing["listing_id"], assigned_driver="NGO Own Vehicle", handover_pin=wrong_pin, require_pin=True, db_path=db_path)
            assert False, "Expected ValueError on wrong 4-digit Handover PIN"
        except ValueError:
            pass

        # No-show clears old PIN and reassigns to Priority #2 NGO
        re1 = handle_claimed_pickup_failure(
            listing_id=listing["listing_id"],
            outcome="no_show",
            reason="Missed 30-min pickup limit",
            now=now + timedelta(minutes=36),
            db_path=db_path,
        )
        assert re1["reassigned"] is True
        with get_connection(db_path) as conn:
            row_after_fail = conn.execute("SELECT handover_pin FROM listings WHERE id = ?", (listing["listing_id"],)).fetchone()
            assert row_after_fail["handover_pin"] is None

        # Next NGO accepts and gets a fresh PIN -> correct PIN marks delivered and clears PIN
        claim2 = respond_to_offer(re1["offer_id"], accepted=True, reply_minutes=3.0, now=now + timedelta(minutes=39), db_path=db_path)
        pin2 = claim2["handover_pin"]
        assert pin2 is not None and len(pin2) == 4 and pin2.isdigit()

        mark_delivered(listing["listing_id"], assigned_driver="NGO Own Vehicle", handover_pin=pin2, require_pin=True, db_path=db_path)
        with get_connection(db_path) as conn:
            done_row = conn.execute("SELECT status, handover_pin FROM listings WHERE id = ?", (listing["listing_id"],)).fetchone()
            assert done_row["status"] == "delivered"
            assert done_row["handover_pin"] is None


def test_volunteer_driver_capacity_and_busy_lock() -> None:
    """Verify volunteer drivers cannot accept oversized batches or double-book concurrent active pickups."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 30, 0)

        # Create a 75-meal batch (too large for Kiran Gowda's 45-meal two-wheeler crate)
        big = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Bisi Bele Bath",
            quantity=75,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        big_o = create_priority_offer(big["listing_id"], created_at=now, db_path=db_path)
        respond_to_offer(big_o["offer_id"], accepted=True, reply_minutes=3.0, now=now + timedelta(minutes=3), db_path=db_path)

        try:
            assign_pickup_driver(big["listing_id"], "Kiran Gowda", db_path=db_path)
            assert False, "Expected ValueError when batch exceeds driver vehicle capacity"
        except ValueError:
            pass

        # Create two 40-meal batches (fit Kiran Gowda's 45-meal capacity)
        small1 = create_listing(
            donor_name="Devaraja Tiffin House",
            location="Devaraja Mohalla, Mysuru",
            food_item="Masala Dosa",
            quantity=40,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        s1_o = create_priority_offer(small1["listing_id"], created_at=now, db_path=db_path)
        respond_to_offer(s1_o["offer_id"], accepted=True, reply_minutes=2.0, now=now + timedelta(minutes=2), db_path=db_path)

        small2 = create_listing(
            donor_name="Green Leaf Veg Caterers",
            location="Saraswathipuram, Mysuru",
            food_item="Curd Rice",
            quantity=35,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        s2_o = create_priority_offer(small2["listing_id"], created_at=now, db_path=db_path)
        respond_to_offer(s2_o["offer_id"], accepted=True, reply_minutes=2.0, now=now + timedelta(minutes=2), db_path=db_path)

        # Kiran sees both small batches available and 1 oversized batch hidden
        kiran_before = get_driver_portal_data("Kiran Gowda", db_path=db_path)
        assert kiran_before["oversized_available_count"] == 1
        assert len(kiran_before["available_pickups"]) == 2

        # Kiran accepts small1 -> locked as busy -> double-booking small2 raises ValueError
        assign_pickup_driver(small1["listing_id"], "Kiran Gowda", db_path=db_path)
        kiran_busy = get_driver_portal_data("Kiran Gowda", db_path=db_path)
        assert kiran_busy["driver"]["is_busy"] is True
        assert kiran_busy["active_pickup"]["listing_id"] == small1["listing_id"]
        assert kiran_busy["active_pickup"]["handover_pin"] is not None

        try:
            assign_pickup_driver(small2["listing_id"], "Kiran Gowda", db_path=db_path)
            assert False, "Expected ValueError when busy driver attempts double-booking"
        except ValueError:
            pass

        # Releasing pickup frees Kiran immediately
        release_pickup_driver(small1["listing_id"], "Kiran Gowda", db_path=db_path)
        statuses = {d["name"]: d for d in get_volunteer_driver_statuses(quantity=40, db_path=db_path)}
        assert statuses["Kiran Gowda"]["is_busy"] is False
        assert statuses["Kiran Gowda"]["eligible"] is True


def test_osm_map_safe_html_and_dom_rendering() -> None:
    """Verify OpenStreetMap HTML renders safely without innerHTML and escapes script-tag payloads."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        overlay = get_map_overlay_data(db_path=db_path)
        # Inject an adversarial string to confirm safe JSON escaping
        overlay["ngos"][0]["name"] = 'Test </script><img src=x onerror=alert(1)>'

        light_html = build_mysuru_osm_html(
            center_lat=12.3072,
            center_lng=76.6420,
            radius_km=8.0,
            ngos=overlay["ngos"],
            kitchens=overlay["kitchens"],
            routes=overlay["active_routes"],
            theme_mode="light",
        )
        dark_html = build_mysuru_osm_html(
            center_lat=12.3072,
            center_lng=76.6420,
            radius_km=8.0,
            ngos=overlay["ngos"],
            kitchens=overlay["kitchens"],
            routes=overlay["active_routes"],
            theme_mode="dark",
        )
        assert "tile.openstreetmap.org" in light_html
        assert "basemaps.cartocdn.com/dark_all" in dark_html
        assert "innerHTML" not in light_html
        assert "textContent" in light_html
        assert "</script><img" not in light_html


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
            handover_pin=claimed["handover_pin"],
            require_pin=True,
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
        tight_events = enforce_pickup_deadlines(
            now=now + timedelta(minutes=21),
            max_distance_km=10.0,
            db_path=db_path,
        )
        assert len(tight_events) == 1
        assert tight_events[0]["listing_id"] == tight_listing["listing_id"]
        assert tight_events[0]["reassigned"] is False
        assert tight_events[0]["listing_status"] == "expired"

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

        stats_after = {s["ngo_id"]: s for s in get_ngo_stats(db_path=db_path)}[ngo_id]
        assert stats_after["total_decided"] == stats_before["total_decided"]
        assert stats_after["accepted_count"] == stats_before["accepted_count"]
        assert stats_after["smoothed_acceptance_rate"] == stats_before["smoothed_acceptance_rate"]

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

        all_ngos = get_ngos(verified_only=False, db_path=db_path)
        pending_ngo = next(n for n in all_ngos if n["verification_status"] == "pending")
        pending_portal = get_ngo_portal_data(pending_ngo["id"], db_path=db_path)
        assert pending_portal["is_verified"] is False
        assert pending_portal["verification_status"] == "pending"
        assert len(pending_portal["priority_offers"]) == 0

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

        respond_to_offer(offer1["offer_id"], accepted=True, reply_minutes=3.5, now=now + timedelta(minutes=3), db_path=db_path)
        ngo_after_claim = get_ngo_portal_data(offer1["ngo_id"], db_path=db_path)
        assert not any(o["listing_id"] == listing["listing_id"] for o in ngo_after_claim["priority_offers"])
        assert any(
            p["listing_id"] == listing["listing_id"] and p["pickup_deadline"] and p["handover_pin"]
            for p in ngo_after_claim["claimed_pickups"]
        )


def test_fssai_temperature_gate_and_urgency_auto_broadcast() -> None:
    """Verify FSSAI danger-zone temperatures are refused and <=60 min batches trigger immediate Urgency Broadcast."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 20, 0, 0)

        # Hot Held at 32°C (danger zone) must be refused
        bad_hot = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Sambar Rice",
            quantity=40,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=32.0,
            now=now,
            db_path=db_path,
        )
        assert bad_hot["accepted"] is False
        assert "60°c" in bad_hot["reason"].lower()

        # Ambient >2 hrs must always be refused
        bad_ambient = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Veg Pulao",
            quantity=40,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Ambient / Room Temp (>2 hrs)",
            temperature_c=None,
            now=now,
            db_path=db_path,
        )
        assert bad_ambient["accepted"] is False
        assert "danger zone" in bad_ambient["reason"].lower()

        # Chilled at 12°C must be refused
        bad_chill = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Curd Rice",
            quantity=30,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Chilled (<5°C)",
            temperature_c=12.0,
            now=now,
            db_path=db_path,
        )
        assert bad_chill["accepted"] is False

        # Urgent batch with 45 min remaining at safe 68°C triggers immediate Urgency Broadcast
        urgent = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Hot Bisi Bele Bath",
            quantity=45,
            is_veg=True,
            cooked_at=now - timedelta(hours=3, minutes=15),
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=68.0,
            max_distance_km=12.0,
            now=now,
            db_path=db_path,
        )
        assert urgent["accepted"] is True
        assert urgent["urgency_broadcast"] is True
        assert urgent["dispatches"][0]["broadcasted"] is True
        assert len(urgent["dispatches"][0]["ngo_names"]) >= 2


def test_large_event_multi_ngo_batch_splitting() -> None:
    """Verify oversized banquet surplus automatically splits across multiple verified Mysuru NGOs."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        split_res = create_and_dispatch_surplus(
            donor_name="Royal Pavilion Event Caterers",
            location="Sayyaji Rao Road, Mysuru",
            food_item="Wedding Veg Pulao & Mysore Pak",
            quantity=320,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=66.0,
            max_distance_km=12.0,
            auto_split=True,
            now=now,
            db_path=db_path,
        )
        assert split_res["accepted"] is True
        assert split_res["was_split"] is True
        assert split_res["split_count"] >= 2
        assert sum(d["quantity"] for d in split_res["dispatches"]) == 320
        assert split_res["unallocated_meals"] == 0

        with get_connection(db_path) as conn:
            rows = conn.execute(
                "SELECT id, parent_listing_id, split_label, quantity FROM listings WHERE id IN ({})".format(
                    ",".join("?" for _ in split_res["listing_ids"])
                ),
                split_res["listing_ids"],
            ).fetchall()
        assert len(rows) == split_res["split_count"]
        parent_ids = {r["parent_listing_id"] for r in rows}
        assert len(parent_ids) == 1
        assert all(str(r["split_label"]).startswith("Split ") for r in rows)


def test_daily_load_cap_and_cold_start_fairness() -> None:
    """Verify newly verified NGOs receive a bounded cold-start bonus and 24h daily meal caps prevent over-allocation."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime.now()

        # Onboard a brand-new verified NGO with zero offer history -> receives cold-start bonus
        new_ngo = create_ngo_with_account(
            name="Fresh Start Mysuru Shelter",
            location="Gokulam 3rd Stage, Mysuru",
            capacity=100,
            has_vehicle=True,
            veg_only=False,
            verification_status="verified",
            db_path=db_path,
        )
        ranked = rank_ngos_for_listing(quantity=40, max_distance_km=12.0, db_path=db_path)
        fresh_entry = next(r for r in ranked if r["ngo_id"] == new_ngo["ngo_id"])
        assert fresh_entry["cold_start_bonus"] > 0

        # Fill Fresh Start Mysuru Shelter's 24h daily cap (max(120, 100*2) = 200 meals)
        for idx in range(2):
            lst = create_listing(
                donor_name="Gokulam Grand Banquet",
                location="Gokulam 3rd Stage, Mysuru",
                food_item=f"Bulk Pulao #{idx + 1}",
                quantity=100,
                is_veg=True,
                cooked_at=now - timedelta(hours=1),
                safe_hours=5.0,
                now=now,
                db_path=db_path,
            )
            off = create_priority_offer(lst["listing_id"], ngo_id=new_ngo["ngo_id"], created_at=now, db_path=db_path)
            respond_to_offer(off["offer_id"], accepted=True, reply_minutes=3.0, now=now, db_path=db_path)

        # Now Fresh Start has 200/200 meals in last 24h -> must be excluded when enforce_daily_cap=True
        ranked_capped = rank_ngos_for_listing(quantity=40, max_distance_km=12.0, enforce_daily_cap=True, db_path=db_path)
        assert new_ngo["ngo_id"] not in {r["ngo_id"] for r in ranked_capped}


def test_kannada_and_kanglish_intake_parser() -> None:
    """Verify offline multilingual parser handles Kannada script, Kannada numerals, and Kanglish notes."""
    kn_sample = parse_surplus_intake(KANNADA_SAMPLE_NOTE)
    assert kn_sample["ok"] is True
    assert kn_sample["quantity"] == 60
    assert kn_sample["safe_hours"] == 3.0
    assert kn_sample["is_veg"] is True
    assert kn_sample["detected_language"] == "Kannada"

    kn_nonveg = parse_surplus_intake("೬೦ ಪ್ಲೇಟ್ ಚಿಕನ್ ಬಿರಿಯಾನಿ ೩ ಗಂಟೆ ಸೇಫ್")
    assert kn_nonveg["ok"] is True
    assert kn_nonveg["quantity"] == 60
    assert kn_nonveg["is_veg"] is False
    assert kn_nonveg["safe_hours"] == 3.0

    kanglish = parse_surplus_intake("50 plate bisibelebath mattu mosaru anna 4 gante safe")
    assert kanglish["ok"] is True
    assert kanglish["quantity"] == 50
    assert kanglish["is_veg"] is True
    assert "Kanglish" in kanglish["detected_language"]


def test_doorstep_delivery_photo_validation_and_persistence() -> None:
    """Verify delivery photo proof enforces magic bytes, MIME, and 2MB size limit alongside 4-digit PIN."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 30, 0)

        lst = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Vegetable Pulao & Kurma",
            quantity=45,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            now=now,
            db_path=db_path,
        )
        off = create_priority_offer(lst["listing_id"], created_at=now, db_path=db_path)
        claim = respond_to_offer(off["offer_id"], accepted=True, reply_minutes=3.0, now=now + timedelta(minutes=3), db_path=db_path)
        pin = claim["handover_pin"]

        # Spoofed magic bytes must fail
        try:
            mark_delivered(
                lst["listing_id"],
                assigned_driver="NGO Own Vehicle",
                handover_pin=pin,
                require_pin=True,
                delivery_photo_bytes=b"NOT_A_REAL_PNG_FILE",
                delivery_photo_name="fake.png",
                delivery_photo_mime="image/png",
                db_path=db_path,
            )
            assert False, "Expected ValueError for spoofed image bytes"
        except ValueError:
            pass

        # Oversized photo (>2MB) must fail
        valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        oversized_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * (2 * 1024 * 1024 + 10)
        try:
            mark_delivered(
                lst["listing_id"],
                assigned_driver="NGO Own Vehicle",
                handover_pin=pin,
                require_pin=True,
                delivery_photo_bytes=oversized_png,
                delivery_photo_name="huge.png",
                delivery_photo_mime="image/png",
                db_path=db_path,
            )
            assert False, "Expected ValueError for photo > 2 MB"
        except ValueError:
            pass

        # Valid PNG + correct PIN succeeds and persists proof
        mark_delivered(
            lst["listing_id"],
            assigned_driver="Kiran Gowda — Two-Wheeler Insulated Crate",
            handover_pin=pin,
            require_pin=True,
            delivery_photo_bytes=valid_png,
            delivery_photo_name="doorstep_handover.png",
            delivery_photo_mime="image/png",
            db_path=db_path,
        )
        audit = get_donations_audit_log(db_path=db_path)
        rec = next(r for r in audit if r["id"] == lst["listing_id"])
        assert rec["status"] == "delivered"
        assert rec["delivery_photo_name"] == "doorstep_handover.png"
        assert rec["delivery_photo_mime"] == "image/png"
        assert rec["delivery_photo_b64"] is not None
        assert rec["delivered_at"] is not None


def test_self_service_signup_queue_and_admin_approval() -> None:
    """Verify self-service Donor, NGO, and Driver signups stay locked until Admin approves or rejects them."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        # Register a new Driver, Donor, and NGO via self-service signup
        drv_app = register_pending_account(
            username="ravi_courier",
            role="driver",
            display_name="Ravi Kumar",
            passcode="ravi1234",
            location="Hebbal, Mysuru",
            notes="DL verified",
            vehicle_type="Auto-Rickshaw Carrier",
            vehicle_capacity=95,
            db_path=db_path,
        )
        donor_app = register_pending_account(
            username="palace_kitchen",
            role="donor",
            display_name="Palace Heritage Kitchen",
            passcode="donor999",
            location="Nazarbad, Mysuru",
            notes="FSSAI-2026-991",
            db_path=db_path,
        )
        ngo_app = register_pending_account(
            username="nivedita_ngo",
            role="ngo",
            display_name="Nivedita Seva Trust",
            passcode="ngo999",
            location="Saraswathipuram, Mysuru",
            notes="12A/80G uploaded",
            capacity=130,
            has_vehicle=True,
            veg_only=True,
            registration_id="NGO-MYS-7741",
            db_path=db_path,
        )

        pending_ids = {p["user_id"] for p in get_pending_signups(db_path=db_path)}
        assert {drv_app["user_id"], donor_app["user_id"], ngo_app["user_id"]}.issubset(pending_ids)

        # Pending users cannot log in yet
        u_pend, status_pend = authenticate_user_detailed("ravi_courier", "ravi1234", expected_role="driver", db_path=db_path)
        assert u_pend is None and status_pend == "pending"

        # Approve Driver -> can log in AND joins live volunteer driver fleet
        review_pending_signup(drv_app["user_id"], approve=True, db_path=db_path)
        u_ok, status_ok = authenticate_user_detailed("ravi_courier", "ravi1234", expected_role="driver", db_path=db_path)
        assert u_ok is not None and status_ok == "ok"
        fleet_names = {d["name"] for d in get_volunteer_driver_statuses(db_path=db_path)}
        assert "Ravi Kumar" in fleet_names

        # Reject Donor -> login explicitly returns rejected
        review_pending_signup(donor_app["user_id"], approve=False, db_path=db_path)
        u_rej, status_rej = authenticate_user_detailed("palace_kitchen", "donor999", expected_role="donor", db_path=db_path)
        assert u_rej is None and status_rej == "rejected"

        # Approve NGO -> account active AND NGO verified for matching
        review_pending_signup(ngo_app["user_id"], approve=True, db_path=db_path)
        ngo_u, ngo_st = authenticate_user_detailed("nivedita_ngo", "ngo999", expected_role="ngo", db_path=db_path)
        assert ngo_u is not None and ngo_st == "ok"
        verified_ids = {n["id"] for n in get_ngos(verified_only=True, db_path=db_path)}
        assert ngo_app["ngo_id"] in verified_ids


def test_leaderboards_sanitized_csv_and_xss_safe_fssai_certificate() -> None:
    """Verify leaderboards, formula-neutralized CSR CSV export, and XSS-safe HTML FSSAI handover certificate."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        boards = get_impact_leaderboards(db_path=db_path)
        assert len(boards["top_donors"]) >= 3
        assert len(boards["top_drivers"]) >= 4
        assert boards["top_donors"][0]["Meals Rescued"] >= boards["top_donors"][-1]["Meals Rescued"]

        # Create a listing with adversarial CSV formula and HTML script strings
        now = datetime(2026, 11, 30, 19, 0, 0)
        adv = create_listing(
            donor_name="=cmd|' /C calc'!A0 <script>alert(1)</script>",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="+SUM(1,2) Veg Pulao <img src=x onerror=alert(2)>",
            quantity=30,
            is_veg=True,
            cooked_at=now,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=67.5,
            now=now,
            db_path=db_path,
        )
        audit = get_donations_audit_log(db_path=db_path)
        adv_row = next(r for r in audit if r["id"] == adv["listing_id"])

        csv_out = build_audit_csv([adv_row])
        assert "'=cmd|" in csv_out
        assert "'+SUM(1,2)" in csv_out

        cert_html = build_fssai_handover_certificate_html(adv["listing_id"], db_path=db_path)
        assert "<script>alert(1)</script>" not in cert_html
        assert "<img src=x" not in cert_html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in cert_html
        assert "67.5 °C" in cert_html
        assert "SurplusLink Mysuru" in cert_html


def test_gibberish_food_name_blocker_and_suggestions() -> None:
    """Verify strict gibberish food-name validation blocks nonsense and returns 3 valid Mysuru suggestions."""
    for bad in ("asdfghjkl", "12345", "qwerty xyz", "aaaaa", "test123"):
        res = validate_food_name_and_suggest(bad, perishability_type="perishable")
        assert res["is_valid"] is False, f"Expected '{bad}' to be rejected"
        assert len(res["suggestions"]) == 3
        assert all(isinstance(s, str) and len(s) >= 3 for s in res["suggestions"])

    bad_dry = validate_food_name_and_suggest("zxcvbnm", perishability_type="non_perishable")
    assert bad_dry["is_valid"] is False
    assert len(bad_dry["suggestions"]) == 3

    good_perish = validate_food_name_and_suggest("Bisi Bele Bath", perishability_type="perishable")
    assert good_perish["is_valid"] is True

    good_dry = validate_food_name_and_suggest("Sealed Basmati Rice Packs", perishability_type="non_perishable")
    assert good_dry["is_valid"] is True

    good_kn = validate_food_name_and_suggest("ಬಿಸಿಬೇಳೆ ಬಾತ್", perishability_type="perishable")
    assert good_kn["is_valid"] is True


def test_ai_expiry_advisor_and_non_perishable_flow() -> None:
    """Verify AI expiry advisor differentiates perishable vs non-perishable, enforces approval, and sets flexible urgency."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        p_adv = suggest_expiry_window("Curd Rice", perishability_type="perishable", storage_mode="Hot Held (>60°C)", is_veg=True)
        assert 1.0 <= p_adv["suggested_hours"] <= 6.0
        assert p_adv["urgency_tier"] in ("standard", "urgent")
        assert len(p_adv["rationale"]) > 10

        np_adv = suggest_expiry_window("Sealed Basmati Rice Packs", perishability_type="non_perishable", storage_mode="Sealed Dry Ambient", is_veg=True)
        assert 24.0 <= np_adv["suggested_hours"] <= 72.0
        assert np_adv["urgency_tier"] == "flexible"

        # Unapproved expiry must be refused
        unapproved = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Sealed Basmati Rice Packs",
            quantity=50,
            is_veg=True,
            safe_hours=48.0,
            storage_mode="Sealed Dry Ambient",
            temperature_c=None,
            perishability_type="non_perishable",
            ai_suggested_expiry_hours=np_adv["suggested_hours"],
            expiry_approved=False,
            now=now,
            db_path=db_path,
        )
        assert unapproved["accepted"] is False
        assert "approve" in unapproved["reason"].lower()

        # Approved non-perishable succeeds without hot/cold temperature and stays flexible (no urgent broadcast)
        approved = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Sealed Basmati Rice Packs",
            quantity=50,
            is_veg=True,
            safe_hours=48.0,
            storage_mode="Sealed Dry Ambient",
            temperature_c=None,
            perishability_type="non_perishable",
            ai_suggested_expiry_hours=np_adv["suggested_hours"],
            expiry_approved=True,
            now=now,
            db_path=db_path,
        )
        assert approved["accepted"] is True
        assert approved["perishability_type"] == "non_perishable"
        assert approved["urgency_broadcast"] is False

        audit = get_donations_audit_log(db_path=db_path)
        rec = next(r for r in audit if r["id"] == approved["primary_listing_id"])
        assert rec["perishability_type"] == "non_perishable"
        assert rec["urgency_tier"] == "flexible"

        csv_out = build_audit_csv([rec])
        assert "Non-Perishable" in csv_out
        assert "Flexible" in csv_out
        cert_html = build_fssai_handover_certificate_html(approved["primary_listing_id"], db_path=db_path)
        assert "Non-Perishable" in cert_html


def test_interactive_custom_multi_ngo_split_and_validation() -> None:
    """Verify multi-NGO split planner and explicit custom_splits dispatch plus sum & dietary validation."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        plan = plan_multi_ngo_split(quantity=240, is_veg=True, max_distance_km=12.0, db_path=db_path)
        assert plan["recommended"] is True
        assert len(plan["allocations"]) >= 2
        assert sum(a["quantity"] for a in plan["allocations"]) == 240

        verified = get_ngos(verified_only=True, db_path=db_path)
        ngo_a = next(n for n in verified if not bool(n["veg_only"]))
        ngo_b = next(n for n in verified if n["id"] != ngo_a["id"] and bool(n["veg_only"]))

        # Mismatched sum must be rejected cleanly
        bad_sum = create_and_dispatch_surplus(
            donor_name="Royal Pavilion Event Caterers",
            location="Sayyaji Rao Road, Mysuru",
            food_item="Vegetable Pulao & Kurma",
            quantity=200,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=66.0,
            custom_splits=[
                {"ngo_id": ngo_a["id"], "quantity": 100},
                {"ngo_id": ngo_b["id"], "quantity": 80},
            ],
            now=now,
            db_path=db_path,
        )
        assert bad_sum["accepted"] is False
        assert "must equal" in bad_sum["reason"].lower()

        # Non-Veg custom split assigning to a Veg-Only NGO must be rejected cleanly
        bad_diet = create_and_dispatch_surplus(
            donor_name="Royal Pavilion Event Caterers",
            location="Sayyaji Rao Road, Mysuru",
            food_item="Chicken Biryani",
            quantity=180,
            is_veg=False,
            safe_hours=3.5,
            storage_mode="Hot Held (>60°C)",
            temperature_c=68.0,
            custom_splits=[
                {"ngo_id": ngo_a["id"], "quantity": 90},
                {"ngo_id": ngo_b["id"], "quantity": 90},
            ],
            now=now,
            db_path=db_path,
        )
        assert bad_diet["accepted"] is False
        assert "veg-only" in bad_diet["reason"].lower()

        # Valid custom 2-NGO Veg split dispatches exact quantities
        good_split = create_and_dispatch_surplus(
            donor_name="Royal Pavilion Event Caterers",
            location="Sayyaji Rao Road, Mysuru",
            food_item="Vegetable Pulao & Kurma",
            quantity=200,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=66.0,
            custom_splits=[
                {"ngo_id": ngo_a["id"], "quantity": 120},
                {"ngo_id": ngo_b["id"], "quantity": 80},
            ],
            now=now,
            db_path=db_path,
        )
        assert good_split["accepted"] is True
        assert good_split["was_split"] is True
        assert good_split["split_count"] == 2
        dispatched_map = {d["ngo_id"]: d["quantity"] for d in good_split["dispatches"]}
        assert dispatched_map == {ngo_a["id"]: 120, ngo_b["id"]: 80}


def test_ucb_cold_start_and_deterministic_tie_breaker() -> None:
    """Verify configurable UCB cold-start alpha decay and deterministic 4-tier NGO tie-breaking."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))

        saved = set_cold_start_alpha(0.18, db_path=db_path)
        assert saved == 0.18
        assert get_cold_start_alpha(db_path=db_path) == 0.18

        b0 = compute_ucb_exploration_bonus(0, 50, alpha=0.18)
        b1 = compute_ucb_exploration_bonus(1, 50, alpha=0.18)
        b2 = compute_ucb_exploration_bonus(2, 50, alpha=0.18)
        b3 = compute_ucb_exploration_bonus(3, 50, alpha=0.18)
        assert b0 > b1 > b2 > 0.0
        assert b3 == 0.0

        # Tier 1: Lower 24h load ratio breaks tie within 0.02
        t1 = apply_deterministic_tie_breaker([
            {"ngo_id": 1, "name": "Heavy Load NGO", "score": 0.81, "daily_load_meals": 150, "daily_cap_meals": 200, "last_received_at": "2026-11-29T10:00:00", "has_vehicle": 1, "distance_km": 1.0},
            {"ngo_id": 2, "name": "Light Load NGO", "score": 0.80, "daily_load_meals": 20, "daily_cap_meals": 200, "last_received_at": "2026-11-30T10:00:00", "has_vehicle": 0, "distance_km": 5.0},
        ])
        assert t1[0]["name"] == "Light Load NGO"
        assert "lower 24h load" in str(t1[0]["tie_break_reason"]).lower()

        # Tier 2: Longest wait since last_received_at (never-served wins)
        t2 = apply_deterministic_tie_breaker([
            {"ngo_id": 1, "name": "Recent NGO", "score": 0.81, "daily_load_meals": 0, "daily_cap_meals": 200, "last_received_at": "2026-11-30T18:00:00", "has_vehicle": 1, "distance_km": 1.0},
            {"ngo_id": 2, "name": "Waiting NGO", "score": 0.80, "daily_load_meals": 0, "daily_cap_meals": 200, "last_received_at": None, "has_vehicle": 0, "distance_km": 4.0},
        ])
        assert t2[0]["name"] == "Waiting NGO"
        assert "waited longer" in str(t2[0]["tie_break_reason"]).lower()

        # Tier 3: Own pickup vehicle breaks equal load + equal timestamp tie
        t3 = apply_deterministic_tie_breaker([
            {"ngo_id": 1, "name": "No Vehicle NGO", "score": 0.81, "daily_load_meals": 40, "daily_cap_meals": 200, "last_received_at": "2026-11-30T12:00:00", "has_vehicle": 0, "distance_km": 1.0},
            {"ngo_id": 2, "name": "Own Van NGO", "score": 0.80, "daily_load_meals": 40, "daily_cap_meals": 200, "last_received_at": "2026-11-30T12:00:00", "has_vehicle": 1, "distance_km": 4.0},
        ])
        assert t3[0]["name"] == "Own Van NGO"
        assert "vehicle" in str(t3[0]["tie_break_reason"]).lower()

        # Tier 4: Shorter Mysuru road distance breaks all remaining equal ties
        t4 = apply_deterministic_tie_breaker([
            {"ngo_id": 1, "name": "Farther NGO", "score": 0.81, "daily_load_meals": 40, "daily_cap_meals": 200, "last_received_at": "2026-11-30T12:00:00", "has_vehicle": 1, "distance_km": 4.8},
            {"ngo_id": 2, "name": "Closer NGO", "score": 0.80, "daily_load_meals": 40, "daily_cap_meals": 200, "last_received_at": "2026-11-30T12:00:00", "has_vehicle": 1, "distance_km": 1.6},
        ])
        assert t4[0]["name"] == "Closer NGO"
        assert "shorter road route" in str(t4[0]["tie_break_reason"]).lower()


def test_voice_fallback_and_portion_estimation() -> None:
    """Verify Kannada/English voice fallback parsing and container-based portion estimation."""
    voice_res = transcribe_voice_intake(
        audio_bytes=None,
        fallback_text="೬೦ ಪ್ಲೇಟ್ ಬಿಸಿಬೇಳೆ ಬಾತ್ ೩ ಗಂಟೆ ಸೇಫ್",
    )
    assert voice_res["ok"] is True
    assert voice_res["parsed"]["quantity"] == 60
    assert voice_res["parsed"]["is_veg"] is True
    assert voice_res["parsed"]["safe_hours"] == 3.0

    tray_est = estimate_portions_from_input(
        text="Vegetable Pulao",
        container_hint="3 large catering trays",
        perishability_type="perishable",
    )
    assert tray_est["ok"] is True
    assert tray_est["min_portions"] <= tray_est["estimated_portions"] <= tray_est["max_portions"]
    assert tray_est["estimated_portions"] >= 50
    assert "tray" in tray_est["vessel_summary"].lower()

    dry_est = estimate_portions_from_input(
        text="Sealed Basmati Rice",
        container_hint="10 kg dry rice bags",
        perishability_type="non_perishable",
    )
    assert dry_est["ok"] is True
    assert dry_est["estimated_portions"] == 80
    assert dry_est["min_portions"] <= dry_est["estimated_portions"] <= dry_est["max_portions"]


def test_whatsapp_dispatch_url_and_osrm_live_gps_map() -> None:
    """Verify free WhatsApp wa.me dispatch URLs, OSM turn-by-turn URLs, and OSRM + Live GPS map HTML."""
    wa_url = build_whatsapp_dispatch_url(
        listing_id=108,
        food_item="Bisi Bele Bath",
        quantity=60,
        donor_name="Gokulam Grand Banquet",
        donor_location="Gokulam 3rd Stage, Mysuru",
        is_veg=True,
        perishability_type="perishable",
        ngo_name="Annadata Foundation Mysuru",
        handover_pin="4829",
        pickup_deadline="2026-11-30T20:30:00",
        donor_lat=12.3282,
        donor_lng=76.6285,
        recipient_phone="9845012345",
        stage="Claimed Pickup",
    )
    assert wa_url.startswith("https://wa.me/919845012345?text=")
    assert "108" in wa_url
    assert "4829" in wa_url
    assert "openstreetmap.org" in wa_url

    osm_dir = build_osm_directions_url(12.3282, 76.6285, 12.3072, 76.6420)
    assert osm_dir.startswith("https://www.openstreetmap.org/directions?engine=fossgis_osrm_car")
    assert "12.32820" in osm_dir and "76.64200" in osm_dir

    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        overlay = get_map_overlay_data(db_path=db_path)
        map_html = build_mysuru_osm_html(
            center_lat=12.3072,
            center_lng=76.6420,
            radius_km=8.0,
            ngos=overlay["ngos"],
            kitchens=overlay["kitchens"],
            routes=overlay["active_routes"],
            theme_mode="light",
            enable_osrm_routing=True,
            enable_live_gps=True,
        )
        assert "router.project-osrm.org" in map_html
        assert "navigator.geolocation.watchPosition" in map_html
        assert "textContent" in map_html
        assert "innerHTML" not in map_html


def test_postgres_sql_translation_and_pwa_assets() -> None:
    """Verify PostgreSQL SQL dialect translation, engine diagnostics, and static PWA shell + icons."""
    pg_ddl = translate_sql_to_postgres("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    assert "SERIAL PRIMARY KEY" in pg_ddl
    assert "AUTOINCREMENT" not in pg_ddl

    pg_dml = translate_sql_to_postgres("SELECT * FROM ngos WHERE id = ? AND status = '?' AND capacity >= ?")
    assert pg_dml == "SELECT * FROM ngos WHERE id = %s AND status = '?' AND capacity >= %s"

    engine_info = get_database_engine_info()
    assert engine_info["engine"] in ("sqlite", "postgresql")

    root = Path(__file__).resolve().parent.parent
    manifest_path = root / "static" / "manifest.webmanifest"
    sw_path = root / "static" / "sw.js"
    offline_path = root / "static" / "offline.html"
    pwa_html_path = root / "static" / "pwa.html"
    assert manifest_path.exists()
    assert sw_path.exists()
    assert offline_path.exists()
    assert pwa_html_path.exists()
    assert "SurplusLink" in manifest_path.read_text(encoding="utf-8")

    for icon_name in ("pwa-192x192.png", "pwa-512x512.png", "pwa-maskable-512x512.png", "apple-touch-icon.png"):
        icon_file = root / "static" / "icons" / icon_name
        assert icon_file.exists(), f"Missing PWA icon {icon_name}"
        header = icon_file.read_bytes()[:8]
        assert header == b"\x89PNG\r\n\x1a\n", f"Invalid PNG header for {icon_name}"


def test_gemini_404_auto_discovery_and_single_call_voice() -> None:
    """Verify 404 NOT_FOUND triggers models.list() auto-discovery, caches the working model, and handles single-call voice extraction."""
    import json as _json
    import types as _pytypes

    class _FakeType:
        OBJECT = "OBJECT"
        STRING = "STRING"
        BOOLEAN = "BOOLEAN"
        INTEGER = "INTEGER"
        NUMBER = "NUMBER"
        ARRAY = "ARRAY"

    class _FakeSchema:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakePart:
        @staticmethod
        def from_text(text: str):
            return {"text": text}

        @staticmethod
        def from_bytes(data: bytes, mime_type: str):
            return {"bytes": len(data), "mime_type": mime_type}

    class _FakeModelInfo:
        def __init__(self, name: str, actions: list[str]):
            self.name = name
            self.supported_actions = actions

    call_log: list[str] = []
    list_calls = {"count": 0}

    class _FakeModelsAPI:
        def list(self):
            list_calls["count"] += 1
            return [
                _FakeModelInfo("models/gemini-1.5-flash", ["generateContent"]),
                _FakeModelInfo("models/gemini-2.0-flash", ["generateContent"]),
                _FakeModelInfo("models/text-embedding-004", ["embedContent"]),
                _FakeModelInfo("models/gemini-2.5-flash", ["generateContent"]),
            ]

        def generate_content(self, model: str, contents, config=None):
            call_log.append(model)
            if model != "gemini-2.5-flash":
                raise RuntimeError(f"404 NOT_FOUND. models/{model} is not found for API version v1beta.")

            class _Resp:
                text = _json.dumps(
                    {
                        "transcript": "50 plate dal tadka aur jeera rice 4 ghante safe",
                        "food_name": "Dal Tadka & Jeera Rice",
                        "is_veg": True,
                        "quantity": 50,
                        "safe_hours": 4.0,
                        "perishability_type": "perishable",
                    }
                )

            return _Resp()

    class _FakeClient:
        def __init__(self):
            self.models = _FakeModelsAPI()

    fake_google = _pytypes.ModuleType("google")
    fake_genai = _pytypes.ModuleType("google.genai")
    fake_types = _pytypes.ModuleType("google.genai.types")
    fake_types.Type = _FakeType
    fake_types.Schema = _FakeSchema
    fake_types.GenerateContentConfig = _FakeConfig
    fake_types.Part = _FakePart
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    orig_google = sys.modules.get("google")
    orig_genai = sys.modules.get("google.genai")
    orig_types = sys.modules.get("google.genai.types")
    orig_make = intake_ai._make_gemini_client
    orig_key = intake_ai._has_valid_gemini_key

    try:
        reset_model_cache()
        sys.modules["google"] = fake_google
        sys.modules["google.genai"] = fake_genai
        sys.modules["google.genai.types"] = fake_types
        intake_ai._make_gemini_client = lambda api_key: _FakeClient()
        intake_ai._has_valid_gemini_key = lambda: "fake-test-key"

        # 1st call: default model 404s -> triggers models.list() -> skips deprecated 1.5/2.0 -> picks gemini-2.5-flash
        v_res = transcribe_voice_intake(audio_bytes=b"RIFF0000WAVEfmt ", audio_mime="audio/wav")
        assert v_res["ok"] is True
        assert v_res["model_used"] == "gemini-2.5-flash"
        assert v_res["food_name"] == "Dal Tadka & Jeera Rice"
        assert v_res["parsed"]["food_name"] == "Dal Tadka & Jeera Rice"
        assert v_res["quantity"] == 50
        assert v_res["is_veg"] is True
        assert list_calls["count"] == 1
        assert get_active_gemini_model() == "gemini-2.5-flash"

        # 2nd call: uses cached gemini-2.5-flash directly on first try with zero extra 404s or list() calls
        before_len = len(call_log)
        p_res = parse_surplus_intake("50 plate dal tadka")
        assert p_res["ok"] is True
        assert p_res["model_used"] == "gemini-2.5-flash"
        assert call_log[before_len:] == ["gemini-2.5-flash"]
        assert list_calls["count"] == 1
    finally:
        reset_model_cache()
        intake_ai._make_gemini_client = orig_make
        intake_ai._has_valid_gemini_key = orig_key
        if orig_google is None:
            sys.modules.pop("google", None)
        else:
            sys.modules["google"] = orig_google
        if orig_genai is None:
            sys.modules.pop("google.genai", None)
        else:
            sys.modules["google.genai"] = orig_genai
        if orig_types is None:
            sys.modules.pop("google.genai.types", None)
        else:
            sys.modules["google.genai.types"] = orig_types


def test_hindi_and_hinglish_intake_and_food_validator() -> None:
    """Verify offline Hindi (Devanagari + numerals) and Hinglish parsing plus Devanagari food-name acceptance."""
    hi_sample = parse_surplus_intake(HINDI_SAMPLE_NOTE)
    assert hi_sample["ok"] is True
    assert hi_sample["quantity"] == 50
    assert hi_sample["safe_hours"] == 4.0
    assert hi_sample["is_veg"] is True
    assert hi_sample["detected_language"] == "Hindi"

    hi_nonveg = parse_surplus_intake("६० प्लेट चिकन बिरयानी ३ घंटे सुरक्षित")
    assert hi_nonveg["ok"] is True
    assert hi_nonveg["quantity"] == 60
    assert hi_nonveg["is_veg"] is False
    assert hi_nonveg["safe_hours"] == 3.0

    hinglish = parse_surplus_intake("45 thali dal chawal aur paneer sabzi 4 ghante safe")
    assert hinglish["ok"] is True
    assert hinglish["quantity"] == 45
    assert hinglish["is_veg"] is True
    assert "Hinglish" in hinglish["detected_language"]

    hi_dry = parse_surplus_intake("100 पैकेट सूखा राशन आटा बिस्कुट 48 घंटे")
    assert hi_dry["ok"] is True
    assert hi_dry["perishability_type"] == "non_perishable"
    assert hi_dry["safe_hours"] == 48.0

    hi_valid = validate_food_name_and_suggest("पनीर बटर मसाला", perishability_type="perishable")
    assert hi_valid["is_valid"] is True


def test_browser_voice_dictation_widget_html() -> None:
    """Verify free Web Speech API live dictation widget supports English, Kannada, Hindi with zero innerHTML."""
    light_html = build_browser_voice_dictation_html("light")
    dark_html = build_browser_voice_dictation_html("dark")
    for doc in (light_html, dark_html):
        assert "en-IN" in doc
        assert "kn-IN" in doc
        assert "hi-IN" in doc
        assert "SpeechRecognition" in doc
        assert "textContent" in doc
        assert "innerHTML" not in doc
    assert "#059669" in light_html
    assert "#38BDF8" in dark_html


def test_gemini_429_model_failover_and_zero_quota_background() -> None:
    """Verify zero-quota background fast-paths, automatic 429 per-model failover, and clean all-quota-exhausted messaging."""
    import json as _json
    import types as _pytypes

    class _FakeType:
        OBJECT = "OBJECT"
        STRING = "STRING"
        BOOLEAN = "BOOLEAN"
        INTEGER = "INTEGER"
        NUMBER = "NUMBER"
        ARRAY = "ARRAY"

    class _FakeSchema:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakePart:
        @staticmethod
        def from_text(text: str):
            return {"text": text}

        @staticmethod
        def from_bytes(data: bytes, mime_type: str):
            return {"bytes": len(data), "mime_type": mime_type}

    class _FakeModelInfo:
        def __init__(self, name: str, actions: list[str]):
            self.name = name
            self.supported_actions = actions

    call_log: list[str] = []
    fail_all = {"enabled": False}

    class _FakeModelsAPI:
        def list(self):
            return [
                _FakeModelInfo("models/gemini-4-hydrogen", ["generateContent"]),
                _FakeModelInfo("models/gemini-3.1-flash-lite", ["generateContent"]),
                _FakeModelInfo("models/gemini-2.5-flash", ["generateContent"]),
            ]

        def generate_content(self, model: str, contents, config=None):
            call_log.append(model)
            if fail_all["enabled"] or model == "gemini-4-hydrogen":
                raise RuntimeError(
                    "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'Quota exceeded for metric: "
                    f"generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: {model}'}}"
                )

            class _Resp:
                text = _json.dumps(
                    {
                        "transcript": "60 plates bisi bele bath safe for 3 hours",
                        "food_name": "Bisi Bele Bath",
                        "is_veg": True,
                        "quantity": 60,
                        "safe_hours": 3.0,
                        "perishability_type": "perishable",
                    }
                )

            return _Resp()

    class _FakeClient:
        def __init__(self):
            self.models = _FakeModelsAPI()

    fake_google = _pytypes.ModuleType("google")
    fake_genai = _pytypes.ModuleType("google.genai")
    fake_types = _pytypes.ModuleType("google.genai.types")
    fake_types.Type = _FakeType
    fake_types.Schema = _FakeSchema
    fake_types.GenerateContentConfig = _FakeConfig
    fake_types.Part = _FakePart
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    orig_google = sys.modules.get("google")
    orig_genai = sys.modules.get("google.genai")
    orig_types = sys.modules.get("google.genai.types")
    orig_make = intake_ai._make_gemini_client
    orig_key = intake_ai._has_valid_gemini_key

    try:
        reset_model_cache()
        sys.modules["google"] = fake_google
        sys.modules["google.genai"] = fake_genai
        sys.modules["google.genai.types"] = fake_types
        intake_ai._make_gemini_client = lambda api_key: _FakeClient()
        intake_ai._has_valid_gemini_key = lambda: "fake-test-key"

        # 1. Background form helpers must consume ZERO Gemini quota
        v_valid = validate_food_name_and_suggest("Bisi Bele Bath", perishability_type="perishable")
        assert v_valid["is_valid"] is True
        v_gib = validate_food_name_and_suggest("asdfghjkl", perishability_type="perishable")
        assert v_gib["is_valid"] is False
        assert len(v_gib["suggestions"]) >= 3
        exp_default = suggest_expiry_window("Vegetable Pulao & Kurma", perishability_type="perishable")
        assert "suggested_hours" in exp_default and "recommended_hours" in exp_default
        assert exp_default["suggested_hours"] == exp_default["recommended_hours"]
        assert call_log == [], f"Expected zero background Gemini calls, got {call_log}"

        # 2. 429 on gemini-4-hydrogen automatically fails over to highest-ranked active model (gemini-2.5-flash) and caches it
        v_res = transcribe_voice_intake(audio_bytes=b"RIFF0000WAVEfmt ", audio_mime="audio/wav")
        assert v_res["ok"] is True
        assert v_res["model_used"] == "gemini-2.5-flash"
        assert v_res["food_name"] == "Bisi Bele Bath"
        assert v_res["quantity"] == 60
        assert get_active_gemini_model() == "gemini-2.5-flash"
        assert "gemini-4-hydrogen" in call_log and "gemini-2.5-flash" in call_log

        # 3. Subsequent call skips quota-exhausted gemini-4-hydrogen directly
        before_len = len(call_log)
        p_res = parse_surplus_intake("60 plates bisi bele bath")
        assert p_res["ok"] is True
        assert p_res["model_used"] == "gemini-2.5-flash"
        assert call_log[before_len:] == ["gemini-2.5-flash"]

        # 4. When all models hit 429, voice extraction returns clean quota_exhausted message without raw JSON
        reset_model_cache()
        fail_all["enabled"] = True
        v_all_429 = transcribe_voice_intake(audio_bytes=b"RIFF0000WAVEfmt ", audio_mime="audio/wav")
        assert v_all_429["ok"] is False
        assert v_all_429["source"] == "quota_exhausted"
        assert "{'error':" not in v_all_429["message"]
        assert "Live Browser Dictation" in v_all_429["message"]
        assert "Settings > Secrets" in v_all_429["message"]
    finally:
        reset_model_cache()
        intake_ai._make_gemini_client = orig_make
        intake_ai._has_valid_gemini_key = orig_key
        if orig_google is None:
            sys.modules.pop("google", None)
        else:
            sys.modules["google"] = orig_google
        if orig_genai is None:
            sys.modules.pop("google.genai", None)
        else:
            sys.modules["google.genai"] = orig_genai
        if orig_types is None:
            sys.modules.pop("google.genai.types", None)
        else:
            sys.modules["google.genai.types"] = orig_types


def test_three_tier_fallback_groq_cooldown_and_offline_mode() -> None:
    """Verify Gemini -> Groq -> Local 3-tier cascade, automatic circuit-breaker cooldown, and zero-network offline_mode."""
    import types as _pytypes

    class _FakeType:
        OBJECT = "OBJECT"
        STRING = "STRING"
        BOOLEAN = "BOOLEAN"
        INTEGER = "INTEGER"
        NUMBER = "NUMBER"
        ARRAY = "ARRAY"

    class _FakeSchema:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakePart:
        @staticmethod
        def from_text(text: str):
            return {"text": text}

        @staticmethod
        def from_bytes(data: bytes, mime_type: str):
            return {"bytes": len(data), "mime_type": mime_type}

    gemini_calls = {"count": 0}
    groq_chat_calls = {"count": 0}
    groq_audio_calls = {"count": 0}
    groq_should_fail = {"enabled": False}
    gemini_should_succeed = {"enabled": False}

    class _FakeModelsAPI:
        def list(self):
            return []

        def generate_content(self, model: str, contents, config=None):
            gemini_calls["count"] += 1
            if gemini_should_succeed["enabled"]:
                class _OkResp:
                    text = '{"food_name":"Mysore Pak & Pulao","is_veg":true,"quantity":55,"safe_hours":4.0,"perishability_type":"perishable"}'
                return _OkResp()
            raise RuntimeError("429 RESOURCE_EXHAUSTED: Free Tier daily quota reached")

    class _FakeClient:
        def __init__(self):
            self.models = _FakeModelsAPI()

    def _fake_groq_chat(api_key: str, system_prompt: str, user_prompt: str):
        groq_chat_calls["count"] += 1
        if groq_should_fail["enabled"]:
            raise RuntimeError("Groq 503 unavailable")
        if "Validate whether" in system_prompt:
            return (
                {
                    "is_valid": False,
                    "reason": "Typo detected by Groq backup.",
                    "suggestions": ["Bisi Bele Bath", "Steamed Rice & Sambar", "Vegetable Pulao & Kurma"],
                },
                "llama-3.3-70b-versatile",
            )
        if "FSSAI-aligned" in system_prompt:
            return (
                {
                    "suggested_hours": 3.5,
                    "rationale": "Groq backup recommends 3.5 hours for hot cooked pulao.",
                },
                "llama-3.3-70b-versatile",
            )
        if "Estimate realistic adult Indian meal portions" in system_prompt:
            return (
                {
                    "estimated_portions": 65,
                    "min_portions": 58,
                    "max_portions": 72,
                    "confidence": "Medium",
                    "vessel_summary": "3 full catering trays",
                    "reasoning": "Groq backup container estimate.",
                },
                "llama-3.3-70b-versatile",
            )
        return (
            {
                "food_name": "Bisi Bele Bath & Sambar",
                "is_veg": True,
                "quantity": 60,
                "safe_hours": 3.0,
                "perishability_type": "perishable",
            },
            "llama-3.3-70b-versatile",
        )

    def _fake_groq_audio(api_key: str, audio_bytes: bytes, audio_mime: str = "audio/wav"):
        groq_audio_calls["count"] += 1
        if groq_should_fail["enabled"]:
            raise RuntimeError("Groq Whisper unavailable")
        return ("60 plates bisi bele bath safe for 3 hours", "whisper-large-v3-turbo")

    fake_google = _pytypes.ModuleType("google")
    fake_genai = _pytypes.ModuleType("google.genai")
    fake_types = _pytypes.ModuleType("google.genai.types")
    fake_types.Type = _FakeType
    fake_types.Schema = _FakeSchema
    fake_types.GenerateContentConfig = _FakeConfig
    fake_types.Part = _FakePart
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    orig_google = sys.modules.get("google")
    orig_genai = sys.modules.get("google.genai")
    orig_types = sys.modules.get("google.genai.types")
    orig_make = intake_ai._make_gemini_client
    orig_gkey = intake_ai._has_valid_gemini_key
    orig_qkey = intake_ai._has_valid_groq_key
    orig_qchat = intake_ai._groq_chat_json
    orig_qaudio = intake_ai._groq_transcribe_audio

    try:
        reset_model_cache()
        sys.modules["google"] = fake_google
        sys.modules["google.genai"] = fake_genai
        sys.modules["google.genai.types"] = fake_types
        intake_ai._make_gemini_client = lambda api_key: _FakeClient()
        intake_ai._has_valid_gemini_key = lambda: "fake-gemini-key"
        intake_ai._has_valid_groq_key = lambda: "fake-groq-key"
        intake_ai._groq_chat_json = _fake_groq_chat
        intake_ai._groq_transcribe_audio = _fake_groq_audio

        # 1. Gemini 429 trips automatic cooldown and seamlessly falls back to Tier 2 (Groq Llama)
        assert is_gemini_in_cooldown() is False
        res1 = parse_surplus_intake(KANNADA_SAMPLE_NOTE)
        assert res1["ok"] is True
        assert res1["source"] == "groq_backup"
        assert res1["provider"] == "groq"
        assert res1["fallback_reason"] == "quota_exhausted"
        assert is_gemini_in_cooldown() is True
        cd = get_gemini_cooldown_status()
        assert cd["in_cooldown"] is True
        assert cd["reason"] == "quota_exhausted"
        assert cd["groq_configured"] is True

        # 2. While in cooldown, subsequent calls skip Gemini completely (0 extra Gemini calls)
        gemini_after_trip = gemini_calls["count"]
        v_groq = transcribe_voice_intake(audio_bytes=b"RIFF0000WAVEfmt ", audio_mime="audio/wav")
        assert v_groq["ok"] is True
        assert v_groq["source"] == "groq_whisper"
        assert v_groq["provider"] == "groq"
        assert v_groq["food_name"] == "Bisi Bele Bath & Sambar"
        assert gemini_calls["count"] == gemini_after_trip
        assert groq_audio_calls["count"] == 1

        est_groq = estimate_portions_from_input(text="3 catering trays of pulao", container_hint="3 x Catering Tray")
        assert est_groq["source"] == "groq_backup"
        assert est_groq["estimated_portions"] == 65
        assert gemini_calls["count"] == gemini_after_trip

        val_groq = validate_food_name_and_suggest("blorpdish", perishability_type="perishable")
        assert val_groq["source"] == "groq_backup"
        assert val_groq["is_valid"] is False
        assert gemini_calls["count"] == gemini_after_trip

        exp_groq = suggest_expiry_window("Vegetable Pulao", use_ai=True)
        assert exp_groq["source"] == "groq_backup"
        assert exp_groq["recommended_hours"] == 3.5
        assert gemini_calls["count"] == gemini_after_trip

        # 3. When Groq ALSO fails, Tier 3 local offline fallbacks take over cleanly
        groq_should_fail["enabled"] = True
        res_local = parse_surplus_intake(HINDI_SAMPLE_NOTE)
        assert res_local["ok"] is True
        assert res_local["source"] == "local_fallback"
        assert res_local["provider"] == "local"
        assert res_local["quantity"] == 50

        est_local = estimate_portions_from_input(text="3 full catering trays", container_hint="3 x Full Catering Tray")
        assert est_local["source"] == "container_heuristic"
        assert est_local["provider"] == "local"

        # 4. Manual offline_mode=True guarantees ZERO Gemini AND ZERO Groq calls across all 5 functions
        clear_gemini_cooldown()
        groq_should_fail["enabled"] = False
        g_before = gemini_calls["count"]
        qc_before = groq_chat_calls["count"]
        qa_before = groq_audio_calls["count"]

        off_parse = parse_surplus_intake(KANNADA_SAMPLE_NOTE, offline_mode=True)
        assert off_parse["ok"] is True and off_parse["source"] == "offline_mode"
        off_voice = transcribe_voice_intake(audio_bytes=b"RIFF0000", fallback_text=HINDI_SAMPLE_NOTE, offline_mode=True)
        assert off_voice["ok"] is True and off_voice["source"] == "offline_mode"
        off_voice_no_txt = transcribe_voice_intake(audio_bytes=b"RIFF0000", fallback_text="", offline_mode=True)
        assert off_voice_no_txt["ok"] is False and "Live Browser Dictation" in off_voice_no_txt["message"]
        off_est = estimate_portions_from_input(text="4 catering trays", offline_mode=True)
        assert off_est["ok"] is True and off_est["source"] == "offline_mode"
        off_val = validate_food_name_and_suggest("blorpdish", offline_mode=True)
        assert off_val["is_valid"] is False and off_val["source"] == "offline_mode"
        off_exp = suggest_expiry_window("Vegetable Pulao", use_ai=True, offline_mode=True)
        assert off_exp["provider"] == "local" and off_exp["recommended_hours"] > 0

        assert gemini_calls["count"] == g_before
        assert groq_chat_calls["count"] == qc_before
        assert groq_audio_calls["count"] == qa_before

        # 5. Clearing cooldown immediately re-enables Tier 1 Gemini
        gemini_should_succeed["enabled"] = True
        res_recovered = parse_surplus_intake("55 plates mysore pak and pulao")
        assert res_recovered["ok"] is True
        assert res_recovered["source"] == "gemini_direct"
        assert res_recovered["provider"] == "gemini"
        assert gemini_calls["count"] == g_before + 1
    finally:
        reset_model_cache()
        intake_ai._make_gemini_client = orig_make
        intake_ai._has_valid_gemini_key = orig_gkey
        intake_ai._has_valid_groq_key = orig_qkey
        intake_ai._groq_chat_json = orig_qchat
        intake_ai._groq_transcribe_audio = orig_qaudio
        if orig_google is None:
            sys.modules.pop("google", None)
        else:
            sys.modules["google"] = orig_google
        if orig_genai is None:
            sys.modules.pop("google.genai", None)
        else:
            sys.modules["google.genai"] = orig_genai
        if orig_types is None:
            sys.modules.pop("google.genai.types", None)
        else:
            sys.modules["google.genai.types"] = orig_types


def test_bugfix_regressions_split_whatsapp_and_gemini_resilience() -> None:
    """Regression suite for KeyError in multi-NGO split, WhatsApp kwargs/deadlines, and Gemini resilience fixes."""
    import os as _os
    import types as _pytypes

    # 1. Multi-NGO split must always return 'reason' and 'max_assignable' (no KeyError in composer)
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        small_plan = plan_multi_ngo_split(quantity=40, is_veg=True, max_distance_km=12.0, force_split=False, db_path=db_path)
        assert small_plan["recommended"] is False
        assert isinstance(small_plan["reason"], str) and len(small_plan["reason"]) > 10

        forced_plan = plan_multi_ngo_split(quantity=260, is_veg=True, max_distance_km=12.0, force_split=True, db_path=db_path)
        assert forced_plan["recommended"] is True
        assert isinstance(forced_plan["reason"], str) and len(forced_plan["reason"]) > 10
        assert len(forced_plan["allocations"]) >= 2
        for alloc in forced_plan["allocations"]:
            assert "max_assignable" in alloc and "max_capacity" in alloc
            assert alloc["max_assignable"] == alloc["max_capacity"]
            assert alloc["max_assignable"] >= alloc["quantity"]

    # 2. WhatsApp dispatch URL supports both recipient_phone and legacy phone alias + preserves non-ISO deadlines
    wa_alias = build_whatsapp_dispatch_url(
        listing_id=205,
        food_item="Bisi Bele Bath",
        quantity=50,
        donor_name="Gokulam Grand Banquet",
        donor_location="Gokulam 3rd Stage, Mysuru",
        phone="9845098765",
        pickup_deadline="26m left (by 20:30)",
    )
    assert wa_alias.startswith("https://wa.me/919845098765?text=")
    assert "20%3A30" in wa_alias

    # 3. Gemini JSON fence stripping, candidate-part extraction, selective ThinkingLevel, and transient 503 failover
    class _FencedResp:
        text = '```json\n{"food_name": "Chicken Biryani", "is_veg": false, "quantity": 75, "safe_hours": 3.5, "perishability_type": "perishable"}\n```'

    parsed_fenced = intake_ai._extract_response_json(_FencedResp())
    assert parsed_fenced["food_name"] == "Chicken Biryani"
    assert parsed_fenced["is_veg"] is False
    assert parsed_fenced["quantity"] == 75

    class _FakeThinkingLevel:
        LOW = "LOW"
        HIGH = "HIGH"

    class _FakeThinkingConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _FakeGenConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    fake_types = _pytypes.SimpleNamespace(
        ThinkingLevel=_FakeThinkingLevel,
        ThinkingConfig=_FakeThinkingConfig,
        GenerateContentConfig=_FakeGenConfig,
    )
    cfg_g4 = intake_ai._build_generate_config(fake_types, "gemini-4-hydrogen", response_schema={"t": "obj"})
    assert "thinking_config" in cfg_g4.kwargs
    assert cfg_g4.kwargs["thinking_config"].kwargs["thinking_level"] == "LOW"
    cfg_g25 = intake_ai._build_generate_config(fake_types, "gemini-2.5-flash", response_schema={"t": "obj"})
    assert "thinking_config" not in cfg_g25.kwargs

    # 4. Transient 503 should NOT lock Gemini in multi-minute cooldown
    reset_model_cache()
    fb_reason = intake_ai._trip_gemini_cooldown(RuntimeError("503 UNAVAILABLE: backend overloaded"))
    assert fb_reason == "unavailable"
    assert is_gemini_in_cooldown() is False
    assert "503" in get_gemini_cooldown_status()["last_error"]
    reset_model_cache()

    # 5. GOOGLE_API_KEY env fallback works when GEMINI_API_KEY is unset/empty
    old_g = _os.environ.get("GEMINI_API_KEY")
    old_goog = _os.environ.get("GOOGLE_API_KEY")
    try:
        _os.environ["GEMINI_API_KEY"] = ""
        _os.environ["GOOGLE_API_KEY"] = "test-google-fallback-key-123"
        assert intake_ai._has_valid_gemini_key() == "test-google-fallback-key-123"
    finally:
        if old_g is None:
            _os.environ.pop("GEMINI_API_KEY", None)
        else:
            _os.environ["GEMINI_API_KEY"] = old_g
        if old_goog is None:
            _os.environ.pop("GOOGLE_API_KEY", None)
        else:
            _os.environ["GOOGLE_API_KEY"] = old_goog

    # 6. Browser voice widget targets 'surplus food note' aria-label
    voice_html = build_browser_voice_dictation_html("dark")
    assert "surplus food note" in voice_html


if __name__ == "__main__":
    tests = [
        test_schema_and_mysuru_seed_integrity,
        test_four_role_scrypt_auth_and_admin_override,
        test_admin_ngo_full_crud_and_auto_login,
        test_mysuru_haversine_distance_and_veg_only_filter,
        test_handover_pin_verification_and_rotation_on_no_show,
        test_volunteer_driver_capacity_and_busy_lock,
        test_osm_map_safe_html_and_dom_rendering,
        test_safety_check_refuses_unsafe_or_unattested_food,
        test_ranking_demotes_unreliable_nearby_ngo_and_respects_radius,
        test_two_stage_escalation_broadcast_claim_and_audit_log,
        test_pickup_deadline_capped_at_safe_until_and_auto_no_show_reassignment,
        test_ngo_cancel_after_accept_and_broadcast_sibling_reassignment,
        test_donor_rescind_before_pickup_has_zero_ngo_penalty,
        test_admin_approval_and_expire_stale,
        test_same_weekday_average_and_offline_intake,
        test_donor_and_ngo_portal_views_sync_live,
        test_fssai_temperature_gate_and_urgency_auto_broadcast,
        test_large_event_multi_ngo_batch_splitting,
        test_daily_load_cap_and_cold_start_fairness,
        test_kannada_and_kanglish_intake_parser,
        test_doorstep_delivery_photo_validation_and_persistence,
        test_self_service_signup_queue_and_admin_approval,
        test_leaderboards_sanitized_csv_and_xss_safe_fssai_certificate,
        test_gibberish_food_name_blocker_and_suggestions,
        test_ai_expiry_advisor_and_non_perishable_flow,
        test_interactive_custom_multi_ngo_split_and_validation,
        test_ucb_cold_start_and_deterministic_tie_breaker,
        test_voice_fallback_and_portion_estimation,
        test_whatsapp_dispatch_url_and_osrm_live_gps_map,
        test_postgres_sql_translation_and_pwa_assets,
        test_gemini_404_auto_discovery_and_single_call_voice,
        test_hindi_and_hinglish_intake_and_food_validator,
        test_browser_voice_dictation_widget_html,
        test_gemini_429_model_failover_and_zero_quota_background,
        test_three_tier_fallback_groq_cooldown_and_offline_mode,
        test_bugfix_regressions_split_whatsapp_and_gemini_resilience,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} core checks passed.")

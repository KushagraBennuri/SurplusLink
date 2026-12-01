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
    FSSAI_ALLERGENS,
    PICKUP_WINDOW_MINUTES,
    add_ngo,
    apply_deterministic_tie_breaker,
    assign_pickup_driver,
    authenticate_user,
    authenticate_user_detailed,
    broadcast_to_remaining_drivers,
    build_audit_csv,
    build_fssai_handover_certificate_html,
    build_whatsapp_dispatch_url,
    compute_exposure_sample_weights,
    compute_mysuru_distance_km,
    compute_ucb_exploration_bonus,
    create_and_dispatch_surplus,
    create_auth_session,
    create_listing,
    create_ngo_with_account,
    create_priority_driver_offer,
    create_priority_offer,
    delete_auth_session,
    enforce_driver_offer_timeouts,
    enforce_pickup_deadlines,
    ensure_schema_current,
    escalate_driver_offer,
    escalate_offer,
    expire_stale_listings,
    format_allergen_display,
    get_auth_session,
    get_cold_start_alpha,
    get_connection,
    get_database_engine_info,
    get_demo_accounts,
    get_donations_audit_log,
    get_donor_summary,
    get_driver_offer_history,
    get_driver_portal_data,
    get_driver_stats,
    get_impact_leaderboards,
    get_impact_summary,
    get_map_overlay_data,
    get_ngo_portal_data,
    get_ngo_stats,
    get_ngos,
    get_offer_history,
    get_pending_signups,
    get_volunteer_driver_statuses,
    get_weekday_surplus_average,
    handle_claimed_pickup_failure,
    init_db,
    mark_delivered,
    normalize_allergens,
    opt_in_open_pickup_driver,
    plan_multi_ngo_split,
    prepare_debias_feature_row,
    rank_drivers_for_listing,
    rank_ngos_for_listing,
    register_pending_account,
    release_pickup_driver,
    rescind_listing_by_donor,
    resolve_mysuru_coords,
    respond_to_driver_offer,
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
    estimate_portions_from_input,
    get_openrouter_api_key,
    get_openrouter_model,
    get_openrouter_models,
    get_openrouter_status,
    infer_allergens_from_food,
    list_openrouter_models,
    parse_surplus_intake,
    suggest_expiry_window,
    transcribe_voice_intake,
    validate_food_name_and_suggest,
    validate_portion_count,
)
from osm_map import build_mysuru_osm_html, build_osm_directions_url
from seed import DEMO_PASSCODES, seed_database
import web_bridge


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
        assert "tile.openstreetmap.org" in dark_html
        assert "cartocdn" not in dark_html
        assert "invert(100%)" in dark_html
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


def test_postgres_sql_translation_and_pwa_removal() -> None:
    """Verify PostgreSQL SQL dialect translation, engine diagnostics, and complete removal of all PWA assets/hooks."""
    pg_ddl = translate_sql_to_postgres("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    assert "SERIAL PRIMARY KEY" in pg_ddl
    assert "AUTOINCREMENT" not in pg_ddl

    pg_dml = translate_sql_to_postgres("SELECT * FROM ngos WHERE id = ? AND status = '?' AND capacity >= ?")
    assert pg_dml == "SELECT * FROM ngos WHERE id = %s AND status = '?' AND capacity >= %s"

    engine_info = get_database_engine_info()
    assert engine_info["engine"] in ("sqlite", "postgresql")

    root = Path(__file__).resolve().parent.parent
    static_dir = root / "static"
    assert not static_dir.exists(), "Static PWA directory should be completely removed"

    streamlit_cfg_path = root / ".streamlit" / "config.toml"
    server_js_path = root / "server.js"
    assert streamlit_cfg_path.exists()
    assert server_js_path.exists()

    cfg_text = streamlit_cfg_path.read_text(encoding="utf-8")
    assert "enableStaticServing" not in cfg_text
    assert "enableWebsocketCompression = false" in cfg_text
    assert "headless = true" in cfg_text

    server_text = server_js_path.read_text(encoding="utf-8")
    assert "Service-Worker-Allowed" not in server_text
    assert "manifest+json" not in server_text
    assert "STATIC_DIR" not in server_text
    assert "res.writeHead(404" in server_text

    ui_theme_text = (root / "ui_theme.py").read_text(encoding="utf-8")
    assert "render_pwa_install_and_offline_widget" not in ui_theme_text
    assert "pwa-toggle-btn" not in ui_theme_text

    app_text = (root / "app.py").read_text(encoding="utf-8")
    assert "render_pwa_install_and_offline_widget" not in app_text

    preview_html = web_bridge._handle("render_preview_html", {})["html"]
    assert "pwaInstallBtn" not in preview_html
    assert "pwaGuideLink" not in preview_html
    assert "offlineBanner" not in preview_html
    assert "serviceWorker" not in preview_html
    assert "manifest.webmanifest" not in preview_html
    assert "AbortController" in preview_html


def test_openrouter_env_config_models_endpoint_and_voice_guidance() -> None:
    """Verify OpenRouter reads key/model strictly from env (never guesses), lists /models, and keeps Web Speech voice flow."""
    import io as _io
    import json as _json
    import urllib.request as _urllib_req

    old_key = os.environ.get("OPENROUTER_API_KEY")
    old_model = os.environ.get("OPENROUTER_MODEL")
    orig_urlopen = _urllib_req.urlopen
    captured_urls: list[str] = []

    class _FakeResp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        captured_urls.append(url)
        assert timeout == intake_ai.TIMEOUT_SECONDS == 8
        payload = {
            "data": [
                {
                    "id": "google/gemini-2.5-flash-lite",
                    "name": "Google: Gemini 2.5 Flash Lite",
                    "architecture": {"input_modalities": ["text", "image"]},
                    "context_length": 1048576,
                    "pricing": {"prompt": "0.0000001"},
                }
            ]
        }
        return _FakeResp(_json.dumps(payload).encode("utf-8"))

    try:
        # Unset model must NEVER be guessed silently
        os.environ["OPENROUTER_API_KEY"] = "sk-or-test-123456"
        os.environ.pop("OPENROUTER_MODEL", None)
        assert get_openrouter_api_key() == "sk-or-test-123456"
        assert get_openrouter_model() == ""
        status_missing = get_openrouter_status()
        assert status_missing["api_key_configured"] is True
        assert status_missing["model_configured"] is False
        assert status_missing["configured"] is False

        no_model_res = parse_surplus_intake(KANNADA_SAMPLE_NOTE)
        assert no_model_res["ok"] is True
        assert no_model_res["provider"] == "local"
        assert no_model_res["fallback_reason"] == "no_model"

        # /models endpoint listing
        _urllib_req.urlopen = _fake_urlopen
        models = list_openrouter_models()
        assert len(models) == 1
        assert models[0]["id"] == "google/gemini-2.5-flash-lite"
        assert "image" in models[0]["input_modalities"]
        assert captured_urls and captured_urls[0].endswith("/models")

        # Raw audio clip returns Web Speech guidance rather than calling external audio APIs
        raw_audio_res = transcribe_voice_intake(audio_bytes=b"RIFF0000WAVEfmt ", audio_mime="audio/wav")
        assert raw_audio_res["ok"] is False
        assert "Live Browser Dictation" in raw_audio_res["message"]
    finally:
        _urllib_req.urlopen = orig_urlopen
        if old_key is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = old_key
        if old_model is None:
            os.environ.pop("OPENROUTER_MODEL", None)
        else:
            os.environ["OPENROUTER_MODEL"] = old_model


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


def test_openrouter_json_and_vision_timeout_fallback() -> None:
    """Verify OpenRouter /chat/completions strict JSON, vision image_url payload, 8s timeout, and offline fallback."""
    import io as _io
    import json as _json
    import urllib.request as _urllib_req

    old_key = os.environ.get("OPENROUTER_API_KEY")
    old_model = os.environ.get("OPENROUTER_MODEL")
    orig_urlopen = _urllib_req.urlopen
    seen_payloads: list[dict] = []
    mode = {"behavior": "ok"}

    class _FakeResp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _fake_urlopen(req, timeout=None):
        assert timeout == 8
        assert req.full_url.endswith("/chat/completions")
        body = _json.loads(req.data.decode("utf-8"))
        seen_payloads.append(body)
        if mode["behavior"] == "timeout":
            raise TimeoutError("timed out")
        return _FakeResp(
            _json.dumps(
                {
                    "model": body["model"],
                    "choices": [
                        {
                            "message": {
                                "content": '{"food_name":"Mysore Pak & Pulao","is_veg":true,"quantity":55,"safe_hours":4.0,"perishability_type":"perishable"}'
                            }
                        }
                    ],
                }
            ).encode("utf-8")
        )

    try:
        os.environ["OPENROUTER_API_KEY"] = "sk-or-test-key"
        os.environ["OPENROUTER_MODEL"] = "google/gemini-2.5-flash-lite"
        _urllib_req.urlopen = _fake_urlopen

        # 1. Multimodal image_url payload + strict JSON normalization
        res_ok = parse_surplus_intake(
            text="55 plates mysore pak and pulao",
            image_bytes=b"\xff\xd8\xff\xe0testjpeg",
            image_mime="image/jpeg",
        )
        assert res_ok["ok"] is True
        assert res_ok["provider"] == "openrouter"
        assert res_ok["model_used"] == "google/gemini-2.5-flash-lite"
        assert res_ok["food_name"] == "Mysore Pak & Pulao"
        assert res_ok["quantity"] == 55
        user_content = seen_payloads[0]["messages"][1]["content"]
        assert isinstance(user_content, list)
        assert any(part.get("type") == "image_url" for part in user_content)

        # 2. 8s timeout cleanly cascades to local keyword parser without losing the surplus details
        mode["behavior"] = "timeout"
        res_to = parse_surplus_intake(KANNADA_SAMPLE_NOTE)
        assert res_to["ok"] is True
        assert res_to["provider"] == "local"
        assert res_to["fallback_reason"] == "timeout"

        # 3. offline_mode=True guarantees zero network calls
        calls_before = len(seen_payloads)
        off_res = parse_surplus_intake(HINDI_SAMPLE_NOTE, offline_mode=True)
        assert off_res["ok"] is True and off_res["source"] == "offline_mode"
        assert len(seen_payloads) == calls_before
    finally:
        _urllib_req.urlopen = orig_urlopen
        if old_key is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = old_key
        if old_model is None:
            os.environ.pop("OPENROUTER_MODEL", None)
        else:
            os.environ["OPENROUTER_MODEL"] = old_model


def test_volunteer_driver_opt_in_offers_ranking_and_escalation() -> None:
    """Verify opt-in driver_offers workflow: NGO without vehicle creates offer without auto-assigning, decline/15m timeout escalates, accept attaches."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime.now()
        ngos = {n["name"]: n for n in get_ngos(verified_only=True, db_path=db_path)}
        karuna = ngos["Karuna Night Shelter Mysuru"]
        assert not bool(karuna["has_vehicle"])

        # Post a 50-meal batch (fits all 4 volunteer drivers) and rank drivers
        res = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Bisi Bele Bath",
            quantity=50,
            is_veg=True,
            safe_hours=4.0,
            fssai_confirmed=True,
            cooked_at=now,
            now=now,
            db_path=db_path,
        )
        lid = int(res["listing_id"])

        # Simulate Karuna Night Shelter accepting an NGO offer -> should create Priority #1 driver offer WITHOUT attaching assigned_driver
        with get_connection(db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO offers (listing_id, ngo_id, status, reply_minutes, escalated_rank, is_broadcast, created_at)
                VALUES (?, ?, 'pending', NULL, 1, 0, ?)
                """,
                (lid, karuna["id"], now.isoformat(timespec="seconds")),
            )
            ngo_offer_id = int(cur.lastrowid)
            conn.commit()

        ngo_acc = respond_to_offer(
            offer_id=ngo_offer_id,
            accepted=True,
            reply_minutes=4.0,
            outcome="accepted",
            now=now,
            db_path=db_path,
        )
        assert ngo_acc["ngo_needs_driver"] is True
        drv_offer_1 = ngo_acc["driver_offer"]
        assert drv_offer_1["created"] is True
        assert drv_offer_1["escalated_rank"] == 1

        # Verify assigned_driver is STILL NULL before driver opts in
        with get_connection(db_path) as conn:
            listing_row = conn.execute("SELECT assigned_driver FROM listings WHERE id = ?", (lid,)).fetchone()
        assert listing_row["assigned_driver"] is None

        # Driver #1 portal sees the incoming offer, and declining logs 'declined' + escalates to Driver #2
        p1 = get_driver_portal_data(drv_offer_1["driver_name"], db_path=db_path)
        assert any(o["driver_offer_id"] == drv_offer_1["driver_offer_id"] for o in p1["incoming_driver_offers"])

        dec_res = respond_to_driver_offer(
            driver_offer_id=drv_offer_1["driver_offer_id"],
            accepted=False,
            reply_minutes=5.0,
            outcome="declined",
            now=now + timedelta(minutes=5),
            db_path=db_path,
        )
        assert dec_res["offer_status"] == "declined"
        assert dec_res["assigned_driver"] is None
        esc_2 = dec_res["escalation"]
        assert esc_2["escalated"] is True
        assert esc_2["driver_username"] != drv_offer_1["driver_username"]

        # Simulate 15-minute timeout on Driver #2 -> logs 'ignored' and opens broadcast pool to remaining eligible drivers
        timed_events = enforce_driver_offer_timeouts(
            now=now + timedelta(minutes=21),
            timeout_minutes=15.0,
            db_path=db_path,
        )
        assert len(timed_events) == 1
        assert timed_events[0]["broadcasted"] is True
        remaining_names = timed_events[0]["driver_names"]
        assert len(remaining_names) >= 1

        # One of the broadcast drivers accepts -> NOW listings.assigned_driver is populated & sibling pending offers expire
        chosen_bcast_offer_id = timed_events[0]["offers"][0]["driver_offer_id"]
        acc_drv = respond_to_driver_offer(
            driver_offer_id=chosen_bcast_offer_id,
            accepted=True,
            reply_minutes=2.5,
            outcome="accepted",
            now=now + timedelta(minutes=23),
            db_path=db_path,
        )
        assert acc_drv["offer_status"] == "accepted"
        assert acc_drv["assigned_driver"] is not None

        with get_connection(db_path) as conn:
            final_listing = conn.execute("SELECT assigned_driver FROM listings WHERE id = ?", (lid,)).fetchone()
            hist = get_driver_offer_history(db_path=db_path)
        assert acc_drv["driver_name"] in final_listing["assigned_driver"]
        statuses_for_lid = [h["offer_status"] for h in hist if int(h["listing_id"]) == lid]
        assert "declined" in statuses_for_lid
        assert "ignored" in statuses_for_lid
        assert "accepted" in statuses_for_lid

        # Ranking returns plain-English explanation and composite score
        ranked = rank_drivers_for_listing(quantity=50, donor_lat=12.322, donor_lng=76.631, db_path=db_path)
        assert ranked
        assert all("explanation" in r and "score" in r for r in ranked)

        # NGO WITH its own vehicle can still send/reopen opt-in driver offers, and open-pickup opt-in closes pending offers cleanly
        annadata = ngos["Annadata Foundation Mysuru"]
        assert bool(annadata["has_vehicle"])
        res2 = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Masala Dosa & Sambar",
            quantity=35,
            is_veg=True,
            safe_hours=4.0,
            fssai_confirmed=True,
            cooked_at=now,
            now=now,
            db_path=db_path,
        )
        lid2 = int(res2["listing_id"])
        off2 = create_priority_offer(listing_id=lid2, ngo_id=annadata["id"], created_at=now, db_path=db_path)
        respond_to_offer(off2["offer_id"], accepted=True, reply_minutes=2.0, now=now, db_path=db_path)

        avail_drivers = [d for d in get_volunteer_driver_statuses(quantity=35, db_path=db_path) if d["eligible"]]
        assert len(avail_drivers) >= 2
        d_target = avail_drivers[0]
        d_optin = avail_drivers[1]

        targeted_drv = create_priority_driver_offer(
            listing_id=lid2,
            driver_username=d_target["username"],
            created_at=now,
            db_path=db_path,
        )
        assert targeted_drv["created"] is True
        assert targeted_drv["driver_username"] == d_target["username"]

        # Another eligible driver opts into the claimed batch directly via Available Pickups
        opt_res = opt_in_open_pickup_driver(
            listing_id=lid2,
            driver_name=d_optin["name"],
            now=now + timedelta(minutes=2),
            db_path=db_path,
        )
        assert opt_res["assigned"] is True
        with get_connection(db_path) as conn:
            d_rows = conn.execute(
                "SELECT driver_username, status FROM driver_offers WHERE listing_id = ?",
                (lid2,),
            ).fetchall()
        by_user = {r["driver_username"]: r["status"] for r in d_rows}
        assert by_user[d_target["username"]] == "expired"
        assert by_user[d_optin["username"]] == "accepted"

        # Broadcast with include_previously_declined=True can reopen driver pool if all prior offers closed without acceptance
        res3 = create_listing(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Veg Fried Rice",
            quantity=40,
            is_veg=True,
            safe_hours=4.0,
            fssai_confirmed=True,
            cooked_at=now,
            now=now,
            db_path=db_path,
        )
        lid3 = int(res3["listing_id"])
        off3 = create_priority_offer(listing_id=lid3, ngo_id=annadata["id"], created_at=now, db_path=db_path)
        respond_to_offer(off3["offer_id"], accepted=True, reply_minutes=2.0, now=now, db_path=db_path)
        reopen_bcast = broadcast_to_remaining_drivers(
            listing_id=lid3,
            created_at=now,
            include_previously_declined=True,
            db_path=db_path,
        )
        assert reopen_bcast["broadcasted"] is True
        assert len(reopen_bcast["driver_names"]) >= 1


def test_bugfix_regressions_split_whatsapp_and_session_persistence() -> None:
    """Regression suite for multi-NGO split, WhatsApp URL, OpenRouter JSON fences, and Task 2 persistent DB sessions."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        small_plan = plan_multi_ngo_split(quantity=40, is_veg=True, max_distance_km=12.0, force_split=False, db_path=db_path)
        assert small_plan["recommended"] is False
        assert isinstance(small_plan["reason"], str) and len(small_plan["reason"]) > 10

        forced_plan = plan_multi_ngo_split(quantity=260, is_veg=True, max_distance_km=12.0, force_split=True, db_path=db_path)
        assert forced_plan["recommended"] is True
        assert len(forced_plan["allocations"]) >= 2
        for alloc in forced_plan["allocations"]:
            assert alloc["max_assignable"] == alloc["max_capacity"]
            assert alloc["max_assignable"] >= alloc["quantity"]

        # Persistent auth session creation, lookup, expiry, and revocation + non-destructive schema upgrade check
        now = datetime.now()
        tok = create_auth_session("admin", "admin", ttl_hours=2, now=now, db_path=db_path)
        restored = get_auth_session(tok, now=now + timedelta(minutes=30), db_path=db_path)
        assert restored is not None and restored["username"] == "admin" and restored["role"] == "admin"
        assert get_auth_session(tok, now=now + timedelta(hours=3), db_path=db_path) is None
        delete_auth_session(tok, db_path=db_path)
        assert get_auth_session(tok, now=now, db_path=db_path) is None
        assert ensure_schema_current(db_path) is True

    # WhatsApp dispatch URL preserves legacy phone alias and deadline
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

    # OpenRouter fenced JSON extraction
    parsed_fenced = intake_ai._extract_openrouter_json(
        {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{"food_name": "Chicken Biryani", "is_veg": false, "quantity": 75, "safe_hours": 3.5, "perishability_type": "perishable"}\n```'
                    }
                }
            ]
        }
    )
    assert parsed_fenced["food_name"] == "Chicken Biryani"
    assert parsed_fenced["is_veg"] is False
    assert parsed_fenced["quantity"] == 75

    # Browser voice widget targets 'surplus food note' aria-label without mentioning Gemini AI
    voice_html = build_browser_voice_dictation_html("dark")
    assert "surplus food note" in voice_html
    assert "gemini" not in voice_html.lower()


def test_openrouter_model_switching_on_timeout_and_errors() -> None:
    """Verify OpenRouter tries configured models in order on timeout/429, stops on 401 auth error, and falls back locally if all fail."""
    import io as _io
    import json as _json
    import urllib.error as _urllib_err
    import urllib.request as _urllib_req

    old_key = os.environ.get("OPENROUTER_API_KEY")
    old_model = os.environ.get("OPENROUTER_MODEL")
    old_fb = os.environ.get("OPENROUTER_FALLBACK_MODELS")
    orig_urlopen = _urllib_req.urlopen
    tried_models: list[str] = []
    fail_mode: dict[str, str] = {}

    class _FakeResp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _fake_urlopen(req, timeout=None):
        assert timeout == 8
        body = _json.loads(req.data.decode("utf-8"))
        model = body["model"]
        tried_models.append(model)
        err_kind = fail_mode.get(model, "ok")
        if err_kind == "timeout":
            raise TimeoutError("timed out")
        if err_kind == "429":
            raise _urllib_err.HTTPError(
                req.full_url,
                429,
                "Too Many Requests",
                {},
                _io.BytesIO(b'{"error":{"message":"Rate limit exceeded"}}'),
            )
        if err_kind == "401":
            raise _urllib_err.HTTPError(
                req.full_url,
                401,
                "Unauthorized",
                {},
                _io.BytesIO(b'{"error":{"message":"Invalid API key"}}'),
            )
        return _FakeResp(
            _json.dumps(
                {
                    "model": model,
                    "choices": [
                        {
                            "message": {
                                "content": '{"food_name":"Veg Pulao & Sambar","is_veg":true,"quantity":45,"safe_hours":4.0,"perishability_type":"perishable"}'
                            }
                        }
                    ],
                }
            ).encode("utf-8")
        )

    try:
        os.environ["OPENROUTER_API_KEY"] = "sk-or-test-failover"
        os.environ["OPENROUTER_MODEL"] = "slow/primary-model"
        os.environ["OPENROUTER_FALLBACK_MODELS"] = "busy/backup-one, fast/backup-two"
        assert get_openrouter_models() == [
            "slow/primary-model",
            "busy/backup-one",
            "fast/backup-two",
        ]
        st_info = get_openrouter_status()
        assert st_info["model"] == "slow/primary-model"
        assert st_info["fallback_models"] == ["busy/backup-one", "fast/backup-two"]

        _urllib_req.urlopen = _fake_urlopen

        # 1. Primary times out (>8s) and backup #1 hits 429 -> automatically switches to backup #2
        fail_mode.clear()
        fail_mode["slow/primary-model"] = "timeout"
        fail_mode["busy/backup-one"] = "429"
        tried_models.clear()
        res_switch = parse_surplus_intake("45 plates hot veg pulao and sambar safe 4 hours")
        assert tried_models == ["slow/primary-model", "busy/backup-one", "fast/backup-two"]
        assert res_switch["ok"] is True
        assert res_switch["provider"] == "openrouter"
        assert res_switch["model_used"] == "fast/backup-two"
        assert "switched from slow/primary-model" in res_switch["message"]

        # 2. Comma-separated OPENROUTER_MODEL alone also works without OPENROUTER_FALLBACK_MODELS
        os.environ.pop("OPENROUTER_FALLBACK_MODELS", None)
        os.environ["OPENROUTER_MODEL"] = "slow/model-a, fast/model-b"
        fail_mode.clear()
        fail_mode["slow/model-a"] = "timeout"
        tried_models.clear()
        res_csv = suggest_expiry_window(
            "Vegetable Pulao",
            perishability_type="perishable",
            use_ai=True,
        )
        assert tried_models == ["slow/model-a", "fast/model-b"]
        assert res_csv["provider"] == "openrouter"
        assert res_csv["model_used"] == "fast/model-b"

        # 3. 401 auth error stops immediately without calling remaining backup models
        fail_mode.clear()
        fail_mode["slow/model-a"] = "401"
        tried_models.clear()
        res_auth = parse_surplus_intake("30 plates veg pulao safe 4 hours")
        assert tried_models == ["slow/model-a"]
        assert res_auth["provider"] == "local"
        assert res_auth["fallback_reason"] == "auth_error"

        # 4. All models timing out still cascades cleanly to local keyword parser
        fail_mode["slow/model-a"] = "timeout"
        fail_mode["fast/model-b"] = "timeout"
        tried_models.clear()
        res_all_to = parse_surplus_intake("30 plates veg pulao safe 4 hours")
        assert tried_models == ["slow/model-a", "fast/model-b"]
        assert res_all_to["ok"] is True
        assert res_all_to["provider"] == "local"
        assert res_all_to["fallback_reason"] == "timeout"
    finally:
        _urllib_req.urlopen = orig_urlopen
        if old_key is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = old_key
        if old_model is None:
            os.environ.pop("OPENROUTER_MODEL", None)
        else:
            os.environ["OPENROUTER_MODEL"] = old_model
        if old_fb is None:
            os.environ.pop("OPENROUTER_FALLBACK_MODELS", None)
        else:
            os.environ["OPENROUTER_FALLBACK_MODELS"] = old_fb


def test_allergen_detection_propagation_and_exports() -> None:
    """Verify FSSAI/Indian allergen normalization, multilingual intake detection, split inheritance, portal views, WhatsApp, CSV, and FSSAI cert."""
    # 1. Canonicalization & custom notes
    csv_tags, clean_note = normalize_allergens(
        ["ghee", "cashews", "Peanuts", "unknown spice"],
        "  Shared   wok with coconut  ",
    )
    assert csv_tags == "Dairy / Milk, Peanuts, Tree Nuts"
    assert "Shared wok with coconut" in clean_note
    assert "unknown spice" in clean_note
    assert "Dairy / Milk" in format_allergen_display(csv_tags, clean_note)
    assert format_allergen_display("", "") == "None declared"

    # 2. Multilingual EN/KN/HI inference + negation guard
    en_tags, en_note = infer_allergens_from_food("Paneer Butter Masala & Naan", "Prepared with cashew gravy, shared nut kitchen")
    assert "Dairy / Milk" in en_tags
    assert "Gluten / Wheat" in en_tags
    assert "Tree Nuts" in en_tags
    assert "shared" in en_note.lower()

    neg_tags, _ = infer_allergens_from_food("Steamed Rice & Dal", "dairy-free and nut-free preparation")
    assert "Dairy / Milk" not in neg_tags
    assert "Tree Nuts" not in neg_tags

    kn_parsed = parse_surplus_intake("40 ಪ್ಲೇಟ್ ಮೊಸರನ್ನ ಮತ್ತು ಗೋಡಂಬಿ ಪಾಯಸ 3 ಗಂಟೆ ಸುರಕ್ಷಿತ", offline_mode=True)
    assert kn_parsed["ok"] is True
    assert "Dairy / Milk" in kn_parsed["allergens"]
    assert "Tree Nuts" in kn_parsed["allergens"]

    hi_parsed = parse_surplus_intake("50 प्लेट पनीर बटर मसाला और चपाती 4 घंटे सुरक्षित", offline_mode=True)
    assert hi_parsed["ok"] is True
    assert "Dairy / Milk" in hi_parsed["allergens"]
    assert "Gluten / Wheat" in hi_parsed["allergens"]

    with tempfile.TemporaryDirectory() as tmp:
        db_path = _make_seeded_db(Path(tmp))
        now = datetime(2026, 11, 30, 19, 0, 0)

        # 3. Informational-only: NGOs with Veg-Only or standard policies are NOT blocked by allergen tags
        split_res = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Vegetable Pulao & Cashew Kurma",
            quantity=230,
            is_veg=True,
            safe_hours=4.0,
            storage_mode="Hot Held (>60°C)",
            temperature_c=68.0,
            allergens=["Dairy / Milk", "Tree Nuts"],
            allergen_notes="=cmd|' /C calc'!A0 Shared kitchen <script>alert(9)</script>",
            auto_split=True,
            now=now,
            db_path=db_path,
        )
        assert split_res["accepted"] is True
        assert split_res["was_split"] is True
        assert "Dairy / Milk, Tree Nuts" == split_res["allergens"]

        # All child split batches inherit normalized allergens and allergen_notes
        audit = get_donations_audit_log(db_path=db_path)
        split_lids = [int(d["listing_id"]) for d in split_res["dispatches"]]
        split_rows = [r for r in audit if int(r["id"]) in split_lids]
        assert len(split_rows) == len(split_lids)
        for row in split_rows:
            assert row["allergens"] == "Dairy / Milk, Tree Nuts"
            assert "Shared kitchen" in row["allergen_notes"]

        # Verify NGO portal incoming offers carry allergen metadata
        first_dispatch = split_res["dispatches"][0]
        ngo_portal = get_ngo_portal_data(int(first_dispatch["ngo_id"]), db_path=db_path)
        matching_offers = [o for o in ngo_portal["priority_offers"] if int(o["listing_id"]) == int(first_dispatch["listing_id"])]
        assert len(matching_offers) == 1
        assert matching_offers[0]["allergens"] == "Dairy / Milk, Tree Nuts"

        # 4. CSV sanitization, FSSAI certificate XSS escaping & warning, WhatsApp URL, and OSM map popup
        csv_out = build_audit_csv(split_rows[:1])
        assert "Allergens" in csv_out.splitlines()[0]
        assert "Allergen Notes" in csv_out.splitlines()[0]
        assert "'=cmd|" in csv_out

        cert_html = build_fssai_handover_certificate_html(split_lids[0], db_path=db_path)
        assert "ALLERGEN WARNING" in cert_html
        assert "Dairy / Milk, Tree Nuts" in cert_html
        assert "<script>alert(9)</script>" not in cert_html
        assert "&lt;script&gt;alert(9)&lt;/script&gt;" in cert_html

        wa_url = build_whatsapp_dispatch_url(
            listing_id=split_lids[0],
            food_item="Vegetable Pulao & Cashew Kurma",
            quantity=120,
            donor_name="Gokulam Grand Banquet",
            donor_location="Gokulam 3rd Stage, Mysuru",
            allergens="Dairy / Milk, Tree Nuts",
            allergen_notes="Prepared with ghee",
            recipient_phone="9845012345",
        )
        assert "Allergens%3A" in wa_url
        assert "Dairy" in wa_url and "Tree" in wa_url

        overlay = get_map_overlay_data(db_path=db_path)
        assert any(r.get("allergens") == "Dairy / Milk, Tree Nuts" for r in overlay["active_routes"])
        map_html = build_mysuru_osm_html(
            center_lat=12.3072,
            center_lng=76.6420,
            radius_km=8.0,
            ngos=overlay["ngos"],
            kitchens=overlay["kitchens"],
            routes=overlay["active_routes"],
        )
        assert "Dairy / Milk, Tree Nuts" in map_html
        assert "innerHTML" not in map_html


def test_allergen_schema_migration_and_web_bridge() -> None:
    """Verify additive migration adds allergen columns on legacy DBs and web_bridge supports allergens end-to-end."""
    with tempfile.TemporaryDirectory() as tmp:
        legacy_db = Path(tmp) / "legacy.db"
        seed_database(legacy_db, reset=True)
        # Drop allergen columns by recreating listings without them to simulate legacy DB
        with get_connection(legacy_db) as conn:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(listings)").fetchall()]
            assert "allergens" in cols and "allergen_notes" in cols
            conn.execute("ALTER TABLE listings DROP COLUMN allergens")
            conn.execute("ALTER TABLE listings DROP COLUMN allergen_notes")
            conn.commit()
            cols_after_drop = [r["name"] for r in conn.execute("PRAGMA table_info(listings)").fetchall()]
            assert "allergens" not in cols_after_drop

        assert ensure_schema_current(legacy_db) is True
        with get_connection(legacy_db) as conn:
            cols_migrated = [r["name"] for r in conn.execute("PRAGMA table_info(listings)").fetchall()]
        assert "allergens" in cols_migrated
        assert "allergen_notes" in cols_migrated

        # Verify web_bridge bootstrap, parse_intake, and post_surplus work cleanly with allergens
        old_default = web_bridge.DEFAULT_DB_PATH
        try:
            web_bridge.DEFAULT_DB_PATH = legacy_db
            boot = web_bridge._handle("bootstrap", {})
            assert boot["ok"] is True
            assert list(FSSAI_ALLERGENS) == boot["fssai_allergens"]

            parsed_res = web_bridge._handle(
                "parse_intake",
                {"sentence": "45 plates paneer butter masala and naan safe 4 hours"},
            )
            assert parsed_res["ok"] is True
            assert "Dairy / Milk" in parsed_res["parsed"]["allergens"]
            assert "Gluten / Wheat" in parsed_res["parsed"]["allergens"]

            post_res = web_bridge._handle(
                "post_surplus",
                {
                    "donor_name": "Gokulam Grand Banquet",
                    "location": "Gokulam 3rd Stage, Mysuru",
                    "food_item": "Peanut Chutney & Idli",
                    "quantity": 40,
                    "is_veg": True,
                    "safe_hours": 4.0,
                    "fssai_confirmed": True,
                    "storage_mode": "Hot Held (>60°C)",
                    "temperature_c": 66.0,
                    "allergens": ["Peanuts"],
                    "allergen_notes": "Contains roasted peanuts",
                    "expiry_approved": True,
                },
            )
            assert post_res["ok"] is True
            assert post_res["result"]["accepted"] is True
            assert post_res["result"]["allergens"] == "Peanuts"
            assert post_res["result"]["allergen_notes"] == "Contains roasted peanuts"
        finally:
            web_bridge.DEFAULT_DB_PATH = old_default


def test_seeded_driver_offers_and_debiasing_features() -> None:
    """Verify seeded driver offer history, debiased context features, exposure weights, and 0..23h handling."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "debias.db"
        summary = seed_database(db_path, reset=True)
        assert summary["driver_offers"] >= 20

        # All 4 volunteer drivers start unbusy with 0 meals in the last 24h, yet have historical training data
        drv_stats = get_driver_stats(db_path=db_path)
        assert len(drv_stats) == 4
        for drv in drv_stats:
            assert not bool(drv["is_busy"])
            assert int(drv["daily_load_meals"]) == 0
            assert int(drv["total_decided"]) >= 2

        drv_hist = get_driver_offer_history(db_path=db_path)
        assert len(drv_hist) >= 20
        statuses = {row["offer_status"] for row in drv_hist}
        assert "accepted" in statuses
        assert any(s in statuses for s in ("declined", "ignored"))
        for row in drv_hist:
            assert 0.0 < float(row["capacity_utilization"]) <= 1.5
            assert row["has_vehicle"] == 1
            assert row["is_veg"] in (0, 1)
            assert row["is_broadcast"] in (0, 1)
            assert int(row["escalated_rank"]) >= 1

        ngo_hist = get_offer_history(db_path=db_path)
        assert len(ngo_hist) >= 100
        for row in ngo_hist:
            assert 0.0 < float(row["capacity_utilization"]) <= 1.5
            assert row["has_vehicle"] in (0, 1)
            assert row["is_veg"] in (0, 1)
            assert row["is_broadcast"] in (0, 1)
            assert int(row["escalated_rank"]) >= 1

        # Exposure sample weighting stays bounded and down-weights over-exposed entities while up-weighting broadcast stages
        synthetic = (
            [{"ngo_name": "Heavy", "accepted": 1, "is_broadcast": 0, "escalated_rank": 1} for _ in range(16)]
            + [{"ngo_name": "Light", "accepted": 1, "is_broadcast": 0, "escalated_rank": 1} for _ in range(4)]
            + [{"ngo_name": "Heavy", "accepted": 0, "is_broadcast": 1, "escalated_rank": 3} for _ in range(4)]
            + [{"ngo_name": "Light", "accepted": 0, "is_broadcast": 0, "escalated_rank": 1} for _ in range(4)]
        )
        weights = compute_exposure_sample_weights(synthetic, entity_col="ngo_name")
        assert len(weights) == len(synthetic)
        assert all(0.45 <= w <= 2.4 for w in weights)
        heavy_primary_w = weights[0]
        light_primary_w = weights[16]
        assert light_primary_w > heavy_primary_w
        heavy_bcast_neg_w = weights[20]
        heavy_nonbcast_same_count_neg = compute_exposure_sample_weights(
            [
                {"ngo_name": "A", "accepted": 0, "is_broadcast": 0, "escalated_rank": 1},
                {"ngo_name": "A", "accepted": 0, "is_broadcast": 1, "escalated_rank": 3},
                {"ngo_name": "B", "accepted": 1, "is_broadcast": 0, "escalated_rank": 1},
                {"ngo_name": "B", "accepted": 1, "is_broadcast": 0, "escalated_rank": 1},
            ],
            entity_col="ngo_name",
        )
        assert heavy_nonbcast_same_count_neg[1] > heavy_nonbcast_same_count_neg[0]
        assert heavy_bcast_neg_w > 0

        # Morning hours (< 12) must not be clamped up to 12, and counterfactual inference forces is_broadcast = 0
        train_feat = prepare_debias_feature_row(
            {
                "ngo_name": "Karuna Night Shelter",
                "distance_km": 3.4,
                "hour_of_day": 8,
                "weekday": "Tuesday",
                "quantity": 60,
                "capacity": 80,
                "has_vehicle": False,
                "is_veg": True,
                "is_broadcast": 1,
                "escalated_rank": 3,
            },
            entity_col="ngo_name",
            neutral_inference=False,
        )
        assert train_feat["hour_of_day"] == 8
        assert train_feat["capacity_utilization"] == 0.75
        assert train_feat["has_vehicle"] == 0
        assert train_feat["is_broadcast"] == 1

        infer_feat = prepare_debias_feature_row(
            {
                "ngo_name": "Karuna Night Shelter",
                "distance_km": 3.4,
                "hour_of_day": 8,
                "weekday": "Tuesday",
                "quantity": 60,
                "capacity": 80,
                "has_vehicle": False,
                "is_veg": True,
                "is_broadcast": 1,
                "escalated_rank": 3,
            },
            entity_col="ngo_name",
            neutral_inference=True,
        )
        assert infer_feat["hour_of_day"] == 8
        assert infer_feat["is_broadcast"] == 0


def test_insufficient_portions_rejected_without_clamping() -> None:
    """Verify '1 portion of biryani' is never silently clamped to 5 and raises insufficient portions error across parser, UI rules, API, and DB."""
    parsed = parse_surplus_intake("1 portion of biryani", offline_mode=True)
    assert parsed["ok"] is True
    assert parsed["quantity"] == 1
    assert parsed["quantity_explicit"] is True
    assert "biryani" in parsed["food_name"].lower()

    est = estimate_portions_from_input(
        text="1 portion of biryani",
        container_hint="1 x Individual Meal Boxes (1 portion each)",
        offline_mode=True,
    )
    assert est["estimated_portions"] == 1

    bad_port = validate_portion_count(1)
    assert bad_port["is_valid"] is False
    assert bad_port["quantity"] == 1
    assert "insufficient portions" in bad_port["reason"].lower()

    ok_port = validate_portion_count(5)
    assert ok_port["is_valid"] is True

    root = Path(__file__).resolve().parent.parent
    portal_text = (root / "portal_views.py").read_text(encoding="utf-8")
    assert 'fc2.number_input("Portions", min_value=1, max_value=600, step=1, key=k_qty)' in portal_text
    assert "validate_portion_count(ext_qty, minimum=MIN_SURPLUS_PORTIONS)" in portal_text
    assert "validate_portion_count(quantity_override, minimum=MIN_SURPLUS_PORTIONS)" in portal_text

    bridge_parse = web_bridge._handle(
        "parse_intake",
        {"sentence": "1 portion of biryani", "offline_mode": True},
    )
    assert bridge_parse["ok"] is False
    assert bridge_parse["code"] == "insufficient_portions"
    assert bridge_parse["quantity"] == 1
    assert "insufficient portions" in bridge_parse["error"].lower()

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test.db"
        seed_database(db_file, reset=True)

        raised_val = False
        try:
            create_listing(
                donor_name="Gokulam Grand Banquet",
                location="Gokulam 3rd Stage, Mysuru",
                food_item="Biryani",
                quantity=1,
                is_veg=True,
                db_path=db_file,
            )
        except ValueError as exc:
            raised_val = True
            assert "insufficient portions" in str(exc).lower()
        assert raised_val is True

        dispatch_res = create_and_dispatch_surplus(
            donor_name="Gokulam Grand Banquet",
            location="Gokulam 3rd Stage, Mysuru",
            food_item="Biryani",
            quantity=1,
            is_veg=True,
            fssai_confirmed=True,
            db_path=db_file,
        )
        assert dispatch_res["accepted"] is False
        assert "insufficient portions" in dispatch_res["reason"].lower()

    old_bridge_db = web_bridge.DEFAULT_DB_PATH
    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            tmp_db = Path(tmpdir) / "bridge_min_test.db"
            seed_database(tmp_db, reset=True)
            web_bridge.DEFAULT_DB_PATH = tmp_db
            bridge_post = web_bridge._handle(
                "post_surplus",
                {
                    "donor_name": "Gokulam Grand Banquet",
                    "location": "Gokulam 3rd Stage, Mysuru",
                    "food_item": "Biryani",
                    "quantity": 1,
                    "is_veg": True,
                    "fssai_confirmed": True,
                },
            )
            assert bridge_post["ok"] is False
            assert bridge_post["code"] == "insufficient_portions"
            assert "insufficient portions" in bridge_post["error"].lower()
        finally:
            web_bridge.DEFAULT_DB_PATH = old_bridge_db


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
        test_postgres_sql_translation_and_pwa_removal,
        test_openrouter_env_config_models_endpoint_and_voice_guidance,
        test_hindi_and_hinglish_intake_and_food_validator,
        test_browser_voice_dictation_widget_html,
        test_openrouter_json_and_vision_timeout_fallback,
        test_volunteer_driver_opt_in_offers_ranking_and_escalation,
        test_bugfix_regressions_split_whatsapp_and_session_persistence,
        test_openrouter_model_switching_on_timeout_and_errors,
        test_allergen_detection_propagation_and_exports,
        test_allergen_schema_migration_and_web_bridge,
        test_seeded_driver_offers_and_debiasing_features,
        test_insufficient_portions_rejected_without_clamping,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} core checks passed.")

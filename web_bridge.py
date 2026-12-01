"""JSON CLI bridge exposing SurplusLink Mysuru Python/SQLite core to the Node.js preview server."""

from __future__ import annotations

import base64
import json
import sys
from datetime import datetime
from typing import Any

from db import (
    DEFAULT_DB_PATH,
    FSSAI_ALLERGENS,
    FSSAI_STORAGE_MODES,
    MYSURU_NEIGHBORHOOD_OPTIONS,
    MYSURU_ZONES,
    NON_PERISHABLE_STORAGE_MODES,
    authenticate_user_detailed,
    create_and_dispatch_surplus,
    create_auth_session,
    create_priority_driver_offer,
    create_priority_offer,
    delete_auth_session,
    enforce_driver_offer_timeouts,
    enforce_pickup_deadlines,
    ensure_schema_current,
    escalate_driver_offer,
    escalate_offer,
    expire_stale_listings,
    get_auth_session,
    get_connection,
    get_demo_accounts,
    get_donor_summary,
    get_driver_portal_data,
    get_impact_summary,
    get_listings,
    get_ngo_portal_data,
    get_ngo_stats,
    get_recent_notifications,
    get_volunteer_driver_statuses,
    handle_claimed_pickup_failure,
    mark_delivered,
    rank_drivers_for_listing,
    rank_ngos_for_listing,
    rescind_listing_by_donor,
    respond_to_driver_offer,
    respond_to_offer,
)
from intake_ai import (
    HINDI_SAMPLE_NOTE,
    KANNADA_SAMPLE_NOTE,
    get_openrouter_status,
    list_openrouter_models,
    parse_surplus_intake,
    suggest_expiry_window,
    validate_food_name_and_suggest,
)
from seed import DEMO_PASSCODES, SAMPLE_DONORS, seed_database


def _ensure_ready() -> None:
    if not ensure_schema_current(DEFAULT_DB_PATH):
        seed_database(DEFAULT_DB_PATH, reset=True)
    expire_stale_listings(db_path=DEFAULT_DB_PATH)
    enforce_pickup_deadlines(db_path=DEFAULT_DB_PATH)
    enforce_driver_offer_timeouts(db_path=DEFAULT_DB_PATH)


def _enrich_listings(listings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with get_connection(DEFAULT_DB_PATH) as conn:
        offer_rows = conn.execute(
            """
            SELECT o.*, n.name AS ngo_name, n.has_vehicle AS ngo_has_vehicle
            FROM offers o
            JOIN ngos n ON n.id = o.ngo_id
            ORDER BY o.id DESC
            """
        ).fetchall()
        driver_offer_rows = conn.execute(
            """
            SELECT *
            FROM driver_offers
            ORDER BY id DESC
            """
        ).fetchall()

    offers_by_listing: dict[int, list[dict[str, Any]]] = {}
    for r in offer_rows:
        lid = int(r["listing_id"])
        offers_by_listing.setdefault(lid, []).append(dict(r))

    doffers_by_listing: dict[int, list[dict[str, Any]]] = {}
    for r in driver_offer_rows:
        lid = int(r["listing_id"])
        doffers_by_listing.setdefault(lid, []).append(dict(r))

    enriched: list[dict[str, Any]] = []
    for item in listings:
        row = dict(item)
        lid = int(row["id"])
        row_offers = offers_by_listing.get(lid, [])
        row_doffers = doffers_by_listing.get(lid, [])
        row["offers"] = row_offers
        row["driver_offers"] = row_doffers
        row["pending_offer"] = next((o for o in row_offers if o["status"] == "pending"), None)
        row["accepted_offer"] = next((o for o in row_offers if o["status"] == "accepted"), None)
        row["pending_driver_offer"] = next((d for d in row_doffers if d["status"] == "pending"), None)
        row["accepted_driver_offer"] = next((d for d in row_doffers if d["status"] == "accepted"), None)
        enriched.append(row)
    return enriched


def _get_role_data(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    role = str(user.get("role") or "")
    if role == "donor":
        donor_name = str(user.get("entity_ref") or user.get("display_name") or "")
        if donor_name:
            return get_donor_summary(donor_name, db_path=DEFAULT_DB_PATH)
    elif role == "ngo":
        raw_ref = user.get("entity_ref")
        if raw_ref:
            try:
                return get_ngo_portal_data(int(raw_ref), db_path=DEFAULT_DB_PATH)
            except Exception:
                return None
    elif role == "driver":
        driver_name = str(user.get("display_name") or user.get("entity_ref") or "")
        if driver_name:
            try:
                return get_driver_portal_data(driver_name, db_path=DEFAULT_DB_PATH)
            except Exception:
                return None
    return None


def _build_bootstrap(sid: str | None = None, selected_listing_id: int | None = None) -> dict[str, Any]:
    _ensure_ready()
    user = get_auth_session(sid, db_path=DEFAULT_DB_PATH) if sid else None

    demo_accounts = get_demo_accounts(db_path=DEFAULT_DB_PATH)
    for acct in demo_accounts:
        acct["demo_passcode"] = DEMO_PASSCODES.get(str(acct["role"]), "")

    listings = _enrich_listings(get_listings(db_path=DEFAULT_DB_PATH))
    if selected_listing_id is None and listings:
        active = next((l for l in listings if l["status"] in ("open", "claimed")), listings[0])
        selected_listing_id = int(active["id"])

    ranked_ngos: list[dict[str, Any]] = []
    ranked_drivers: list[dict[str, Any]] = []
    if selected_listing_id is not None:
        sel = next((l for l in listings if int(l["id"]) == int(selected_listing_id)), None)
        if sel is not None:
            ranked_ngos = rank_ngos_for_listing(
                quantity=int(sel["quantity"]),
                is_veg=bool(sel["is_veg"]),
                donor_lat=sel.get("latitude"),
                donor_lng=sel.get("longitude"),
                perishability_type=str(sel.get("perishability_type") or "perishable"),
                db_path=DEFAULT_DB_PATH,
            )
            ranked_drivers = rank_drivers_for_listing(
                quantity=int(sel["quantity"]),
                donor_lat=sel.get("latitude"),
                donor_lng=sel.get("longitude"),
                exclude_listing_id=int(sel["id"]),
                perishability_type=str(sel.get("perishability_type") or "perishable"),
                db_path=DEFAULT_DB_PATH,
            )

    return {
        "ok": True,
        "user": user,
        "sid": sid if user else "",
        "demo_accounts": demo_accounts,
        "openrouter_status": get_openrouter_status(),
        "impact": get_impact_summary(db_path=DEFAULT_DB_PATH),
        "ngos": get_ngo_stats(db_path=DEFAULT_DB_PATH),
        "drivers": get_volunteer_driver_statuses(db_path=DEFAULT_DB_PATH),
        "listings": listings[:60],
        "selected_listing_id": selected_listing_id,
        "ranked_ngos": ranked_ngos,
        "ranked_drivers": ranked_drivers,
        "notifications": get_recent_notifications(limit=12, db_path=DEFAULT_DB_PATH),
        "neighborhoods": list(MYSURU_NEIGHBORHOOD_OPTIONS),
        "zones": MYSURU_ZONES,
        "perishable_storage_modes": list(FSSAI_STORAGE_MODES),
        "non_perishable_storage_modes": list(NON_PERISHABLE_STORAGE_MODES),
        "fssai_allergens": list(FSSAI_ALLERGENS),
        "sample_donors": [{"name": n, "location": loc} for n, loc in SAMPLE_DONORS],
        "sample_notes": {"kannada": KANNADA_SAMPLE_NOTE, "hindi": HINDI_SAMPLE_NOTE},
        "role_data": _get_role_data(user),
    }


def _handle(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action == "health":
        _ensure_ready()
        return {"ok": True, "service": "surpluslink-mysuru", "openrouter": get_openrouter_status()}

    if action == "bootstrap":
        sid = str(payload.get("sid") or "").strip() or None
        raw_lid = payload.get("selected_listing_id")
        lid = int(raw_lid) if raw_lid not in (None, "", "null") else None
        return _build_bootstrap(sid=sid, selected_listing_id=lid)

    if action == "login":
        _ensure_ready()
        username = str(payload.get("username") or "").strip()
        passcode = str(payload.get("passcode") or "")
        expected_role = str(payload.get("role") or "").strip() or None
        user, status = authenticate_user_detailed(
            username=username,
            passcode=passcode,
            expected_role=expected_role,
            db_path=DEFAULT_DB_PATH,
        )
        if status != "ok" or user is None:
            msg = (
                "Account is pending admin verification."
                if status == "pending"
                else ("Account was rejected." if status == "rejected" else "Invalid username, role, or passcode.")
            )
            return {"ok": False, "error": msg, "status": status}
        sid = create_auth_session(user["username"], user["role"], db_path=DEFAULT_DB_PATH)
        return _build_bootstrap(sid=sid)

    if action == "logout":
        sid = str(payload.get("sid") or "").strip()
        if sid:
            delete_auth_session(sid, db_path=DEFAULT_DB_PATH)
        return _build_bootstrap(sid=None)

    if action == "parse_intake":
        sentence = str(payload.get("sentence") or payload.get("text") or "").strip()
        image_b64 = str(payload.get("image_b64") or "").strip()
        image_mime = str(payload.get("image_mime") or "image/jpeg").strip() or "image/jpeg"
        image_bytes = base64.b64decode(image_b64) if image_b64 else None
        offline_mode = bool(payload.get("offline_mode", False))
        parsed = parse_surplus_intake(
            text=sentence,
            image_bytes=image_bytes,
            image_mime=image_mime,
            offline_mode=offline_mode,
        )
        valid_res = validate_food_name_and_suggest(
            food_name=str(parsed.get("food_name") or ""),
            perishability_type=str(parsed.get("perishability_type") or "perishable"),
            offline_mode=offline_mode,
        )
        expiry_res = suggest_expiry_window(
            food_name=str(parsed.get("food_name") or ""),
            perishability_type=str(parsed.get("perishability_type") or "perishable"),
            storage_mode=str(payload.get("storage_mode") or "Hot Held (>60°C)"),
            is_veg=bool(parsed.get("is_veg", True)),
            offline_mode=offline_mode,
        )
        return {"ok": True, "parsed": parsed, "validation": valid_res, "expiry": expiry_res}

    if action == "post_surplus":
        _ensure_ready()
        temp_raw = payload.get("temperature_c")
        temp_val = float(temp_raw) if temp_raw not in (None, "") else None
        max_dist_raw = payload.get("max_distance_km")
        max_dist = float(max_dist_raw) if max_dist_raw not in (None, "") else None
        res = create_and_dispatch_surplus(
            donor_name=str(payload.get("donor_name") or "Gokulam Grand Banquet"),
            location=str(payload.get("location") or "Gokulam 3rd Stage, Mysuru"),
            food_item=str(payload.get("food_item") or "").strip(),
            quantity=int(payload.get("quantity") or 0),
            is_veg=bool(payload.get("is_veg", True)),
            safe_hours=float(payload.get("safe_hours") or 4.0),
            fssai_confirmed=bool(payload.get("fssai_confirmed", False)),
            storage_mode=str(payload.get("storage_mode") or "Hot Held (>60°C)"),
            temperature_c=temp_val,
            perishability_type=str(payload.get("perishability_type") or "perishable"),
            allergens=payload.get("allergens"),
            allergen_notes=payload.get("allergen_notes"),
            expiry_approved=bool(payload.get("expiry_approved", True)),
            max_distance_km=max_dist,
            auto_split=bool(payload.get("auto_split", True)),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "respond_ngo_offer":
        _ensure_ready()
        res = respond_to_offer(
            offer_id=int(payload["offer_id"]),
            accepted=bool(payload.get("accepted", True)),
            reply_minutes=float(payload.get("reply_minutes", 4.0)),
            outcome=payload.get("outcome"),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "escalate_ngo_offer":
        _ensure_ready()
        res = escalate_offer(
            listing_id=int(payload["listing_id"]),
            timeout_minutes=float(payload.get("timeout_minutes", 15.0)),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "create_priority_offer":
        _ensure_ready()
        res = create_priority_offer(
            listing_id=int(payload["listing_id"]),
            ngo_id=int(payload["ngo_id"]) if payload.get("ngo_id") else None,
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "create_driver_offer":
        _ensure_ready()
        res = create_priority_driver_offer(
            listing_id=int(payload["listing_id"]),
            driver_username=str(payload["driver_username"]).strip() if payload.get("driver_username") else None,
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "respond_driver_offer":
        _ensure_ready()
        res = respond_to_driver_offer(
            driver_offer_id=int(payload["driver_offer_id"]),
            accepted=bool(payload.get("accepted", True)),
            reply_minutes=float(payload.get("reply_minutes", 3.5)),
            outcome=payload.get("outcome"),
            auto_escalate=bool(payload.get("auto_escalate", True)),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "escalate_driver_offer":
        _ensure_ready()
        res = escalate_driver_offer(
            listing_id=int(payload["listing_id"]),
            timeout_minutes=float(payload.get("timeout_minutes", 15.0)),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "mark_delivered":
        _ensure_ready()
        mark_delivered(
            listing_id=int(payload["listing_id"]),
            assigned_driver=payload.get("assigned_driver"),
            handover_pin=str(payload.get("handover_pin") or "").strip() or None,
            require_pin=bool(payload.get("require_pin", True)),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "listing_id": int(payload["listing_id"]), "status": "delivered"}

    if action == "ngo_cancel_pickup":
        _ensure_ready()
        res = handle_claimed_pickup_failure(
            listing_id=int(payload["listing_id"]),
            outcome="ngo_cancelled",
            reason=str(payload.get("reason") or "NGO cancelled pickup"),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "donor_rescind":
        _ensure_ready()
        res = rescind_listing_by_donor(
            listing_id=int(payload["listing_id"]),
            reason=str(payload.get("reason") or "Donor rescinded batch"),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "list_openrouter_models":
        models = list_openrouter_models(
            free_only=bool(payload.get("free_only", False)),
            vision_only=bool(payload.get("vision_only", False)),
        )
        return {"ok": True, "models": models[:60]}

    if action == "reset_demo":
        sid = str(payload.get("sid") or "").strip() or None
        current_user = get_auth_session(sid, db_path=DEFAULT_DB_PATH) if sid else None
        seed_database(DEFAULT_DB_PATH, reset=True)
        new_sid = None
        if current_user:
            try:
                new_sid = create_auth_session(
                    current_user["username"],
                    current_user["role"],
                    db_path=DEFAULT_DB_PATH,
                )
            except Exception:
                new_sid = None
        return _build_bootstrap(sid=new_sid)

    return {"ok": False, "error": f"Unknown bridge action '{action}'."}


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Missing bridge action"}))
        return 1
    action = sys.argv[1]
    raw = sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"Invalid JSON input: {exc}"}))
        return 1

    try:
        result = _handle(action, payload)
        print(json.dumps(result, default=str))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

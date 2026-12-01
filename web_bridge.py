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
    broadcast_to_remaining_drivers,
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
    opt_in_open_pickup_driver,
    rank_drivers_for_listing,
    rank_ngos_for_listing,
    release_pickup_driver,
    rescind_listing_by_donor,
    respond_to_driver_offer,
    respond_to_offer,
)
from intake_ai import (
    HINDI_SAMPLE_NOTE,
    KANNADA_SAMPLE_NOTE,
    estimate_portions_from_input,
    get_openrouter_status,
    infer_allergens_from_food,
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
        portion_res = estimate_portions_from_input(
            text=sentence,
            image_bytes=image_bytes,
            image_mime=image_mime,
            offline_mode=offline_mode,
        )
        inferred_all = infer_allergens_from_food(str(parsed.get("food_name") or sentence))
        if not parsed.get("allergens") and inferred_all:
            parsed["allergens"] = inferred_all
        return {
            "ok": True,
            "parsed": parsed,
            "validation": valid_res,
            "expiry": expiry_res,
            "portion": portion_res,
        }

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

    if action == "broadcast_driver_offers":
        _ensure_ready()
        res = broadcast_to_remaining_drivers(
            listing_id=int(payload["listing_id"]),
            include_previously_declined=bool(payload.get("include_previously_declined", True)),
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

    if action == "opt_in_driver_pickup":
        _ensure_ready()
        res = opt_in_open_pickup_driver(
            listing_id=int(payload["listing_id"]),
            driver_name=str(payload["driver_name"]),
            db_path=DEFAULT_DB_PATH,
        )
        return {"ok": True, "result": res}

    if action == "release_driver_pickup":
        _ensure_ready()
        res = release_pickup_driver(
            listing_id=int(payload["listing_id"]),
            driver_name=str(payload["driver_name"]),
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

    if action == "render_preview_html":
        _ensure_ready()
        return {"ok": True, "html": _build_preview_html()}

    return {"ok": False, "error": f"Unknown bridge action '{action}'."}


def _build_preview_html() -> str:
    """Render a clean, Python-generated web interface for the port-3000 bridge."""
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>SurplusLink — Byte Crew</title>
  <meta name="description" content="Closed-loop surplus cooked food redistribution platform with AI intake, ML NGO ranking, two-stage 15-minute auto-escalation and broadcast, FSSAI delivery logs, weekday forecasting, and 400-donation simulation." />
  <meta property="og:title" content="SurplusLink — Byte Crew" />
  <meta property="og:description" content="Closed-loop surplus cooked food redistribution platform with AI intake, ML NGO ranking, two-stage 15-minute auto-escalation and broadcast, FSSAI delivery logs, weekday forecasting, and 400-donation simulation." />
  <meta name="theme-color" content="#059669" />
  <meta name="mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="default" />
  <meta name="apple-mobile-web-app-title" content="SurplusLink" />
  <link rel="apple-touch-icon" sizes="180x180" href="/app/static/icons/apple-touch-icon.png" />
  <link rel="manifest" href="/app/static/manifest.webmanifest" />
  <style>
    :root {
      --bg: #FAF9F6; --surface: #FFFFFF; --surface-2: #F4F1EA;
      --ink: #111827; --muted: #6B7280; --border: #E5E7EB;
      --accent: #059669; --accent-ink: #FFFFFF; --accent-soft: #ECFDF5;
      --warn: #B45309; --warn-soft: #FFFBEB; --danger: #B91C1C; --danger-soft: #FEF2F2;
    }
    [data-theme="dark"] {
      --bg: #0B1117; --surface: #111827; --surface-2: #161F2C;
      --ink: #F3F4F6; --muted: #9CA3AF; --border: #1F2937;
      --accent: #38BDF8; --accent-ink: #082F49; --accent-soft: rgba(56,189,248,.12);
      --warn: #FBBF24; --warn-soft: rgba(251,191,36,.12); --danger: #F87171; --danger-soft: rgba(248,113,113,.12);
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--ink); line-height: 1.45; }
    .wrap { max-width: 1120px; margin: 0 auto; padding: 20px 18px 48px; }
    .topbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 16px; border-bottom: 1px solid var(--border); margin-bottom: 20px; }
    .brand { font-size: 20px; font-weight: 800; letter-spacing: -0.02em; }
    .brand small { font-weight: 500; font-size: 12px; color: var(--muted); margin-left: 8px; }
    .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }
    .card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
    .kpi-lbl { font-size: 12px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
    .kpi-val { font-size: 24px; font-weight: 800; margin-top: 4px; }
    .kpi-sub { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .tabs { display: flex; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid var(--border); padding-bottom: 8px; margin-bottom: 16px; }
    .tab-btn { background: transparent; border: 1px solid transparent; color: var(--muted); padding: 7px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 14px; }
    .tab-btn.active { background: var(--accent-soft); color: var(--accent); border-color: var(--border); }
    button { font: inherit; cursor: pointer; border-radius: 8px; border: 1px solid var(--border); background: var(--surface); color: var(--ink); padding: 8px 14px; font-weight: 600; font-size: 13px; }
    button.primary { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
    button:disabled { opacity: .6; cursor: not-allowed; }
    input, select { font: inherit; background: var(--surface); color: var(--ink); border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; font-size: 14px; }
    .composer-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .composer-bar input[type="text"] { flex: 1 1 300px; font-size: 15px; padding: 11px 13px; }
    details { margin-top: 12px; border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; background: var(--surface-2); }
    summary { cursor: pointer; font-weight: 600; font-size: 13px; color: var(--ink); }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; margin-top: 12px; }
    label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); font-weight: 600; }
    .banner { padding: 10px 14px; border-radius: 10px; border: 1px solid var(--border); margin-bottom: 14px; font-size: 13px; background: var(--surface); }
    .banner.ok { background: var(--accent-soft); border-color: var(--accent); }
    .banner.warn { background: var(--warn-soft); border-color: var(--warn); }
    .banner.err { background: var(--danger-soft); border-color: var(--danger); }
    .list { display: grid; gap: 12px; }
    .batch { border: 1px solid var(--border); background: var(--surface); border-radius: 12px; padding: 16px; }
    .batch-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: center; }
    .batch-title { font-weight: 700; font-size: 16px; }
    .batch-meta { font-size: 13px; color: var(--muted); margin-top: 4px; }
    .sub-box { margin-top: 12px; padding: 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface-2); }
    .sub-title { font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin-bottom: 8px; }
    .review-card { margin-top: 14px; border: 2px solid var(--accent); border-radius: 12px; padding: 16px; background: var(--surface); }
    .pin { display: inline-block; font-family: ui-monospace, monospace; font-weight: 800; padding: 3px 9px; border-radius: 6px; border: 1px dashed var(--accent); background: var(--accent-soft); color: var(--accent); }
    .hidden { display: none !important; }
    .muted { color: var(--muted); font-size: 13px; }
    .allergen-row { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 8px; }
    .allergen-row label { flex-direction: row; align-items: center; gap: 6px; font-weight: 500; color: var(--ink); }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div class="brand">SurplusLink <small>Byte Crew · Mysuru Food Rescue</small></div>
      <div class="row">
        <span id="userPill" class="muted">Not signed in</span>
        <button id="pwaInstallBtn" type="button" class="primary hidden">Install App</button>
        <a id="pwaGuideLink" href="/app/static/pwa.html" class="hidden" style="text-decoration:none; font:inherit; border:1px solid var(--border); background:var(--surface); color:var(--ink); padding:8px 12px; border-radius:8px; font-weight:600; font-size:13px;">Mobile PWA</a>
        <button id="themeBtn" type="button">Dark Mode</button>
        <button id="signOutBtn" type="button" class="hidden">Sign Out</button>
      </div>
    </div>

    <div id="offlineBanner" class="banner warn hidden">Offline Mode — Cached app shell active. Reconnect to sync live Mysuru dispatches.</div>
    <div id="feedback" class="banner hidden"></div>

    <div id="authView" class="card">
      <div style="margin-bottom:12px;">
        <h2 style="margin:0 0 4px;">Cooked food has hours, not days.</h2>
        <div class="muted">Sign in to post surplus food, claim priority offers, or coordinate Mysuru pickups.</div>
      </div>
      <div class="form-grid" style="max-width:720px;">
        <label>Role
          <select id="loginRole">
            <option value="admin">Admin</option>
            <option value="donor">Donor</option>
            <option value="ngo">NGO</option>
            <option value="driver">Driver</option>
          </select>
        </label>
        <label>Username<input id="loginUser" type="text" placeholder="Username" /></label>
        <label>Passcode<input id="loginPass" type="password" placeholder="Passcode" /></label>
      </div>
      <div class="row" style="margin-top:12px;">
        <button id="signInBtn" type="button" class="primary">Sign In</button>
      </div>
      <div class="sub-box" style="margin-top:14px;">
        <div class="sub-title">Quick Demo Accounts (Click to Autofill)</div>
        <div id="demoBtns" class="row"></div>
      </div>
    </div>

    <div id="kpiGrid" class="grid-kpi" style="margin-top:16px;"></div>

    <div id="appView" class="hidden">
      <div id="navTabs" class="tabs"></div>

      <div id="composerSection" class="card hidden">
        <div class="composer-bar">
          <input id="surplusNote" type="text" aria-label="Surplus food note" placeholder="Type or speak surplus food (e.g., 50 veg pulao ready now, safe 4 hours — EN / KN / HI)" />
          <select id="micLang" aria-label="Speech language">
            <option value="en-IN">EN</option>
            <option value="kn-IN">KN</option>
            <option value="hi-IN">HI</option>
          </select>
          <button id="micBtn" type="button">Speak</button>
          <button id="analyzeBtn" type="button" class="primary">Analyze &amp; Review</button>
          <button id="manualBtn" type="button">Manual Entry</button>
        </div>

        <details>
          <summary>Options: Attach Dish Photo, Load Voice / Quick Templates, or Offline Parser</summary>
          <div class="form-grid">
            <label>Quick Example / Voice Note
              <select id="tplSelect">
                <option value="50 plates vegetable pulao & kurma ready now, safe for 4 hours">Vegetable Pulao &amp; Kurma (50 meals)</option>
                <option value="75 plates bisibelebath and curd rice hot held, safe 3.5 hours">Bisibelebath &amp; Curd Rice (75 meals)</option>
                <option value="40 sealed rice and dal dry ration kits, safe for 48 hours">Dry Ration Kits (40 packs, Non-Perishable)</option>
                <option value="kannada">Kannada Voice Sample (Mysuru Kitchen)</option>
                <option value="hindi">Hindi Voice Sample (Mysuru Kitchen)</option>
              </select>
            </label>
            <label>Dish / Vessel Photo (Optional for AI portion count)
              <input id="photoInput" type="file" accept="image/png,image/jpeg,image/webp" />
            </label>
          </div>
          <div class="row" style="margin-top:10px;">
            <button id="loadTplBtn" type="button">Load Selected Example into Input</button>
            <label style="flex-direction:row; align-items:center; gap:6px;"><input id="offlineModeCheck" type="checkbox" /> Offline Parser Only (skip AI cloud call)</label>
          </div>
        </details>

        <div id="reviewCard" class="review-card hidden">
          <div class="batch-head">
            <div class="batch-title">Step 2: Review &amp; Edit Before Posting</div>
            <button id="discardReviewBtn" type="button">Discard Review</button>
          </div>
          <div class="muted" style="margin-top:4px;">Verify every extracted field, temperature/storage check, expiry window, and allergen notice before dispatching to Mysuru NGOs.</div>

          <div class="form-grid">
            <label>Dish / Food Item<input id="revFood" type="text" /></label>
            <label>Portions (Meals)<input id="revQty" type="number" min="1" max="2000" value="50" /></label>
            <label>Dietary Type
              <select id="revDiet">
                <option value="veg">Vegetarian</option>
                <option value="nonveg">Non-Vegetarian</option>
              </select>
            </label>
            <label>Perishability
              <select id="revPerish">
                <option value="perishable">Perishable (Cooked / Fresh)</option>
                <option value="non_perishable">Non-Perishable (Packaged / Dry)</option>
              </select>
            </label>
            <label>Donor Kitchen<select id="revDonor"></select></label>
            <label>Pickup Area<select id="revLoc"></select></label>
            <label>Storage Mode<select id="revStorage"></select></label>
            <label>Measured Temp °C (Optional)<input id="revTemp" type="text" placeholder="e.g. 68 (hot) or 4 (chilled)" /></label>
            <label>Safe Window (hours)<input id="revSafeHours" type="number" min="1" max="168" value="4" step="0.5" /></label>
          </div>

          <div id="revPortionHint" class="banner ok hidden" style="margin-top:10px; margin-bottom:0;"></div>
          <div id="revExpiryHint" class="banner warn hidden" style="margin-top:10px; margin-bottom:0;"></div>

          <div class="sub-box">
            <div class="sub-title">FSSAI Allergen &amp; Ingredient Advisories</div>
            <div id="revAllergens" class="allergen-row"></div>
            <label style="margin-top:8px;">Additional Allergen Notes<input id="revAllergenNote" type="text" placeholder="e.g., Contains cashews & ghee" /></label>
          </div>

          <div class="row" style="margin-top:12px; justify-content:space-between;">
            <div class="row">
              <label style="flex-direction:row; align-items:center; gap:6px; color:var(--ink);"><input id="revFssai" type="checkbox" checked /> FSSAI hygienic preparation attested</label>
              <label style="flex-direction:row; align-items:center; gap:6px; color:var(--ink);"><input id="revSplit" type="checkbox" checked /> Auto-split batches &gt; 120 meals</label>
            </div>
            <button id="confirmPostBtn" type="button" class="primary">Confirm &amp; Post Surplus Batch</button>
          </div>
        </div>
      </div>

      <div id="queueSection" class="list" style="margin-top:14px;"></div>
    </div>
  </div>

  <script>
    const state = {
      sid: localStorage.getItem("sl_sid") || "",
      data: null,
      tab: "post",
      theme: localStorage.getItem("sl_theme") || "light",
      photoB64: "",
      photoMime: "image/jpeg"
    };
    const $ = (id) => document.getElementById(id);

    function applyTheme() {
      document.documentElement.setAttribute("data-theme", state.theme);
      $("themeBtn").textContent = state.theme === "dark" ? "Light Mode" : "Dark Mode";
    }
    $("themeBtn").addEventListener("click", () => {
      state.theme = state.theme === "dark" ? "light" : "dark";
      localStorage.setItem("sl_theme", state.theme);
      applyTheme();
    });
    applyTheme();

    function showFeedback(text, kind) {
      const box = $("feedback");
      if (!text) { box.className = "banner hidden"; box.textContent = ""; return; }
      box.className = "banner " + (kind || "ok");
      box.textContent = text;
    }

    async function api(url, method, body) {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), 12000) : null;
      try {
        const res = await fetch(url, {
          method: method || "GET",
          headers: body ? { "Content-Type": "application/json" } : undefined,
          body: body ? JSON.stringify(body) : undefined,
          signal: controller ? controller.signal : undefined
        });
        const text = await res.text();
        let json;
        try {
          json = JSON.parse(text);
        } catch (_parseErr) {
          throw new Error("Server returned an unexpected response (" + res.status + "). Please retry.");
        }
        if (!res.ok || json.ok === false) throw new Error(json.error || "Request failed");
        return json;
      } catch (err) {
        if (err && err.name === "AbortError") {
          throw new Error("Connection timed out. Check your network and retry.");
        }
        throw err;
      } finally {
        if (timer) clearTimeout(timer);
      }
    }

    function clearEl(el) {
      while (el.firstChild) el.removeChild(el.firstChild);
    }

    function renderKpis(impact) {
      const grid = $("kpiGrid");
      clearEl(grid);
      const items = [
        ["Meals Delivered", String(impact.meals_delivered || 0), (impact.food_rescued_kg || 0).toFixed(1) + " kg rescued"],
        ["CO2e Avoided", (impact.co2e_avoided_kg || 0).toFixed(1) + " kg", "FAO 2.5 kg/kg factor"],
        ["Avg Claim Time", (impact.avg_time_to_claim_min || 0).toFixed(1) + " min", "ML + 15m escalation"],
        ["Rescued Before Expiry", (impact.rescued_before_expiry_pct || 0).toFixed(1) + "%", String(impact.deliveries || 0) + " verified transfers"]
      ];
      for (const [lbl, val, sub] of items) {
        const c = document.createElement("div");
        c.className = "card";
        const l = document.createElement("div"); l.className = "kpi-lbl"; l.textContent = lbl;
        const v = document.createElement("div"); v.className = "kpi-val"; v.textContent = val;
        const s = document.createElement("div"); s.className = "kpi-sub"; s.textContent = sub;
        c.append(l, v, s);
        grid.appendChild(c);
      }
    }

    function syncStorageOptions(selectedVal) {
      const d = state.data;
      if (!d) return;
      const stSel = $("revStorage");
      const perish = $("revPerish").value;
      const modes = perish === "non_perishable" ? (d.non_perishable_storage_modes || []) : (d.perishable_storage_modes || []);
      clearEl(stSel);
      for (const mode of modes) {
        const opt = document.createElement("option");
        opt.value = mode;
        opt.textContent = mode;
        stSel.appendChild(opt);
      }
      if (selectedVal && modes.includes(selectedVal)) stSel.value = selectedVal;
    }

    function populateOptions(d) {
      const donorSel = $("revDonor");
      if (!donorSel.options.length) {
        for (const item of d.sample_donors || []) {
          const opt = document.createElement("option");
          opt.value = item.name;
          opt.textContent = item.name;
          donorSel.appendChild(opt);
        }
      }
      if (d.user && d.user.role === "donor") {
        const ownName = d.user.entity_ref || d.user.display_name;
        if ([...donorSel.options].some(o => o.value === ownName)) donorSel.value = ownName;
      }

      const locSel = $("revLoc");
      if (!locSel.options.length) {
        for (const loc of d.neighborhoods || []) {
          const opt = document.createElement("option");
          opt.value = loc;
          opt.textContent = loc;
          locSel.appendChild(opt);
        }
      }
      if (!$("revStorage").options.length) syncStorageOptions();

      const allWrap = $("revAllergens");
      if (!allWrap.childNodes.length) {
        for (const alg of d.fssai_allergens || []) {
          const lbl = document.createElement("label");
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.value = alg;
          lbl.append(cb, document.createTextNode(alg));
          allWrap.appendChild(lbl);
        }
      }

      const demos = $("demoBtns");
      clearEl(demos);
      const roleFilter = $("loginRole").value;
      for (const acc of (d.demo_accounts || []).filter(a => a.role === roleFilter)) {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = acc.display_name + " (@" + acc.username + ")";
        b.addEventListener("click", () => {
          $("loginUser").value = acc.username;
          $("loginPass").value = acc.demo_passcode || "";
          showFeedback("Autofilled " + acc.display_name + ". Click Sign In to continue.", "ok");
        });
        demos.appendChild(b);
      }
    }

    function openReviewCard(data) {
      $("revFood").value = data.food_item || "";
      $("revQty").value = String(data.quantity || 50);
      $("revDiet").value = data.is_veg === false ? "nonveg" : "veg";
      $("revPerish").value = data.perishability_type === "non_perishable" ? "non_perishable" : "perishable";
      syncStorageOptions(data.storage_mode || "");
      $("revSafeHours").value = String(data.safe_hours || 4);
      $("revAllergenNote").value = data.allergen_notes || "";
      const chosen = new Set((data.allergens || []).map(x => String(x)));
      for (const cb of $("revAllergens").querySelectorAll("input[type='checkbox']")) {
        cb.checked = chosen.has(cb.value);
      }
      const ph = $("revPortionHint");
      if (data.portion_hint) { ph.textContent = data.portion_hint; ph.classList.remove("hidden"); }
      else ph.classList.add("hidden");
      const eh = $("revExpiryHint");
      if (data.expiry_hint) { eh.textContent = data.expiry_hint; eh.classList.remove("hidden"); }
      else eh.classList.add("hidden");
      $("reviewCard").classList.remove("hidden");
      $("reviewCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    function makePinBadge(pin) {
      const s = document.createElement("span");
      s.className = "pin";
      s.textContent = "PIN " + pin;
      return s;
    }

    function appendHandoverBar(parentEl, listing, transportOptions) {
      const box = document.createElement("div");
      box.className = "sub-box";
      const st = document.createElement("div");
      st.className = "sub-title";
      st.textContent = "Pickup Transport & PIN Handover";
      box.appendChild(st);

      const row = document.createElement("div");
      row.className = "row";
      const trSel = document.createElement("select");
      for (const optVal of transportOptions) {
        const o = document.createElement("option");
        o.value = optVal;
        o.textContent = optVal;
        trSel.appendChild(o);
      }
      const pinIn = document.createElement("input");
      pinIn.type = "text";
      pinIn.maxLength = 4;
      pinIn.placeholder = "4-digit PIN";
      pinIn.style.width = "115px";
      const delBtn = document.createElement("button");
      delBtn.className = "primary";
      delBtn.textContent = "Confirm Delivered";
      delBtn.addEventListener("click", async () => {
        const chosen = trSel.value;
        if (chosen === "Awaiting Volunteer Driver Accept") {
          showFeedback("No volunteer driver has accepted yet. Send/broadcast a driver offer or select NGO Own Vehicle.", "warn");
          return;
        }
        try {
          await api("/api/listings/deliver", "POST", {
            listing_id: listing.id,
            handover_pin: pinIn.value.trim(),
            assigned_driver: chosen,
            require_pin: true
          });
          showFeedback("Verified Handover PIN and marked batch #" + listing.id + " delivered!", "ok");
          await loadBootstrap();
        } catch (e) { showFeedback(e.message, "err"); }
      });
      row.append(trSel, pinIn, delBtn);
      box.appendChild(row);
      parentEl.appendChild(box);
    }

    function appendDriverDispatchPanel(parentEl, listing, drivers) {
      const box = document.createElement("div");
      box.className = "sub-box";
      const st = document.createElement("div");
      st.className = "sub-title";
      st.textContent = "Transport & Volunteer Driver Dispatch";
      box.appendChild(st);

      const pendingDrv = (listing.driver_offers || []).find(o => o.status === "pending" && !o.is_broadcast);
      const pendingBcast = (listing.driver_offers || []).filter(o => o.status === "pending" && o.is_broadcast);

      if (listing.assigned_driver) {
        const info = document.createElement("div");
        info.className = "banner ok";
        info.style.marginBottom = "0";
        info.textContent = "Assigned Transport: " + listing.assigned_driver;
        box.appendChild(info);
      } else if (pendingDrv) {
        const p = document.createElement("div");
        p.className = "muted";
        p.style.marginBottom = "8px";
        p.textContent = "Priority Driver Offer #" + pendingDrv.escalated_rank + " sent to " + pendingDrv.driver_name + " (awaiting opt-in).";
        box.appendChild(p);
        const row = document.createElement("div");
        row.className = "row";
        const bBtn = document.createElement("button");
        bBtn.className = "primary";
        bBtn.textContent = "Broadcast to All Available Drivers Now";
        bBtn.addEventListener("click", async () => {
          try {
            const res = await api("/api/driver-offers/broadcast", "POST", { listing_id: listing.id, include_previously_declined: true });
            const names = (res.result && res.result.driver_names) || [];
            showFeedback(names.length ? ("Broadcast sent to: " + names.join(", ")) : "No eligible drivers available.", names.length ? "ok" : "warn");
            await loadBootstrap();
          } catch (e) { showFeedback(e.message, "err"); }
        });
        row.appendChild(bBtn);
        if (state.data && state.data.user && state.data.user.role === "admin") {
          const simAcc = document.createElement("button");
          simAcc.textContent = "Simulate Driver Accept";
          simAcc.addEventListener("click", async () => {
            try {
              await api("/api/driver-offers/respond", "POST", { driver_offer_id: pendingDrv.id, accepted: true });
              showFeedback("Driver " + pendingDrv.driver_name + " accepted batch #" + listing.id + ".", "ok");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          const simEsc = document.createElement("button");
          simEsc.textContent = "Escalate Driver 15m";
          simEsc.addEventListener("click", async () => {
            try {
              await api("/api/driver-offers/escalate", "POST", { listing_id: listing.id });
              showFeedback("Escalated driver offer on batch #" + listing.id + ".", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          row.append(simAcc, simEsc);
        }
        box.appendChild(row);
      } else if (pendingBcast.length) {
        const p = document.createElement("div");
        p.className = "muted";
        p.textContent = "Broadcast Pool Active: " + pendingBcast.length + " volunteer driver(s) notified. First driver to accept attaches immediately.";
        box.appendChild(p);
      } else {
        const eligible = (drivers || []).filter(dv => !dv.is_busy && dv.capacity_meals >= listing.quantity);
        if (!eligible.length) {
          const p = document.createElement("div");
          p.className = "muted";
          p.textContent = "No free Mysuru volunteer drivers with sufficient capacity right now — NGO Own Vehicle or Volunteer Pickup Alert can still be used.";
          box.appendChild(p);
        } else {
          const row = document.createElement("div");
          row.className = "row";
          const drvSel = document.createElement("select");
          const autoOpt = document.createElement("option");
          autoOpt.value = "";
          autoOpt.textContent = "Auto-Pick Closest Available Driver (" + eligible[0].name + ")";
          drvSel.appendChild(autoOpt);
          for (const dv of eligible) {
            const o = document.createElement("option");
            o.value = dv.username;
            o.textContent = dv.name + " · " + dv.vehicle_type + " (Cap " + dv.capacity_meals + ")";
            drvSel.appendChild(o);
          }
          const reqBtn = document.createElement("button");
          reqBtn.className = "primary";
          reqBtn.textContent = "Send Opt-In Driver Offer";
          reqBtn.addEventListener("click", async () => {
            try {
              const r = await api("/api/driver-offers/create", "POST", { listing_id: listing.id, driver_username: drvSel.value || null });
              const out = r.result || {};
              showFeedback(out.created ? ("Sent Priority Driver Offer #" + out.escalated_rank + " to " + out.driver_name + ".") : (out.reason || "No driver available."), out.created ? "ok" : "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          const bcastBtn = document.createElement("button");
          bcastBtn.textContent = "Broadcast All Drivers";
          bcastBtn.addEventListener("click", async () => {
            try {
              const r = await api("/api/driver-offers/broadcast", "POST", { listing_id: listing.id, include_previously_declined: true });
              const names = (r.result && r.result.driver_names) || [];
              showFeedback(names.length ? ("Broadcast sent to: " + names.join(", ")) : "No eligible drivers available.", names.length ? "ok" : "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          row.append(drvSel, reqBtn, bcastBtn);
          box.appendChild(row);
        }
      }
      parentEl.appendChild(box);
    }

    function renderNgoView(d) {
      const q = $("queueSection");
      clearEl(q);
      const rd = d.role_data || { priority_offers: [], broadcast_offers: [], claimed_pickups: [] };
      const allListings = d.listings || [];
      if (state.tab === "ngo_offers") {
        const offers = [...(rd.priority_offers || []), ...(rd.broadcast_offers || [])];
        if (!offers.length) {
          const empty = document.createElement("div");
          empty.className = "card muted";
          empty.textContent = "No pending Priority or Broadcast offers for your NGO right now.";
          q.appendChild(empty);
          return;
        }
        for (const off of offers) {
          const card = document.createElement("div");
          card.className = "batch";
          const title = document.createElement("div");
          title.className = "batch-title";
          title.textContent = (off.is_broadcast ? "[Broadcast] " : "[Priority #" + off.escalated_rank + "] ") + off.food_item + " (" + off.quantity + " " + (off.is_veg ? "Veg" : "Non-Veg") + ")";
          const meta = document.createElement("div");
          meta.className = "batch-meta";
          meta.textContent = off.donor_name + " (" + off.location + ") · Safe until " + (off.safe_until || "").slice(11, 16);
          const row = document.createElement("div");
          row.className = "row";
          row.style.marginTop = "10px";
          const acc = document.createElement("button");
          acc.className = "primary";
          acc.textContent = "Accept & Claim Pickup";
          acc.addEventListener("click", async () => {
            try {
              const r = await api("/api/offers/respond", "POST", { offer_id: off.id, accepted: true });
              const pin = r.result && r.result.handover_pin ? " · Handover PIN: " + r.result.handover_pin : "";
              showFeedback("Claimed batch #" + off.listing_id + pin, "ok");
              state.tab = "ngo_pickups";
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          const dec = document.createElement("button");
          dec.textContent = "Decline Offer";
          dec.addEventListener("click", async () => {
            try {
              await api("/api/offers/respond", "POST", { offer_id: off.id, accepted: false, outcome: "declined" });
              showFeedback("Declined offer; escalated to next Mysuru NGO.", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          row.append(acc, dec);
          card.append(title, meta, row);
          q.appendChild(card);
        }
      } else {
        const pickups = rd.claimed_pickups || [];
        if (!pickups.length) {
          const empty = document.createElement("div");
          empty.className = "card muted";
          empty.textContent = "No active claimed pickups. Accept an offer under Incoming Offers to coordinate driver dispatch and handover here.";
          q.appendChild(empty);
          return;
        }
        for (const pk of pickups) {
          const rich = allListings.find(l => Number(l.id) === Number(pk.listing_id)) || pk;
          const card = document.createElement("div");
          card.className = "batch";
          const head = document.createElement("div");
          head.className = "batch-head";
          const title = document.createElement("div");
          title.className = "batch-title";
          title.textContent = "Pickup #" + pk.listing_id + " · " + pk.food_item + " (" + pk.quantity + " meals)";
          const right = document.createElement("div");
          right.className = "row";
          if (pk.handover_pin) right.appendChild(makePinBadge(pk.handover_pin));
          head.append(title, right);
          const meta = document.createElement("div");
          meta.className = "batch-meta";
          meta.textContent = pk.donor_name + " (" + pk.location + ") · Pickup limit: " + (pk.pickup_deadline || "").slice(11, 16);
          card.append(head, meta);

          appendDriverDispatchPanel(card, { ...rich, id: pk.listing_id }, d.drivers || []);
          const trOpts = pk.assigned_driver ? [pk.assigned_driver, "NGO Own Vehicle"] : ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"];
          appendHandoverBar(card, { id: pk.listing_id }, trOpts);

          const cancelRow = document.createElement("div");
          cancelRow.className = "row";
          cancelRow.style.marginTop = "10px";
          const cBtn = document.createElement("button");
          cBtn.textContent = "Cancel Pickup & Reassign";
          cBtn.addEventListener("click", async () => {
            try {
              await api("/api/listings/ngo-cancel", "POST", { listing_id: pk.listing_id, reason: "NGO cancelled pickup from portal" });
              showFeedback("Pickup cancelled and reassigned to next Mysuru NGO.", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          cancelRow.appendChild(cBtn);
          card.appendChild(cancelRow);
          q.appendChild(card);
        }
      }
    }

    function renderDriverView(d) {
      const q = $("queueSection");
      clearEl(q);
      const rd = d.role_data || { priority_offers: [], broadcast_offers: [], open_unassigned_pickups: [], active_pickups: [] };
      const drvName = (d.user && (d.user.entity_ref || d.user.display_name)) || "";
      if (state.tab === "drv_active") {
        const active = rd.active_pickups || [];
        if (!active.length) {
          const empty = document.createElement("div");
          empty.className = "card muted";
          empty.textContent = "No active pickup assigned. Check Available Pickups to accept an offer.";
          q.appendChild(empty);
          return;
        }
        for (const pk of active) {
          const card = document.createElement("div");
          card.className = "batch";
          const head = document.createElement("div");
          head.className = "batch-head";
          const title = document.createElement("div");
          title.className = "batch-title";
          title.textContent = "Active Pickup #" + pk.id + " · " + pk.food_item + " (" + pk.quantity + " meals)";
          const right = document.createElement("div");
          if (pk.handover_pin) right.appendChild(makePinBadge(pk.handover_pin));
          head.append(title, right);
          const meta = document.createElement("div");
          meta.className = "batch-meta";
          meta.textContent = pk.donor_name + " (" + pk.location + ") → " + (pk.ngo_name || "NGO Partner");
          card.append(head, meta);
          appendHandoverBar(card, pk, [drvName || pk.assigned_driver || "Volunteer Driver"]);
          const relRow = document.createElement("div");
          relRow.className = "row";
          relRow.style.marginTop = "10px";
          const relBtn = document.createElement("button");
          relBtn.textContent = "Release Pickup";
          relBtn.addEventListener("click", async () => {
            try {
              await api("/api/driver-pickups/release", "POST", { listing_id: pk.id, driver_name: drvName });
              showFeedback("Released pickup #" + pk.id + ".", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          relRow.appendChild(relBtn);
          card.appendChild(relRow);
          q.appendChild(card);
        }
      } else {
        const offers = [...(rd.priority_offers || []), ...(rd.broadcast_offers || [])];
        const openUn = rd.open_unassigned_pickups || [];
        if (!offers.length && !openUn.length) {
          const empty = document.createElement("div");
          empty.className = "card muted";
          empty.textContent = "No open driver pickup requests right now.";
          q.appendChild(empty);
          return;
        }
        for (const off of offers) {
          const card = document.createElement("div");
          card.className = "batch";
          const title = document.createElement("div");
          title.className = "batch-title";
          title.textContent = (off.is_broadcast ? "[Driver Broadcast] " : "[Priority Driver Offer #" + off.escalated_rank + "] ") + off.food_item + " (" + off.quantity + " meals)";
          const meta = document.createElement("div");
          meta.className = "batch-meta";
          meta.textContent = off.donor_name + " (" + off.location + ") → " + (off.ngo_name || "Claiming NGO");
          const row = document.createElement("div");
          row.className = "row";
          row.style.marginTop = "10px";
          const acc = document.createElement("button");
          acc.className = "primary";
          acc.textContent = "Accept Pickup";
          acc.addEventListener("click", async () => {
            try {
              await api("/api/driver-offers/respond", "POST", { driver_offer_id: off.id, accepted: true });
              showFeedback("Accepted pickup #" + off.listing_id + "!", "ok");
              state.tab = "drv_active";
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          const dec = document.createElement("button");
          dec.textContent = "Decline";
          dec.addEventListener("click", async () => {
            try {
              await api("/api/driver-offers/respond", "POST", { driver_offer_id: off.id, accepted: false, outcome: "declined" });
              showFeedback("Declined driver offer.", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          row.append(acc, dec);
          card.append(title, meta, row);
          q.appendChild(card);
        }
        for (const op of openUn) {
          const card = document.createElement("div");
          card.className = "batch";
          const title = document.createElement("div");
          title.className = "batch-title";
          title.textContent = "[Open Pickup] #" + op.id + " · " + op.food_item + " (" + op.quantity + " meals)";
          const meta = document.createElement("div");
          meta.className = "batch-meta";
          meta.textContent = op.donor_name + " (" + op.location + ") → " + (op.ngo_name || "Claiming NGO");
          const row = document.createElement("div");
          row.className = "row";
          row.style.marginTop = "10px";
          const optBtn = document.createElement("button");
          optBtn.className = "primary";
          optBtn.textContent = "Opt In & Claim Pickup";
          optBtn.addEventListener("click", async () => {
            try {
              await api("/api/driver-pickups/opt-in", "POST", { listing_id: op.id, driver_name: drvName });
              showFeedback("Opted in for pickup #" + op.id + "!", "ok");
              state.tab = "drv_active";
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          row.appendChild(optBtn);
          card.append(title, meta, row);
          q.appendChild(card);
        }
      }
    }

    function renderBatches(d) {
      const q = $("queueSection");
      clearEl(q);
      const role = d.user ? d.user.role : "admin";
      if (role === "ngo") { renderNgoView(d); return; }
      if (role === "driver") { renderDriverView(d); return; }

      let rows = (d.listings || []).filter(l => l.status === "open" || l.status === "claimed");
      if (role === "donor") {
        const own = String(d.user.entity_ref || d.user.display_name || "").toLowerCase();
        rows = rows.filter(l => String(l.donor_name || "").toLowerCase() === own);
      }
      rows = rows.slice(0, 20);
      if (!rows.length) {
        const empty = document.createElement("div");
        empty.className = "card muted";
        empty.textContent = "No active open or claimed batches right now. Use Analyze & Review above to post a batch.";
        q.appendChild(empty);
        return;
      }
      for (const b of rows) {
        const card = document.createElement("div");
        card.className = "batch";
        const head = document.createElement("div");
        head.className = "batch-head";
        const title = document.createElement("div");
        title.className = "batch-title";
        title.textContent = "#" + b.id + " · " + b.food_item + " (" + b.quantity + " " + (b.is_veg ? "Veg" : "Non-Veg") + ")";
        const right = document.createElement("div");
        right.className = "row";
        if (b.handover_pin) right.appendChild(makePinBadge(b.handover_pin));
        head.append(title, right);
        const meta = document.createElement("div");
        meta.className = "batch-meta";
        const ngoTxt = b.accepted_offer ? (" · Claimed by: " + b.accepted_offer.ngo_name) : "";
        const drvTxt = b.assigned_driver ? (" · Driver: " + b.assigned_driver) : "";
        meta.textContent = b.donor_name + " (" + b.location + ") · Status: " + b.status.toUpperCase() + ngoTxt + drvTxt;
        card.append(head, meta);

        const actions = document.createElement("div");
        actions.className = "row";
        actions.style.marginTop = "10px";
        if (b.status === "open" && b.pending_offer && role === "admin") {
          const accBtn = document.createElement("button");
          accBtn.className = "primary";
          accBtn.textContent = "Accept as " + b.pending_offer.ngo_name;
          accBtn.addEventListener("click", async () => {
            try {
              await api("/api/offers/respond", "POST", { offer_id: b.pending_offer.id, accepted: true });
              showFeedback("Claimed batch #" + b.id + ".", "ok");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          const escBtn = document.createElement("button");
          escBtn.textContent = "Escalate 15m Timeout";
          escBtn.addEventListener("click", async () => {
            try {
              await api("/api/offers/escalate", "POST", { listing_id: b.id });
              showFeedback("Escalated batch #" + b.id + " to next NGO.", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          actions.append(accBtn, escBtn);
        }
        if (role === "admin" || role === "donor") {
          const resBtn = document.createElement("button");
          resBtn.textContent = "Rescind Batch";
          resBtn.addEventListener("click", async () => {
            try {
              await api("/api/listings/rescind", "POST", { listing_id: b.id, reason: "Donor withdrew batch" });
              showFeedback("Rescinded batch #" + b.id + ".", "warn");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          actions.appendChild(resBtn);
        }
        if (actions.childNodes.length) card.appendChild(actions);

        if (b.status === "claimed") {
          if (role === "admin") appendDriverDispatchPanel(card, b, d.drivers || []);
          const trOpts = b.assigned_driver ? [b.assigned_driver, "NGO Own Vehicle"] : ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"];
          appendHandoverBar(card, b, trOpts);
        }
        q.appendChild(card);
      }
    }

    function renderApp() {
      const d = state.data;
      if (!d) return;
      renderKpis(d.impact || {});
      populateOptions(d);
      const signedIn = Boolean(d.user);
      $("authView").classList.toggle("hidden", signedIn);
      $("appView").classList.toggle("hidden", !signedIn);
      $("signOutBtn").classList.toggle("hidden", !signedIn);
      $("userPill").textContent = signedIn ? d.user.display_name + " (" + d.user.role.toUpperCase() + ")" : "Not signed in";
      if (!signedIn) return;

      const tabs = $("navTabs");
      clearEl(tabs);
      const role = d.user.role;
      let tabDefs;
      if (role === "admin" || role === "donor") {
        tabDefs = [["post", "Post Surplus & Review"], ["queue", "Active Dispatches & Pickups"]];
      } else if (role === "ngo") {
        const rd = d.role_data || {};
        const offN = (rd.priority_offers || []).length + (rd.broadcast_offers || []).length;
        const pkN = (rd.claimed_pickups || []).length;
        tabDefs = [["ngo_offers", "Incoming Offers (" + offN + ")"], ["ngo_pickups", "My Claimed Pickups (" + pkN + ")"]];
      } else {
        const rd = d.role_data || {};
        const avN = (rd.priority_offers || []).length + (rd.broadcast_offers || []).length + (rd.open_unassigned_pickups || []).length;
        const acN = (rd.active_pickups || []).length;
        tabDefs = [["drv_open", "Available Pickups (" + avN + ")"], ["drv_active", "My Active Pickup (" + acN + ")"]];
      }
      if (!tabDefs.some(t => t[0] === state.tab)) state.tab = tabDefs[0][0];
      for (const [id, label] of tabDefs) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "tab-btn" + (state.tab === id ? " active" : "");
        b.textContent = label;
        b.addEventListener("click", () => { state.tab = id; renderApp(); });
        tabs.appendChild(b);
      }
      $("composerSection").classList.toggle("hidden", state.tab !== "post");
      renderBatches(d);
    }

    async function loadBootstrap() {
      const q = state.sid ? "?sid=" + encodeURIComponent(state.sid) : "";
      const data = await api("/api/bootstrap" + q);
      state.data = data;
      if (!data.user && state.sid) {
        state.sid = "";
        localStorage.removeItem("sl_sid");
      }
      renderApp();
    }

    $("loginRole").addEventListener("change", () => state.data && populateOptions(state.data));
    $("revPerish").addEventListener("change", () => syncStorageOptions());
    $("signInBtn").addEventListener("click", async () => {
      try {
        const data = await api("/api/login", "POST", {
          role: $("loginRole").value,
          username: $("loginUser").value.trim(),
          passcode: $("loginPass").value
        });
        state.sid = data.sid || "";
        localStorage.setItem("sl_sid", state.sid);
        state.data = data;
        showFeedback("Signed in as " + data.user.display_name + ".", "ok");
        renderApp();
      } catch (e) { showFeedback(e.message, "err"); }
    });

    $("signOutBtn").addEventListener("click", async () => {
      try { await api("/api/logout", "POST", { sid: state.sid }); } catch {}
      state.sid = "";
      localStorage.removeItem("sl_sid");
      $("reviewCard").classList.add("hidden");
      showFeedback("Signed out.", "ok");
      await loadBootstrap();
    });

    $("photoInput").addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) { state.photoB64 = ""; return; }
      state.photoMime = file.type || "image/jpeg";
      const reader = new FileReader();
      reader.onload = () => {
        const str = String(reader.result || "");
        const comma = str.indexOf(",");
        state.photoB64 = comma >= 0 ? str.slice(comma + 1) : str;
      };
      reader.readAsDataURL(file);
    });

    $("loadTplBtn").addEventListener("click", () => {
      const val = $("tplSelect").value;
      const notes = (state.data && state.data.sample_notes) || {};
      if (val === "kannada") $("surplusNote").value = notes.kannada || "50 plates bisibelebath ready";
      else if (val === "hindi") $("surplusNote").value = notes.hindi || "60 plates rajma chawal ready";
      else $("surplusNote").value = val;
      showFeedback("Example loaded into the input bar. Click Analyze & Review to inspect before posting.", "ok");
    });

    $("manualBtn").addEventListener("click", () => {
      openReviewCard({
        food_item: $("surplusNote").value.trim() || "Vegetable Pulao & Kurma",
        quantity: 50,
        is_veg: true,
        perishability_type: "perishable",
        safe_hours: 4,
        allergens: [],
        allergen_notes: ""
      });
      showFeedback("Manual Review Card opened. Edit fields below and click Confirm & Post Surplus Batch.", "ok");
    });

    $("discardReviewBtn").addEventListener("click", () => {
      $("reviewCard").classList.add("hidden");
      showFeedback("Discarded draft review.", "warn");
    });

    $("analyzeBtn").addEventListener("click", async () => {
      const note = $("surplusNote").value.trim();
      if (!note && !state.photoB64) { showFeedback("Type, speak, or attach a dish photo first.", "warn"); return; }
      $("analyzeBtn").disabled = true;
      try {
        const res = await api("/api/intake/parse", "POST", {
          sentence: note,
          image_b64: state.photoB64 || undefined,
          image_mime: state.photoMime,
          storage_mode: $("revStorage").value || "Hot Held (>60°C)",
          offline_mode: $("offlineModeCheck").checked
        });
        const p = res.parsed || {};
        const v = res.validation || { is_valid: true };
        const exp = res.expiry || {};
        const por = res.portion || {};
        let portionMsg = "";
        if (por && por.estimated_portions) {
          portionMsg = "AI Portion Estimate: ~" + por.estimated_portions + " meals (" + (por.rationale || "vessel estimate") + ")";
        }
        let expiryMsg = "";
        if (exp && exp.suggested_safe_hours) {
          expiryMsg = "AI Expiry Advice: " + exp.suggested_safe_hours + "h safe window (" + (exp.reason || "FSSAI window") + ")";
        }
        if (!v.is_valid) {
          const sugg = (v.suggestions || []).slice(0, 3).join(", ");
          showFeedback((v.reason || "Dish name needs review.") + (sugg ? " Suggestions: " + sugg : "") + " — Edit details in Step 2 below before posting.", "warn");
        } else {
          showFeedback("AI extracted batch details below. Review and edit any field, then click Confirm & Post Surplus Batch.", "ok");
        }
        openReviewCard({
          food_item: p.food_name || (v.suggestions && v.suggestions[0]) || note,
          quantity: p.quantity || (por && por.estimated_portions) || 50,
          is_veg: p.is_veg !== false,
          perishability_type: p.perishability_type || "perishable",
          safe_hours: exp.suggested_safe_hours || p.safe_hours || 4,
          allergens: p.allergens || [],
          allergen_notes: p.allergen_notes || "",
          portion_hint: portionMsg,
          expiry_hint: expiryMsg
        });
      } catch (e) {
        showFeedback(e.message, "err");
      } finally {
        $("analyzeBtn").disabled = false;
      }
    });

    $("confirmPostBtn").addEventListener("click", async () => {
      const foodItem = $("revFood").value.trim();
      if (!foodItem) { showFeedback("Enter a valid dish or food item before posting.", "warn"); return; }
      $("confirmPostBtn").disabled = true;
      try {
        const selectedAllergens = [];
        for (const cb of $("revAllergens").querySelectorAll("input[type='checkbox']")) {
          if (cb.checked) selectedAllergens.push(cb.value);
        }
        const postRes = await api("/api/surplus", "POST", {
          donor_name: $("revDonor").value,
          location: $("revLoc").value,
          food_item: foodItem,
          quantity: Number($("revQty").value || 50),
          is_veg: $("revDiet").value !== "nonveg",
          safe_hours: Number($("revSafeHours").value || 4),
          perishability_type: $("revPerish").value,
          storage_mode: $("revStorage").value,
          temperature_c: $("revTemp").value.trim() || null,
          fssai_confirmed: $("revFssai").checked,
          allergens: selectedAllergens,
          allergen_notes: $("revAllergenNote").value.trim(),
          auto_split: $("revSplit").checked
        });
        if (!postRes.result.accepted) {
          showFeedback(postRes.result.reason || "Safety gate refused listing.", "err");
          return;
        }
        $("surplusNote").value = "";
        $("reviewCard").classList.add("hidden");
        state.photoB64 = "";
        $("photoInput").value = "";
        showFeedback("Posted batch #" + postRes.result.primary_listing_id + " and dispatched priority match.", "ok");
        await loadBootstrap();
      } catch (e) {
        showFeedback(e.message, "err");
      } finally {
        $("confirmPostBtn").disabled = false;
      }
    });

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    let rec = null;
    $("micBtn").addEventListener("click", () => {
      if (!SpeechRecognition) {
        showFeedback("Voice dictation needs Chrome/Edge; type directly in the input bar.", "warn");
        return;
      }
      if (rec) { rec.stop(); return; }
      rec = new SpeechRecognition();
      rec.lang = $("micLang").value;
      rec.interimResults = true;
      $("micBtn").textContent = "Stop";
      const base = $("surplusNote").value.trim();
      rec.onresult = (ev) => {
        let txt = "";
        for (let i = 0; i < ev.results.length; i++) txt += ev.results[i][0].transcript + " ";
        $("surplusNote").value = (base ? base + " " : "") + txt.trim();
      };
      rec.onend = () => { rec = null; $("micBtn").textContent = "Speak"; };
      rec.onerror = () => { rec = null; $("micBtn").textContent = "Speak"; };
      rec.start();
    });

    // PWA connectivity indicator, service worker registration, and standalone-aware install trigger
    (function initPwaShell() {
      const offlineBanner = $("offlineBanner");
      const installBtn = $("pwaInstallBtn");
      const guideLink = $("pwaGuideLink");
      let deferredPrompt = null;
      const ua = navigator.userAgent || "";
      const isStandalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
      const isMobileHint = /iphone|ipad|ipod|android/i.test(ua);

      function syncOnline() {
        offlineBanner.classList.toggle("hidden", navigator.onLine !== false);
      }
      window.addEventListener("online", syncOnline);
      window.addEventListener("offline", syncOnline);
      syncOnline();

      if (!isStandalone && isMobileHint) {
        guideLink.classList.remove("hidden");
      }

      if ("caches" in window) {
        caches.delete("surpluslink-mysuru-v1").catch(() => {});
      }
      if ("serviceWorker" in navigator) {
        navigator.serviceWorker.register("/sw.js", { scope: "/" })
          .catch(() => navigator.serviceWorker.register("/app/static/sw.js", { scope: "/app/static/" }))
          .catch(() => {});
      }

      window.addEventListener("beforeinstallprompt", (ev) => {
        ev.preventDefault();
        deferredPrompt = ev;
        if (!isStandalone) {
          installBtn.classList.remove("hidden");
          guideLink.classList.add("hidden");
        }
      });

      window.addEventListener("appinstalled", () => {
        deferredPrompt = null;
        installBtn.classList.add("hidden");
        guideLink.classList.add("hidden");
      });

      installBtn.addEventListener("click", async () => {
        if (!deferredPrompt) return;
        await deferredPrompt.prompt();
        await deferredPrompt.userChoice.catch(() => null);
        deferredPrompt = null;
        installBtn.classList.add("hidden");
      });
    })();

    loadBootstrap().catch(e => showFeedback(e.message, "err"));
  </script>
</body>
</html>"""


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

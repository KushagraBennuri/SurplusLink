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
  <link rel="manifest" href="/static/manifest.webmanifest" />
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
    .composer-bar input[type="text"] { flex: 1 1 320px; font-size: 15px; padding: 11px 13px; }
    details { margin-top: 12px; border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; background: var(--surface-2); }
    summary { cursor: pointer; font-weight: 600; font-size: 13px; color: var(--ink); }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; margin-top: 12px; }
    label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); font-weight: 600; }
    .banner { padding: 10px 14px; border-radius: 10px; border: 1px solid var(--border); margin-bottom: 14px; font-size: 13px; background: var(--surface); }
    .banner.ok { background: var(--accent-soft); border-color: var(--accent); }
    .banner.warn { background: var(--warn-soft); border-color: var(--warn); }
    .banner.err { background: var(--danger-soft); border-color: var(--danger); }
    .list { display: grid; gap: 10px; }
    .batch { border: 1px solid var(--border); background: var(--surface); border-radius: 12px; padding: 14px; }
    .batch-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: center; }
    .batch-title { font-weight: 700; font-size: 15px; }
    .batch-meta { font-size: 12px; color: var(--muted); margin-top: 4px; }
    .pin { display: inline-block; font-family: ui-monospace, monospace; font-weight: 800; padding: 3px 9px; border-radius: 6px; border: 1px dashed var(--accent); background: var(--accent-soft); color: var(--accent); }
    .hidden { display: none !important; }
    .muted { color: var(--muted); font-size: 13px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div class="brand">SurplusLink <small>Byte Crew · Mysuru Food Rescue</small></div>
      <div class="row">
        <span id="userPill" class="muted">Not signed in</span>
        <button id="themeBtn" type="button">Dark Mode</button>
        <button id="signOutBtn" type="button" class="hidden">Sign Out</button>
      </div>
    </div>

    <div id="feedback" class="banner hidden"></div>

    <div id="authView" class="card">
      <div class="row" style="justify-content:space-between; margin-bottom:12px;">
        <div>
          <h2 style="margin:0 0 4px;">Cooked food has hours, not days.</h2>
          <div class="muted">Sign in to post surplus food, claim priority offers, or coordinate Mysuru pickups.</div>
        </div>
      </div>
      <div class="form-grid" style="max-width:680px;">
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
        <details style="margin:0; padding:6px 12px;">
          <summary>Quick Demo Accounts</summary>
          <div id="demoBtns" class="row" style="margin-top:8px;"></div>
        </details>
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
          <button id="submitBatchBtn" type="button" class="primary">Post Surplus Batch</button>
        </div>
        <details>
          <summary>Customize Details (Kitchen, Storage, Allergens, Expiry &amp; Split)</summary>
          <div class="form-grid">
            <label>Donor Kitchen<select id="donorSelect"></select></label>
            <label>Pickup Area<select id="locSelect"></select></label>
            <label>Food Category
              <select id="perishSelect">
                <option value="perishable">Perishable (Cooked / Fresh)</option>
                <option value="non_perishable">Non-Perishable (Packaged / Dry)</option>
              </select>
            </label>
            <label>Storage Mode<select id="storageSelect"></select></label>
            <label>Measured Temp °C (Optional)<input id="tempInput" type="text" placeholder="e.g. 68" /></label>
            <label>Safe Window (hours)<input id="safeHoursInput" type="number" min="1" max="72" value="4" step="0.5" /></label>
          </div>
          <div class="row" style="margin-top:10px;">
            <label style="flex-direction:row; align-items:center; gap:6px;"><input id="fssaiCheck" type="checkbox" checked /> FSSAI hygienic preparation attested</label>
            <label style="flex-direction:row; align-items:center; gap:6px;"><input id="splitCheck" type="checkbox" checked /> Auto-split large batches (&gt;120 meals)</label>
          </div>
        </details>
      </div>

      <div id="queueSection" class="list" style="margin-top:14px;"></div>
    </div>
  </div>

  <script>
    const state = { sid: localStorage.getItem("sl_sid") || "", data: null, tab: "post", theme: localStorage.getItem("sl_theme") || "light" };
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
      const res = await fetch(url, {
        method: method || "GET",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined
      });
      const json = await res.json();
      if (!res.ok || json.ok === false) throw new Error(json.error || "Request failed");
      return json;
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

    function populateOptions(d) {
      const donorSel = $("donorSelect");
      if (!donorSel.options.length) {
        for (const item of d.sample_donors || []) {
          const opt = document.createElement("option");
          opt.value = item.name;
          opt.textContent = item.name;
          donorSel.appendChild(opt);
        }
      }
      const locSel = $("locSelect");
      if (!locSel.options.length) {
        for (const loc of d.neighborhoods || []) {
          const opt = document.createElement("option");
          opt.value = loc;
          opt.textContent = loc;
          locSel.appendChild(opt);
        }
      }
      const stSel = $("storageSelect");
      if (!stSel.options.length) {
        for (const mode of d.perishable_storage_modes || []) {
          const opt = document.createElement("option");
          opt.value = mode;
          opt.textContent = mode;
          stSel.appendChild(opt);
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
        });
        demos.appendChild(b);
      }
    }

    function renderBatches(d) {
      const q = $("queueSection");
      clearEl(q);
      const role = d.user ? d.user.role : "admin";
      const rows = (d.listings || []).filter(l => l.status === "open" || l.status === "claimed").slice(0, 15);
      if (!rows.length) {
        const empty = document.createElement("div");
        empty.className = "card muted";
        empty.textContent = "No active open or claimed batches right now. Use the bar above to post a batch.";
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
        if (b.handover_pin) {
          const pin = document.createElement("span");
          pin.className = "pin";
          pin.textContent = "PIN " + b.handover_pin;
          right.appendChild(pin);
        }
        head.append(title, right);
        const meta = document.createElement("div");
        meta.className = "batch-meta";
        meta.textContent = b.donor_name + " (" + b.location + ") · Status: " + b.status.toUpperCase() + (b.assigned_driver ? " · Transport: " + b.assigned_driver : "");
        card.append(head, meta);

        const actions = document.createElement("div");
        actions.className = "row";
        actions.style.marginTop = "10px";
        if (b.status === "open" && b.pending_offer && (role === "admin" || role === "ngo")) {
          const accBtn = document.createElement("button");
          accBtn.className = "primary";
          accBtn.textContent = "Accept Offer (" + b.pending_offer.ngo_name + ")";
          accBtn.addEventListener("click", async () => {
            try {
              await api("/api/offers/respond", "POST", { offer_id: b.pending_offer.id, accepted: true });
              showFeedback("Claimed batch #" + b.id + ".", "ok");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          actions.appendChild(accBtn);
          if (role === "admin") {
            const escBtn = document.createElement("button");
            escBtn.textContent = "Escalate 15m Timeout";
            escBtn.addEventListener("click", async () => {
              try {
                await api("/api/offers/escalate", "POST", { listing_id: b.id });
                showFeedback("Escalated batch #" + b.id + " to next NGO.", "warn");
                await loadBootstrap();
              } catch (e) { showFeedback(e.message, "err"); }
            });
            actions.appendChild(escBtn);
          }
        }
        if (b.status === "claimed" && (role === "admin" || role === "donor" || role === "driver" || role === "ngo")) {
          const pinIn = document.createElement("input");
          pinIn.type = "text";
          pinIn.maxLength = 4;
          pinIn.placeholder = "4-digit PIN";
          pinIn.style.width = "110px";
          const delBtn = document.createElement("button");
          delBtn.className = "primary";
          delBtn.textContent = "Confirm Delivered";
          delBtn.addEventListener("click", async () => {
            try {
              await api("/api/listings/deliver", "POST", {
                listing_id: b.id,
                handover_pin: pinIn.value.trim(),
                assigned_driver: b.assigned_driver || "NGO Own Vehicle",
                require_pin: true
              });
              showFeedback("Verified Handover PIN and marked batch #" + b.id + " delivered!", "ok");
              await loadBootstrap();
            } catch (e) { showFeedback(e.message, "err"); }
          });
          actions.append(pinIn, delBtn);
        }
        if (actions.childNodes.length) card.appendChild(actions);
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
      const tabDefs = role === "admin" || role === "donor"
        ? [["post", "Post Surplus & Active Queue"], ["queue", "Active Dispatches"]]
        : [["queue", "Active Offers & Pickups"]];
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
      try {
        await api("/api/logout", "POST", { sid: state.sid });
      } catch {}
      state.sid = "";
      localStorage.removeItem("sl_sid");
      showFeedback("Signed out.", "ok");
      await loadBootstrap();
    });

    $("submitBatchBtn").addEventListener("click", async () => {
      const note = $("surplusNote").value.trim();
      if (!note) { showFeedback("Type or speak surplus food details first.", "warn"); return; }
      $("submitBatchBtn").disabled = true;
      try {
        const parsedRes = await api("/api/intake/parse", "POST", {
          sentence: note,
          storage_mode: $("storageSelect").value
        });
        if (!parsedRes.validation.is_valid) {
          showFeedback(parsedRes.validation.reason || "Please enter a valid dish name.", "err");
          return;
        }
        const p = parsedRes.parsed;
        const postRes = await api("/api/surplus", "POST", {
          donor_name: $("donorSelect").value,
          location: $("locSelect").value,
          food_item: p.food_name || note,
          quantity: p.quantity || 50,
          is_veg: p.is_veg !== false,
          safe_hours: Number($("safeHoursInput").value || p.safe_hours || 4),
          perishability_type: p.perishability_type || $("perishSelect").value,
          storage_mode: $("storageSelect").value,
          temperature_c: $("tempInput").value.trim() || null,
          fssai_confirmed: $("fssaiCheck").checked,
          allergens: p.allergens || [],
          allergen_notes: p.allergen_notes || "",
          auto_split: $("splitCheck").checked
        });
        if (!postRes.result.accepted) {
          showFeedback(postRes.result.reason || "Safety gate refused listing.", "err");
          return;
        }
        $("surplusNote").value = "";
        showFeedback("Posted batch #" + postRes.result.primary_listing_id + " and dispatched priority match.", "ok");
        await loadBootstrap();
      } catch (e) {
        showFeedback(e.message, "err");
      } finally {
        $("submitBatchBtn").disabled = false;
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

"""SurplusLink — Byte Crew (Team 26NGB20260) Intelligent Surplus Food Redistribution App (Mysuru).

4-role authenticated Streamlit platform (Admin, Donor, NGO, Volunteer Driver) with scrypt-hashed
credentials + 1-click demo autofill, full-CRUD Admin Approved NGOs management, interactive
OpenStreetMap Mysuru visual coverage, dynamic Donor <-> NGO Haversine distances, Veg-Only NGO
dietary filtering, 4-digit Pickup Handover PIN verification, volunteer vehicle capacity & busy
tracking, zero-flicker bound sidebar widgets, and live ML + 400-donation proof.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import html
import importlib
import inspect
from typing import Any, Iterator

import pandas as pd
import streamlit as st

import db as _db_mod
import intake_ai as _intake_mod
import ml_engine as _ml_mod
import osm_map as _osm_mod
import portal_views as _portal_mod
import seed as _seed_mod
import ui_theme as _ui_theme_mod

# Guard against Streamlit Community Cloud keeping stale helper modules in sys.modules on hot-reload.
# Always reload base modules before dependent modules (portal_views, seed).
if (
    not hasattr(_db_mod, "create_and_dispatch_surplus")
    or not hasattr(_db_mod, "plan_multi_ngo_split")
    or not hasattr(_db_mod, "build_whatsapp_dispatch_url")
    or not hasattr(_db_mod, "get_database_engine_info")
    or not hasattr(_db_mod, "create_auth_session")
    or not hasattr(_db_mod, "respond_to_driver_offer")
    or not hasattr(_db_mod, "opt_in_open_pickup_driver")
    or not hasattr(_db_mod, "FSSAI_ALLERGENS")
    or not hasattr(_db_mod, "format_allergen_display")
    or "phone" not in inspect.signature(_db_mod.build_whatsapp_dispatch_url).parameters
):
    _db_mod = importlib.reload(_db_mod)
if (
    not hasattr(_intake_mod, "validate_food_name_and_suggest")
    or not hasattr(_intake_mod, "transcribe_voice_intake")
    or not hasattr(_intake_mod, "estimate_portions_from_input")
    or not hasattr(_intake_mod, "HINDI_SAMPLE_NOTE")
    or not hasattr(_intake_mod, "get_openrouter_status")
    or not hasattr(_intake_mod, "build_browser_voice_dictation_html")
    or not hasattr(_intake_mod, "_extract_openrouter_json")
    or not hasattr(_intake_mod, "infer_allergens_from_food")
):
    _intake_mod = importlib.reload(_intake_mod)
if (
    "perishability_type" not in inspect.signature(_ml_mod.rank_ngos_with_ml).parameters
    or not hasattr(_ml_mod, "rank_drivers_with_ml")
):
    _ml_mod = importlib.reload(_ml_mod)
if not hasattr(_osm_mod, "build_osm_directions_url"):
    _osm_mod = importlib.reload(_osm_mod)
if (
    not hasattr(_ui_theme_mod, "render_pwa_install_and_offline_widget")
    or not hasattr(_ui_theme_mod, "render_whatsapp_link_button")
    or not hasattr(_ui_theme_mod, "render_browser_voice_dictation_widget")
):
    _ui_theme_mod = importlib.reload(_ui_theme_mod)
if (
    not hasattr(_portal_mod, "render_surplus_composer")
    or "theme_mode" not in inspect.signature(_portal_mod.render_surplus_composer).parameters
):
    _portal_mod = importlib.reload(_portal_mod)
if not hasattr(_seed_mod, "SAMPLE_NON_PERISHABLES"):
    _seed_mod = importlib.reload(_seed_mod)

from db import (
    DEFAULT_DB_PATH,
    FSSAI_STORAGE_MODES,
    MYSURU_NEIGHBORHOOD_OPTIONS,
    MYSURU_ZONES,
    PICKUP_WINDOW_MINUTES,
    WEEKDAYS,
    authenticate_user_detailed,
    broadcast_to_remaining_drivers,
    build_audit_csv,
    build_fssai_handover_certificate_html,
    build_whatsapp_dispatch_url,
    compute_mysuru_distance_km,
    create_and_dispatch_surplus,
    create_auth_session,
    create_listing,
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
    get_impact_leaderboards,
    get_impact_summary,
    get_last_30_days_meals,
    get_listings,
    get_map_overlay_data,
    get_ngo_portal_data,
    get_ngos,
    get_pending_signups,
    get_recent_notifications,
    get_volunteer_driver_statuses,
    handle_claimed_pickup_failure,
    mark_delivered,
    normalize_allergens,
    register_pending_account,
    rescind_listing_by_donor,
    resolve_mysuru_coords,
    respond_to_driver_offer,
    respond_to_offer,
    set_cold_start_alpha,
)
from ml_engine import rank_drivers_with_ml, rank_ngos_with_ml, train_acceptance_model
from osm_map import render_mysuru_osm_map
from portal_views import (
    DONOR_NAV_SECTIONS,
    DONOR_RESCIND_REASONS,
    DRIVER_NAV_SECTIONS,
    NGO_CANCEL_REASONS,
    NGO_NAV_SECTIONS,
    render_admin_ngo_management,
    render_donor_portal,
    render_driver_portal,
    render_ngo_portal,
    render_surplus_composer,
)
from seed import DEMO_PASSCODES, SAMPLE_DONORS, seed_database
from simulation import forecast_tomorrow_and_backtest, run_400_listing_simulation
from ui_theme import (
    build_altair_bar_chart,
    inject_theme_css,
    render_activity_feed,
    render_callout,
    render_kpi_grid,
    render_loop_strip,
    render_page_header,
    render_pwa_install_and_offline_widget,
    render_styled_table,
    render_whatsapp_link_button,
)

st.set_page_config(
    page_title="SurplusLink Mysuru — Intelligent Surplus Food Redistribution",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Auto-initialize or upgrade surplus.db cleanly on fresh or legacy environments
if not ensure_schema_current(DEFAULT_DB_PATH):
    seed_database(DEFAULT_DB_PATH, reset=True)

expire_stale_listings(db_path=DEFAULT_DB_PATH)

ADMIN_NAV_SECTIONS = (
    "Overview & Map",
    "NGO Management",
    "Post Surplus",
    "Match & Escalate",
    "Donations Log",
    "Analytics & Proof",
)

ROLE_LABELS = {
    "admin": "Admin / Operations",
    "donor": "Donor Kitchen",
    "ngo": "NGO Partner",
    "driver": "Volunteer Driver",
}

LOGIN_ROLE_OPTIONS = (
    ("admin", "Admin"),
    ("donor", "Donor"),
    ("ngo", "NGO"),
    ("driver", "Driver"),
)


def _nav_key_for_role(role: str) -> str:
    return {
        "donor": "donor_nav_section",
        "ngo": "ngo_nav_section",
        "driver": "driver_nav_section",
    }.get(role, "nav_section")


def _sync_query_params() -> None:
    """Persist signed-in session token, active tab, selected listing, zone, radius, and theme in URL query params."""
    try:
        qp = st.query_params
        auth_user = st.session_state.get("auth_user")
        sid = str(st.session_state.get("auth_session_token") or "").strip()
        if auth_user and sid:
            qp["sid"] = sid
            role = str(auth_user.get("role") or "admin")
            nav_key = _nav_key_for_role(role)
            if st.session_state.get(nav_key):
                qp["tab"] = str(st.session_state[nav_key])
        else:
            qp.pop("sid", None)
            qp.pop("tab", None)

        sel_id = st.session_state.get("selected_listing_id")
        if sel_id is not None:
            qp["listing"] = str(int(sel_id))
        else:
            qp.pop("listing", None)

        if st.session_state.get("mysuru_zone"):
            qp["zone"] = str(st.session_state["mysuru_zone"])
        if st.session_state.get("max_radius_km") is not None:
            qp["radius"] = f"{float(st.session_state['max_radius_km']):.1f}"
        if st.session_state.get("theme_label"):
            qp["theme"] = str(st.session_state["theme_label"])
    except Exception:
        pass


def _init_session_state() -> None:
    defaults = {
        "auth_user": None,
        "auth_session_token": "",
        "login_role_choice": "admin",
        "login_username": "",
        "login_passcode": "",
        "login_feedback": None,
        "nav_section": ADMIN_NAV_SECTIONS[0],
        "donor_nav_section": DONOR_NAV_SECTIONS[0],
        "ngo_nav_section": NGO_NAV_SECTIONS[0],
        "driver_nav_section": DRIVER_NAV_SECTIONS[0],
        "pending_nav_update": None,
        "theme_label": "Light",
        "mysuru_zone": "Mysuru — All Zones",
        "max_radius_km": 10.0,
        "ai_food_name": "Vegetable Pulao & Kurma",
        "ai_is_veg": True,
        "ai_quantity": 50,
        "ai_safe_hours": 4.0,
        "ai_status_msg": "",
        "ai_status_kind": "info",
        "sim_results": None,
        "selected_listing_id": None,
        "intake_sentence": "",
        "last_feedback": None,
    }
    first_boot = "auth_user" not in st.session_state
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val

    if not first_boot:
        return

    # Restore durable UI + auth state from URL query params across browser refreshes
    try:
        qp = st.query_params
    except Exception:
        return

    raw_theme = str(qp.get("theme") or "").strip()
    if raw_theme in ("Light", "Dark"):
        st.session_state["theme_label"] = raw_theme

    raw_zone = str(qp.get("zone") or "").strip()
    if raw_zone in MYSURU_ZONES:
        st.session_state["mysuru_zone"] = raw_zone

    raw_radius = str(qp.get("radius") or "").strip()
    if raw_radius:
        try:
            rad_val = float(raw_radius)
            if 2.0 <= rad_val <= 15.0:
                st.session_state["max_radius_km"] = rad_val
        except ValueError:
            pass

    raw_listing = str(qp.get("listing") or "").strip()
    if raw_listing.isdigit():
        st.session_state["selected_listing_id"] = int(raw_listing)

    raw_sid = str(qp.get("sid") or "").strip()
    if raw_sid:
        restored_user = get_auth_session(raw_sid, db_path=DEFAULT_DB_PATH)
        if restored_user is not None:
            st.session_state["auth_user"] = restored_user
            st.session_state["auth_session_token"] = raw_sid
        else:
            try:
                qp.pop("sid", None)
            except Exception:
                pass

    raw_tab = str(qp.get("tab") or "").strip()
    if raw_tab:
        role_nav_map = (
            ("nav_section", ADMIN_NAV_SECTIONS),
            ("donor_nav_section", DONOR_NAV_SECTIONS),
            ("ngo_nav_section", NGO_NAV_SECTIONS),
            ("driver_nav_section", DRIVER_NAV_SECTIONS),
        )
        active_role = str((st.session_state.get("auth_user") or {}).get("role") or "")
        for nav_key, options in role_nav_map:
            if raw_tab in options and (not active_role or nav_key == _nav_key_for_role(active_role)):
                st.session_state[nav_key] = raw_tab


def _apply_pending_nav_update() -> None:
    """Apply queued navigation updates BEFORE sidebar radio widgets instantiate (prevents flicker & exceptions)."""
    pending = st.session_state.get("pending_nav_update")
    if pending:
        key_name, target_val = pending
        st.session_state[key_name] = target_val
        st.session_state["pending_nav_update"] = None


def _queue_nav(state_key: str, target_section: str) -> None:
    st.session_state["pending_nav_update"] = (state_key, target_section)


@contextmanager
def _admin_action_panel(label: str) -> Iterator[Any]:
    """Use st.popover when available, falling back cleanly to st.expander."""
    if hasattr(st, "popover"):
        with st.popover(label, use_container_width=True) as panel:
            yield panel
    else:
        with st.expander(label, expanded=False) as panel:
            yield panel


def _on_zone_change() -> None:
    zone = st.session_state["mysuru_zone"]
    if zone in MYSURU_ZONES:
        st.session_state["max_radius_km"] = float(MYSURU_ZONES[zone]["default_radius_km"])


def _on_login_role_change() -> None:
    st.session_state["login_username"] = ""
    st.session_state["login_passcode"] = ""
    st.session_state["login_feedback"] = None


def _autofill_demo_account(role_key: str, username: str, display_name: str) -> None:
    st.session_state["login_role_choice"] = role_key
    st.session_state["login_username"] = username
    st.session_state["login_passcode"] = DEMO_PASSCODES.get(role_key, "")
    st.session_state["login_feedback"] = (
        "info",
        f"Autofilled demo credentials for **{display_name}** (`{username}`). Click **Sign In** above to enter.",
    )


def _logout_user() -> None:
    delete_auth_session(st.session_state.get("auth_session_token", ""), db_path=DEFAULT_DB_PATH)
    st.session_state["auth_user"] = None
    st.session_state["auth_session_token"] = ""
    st.session_state["login_username"] = ""
    st.session_state["login_passcode"] = ""
    st.session_state["login_feedback"] = ("info", "Signed out cleanly. Choose any role below to sign in again.")
    st.session_state["last_feedback"] = None
    _sync_query_params()


def _format_remaining(target_dt: datetime, now: datetime) -> tuple[int, str]:
    total_sec = max(0, int((target_dt - now).total_seconds()))
    mins = total_sec // 60
    hrs = mins // 60
    rem_mins = mins % 60
    if hrs > 0:
        return mins, f"{hrs}h {rem_mins:02d}m left"
    return mins, f"{mins} min left"


def _format_priority_window(created_at_iso: str, now: datetime, window_min: int = 15) -> str:
    created_dt = datetime.fromisoformat(created_at_iso)
    deadline = created_dt + timedelta(minutes=window_min)
    rem_sec = max(0, int((deadline - now).total_seconds()))
    mins, secs = divmod(rem_sec, 60)
    if rem_sec == 0:
        return "00:00 (Ready to escalate)"
    return f"{mins:02d}:{secs:02d} remaining"


def _format_pickup_deadline(deadline_iso: str | None, now: datetime) -> tuple[int, str]:
    if not deadline_iso:
        return PICKUP_WINDOW_MINUTES, f"{PICKUP_WINDOW_MINUTES}:00 limit"
    deadline_dt = datetime.fromisoformat(deadline_iso)
    rem_sec = max(0, int((deadline_dt - now).total_seconds()))
    mins, secs = divmod(rem_sec, 60)
    if rem_sec == 0:
        return 0, "00:00 (Overdue — Reassigning)"
    return mins, f"{mins:02d}:{secs:02d} left"


def _format_reassignment_feedback(res: dict, action_label: str) -> tuple[str, str]:
    prev_ngo = res.get("previous_ngo", "Previous NGO")
    if res.get("listing_status") == "expired":
        return ("danger", res.get("reason", f"**{prev_ngo}** {action_label}. Batch expired safely."))
    if res.get("broadcasted"):
        joined = ", ".join(res.get("ngo_names", []))
        return (
            "warn",
            f"**{prev_ngo}** {action_label} (ML reliability penalized). Automatically opened **Broadcast Pool** to remaining Mysuru NGOs: {joined}.",
        )
    if res.get("reassigned"):
        return (
            "warn",
            f"**{prev_ngo}** {action_label} (ML reliability penalized). Immediately sent Priority Offer #{res['escalated_rank']} to **{res['ngo_name']}**.",
        )
    return (
        "danger",
        f"**{prev_ngo}** {action_label} (ML reliability penalized). {res.get('reason', 'No remaining NGOs available in radius.')}",
    )


def _format_storage_temp_label(storage_mode: str | None, temperature_c: float | None) -> str:
    mode = storage_mode or "Hot Held (>60°C)"
    if temperature_c is not None:
        return f"{mode} · {float(temperature_c):.1f}°C"
    return mode


def _parse_optional_temp_input(raw_temp: str) -> tuple[bool, float | None, str]:
    cleaned = (raw_temp or "").strip()
    if not cleaned:
        return True, None, ""
    try:
        val = float(cleaned)
        if val < -20.0 or val > 150.0:
            return False, None, "Measured temperature must be between -20°C and 150°C."
        return True, val, ""
    except ValueError:
        return False, None, "Enter a numeric temperature in °C (for example 68 or 4), or leave blank."


def _post_and_match_now(
    donor_name: str,
    location: str,
    food_item: str,
    quantity: int,
    is_veg: bool,
    safe_hours: float,
    hours_since_cooked: float = 0.0,
    fssai_confirmed: bool = True,
    storage_mode: str = "Hot Held (>60°C)",
    temperature_c: float | None = None,
    perishability_type: str = "perishable",
    ai_suggested_expiry_hours: float | None = None,
    expiry_approved: bool = True,
    portion_estimate_min: int | None = None,
    portion_estimate_max: int | None = None,
    portion_estimate_note: str | None = None,
    allergens: list[str] | tuple[str, ...] | str | None = None,
    allergen_notes: str | None = None,
    auto_split: bool = True,
    custom_splits: list[dict[str, int]] | None = None,
) -> tuple[bool, str, int | None]:
    """Post perishable or non-perishable surplus with FSSAI temp check, Urgency Auto-Broadcast (<60m), and Interactive Multi-NGO Splitting."""
    now = datetime.now()
    cooked_at = now - timedelta(hours=float(hours_since_cooked))
    radius_km = float(st.session_state["max_radius_km"])

    res = create_and_dispatch_surplus(
        donor_name=donor_name,
        location=location,
        food_item=food_item,
        quantity=int(quantity),
        is_veg=bool(is_veg),
        safe_hours=float(safe_hours),
        fssai_confirmed=bool(fssai_confirmed),
        storage_mode=storage_mode,
        temperature_c=temperature_c,
        perishability_type=perishability_type,
        ai_suggested_expiry_hours=ai_suggested_expiry_hours,
        expiry_approved=bool(expiry_approved),
        portion_estimate_min=portion_estimate_min,
        portion_estimate_max=portion_estimate_max,
        portion_estimate_note=portion_estimate_note,
        allergens=allergens,
        allergen_notes=allergen_notes,
        max_distance_km=radius_km,
        auto_split=bool(auto_split),
        custom_splits=custom_splits,
        cooked_at=cooked_at,
        now=now,
        db_path=DEFAULT_DB_PATH,
    )
    if not res["accepted"]:
        return False, res["reason"], None

    primary_id = int(res["primary_listing_id"])
    st.session_state["selected_listing_id"] = primary_id
    perish_tag = "Non-Perishable (Flexible Priority)" if res.get("perishability_type") == "non_perishable" else "Perishable"

    if res.get("was_split"):
        parts_summary = "; ".join(
            f"#{d['listing_id']} ({d['split_label']}: {d['quantity']} meals → {d['ngo_name'] or 'Broadcast Pool'})"
            for d in res.get("dispatches", [])
        )
        urgent_note = (
            f" Under 60 min left ({res['remaining_minutes']:.0f} min) — opened immediate **Urgency Broadcast** for every split."
            if res.get("urgency_broadcast")
            else ""
        )
        unalloc_note = (
            f" ({res['unallocated_meals']} meals exceeded total Mysuru NGO capacity in {radius_km:.0f} km.)"
            if res.get("unallocated_meals", 0) > 0
            else ""
        )
        return (
            True,
            f"Multi-NGO Split ({perish_tag}, {quantity} meals) dispatched across **{res['split_count']} linked sub-batches**: "
            f"{parts_summary}.{urgent_note}{unalloc_note}",
            primary_id,
        )

    dispatch = res["dispatches"][0] if res.get("dispatches") else {}
    if res.get("urgency_broadcast"):
        targets = ", ".join(dispatch.get("ngo_names", [])) or "verified Mysuru NGOs in radius"
        return (
            True,
            f"Listing #{primary_id} posted with **{res['remaining_minutes']:.0f} min** remaining before safe-until expiry. "
            f"Skipped 15-min wait and triggered immediate **Urgency Auto-Broadcast** to: **{targets}**.",
            primary_id,
        )

    if dispatch.get("created") and dispatch.get("ngo_name"):
        tb_note = f" ({dispatch['tie_break_reason']})" if dispatch.get("tie_break_reason") else ""
        return (
            True,
            f"Listing #{primary_id} posted ({perish_tag} · {_format_storage_temp_label(storage_mode, temperature_c)}). "
            f"Priority Offer #1 dispatched to **{dispatch['ngo_name']}**{tb_note}.",
            primary_id,
        )

    diet_note = " accepting Non-Veg batches" if not is_veg else ""
    return (
        True,
        f"Listing #{primary_id} posted, but no verified NGO{diet_note} within {radius_km:.0f} km has available capacity or 24h quota for {quantity} meals.",
        primary_id,
    )


_init_session_state()
_apply_pending_nav_update()

# Automatic background enforcement: catch any claimed batch past its 30-min pickup limit
# and any unanswered volunteer driver offer past its 15-min timeout.
auto_reassigned = enforce_pickup_deadlines(
    max_distance_km=float(st.session_state["max_radius_km"]),
    db_path=DEFAULT_DB_PATH,
)
enforce_driver_offer_timeouts(db_path=DEFAULT_DB_PATH)
if auto_reassigned and not st.session_state.get("last_feedback"):
    first_evt = auto_reassigned[0]
    st.session_state["last_feedback"] = _format_reassignment_feedback(
        first_evt, "missed the 30-min pickup deadline"
    )

current_mode = st.session_state["theme_label"].lower()
st.session_state["theme_mode"] = current_mode
inject_theme_css(current_mode)


# =============================================================================
# AUTHENTICATION GATE: 4-ROLE LOGIN MENU WITH 1-CLICK DEMO AUTOFILL
# =============================================================================
def _render_login_screen() -> None:
    with st.sidebar:
        st.markdown(
            '<div class="sl-brand">'
            '<div class="sl-brand-title">SurplusLink</div>'
            '<div class="sl-brand-meta">Byte Crew &middot; Mysuru Food Rescue</div>'
            "</div>",
            unsafe_allow_html=True,
        )
        st.radio("Appearance", options=["Light", "Dark"], key="theme_label", horizontal=True)
        st.markdown("---")
        st.caption(
            "Sign in as an Admin, Mysuru Donor Kitchen, NGO Partner, or Volunteer Driver. "
            "All credentials are verified with salted scrypt hashes."
        )
        if st.button("Reset Demo Data", use_container_width=True, key="login_reset_demo"):
            seed_database(DEFAULT_DB_PATH, reset=True)
            st.session_state["login_feedback"] = (
                "success",
                "Mysuru demo database and 4-role accounts reset cleanly.",
            )
            st.rerun()
        st.markdown("---")
        render_pwa_install_and_offline_widget(st.session_state["theme_label"].lower())

    # ---- Top bar: brand + portal-mode pills (same radio and key as before) ----
    bar_l, bar_r = st.columns([1, 1], gap="large")
    bar_l.markdown('<div class="sl-topbar-brand">SurplusLink</div>', unsafe_allow_html=True)
    with bar_r:
        st.markdown('<div class="sl-pills"></div>', unsafe_allow_html=True)
        auth_mode = st.radio(
            "Portal Access",
            options=["Sign In", "Apply for Account"],
            horizontal=True,
            key="login_portal_mode",
            label_visibility="collapsed",
        )

    if st.session_state.get("login_feedback"):
        l_kind, l_msg = st.session_state["login_feedback"]
        render_callout(l_msg, kind=l_kind)

    role_keys = [r[0] for r in LOGIN_ROLE_OPTIONS]
    role_display = dict(LOGIN_ROLE_OPTIONS)
    selected_role = st.session_state.get("login_role_choice", "admin")

    # ---- Hero (headline) with sign-in card; apply mode shows the hero headline only ----
    if auth_mode == "Sign In":
        hero_l, hero_r = st.columns([1.3, 1], gap="large")
    else:
        (hero_l,) = st.columns(1)
        hero_r = None
    with hero_l:
        st.markdown(
            '<div class="sl-hero-marker"></div>'
            '<h1 class="sl-hero-title">Cooked food has hours, not days.</h1>'
            '<div class="sl-hero-sub">Served fresh from Mysuru kitchens to the people who need it today.</div>',
            unsafe_allow_html=True,
        )
    st.caption(
        "Pick your role and sign in, or use a demo account below."
        if auth_mode == "Sign In"
        else "Apply as a donor kitchen, NGO or driver. An Admin reviews every application."
    )

    if auth_mode == "Sign In":
        with hero_r:
            st.markdown(
                '<div class="sl-signin-marker"></div><div class="sl-signin-title">Sign in</div>',
                unsafe_allow_html=True,
            )
            st.markdown('<div class="sl-pills"></div>', unsafe_allow_html=True)
            selected_role = st.radio(
                "Account Role",
                options=role_keys,
                format_func=lambda rk: role_display[rk],
                horizontal=True,
                key="login_role_choice",
                on_change=_on_login_role_change,
            )

            with st.form("surpluslink_login_form"):
                username_in = st.text_input(
                    "Username",
                    key="login_username",
                    placeholder="Enter username or pick a demo account below",
                )
                passcode_in = st.text_input(
                    "Passcode",
                    type="password",
                    key="login_passcode",
                    placeholder="Enter passcode",
                )
                sign_in_btn = st.form_submit_button(
                    f"Sign In as {role_display[selected_role]}",
                    type="primary",
                    use_container_width=True,
                )

            if sign_in_btn:
                user, auth_status = authenticate_user_detailed(
                    username=username_in,
                    passcode=passcode_in,
                    expected_role=selected_role,
                    db_path=DEFAULT_DB_PATH,
                )
                if auth_status == "pending":
                    st.session_state["login_feedback"] = (
                        "warn",
                        "Your self-service account is currently **awaiting Admin approval**. "
                        "Sign in as **Admin → NGO Management** to approve it immediately.",
                    )
                    st.rerun()
                elif auth_status == "rejected":
                    st.session_state["login_feedback"] = (
                        "danger",
                        "This account application was declined by an Admin. Contact Mysuru Operations for assistance.",
                    )
                    st.rerun()
                elif user is None:
                    st.session_state["login_feedback"] = (
                        "danger",
                        f"Invalid username or passcode for role **{role_display[selected_role]}**. "
                        "Check your details, or pick a demo account from the list below the form.",
                    )
                    st.rerun()
                else:
                    token = create_auth_session(
                        username=user["username"],
                        role=user["role"],
                        db_path=DEFAULT_DB_PATH,
                    )
                    st.session_state["auth_user"] = user
                    st.session_state["auth_session_token"] = token
                    st.session_state["login_feedback"] = None
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Signed in as **{user['display_name']}** ({ROLE_LABELS[user['role']]}).",
                    )
                    _sync_query_params()
                    st.rerun()
    else:
        st.markdown('<div class="sl-section-title">Apply for a Mysuru Partner Account</div>', unsafe_allow_html=True)
        apply_role_map = {
            "donor": "Donor Kitchen",
            "ngo": "NGO Partner",
            "driver": "Volunteer Driver",
        }
        st.markdown('<div class="sl-pills"></div>', unsafe_allow_html=True)
        apply_role = st.radio(
            "Applying As",
            options=list(apply_role_map.keys()),
            format_func=lambda rk: apply_role_map[rk],
            horizontal=True,
            key="signup_role_choice",
        )
        with st.form("surpluslink_signup_form"):
            s1, s2 = st.columns(2)
            reg_name = s1.text_input(
                "Kitchen / NGO / Full Name",
                placeholder="e.g., Chamundi Banquet Kitchen",
            )
            reg_user = s2.text_input(
                "Desired Username",
                placeholder="e.g., chamundi_kitchen",
            )

            s3, s4 = st.columns(2)
            reg_pass = s3.text_input("Create Passcode (min 4 chars)", type="password")
            reg_loc = s4.selectbox("Mysuru Neighborhood", options=list(MYSURU_NEIGHBORHOOD_OPTIONS))

            reg_cap = 120
            reg_has_veh = True
            reg_veg_only = False
            reg_id = ""
            reg_vtype = "Hatchback Carrier"
            reg_vcap = 80

            if apply_role == "ngo":
                n1, n2 = st.columns(2)
                reg_cap = int(n1.number_input("Meal Capacity per Pickup", min_value=20, max_value=600, value=120, step=10))
                reg_id = n2.text_input("NGO Registration ID", placeholder="NGO-MYS-8801")
                n3, n4 = st.columns(2)
                reg_has_veh = n3.checkbox("Operates own pickup vehicle", value=True)
                reg_veg_only = n4.checkbox("Veg-Only dietary policy", value=False)
            elif apply_role == "driver":
                d1, d2 = st.columns(2)
                reg_vtype = d1.selectbox(
                    "Vehicle Type",
                    options=["Two-Wheeler Insulated Crate", "Auto-Rickshaw Carrier", "Hatchback Carrier", "Mini-Van"],
                    index=2,
                )
                reg_vcap = int(d2.number_input("Vehicle Meal Capacity", min_value=15, max_value=250, value=80, step=10))

            reg_notes = st.text_input(
                "Verification / Compliance Notes",
                placeholder="FSSAI license, Trust Deed, or driving permit details...",
            )
            apply_submit = st.form_submit_button(
                f"Submit {apply_role_map[apply_role]} Application for Admin Approval",
                type="primary",
                use_container_width=True,
            )

        if apply_submit:
            try:
                created_app = register_pending_account(
                    username=reg_user,
                    role=apply_role,
                    display_name=reg_name,
                    passcode=reg_pass,
                    location=reg_loc,
                    notes=reg_notes,
                    capacity=reg_cap,
                    has_vehicle=reg_has_veh,
                    veg_only=reg_veg_only,
                    registration_id=reg_id,
                    vehicle_type=reg_vtype,
                    vehicle_capacity=reg_vcap,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["login_feedback"] = (
                    "success",
                    f"Application submitted for **{created_app['display_name']}** (`@{created_app['username']}`). "
                    "Account login stays locked until an Admin approves it under **Admin → NGO Management**.",
                )
                st.rerun()
            except ValueError as exc:
                render_callout(str(exc), kind="danger", title="Registration Error")

    # ---- Quick demo sign-in tucked neatly inside a popover/drawer ----
    if auth_mode == "Sign In":
        demo_accounts = get_demo_accounts(role=selected_role, db_path=DEFAULT_DB_PATH)
        with _admin_action_panel(f"Quick Demo Accounts ({role_display[selected_role]})"):
            st.caption(
                f"Pick a {role_display[selected_role]} demo account to fill username and passcode, then press Sign In."
            )
            if not demo_accounts:
                st.caption("No demo accounts for this role. Use Reset Demo Data in the sidebar.")
            else:
                demo_cols = st.columns(2)
                for acc_idx, acc in enumerate(demo_accounts[:6]):
                    tag = ""
                    if acc["role"] == "ngo":
                        v_status = str(acc.get("verification_status", "verified")).title()
                        tag = f" · {v_status}"
                    elif acc["role"] == "driver":
                        drv_info = next(
                            (d for d in get_volunteer_driver_statuses(db_path=DEFAULT_DB_PATH) if d["name"] == acc["entity_ref"]),
                            None,
                        )
                        if drv_info:
                            tag = f" · Cap {drv_info['capacity_meals']} ({'Busy' if drv_info['is_busy'] else 'Available'})"

                    btn_text = f"Autofill: {acc['display_name']} (@{acc['username']}){tag}"
                    demo_cols[acc_idx % 2].button(
                        btn_text,
                        key=f"autofill_{acc['role']}_{acc['username']}",
                        use_container_width=True,
                        on_click=_autofill_demo_account,
                        args=(acc["role"], acc["username"], acc["display_name"]),
                    )

    st.markdown("---")
    impact = get_impact_summary(db_path=DEFAULT_DB_PATH)
    render_kpi_grid(
        [
            {"label": "Mysuru Meals Rescued", "value": f"{impact['meals_delivered']:,}", "sub": f"{impact['deliveries']} verified transfers"},
            {"label": "Food Diverted", "value": f"{impact['food_rescued_kg']:,.1f} kg", "sub": "0.4 kg per meal"},
            {"label": "CO2e Avoided", "value": f"{impact['co2e_avoided_kg']:,.1f} kg", "sub": "FAO 2013 factor"},
            {"label": "Avg Claim Time", "value": f"{impact['avg_time_to_claim_min']:.1f} min", "sub": "ML + 15m escalation + broadcast", "highlight": True},
        ]
    )


if st.session_state["auth_user"] is None:
    _render_login_screen()
    st.stop()


# =============================================================================
# AUTHENTICATED SIDEBAR (ZERO-FLICKER BOUND WIDGETS)
# =============================================================================
auth_user = st.session_state["auth_user"]
user_role = str(auth_user["role"])
all_ngos_sidebar = get_ngos(verified_only=False, db_path=DEFAULT_DB_PATH)
pending_ngo_count = sum(1 for n in all_ngos_sidebar if n.get("verification_status") == "pending")
pending_signup_count = len(get_pending_signups(db_path=DEFAULT_DB_PATH))
donor_location_map = {name: loc for name, loc in SAMPLE_DONORS}

with st.sidebar:
    st.markdown(
        '<div class="sl-brand">'
        '<div class="sl-brand-title">SurplusLink</div>'
        '<div class="sl-brand-meta">Byte Crew &middot; Team 26NGB20260</div>'
        "</div>",
        unsafe_allow_html=True,
    )

    user_card_html = (
        '<div class="sl-user-card">'
        f'<div class="sl-user-role">{html.escape(ROLE_LABELS.get(user_role, user_role.title()))}</div>'
        f'<div class="sl-user-name">{html.escape(str(auth_user["display_name"]))}</div>'
        f'<div class="sl-user-handle">@{html.escape(str(auth_user["username"]))}</div>'
        "</div>"
    )
    st.markdown(user_card_html, unsafe_allow_html=True)

    st.button(
        "Sign Out / Switch Role",
        key="sidebar_sign_out",
        use_container_width=True,
        on_click=_logout_user,
    )
    st.markdown("---")

    if user_role == "donor":
        st.radio(
            "Donor Workspace",
            options=list(DONOR_NAV_SECTIONS),
            key="donor_nav_section",
            label_visibility="collapsed",
        )
    elif user_role == "ngo":
        st.radio(
            "NGO Workspace",
            options=list(NGO_NAV_SECTIONS),
            key="ngo_nav_section",
            label_visibility="collapsed",
        )
        try:
            ngo_badge = get_ngo_portal_data(int(auth_user["entity_ref"]), db_path=DEFAULT_DB_PATH)
            inbox_cnt = len(ngo_badge["priority_offers"]) + len(ngo_badge["broadcast_offers"])
            pk_cnt = len(ngo_badge["claimed_pickups"])
            st.caption(f"Inbox: {inbox_cnt} pending offer(s) · {pk_cnt} active pickup(s)")
        except Exception:
            pass
    elif user_role == "driver":
        st.radio(
            "Driver Workspace",
            options=list(DRIVER_NAV_SECTIONS),
            key="driver_nav_section",
            label_visibility="collapsed",
        )
    else:
        # Admin navigation now lives in the top bar of the main area (same radio, same key).
        if pending_ngo_count > 0 or pending_signup_count > 0:
            st.caption(
                f"Admin queue: {pending_ngo_count} NGO(s) · {pending_signup_count} signup(s) awaiting approval in NGO Management."
            )

    st.markdown("---")
    st.radio(
        "Appearance",
        options=["Light", "Dark"],
        key="theme_label",
        horizontal=True,
    )

    zone_names = list(MYSURU_ZONES.keys())
    st.selectbox(
        "Mysuru Zone Preset",
        options=zone_names,
        key="mysuru_zone",
        on_change=_on_zone_change,
    )

    st.slider(
        "Max Dispatch Radius (km)",
        min_value=2.0,
        max_value=15.0,
        step=0.5,
        key="max_radius_km",
    )

    st.markdown("---")
    notifications = get_recent_notifications(limit=6, db_path=DEFAULT_DB_PATH)
    with st.expander(f"Activity Feed ({len(notifications)})", expanded=True):
        render_activity_feed(notifications)

    st.markdown("---")
    render_pwa_install_and_offline_widget(st.session_state["theme_label"].lower())
    db_engine_info = get_database_engine_info()
    st.caption(f"Storage Engine: {db_engine_info['label']}")

    if user_role == "admin":
        st.markdown("---")
        if st.button("Reset Demo Data", use_container_width=True, key="admin_reset_demo"):
            seed_database(DEFAULT_DB_PATH, reset=True)
            fresh_token = create_auth_session(
                username=auth_user["username"],
                role=auth_user["role"],
                db_path=DEFAULT_DB_PATH,
            )
            st.session_state["auth_session_token"] = fresh_token
            st.session_state["sim_results"] = None
            st.session_state["ai_status_msg"] = ""
            st.session_state["selected_listing_id"] = None
            st.session_state["last_feedback"] = (
                "success",
                "Mysuru demo dataset restored with fresh historical records, 4-role accounts, and pending NGO queue.",
            )
            _sync_query_params()
            st.rerun()


# ---- Admin top bar: brand, account, and section pills (key "nav_section" unchanged) ----
if user_role == "admin":
    topbar_l, topbar_r = st.columns([1, 1], gap="large")
    topbar_l.markdown('<div class="sl-topbar-brand">SurplusLink</div>', unsafe_allow_html=True)
    topbar_r.markdown(
        '<div class="sl-topbar-user">'
        f'{html.escape(ROLE_LABELS.get(user_role, user_role.title()).split(" / ")[0])}'
        f'<strong>{html.escape(str(auth_user["display_name"]))}</strong>'
        "</div>",
        unsafe_allow_html=True,
    )
    st.markdown('<div class="sl-pills"></div>', unsafe_allow_html=True)
    st.radio(
        "Admin Workspace",
        options=list(ADMIN_NAV_SECTIONS),
        key="nav_section",
        horizontal=True,
        label_visibility="collapsed",
    )

current_section = st.session_state["nav_section"]
current_mode = st.session_state["theme_label"].lower()
st.session_state["theme_mode"] = current_mode
current_radius = float(st.session_state["max_radius_km"])
zone_cfg = MYSURU_ZONES[st.session_state["mysuru_zone"]]
zone_center_lat = float(zone_cfg["center_lat"])
zone_center_lng = float(zone_cfg["center_lng"])
db_engine_badge = get_database_engine_info()["label"]
header_ctx = f"{st.session_state['mysuru_zone']} · Radius <= {current_radius:.1f} km · {db_engine_badge}"
_sync_query_params()


# =============================================================================
# ROLE ROUTING: DONOR, NGO, VOLUNTEER DRIVER
# =============================================================================
if user_role == "donor":
    active_donor = str(auth_user["entity_ref"] or auth_user["display_name"])
    render_donor_portal(
        donor_name=active_donor,
        donor_location=donor_location_map.get(active_donor) or auth_user.get("applicant_location") or zone_cfg["default_area"],
        section=st.session_state["donor_nav_section"],
        current_radius=current_radius,
        header_ctx=header_ctx,
        post_and_match_fn=_post_and_match_now,
        theme_mode=current_mode,
    )
    st.stop()

if user_role == "ngo":
    render_ngo_portal(
        ngo_id=int(auth_user["entity_ref"]),
        section=st.session_state["ngo_nav_section"],
        current_radius=current_radius,
        header_ctx=header_ctx,
        theme_mode=current_mode,
    )
    st.stop()

if user_role == "driver":
    render_driver_portal(
        driver_name=str(auth_user["entity_ref"] or auth_user["display_name"]),
        section=st.session_state["driver_nav_section"],
        header_ctx=header_ctx,
        theme_mode=current_mode,
    )
    st.stop()


# =============================================================================
# ADMIN PORTAL — VIEW 1: OVERVIEW & OPENSTREETMAP COVERAGE
# =============================================================================
if current_section == "Overview & Map":
    render_page_header(
        section="Overview & Map",
        title="Mysuru Operations Overview & Spatial Coverage",
        subtitle="Real-time cooked surplus food rescue performance across verified Mysuru NGOs, OpenStreetMap dispatch radius coverage, volunteer transport, and timed auto-escalation.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    if st.session_state.get("last_feedback"):
        fb_kind, fb_msg = st.session_state["last_feedback"]
        render_callout(fb_msg, kind=fb_kind)
        st.session_state["last_feedback"] = None

    impact = get_impact_summary(db_path=DEFAULT_DB_PATH)
    render_kpi_grid(
        [
            {
                "label": "Meals Delivered",
                "value": f"{impact['meals_delivered']:,}",
                "sub": f"{impact['food_rescued_kg']:,.1f} kg · {impact['deliveries']:,} transfers",
            },
            {"label": "CO2e Avoided", "value": f"{impact['co2e_avoided_kg']:,.1f} kg", "sub": "FAO 2.5 kg / kg factor"},
            {
                "label": "Avg Time to Claim",
                "value": f"{impact['avg_time_to_claim_min']:.1f} min",
                "sub": "Includes escalation waits",
                "tone": "positive" if impact["avg_time_to_claim_min"] <= 15.0 else "warn",
                "highlight": True,
            },
            {
                "label": "Rescued Before Expiry",
                "value": f"{impact['rescued_before_expiry_pct']:.1f}%",
                "sub": "Of resolved batches",
                "tone": "positive" if impact["rescued_before_expiry_pct"] >= 85.0 else "warn",
            },
        ]
    )

    queue_col, feed_col = st.columns([2.1, 1], gap="large")
    with feed_col:
        with st.container(border=True):
            st.markdown('<div class="sl-card-title">Recent activity</div>', unsafe_allow_html=True)
            render_activity_feed(notifications)
    with queue_col:
        st.markdown('<div class="sl-section-title">Active Rescue Queue</div>', unsafe_allow_html=True)
        open_listings = get_listings(status="open", db_path=DEFAULT_DB_PATH)
        claimed_listings = get_listings(status="claimed", db_path=DEFAULT_DB_PATH)
        active_pool = open_listings + claimed_listings

        if not active_pool:
            render_callout(
                "No open or claimed surplus batches right now. Post a batch from Post Surplus or launch a 50-meal sample batch below.",
                kind="info",
            )
            if st.button("Launch 50-Meal Sample Batch", type="primary"):
                ok, msg, lid = _post_and_match_now(
                    donor_name="Gokulam Grand Banquet",
                    location=zone_cfg["default_area"],
                    food_item="Vegetable Pulao & Kurma",
                    quantity=50,
                    is_veg=True,
                    safe_hours=4.0,
                )
                st.session_state["last_feedback"] = ("success" if ok else "danger", msg)
                if ok and lid is not None:
                    _queue_nav("nav_section", "Match & Escalate")
                st.rerun()
        else:
            now = datetime.now()
            queue_rows = []
            for item in active_pool:
                safe_dt = datetime.fromisoformat(item["safe_until"])
                _, rem_label = _format_remaining(safe_dt, now)
                stage = "Broadcast Pool" if (item["status"] == "open" and item.get("broadcast_mode")) else item["status"].title()
                pickup_col = (
                    _format_pickup_deadline(item.get("pickup_deadline"), now)[1]
                    if item["status"] == "claimed"
                    else "Awaiting claim"
                )
                queue_rows.append(
                    {
                        "ID": f"#{item['id']}",
                        "Donor Kitchen": item["donor_name"],
                        "Food Item": item["food_item"],
                        "Portions": item["quantity"],
                        "Diet": "Veg" if item["is_veg"] else "Non-Veg",
                        "Allergens": format_allergen_display(item.get("allergens"), item.get("allergen_notes"), empty_label="None"),
                        "Stage": stage,
                        "Pickup Limit": pickup_col,
                        "Safe Window": rem_label,
                        "FSSAI Check": "Confirmed" if item.get("fssai_confirmed") else "Missing",
                    }
                )
            render_styled_table(queue_rows)

    st.markdown('<div class="sl-section-title">Interactive OpenStreetMap Coverage — Mysuru</div>', unsafe_allow_html=True)
    overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
    render_mysuru_osm_map(
        center_lat=zone_center_lat,
        center_lng=zone_center_lng,
        radius_km=current_radius,
        ngos=overlay["ngos"],
        kitchens=overlay["kitchens"],
        routes=overlay["active_routes"],
        theme_mode=current_mode,
        height_px=430,
        focus_label=st.session_state["mysuru_zone"],
    )

    with st.expander("How a batch moves (6-step loop)", expanded=False):
        render_loop_strip()


# =============================================================================
# ADMIN PORTAL — VIEW 2: APPROVED NGOs MANAGEMENT (FULL CRUD)
# =============================================================================
elif current_section == "NGO Management":
    render_admin_ngo_management(
        current_radius=current_radius,
        center_lat=zone_center_lat,
        center_lng=zone_center_lng,
        theme_mode=current_mode,
        header_ctx=header_ctx,
    )


# =============================================================================
# ADMIN PORTAL — VIEW 3: POST SURPLUS (PERCEIVE & SAFETY GATE)
# =============================================================================
elif current_section == "Post Surplus":
    render_page_header(
        section="Post Surplus",
        title="Post Surplus Food",
        subtitle="Type or speak in English, Kannada, or Hindi — one input bar and one submit button for intake, safety checks, and Mysuru NGO matching.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    if st.session_state.get("admin_gate_test_msg"):
        render_callout(
            st.session_state["admin_gate_test_msg"],
            kind="danger",
            title="FSSAI Safety Gate Triggered",
        )
        st.session_state["admin_gate_test_msg"] = None

    admin_quick_templates = [
        {
            "label": "Gokulam Grand · 60 Veg Pulao",
            "kwargs": {
                "donor_name": "Gokulam Grand Banquet",
                "location": "Gokulam 3rd Stage, Mysuru",
                "food_item": "Vegetable Pulao & Kurma",
                "quantity": 60,
                "is_veg": True,
                "safe_hours": 4.0,
                "allergens": ["Dairy / Milk", "Tree Nuts"],
            },
        },
        {
            "label": "Vijayanagar Courtyard · 55 Bisi Bele",
            "kwargs": {
                "donor_name": "Vijayanagar Courtyard Kitchen",
                "location": "Vijayanagar 2nd Stage, Mysuru",
                "food_item": "Bisi Bele Bath",
                "quantity": 55,
                "is_veg": True,
                "safe_hours": 4.0,
                "allergens": ["Mustard"],
            },
        },
        {
            "label": "Royal Pavilion · 70 Chicken Biryani",
            "kwargs": {
                "donor_name": "Royal Pavilion Event Caterers",
                "location": "Sayyaji Rao Road, Mysuru",
                "food_item": "Chicken Biryani",
                "quantity": 70,
                "is_veg": False,
                "safe_hours": 3.5,
                "allergens": ["Dairy / Milk"],
            },
        },
    ]

    def _render_admin_gate_tests() -> None:
        st.caption("Safety gate verification tests:")
        if st.button("Test Gate: 32°C Danger Zone (Refused)", use_container_width=True, key="admin_gate_temp"):
            temp_res = create_listing(
                donor_name="Vinoba Road Residency Banquet",
                location="Vinoba Road, Mysuru",
                food_item="Sambar Rice (Lukewarm 32°C)",
                quantity=35,
                is_veg=True,
                safe_hours=4.0,
                fssai_confirmed=True,
                storage_mode="Hot Held (>60°C)",
                temperature_c=32.0,
                db_path=DEFAULT_DB_PATH,
            )
            st.session_state["admin_gate_test_msg"] = temp_res["reason"]
            st.rerun()
        if st.button("Test Gate: Expired Batch (Refused)", use_container_width=True, key="admin_gate_exp"):
            now_g = datetime.now()
            expired_res = create_listing(
                donor_name="Vinoba Road Residency Banquet",
                location="Vinoba Road, Mysuru",
                food_item="Curd Rice (Cooked 6h ago)",
                quantity=35,
                is_veg=True,
                cooked_at=now_g - timedelta(hours=6),
                safe_hours=4.0,
                fssai_confirmed=True,
                now=now_g,
                db_path=DEFAULT_DB_PATH,
            )
            st.session_state["admin_gate_test_msg"] = expired_res["reason"]
            st.rerun()

    donor_options = [d[0] for d in SAMPLE_DONORS] + ["Other Mysuru Commercial Kitchen"]
    render_surplus_composer(
        prefix="admin_cmp",
        default_donor_name=donor_options[0],
        default_location=zone_cfg["default_area"],
        current_radius=current_radius,
        post_and_match_fn=_post_and_match_now,
        donor_options=donor_options,
        redirect_nav_key="nav_section",
        redirect_section="Match & Escalate",
        theme_mode=current_mode,
        quick_templates=admin_quick_templates,
        extra_admin_tests_fn=_render_admin_gate_tests,
    )


# =============================================================================
# ADMIN PORTAL — VIEW 4: MATCH & ESCALATE (DYNAMIC KM, DIET FILTER, PIN)
# =============================================================================
elif current_section == "Match & Escalate":
    render_page_header(
        section="Match & Escalate",
        title="Smart NGO Matching, Dynamic Road Distance & Escalation",
        subtitle="ML acceptance probability, reply-speed smoothing, Veg-Only dietary filtering, and real Donor <-> NGO Mysuru Haversine distances rank verified NGOs live.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    if st.session_state.get("last_feedback"):
        fb_kind, fb_msg = st.session_state["last_feedback"]
        render_callout(fb_msg, kind=fb_kind)
        st.session_state["last_feedback"] = None

    open_listings = get_listings(status="open", db_path=DEFAULT_DB_PATH)
    claimed_listings = get_listings(status="claimed", db_path=DEFAULT_DB_PATH)
    active_pool = open_listings + claimed_listings

    if not active_pool:
        render_callout(
            "No active open or claimed listings right now. Post a batch in Post Surplus or create a 50-meal sample batch below.",
            kind="info",
        )
        if st.button("Create 50-Meal Sample Batch", type="primary"):
            ok, msg, _ = _post_and_match_now(
                donor_name="Gokulam Grand Banquet",
                location=zone_cfg["default_area"],
                food_item="Vegetable Pulao & Kurma",
                quantity=50,
                is_veg=True,
                safe_hours=4.0,
            )
            st.session_state["last_feedback"] = ("success" if ok else "danger", msg)
            st.rerun()
        selected_listing = None
        preview_qty = 50
        preview_is_veg = True
        preview_lat, preview_lng = zone_center_lat, zone_center_lng
    else:
        option_labels = []
        option_map = {}
        default_idx = 0
        for idx, item in enumerate(active_pool):
            stage_tag = "BROADCAST" if (item["status"] == "open" and item.get("broadcast_mode")) else item["status"].upper()
            diet_tag = "Veg" if item["is_veg"] else "Non-Veg"
            split_tag = f" · {item['split_label']}" if item.get("split_label") else ""
            urgent_tag = " · URGENT" if item.get("urgency_broadcast") else ""
            label = f"#{item['id']}{split_tag} — {item['food_item']} ({item['quantity']} {diet_tag} · {item['donor_name']} · {stage_tag}{urgent_tag})"
            option_labels.append(label)
            option_map[label] = item
            if st.session_state.get("selected_listing_id") == item["id"]:
                default_idx = idx

        selected_label = st.selectbox("Active Listing", option_labels, index=default_idx)
        selected_listing = option_map[selected_label]
        st.session_state["selected_listing_id"] = int(selected_listing["id"])
        _sync_query_params()
        preview_qty = int(selected_listing["quantity"])
        preview_is_veg = bool(selected_listing["is_veg"])
        preview_lat = float(selected_listing["latitude"])
        preview_lng = float(selected_listing["longitude"])

        now = datetime.now()
        safe_dt = datetime.fromisoformat(selected_listing["safe_until"])
        mins_left, safe_label = _format_remaining(safe_dt, now)

        with get_connection(DEFAULT_DB_PATH) as conn:
            offers_for_listing = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT o.*, n.name AS ngo_name, n.has_vehicle, n.distance_km,
                           n.latitude AS ngo_lat, n.longitude AS ngo_lng,
                           n.location AS ngo_location, n.contact_phone AS ngo_contact_phone
                    FROM offers o
                    JOIN ngos n ON n.id = o.ngo_id
                    WHERE o.listing_id = ?
                    ORDER BY o.id DESC
                    """,
                    (selected_listing["id"],),
                ).fetchall()
            ]
        for o in offers_for_listing:
            o["distance_km"] = compute_mysuru_distance_km(
                preview_lat, preview_lng, o["ngo_lat"], o["ngo_lng"]
            )

        pending_priority = next(
            (o for o in offers_for_listing if o["status"] == "pending" and not o["is_broadcast"]),
            None,
        )
        pending_broadcasts = [
            o for o in offers_for_listing if o["status"] == "pending" and o["is_broadcast"]
        ]
        accepted_offer = next((o for o in offers_for_listing if o["status"] == "accepted"), None)

        if pending_priority:
            window_label = "15-Min Offer Window"
            window_status = _format_priority_window(pending_priority["created_at"], now)
            window_sub = "Auto-escalates on timeout"
            window_tone = ""
            stage_display = f"Priority #{pending_priority['escalated_rank']}"
        elif pending_broadcasts:
            window_label = "Broadcast Dispatch"
            window_status = f"{len(pending_broadcasts)} NGOs notified"
            window_sub = "First claim locks pickup"
            window_tone = "warn"
            stage_display = "Broadcast All"
        elif selected_listing["status"] == "claimed":
            p_mins, p_label = _format_pickup_deadline(selected_listing.get("pickup_deadline"), now)
            window_label = f"{PICKUP_WINDOW_MINUTES}-Min Pickup Deadline"
            window_status = p_label
            window_sub = "Auto-reassigns if NGO no-shows"
            window_tone = "warn" if p_mins <= 10 else "positive"
            stage_display = f"Claimed · {accepted_offer['ngo_name']}" if accepted_offer else "Claimed"
        else:
            window_label = "Dispatch Window"
            window_status = "Idle"
            window_sub = "Awaiting action"
            window_tone = ""
            stage_display = selected_listing["status"].title()

        split_sub = f" · {selected_listing['split_label']}" if selected_listing.get("split_label") else ""
        storage_sub = _format_storage_temp_label(
            selected_listing.get("storage_mode"), selected_listing.get("temperature_c")
        )
        render_kpi_grid(
            [
                {
                    "label": "Batch Quantity",
                    "value": f"{selected_listing['quantity']} meals",
                    "sub": ("Vegetarian" if preview_is_veg else "Non-Vegetarian (Veg-Only excluded)") + split_sub,
                },
                {"label": "Dispatch Stage", "value": stage_display, "sub": f"{selected_listing['donor_name']} ({selected_listing['location']})"},
                {
                    "label": "Safe-Until Countdown",
                    "value": safe_label,
                    "sub": storage_sub,
                    "tone": "warn" if mins_left <= 60 else "positive",
                },
                {
                    "label": window_label,
                    "value": window_status,
                    "sub": window_sub,
                    "tone": window_tone,
                },
            ]
        )

        if mins_left <= 60:
            render_callout(
                f"Urgency mode active: only {mins_left} minutes remain before safe-until expiry (auto-broadcast threshold <= 60 min).",
                kind="warn",
            )

        sel_all_csv, sel_all_note = normalize_allergens(
            selected_listing.get("allergens"), selected_listing.get("allergen_notes")
        )
        if sel_all_csv or sel_all_note:
            warn_bits = []
            if sel_all_csv:
                warn_bits.append(f"**Contains:** {sel_all_csv}")
            if sel_all_note:
                warn_bits.append(f"**Notes:** {sel_all_note}")
            render_callout(
                " · ".join(warn_bits),
                kind="warn",
                title="Allergen Warning (Informational)",
            )

    cooked_dt = (
        datetime.fromisoformat(selected_listing["cooked_at"])
        if selected_listing
        else datetime.now()
    )
    preview_perish = (
        str(selected_listing.get("perishability_type") or "perishable")
        if selected_listing
        else "perishable"
    )

    tab_ngo, tab_driver, tab_handover = st.tabs(
        ["NGO Matching & Escalation", "Volunteer Driver Opt-In", "Handover, Map & Overrides"]
    )

    with tab_ngo:
        ucb_col1, ucb_col2 = st.columns([2.2, 1])
        current_alpha = get_cold_start_alpha(db_path=DEFAULT_DB_PATH)
        chosen_alpha = ucb_col1.slider(
            "UCB Cold-Start Exploration Weight (alpha for newly verified NGOs with < 3 decided offers)",
            min_value=0.0,
            max_value=0.25,
            value=float(current_alpha),
            step=0.01,
            key="admin_ucb_alpha_slider",
        )
        if abs(float(chosen_alpha) - float(current_alpha)) >= 0.005:
            set_cold_start_alpha(float(chosen_alpha), db_path=DEFAULT_DB_PATH)
        ucb_col2.caption(
            "Deterministic 4-tier tie-breaker activates automatically when top scores are within 0.02."
        )

        ml_result = rank_ngos_with_ml(
            quantity=preview_qty,
            weekday=selected_listing["weekday"] if selected_listing else None,
            hour_of_day=cooked_dt.hour,
            max_distance_km=current_radius,
            is_veg=preview_is_veg,
            donor_lat=preview_lat,
            donor_lng=preview_lng,
            perishability_type=preview_perish,
            cold_start_alpha=float(chosen_alpha),
            db_path=DEFAULT_DB_PATH,
        )

        render_callout(ml_result["why_summary"], kind="info", title="ML Ranking, UCB Fairness & Tie-Breaker Rationale")

        ranked_rows = ml_result["ranked_ngos"]
        if ranked_rows:
            display_df = pd.DataFrame(
                [
                    {
                        "Rank": idx + 1,
                        "NGO Name": r["name"],
                        "Road Distance (km)": r["distance_km"],
                        "Capacity": r["capacity"],
                        "24h Load / Cap": r.get("daily_load_label", f"{r.get('daily_load_meals', 0)} / {r.get('daily_cap_meals', 120)}"),
                        "Dietary Policy": r["dietary_policy"],
                        "Transport": r["vehicle_label"],
                        "Predicted Acceptance (%)": r["predicted_acceptance_pct"],
                        "Typical Reply (min)": r["smoothed_wait_minutes"],
                        "UCB / Fairness": r.get("fairness_note", "Standard"),
                        "Tie-Breaker": r.get("tie_break_reason") or "—",
                        "Score": r["score"],
                    }
                    for idx, r in enumerate(ranked_rows)
                ]
            )
            render_styled_table(display_df)

        if selected_listing is not None:
            if selected_listing["status"] == "open" and pending_priority is not None:
                st.markdown(
                    f'<div class="sl-section-title">Priority Offer #{pending_priority["escalated_rank"]} · {pending_priority["ngo_name"]} (~{pending_priority["distance_km"]:.1f} km · Awaiting Reply)</div>',
                    unsafe_allow_html=True,
                )
                b1, b2, b3 = st.columns(3)
                if b1.button("Simulate NGO Accept", type="primary", use_container_width=True):
                    acc_res = respond_to_offer(
                        offer_id=int(pending_priority["id"]),
                        accepted=True,
                        reply_minutes=4.5,
                        outcome="accepted",
                        db_path=DEFAULT_DB_PATH,
                    )
                    deadline_hm = (
                        datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M")
                        if acc_res.get("pickup_deadline")
                        else ""
                    )
                    drv_offer = acc_res.get("driver_offer") or {}
                    drv_note = (
                        f" NGO has no vehicle — sent Priority Driver Offer #{drv_offer['escalated_rank']} to **{drv_offer['driver_name']}**."
                        if acc_res.get("ngo_needs_driver") and drv_offer.get("created")
                        else ""
                    )
                    st.session_state["last_feedback"] = (
                        "success",
                        f"**{pending_priority['ngo_name']}** accepted Offer #{pending_priority['escalated_rank']}. "
                        f"Generated Handover PIN **{acc_res.get('handover_pin', '----')}** · Pickup limit **{deadline_hm}**.{drv_note}",
                    )
                    st.rerun()

                if b2.button("Simulate NGO Decline", use_container_width=True):
                    esc = escalate_offer(
                        listing_id=int(selected_listing["id"]),
                        timeout_minutes=3.5,
                        max_distance_km=current_radius,
                        mark_outcome="declined",
                        db_path=DEFAULT_DB_PATH,
                    )
                    if esc.get("broadcasted"):
                        joined = ", ".join(esc["ngo_names"])
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"**{pending_priority['ngo_name']}** declined. Escalated to **Broadcast Pool** for all remaining Mysuru NGOs in radius: {joined}.",
                        )
                    elif esc.get("escalated"):
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"**{pending_priority['ngo_name']}** declined. Escalated immediately to **{esc['ngo_name']}** (Priority #{esc['escalated_rank']}).",
                        )
                    else:
                        st.session_state["last_feedback"] = ("danger", esc.get("reason", "No further NGOs available."))
                    st.rerun()

                if b3.button("Simulate 15-Min Timeout (Escalate)", use_container_width=True):
                    esc = escalate_offer(
                        listing_id=int(selected_listing["id"]),
                        timeout_minutes=15.0,
                        max_distance_km=current_radius,
                        mark_outcome="ignored",
                        db_path=DEFAULT_DB_PATH,
                    )
                    if esc.get("broadcasted"):
                        joined = ", ".join(esc["ngo_names"])
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"**{pending_priority['ngo_name']}** did not reply within 15 min. Automatically opened **Broadcast to All Eligible NGOs**: {joined}.",
                        )
                    elif esc.get("escalated"):
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"**{pending_priority['ngo_name']}** timed out (15 min). Auto-escalated to **{esc['ngo_name']}** (Priority #{esc['escalated_rank']}).",
                        )
                    else:
                        st.session_state["last_feedback"] = ("danger", esc.get("reason", "Escalation ended."))
                    st.rerun()

                wa_admin_pend = build_whatsapp_dispatch_url(
                    recipient_phone=str(pending_priority.get("ngo_contact_phone") or ""),
                    listing_id=int(selected_listing["id"]),
                    donor_name=selected_listing["donor_name"],
                    donor_location=selected_listing["location"],
                    food_item=selected_listing["food_item"],
                    quantity=int(selected_listing["quantity"]),
                    is_veg=bool(selected_listing["is_veg"]),
                    perishability_type=str(selected_listing.get("perishability_type") or "perishable"),
                    allergens=selected_listing.get("allergens"),
                    allergen_notes=selected_listing.get("allergen_notes"),
                    ngo_name=pending_priority["ngo_name"],
                    donor_lat=selected_listing.get("latitude"),
                    donor_lng=selected_listing.get("longitude"),
                    stage="Priority Offer",
                )
                render_whatsapp_link_button(
                    wa_admin_pend,
                    label=f"WhatsApp {pending_priority['ngo_name']} Priority Offer Alert (Free 1-Tap)",
                )

            elif selected_listing["status"] == "open" and pending_broadcasts:
                st.markdown(
                    '<div class="sl-section-title">Stage 2 Broadcast Active · All Remaining Eligible Mysuru NGOs</div>',
                    unsafe_allow_html=True,
                )
                render_callout(
                    "Priority rounds timed out or were declined. This batch is now broadcast simultaneously to all remaining verified, diet-compatible Mysuru NGOs within the active radius.",
                    kind="warn",
                )
                cols = st.columns(min(3, len(pending_broadcasts)))
                for idx, b_offer in enumerate(pending_broadcasts):
                    col = cols[idx % len(cols)]
                    btn_label = f"Claim as {b_offer['ngo_name']} (~{b_offer['distance_km']:.1f} km)"
                    if col.button(btn_label, key=f"bcast_claim_{b_offer['id']}", type="primary" if idx == 0 else "secondary", use_container_width=True):
                        acc_res = respond_to_offer(
                            offer_id=int(b_offer["id"]),
                            accepted=True,
                            reply_minutes=3.0,
                            outcome="accepted",
                            db_path=DEFAULT_DB_PATH,
                        )
                        deadline_hm = (
                            datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M")
                            if acc_res.get("pickup_deadline")
                            else ""
                        )
                        drv_offer = acc_res.get("driver_offer") or {}
                        drv_note = (
                            f" NGO has no vehicle — sent Priority Driver Offer #{drv_offer['escalated_rank']} to **{drv_offer['driver_name']}**."
                            if acc_res.get("ngo_needs_driver") and drv_offer.get("created")
                            else ""
                        )
                        st.session_state["last_feedback"] = (
                            "success",
                            f"**{b_offer['ngo_name']}** claimed from Broadcast Pool! Handover PIN: **{acc_res.get('handover_pin', '----')}** · Pickup limit **{deadline_hm}**.{drv_note}",
                        )
                        st.rerun()

            if offers_for_listing:
                with st.expander("Offer Learning & Escalation Trail", expanded=False):
                    trail_df = pd.DataFrame(
                        [
                            {
                                "Round": "Broadcast" if o["is_broadcast"] else f"Priority #{o['escalated_rank']}",
                                "NGO": o["ngo_name"],
                                "Road km": o["distance_km"],
                                "Status": o["status"].replace("_", " ").title(),
                                "Reply (min)": f"{o['reply_minutes']:.1f}" if o["reply_minutes"] is not None else "Pending",
                                "UCB Bonus": f"+{float(o.get('exploration_bonus') or 0.0):.3f}" if float(o.get("exploration_bonus") or 0.0) > 0 else "—",
                                "Tie-Breaker": o.get("tie_break_reason") or "—",
                                "Notes / Reason": o.get("cancel_reason") or "—",
                                "Dispatched At": o["created_at"],
                            }
                            for o in offers_for_listing
                        ]
                    )
                    render_styled_table(trail_df)

    with tab_driver:
        if selected_listing is None or selected_listing["status"] != "claimed":
            render_callout(
                "Volunteer driver opt-in dispatch activates once an NGO claims the selected batch under **NGO Matching & Escalation**.",
                kind="info",
            )
        else:
            needs_volunteer = accepted_offer is not None and not bool(accepted_offer["has_vehicle"])
            listing_key = str(selected_listing["id"])
            with get_connection(DEFAULT_DB_PATH) as conn:
                driver_offers_for_listing = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM driver_offers WHERE listing_id = ? ORDER BY id DESC",
                        (int(selected_listing["id"]),),
                    ).fetchall()
                ]
            pending_drv_priority = next(
                (d for d in driver_offers_for_listing if d["status"] == "pending" and not d["is_broadcast"]),
                None,
            )
            pending_drv_bcasts = [
                d for d in driver_offers_for_listing if d["status"] == "pending" and d["is_broadcast"]
            ]

            current_assigned = selected_listing.get("assigned_driver")
            if current_assigned:
                render_callout(
                    f"Volunteer transport confirmed: **{current_assigned}** is assigned to Batch #{listing_key}.",
                    kind="success",
                )
            else:
                drv_rank_res = rank_drivers_with_ml(
                    quantity=int(selected_listing["quantity"]),
                    donor_lat=preview_lat,
                    donor_lng=preview_lng,
                    weekday=selected_listing.get("weekday"),
                    hour_of_day=cooked_dt.hour,
                    exclude_listing_id=int(selected_listing["id"]),
                    perishability_type=preview_perish,
                    cold_start_alpha=float(chosen_alpha),
                    db_path=DEFAULT_DB_PATH,
                )
                ngo_label = accepted_offer["ngo_name"] if accepted_offer else "Claiming NGO"
                if needs_volunteer:
                    render_callout(
                        f"**{ngo_label}** does not operate its own pickup vehicle. "
                        "Drivers opt in rather than being assigned automatically. "
                        + drv_rank_res["why_summary"],
                        kind="warn",
                        title="Opt-In Volunteer Driver Ranking & Escalation",
                    )
                else:
                    render_callout(
                        f"**{ngo_label}** has its own pickup vehicle, or you can send an opt-in offer to a ranked Mysuru volunteer driver below if transport backup is needed. "
                        + drv_rank_res["why_summary"],
                        kind="info",
                        title="Optional Volunteer Driver Opt-In Dispatch",
                    )

                if drv_rank_res["ranked_drivers"]:
                    drv_df = pd.DataFrame(
                        [
                            {
                                "Rank": idx + 1,
                                "Driver Name": d["name"],
                                "Vehicle": d["vehicle"],
                                "Capacity": d["capacity_meals"],
                                "Distance (km)": d["distance_km"],
                                "Predicted Acceptance (%)": d["predicted_acceptance_pct"],
                                "Reply Speed (min)": d["smoothed_wait_minutes"],
                                "Score": d["score"],
                                "Reason": d["explanation"],
                            }
                            for idx, d in enumerate(drv_rank_res["ranked_drivers"])
                        ]
                    )
                    render_styled_table(drv_df)

                if pending_drv_priority is not None:
                    drv_win = _format_priority_window(pending_drv_priority["created_at"], now)
                    st.caption(
                        f"Pending Priority Driver Offer #{pending_drv_priority['escalated_rank']}: "
                        f"**{pending_drv_priority['driver_name']}** (~{float(pending_drv_priority.get('distance_km') or 0.0):.1f} km · {drv_win})"
                    )
                    db1, db2, db3 = st.columns(3)
                    if db1.button("Simulate Driver Accept", key=f"adm_drv_acc_{listing_key}", type="primary", use_container_width=True):
                        try:
                            d_res = respond_to_driver_offer(
                                driver_offer_id=int(pending_drv_priority["id"]),
                                accepted=True,
                                reply_minutes=4.0,
                                outcome="accepted",
                                db_path=DEFAULT_DB_PATH,
                            )
                            st.session_state["last_feedback"] = (
                                "success",
                                f"Driver **{d_res['driver_name']}** accepted pickup offer and is now attached as **{d_res['assigned_driver']}**.",
                            )
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger")
                    if db2.button("Simulate Driver Decline", key=f"adm_drv_dec_{listing_key}", use_container_width=True):
                        d_res = respond_to_driver_offer(
                            driver_offer_id=int(pending_drv_priority["id"]),
                            accepted=False,
                            reply_minutes=3.5,
                            outcome="declined",
                            db_path=DEFAULT_DB_PATH,
                        )
                        esc = d_res.get("escalation") or {}
                        if esc.get("broadcasted"):
                            st.session_state["last_feedback"] = (
                                "warn",
                                f"**{d_res['driver_name']}** declined. Broadcast pickup offer to remaining drivers: {', '.join(esc.get('driver_names', []))}.",
                            )
                        elif esc.get("escalated"):
                            st.session_state["last_feedback"] = (
                                "warn",
                                f"**{d_res['driver_name']}** declined. Escalated Priority Driver Offer #{esc['escalated_rank']} to **{esc['driver_name']}**.",
                            )
                        else:
                            st.session_state["last_feedback"] = ("danger", esc.get("reason", "No remaining volunteer drivers available."))
                        st.rerun()
                    if db3.button("Simulate Driver 15-Min Timeout", key=f"adm_drv_to_{listing_key}", use_container_width=True):
                        esc = escalate_driver_offer(
                            listing_id=int(selected_listing["id"]),
                            timeout_minutes=15.0,
                            mark_outcome="ignored",
                            db_path=DEFAULT_DB_PATH,
                        )
                        if esc.get("broadcasted"):
                            st.session_state["last_feedback"] = (
                                "warn",
                                f"**{pending_drv_priority['driver_name']}** timed out (15 min). Broadcast pickup offer to: {', '.join(esc.get('driver_names', []))}.",
                            )
                        elif esc.get("escalated"):
                            st.session_state["last_feedback"] = (
                                "warn",
                                f"**{pending_drv_priority['driver_name']}** did not reply in 15 min (logged ignored). Escalated to **{esc['driver_name']}**.",
                            )
                        else:
                            st.session_state["last_feedback"] = ("danger", esc.get("reason", "No remaining volunteer drivers available."))
                        st.rerun()
                elif pending_drv_bcasts:
                    st.caption(f"Broadcast Driver Pool Active ({len(pending_drv_bcasts)} driver(s) notified). First driver to accept claims the pickup.")
                    dcols = st.columns(min(3, len(pending_drv_bcasts)))
                    for didx, bo in enumerate(pending_drv_bcasts):
                        if dcols[didx % len(dcols)].button(
                            f"Accept as {bo['driver_name']}",
                            key=f"adm_drv_bcast_{bo['id']}",
                            use_container_width=True,
                        ):
                            try:
                                d_res = respond_to_driver_offer(
                                    driver_offer_id=int(bo["id"]),
                                    accepted=True,
                                    reply_minutes=3.0,
                                    outcome="accepted",
                                    db_path=DEFAULT_DB_PATH,
                                )
                                st.session_state["last_feedback"] = (
                                    "success",
                                    f"Driver **{d_res['driver_name']}** accepted from Broadcast Pool and is attached to Batch #{listing_key}.",
                                )
                                st.rerun()
                            except ValueError as exc:
                                render_callout(str(exc), kind="danger")
                elif drv_rank_res["ranked_drivers"]:
                    target_opts = ["auto"] + [str(d["username"]) for d in drv_rank_res["ranked_drivers"]]
                    target_labels = {"auto": f"Auto-Select Top Ranked (#1: {drv_rank_res['ranked_drivers'][0]['name']})"}
                    for d in drv_rank_res["ranked_drivers"]:
                        target_labels[str(d["username"])] = (
                            f"{d['name']} — {d['vehicle']} (Cap {d['capacity_meals']} · ~{d['distance_km']:.1f} km)"
                        )
                    sel_drv_user = st.selectbox(
                        "Choose Volunteer Driver to Send Opt-In Offer",
                        options=target_opts,
                        format_func=lambda u: target_labels.get(u, u),
                        key=f"adm_drv_pick_{listing_key}",
                    )
                    dc1, dc2 = st.columns(2)
                    if dc1.button("Send Opt-In Driver Offer", key=f"adm_drv_dispatch_{listing_key}", type="primary", use_container_width=True):
                        try:
                            d_off = create_priority_driver_offer(
                                int(selected_listing["id"]),
                                driver_username=None if sel_drv_user == "auto" else sel_drv_user,
                                db_path=DEFAULT_DB_PATH,
                            )
                            st.session_state["last_feedback"] = (
                                ("success", f"Dispatched Opt-In Driver Offer #{d_off['escalated_rank']} to **{d_off['driver_name']}**.")
                                if d_off.get("created")
                                else ("warn", d_off.get("reason", "No eligible driver available."))
                            )
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger")
                    if dc2.button("Broadcast Offer to All Eligible Drivers", key=f"adm_drv_bcast_all_{listing_key}", use_container_width=True):
                        b_res = broadcast_to_remaining_drivers(
                            int(selected_listing["id"]),
                            include_previously_declined=True,
                            db_path=DEFAULT_DB_PATH,
                        )
                        st.session_state["last_feedback"] = (
                            ("success", f"Broadcast opt-in pickup offer to: **{', '.join(b_res['driver_names'])}**.")
                            if b_res.get("broadcasted")
                            else ("warn", b_res.get("reason", "No eligible drivers available."))
                        )
                        st.rerun()

            if driver_offers_for_listing:
                with st.expander("Volunteer Driver Offer & Escalation Trail", expanded=False):
                    drv_trail_df = pd.DataFrame(
                        [
                            {
                                "Round": "Broadcast" if d["is_broadcast"] else f"Priority #{d['escalated_rank']}",
                                "Driver": d["driver_name"],
                                "Road km": d["distance_km"],
                                "Status": str(d["status"]).replace("_", " ").title(),
                                "Reply (min)": f"{d['reply_minutes']:.1f}" if d["reply_minutes"] is not None else "Pending",
                                "Dispatched At": d["created_at"],
                            }
                            for d in driver_offers_for_listing
                        ]
                    )
                    render_styled_table(drv_trail_df)

    with tab_handover:
        if selected_listing is None:
            render_callout("Select or create a batch to inspect its live OpenStreetMap route and handover PIN controls.", kind="info")
        else:
            overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
            listing_routes = [r for r in overlay["active_routes"] if r["listing_id"] == int(selected_listing["id"])]
            render_mysuru_osm_map(
                center_lat=preview_lat,
                center_lng=preview_lng,
                radius_km=current_radius,
                ngos=overlay["ngos"],
                kitchens=[
                    {
                        "name": selected_listing["donor_name"],
                        "location": selected_listing["location"],
                        "latitude": preview_lat,
                        "longitude": preview_lng,
                        "active_count": 1,
                        "delivered_meals": 0,
                    }
                ],
                routes=listing_routes,
                theme_mode=current_mode,
                height_px=340,
                focus_label=f"{selected_listing['donor_name']} ({selected_listing['location']})",
            )

            listing_key = str(selected_listing["id"])
            if selected_listing["status"] == "claimed":
                needs_volunteer = accepted_offer is not None and not bool(accepted_offer["has_vehicle"])
                current_assigned = selected_listing.get("assigned_driver")
                if current_assigned:
                    volunteer_options = [current_assigned, "NGO Own Vehicle"]
                elif needs_volunteer:
                    volunteer_options = ["Awaiting Volunteer Driver Accept", "NGO Own Vehicle"]
                else:
                    volunteer_options = ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"]

                if selected_listing.get("handover_pin"):
                    st.caption(
                        f"Active Handover PIN (held by {accepted_offer['ngo_name'] if accepted_offer else 'NGO'} / driver): "
                        f"`{selected_listing['handover_pin']}`"
                    )

                tr_col, pin_col, btn_col = st.columns([1.4, 1, 1])
                chosen_driver = tr_col.selectbox(
                    "Pickup Transport Status",
                    volunteer_options,
                    index=0,
                    key=f"driver_select_{listing_key}",
                )
                admin_pin_in = pin_col.text_input(
                    "4-Digit Pickup Handover PIN",
                    max_chars=4,
                    placeholder="Enter batch PIN",
                    key=f"admin_pin_input_{listing_key}",
                )
                with btn_col:
                    st.markdown("<div style='height: 1.7rem'></div>", unsafe_allow_html=True)
                    confirm_deliv_btn = st.button(
                        "Confirm Delivered",
                        type="primary",
                        use_container_width=True,
                        key=f"adm_confirm_deliv_{listing_key}",
                    )

                ex_photo_col, ex_wa_col, ex_ov_col = st.columns(3)
                with ex_photo_col:
                    with _admin_action_panel("Attach Photo Proof"):
                        admin_proof_photo = st.file_uploader(
                            "Doorstep Delivery Photo (JPEG/PNG/WebP, max 2 MB)",
                            type=["jpg", "jpeg", "png", "webp"],
                            key=f"admin_deliv_photo_{listing_key}",
                        )
                with ex_wa_col:
                    if accepted_offer is not None:
                        wa_admin_claimed = build_whatsapp_dispatch_url(
                            recipient_phone=str(accepted_offer.get("ngo_contact_phone") or ""),
                            listing_id=int(selected_listing["id"]),
                            donor_name=selected_listing["donor_name"],
                            donor_location=selected_listing["location"],
                            food_item=selected_listing["food_item"],
                            quantity=int(selected_listing["quantity"]),
                            is_veg=bool(selected_listing["is_veg"]),
                            perishability_type=str(selected_listing.get("perishability_type") or "perishable"),
                            allergens=selected_listing.get("allergens"),
                            allergen_notes=selected_listing.get("allergen_notes"),
                            ngo_name=accepted_offer["ngo_name"],
                            handover_pin=selected_listing.get("handover_pin"),
                            pickup_deadline=selected_listing.get("pickup_deadline") or _format_pickup_deadline(selected_listing.get("pickup_deadline"), now)[1],
                            donor_lat=selected_listing.get("latitude"),
                            donor_lng=selected_listing.get("longitude"),
                            stage="Claimed Pickup",
                        )
                        render_whatsapp_link_button(
                            wa_admin_claimed,
                            label=f"WhatsApp {accepted_offer['ngo_name']}",
                        )
                with ex_ov_col:
                    with _admin_action_panel("No-Show / Cancel / Rescind"):
                        st.caption("NGO Side — Cancel or 30-Min No-Show")
                        ngo_cancel_choice = st.selectbox(
                            "NGO cancellation reason",
                            options=list(NGO_CANCEL_REASONS),
                            key=f"ngo_cancel_reason_{listing_key}",
                        )
                        ngo_custom_reason = ""
                        if ngo_cancel_choice.startswith("Other"):
                            ngo_custom_reason = st.text_input(
                                "Specify NGO cancellation reason",
                                key=f"ngo_cancel_custom_{listing_key}",
                                placeholder="Brief reason for backing out...",
                            )
                        resolved_ngo_reason = (
                            ngo_custom_reason.strip()
                            if ngo_cancel_choice.startswith("Other")
                            else ngo_cancel_choice
                        )
                        n_btn1, n_btn2 = st.columns(2)
                        if n_btn1.button("NGO Cancel & Reassign", key=f"btn_ngo_cancel_{listing_key}", use_container_width=True):
                            if not resolved_ngo_reason:
                                render_callout("Enter a cancellation reason before cancelling.", kind="warn")
                            else:
                                res = handle_claimed_pickup_failure(
                                    listing_id=int(selected_listing["id"]),
                                    outcome="ngo_cancelled",
                                    reason=resolved_ngo_reason,
                                    max_distance_km=current_radius,
                                    db_path=DEFAULT_DB_PATH,
                                )
                                st.session_state["last_feedback"] = _format_reassignment_feedback(
                                    res, f"cancelled accepted pickup ({resolved_ngo_reason})"
                                )
                                st.rerun()
                        if n_btn2.button("Report 30-Min No-Show", key=f"btn_no_show_{listing_key}", use_container_width=True):
                            res = handle_claimed_pickup_failure(
                                listing_id=int(selected_listing["id"]),
                                outcome="no_show",
                                reason="NGO did not arrive within the 30-minute pickup collection limit.",
                                max_distance_km=current_radius,
                                db_path=DEFAULT_DB_PATH,
                            )
                            st.session_state["last_feedback"] = _format_reassignment_feedback(
                                res, "missed the 30-min pickup deadline (No-Show)"
                            )
                            st.rerun()

                        st.markdown("---")
                        st.caption("Donor Side — Rescind Without NGO Penalty")
                        donor_rescind_choice = st.selectbox(
                            "Donor rescind reason",
                            options=list(DONOR_RESCIND_REASONS),
                            key=f"donor_rescind_claimed_{listing_key}",
                        )
                        donor_custom_reason = ""
                        if donor_rescind_choice.startswith("Other"):
                            donor_custom_reason = st.text_input(
                                "Specify donor rescind reason",
                                key=f"donor_rescind_custom_{listing_key}",
                                placeholder="Why is this batch being withdrawn?",
                            )
                        resolved_donor_reason = (
                            donor_custom_reason.strip()
                            if donor_rescind_choice.startswith("Other")
                            else donor_rescind_choice
                        )
                        if st.button("Donor Rescind Offer", key=f"btn_donor_rescind_claimed_{listing_key}", use_container_width=True):
                            if not resolved_donor_reason:
                                render_callout("Please provide a reason before rescinding this donation.", kind="warn")
                            else:
                                rescind_res = rescind_listing_by_donor(
                                    listing_id=int(selected_listing["id"]),
                                    reason=resolved_donor_reason,
                                    db_path=DEFAULT_DB_PATH,
                                )
                                notified = ", ".join(rescind_res["notified_ngos"]) or "active queue"
                                st.session_state["last_feedback"] = (
                                    "info",
                                    f"Donor rescinded Listing #{selected_listing['id']} ({resolved_donor_reason}). "
                                    f"Notified **{notified}** with zero reliability penalty.",
                                )
                                st.rerun()

                if confirm_deliv_btn:
                    if chosen_driver == "Awaiting Volunteer Driver Accept":
                        render_callout(
                            "No volunteer driver has accepted yet. Accept/simulate a driver offer under Volunteer Driver Opt-In, or switch Pickup Transport Status to 'NGO Own Vehicle'.",
                            kind="warn",
                            title="Awaiting Volunteer Driver Opt-In",
                        )
                    else:
                        try:
                            p_bytes = admin_proof_photo.getvalue() if admin_proof_photo is not None else None
                            p_name = admin_proof_photo.name if admin_proof_photo is not None else None
                            p_mime = admin_proof_photo.type if admin_proof_photo is not None else None
                            mark_delivered(
                                int(selected_listing["id"]),
                                assigned_driver=chosen_driver,
                                handover_pin=admin_pin_in,
                                require_pin=True,
                                delivery_photo_bytes=p_bytes,
                                delivery_photo_name=p_name,
                                delivery_photo_mime=p_mime,
                                db_path=DEFAULT_DB_PATH,
                            )
                            photo_note = " with verified doorstep photo proof" if p_bytes else ""
                            st.session_state["last_feedback"] = (
                                "success",
                                f"Handover PIN verified! Delivery confirmed ({chosen_driver}){photo_note} and permanently recorded in Donations Log.",
                            )
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger", title="Handover Verification Error")

            elif selected_listing["status"] == "open":
                open_key = str(selected_listing["id"])
                with _admin_action_panel("Donor Rescind Open Batch (No NGO Penalty)"):
                    open_rescind_choice = st.selectbox(
                        "Reason for withdrawing donation",
                        options=list(DONOR_RESCIND_REASONS),
                        key=f"donor_rescind_open_{open_key}",
                    )
                    open_custom = ""
                    if open_rescind_choice.startswith("Other"):
                        open_custom = st.text_input(
                            "Specify reason",
                            key=f"donor_rescind_open_custom_{open_key}",
                            placeholder="Why is this donation being withdrawn?",
                        )
                    resolved_open_reason = (
                        open_custom.strip()
                        if open_rescind_choice.startswith("Other")
                        else open_rescind_choice
                    )
                    if st.button("Rescind Open Donation", key=f"btn_donor_rescind_open_{open_key}", use_container_width=True):
                        if not resolved_open_reason:
                            render_callout("Please provide a reason before rescinding.", kind="warn")
                        else:
                            rescind_res = rescind_listing_by_donor(
                                listing_id=int(selected_listing["id"]),
                                reason=resolved_open_reason,
                                db_path=DEFAULT_DB_PATH,
                            )
                            notified = ", ".join(rescind_res["notified_ngos"]) or "pending queue"
                            st.session_state["last_feedback"] = (
                                "info",
                                f"Donor rescinded Listing #{selected_listing['id']} ({resolved_open_reason}). "
                                f"Closed pending alerts for **{notified}** with zero NGO penalty.",
                            )
                            st.rerun()


# =============================================================================
# ADMIN PORTAL — VIEW 5: DONATIONS LOG & LIVE VOLUNTEER FLEET
# =============================================================================
elif current_section == "Donations Log":
    render_page_header(
        section="Donations Log",
        title="Delivery Audit Log & Live Mysuru Volunteer Fleet",
        subtitle="Auditable donor delivery history with FSSAI safety confirmations and real-time volunteer driver capacity & availability tracking.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    sub_view = st.radio(
        "Section",
        options=["Delivery & Safety Log", "Live Volunteer Transport Pool", "Impact Leaderboards"],
        horizontal=True,
        label_visibility="collapsed",
        key="admin_donations_subview",
    )

    if sub_view == "Delivery & Safety Log":
        audit_rows = get_donations_audit_log(db_path=DEFAULT_DB_PATH)
        f_col1, f_col2 = st.columns([2, 1])
        search_q = f_col1.text_input(
            "Search by donor, dish, allergens, NGO, or driver",
            placeholder="Filter delivery records...",
            key="admin_log_search",
        ).strip().lower()
        status_filter = f_col2.selectbox(
            "Status Filter",
            options=["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"],
            key="admin_log_status",
        )

        filtered_records = []
        filtered_raw = []
        for row in audit_rows:
            display_status = (
                "Broadcast"
                if (row["status"] == "open" and row.get("broadcast_mode"))
                else row["status"].title()
            )
            if status_filter != "All" and display_status != status_filter:
                continue

            haystack = " ".join(
                str(row.get(k) or "")
                for k in (
                    "donor_name",
                    "food_item",
                    "allergens",
                    "allergen_notes",
                    "claimed_by_ngo",
                    "assigned_driver",
                    "location",
                    "cancel_reason",
                    "split_label",
                )
            ).lower()
            if search_q and search_q not in haystack:
                continue

            filtered_raw.append(row)
            notes_parts = []
            if row.get("urgency_broadcast"):
                notes_parts.append("Urgency Auto-Broadcast (<60m)")
            if row.get("reassignment_count"):
                notes_parts.append(f"{row['reassignment_count']} NGO cancel/no-show reassignment(s)")
            if row.get("cancel_reason"):
                notes_parts.append(str(row["cancel_reason"]))

            filtered_records.append(
                {
                    "ID": f"#{row['id']}" + (f" ({row['split_label']})" if row.get("split_label") else ""),
                    "Date": row["cooked_at"][:16].replace("T", " "),
                    "Donor Kitchen": row["donor_name"],
                    "Food Item": row["food_item"],
                    "Category": "Non-Perishable" if str(row.get("perishability_type") or "") == "non_perishable" else "Perishable",
                    "Meals": row["quantity"],
                    "Diet": "Veg" if row["is_veg"] else "Non-Veg",
                    "Allergens": format_allergen_display(row.get("allergens"), row.get("allergen_notes"), empty_label="None"),
                    "Storage & Temp": _format_storage_temp_label(row.get("storage_mode"), row.get("temperature_c")),
                    "FSSAI": "Confirmed" if row.get("fssai_confirmed") else "Refused",
                    "Claiming NGO": row.get("claimed_by_ngo") or "Unclaimed",
                    "Transport": row.get("assigned_driver") or "Pending",
                    "Proof": "Photo + PIN" if row.get("delivery_photo_name") else ("PIN Verified" if row["status"] == "delivered" else "—"),
                    "Outcome": display_status,
                    "Notes": "; ".join(notes_parts) if notes_parts else "—",
                }
            )

        if not filtered_records:
            render_callout("No donation records match the current search or status filter.", kind="info")
        else:
            hd_l, hd_r = st.columns([2, 1])
            hd_l.caption(f"Showing {len(filtered_records)} audited batch record(s). Exports sanitize spreadsheet formulas automatically.")
            with hd_r:
                with _admin_action_panel("Exports & FSSAI Receipt"):
                    st.download_button(
                        "Download CSR & FSSAI Audit CSV",
                        data=build_audit_csv(filtered_raw),
                        file_name="surpluslink_mysuru_csr_fssai_audit.csv",
                        mime="text/csv",
                        use_container_width=True,
                        key="admin_download_audit_csv",
                    )
                    cert_rows = [r for r in filtered_raw if r["status"] in ("delivered", "claimed")]
                    if cert_rows:
                        cert_ids = [int(r["id"]) for r in cert_rows]
                        cert_lookup = {int(r["id"]): r for r in cert_rows}
                        chosen_cert_id = st.selectbox(
                            "Select Batch for FSSAI Certificate",
                            options=cert_ids,
                            format_func=lambda cid: f"Batch #{cid} · {cert_lookup[cid]['donor_name']} ({cert_lookup[cid]['quantity']} meals)",
                            key="admin_cert_batch_select",
                        )
                        st.download_button(
                            "Download FSSAI Receipt (HTML)",
                            data=build_fssai_handover_certificate_html(chosen_cert_id, db_path=DEFAULT_DB_PATH),
                            file_name=f"fssai_handover_batch_{chosen_cert_id}.html",
                            mime="text/html",
                            use_container_width=True,
                            key=f"admin_download_cert_{chosen_cert_id}",
                        )
            render_styled_table(filtered_records)

    elif sub_view == "Live Volunteer Transport Pool":
        st.caption(
            "Mysuru volunteer drivers with live Busy/Available tracking and strict meal-capacity enforcement. "
            "Drivers can sign into the Volunteer Driver Portal or apply via Self-Service Signup."
        )
        fleet = get_volunteer_driver_statuses(db_path=DEFAULT_DB_PATH)
        vol_df = pd.DataFrame(
            [
                {
                    "Volunteer Driver": v["name"],
                    "Login Handle": f"@{v['username']}",
                    "Vehicle Type": v["vehicle"],
                    "Max Capacity (Meals)": v["capacity_meals"],
                    "Coverage Corridor": v["area"],
                    "Live Status": v["status_label"],
                }
                for v in fleet
            ]
        )
        render_styled_table(vol_df)

    else:  # Impact Leaderboards
        leaderboards = get_impact_leaderboards(db_path=DEFAULT_DB_PATH)
        st.markdown('<div class="sl-section-title">Top Mysuru Donor Kitchens</div>', unsafe_allow_html=True)
        if leaderboards["top_donors"]:
            render_styled_table(leaderboards["top_donors"])
        else:
            render_callout("No completed donor deliveries recorded yet.", kind="info")

        st.markdown('<div class="sl-section-title">Top Mysuru Volunteer Drivers</div>', unsafe_allow_html=True)
        if leaderboards["top_drivers"]:
            render_styled_table(leaderboards["top_drivers"])
        else:
            render_callout("No volunteer drivers available.", kind="info")


# =============================================================================
# ADMIN PORTAL — VIEW 6: ANALYTICS & PROOF (EXPLAIN & PROVE)
# =============================================================================
elif current_section == "Analytics & Proof":
    render_page_header(
        section="Analytics & Proof",
        title="Impact Evidence, Forecast Back-Test & 400-Donation Simulation",
        subtitle="Quantifying 30-day rescue impact, scikit-learn classifier accuracy, zero-bias weekday forecasting, and multi-seed simulation gains over proximity-only rules.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    tab_impact, tab_forecast, tab_sim = st.tabs(
        ["Impact & ML Classifier", "Weekday Forecast & Back-Test", "400-Batch Simulation"]
    )

    with tab_impact:
        st.markdown('<div class="sl-section-title">Meals Delivered in the Last 30 Days</div>', unsafe_allow_html=True)
        meals_30_df = pd.DataFrame(get_last_30_days_meals(days=30, db_path=DEFAULT_DB_PATH))
        meals_30_df["Day"] = meals_30_df["date"].str.slice(5)
        chart_30 = build_altair_bar_chart(
            df=meals_30_df,
            x_col="Day",
            y_col="meals_delivered",
            x_title="Date (MM-DD)",
            y_title="Meals Delivered",
            mode=current_mode,
            height=250,
        )
        st.altair_chart(chart_30, use_container_width=True, theme=None)
        st.caption("Impact estimates use 0.4 kg of food per meal and 2.5 kg CO2e avoided per kg rescued (FAO 2013).")

        st.markdown("---")
        st.markdown('<div class="sl-section-title">NGO Acceptance Classifier (scikit-learn)</div>', unsafe_allow_html=True)
        model_info = train_acceptance_model(db_path=DEFAULT_DB_PATH)
        render_kpi_grid(
            [
                {"label": "Model", "value": "Logistic Regression", "sub": "OneHot + StandardScaler"},
                {
                    "label": "Test Accuracy",
                    "value": f"{model_info['test_accuracy'] * 100:.1f}%" if model_info["test_accuracy"] is not None else "N/A",
                    "sub": "Stratified 75 / 25 holdout",
                    "tone": "positive",
                },
                {
                    "label": "Train / Test Split",
                    "value": f"{model_info['train_size']} / {model_info['test_size']}",
                    "sub": "Historical offers",
                },
                {
                    "label": "Decided Offers",
                    "value": f"{model_info['total_offers']}",
                    "sub": "Updates live on replies",
                },
            ]
        )

    with tab_forecast:
        forecast_data = forecast_tomorrow_and_backtest(db_path=DEFAULT_DB_PATH)
        st.markdown(
            f'<div class="sl-section-title">Tomorrow\'s Surplus Forecast ({forecast_data["tomorrow_weekday"]})</div>',
            unsafe_allow_html=True,
        )
        mae_diff = forecast_data["backtest_mae"] - forecast_data["simple_avg_mae"]
        render_kpi_grid(
            [
                {
                    "label": "Same-Weekday Forecast",
                    "value": f"{forecast_data['tomorrow_forecast_meals']:.1f} meals",
                    "sub": f"Expected for {forecast_data['tomorrow_weekday']}",
                },
                {
                    "label": "Zero-Surplus Days Counted",
                    "value": f"{forecast_data['tomorrow_zero_days']} / {forecast_data['tomorrow_total_days']}",
                    "sub": "Prevents upward forecast bias",
                },
                {
                    "label": "Weekday Forecaster MAE",
                    "value": f"{forecast_data['backtest_mae']:.1f} meals",
                    "sub": f"{mae_diff:+.1f} vs. Simple Avg ({forecast_data['simple_avg_mae']:.1f})",
                    "tone": "positive" if mae_diff <= 0 else "warn",
                },
                {
                    "label": "Beats Simple Average",
                    "value": "Yes" if forecast_data["beats_simple_average"] else "Close",
                    "sub": "14-day rolling back-test",
                    "tone": "positive" if forecast_data["beats_simple_average"] else "",
                },
            ]
        )

        fc_col, bt_col = st.columns(2)
        with fc_col:
            st.caption("Same-Weekday Averages (including zero-surplus days)")
            wk_df = forecast_data["weekday_table"]
            chart_wk = build_altair_bar_chart(
                df=wk_df,
                x_col="weekday",
                y_col="avg_meals",
                x_title="Weekday",
                y_title="Average Meals",
                mode=current_mode,
                height=260,
                x_sort=list(WEEKDAYS),
            )
            st.altair_chart(chart_wk, use_container_width=True, theme=None)
        with bt_col:
            st.caption("Back-Test: Same-Weekday Forecaster vs. Simple Overall Average")
            render_styled_table(forecast_data["backtest_table"])

    with tab_sim:
        st.markdown(
            '<div class="sl-section-title">400-Donation Multi-Seed Simulation (ML + 15m Escalation + Broadcast)</div>',
            unsafe_allow_html=True,
        )
        if st.button("Run 400-Donation Simulation", type="primary"):
            with st.spinner("Running 400-donation simulation across 5 random seeds..."):
                st.session_state["sim_results"] = run_400_listing_simulation(
                    n_listings=400,
                    max_distance_km=current_radius,
                    db_path=DEFAULT_DB_PATH,
                )

        sim = st.session_state["sim_results"]
        if sim is not None:
            wait_delta = sim["smart_avg_wait_min"] - sim["baseline_avg_wait_min"]
            render_kpi_grid(
                [
                    {
                        "label": "Smart Matching Avg Wait",
                        "value": f"{sim['smart_avg_wait_min']} min",
                        "sub": f"{wait_delta:+.1f} min vs. Proximity-Only ({sim['baseline_avg_wait_min']} min)",
                        "tone": "positive",
                    },
                    {
                        "label": "SurplusLink Rescue Rate",
                        "value": f"{sim['smart_rescue_pct']}%",
                        "sub": f"+{sim['rescue_gain_pct']}% vs. Proximity-Only ({sim['baseline_rescue_pct']}%)",
                        "tone": "positive",
                    },
                    {
                        "label": "Extra Meals Rescued / 400",
                        "value": f"+{sim['extra_meals_per_400']:,}",
                        "sub": "Averaged across 5 seeds",
                        "tone": "positive",
                    },
                ]
            )

            chart_col, table_col = st.columns(2)
            with chart_col:
                comp_df = sim["comparison_table"]
                chart_sim = build_altair_bar_chart(
                    df=comp_df,
                    x_col="Strategy",
                    y_col="Avg Time to Claim (min)",
                    x_title="Dispatch Strategy",
                    y_title="Avg Time to Claim (min)",
                    mode=current_mode,
                    height=240,
                    use_secondary=True,
                )
                st.altair_chart(chart_sim, use_container_width=True, theme=None)
            with table_col:
                render_styled_table(sim["comparison_table"])
        else:
            render_callout(
                "Run the 400-donation multi-seed simulation above to benchmark SurplusLink's ML ranking, 15-minute auto-escalation, and Broadcast-to-All pool against proximity-only dispatch.",
                kind="info",
            )

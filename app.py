"""SurplusLink — Byte Crew (Team 26NGB20260) Intelligent Surplus Food Redistribution App (Mysuru).

4-role authenticated Streamlit platform (Admin, Donor, NGO, Volunteer Driver) with scrypt-hashed
credentials + 1-click demo autofill, full-CRUD Admin Approved NGOs management, interactive
OpenStreetMap Mysuru visual coverage, dynamic Donor <-> NGO Haversine distances, Veg-Only NGO
dietary filtering, 4-digit Pickup Handover PIN verification, volunteer vehicle capacity & busy
tracking, zero-flicker bound sidebar widgets, and live ML + 400-donation proof.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import html
import importlib
import inspect

import pandas as pd
import streamlit as st

import db as _db_mod
import ml_engine as _ml_mod
import osm_map as _osm_mod
import portal_views as _portal_mod
import seed as _seed_mod
import ui_theme as _ui_theme_mod

# Guard against Streamlit Community Cloud keeping stale helper modules in sys.modules on hot-reload
if not hasattr(_db_mod, "authenticate_user") or not hasattr(_db_mod, "get_driver_portal_data"):
    _db_mod = importlib.reload(_db_mod)
if "is_veg" not in inspect.signature(_ml_mod.rank_ngos_with_ml).parameters:
    _ml_mod = importlib.reload(_ml_mod)
if not hasattr(_osm_mod, "render_mysuru_osm_map"):
    _osm_mod = importlib.reload(_osm_mod)
if not hasattr(_portal_mod, "render_driver_portal") or not hasattr(_portal_mod, "render_admin_ngo_management"):
    _portal_mod = importlib.reload(_portal_mod)
if not hasattr(_seed_mod, "DEMO_PASSCODES"):
    _seed_mod = importlib.reload(_seed_mod)
if "breadcrumb_prefix" not in inspect.signature(_ui_theme_mod.render_page_header).parameters:
    _ui_theme_mod = importlib.reload(_ui_theme_mod)

from db import (
    DEFAULT_DB_PATH,
    MYSURU_ZONES,
    PICKUP_WINDOW_MINUTES,
    WEEKDAYS,
    authenticate_user,
    compute_mysuru_distance_km,
    create_listing,
    create_priority_offer,
    enforce_pickup_deadlines,
    ensure_schema_current,
    escalate_offer,
    expire_stale_listings,
    get_connection,
    get_demo_accounts,
    get_donations_audit_log,
    get_impact_summary,
    get_last_30_days_meals,
    get_listings,
    get_map_overlay_data,
    get_ngo_portal_data,
    get_ngos,
    get_recent_notifications,
    get_volunteer_driver_statuses,
    handle_claimed_pickup_failure,
    mark_delivered,
    rescind_listing_by_donor,
    resolve_mysuru_coords,
    respond_to_offer,
)
from intake_ai import parse_surplus_intake
from ml_engine import rank_ngos_with_ml, train_acceptance_model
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
    ("driver", "Volunteer Driver"),
)


def _init_session_state() -> None:
    defaults = {
        "auth_user": None,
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
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def _apply_pending_nav_update() -> None:
    """Apply queued navigation updates BEFORE sidebar radio widgets instantiate (prevents flicker & exceptions)."""
    pending = st.session_state.get("pending_nav_update")
    if pending:
        key_name, target_val = pending
        st.session_state[key_name] = target_val
        st.session_state["pending_nav_update"] = None


def _queue_nav(state_key: str, target_section: str) -> None:
    st.session_state["pending_nav_update"] = (state_key, target_section)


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
    st.session_state["auth_user"] = None
    st.session_state["login_username"] = ""
    st.session_state["login_passcode"] = ""
    st.session_state["login_feedback"] = ("info", "Signed out cleanly. Choose any role below to sign in again.")
    st.session_state["last_feedback"] = None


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


def _post_and_match_now(
    donor_name: str,
    location: str,
    food_item: str,
    quantity: int,
    is_veg: bool,
    safe_hours: float,
    hours_since_cooked: float = 0.0,
    fssai_confirmed: bool = True,
) -> tuple[bool, str, int | None]:
    """Post cooked surplus, enforce safety/FSSAI, filter Veg-Only & dynamic km, and dispatch Priority Offer #1."""
    now = datetime.now()
    cooked_at = now - timedelta(hours=float(hours_since_cooked))
    radius_km = float(st.session_state["max_radius_km"])

    res = create_listing(
        donor_name=donor_name,
        location=location,
        food_item=food_item,
        quantity=quantity,
        is_veg=is_veg,
        cooked_at=cooked_at,
        safe_hours=safe_hours,
        fssai_confirmed=fssai_confirmed,
        now=now,
        db_path=DEFAULT_DB_PATH,
    )
    if not res["accepted"]:
        return False, res["reason"], None

    ml_out = rank_ngos_with_ml(
        quantity=int(quantity),
        weekday=res["weekday"],
        hour_of_day=cooked_at.hour,
        max_distance_km=radius_km,
        is_veg=is_veg,
        donor_lat=res["latitude"],
        donor_lng=res["longitude"],
        db_path=DEFAULT_DB_PATH,
    )
    ranking = ml_out["ranked_ngos"]
    if not ranking:
        diet_note = " accepting Non-Veg batches" if not is_veg else ""
        return (
            True,
            f"Listing #{res['listing_id']} posted, but no verified NGO{diet_note} within {radius_km:.0f} km has capacity for {quantity} meals.",
            int(res["listing_id"]),
        )

    top_ngo = ranking[0]
    offer = create_priority_offer(
        listing_id=res["listing_id"],
        ngo_id=int(top_ngo["ngo_id"]),
        created_at=now,
        max_distance_km=radius_km,
        db_path=DEFAULT_DB_PATH,
    )
    st.session_state["selected_listing_id"] = int(res["listing_id"])
    veg_skip_note = ""
    if not is_veg and ml_out.get("excluded_veg_only"):
        veg_skip_note = f" (Veg-Only NGOs skipped: {', '.join(ml_out['excluded_veg_only'])}.)"

    return (
        True,
        f"Listing #{res['listing_id']} posted. Priority Offer #1 dispatched to **{offer['ngo_name']}** "
        f"(~{top_ngo['distance_km']:.1f} km road distance).{veg_skip_note}",
        int(res["listing_id"]),
    )


_init_session_state()
_apply_pending_nav_update()

# Automatic background enforcement: catch any claimed batch past its 30-min pickup limit
auto_reassigned = enforce_pickup_deadlines(
    max_distance_km=float(st.session_state["max_radius_km"]),
    db_path=DEFAULT_DB_PATH,
)
if auto_reassigned and not st.session_state.get("last_feedback"):
    first_evt = auto_reassigned[0]
    st.session_state["last_feedback"] = _format_reassignment_feedback(
        first_evt, "missed the 30-min pickup deadline"
    )

current_mode = st.session_state["theme_label"].lower()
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

    render_page_header(
        section="Sign In",
        title="SurplusLink Mysuru — Role Portal Login",
        subtitle="Authenticate into your role workspace (Admin, Donor Kitchen, Verified/Pending NGO, or Volunteer Driver) or use 1-click Demo Autofill for live walkthroughs.",
        context_text="Mysuru District · OpenStreetMap · ML Dispatch",
    )

    if st.session_state.get("login_feedback"):
        l_kind, l_msg = st.session_state["login_feedback"]
        render_callout(l_msg, kind=l_kind)

    left_col, right_col = st.columns([1.15, 1], gap="large")

    with left_col:
        st.markdown('<div class="sl-section-title">1. Select Role & Sign In</div>', unsafe_allow_html=True)
        role_keys = [r[0] for r in LOGIN_ROLE_OPTIONS]
        role_display = dict(LOGIN_ROLE_OPTIONS)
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
                placeholder="Enter username or click a demo account on the right",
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
            user = authenticate_user(
                username=username_in,
                passcode=passcode_in,
                expected_role=selected_role,
                db_path=DEFAULT_DB_PATH,
            )
            if user is None:
                st.session_state["login_feedback"] = (
                    "danger",
                    f"Invalid username or passcode for role **{role_display[selected_role]}**. "
                    "Use a 1-click Demo Autofill button on the right to populate valid Mysuru demo credentials.",
                )
                st.rerun()
            else:
                st.session_state["auth_user"] = user
                st.session_state["login_feedback"] = None
                st.session_state["last_feedback"] = (
                    "success",
                    f"Signed in as **{user['display_name']}** ({ROLE_LABELS[user['role']]}).",
                )
                st.rerun()

    with right_col:
        st.markdown('<div class="sl-section-title">2. Quick Demo Sign-In (1-Click Autofill)</div>', unsafe_allow_html=True)
        demo_accounts = get_demo_accounts(role=selected_role, db_path=DEFAULT_DB_PATH)
        st.caption(
            f"Click any Mysuru {role_display[selected_role]} account below to autofill its username & demo passcode, then click Sign In."
        )

        for acc in demo_accounts[:6]:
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
            st.button(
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
            {"label": "Avg Claim Time", "value": f"{impact['avg_time_to_claim_min']:.1f} min", "sub": "ML + 15m escalation + broadcast"},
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
        st.radio(
            "Admin Workspace",
            options=list(ADMIN_NAV_SECTIONS),
            key="nav_section",
            label_visibility="collapsed",
        )
        if pending_ngo_count > 0:
            st.caption(f"Admin queue: {pending_ngo_count} NGO(s) awaiting approval in NGO Management.")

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

    if user_role == "admin":
        st.markdown("---")
        if st.button("Reset Demo Data", use_container_width=True, key="admin_reset_demo"):
            seed_database(DEFAULT_DB_PATH, reset=True)
            st.session_state["sim_results"] = None
            st.session_state["ai_status_msg"] = ""
            st.session_state["selected_listing_id"] = None
            st.session_state["last_feedback"] = (
                "success",
                "Mysuru demo dataset restored with fresh historical records, 4-role accounts, and pending NGO queue.",
            )
            st.rerun()


current_section = st.session_state["nav_section"]
current_mode = st.session_state["theme_label"].lower()
current_radius = float(st.session_state["max_radius_km"])
zone_cfg = MYSURU_ZONES[st.session_state["mysuru_zone"]]
zone_center_lat = float(zone_cfg["center_lat"])
zone_center_lng = float(zone_cfg["center_lng"])
header_ctx = f"{st.session_state['mysuru_zone']} · Radius <= {current_radius:.1f} km"


# =============================================================================
# ROLE ROUTING: DONOR, NGO, VOLUNTEER DRIVER
# =============================================================================
if user_role == "donor":
    active_donor = str(auth_user["entity_ref"] or auth_user["display_name"])
    render_donor_portal(
        donor_name=active_donor,
        donor_location=donor_location_map.get(active_donor, zone_cfg["default_area"]),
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
            {"label": "Meals Delivered", "value": f"{impact['meals_delivered']:,}", "sub": "Claimed & confirmed"},
            {"label": "Food Rescued", "value": f"{impact['food_rescued_kg']:,.1f} kg", "sub": "0.4 kg per meal"},
            {"label": "CO2e Avoided", "value": f"{impact['co2e_avoided_kg']:,.1f} kg", "sub": "2.5 kg CO2e per kg (FAO)"},
            {
                "label": "Avg Time to Claim",
                "value": f"{impact['avg_time_to_claim_min']:.1f} min",
                "sub": "Includes escalation waits",
                "tone": "positive" if impact["avg_time_to_claim_min"] <= 15.0 else "warn",
            },
            {
                "label": "Collected Before Expiry",
                "value": f"{impact['rescued_before_expiry_pct']:.1f}%",
                "sub": "Of resolved batches",
                "tone": "positive" if impact["rescued_before_expiry_pct"] >= 85.0 else "warn",
            },
            {"label": "Confirmed Deliveries", "value": f"{impact['deliveries']:,}", "sub": "Audited transfers"},
        ]
    )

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
        height_px=440,
        focus_label=st.session_state["mysuru_zone"],
    )

    st.markdown('<div class="sl-section-title">Closed-Loop Intelligent Architecture</div>', unsafe_allow_html=True)
    render_loop_strip()

    action_col1, action_col2, action_col3, action_col4 = st.columns(4)
    action_col1.button(
        "Manage Approved NGOs",
        type="primary",
        use_container_width=True,
        on_click=_queue_nav,
        args=("nav_section", "NGO Management"),
    )
    action_col2.button(
        "Post Surplus Batch",
        use_container_width=True,
        on_click=_queue_nav,
        args=("nav_section", "Post Surplus"),
    )
    action_col3.button(
        "Open Match & Escalate",
        use_container_width=True,
        on_click=_queue_nav,
        args=("nav_section", "Match & Escalate"),
    )
    action_col4.button(
        "Analytics & 400-Batch Proof",
        use_container_width=True,
        on_click=_queue_nav,
        args=("nav_section", "Analytics & Proof"),
    )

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
                    "Stage": stage,
                    "Pickup Limit": pickup_col,
                    "Safe Window": rem_label,
                    "FSSAI Check": "Confirmed" if item.get("fssai_confirmed") else "Missing",
                }
            )
        st.dataframe(pd.DataFrame(queue_rows), use_container_width=True, hide_index=True)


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
        title="Perceive & Post Surplus Food",
        subtitle="Use one-tap Mysuru kitchen templates or multimodal Google Gemini intake. Non-Veg batches automatically exclude Veg-Only Mysuru NGOs.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    st.markdown('<div class="sl-section-title">One-Tap Repeat Donations (Mysuru)</div>', unsafe_allow_html=True)
    r1, r2, r3 = st.columns(3)
    quick_result: tuple[bool, str] | None = None
    if r1.button("Gokulam Grand · 60 Veg Pulao", use_container_width=True):
        ok, msg, _ = _post_and_match_now(
            "Gokulam Grand Banquet", "Gokulam 3rd Stage, Mysuru", "Vegetable Pulao & Kurma", 60, True, 4.0
        )
        quick_result = (ok, msg)
    if r2.button("Vijayanagar Courtyard · 55 Bisi Bele", use_container_width=True):
        ok, msg, _ = _post_and_match_now(
            "Vijayanagar Courtyard Kitchen", "Vijayanagar 2nd Stage, Mysuru", "Bisi Bele Bath", 55, True, 4.0
        )
        quick_result = (ok, msg)
    if r3.button("Royal Pavilion · 70 Chicken Biryani (Non-Veg)", use_container_width=True):
        ok, msg, _ = _post_and_match_now(
            "Royal Pavilion Event Caterers", "Sayyaji Rao Road, Mysuru", "Chicken Biryani", 70, False, 3.5
        )
        quick_result = (ok, msg)

    if quick_result is not None:
        render_callout(quick_result[1], kind="success" if quick_result[0] else "danger")

    st.markdown("---")
    st.markdown('<div class="sl-section-title">Multimodal AI Intake (Sentence or Food Photo)</div>', unsafe_allow_html=True)

    s1, s2, s3 = st.columns(3)
    if s1.button("Load Sample: 30 Boxes Veg Biryani", use_container_width=True):
        st.session_state["intake_sentence"] = "30 boxes of veg biryani ready now"
    if s2.button("Load Sample: 80 Chicken Biryani", use_container_width=True):
        st.session_state["intake_sentence"] = (
            "80 portions of chicken biryani from Royal Pavilion Event Caterers, Sayyaji Rao Road, safe for 3.5 hours."
        )
    if s3.button("Test Safety Gate: Expired Batch", use_container_width=True):
        now = datetime.now()
        expired_res = create_listing(
            donor_name="Vinoba Road Residency Banquet",
            location="Vinoba Road, Mysuru",
            food_item="Curd Rice (Cooked 6h ago)",
            quantity=35,
            is_veg=True,
            cooked_at=now - timedelta(hours=6),
            safe_hours=4.0,
            fssai_confirmed=True,
            now=now,
            db_path=DEFAULT_DB_PATH,
        )
        render_callout(expired_res["reason"], kind="danger", title="Safety Gate Triggered")

    intake_col, photo_col = st.columns([2, 1])
    with intake_col:
        donor_note = st.text_area(
            "Describe the surplus batch in plain English",
            key="intake_sentence",
            placeholder="Example: 30 boxes of veg biryani ready now",
            height=96,
        )
    with photo_col:
        uploaded_photo = st.file_uploader(
            "Optional food photo",
            type=["jpg", "jpeg", "png", "webp"],
        )

    if st.button("Auto-fill with Gemini AI", type="secondary"):
        img_bytes = uploaded_photo.getvalue() if uploaded_photo is not None else None
        img_mime = uploaded_photo.type if uploaded_photo is not None else "image/jpeg"
        with st.spinner("Extracting details with Google Gemini (8s timeout)..."):
            parsed = parse_surplus_intake(
                text=donor_note,
                image_bytes=img_bytes,
                image_mime=img_mime or "image/jpeg",
            )
        if parsed["ok"]:
            st.session_state["ai_food_name"] = parsed["food_name"]
            st.session_state["ai_is_veg"] = parsed["is_veg"]
            st.session_state["ai_quantity"] = parsed["quantity"]
            st.session_state["ai_safe_hours"] = parsed["safe_hours"]
            st.session_state["ai_status_kind"] = "success" if parsed["source"] == "gemini_direct" else "info"
            st.session_state["ai_status_msg"] = parsed["message"]
        else:
            st.session_state["ai_status_kind"] = "warn"
            st.session_state["ai_status_msg"] = parsed["message"]

    if st.session_state["ai_status_msg"]:
        render_callout(st.session_state["ai_status_msg"], kind=st.session_state["ai_status_kind"])

    st.markdown('<div class="sl-section-title">Human Confirmation & FSSAI Safety Attestation</div>', unsafe_allow_html=True)
    default_area = zone_cfg["default_area"]

    with st.form("confirm_surplus_form"):
        c1, c2 = st.columns(2)
        donor_options = [d[0] for d in SAMPLE_DONORS] + ["Other Mysuru Commercial Kitchen"]
        donor_choice = c1.selectbox("Donor Kitchen", donor_options)
        donor_location = c2.text_input("Pickup Area (Mysuru)", value=default_area)

        c3, c4, c5 = st.columns([2, 1, 1])
        food_item = c3.text_input("Food Item", value=st.session_state["ai_food_name"])
        quantity = c4.number_input(
            "Meals / Portions",
            min_value=1,
            max_value=500,
            value=int(st.session_state["ai_quantity"]),
        )
        diet_label = c5.radio(
            "Food Type",
            options=["Veg", "Non-Veg"],
            index=0 if st.session_state["ai_is_veg"] else 1,
            horizontal=True,
        )

        c6, c7 = st.columns(2)
        hours_since_cooked = c6.number_input(
            "Hours Since Cooked (0 = just prepared)",
            min_value=0.0,
            max_value=12.0,
            value=0.0,
            step=0.5,
        )
        safe_hours = c7.number_input(
            "Total Safe Window (hours from cooked time)",
            min_value=0.5,
            max_value=12.0,
            value=float(st.session_state["ai_safe_hours"]),
            step=0.5,
        )

        st.markdown("**FSSAI Safe-Handling Attestation (Required)**")
        f_chk1 = st.checkbox(
            "Food was prepared today, held at safe temperature, and stored in clean covered containers.",
            value=True,
        )
        f_chk2 = st.checkbox(
            "As the human donor, I have verified freshness and accept safety confirmation responsibility (AI never certifies safety).",
            value=True,
        )

        submitted = st.form_submit_button("Confirm Safety & Dispatch Offer", type="primary")
        if submitted:
            ok, msg, _ = _post_and_match_now(
                donor_name=donor_choice,
                location=donor_location.strip() or default_area,
                food_item=food_item.strip() or "Cooked Surplus Meal",
                quantity=int(quantity),
                is_veg=(diet_label == "Veg"),
                safe_hours=float(safe_hours),
                hours_since_cooked=float(hours_since_cooked),
                fssai_confirmed=(f_chk1 and f_chk2),
            )
            render_callout(msg, kind="success" if ok else "danger")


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
            label = f"#{item['id']} — {item['food_item']} ({item['quantity']} {diet_tag} · {item['donor_name']} · {stage_tag})"
            option_labels.append(label)
            option_map[label] = item
            if st.session_state.get("selected_listing_id") == item["id"]:
                default_idx = idx

        selected_label = st.selectbox("Active Listing", option_labels, index=default_idx)
        selected_listing = option_map[selected_label]
        st.session_state["selected_listing_id"] = int(selected_listing["id"])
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
                           n.latitude AS ngo_lat, n.longitude AS ngo_lng, n.location AS ngo_location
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

        render_kpi_grid(
            [
                {"label": "Batch Quantity", "value": f"{selected_listing['quantity']} meals", "sub": "Vegetarian" if preview_is_veg else "Non-Vegetarian (Veg-Only excluded)"},
                {"label": "Dispatch Stage", "value": stage_display, "sub": f"{selected_listing['donor_name']} ({selected_listing['location']})"},
                {
                    "label": "Safe-Until Countdown",
                    "value": safe_label,
                    "sub": "Urgent dispatch required" if mins_left <= 60 else "Within safe window",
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
                f"Urgent safety warning: only {mins_left} minutes remain before safe-until expiry.",
                kind="warn",
            )

    cooked_dt = (
        datetime.fromisoformat(selected_listing["cooked_at"])
        if selected_listing
        else datetime.now()
    )
    ml_result = rank_ngos_with_ml(
        quantity=preview_qty,
        weekday=selected_listing["weekday"] if selected_listing else None,
        hour_of_day=cooked_dt.hour,
        max_distance_km=current_radius,
        is_veg=preview_is_veg,
        donor_lat=preview_lat,
        donor_lng=preview_lng,
        db_path=DEFAULT_DB_PATH,
    )

    render_callout(ml_result["why_summary"], kind="info", title="ML Ranking Rationale")

    ranked_rows = ml_result["ranked_ngos"]
    if ranked_rows:
        display_df = pd.DataFrame(
            [
                {
                    "Rank": idx + 1,
                    "NGO Name": r["name"],
                    "Road Distance (km)": r["distance_km"],
                    "Capacity": r["capacity"],
                    "Dietary Policy": r["dietary_policy"],
                    "Transport": r["vehicle_label"],
                    "Predicted Acceptance (%)": r["predicted_acceptance_pct"],
                    "Typical Reply (min)": r["smoothed_wait_minutes"],
                    "Accepted / Decided": f"{r['accepted_count']} / {r['total_decided']}",
                    "Score": r["score"],
                }
                for idx, r in enumerate(ranked_rows)
            ]
        )
        st.dataframe(display_df, use_container_width=True, hide_index=True)

    # Interactive OpenStreetMap preview for this batch's Donor <-> NGO coverage & active routes
    if selected_listing is not None:
        overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
        listing_routes = [r for r in overlay["active_routes"] if r["listing_id"] == int(selected_listing["id"])]
        with st.expander("OpenStreetMap Coverage & Route View for Selected Batch", expanded=True):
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
                st.session_state["last_feedback"] = (
                    "success",
                    f"**{pending_priority['ngo_name']}** accepted Offer #{pending_priority['escalated_rank']}. "
                    f"Generated Handover PIN **{acc_res.get('handover_pin', '----')}** · Pickup limit **{deadline_hm}**.",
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
                    st.session_state["last_feedback"] = (
                        "success",
                        f"**{b_offer['ngo_name']}** claimed from Broadcast Pool! Handover PIN: **{acc_res.get('handover_pin', '----')}** · Pickup limit **{deadline_hm}**.",
                    )
                    st.rerun()

        elif selected_listing["status"] == "claimed":
            st.markdown('<div class="sl-section-title">Pickup Transport & 4-Digit Handover PIN Confirmation</div>', unsafe_allow_html=True)
            needs_volunteer = accepted_offer is not None and not bool(accepted_offer["has_vehicle"])
            listing_key = str(selected_listing["id"])

            if needs_volunteer:
                render_callout(
                    f"**{accepted_offer['ngo_name']}** does not operate its own pickup vehicle. Select an available, capacity-matched Mysuru volunteer driver below.",
                    kind="warn",
                )

            drv_statuses = get_volunteer_driver_statuses(
                quantity=int(selected_listing["quantity"]),
                exclude_listing_id=int(selected_listing["id"]),
                db_path=DEFAULT_DB_PATH,
            )
            volunteer_options = ["NGO Own Vehicle"] + [
                d["option_label"] for d in drv_statuses if d["eligible"]
            ]
            current_assigned = selected_listing.get("assigned_driver")
            if current_assigned and current_assigned not in volunteer_options:
                volunteer_options.insert(0, current_assigned)
            default_idx = 0 if current_assigned else (1 if (needs_volunteer and len(volunteer_options) > 1) else 0)

            tr_col, pin_col = st.columns([2, 1])
            chosen_driver = tr_col.selectbox(
                "Assigned Pickup Transport (Capacity & Availability Filtered)",
                volunteer_options,
                index=default_idx,
                key=f"driver_select_{listing_key}",
            )
            admin_pin_in = pin_col.text_input(
                "4-Digit Pickup Handover PIN",
                max_chars=4,
                placeholder="Enter batch PIN",
                key=f"admin_pin_input_{listing_key}",
            )
            if selected_listing.get("handover_pin"):
                st.caption(
                    f"Active batch Handover PIN (held by {accepted_offer['ngo_name'] if accepted_offer else 'NGO'} / driver): "
                    f"`{selected_listing['handover_pin']}`"
                )

            if st.button("Verify PIN & Confirm Delivered", type="primary"):
                try:
                    mark_delivered(
                        int(selected_listing["id"]),
                        assigned_driver=chosen_driver,
                        handover_pin=admin_pin_in,
                        require_pin=True,
                        db_path=DEFAULT_DB_PATH,
                    )
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Handover PIN verified! Delivery confirmed ({chosen_driver}) and permanently recorded in Donations Log.",
                    )
                    st.rerun()
                except ValueError as exc:
                    render_callout(str(exc), kind="danger", title="Handover PIN Mismatch")

            st.markdown("---")
            st.markdown(
                '<div class="sl-section-title">Pickup Accountability, No-Show & Rescind Controls</div>',
                unsafe_allow_html=True,
            )
            render_callout(
                f"Claimed batches have a **{PICKUP_WINDOW_MINUTES}-minute pickup limit** (capped at safe-until). "
                "If the NGO cancels or fails to arrive in time, their old Handover PIN is invalidated, their ML reliability score is penalized, and the next ranked NGO is alerted automatically.",
                kind="info",
            )

            acc_c1, acc_c2 = st.columns(2)
            with acc_c1:
                st.caption("NGO Side — Cancel After Accepting or Missed Pickup")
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
                if n_btn1.button(
                    "NGO Cancel Pickup & Reassign",
                    key=f"btn_ngo_cancel_{listing_key}",
                    use_container_width=True,
                ):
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

                if n_btn2.button(
                    "Report 30-Min No-Show (Reassign)",
                    key=f"btn_no_show_{listing_key}",
                    use_container_width=True,
                ):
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

            with acc_c2:
                st.caption("Donor Side — Rescind Donation Before Pickup (No NGO Penalty)")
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
                if st.button(
                    "Donor Rescind Offer (No NGO Penalty)",
                    key=f"btn_donor_rescind_claimed_{listing_key}",
                    use_container_width=True,
                ):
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

        if selected_listing["status"] == "open":
            open_key = str(selected_listing["id"])
            with st.expander("Donor Rescind Donation (Before NGO Claims)", expanded=False):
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
                if st.button(
                    "Rescind Open Donation (No NGO Penalty)",
                    key=f"btn_donor_rescind_open_{open_key}",
                ):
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
                            "Notes / Reason": o.get("cancel_reason") or "—",
                            "Dispatched At": o["created_at"],
                        }
                        for o in offers_for_listing
                    ]
                )
                st.dataframe(trail_df, use_container_width=True, hide_index=True)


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
        options=["Delivery & Safety Log", "Live Volunteer Transport Pool"],
        horizontal=True,
        label_visibility="collapsed",
        key="admin_donations_subview",
    )

    if sub_view == "Delivery & Safety Log":
        audit_rows = get_donations_audit_log(db_path=DEFAULT_DB_PATH)
        f_col1, f_col2 = st.columns([2, 1])
        search_q = f_col1.text_input(
            "Search by donor, dish, NGO, or driver",
            placeholder="Filter delivery records...",
            key="admin_log_search",
        ).strip().lower()
        status_filter = f_col2.selectbox(
            "Status Filter",
            options=["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"],
            key="admin_log_status",
        )

        filtered_records = []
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
                for k in ("donor_name", "food_item", "claimed_by_ngo", "assigned_driver", "location", "cancel_reason")
            ).lower()
            if search_q and search_q not in haystack:
                continue

            notes_parts = []
            if row.get("reassignment_count"):
                notes_parts.append(f"{row['reassignment_count']} NGO cancel/no-show reassignment(s)")
            if row.get("cancel_reason"):
                notes_parts.append(str(row["cancel_reason"]))

            filtered_records.append(
                {
                    "ID": f"#{row['id']}",
                    "Date": row["cooked_at"][:16].replace("T", " "),
                    "Donor Kitchen": row["donor_name"],
                    "Food Item": row["food_item"],
                    "Meals": row["quantity"],
                    "Diet": "Veg" if row["is_veg"] else "Non-Veg",
                    "FSSAI": "Confirmed" if row.get("fssai_confirmed") else "Refused",
                    "Claiming NGO": row.get("claimed_by_ngo") or "Unclaimed",
                    "Transport": row.get("assigned_driver") or "Pending",
                    "Reply (min)": f"{row['claim_reply_minutes']:.1f}" if row.get("claim_reply_minutes") is not None else "—",
                    "Outcome": display_status,
                    "Notes": "; ".join(notes_parts) if notes_parts else "—",
                }
            )

        if not filtered_records:
            render_callout("No donation records match the current search or status filter.", kind="info")
        else:
            st.caption(f"Showing {len(filtered_records)} audited batch record(s).")
            st.dataframe(pd.DataFrame(filtered_records), use_container_width=True, hide_index=True)

    else:
        st.caption(
            "Mysuru volunteer drivers with live Busy/Available tracking and strict meal-capacity enforcement. "
            "Drivers can sign into the Volunteer Driver Portal to accept matching pickups."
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
        st.dataframe(vol_df, use_container_width=True, hide_index=True)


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
    st.altair_chart(chart_30, use_container_width=True)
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

    st.markdown("---")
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
        st.altair_chart(chart_wk, use_container_width=True)
    with bt_col:
        st.caption("Back-Test: Same-Weekday Forecaster vs. Simple Overall Average")
        st.dataframe(forecast_data["backtest_table"], use_container_width=True, hide_index=True)

    st.markdown("---")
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
            st.altair_chart(chart_sim, use_container_width=True)
        with table_col:
            st.dataframe(sim["comparison_table"], use_container_width=True, hide_index=True)
    else:
        render_callout(
            "Run the 400-donation multi-seed simulation above to benchmark SurplusLink's ML ranking, 15-minute auto-escalation, and Broadcast-to-All pool against proximity-only dispatch.",
            kind="info",
        )

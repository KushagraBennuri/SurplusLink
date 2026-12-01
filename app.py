"""SurplusLink — Byte Crew (Team 26NGB20260) Intelligent Surplus Food Redistribution App (Mysuru).

5-section Streamlit workspace (Overview, Post Surplus, Match & Escalate, Donations Log, Analytics & Proof)
with dual Light/Dark themes, zero emojis, Mysuru zone presets & distance radius filtering,
two-stage auto-escalation ('next NGO, then all' broadcast), 30-min pickup deadline no-show
auto-reassignment, bidirectional rescind controls, FSSAI safety records, and live ML learning.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import importlib
import inspect

import pandas as pd
import streamlit as st

import db as _db_mod
import ui_theme as _ui_theme_mod

# Guard against Streamlit Community Cloud keeping stale helper modules in sys.modules on hot-reload
if not hasattr(_db_mod, "get_ngo_portal_data") or not hasattr(_db_mod, "get_donor_summary"):
    _db_mod = importlib.reload(_db_mod)
if "breadcrumb_prefix" not in inspect.signature(_ui_theme_mod.render_page_header).parameters:
    _ui_theme_mod = importlib.reload(_ui_theme_mod)

from db import (
    DEFAULT_DB_PATH,
    MYSURU_ZONES,
    PICKUP_WINDOW_MINUTES,
    VOLUNTEER_DRIVERS,
    WEEKDAYS,
    create_listing,
    create_priority_offer,
    enforce_pickup_deadlines,
    ensure_schema_current,
    escalate_offer,
    expire_stale_listings,
    get_connection,
    get_donations_audit_log,
    get_impact_summary,
    get_last_30_days_meals,
    get_listings,
    get_ngo_portal_data,
    get_ngos,
    get_recent_notifications,
    handle_claimed_pickup_failure,
    mark_delivered,
    rescind_listing_by_donor,
    respond_to_offer,
    set_ngo_verification_status,
)
from intake_ai import parse_surplus_intake
from ml_engine import rank_ngos_with_ml, train_acceptance_model
from portal_views import (
    DONOR_NAV_SECTIONS,
    NGO_NAV_SECTIONS,
    render_donor_portal,
    render_ngo_portal,
)
from seed import SAMPLE_DONORS, seed_database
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

NAV_SECTIONS = (
    "Overview",
    "Post Surplus",
    "Match & Escalate",
    "Donations Log",
    "Analytics & Proof",
)

DONOR_RESCIND_REASONS = (
    "Food redistributed / consumed on-site",
    "Food storage or temperature safety concern",
    "Kitchen schedule changed before pickup",
    "Other reason (specify below)",
)

NGO_CANCEL_REASONS = (
    "Pickup vehicle unavailable / breakdown",
    "Shelter distribution capacity already full",
    "Volunteer driver unable to reach kitchen in time",
    "Other reason (specify below)",
)


PORTAL_ROLES = (
    "Admin / Operations",
    "Donor Portal",
    "NGO Portal",
)


def _init_session_state() -> None:
    defaults = {
        "portal_role": "Admin / Operations",
        "nav_section": "Overview",
        "donor_nav_section": DONOR_NAV_SECTIONS[0],
        "ngo_nav_section": NGO_NAV_SECTIONS[0],
        "active_donor_name": SAMPLE_DONORS[0][0],
        "active_ngo_id": None,
        "theme_mode": "light",
        "mysuru_zone": "Mysuru — All Zones",
        "max_radius_km": 10.0,
        "ai_food_name": "Vegetable Pulao & Kurma",
        "ai_is_veg": True,
        "ai_quantity": 50,
        "ai_safe_hours": 4.0,
        "ai_status_msg": "",
        "ai_status_kind": "info",
        "sim_results": None,
        "assigned_volunteers": {},
        "selected_listing_id": None,
        "intake_sentence": "",
        "last_feedback": None,
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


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
    """Post a cooked-food listing, enforce safety & FSSAI checks, and dispatch Priority Offer #1."""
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

    ranking = rank_ngos_with_ml(
        quantity=int(quantity),
        weekday=res["weekday"],
        hour_of_day=cooked_at.hour,
        max_distance_km=radius_km,
        db_path=DEFAULT_DB_PATH,
    )["ranked_ngos"]
    if not ranking:
        return (
            True,
            f"Listing #{res['listing_id']} posted, but no verified NGO within {radius_km:.0f} km has capacity for {quantity} meals.",
            int(res["listing_id"]),
        )

    offer = create_priority_offer(
        listing_id=res["listing_id"],
        ngo_id=int(ranking[0]["ngo_id"]),
        created_at=now,
        max_distance_km=radius_km,
        db_path=DEFAULT_DB_PATH,
    )
    st.session_state["selected_listing_id"] = int(res["listing_id"])
    next_hint = (
        f"Track live in Active Dispatches, or switch Portal Role to NGO Portal ({offer['ngo_name']}) to respond."
        if st.session_state.get("portal_role") == "Donor Portal"
        else "Open Match & Escalate to manage live responses, or switch to NGO Portal to respond as the NGO."
    )
    return (
        True,
        f"Listing #{res['listing_id']} posted. Priority Offer #1 dispatched to **{offer['ngo_name']}** "
        f"(within {radius_km:.0f} km radius). {next_hint}",
        int(res["listing_id"]),
    )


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


_init_session_state()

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

inject_theme_css(st.session_state["theme_mode"])

# =============================================================================
# SIDEBAR: Portal Role Switcher, Navigation, Theme, Mysuru Zone/Radius & Feed
# =============================================================================
all_ngos_sidebar = get_ngos(verified_only=False, db_path=DEFAULT_DB_PATH)
pending_ngo_count = sum(1 for n in all_ngos_sidebar if n.get("verification_status") == "pending")
donor_location_map = {name: loc for name, loc in SAMPLE_DONORS}

# Default active NGO to Annadata Foundation Mysuru (or first verified NGO)
if st.session_state["active_ngo_id"] is None or not any(
    int(n["id"]) == int(st.session_state["active_ngo_id"]) for n in all_ngos_sidebar
):
    preferred = next(
        (n for n in all_ngos_sidebar if "Annadata" in n["name"]),
        all_ngos_sidebar[0] if all_ngos_sidebar else None,
    )
    if preferred is not None:
        st.session_state["active_ngo_id"] = int(preferred["id"])

with st.sidebar:
    st.markdown(
        '<div class="sl-brand">'
        '<div class="sl-brand-title">SurplusLink</div>'
        '<div class="sl-brand-meta">Byte Crew &middot; Team 26NGB20260</div>'
        "</div>",
        unsafe_allow_html=True,
    )

    chosen_role = st.selectbox(
        "Portal Role",
        options=list(PORTAL_ROLES),
        index=PORTAL_ROLES.index(st.session_state["portal_role"])
        if st.session_state["portal_role"] in PORTAL_ROLES
        else 0,
    )
    if chosen_role != st.session_state["portal_role"]:
        st.session_state["portal_role"] = chosen_role
        st.rerun()

    if chosen_role == "Donor Portal":
        donor_names = [d[0] for d in SAMPLE_DONORS]
        selected_donor = st.selectbox(
            "Active Mysuru Kitchen",
            options=donor_names,
            index=donor_names.index(st.session_state["active_donor_name"])
            if st.session_state["active_donor_name"] in donor_names
            else 0,
        )
        if selected_donor != st.session_state["active_donor_name"]:
            st.session_state["active_donor_name"] = selected_donor
            st.rerun()

        chosen_donor_nav = st.radio(
            "Donor Workspace",
            options=list(DONOR_NAV_SECTIONS),
            index=DONOR_NAV_SECTIONS.index(st.session_state["donor_nav_section"]),
            label_visibility="collapsed",
        )
        if chosen_donor_nav != st.session_state["donor_nav_section"]:
            st.session_state["donor_nav_section"] = chosen_donor_nav
            st.rerun()

    elif chosen_role == "NGO Portal":
        ngo_id_list = [int(n["id"]) for n in all_ngos_sidebar]
        ngo_label_map = {
            int(n["id"]): (
                f"{n['name']} ({n.get('verification_status', 'pending').title()})"
                if not n["is_verified"]
                else n["name"]
            )
            for n in all_ngos_sidebar
        }
        selected_ngo_id = st.selectbox(
            "Active Mysuru NGO",
            options=ngo_id_list,
            index=ngo_id_list.index(int(st.session_state["active_ngo_id"]))
            if st.session_state["active_ngo_id"] in ngo_id_list
            else 0,
            format_func=lambda nid: ngo_label_map.get(nid, f"NGO #{nid}"),
        )
        if int(selected_ngo_id) != int(st.session_state["active_ngo_id"]):
            st.session_state["active_ngo_id"] = int(selected_ngo_id)
            st.rerun()

        chosen_ngo_nav = st.radio(
            "NGO Workspace",
            options=list(NGO_NAV_SECTIONS),
            index=NGO_NAV_SECTIONS.index(st.session_state["ngo_nav_section"]),
            label_visibility="collapsed",
        )
        if chosen_ngo_nav != st.session_state["ngo_nav_section"]:
            st.session_state["ngo_nav_section"] = chosen_ngo_nav
            st.rerun()

        ngo_badge = get_ngo_portal_data(int(st.session_state["active_ngo_id"]), db_path=DEFAULT_DB_PATH)
        inbox_cnt = len(ngo_badge["priority_offers"]) + len(ngo_badge["broadcast_offers"])
        pk_cnt = len(ngo_badge["claimed_pickups"])
        st.caption(f"Inbox: {inbox_cnt} pending offer(s) · {pk_cnt} active pickup(s)")

    else:
        chosen_nav = st.radio(
            "Admin Workspace",
            options=list(NAV_SECTIONS),
            index=NAV_SECTIONS.index(st.session_state["nav_section"]),
            label_visibility="collapsed",
        )
        if chosen_nav != st.session_state["nav_section"]:
            st.session_state["nav_section"] = chosen_nav
            st.rerun()

        if pending_ngo_count > 0:
            st.caption(f"Admin queue: {pending_ngo_count} NGO registration(s) awaiting approval in Donations Log.")

    st.markdown("---")
    theme_label = st.radio(
        "Appearance",
        options=["Light", "Dark"],
        index=0 if st.session_state["theme_mode"] == "light" else 1,
        horizontal=True,
    )
    new_mode = theme_label.lower()
    if new_mode != st.session_state["theme_mode"]:
        st.session_state["theme_mode"] = new_mode
        st.rerun()

    zone_names = list(MYSURU_ZONES.keys())
    selected_zone = st.selectbox(
        "Mysuru Zone Preset",
        options=zone_names,
        index=zone_names.index(st.session_state["mysuru_zone"])
        if st.session_state["mysuru_zone"] in zone_names
        else 0,
    )
    if selected_zone != st.session_state["mysuru_zone"]:
        st.session_state["mysuru_zone"] = selected_zone
        st.session_state["max_radius_km"] = float(MYSURU_ZONES[selected_zone]["default_radius_km"])
        st.rerun()

    radius_val = st.slider(
        "Max Dispatch Radius (km)",
        min_value=2.0,
        max_value=15.0,
        value=float(st.session_state["max_radius_km"]),
        step=0.5,
    )
    st.session_state["max_radius_km"] = float(radius_val)

    st.markdown("---")
    notifications = get_recent_notifications(limit=6, db_path=DEFAULT_DB_PATH)
    with st.expander(f"Activity Feed ({len(notifications)})", expanded=True):
        render_activity_feed(notifications)

    with st.expander("Demo Walkthrough", expanded=False):
        st.markdown(
            "1. **Donor Portal**: Select a Mysuru kitchen, post surplus with Gemini AI + FSSAI check, and track live pickups or rescind.\n"
            "2. **NGO Portal**: Switch to **Annadata Foundation Mysuru** to accept/decline real incoming offers, manage the 30-min pickup timer, or switch to a **Pending** NGO to see the verification gate.\n"
            "3. **Admin / Operations**: Inspect ML ranking (**Hope Kitchen** demotion), trigger 15-min timeouts into **Broadcast Pool**, approve pending NGOs, and run the 400-donation proof."
        )

    st.markdown("---")
    if st.button("Reset Demo Data", use_container_width=True):
        seed_database(DEFAULT_DB_PATH, reset=True)
        st.session_state["sim_results"] = None
        st.session_state["assigned_volunteers"] = {}
        st.session_state["ai_status_msg"] = ""
        st.session_state["selected_listing_id"] = None
        st.session_state["active_ngo_id"] = None
        st.session_state["last_feedback"] = ("success", "Mysuru demo dataset restored with fresh historical records and pending NGO queue.")
        st.rerun()


current_role = st.session_state["portal_role"]
current_section = st.session_state["nav_section"]
current_mode = st.session_state["theme_mode"]
current_radius = float(st.session_state["max_radius_km"])
header_ctx = f"{st.session_state['mysuru_zone']} · Radius <= {current_radius:.1f} km"

# Route directly to dedicated Donor Portal or NGO Portal when selected
if current_role == "Donor Portal":
    active_donor = st.session_state["active_donor_name"]
    render_donor_portal(
        donor_name=active_donor,
        donor_location=donor_location_map.get(active_donor, MYSURU_ZONES[st.session_state["mysuru_zone"]]["default_area"]),
        section=st.session_state["donor_nav_section"],
        current_radius=current_radius,
        header_ctx=header_ctx,
        post_and_match_fn=_post_and_match_now,
    )
    st.stop()

if current_role == "NGO Portal":
    render_ngo_portal(
        ngo_id=int(st.session_state["active_ngo_id"]),
        section=st.session_state["ngo_nav_section"],
        current_radius=current_radius,
        header_ctx=header_ctx,
    )
    st.stop()


# =============================================================================
# ADMIN / OPERATIONS — VIEW 1: OVERVIEW
# =============================================================================
if current_section == "Overview":
    render_page_header(
        section="Overview",
        title="Operations Overview",
        subtitle="Real-time cooked surplus food rescue performance across verified NGOs, volunteer transport, and timed auto-escalation.",
        context_text=header_ctx,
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

    st.markdown('<div class="sl-section-title">Closed-Loop Intelligent Architecture</div>', unsafe_allow_html=True)
    render_loop_strip()

    action_col1, action_col2, action_col3 = st.columns(3)
    if action_col1.button("Post New Surplus Batch", type="primary", use_container_width=True):
        st.session_state["nav_section"] = "Post Surplus"
        st.rerun()
    if action_col2.button("Open Match & Escalate", use_container_width=True):
        st.session_state["nav_section"] = "Match & Escalate"
        st.rerun()
    if action_col3.button("Inspect Analytics & Proof", use_container_width=True):
        st.session_state["nav_section"] = "Analytics & Proof"
        st.rerun()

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
                location=MYSURU_ZONES[st.session_state["mysuru_zone"]]["default_area"],
                food_item="Vegetable Pulao & Kurma",
                quantity=50,
                is_veg=True,
                safe_hours=4.0,
            )
            st.session_state["last_feedback"] = ("success" if ok else "danger", msg)
            if ok and lid is not None:
                st.session_state["nav_section"] = "Match & Escalate"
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
                    "Stage": stage,
                    "Pickup Limit": pickup_col,
                    "Safe Window": rem_label,
                    "FSSAI Check": "Confirmed" if item.get("fssai_confirmed") else "Missing",
                }
            )
        st.dataframe(pd.DataFrame(queue_rows), use_container_width=True, hide_index=True)


# =============================================================================
# VIEW 2: POST SURPLUS (PERCEIVE & SAFETY GATE)
# =============================================================================
elif current_section == "Post Surplus":
    render_page_header(
        section="Post Surplus",
        title="Perceive & Post Surplus Food",
        subtitle="Use one-tap Mysuru kitchen templates or multimodal Google Gemini intake with an automatic offline fallback. Human donors always verify FSSAI safety before dispatch.",
        context_text=header_ctx,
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
    if r3.button("Devaraja Tiffin · 45 Masala Dosa", use_container_width=True):
        ok, msg, _ = _post_and_match_now(
            "Devaraja Tiffin House", "Devaraja Mohalla, Mysuru", "Masala Dosa & Sambar", 45, True, 3.5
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
    default_area = MYSURU_ZONES[st.session_state["mysuru_zone"]]["default_area"]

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
# VIEW 3: MATCH & ESCALATE (PREDICT, DECIDE, ACT & LEARN)
# =============================================================================
elif current_section == "Match & Escalate":
    render_page_header(
        section="Match & Escalate",
        title="Smart NGO Matching & Two-Stage Escalation",
        subtitle="ML acceptance probability, reply-speed smoothing, and distance radius rank verified NGOs. Unanswered offers escalate from Priority #1 to Priority #2, then broadcast to all remaining eligible NGOs.",
        context_text=header_ctx,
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
                donor_name="Grand Spice Banquet",
                location=CITY_PRESETS[st.session_state["city_preset"]]["default_area"],
                food_item="Vegetable Pulao & Kurma",
                quantity=50,
                is_veg=True,
                safe_hours=4.0,
            )
            st.session_state["last_feedback"] = ("success" if ok else "danger", msg)
            st.rerun()
        selected_listing = None
        preview_qty = 50
    else:
        option_labels = []
        option_map = {}
        default_idx = 0
        for idx, item in enumerate(active_pool):
            stage_tag = "BROADCAST" if (item["status"] == "open" and item.get("broadcast_mode")) else item["status"].upper()
            label = f"#{item['id']} — {item['food_item']} ({item['quantity']} meals · {item['donor_name']} · {stage_tag})"
            option_labels.append(label)
            option_map[label] = item
            if st.session_state.get("selected_listing_id") == item["id"]:
                default_idx = idx

        selected_label = st.selectbox("Active Listing", option_labels, index=default_idx)
        selected_listing = option_map[selected_label]
        st.session_state["selected_listing_id"] = int(selected_listing["id"])
        preview_qty = int(selected_listing["quantity"])

        now = datetime.now()
        safe_dt = datetime.fromisoformat(selected_listing["safe_until"])
        mins_left, safe_label = _format_remaining(safe_dt, now)

        with get_connection(DEFAULT_DB_PATH) as conn:
            offers_for_listing = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT o.*, n.name AS ngo_name, n.has_vehicle, n.distance_km
                    FROM offers o
                    JOIN ngos n ON n.id = o.ngo_id
                    WHERE o.listing_id = ?
                    ORDER BY o.id DESC
                    """,
                    (selected_listing["id"],),
                ).fetchall()
            ]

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
                {"label": "Batch Quantity", "value": f"{selected_listing['quantity']} meals", "sub": "Veg" if selected_listing["is_veg"] else "Non-Veg"},
                {"label": "Dispatch Stage", "value": stage_display, "sub": selected_listing["donor_name"]},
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
                    "Distance (km)": r["distance_km"],
                    "Capacity": r["capacity"],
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

    # Live Offer Controls: Priority Stage, Broadcast-to-All Stage, or Volunteer Pickup
    if selected_listing is not None:
        if selected_listing["status"] == "open" and pending_priority is not None:
            st.markdown(
                f'<div class="sl-section-title">Priority Offer #{pending_priority["escalated_rank"]} · {pending_priority["ngo_name"]} (Awaiting Reply)</div>',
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
                    f"Pickup collection deadline set to **{deadline_hm}** ({PICKUP_WINDOW_MINUTES}-min limit, capped at safe-until).",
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
                "Priority rounds timed out or were declined. This batch is now broadcast simultaneously to all remaining verified Mysuru NGOs within the active radius. First claim locks the pickup with a 30-min collection deadline.",
                kind="warn",
            )
            cols = st.columns(min(3, len(pending_broadcasts)))
            for idx, b_offer in enumerate(pending_broadcasts):
                col = cols[idx % len(cols)]
                btn_label = f"Claim as {b_offer['ngo_name']} ({b_offer['distance_km']:.1f} km)"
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
                        f"**{b_offer['ngo_name']}** claimed the batch from the Broadcast Pool. Pickup deadline set to **{deadline_hm}** and sibling offers closed.",
                    )
                    st.rerun()

        elif selected_listing["status"] == "claimed":
            st.markdown('<div class="sl-section-title">Pickup Transport & Delivery Confirmation</div>', unsafe_allow_html=True)
            needs_volunteer = accepted_offer is not None and not bool(accepted_offer["has_vehicle"])
            listing_key = str(selected_listing["id"])

            if needs_volunteer:
                render_callout(
                    f"**{accepted_offer['ngo_name']}** does not operate its own pickup vehicle. Assign a Mysuru volunteer driver from the transport pool below.",
                    kind="warn",
                )
            volunteer_options = ["NGO Own Vehicle"] + [
                f"{v['name']} — {v['vehicle']} ({v['area']})" for v in VOLUNTEER_DRIVERS
            ]
            default_idx = 1 if needs_volunteer else 0
            chosen_driver = st.selectbox(
                "Assigned Pickup Transport",
                volunteer_options,
                index=default_idx,
                key=f"driver_select_{listing_key}",
            )
            st.session_state["assigned_volunteers"][listing_key] = chosen_driver

            if st.button("Confirm Pickup & Mark Delivered", type="primary"):
                mark_delivered(
                    int(selected_listing["id"]),
                    assigned_driver=chosen_driver,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["last_feedback"] = (
                    "success",
                    f"Delivery confirmed ({chosen_driver}) and permanently recorded in Donations Log.",
                )
                st.rerun()

            st.markdown("---")
            st.markdown(
                '<div class="sl-section-title">Pickup Accountability, No-Show & Rescind Controls</div>',
                unsafe_allow_html=True,
            )
            render_callout(
                f"Claimed batches have a **{PICKUP_WINDOW_MINUTES}-minute pickup limit** (capped at safe-until). "
                "If the NGO cancels after accepting or fails to arrive in time, their ML reliability score is penalized and the batch automatically alerts the next ranked NGO. "
                "Donors can also rescind before physical pickup with a reason without penalizing the NGO.",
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

        # Donor rescind option also available while listing is still OPEN (priority or broadcast)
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
# VIEW 4: DONATIONS LOG & GOVERNANCE (AUDIT LOG, ADMIN VERIFICATION, DRIVERS)
# =============================================================================
elif current_section == "Donations Log":
    render_page_header(
        section="Donations Log",
        title="Delivery Log, Safety Records & NGO Governance",
        subtitle="Auditable donor delivery history with FSSAI safety confirmations, admin NGO registration review, and volunteer transport coverage.",
        context_text=header_ctx,
    )

    sub_view = st.radio(
        "Section",
        options=["Delivery & Safety Log", f"Admin NGO Verification ({pending_ngo_count} Pending)", "Volunteer Transport Pool"],
        horizontal=True,
        label_visibility="collapsed",
    )

    if sub_view == "Delivery & Safety Log":
        audit_rows = get_donations_audit_log(db_path=DEFAULT_DB_PATH)
        f_col1, f_col2 = st.columns([2, 1])
        search_q = f_col1.text_input(
            "Search by donor, dish, NGO, or driver",
            placeholder="Filter delivery records...",
        ).strip().lower()
        status_filter = f_col2.selectbox(
            "Status Filter",
            options=["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"],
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

    elif sub_view.startswith("Admin NGO Verification"):
        render_callout(
            "Unverified or suspended NGOs are strictly blocked from receiving priority offers or claiming broadcast surplus. Approve registration documents below to admit an NGO into live matching.",
            kind="info",
        )
        all_ngos = get_ngos(verified_only=False, db_path=DEFAULT_DB_PATH)
        for ngo in all_ngos:
            status = ngo.get("verification_status", "verified" if ngo["is_verified"] else "pending")
            col_info, col_action = st.columns([3, 1])
            with col_info:
                vehicle_str = "Own vehicle" if ngo["has_vehicle"] else "Requires volunteer transport"
                st.markdown(
                    f"**{ngo['name']}** · {ngo['distance_km']:.1f} km · Capacity {ngo['capacity']} meals · {vehicle_str}"
                )
                st.caption(
                    f"Status: {status.upper()} · Reg ID: {ngo.get('registration_id', 'N/A')} · {ngo.get('documents_note', '')}"
                )
            with col_action:
                if status != "verified":
                    if st.button("Approve NGO", key=f"approve_ngo_{ngo['id']}", type="primary", use_container_width=True):
                        set_ngo_verification_status(int(ngo["id"]), "verified", db_path=DEFAULT_DB_PATH)
                        st.rerun()
                else:
                    if st.button("Suspend", key=f"suspend_ngo_{ngo['id']}", use_container_width=True):
                        set_ngo_verification_status(int(ngo["id"]), "suspended", db_path=DEFAULT_DB_PATH)
                        st.rerun()
            st.markdown("---")

    else:
        st.caption("Active volunteer drivers dispatched automatically when a claiming NGO lacks its own pickup vehicle.")
        vol_df = pd.DataFrame(
            [
                {
                    "Volunteer Driver": v["name"],
                    "Vehicle Type": v["vehicle"],
                    "Capacity (Meals)": v["capacity_meals"],
                    "Coverage Corridor": v["area"],
                }
                for v in VOLUNTEER_DRIVERS
            ]
        )
        st.dataframe(vol_df, use_container_width=True, hide_index=True)


# =============================================================================
# VIEW 5: ANALYTICS & PROOF (EXPLAIN & PROVE)
# =============================================================================
elif current_section == "Analytics & Proof":
    render_page_header(
        section="Analytics & Proof",
        title="Impact Evidence, Forecast Back-Test & 400-Donation Simulation",
        subtitle="Quantifying 30-day rescue impact, scikit-learn classifier accuracy, zero-bias weekday forecasting, and multi-seed simulation gains over proximity-only rules.",
        context_text=header_ctx,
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

"""Role-focused Donor Portal and NGO Portal views for SurplusLink Mysuru."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

import pandas as pd
import streamlit as st

from db import (
    DEFAULT_DB_PATH,
    PICKUP_WINDOW_MINUTES,
    VOLUNTEER_DRIVERS,
    escalate_offer,
    get_donor_summary,
    get_ngo_portal_data,
    handle_claimed_pickup_failure,
    mark_delivered,
    rescind_listing_by_donor,
    respond_to_offer,
)
from intake_ai import parse_surplus_intake
from ui_theme import render_callout, render_kpi_grid, render_page_header

DONOR_NAV_SECTIONS = (
    "My Kitchen Overview",
    "Post Surplus",
    "Active Dispatches",
    "My Delivery & FSSAI Log",
)

NGO_NAV_SECTIONS = (
    "Incoming Offers",
    "My Claimed Pickups",
    "My Reliability & Impact",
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


def _format_remaining(target_dt: datetime, now: datetime) -> tuple[int, str]:
    total_sec = max(0, int((target_dt - now).total_seconds()))
    mins = total_sec // 60
    hrs = mins // 60
    rem_mins = mins % 60
    if hrs > 0:
        return mins, f"{hrs}h {rem_mins:02d}m left"
    return mins, f"{mins} min left"


def _format_window_countdown(deadline_dt: datetime, now: datetime, expired_label: str) -> tuple[int, str]:
    rem_sec = max(0, int((deadline_dt - now).total_seconds()))
    mins, secs = divmod(rem_sec, 60)
    if rem_sec == 0:
        return 0, expired_label
    return mins, f"{mins:02d}:{secs:02d} left"


def _format_reassignment_message(res: dict[str, Any], reason_phrase: str) -> tuple[str, str]:
    prev_ngo = res.get("previous_ngo", "Previous NGO")
    if res.get("listing_status") == "expired":
        return ("danger", res.get("reason", f"**{prev_ngo}** {reason_phrase}. Batch expired safely."))
    if res.get("broadcasted"):
        joined = ", ".join(res.get("ngo_names", []))
        return (
            "warn",
            f"**{prev_ngo}** {reason_phrase} (ML reliability updated). Automatically opened **Broadcast Pool** to remaining Mysuru NGOs: {joined}.",
        )
    if res.get("reassigned"):
        return (
            "warn",
            f"**{prev_ngo}** {reason_phrase} (ML reliability updated). Immediately alerted **{res['ngo_name']}** (Priority #{res['escalated_rank']}).",
        )
    return (
        "danger",
        f"**{prev_ngo}** {reason_phrase} (ML reliability updated). {res.get('reason', 'No remaining verified NGOs in radius.')}",
    )


def render_donor_portal(
    donor_name: str,
    donor_location: str,
    section: str,
    current_radius: float,
    header_ctx: str,
    post_and_match_fn: Callable[..., tuple[bool, str, int | None]],
) -> None:
    """Render the Donor Portal scoped exclusively to one Mysuru kitchen/caterer."""
    summary = get_donor_summary(donor_name=donor_name, db_path=DEFAULT_DB_PATH)
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · Donor ({donor_name})"

    if section == "My Kitchen Overview":
        render_page_header(
            section="My Kitchen Overview",
            title=donor_name,
            subtitle=f"Surplus food donation impact, live pickup status, and FSSAI safety tracking for {donor_location}.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        render_kpi_grid(
            [
                {"label": "Meals Donated", "value": f"{summary['meals_delivered']:,}", "sub": f"{summary['deliveries']} completed transfers"},
                {"label": "Food Rescued", "value": f"{summary['food_rescued_kg']:,.1f} kg", "sub": "0.4 kg per meal"},
                {"label": "CO2e Avoided", "value": f"{summary['co2e_avoided_kg']:,.1f} kg", "sub": "2.5 kg CO2e per kg (FAO)"},
                {
                    "label": "Active Dispatches",
                    "value": f"{summary['active_batches']}",
                    "sub": "Awaiting reply or pickup",
                    "tone": "positive" if summary["active_batches"] > 0 else "",
                },
            ]
        )

        c1, c2 = st.columns(2)
        if c1.button("Post Surplus Batch Now", type="primary", use_container_width=True):
            st.session_state["donor_nav_section"] = "Post Surplus"
            st.rerun()
        if c2.button("Manage Active Dispatches", use_container_width=True):
            st.session_state["donor_nav_section"] = "Active Dispatches"
            st.rerun()

        st.markdown('<div class="sl-section-title">Current Active Batches</div>', unsafe_allow_html=True)
        if not summary["active_listings"]:
            render_callout(
                f"No open or claimed surplus batches for **{donor_name}** right now. Use **Post Surplus** to list freshly cooked food for verified Mysuru NGOs.",
                kind="info",
            )
        else:
            rows = []
            for item in summary["active_listings"]:
                safe_dt = datetime.fromisoformat(item["safe_until"])
                _, safe_label = _format_remaining(safe_dt, now)
                if item["status"] == "claimed" and item["accepted_offer"]:
                    stage = f"Claimed by {item['accepted_offer']['ngo_name']}"
                    p_dl = datetime.fromisoformat(item["pickup_deadline"]) if item.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                    _, pickup_str = _format_window_countdown(p_dl, now, "Overdue")
                elif item["pending_broadcasts"]:
                    stage = f"Broadcast Pool ({len(item['pending_broadcasts'])} NGOs)"
                    pickup_str = "Awaiting claim"
                elif item["pending_priority"]:
                    stage = f"Offered to {item['pending_priority']['ngo_name']}"
                    pickup_str = "15m offer window"
                else:
                    stage = item["status"].title()
                    pickup_str = "—"
                rows.append(
                    {
                        "ID": f"#{item['id']}",
                        "Food Item": item["food_item"],
                        "Portions": item["quantity"],
                        "Status": stage,
                        "Pickup Limit": pickup_str,
                        "Safe Window": safe_label,
                    }
                )
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    elif section == "Post Surplus":
        render_page_header(
            section="Post Surplus",
            title="Post Cooked Surplus Food",
            subtitle=f"Posting as {donor_name} ({donor_location}). Confirm FSSAI hygiene attestation before dispatching Priority Offer #1 to the highest-reliability Mysuru NGO.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )

        st.markdown('<div class="sl-section-title">One-Tap Repeat Batches</div>', unsafe_allow_html=True)
        q1, q2, q3 = st.columns(3)
        quick_res: tuple[bool, str] | None = None
        if q1.button("50 Veg Pulao & Kurma (4h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(donor_name, donor_location, "Vegetable Pulao & Kurma", 50, True, 4.0)
            quick_res = (ok, msg)
        if q2.button("45 Bisi Bele Bath (4h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(donor_name, donor_location, "Bisi Bele Bath", 45, True, 4.0)
            quick_res = (ok, msg)
        if q3.button("40 Masala Dosa & Sambar (3.5h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(donor_name, donor_location, "Masala Dosa & Sambar", 40, True, 3.5)
            quick_res = (ok, msg)

        if quick_res is not None:
            render_callout(quick_res[1], kind="success" if quick_res[0] else "danger")

        st.markdown("---")
        st.markdown('<div class="sl-section-title">AI Quick Intake (Sentence or Food Photo)</div>', unsafe_allow_html=True)
        in_col, ph_col = st.columns([2, 1])
        with in_col:
            donor_note = st.text_area(
                "Describe your surplus in plain English",
                key="donor_intake_sentence",
                placeholder="Example: 35 boxes of veg pulao ready now, safe for 4 hours",
                height=92,
            )
        with ph_col:
            uploaded_photo = st.file_uploader("Optional food photo", type=["jpg", "jpeg", "png", "webp"], key="donor_photo_up")

        if st.button("Auto-fill with Gemini AI", type="secondary", key="donor_ai_fill"):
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

        if st.session_state.get("ai_status_msg"):
            render_callout(st.session_state["ai_status_msg"], kind=st.session_state["ai_status_kind"])

        st.markdown('<div class="sl-section-title">Confirm Details & FSSAI Safety Attestation</div>', unsafe_allow_html=True)
        with st.form("donor_portal_post_form"):
            c1, c2, c3 = st.columns([2, 1, 1])
            food_item = c1.text_input("Food Item", value=st.session_state["ai_food_name"])
            quantity = c2.number_input("Portions (Meals)", min_value=5, max_value=500, value=int(st.session_state["ai_quantity"]), step=5)
            diet = c3.selectbox("Diet Type", ["Vegetarian", "Non-Vegetarian"], index=0 if st.session_state["ai_is_veg"] else 1)

            c4, c5 = st.columns(2)
            hours_ago = c4.slider("Hours since cooked", min_value=0.0, max_value=6.0, value=0.5, step=0.5)
            safe_hours = c5.slider("Safe-to-eat duration from cooking (hours)", min_value=1.0, max_value=8.0, value=float(st.session_state["ai_safe_hours"]), step=0.5)

            pickup_area = st.text_input("Pickup Address / Area (Mysuru)", value=donor_location)
            fssai_ok = st.checkbox(
                "FSSAI Safety Attestation: Food was prepared hygienically, kept covered at safe temperature, and is fit for consumption.",
                value=True,
            )
            submit_btn = st.form_submit_button("Verify Safety & Dispatch to Verified Mysuru NGO", type="primary")

        if submit_btn:
            if not food_item.strip():
                render_callout("Enter a food item name before posting.", kind="danger")
            else:
                ok, msg, lid = post_and_match_fn(
                    donor_name=donor_name,
                    location=pickup_area.strip() or donor_location,
                    food_item=food_item.strip(),
                    quantity=int(quantity),
                    is_veg=(diet == "Vegetarian"),
                    safe_hours=float(safe_hours),
                    hours_since_cooked=float(hours_ago),
                    fssai_confirmed=bool(fssai_ok),
                )
                if ok and lid is not None:
                    st.session_state["last_feedback"] = ("success", msg)
                    st.session_state["donor_nav_section"] = "Active Dispatches"
                    st.rerun()
                else:
                    render_callout(msg, kind="danger", title="Listing Refused")

    elif section == "Active Dispatches":
        render_page_header(
            section="Active Dispatches",
            title="Live Pickup Tracking & Donor Controls",
            subtitle=f"Monitor incoming NGO responses for {donor_name}, confirm physical pickup handoff, report 30-min no-shows, or rescind a batch before collection.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        active_items = summary["active_listings"]
        if not active_items:
            render_callout(
                f"No active open or claimed batches for **{donor_name}**. Post a surplus batch to begin dispatch.",
                kind="info",
            )
            if st.button("Post a Surplus Batch", type="primary"):
                st.session_state["donor_nav_section"] = "Post Surplus"
                st.rerun()
            return

        for item in active_items:
            lid = int(item["id"])
            safe_dt = datetime.fromisoformat(item["safe_until"])
            mins_left, safe_label = _format_remaining(safe_dt, now)
            accepted = item["accepted_offer"]
            pending_p = item["pending_priority"]
            pending_b = item["pending_broadcasts"]

            st.markdown(
                f'<div class="sl-section-title">Batch #{lid} · {item["food_item"]} ({item["quantity"]} meals)</div>',
                unsafe_allow_html=True,
            )

            if item["status"] == "claimed" and accepted:
                p_dl = datetime.fromisoformat(item["pickup_deadline"]) if item.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                p_mins, p_label = _format_window_countdown(p_dl, now, "00:00 (Overdue)")
                render_kpi_grid(
                    [
                        {"label": "Claimed By NGO", "value": accepted["ngo_name"], "sub": f"{accepted['distance_km']:.1f} km away"},
                        {"label": "Pickup Deadline", "value": p_label, "sub": f"{PICKUP_WINDOW_MINUTES}-min collection limit", "tone": "warn" if p_mins <= 10 else "positive"},
                        {"label": "Safe-Until Window", "value": safe_label, "sub": "FSSAI confirmed", "tone": "warn" if mins_left <= 60 else "positive"},
                    ]
                )

                needs_vol = not bool(accepted["has_vehicle"])
                vol_opts = ["NGO Own Vehicle"] + [f"{v['name']} — {v['vehicle']} ({v['area']})" for v in VOLUNTEER_DRIVERS]
                chosen_driver = st.selectbox(
                    "Pickup Transport",
                    options=vol_opts,
                    index=1 if needs_vol else 0,
                    key=f"donor_drv_{lid}",
                )

                d_col1, d_col2 = st.columns(2)
                if d_col1.button("Confirm Pickup Handoff & Mark Delivered", key=f"donor_deliver_{lid}", type="primary", use_container_width=True):
                    mark_delivered(lid, assigned_driver=chosen_driver, db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Batch #{lid} handed off ({chosen_driver}) and logged in your FSSAI Delivery Log.",
                    )
                    st.rerun()

                if d_col2.button("Report NGO No-Show (Reassign Next NGO)", key=f"donor_noshow_{lid}", use_container_width=True):
                    res = handle_claimed_pickup_failure(
                        listing_id=lid,
                        outcome="no_show",
                        reason="Donor reported NGO no-show past pickup collection limit.",
                        max_distance_km=current_radius,
                        db_path=DEFAULT_DB_PATH,
                    )
                    st.session_state["last_feedback"] = _format_reassignment_message(
                        res, "failed to arrive for pickup (No-Show)"
                    )
                    st.rerun()
            else:
                if pending_b:
                    stage_val = f"Broadcast ({len(pending_b)} NGOs)"
                    win_val = "Open to first claim"
                elif pending_p:
                    stage_val = pending_p["ngo_name"]
                    offer_dl = datetime.fromisoformat(pending_p["created_at"]) + timedelta(minutes=15)
                    _, win_val = _format_window_countdown(offer_dl, now, "Ready to escalate")
                else:
                    stage_val = "Awaiting match"
                    win_val = "No eligible NGOs in radius"

                render_kpi_grid(
                    [
                        {"label": "Current Offer Target", "value": stage_val, "sub": "Verified Mysuru NGOs only"},
                        {"label": "15-Min Reply Window", "value": win_val, "sub": "Switch to NGO Portal to reply live"},
                        {"label": "Safe-Until Window", "value": safe_label, "sub": "FSSAI confirmed", "tone": "warn" if mins_left <= 60 else "positive"},
                    ]
                )

            with st.expander(f"Rescind Batch #{lid} Before Pickup (No NGO Penalty)", expanded=False):
                reason_choice = st.selectbox(
                    "Reason for withdrawing donation",
                    options=list(DONOR_RESCIND_REASONS),
                    key=f"donor_portal_rescind_sel_{lid}",
                )
                custom_note = ""
                if reason_choice.startswith("Other"):
                    custom_note = st.text_input(
                        "Specify reason",
                        key=f"donor_portal_rescind_txt_{lid}",
                        placeholder="Why are you withdrawing this batch?",
                    )
                final_reason = custom_note.strip() if reason_choice.startswith("Other") else reason_choice
                if st.button("Withdraw Donation & Notify NGO", key=f"donor_portal_rescind_btn_{lid}"):
                    if not final_reason:
                        render_callout("Enter a reason before withdrawing this donation.", kind="warn")
                    else:
                        r_res = rescind_listing_by_donor(listing_id=lid, reason=final_reason, db_path=DEFAULT_DB_PATH)
                        notified = ", ".join(r_res["notified_ngos"]) or "active queue"
                        st.session_state["last_feedback"] = (
                            "info",
                            f"Batch #{lid} rescinded ({final_reason}). Notified **{notified}** with zero NGO reliability penalty.",
                        )
                        st.rerun()

            st.markdown("---")

    else:  # My Delivery & FSSAI Log
        render_page_header(
            section="My Delivery & FSSAI Log",
            title=f"{donor_name} — Delivery & Safety Records",
            subtitle="Auditable FSSAI attestation log, NGO pickups, and withdrawal history for your kitchen.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        records = summary["audit_records"]
        f1, f2 = st.columns([2, 1])
        q = f1.text_input("Search food item, NGO, or notes", placeholder="Filter kitchen history...").strip().lower()
        st_filter = f2.selectbox("Outcome", ["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"])

        table_rows = []
        for row in records:
            disp_status = "Broadcast" if (row["status"] == "open" and row.get("broadcast_mode")) else row["status"].title()
            if st_filter != "All" and disp_status != st_filter:
                continue
            hay = " ".join(str(row.get(k) or "") for k in ("food_item", "claimed_by_ngo", "assigned_driver", "cancel_reason")).lower()
            if q and q not in hay:
                continue
            table_rows.append(
                {
                    "ID": f"#{row['id']}",
                    "Date": row["cooked_at"][:16].replace("T", " "),
                    "Food Item": row["food_item"],
                    "Meals": row["quantity"],
                    "FSSAI": "Confirmed" if row.get("fssai_confirmed") else "Refused",
                    "Claiming NGO": row.get("claimed_by_ngo") or "Unclaimed",
                    "Transport": row.get("assigned_driver") or "Pending",
                    "Outcome": disp_status,
                    "Notes": row.get("cancel_reason") or "—",
                }
            )
        if not table_rows:
            render_callout("No kitchen records match the selected filter.", kind="info")
        else:
            st.dataframe(pd.DataFrame(table_rows), use_container_width=True, hide_index=True)


def render_ngo_portal(
    ngo_id: int,
    section: str,
    current_radius: float,
    header_ctx: str,
) -> None:
    """Render the NGO Portal scoped exclusively to one Mysuru NGO."""
    data = get_ngo_portal_data(ngo_id=ngo_id, db_path=DEFAULT_DB_PATH)
    ngo = data["ngo"]
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · NGO ({ngo['name']})"

    if section == "Incoming Offers":
        render_page_header(
            section="Incoming Offers",
            title=f"{ngo['name']} — Live Offer Inbox",
            subtitle=f"{ngo['location']} · Capacity {ngo['capacity']} meals · {'Own pickup vehicle' if ngo['has_vehicle'] else 'Uses Mysuru volunteer drivers'}.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        if not data["is_verified"]:
            status_str = data["verification_status"].upper()
            render_callout(
                f"Your organization's status is currently **{status_str}** (Reg ID: **{ngo.get('registration_id', 'N/A')}**). "
                f"Submitted documents: {ngo.get('documents_note', 'Under review')}. "
                "Incoming priority offers and broadcast claims are locked until an Admin approves your registration in **Admin / Operations → Donations Log**.",
                kind="warn",
                title="Verification Required",
            )
            return

        render_kpi_grid(
            [
                {"label": "Priority Offers Waiting", "value": f"{len(data['priority_offers'])}", "sub": "15-min exclusive reply window", "tone": "positive" if data["priority_offers"] else ""},
                {"label": "Broadcast Alerts Open", "value": f"{len(data['broadcast_offers'])}", "sub": "First verified NGO to claim wins", "tone": "warn" if data["broadcast_offers"] else ""},
                {"label": "Active Pickups Claimed", "value": f"{len(data['claimed_pickups'])}", "sub": f"{PICKUP_WINDOW_MINUTES}-min collection window"},
                {"label": "Your Acceptance Rate", "value": f"{ngo['smoothed_acceptance_rate'] * 100:.0f}%", "sub": f"{ngo['accepted_count']}/{ngo['total_decided']} historical offers"},
            ]
        )

        st.markdown('<div class="sl-section-title">Priority Offers Addressed Directly to You</div>', unsafe_allow_html=True)
        if not data["priority_offers"]:
            render_callout(
                f"No exclusive priority offers waiting for **{ngo['name']}** right now. "
                "When a Mysuru kitchen posts surplus and the ML ranker selects your organization, the alert appears here instantly.",
                kind="info",
            )
        else:
            for offer in data["priority_offers"]:
                oid = int(offer["offer_id"])
                lid = int(offer["listing_id"])
                safe_dt = datetime.fromisoformat(offer["safe_until"])
                _, safe_label = _format_remaining(safe_dt, now)
                win_dl = datetime.fromisoformat(offer["offer_created_at"]) + timedelta(minutes=15)
                _, win_label = _format_window_countdown(win_dl, now, "00:00 (Expiring)")
                diet_str = "Vegetarian" if offer["is_veg"] else "Non-Vegetarian"

                render_callout(
                    f"**Batch #{lid}: {offer['food_item']}** ({offer['quantity']} meals · {diet_str}) from **{offer['donor_name']}** "
                    f"({offer['donor_location']}). Safe window: **{safe_label}** · Reply window: **{win_label}** · FSSAI attested.",
                    kind="info",
                    title=f"Priority Offer #{offer['escalated_rank']}",
                )
                a_col, d_col = st.columns(2)
                if a_col.button("Accept Offer & Start 30-Min Pickup Timer", key=f"ngo_acc_{oid}", type="primary", use_container_width=True):
                    elapsed = max(1.0, min(15.0, (now - datetime.fromisoformat(offer["offer_created_at"])).total_seconds() / 60.0))
                    acc_res = respond_to_offer(
                        offer_id=oid,
                        accepted=True,
                        reply_minutes=round(elapsed, 1),
                        outcome="accepted",
                        db_path=DEFAULT_DB_PATH,
                    )
                    dl_hm = datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M") if acc_res.get("pickup_deadline") else ""
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Accepted **Batch #{lid} ({offer['food_item']})** from **{offer['donor_name']}**. "
                        f"Collect before **{dl_hm}** ({PICKUP_WINDOW_MINUTES}-min pickup limit) to maintain reliability.",
                    )
                    st.session_state["ngo_nav_section"] = "My Claimed Pickups"
                    st.rerun()

                if d_col.button("Decline Offer (Escalate Immediately)", key=f"ngo_dec_{oid}", use_container_width=True):
                    esc = escalate_offer(
                        listing_id=lid,
                        timeout_minutes=3.0,
                        max_distance_km=current_radius,
                        mark_outcome="declined",
                        db_path=DEFAULT_DB_PATH,
                    )
                    if esc.get("broadcasted"):
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"Declined Batch #{lid}. Immediately escalated to the Mysuru Broadcast Pool.",
                        )
                    elif esc.get("escalated"):
                        st.session_state["last_feedback"] = (
                            "warn",
                            f"Declined Batch #{lid}. Immediately routed Priority Offer #{esc['escalated_rank']} to **{esc['ngo_name']}**.",
                        )
                    else:
                        st.session_state["last_feedback"] = ("info", f"Declined Batch #{lid}. {esc.get('reason', '')}")
                    st.rerun()

        st.markdown('<div class="sl-section-title">Active Mysuru Broadcast Pool Alerts</div>', unsafe_allow_html=True)
        if not data["broadcast_offers"]:
            st.caption("No open broadcast pool alerts for your organization right now.")
        else:
            for b_offer in data["broadcast_offers"]:
                oid = int(b_offer["offer_id"])
                lid = int(b_offer["listing_id"])
                safe_dt = datetime.fromisoformat(b_offer["safe_until"])
                _, safe_label = _format_remaining(safe_dt, now)
                diet_str = "Vegetarian" if b_offer["is_veg"] else "Non-Vegetarian"

                render_callout(
                    f"**Batch #{lid}: {b_offer['food_item']}** ({b_offer['quantity']} meals · {diet_str}) at **{b_offer['donor_name']}** "
                    f"({b_offer['donor_location']}). Safe window: **{safe_label}**. First verified NGO to claim locks pickup.",
                    kind="warn",
                    title="Broadcast Alert",
                )
                if st.button(f"Claim Batch #{lid} Now (30-Min Pickup Limit)", key=f"ngo_bcast_{oid}", type="primary"):
                    acc_res = respond_to_offer(
                        offer_id=oid,
                        accepted=True,
                        reply_minutes=3.0,
                        outcome="accepted",
                        db_path=DEFAULT_DB_PATH,
                    )
                    dl_hm = datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M") if acc_res.get("pickup_deadline") else ""
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Claimed **Batch #{lid}** from Broadcast Pool. Collect before **{dl_hm}** ({PICKUP_WINDOW_MINUTES}-min limit).",
                    )
                    st.session_state["ngo_nav_section"] = "My Claimed Pickups"
                    st.rerun()

    elif section == "My Claimed Pickups":
        render_page_header(
            section="My Claimed Pickups",
            title=f"{ngo['name']} — Active Pickup Commitments",
            subtitle=f"Complete collection within the {PICKUP_WINDOW_MINUTES}-minute pickup deadline, or cancel early so the next Mysuru NGO can rescue the food before expiry.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        pickups = data["claimed_pickups"]
        if not pickups:
            render_callout(
                f"No active claimed pickups for **{ngo['name']}**. Check **Incoming Offers** to accept available surplus batches.",
                kind="info",
            )
            return

        for pk in pickups:
            lid = int(pk["listing_id"])
            safe_dt = datetime.fromisoformat(pk["safe_until"])
            mins_left, safe_label = _format_remaining(safe_dt, now)
            p_dl = datetime.fromisoformat(pk["pickup_deadline"]) if pk.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
            p_mins, p_label = _format_window_countdown(p_dl, now, "00:00 (Overdue)")

            st.markdown(
                f'<div class="sl-section-title">Batch #{lid} · {pk["food_item"]} ({pk["quantity"]} meals)</div>',
                unsafe_allow_html=True,
            )
            render_kpi_grid(
                [
                    {"label": "Pickup Kitchen", "value": pk["donor_name"], "sub": pk["donor_location"]},
                    {"label": f"{PICKUP_WINDOW_MINUTES}-Min Pickup Deadline", "value": p_label, "sub": "Auto-reassigns if missed", "tone": "warn" if p_mins <= 10 else "positive"},
                    {"label": "Safe-Until Expiry", "value": safe_label, "sub": "Vegetarian" if pk["is_veg"] else "Non-Vegetarian", "tone": "warn" if mins_left <= 60 else "positive"},
                ]
            )

            needs_vol = not bool(ngo["has_vehicle"])
            if needs_vol:
                render_callout(
                    f"**{ngo['name']}** does not have its own pickup vehicle. Select a Mysuru volunteer driver below for pickup.",
                    kind="warn",
                )
            vol_opts = ["NGO Own Vehicle"] + [f"{v['name']} — {v['vehicle']} ({v['area']})" for v in VOLUNTEER_DRIVERS]
            chosen_driver = st.selectbox(
                "Pickup Transport",
                options=vol_opts,
                index=1 if needs_vol else 0,
                key=f"ngo_pk_drv_{lid}",
            )

            if st.button("Confirm Pickup Completed & Delivered", key=f"ngo_done_{lid}", type="primary"):
                mark_delivered(lid, assigned_driver=chosen_driver, db_path=DEFAULT_DB_PATH)
                st.session_state["last_feedback"] = (
                    "success",
                    f"Marked **Batch #{lid}** as collected and delivered ({chosen_driver}).",
                )
                st.rerun()

            with st.expander(f"Cancel Accepted Pickup for Batch #{lid} (Penalizes Reliability)", expanded=False):
                st.caption(
                    "Cancelling after accepting reduces your ML reliability score, but immediately alerts the next verified Mysuru NGO so food is not wasted."
                )
                c_choice = st.selectbox(
                    "Cancellation reason",
                    options=list(NGO_CANCEL_REASONS),
                    key=f"ngo_portal_cancel_sel_{lid}",
                )
                c_custom = ""
                if c_choice.startswith("Other"):
                    c_custom = st.text_input(
                        "Specify reason",
                        key=f"ngo_portal_cancel_txt_{lid}",
                        placeholder="Reason for backing out...",
                    )
                final_reason = c_custom.strip() if c_choice.startswith("Other") else c_choice
                if st.button("Cancel Pickup & Reassign Next NGO", key=f"ngo_portal_cancel_btn_{lid}"):
                    if not final_reason:
                        render_callout("Enter a reason before cancelling pickup.", kind="warn")
                    else:
                        res = handle_claimed_pickup_failure(
                            listing_id=lid,
                            outcome="ngo_cancelled",
                            reason=final_reason,
                            max_distance_km=current_radius,
                            db_path=DEFAULT_DB_PATH,
                        )
                        st.session_state["last_feedback"] = _format_reassignment_message(
                            res, f"cancelled accepted pickup ({final_reason})"
                        )
                        st.rerun()

            st.markdown("---")

    else:  # My Reliability & Impact
        render_page_header(
            section="My Reliability & Impact",
            title=f"{ngo['name']} — Scorecard & Pickup History",
            subtitle="Transparent reliability statistics used by SurplusLink's ML matcher when prioritizing Mysuru surplus alerts.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        render_kpi_grid(
            [
                {"label": "Meals Rescued", "value": f"{data['meals_rescued']:,}", "sub": f"{data['deliveries_completed']} pickups · {data['food_rescued_kg']:,.1f} kg"},
                {
                    "label": "Smoothed Acceptance",
                    "value": f"{ngo['smoothed_acceptance_rate'] * 100:.0f}%",
                    "sub": f"{ngo['accepted_count']} accepted / {ngo['total_decided']} decided",
                    "tone": "positive" if ngo["smoothed_acceptance_rate"] >= 0.70 else "warn",
                },
                {"label": "Avg Reply Time", "value": f"{ngo['avg_reply_minutes']:.1f} min", "sub": "Faster replies rank higher"},
                {
                    "label": "Cancels / No-Shows",
                    "value": f"{ngo.get('no_show_cancel_count', 0)}",
                    "sub": "Donor rescinds excluded",
                    "tone": "warn" if ngo.get("no_show_cancel_count", 0) > 0 else "positive",
                },
            ]
        )

        render_callout(
            f"**Registration ID:** {ngo.get('registration_id', 'N/A')} · **Status:** {data['verification_status'].upper()} · "
            f"**Documents:** {ngo.get('documents_note', 'Verified')} · **Distance from Hub:** {ngo['distance_km']:.1f} km · **Capacity:** {ngo['capacity']} meals.",
            kind="success" if data["is_verified"] else "warn",
            title="Organization Compliance Profile",
        )

        st.markdown('<div class="sl-section-title">Recent Offer & Pickup History</div>', unsafe_allow_html=True)
        if not data["recent_history"]:
            render_callout("No historical offers recorded for this organization yet.", kind="info")
        else:
            hist_rows = [
                {
                    "Date": h["created_at"][:16].replace("T", " "),
                    "Batch": f"#{h['listing_id']}",
                    "Donor Kitchen": h["donor_name"],
                    "Food Item": h["food_item"],
                    "Meals": h["quantity"],
                    "Round": "Broadcast" if h["is_broadcast"] else f"Priority #{h['escalated_rank']}",
                    "Your Outcome": h["offer_status"].replace("_", " ").title(),
                    "Reply (min)": f"{h['reply_minutes']:.1f}" if h["reply_minutes"] is not None else "Pending",
                    "Notes": h.get("cancel_reason") or "—",
                }
                for h in data["recent_history"]
            ]
            st.dataframe(pd.DataFrame(hist_rows), use_container_width=True, hide_index=True)

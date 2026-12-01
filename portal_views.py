"""Role-focused Donor, NGO, Volunteer Driver, and Admin NGO Management views for SurplusLink Mysuru."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

import streamlit as st

from db import (
    DEFAULT_DB_PATH,
    FSSAI_ALLERGENS,
    FSSAI_STORAGE_MODES,
    LARGE_ORDER_SPLIT_THRESHOLD,
    MYSURU_NEIGHBORHOOD_OPTIONS,
    NON_PERISHABLE_STORAGE_MODES,
    PICKUP_WINDOW_MINUTES,
    assign_pickup_driver,
    broadcast_to_remaining_drivers,
    build_audit_csv,
    build_fssai_handover_certificate_html,
    build_whatsapp_dispatch_url,
    create_ngo_with_account,
    create_priority_driver_offer,
    escalate_offer,
    format_allergen_display,
    get_donor_summary,
    get_driver_portal_data,
    get_impact_leaderboards,
    get_map_overlay_data,
    get_ngo_portal_data,
    get_ngo_stats,
    get_pending_signups,
    get_volunteer_driver_statuses,
    handle_claimed_pickup_failure,
    mark_delivered,
    normalize_allergens,
    opt_in_open_pickup_driver,
    plan_multi_ngo_split,
    release_pickup_driver,
    rescind_listing_by_donor,
    resolve_mysuru_coords,
    respond_to_driver_offer,
    respond_to_offer,
    review_pending_signup,
    set_ngo_verification_status,
    update_ngo_profile,
)
from intake_ai import (
    HINDI_SAMPLE_NOTE,
    KANNADA_SAMPLE_NOTE,
    estimate_portions_from_input,
    get_openrouter_status,
    infer_allergens_from_food,
    parse_surplus_intake,
    suggest_expiry_window,
    transcribe_voice_intake,
    validate_food_name_and_suggest,
)
from ml_engine import rank_drivers_with_ml
from osm_map import render_mysuru_osm_map
from ui_theme import (
    render_browser_voice_dictation_widget,
    render_callout,
    render_kpi_grid,
    render_page_header,
    render_styled_table,
    render_whatsapp_link_button,
)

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

DRIVER_NAV_SECTIONS = (
    "Available Pickups",
    "My Active Pickup",
    "My Delivery History",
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


def _queue_nav(state_key: str, target_section: str) -> None:
    """Safely navigate to another section before sidebar widgets render on the next rerun."""
    st.session_state["pending_nav_update"] = (state_key, target_section)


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


def _build_transport_options(quantity: int, listing_id: int, current_assigned: str | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    """Return transport dropdown options filtered by vehicle capacity and live busy status."""
    driver_statuses = get_volunteer_driver_statuses(
        quantity=quantity,
        exclude_listing_id=listing_id,
        db_path=DEFAULT_DB_PATH,
    )
    options = ["NGO Own Vehicle"]
    for d in driver_statuses:
        if d["eligible"]:
            options.append(d["option_label"])
    if current_assigned and current_assigned not in options:
        options.insert(0, current_assigned)
    return options, driver_statuses


def _format_storage_temp(storage_mode: str | None, temperature_c: float | None) -> str:
    mode = storage_mode or "Hot Held (>60°C)"
    if temperature_c is not None:
        return f"{mode} · {float(temperature_c):.1f}°C"
    return mode


def _parse_optional_temp(raw_temp: str) -> tuple[bool, float | None, str]:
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


def _allergen_table_cell(allergens: Any, allergen_notes: str | None = None) -> str:
    return format_allergen_display(allergens, allergen_notes, empty_label="None")


def _render_allergen_banner(allergens: Any, allergen_notes: str | None = None, prefix_label: str = "") -> None:
    allergen_csv, clean_note = normalize_allergens(allergens, allergen_notes)
    if not allergen_csv and not clean_note:
        return
    parts: list[str] = []
    if allergen_csv:
        parts.append(f"**Contains:** {allergen_csv}")
    if clean_note:
        parts.append(f"**Kitchen / Cross-Contact Note:** {clean_note}")
    lead = f"{prefix_label} " if prefix_label else ""
    render_callout(
        f"{lead}" + " · ".join(parts),
        kind="warn",
        title="Allergen Warning (Informational)",
    )


CONTAINER_PRESET_OPTIONS = (
    "Auto-detect from photo / description",
    "Full Catering Steel Tray (GN 1/1 · ~28 portions each)",
    "Half Catering Steel Tray (GN 1/2 · ~14 portions each)",
    "Large Biryani Handi / Degchi (~45 portions each)",
    "Medium Steel Vessel / Patila (~22 portions each)",
    "Individual Meal Boxes (1 portion each)",
    "10 kg Dry Ration Sacks (~25 meal equivalents each)",
)


def render_surplus_composer(
    *,
    prefix: str,
    default_donor_name: str,
    default_location: str,
    current_radius: float,
    post_and_match_fn: Callable[..., tuple[bool, str, int | None]],
    donor_options: list[str] | None = None,
    redirect_nav_key: str | None = None,
    redirect_section: str | None = None,
    theme_mode: str | None = None,
) -> None:
    """Unified surplus intake composer for Donor & Admin portals.

    Includes: Kannada/Hindi/English voice-to-text, photo/container portion estimation,
    Perishable vs. Non-Perishable selector, strict gibberish food-name blocker
    with 3 clickable AI suggestions, AI-suggested expiry window with explicit
    user approval, and interactive Multi-NGO split preview & allocation overrides.
    """
    k_note = f"{prefix}_note"
    k_food = f"{prefix}_food_name"
    k_qty = f"{prefix}_qty"
    k_veg = f"{prefix}_is_veg"
    k_diet_sel = f"{prefix}_diet_sel"
    k_perish = f"{prefix}_perishability"
    k_safe = f"{prefix}_safe_hours"
    k_pmin = f"{prefix}_portion_min"
    k_pmax = f"{prefix}_portion_max"
    k_pnote = f"{prefix}_portion_note"
    k_status = f"{prefix}_ai_status"
    k_expiry_ok = f"{prefix}_expiry_approved"
    k_donor_loc = f"{prefix}_pickup_loc"
    k_enable_split = f"{prefix}_enable_split"
    k_split_auto_prev = f"{prefix}_split_auto_prev"
    k_allergens = f"{prefix}_allergens"
    k_allergen_notes = f"{prefix}_allergen_notes"

    # Initialize scoped composer session keys once
    if k_note not in st.session_state:
        st.session_state[k_note] = ""
    if k_food not in st.session_state:
        st.session_state[k_food] = str(st.session_state.get("ai_food_name", "Vegetable Pulao & Kurma"))
    if k_qty not in st.session_state:
        st.session_state[k_qty] = int(st.session_state.get("ai_quantity", 50))
    if k_veg not in st.session_state:
        st.session_state[k_veg] = bool(st.session_state.get("ai_is_veg", True))
    if k_diet_sel not in st.session_state:
        st.session_state[k_diet_sel] = "Vegetarian" if st.session_state[k_veg] else "Non-Vegetarian"
    if k_perish not in st.session_state:
        st.session_state[k_perish] = "perishable"
    if k_safe not in st.session_state:
        st.session_state[k_safe] = float(st.session_state.get("ai_safe_hours", 4.0))
    if k_pmin not in st.session_state:
        st.session_state[k_pmin] = None
    if k_pmax not in st.session_state:
        st.session_state[k_pmax] = None
    if k_pnote not in st.session_state:
        st.session_state[k_pnote] = ""
    if k_status not in st.session_state:
        st.session_state[k_status] = None
    if k_expiry_ok not in st.session_state:
        st.session_state[k_expiry_ok] = False
    if k_donor_loc not in st.session_state:
        st.session_state[k_donor_loc] = default_location
    if k_allergens not in st.session_state:
        st.session_state[k_allergens] = infer_allergens_from_food(st.session_state[k_food])[0]
    if k_allergen_notes not in st.session_state:
        st.session_state[k_allergen_notes] = ""

    # Apply any queued composer updates BEFORE Streamlit widgets instantiate (prevents StreamlitAPIException)
    pending_apply_key = f"{prefix}_pending_composer_apply"
    queued_updates = st.session_state.get(pending_apply_key)
    if isinstance(queued_updates, dict) and queued_updates:
        if "note" in queued_updates:
            st.session_state[k_note] = str(queued_updates["note"])
        if "food" in queued_updates:
            st.session_state[k_food] = str(queued_updates["food"])
        if "qty" in queued_updates:
            new_qty = max(5, min(600, int(queued_updates["qty"])))
            st.session_state[k_qty] = new_qty
            if new_qty > LARGE_ORDER_SPLIT_THRESHOLD:
                st.session_state[k_enable_split] = True
        if "is_veg" in queued_updates:
            new_veg = bool(queued_updates["is_veg"])
            st.session_state[k_veg] = new_veg
            st.session_state[k_diet_sel] = "Vegetarian" if new_veg else "Non-Vegetarian"
        if "perish" in queued_updates:
            st.session_state[k_perish] = (
                "non_perishable" if str(queued_updates["perish"]) == "non_perishable" else "perishable"
            )
        if "safe_hours" in queued_updates:
            st.session_state[k_safe] = float(queued_updates["safe_hours"])
        if "expiry_ok" in queued_updates:
            st.session_state[k_expiry_ok] = bool(queued_updates["expiry_ok"])
        if "enable_split" in queued_updates:
            st.session_state[k_enable_split] = bool(queued_updates["enable_split"])
        if "allergens" in queued_updates:
            st.session_state[k_allergens] = [
                a for a in (queued_updates.get("allergens") or []) if a in FSSAI_ALLERGENS
            ]
        if "allergen_notes" in queued_updates:
            st.session_state[k_allergen_notes] = str(queued_updates.get("allergen_notes") or "")
        st.session_state[pending_apply_key] = None

    pending_food_key = f"{prefix}_pending_food_fix"
    if st.session_state.get(pending_food_key):
        new_food_fix = str(st.session_state[pending_food_key])
        st.session_state[k_food] = new_food_fix
        st.session_state[k_allergens] = infer_allergens_from_food(new_food_fix)[0]
        st.session_state[pending_food_key] = None
        st.session_state[k_expiry_ok] = False

    pending_allergens_key = f"{prefix}_pending_allergens_apply"
    if isinstance(st.session_state.get(pending_allergens_key), list):
        merged = list(st.session_state[k_allergens])
        for a in st.session_state[pending_allergens_key]:
            if a in FSSAI_ALLERGENS and a not in merged:
                merged.append(a)
        st.session_state[k_allergens] = merged
        st.session_state[pending_allergens_key] = None

    pending_safe_key = f"{prefix}_pending_safe_apply"
    if st.session_state.get(pending_safe_key) is not None:
        st.session_state[k_safe] = float(st.session_state[pending_safe_key])
        st.session_state[pending_safe_key] = None
        st.session_state[k_expiry_ok] = True

    pending_qty_key = f"{prefix}_pending_qty_apply"
    if st.session_state.get(pending_qty_key) is not None:
        applied_qty = max(5, min(600, int(st.session_state[pending_qty_key])))
        st.session_state[k_qty] = applied_qty
        if applied_qty > LARGE_ORDER_SPLIT_THRESHOLD:
            st.session_state[k_enable_split] = True
        st.session_state[pending_qty_key] = None

    st.markdown(
        '<div class="sl-section-title">1. Voice, Multilingual Text &amp; Photo Portion Intake (English / Kannada / Hindi)</div>',
        unsafe_allow_html=True,
    )

    k_offline = f"{prefix}_offline_mode"
    mode_c1, mode_c2 = st.columns([2.2, 1.4])
    with mode_c1:
        offline_mode = st.toggle(
            "Offline / Local Mode (Zero Cloud API Calls — Instant Built-In Parser)",
            value=bool(st.session_state.get(k_offline, False)),
            key=k_offline,
            help="Skip external OpenRouter cloud calls completely and use instant built-in English/Kannada/Hindi parsing, validation, FSSAI expiry rules, and container portion math.",
        )
    or_status = get_openrouter_status()
    with mode_c2:
        if offline_mode:
            st.caption("Active Engine: Local Offline (English / Kannada / Hindi)")
        elif or_status["configured"]:
            fb_count = len(or_status.get("fallback_models") or [])
            if fb_count:
                st.caption(
                    f"Active Engine: OpenRouter ({or_status['model']} + {fb_count} backup{'s' if fb_count > 1 else ''}) -> Local Fallback"
                )
            else:
                st.caption(f"Active Engine: OpenRouter ({or_status['model']}) -> Local Fallback")
        else:
            st.caption("Active Engine: Local Offline Parser (OpenRouter key/model unset)")

    if not offline_mode and not or_status["configured"]:
        missing_parts = []
        if not or_status.get("api_key_configured"):
            missing_parts.append("OPENROUTER_API_KEY")
        if not or_status.get("model_configured"):
            missing_parts.append("OPENROUTER_MODEL")
        missing_str = " and ".join(missing_parts) or "OPENROUTER_API_KEY / OPENROUTER_MODEL"
        render_callout(
            f"Set **{missing_str}** in your environment or Streamlit Secrets to enable OpenRouter AI extraction & photo vision. "
            "Until set, the instant built-in keyword parser and manual editable form remain active.",
            kind="info",
            title="OpenRouter Cloud Intake Not Configured",
        )

    sm1, sm2, sm3, sm4 = st.columns(4)
    if sm1.button("Kannada Sample (ಕನ್ನಡ)", use_container_width=True, key=f"{prefix}_load_kn"):
        st.session_state[k_note] = KANNADA_SAMPLE_NOTE
        st.rerun()
    if sm2.button("Hindi Sample (हिन्दी)", use_container_width=True, key=f"{prefix}_load_hi"):
        st.session_state[k_note] = HINDI_SAMPLE_NOTE
        st.rerun()
    if sm3.button("300-Meal Multi-NGO Split", use_container_width=True, key=f"{prefix}_load_split"):
        st.session_state[k_note] = (
            "300 portions of wedding veg pulao and mysore pak ready now, hot held, safe for 4 hours"
        )
        st.rerun()
    if sm4.button("Non-Perishable Dry Ration", use_container_width=True, key=f"{prefix}_load_dry"):
        st.session_state[k_note] = (
            "120 meal packs of sealed basmati rice, toor dal, and dry biscuits in unopened cartons, safe 48 hours"
        )
        st.rerun()

    in_col, media_col = st.columns([1.6, 1.1])
    with in_col:
        st.caption("Primary Voice Intake — Live Browser Dictation via Web Speech API (English / Kannada / Hindi)")
        resolved_theme = (
            theme_mode
            or st.session_state.get("theme_mode")
            or str(st.session_state.get("theme_label", "light")).lower()
        )
        render_browser_voice_dictation_widget(
            theme_mode="dark" if resolved_theme == "dark" else "light",
        )
        donor_note = st.text_area(
            "Surplus Food Note (Paste Dictated Speech or Type in English, Kannada, or Hindi)",
            key=k_note,
            placeholder="Example: 45 boxes of veg pulao ready now, OR 4 full catering trays of bisi bele bath",
            height=96,
        )
        with st.expander("Parse Dictated Transcript or Recorded Audio", expanded=False):
            if hasattr(st, "audio_input"):
                audio_clip = st.audio_input(
                    "Record Voice Note (English / Kannada / Hindi)",
                    key=f"{prefix}_voice_in",
                )
                if audio_clip is not None:
                    if st.button(
                        "Parse Voice Note & Auto-Fill",
                        type="secondary",
                        use_container_width=True,
                        key=f"{prefix}_voice_btn",
                    ):
                        with st.spinner("Processing voice intake (Web Speech / OpenRouter -> Local)..."):
                            v_res = transcribe_voice_intake(
                                audio_bytes=audio_clip.getvalue(),
                                audio_mime=getattr(audio_clip, "type", "audio/wav") or "audio/wav",
                                fallback_text=donor_note,
                                offline_mode=offline_mode,
                            )
                        if v_res.get("ok"):
                            v_data = v_res.get("parsed") if isinstance(v_res.get("parsed"), dict) else v_res
                            v_allergens = list(v_data.get("allergens") or [])
                            v_all_notes = str(v_data.get("allergen_notes") or "")
                            st.session_state[pending_apply_key] = {
                                "note": v_res.get("transcript") or donor_note,
                                "food": str(v_data.get("food_name") or v_res.get("food_name") or st.session_state[k_food]),
                                "is_veg": bool(v_data.get("is_veg", True)),
                                "qty": max(5, min(600, int(v_data.get("quantity", 40)))),
                                "perish": str(v_data.get("perishability_type", "perishable")),
                                "safe_hours": float(v_data.get("safe_hours", 4.0)),
                                "allergens": v_allergens,
                                "allergen_notes": v_all_notes,
                                "expiry_ok": False,
                            }
                            all_msg = f" Allergens detected: {', '.join(v_allergens)}." if v_allergens else ""
                            st.session_state[k_status] = (
                                "success" if v_res.get("provider") == "openrouter" else "info",
                                f"{v_res['message']}{all_msg}",
                            )
                        else:
                            st.session_state[k_status] = ("warn", v_res.get("message", "Use Live Browser Dictation above for Kannada/English speech."))
                        st.rerun()
            else:
                st.caption("Use Live Browser Dictation (Web Speech API) or type in English, Kannada, or Hindi above.")

    with media_col:
        uploaded_photo = st.file_uploader(
            "Food / Vessel Photo (for AI Intake & Portion Estimation)",
            type=["jpg", "jpeg", "png", "webp"],
            key=f"{prefix}_photo_up",
        )
        container_choice = st.selectbox(
            "Container / Vessel Type (for Portion Estimator)",
            options=list(CONTAINER_PRESET_OPTIONS),
            key=f"{prefix}_container_preset",
        )
        vessel_count = st.number_input(
            "Vessel / Tray Count",
            min_value=1,
            max_value=60,
            value=2,
            step=1,
            key=f"{prefix}_vessel_cnt",
        )

    ai_b1, ai_b2 = st.columns(2)
    auto_fill_label = (
        "Auto-Fill Details (Offline Local Parser)"
        if offline_mode
        else "Auto-Fill Details (OpenRouter AI -> Local)"
    )
    if ai_b1.button(auto_fill_label, type="secondary", use_container_width=True, key=f"{prefix}_ai_parse_btn"):
        img_bytes = uploaded_photo.getvalue() if uploaded_photo is not None else None
        img_mime = uploaded_photo.type if uploaded_photo is not None else "image/jpeg"
        spinner_msg = (
            "Parsing surplus note with built-in offline parser..."
            if offline_mode
            else "Extracting surplus details (OpenRouter AI -> Local Parser)..."
        )
        with st.spinner(spinner_msg):
            parsed = parse_surplus_intake(
                text=donor_note,
                image_bytes=img_bytes,
                image_mime=img_mime or "image/jpeg",
                offline_mode=offline_mode,
            )
        if parsed["ok"]:
            p_allergens = list(parsed.get("allergens") or [])
            p_all_notes = str(parsed.get("allergen_notes") or "")
            st.session_state[pending_apply_key] = {
                "food": parsed["food_name"],
                "is_veg": bool(parsed["is_veg"]),
                "qty": max(5, min(600, int(parsed["quantity"]))),
                "perish": parsed.get("perishability_type", "perishable"),
                "safe_hours": float(parsed["safe_hours"]),
                "allergens": p_allergens,
                "allergen_notes": p_all_notes,
                "expiry_ok": False,
            }
            all_msg = f" Allergens detected: {', '.join(p_allergens)}." if p_allergens else ""
            st.session_state[k_status] = (
                "success" if parsed.get("provider") == "openrouter" else "info",
                f"{parsed['message']}{all_msg}",
            )
        else:
            st.session_state[k_status] = ("warn", parsed["message"])
        st.rerun()

    portion_btn_label = (
        "Estimate Portions (Offline Vessel Calc)"
        if offline_mode
        else "Estimate Portions from Photo / Containers"
    )
    if ai_b2.button(portion_btn_label, type="secondary", use_container_width=True, key=f"{prefix}_portion_btn"):
        img_bytes = uploaded_photo.getvalue() if uploaded_photo is not None else None
        img_mime = uploaded_photo.type if uploaded_photo is not None else "image/jpeg"
        hint_str = (
            ""
            if container_choice.startswith("Auto-detect")
            else f"{int(vessel_count)} x {container_choice}"
        )
        with st.spinner("Estimating portion count and min-max range..."):
            est = estimate_portions_from_input(
                text=donor_note or st.session_state[k_food],
                container_hint=hint_str,
                image_bytes=img_bytes,
                image_mime=img_mime or "image/jpeg",
                perishability_type=st.session_state[k_perish],
                offline_mode=offline_mode,
            )
        src_map = {
            "openrouter_vision": "OpenRouter Vision",
            "openrouter": "OpenRouter AI",
            "offline_mode": "Offline Vessel Math",
            "container_heuristic": "Local Vessel Math",
        }
        est_engine = src_map.get(str(est.get("source", "")), "Local Estimator")
        st.session_state[k_pmin] = int(est["min_portions"])
        st.session_state[k_pmax] = int(est["max_portions"])
        st.session_state[k_pnote] = (
            f"Est. **{est['estimated_portions']} portions** (range **{est['min_portions']}–{est['max_portions']}**, "
            f"confidence **{est['confidence']}** · {est_engine}) · {est['vessel_summary']} — {est['reasoning']}"
        )
        st.session_state[f"{prefix}_last_est_qty"] = int(est["estimated_portions"])
        st.rerun()

    if st.session_state.get(k_status):
        st_kind, st_msg = st.session_state[k_status]
        render_callout(st_msg, kind=st_kind)

    if st.session_state.get(k_pnote):
        est_c1, est_c2 = st.columns([3, 1.2])
        with est_c1:
            render_callout(st.session_state[k_pnote], kind="info", title="Portion Estimate")
        with est_c2:
            est_val = int(st.session_state.get(f"{prefix}_last_est_qty") or st.session_state[k_qty])
            if st.button(f"Apply {est_val} Portions", use_container_width=True, key=f"{prefix}_apply_est_qty"):
                st.session_state[pending_qty_key] = max(5, min(600, est_val))
                st.rerun()

    st.markdown("---")
    st.markdown(
        '<div class="sl-section-title">2. Category, Food Name Quality Gate &amp; AI Expiry Approval</div>',
        unsafe_allow_html=True,
    )

    perish_choice = st.radio(
        "Food Perishability Category",
        options=["perishable", "non_perishable"],
        format_func=lambda v: (
            "Perishable (Cooked / Fresh — Urgent Rescue Priority)"
            if v == "perishable"
            else "Non-Perishable (Packaged / Dry Goods — Flexible 24h–72h Window)"
        ),
        horizontal=True,
        key=k_perish,
    )
    is_non_perish = perish_choice == "non_perishable"

    if donor_options is not None:
        dc1, dc2 = st.columns(2)
        resolved_donor_name = dc1.selectbox("Donor Kitchen", options=donor_options, key=f"{prefix}_donor_sel")
        pickup_area = dc2.text_input("Pickup Address / Area (Mysuru)", key=k_donor_loc)
    else:
        resolved_donor_name = default_donor_name
        pickup_area = st.text_input("Pickup Address / Area (Mysuru)", key=k_donor_loc)

    fc1, fc2, fc3 = st.columns([2.2, 1, 1])
    food_item_val = fc1.text_input(
        "Food Item Name (Validated against gibberish)",
        key=k_food,
        placeholder="e.g., Bisi Bele Bath or Sealed Basmati Rice Packs",
    )
    quantity_val = int(
        fc2.number_input(
            "Portions (Meals)",
            min_value=5,
            max_value=600,
            step=5,
            key=k_qty,
        )
    )
    diet_label = fc3.selectbox(
        "Diet Type",
        options=["Vegetarian", "Non-Vegetarian"],
        key=k_diet_sel,
    )
    is_veg_val = diet_label == "Vegetarian"
    st.session_state[k_veg] = is_veg_val

    # Strict gibberish food-name gate + 3 clickable AI suggestions
    val_cache_key = f"{prefix}_food_val_cache"
    val_sig = f"{food_item_val.strip().lower()}|{perish_choice}|{int(offline_mode)}"
    cached_val = st.session_state.get(val_cache_key)
    if cached_val is None or cached_val.get("_sig") != val_sig:
        validation_res = validate_food_name_and_suggest(
            food_item_val,
            perishability_type=perish_choice,
            offline_mode=offline_mode,
        )
        validation_res["_sig"] = val_sig
        st.session_state[val_cache_key] = validation_res
    else:
        validation_res = cached_val

    food_name_valid = bool(validation_res.get("is_valid"))
    if not food_name_valid:
        render_callout(
            f"**{validation_res.get('reason', 'Enter a recognizable food item name.')}** "
            "Posting is blocked until you choose one of the valid suggestions below or edit the name.",
            kind="danger",
            title="Food Name Blocked (Gibberish / Non-Food Check)",
        )
        sugg_list = list(validation_res.get("suggestions") or [])[:3]
        if sugg_list:
            sg_cols = st.columns(len(sugg_list))
            for idx, suggestion in enumerate(sugg_list):
                if sg_cols[idx].button(
                    f"Use: {suggestion}",
                    key=f"{prefix}_sugg_{idx}_{abs(hash(val_sig)) % 10000}",
                    use_container_width=True,
                ):
                    st.session_state[pending_food_key] = suggestion
                    st.rerun()

    # Storage mode & temperature controls adapt cleanly to Perishable vs Non-Perishable
    if is_non_perish:
        storage_options = list(NON_PERISHABLE_STORAGE_MODES)
        storage_mode_val = st.selectbox(
            "Packaged / Dry Goods Storage Condition",
            options=storage_options,
            index=0,
            key=f"{prefix}_storage_dry",
        )
        parsed_temp_val: float | None = None
        temp_valid = True
        temp_err = ""
        hours_since_cooked_val = 0.0
    else:
        storage_options = list(FSSAI_STORAGE_MODES)
        sc1, sc2, sc3 = st.columns([1.4, 1, 1])
        storage_mode_val = sc1.selectbox(
            "FSSAI Storage / Holding Mode",
            options=storage_options,
            index=0,
            key=f"{prefix}_storage_fresh",
        )
        temp_raw = sc2.text_input(
            "Measured Temp °C (Optional)",
            placeholder="e.g. 68 Hot / 4 Chilled",
            key=f"{prefix}_temp_in",
        )
        hours_since_cooked_val = float(
            sc3.slider(
                "Hours Since Cooked",
                min_value=0.0,
                max_value=6.0,
                value=0.5,
                step=0.5,
                key=f"{prefix}_hrs_cooked",
            )
        )
        temp_valid, parsed_temp_val, temp_err = _parse_optional_temp(temp_raw)

    # FSSAI / Indian Food Allergen Disclosure (Multiselect + Custom Notes + Dish Hint)
    al_col1, al_col2 = st.columns([1.45, 1])
    selected_allergens = al_col1.multiselect(
        "Allergens Present (FSSAI / Indian Staples — Informational Warnings)",
        options=list(FSSAI_ALLERGENS),
        key=k_allergens,
        help="Select all allergens contained in this batch. Leave empty if verified free of these major allergens.",
    )
    allergen_notes_val = al_col2.text_input(
        "Custom Allergen / Cross-Contamination Notes (Optional)",
        key=k_allergen_notes,
        placeholder="e.g., Shared cashew kitchen, contains coconut/hing",
    )

    inferred_for_dish, _ = infer_allergens_from_food(food_item_val, donor_note)
    missing_suggested_allergens = [a for a in inferred_for_dish if a not in selected_allergens]
    if missing_suggested_allergens:
        hint_c1, hint_c2 = st.columns([2.5, 1.2])
        with hint_c1:
            render_callout(
                f"Based on **{food_item_val.strip() or 'your dish'}**, consider disclosing: **{', '.join(missing_suggested_allergens)}**.",
                kind="warn",
                title="Suggested Allergen Check",
            )
        with hint_c2:
            if st.button(
                f"Add {', '.join(missing_suggested_allergens)}",
                use_container_width=True,
                key=f"{prefix}_add_suggested_allergens",
            ):
                st.session_state[pending_allergens_key] = missing_suggested_allergens
                st.rerun()
    elif not selected_allergens and not allergen_notes_val.strip():
        st.caption(
            "No major allergens selected — NGOs and volunteer drivers will see 'None declared' on dispatch alerts and FSSAI logs."
        )

    # AI-suggested expiry window + explicit user approval
    exp_cache_key = f"{prefix}_expiry_cache"
    exp_sig = f"{food_item_val.strip().lower()}|{perish_choice}|{storage_mode_val}|{is_veg_val}"
    cached_exp = st.session_state.get(exp_cache_key)
    if cached_exp is None or cached_exp.get("_sig") != exp_sig:
        expiry_advice = suggest_expiry_window(
            food_name=food_item_val,
            perishability_type=perish_choice,
            storage_mode=storage_mode_val,
            is_veg=is_veg_val,
            offline_mode=offline_mode,
        )
        expiry_advice["_sig"] = exp_sig
        st.session_state[exp_cache_key] = expiry_advice
    else:
        expiry_advice = cached_exp

    rec_hours = float(expiry_advice.get("recommended_hours", expiry_advice.get("suggested_hours", 4.0)))
    min_h = 12.0 if is_non_perish else 1.0
    max_h = 72.0 if is_non_perish else 8.0
    step_h = 6.0 if is_non_perish else 0.5
    if float(st.session_state[k_safe]) < min_h or float(st.session_state[k_safe]) > max_h:
        st.session_state[k_safe] = rec_hours

    exp_src_label = {
        "openrouter": "OpenRouter AI",
        "fssai_rule_advisor": "FSSAI Rule Advisor",
    }.get(str(expiry_advice.get("source", "")), "FSSAI Rule Advisor")

    ea1, ea2 = st.columns([2.4, 1.3])
    with ea1:
        render_callout(
            f"Recommended safe window: **{rec_hours:g} hours** "
            f"(range {expiry_advice['min_hours']:g}–{expiry_advice['max_hours']:g}h · {exp_src_label}). "
            f"{expiry_advice['rationale']}",
            kind="info",
            title="AI & FSSAI Expiry Advisor",
        )
    with ea2:
        if st.button(
            f"Approve & Use {rec_hours:g}h",
            type="secondary",
            use_container_width=True,
            key=f"{prefix}_apply_expiry",
        ):
            st.session_state[pending_safe_key] = rec_hours
            st.rerun()
        if not offline_mode:
            if st.button(
                "Refine with AI (OpenRouter)",
                use_container_width=True,
                key=f"{prefix}_refine_expiry_ai",
            ):
                with st.spinner("Refining expiry window with OpenRouter AI..."):
                    ai_exp = suggest_expiry_window(
                        food_name=food_item_val,
                        perishability_type=perish_choice,
                        storage_mode=storage_mode_val,
                        is_veg=is_veg_val,
                        use_ai=True,
                        offline_mode=offline_mode,
                    )
                ai_exp["_sig"] = exp_sig
                st.session_state[exp_cache_key] = ai_exp
                if ai_exp.get("provider") == "openrouter":
                    st.session_state[k_status] = (
                        "success",
                        f"Expiry window refined via OpenRouter AI ({ai_exp['recommended_hours']:g}h).",
                    )
                else:
                    fb = ai_exp.get("fallback_reason") or "openrouter_unconfigured"
                    st.session_state[k_status] = (
                        "info",
                        f"AI expiry refinement fell back to FSSAI rules ({fb.replace('_', ' ')}): {ai_exp['recommended_hours']:g}h recommended.",
                    )
                st.rerun()

    safe_hours_val = float(
        st.slider(
            "Safe-to-Eat / Collection Window (hours)" if not is_non_perish else "Flexible Collection Window (hours)",
            min_value=min_h,
            max_value=max_h,
            step=step_h,
            key=k_safe,
        )
    )
    expiry_approved_val = st.checkbox(
        f"I approve the **{safe_hours_val:g}-hour** safe expiry window (AI-suggested {rec_hours:g}h, reviewed by me).",
        key=k_expiry_ok,
    )

    # Interactive Multi-NGO Split Preview & Manual Override
    st.markdown(
        '<div class="sl-section-title">3. Dispatch Plan &amp; Multi-NGO Split Allocation</div>',
        unsafe_allow_html=True,
    )
    d_lat, d_lng = resolve_mysuru_coords(pickup_area.strip() or default_location)
    split_preview = plan_multi_ngo_split(
        quantity=quantity_val,
        is_veg=is_veg_val,
        donor_lat=d_lat,
        donor_lng=d_lng,
        max_distance_km=current_radius,
        perishability_type=perish_choice,
        force_split=False,
        db_path=DEFAULT_DB_PATH,
    )
    should_recommend_split = bool(split_preview.get("recommended")) or quantity_val > LARGE_ORDER_SPLIT_THRESHOLD
    prev_auto_split = st.session_state.get(k_split_auto_prev)
    if k_enable_split not in st.session_state:
        st.session_state[k_enable_split] = should_recommend_split
    elif should_recommend_split and prev_auto_split is False:
        st.session_state[k_enable_split] = True
    st.session_state[k_split_auto_prev] = should_recommend_split

    use_multi_split = st.checkbox(
        f"Split this batch across multiple verified Mysuru NGOs "
        f"(auto-recommended above {LARGE_ORDER_SPLIT_THRESHOLD} portions or single-NGO capacity)",
        key=k_enable_split,
    )

    custom_splits_payload: list[dict[str, int]] | None = None
    split_sum_valid = True
    if use_multi_split:
        forced_plan = plan_multi_ngo_split(
            quantity=quantity_val,
            is_veg=is_veg_val,
            donor_lat=d_lat,
            donor_lng=d_lng,
            max_distance_km=current_radius,
            perishability_type=perish_choice,
            force_split=True,
            db_path=DEFAULT_DB_PATH,
        )
        allocs = forced_plan.get("allocations", [])
        if len(allocs) >= 2:
            split_reason_txt = forced_plan.get(
                "reason",
                f"Prepared a multi-NGO split across {len(allocs)} verified Mysuru NGOs ({quantity_val} portions total).",
            )
            render_callout(
                f"{split_reason_txt} Adjust any partner's portions below if you want a custom split.",
                kind="info",
                title="Interactive Multi-NGO Split Preview",
            )
            edited_splits: list[dict[str, int]] = []
            sp_cols = st.columns(min(3, len(allocs)))
            for idx, alloc in enumerate(allocs):
                col = sp_cols[idx % len(sp_cols)]
                raw_cap = alloc.get("max_assignable", alloc.get("max_capacity", quantity_val))
                max_for_ngo = max(int(alloc["quantity"]), min(quantity_val, int(raw_cap)))
                val_q = int(
                    col.number_input(
                        f"{alloc['ngo_name']} (~{alloc['distance_km']:.1f} km · max {max_for_ngo})",
                        min_value=0,
                        max_value=quantity_val,
                        value=int(alloc["quantity"]),
                        step=5,
                        key=f"{prefix}_split_qty_{alloc['ngo_id']}_{quantity_val}_{len(allocs)}",
                    )
                )
                if val_q > 0:
                    edited_splits.append({"ngo_id": int(alloc["ngo_id"]), "quantity": val_q})
            split_total = sum(s["quantity"] for s in edited_splits)
            if split_total != quantity_val:
                split_sum_valid = False
                render_callout(
                    f"Custom split total is **{split_total} portions**, which must equal your batch total of **{quantity_val} portions**.",
                    kind="warn",
                    title="Adjust Split Quantities",
                )
            elif len(edited_splits) >= 2:
                custom_splits_payload = edited_splits
        else:
            st.caption("Fewer than 2 eligible verified NGOs are available in the active radius; will dispatch to the top ranked NGO.")

    fssai_label = (
        "Safety Attestation: Packaged / dry items are sealed, undamaged, within best-before date, and fit for distribution."
        if is_non_perish
        else "FSSAI Safety Attestation: Food was prepared hygienically today, kept covered at safe temperature, and is fit for consumption."
    )
    fssai_ok = st.checkbox(fssai_label, value=True, key=f"{prefix}_fssai_chk")

    submit_disabled = (not food_name_valid) or (not expiry_approved_val) or (not split_sum_valid)
    if submit_disabled:
        reasons = []
        if not food_name_valid:
            reasons.append("select a valid food item name")
        if not expiry_approved_val:
            reasons.append("approve the AI-suggested expiry window")
        if not split_sum_valid:
            reasons.append("match multi-NGO split totals to batch quantity")
        st.caption("Complete before posting: " + "; ".join(reasons) + ".")

    if st.button(
        "Verify Safety & Dispatch Surplus",
        type="primary",
        use_container_width=True,
        disabled=submit_disabled,
        key=f"{prefix}_submit_dispatch",
    ):
        final_check = validate_food_name_and_suggest(
            food_item_val,
            perishability_type=perish_choice,
            offline_mode=offline_mode,
        )
        if not final_check.get("is_valid"):
            render_callout(final_check.get("reason", "Invalid food name."), kind="danger", title="Food Name Blocked")
        elif not expiry_approved_val:
            render_callout("Approve the safe expiry window before posting.", kind="warn", title="Expiry Approval Required")
        elif not temp_valid:
            render_callout(temp_err, kind="danger", title="Invalid Temperature Reading")
        else:
            ok, msg, lid = post_and_match_fn(
                donor_name=resolved_donor_name,
                location=pickup_area.strip() or default_location,
                food_item=food_item_val.strip(),
                quantity=quantity_val,
                is_veg=is_veg_val,
                safe_hours=safe_hours_val,
                hours_since_cooked=hours_since_cooked_val,
                fssai_confirmed=bool(fssai_ok),
                storage_mode=storage_mode_val,
                temperature_c=parsed_temp_val,
                perishability_type=perish_choice,
                ai_suggested_expiry_hours=rec_hours,
                expiry_approved=bool(expiry_approved_val),
                portion_estimate_min=st.session_state.get(k_pmin),
                portion_estimate_max=st.session_state.get(k_pmax),
                portion_estimate_note=st.session_state.get(k_pnote) or None,
                allergens=selected_allergens,
                allergen_notes=allergen_notes_val.strip() or None,
                auto_split=bool(use_multi_split),
                custom_splits=custom_splits_payload,
            )
            if ok and lid is not None:
                st.session_state["last_feedback"] = ("success", msg)
                if redirect_nav_key and redirect_section:
                    _queue_nav(redirect_nav_key, redirect_section)
                    st.rerun()
                else:
                    render_callout(msg, kind="success")
            else:
                render_callout(msg, kind="danger", title="Listing Refused")


# =============================================================================
# DONOR PORTAL
# =============================================================================
def render_donor_portal(
    donor_name: str,
    donor_location: str,
    section: str,
    current_radius: float,
    header_ctx: str,
    post_and_match_fn: Callable[..., tuple[bool, str, int | None]],
    theme_mode: str = "light",
) -> None:
    """Render the Donor Portal scoped exclusively to the signed-in Mysuru kitchen/caterer."""
    summary = get_donor_summary(donor_name=donor_name, db_path=DEFAULT_DB_PATH)
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · Donor ({donor_name})"

    if section == "My Kitchen Overview":
        render_page_header(
            section="My Kitchen Overview",
            title=donor_name,
            subtitle=f"Surplus food donation impact, live OpenStreetMap coverage, and FSSAI safety tracking for {donor_location}.",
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
        c1.button(
            "Post Surplus Batch Now",
            type="primary",
            use_container_width=True,
            on_click=_queue_nav,
            args=("donor_nav_section", "Post Surplus"),
        )
        c2.button(
            "Manage Active Dispatches",
            use_container_width=True,
            on_click=_queue_nav,
            args=("donor_nav_section", "Active Dispatches"),
        )

        st.markdown('<div class="sl-section-title">Mysuru Nearby NGO Coverage (OpenStreetMap)</div>', unsafe_allow_html=True)
        d_lat, d_lng = resolve_mysuru_coords(donor_location)
        overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
        kitchen_pin = [
            {
                "name": donor_name,
                "location": donor_location,
                "latitude": d_lat,
                "longitude": d_lng,
                "active_count": summary["active_batches"],
                "delivered_meals": summary["meals_delivered"],
            }
        ]
        kitchen_routes = [r for r in overlay["active_routes"] if r["donor_name"] == donor_name]
        render_mysuru_osm_map(
            center_lat=d_lat,
            center_lng=d_lng,
            radius_km=current_radius,
            ngos=overlay["ngos"],
            kitchens=kitchen_pin,
            routes=kitchen_routes,
            theme_mode=theme_mode,
            height_px=390,
            focus_label=f"{donor_name} ({donor_location})",
        )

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
                    stage = f"Claimed by {item['accepted_offer']['ngo_name']} ({item['accepted_offer']['distance_km']:.1f} km)"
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
                        "ID": f"#{item['id']}" + (f" ({item['split_label']})" if item.get("split_label") else ""),
                        "Food Item": item["food_item"],
                        "Portions": item["quantity"],
                        "Diet": "Veg" if item["is_veg"] else "Non-Veg",
                        "Allergens": _allergen_table_cell(item.get("allergens"), item.get("allergen_notes")),
                        "Storage & Temp": _format_storage_temp(item.get("storage_mode"), item.get("temperature_c")),
                        "Status": ("URGENT · " if item.get("urgency_broadcast") else "") + stage,
                        "Pickup Limit": pickup_str,
                        "Safe Window": safe_label,
                    }
                )
            render_styled_table(rows)

        st.markdown('<div class="sl-section-title">Mysuru Top Donor Kitchens Leaderboard</div>', unsafe_allow_html=True)
        leaderboards = get_impact_leaderboards(db_path=DEFAULT_DB_PATH)
        if leaderboards["top_donors"]:
            render_styled_table(leaderboards["top_donors"])
        else:
            st.caption("Complete a food rescue delivery to appear on the Mysuru Donor Impact Leaderboard.")

    elif section == "Post Surplus":
        render_page_header(
            section="Post Surplus",
            title="Post Surplus Food (Cooked or Non-Perishable)",
            subtitle=f"Posting as {donor_name} ({donor_location}). Includes Kannada/English voice intake, photo portion estimation, gibberish blocker, AI expiry approval, and interactive multi-NGO split.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )

        st.markdown('<div class="sl-section-title">One-Tap Repeat Batches</div>', unsafe_allow_html=True)
        q1, q2, q3 = st.columns(3)
        quick_res: tuple[bool, str] | None = None
        if q1.button("50 Veg Pulao & Kurma (4h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(
                donor_name,
                donor_location,
                "Vegetable Pulao & Kurma",
                50,
                True,
                4.0,
                allergens=["Dairy / Milk", "Tree Nuts"],
            )
            quick_res = (ok, msg)
        if q2.button("45 Bisi Bele Bath (4h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(
                donor_name,
                donor_location,
                "Bisi Bele Bath",
                45,
                True,
                4.0,
                allergens=["Mustard"],
            )
            quick_res = (ok, msg)
        if q3.button("80 Sealed Dry Ration Packs (48h)", use_container_width=True):
            ok, msg, _ = post_and_match_fn(
                donor_name,
                donor_location,
                "Sealed Rice & Toor Dal Dry Ration Packs",
                80,
                True,
                48.0,
                storage_mode="Sealed Dry Goods (Ambient)",
                perishability_type="non_perishable",
                allergens=[],
            )
            quick_res = (ok, msg)

        if quick_res is not None:
            render_callout(quick_res[1], kind="success" if quick_res[0] else "danger")

        st.markdown("---")
        render_surplus_composer(
            prefix="donor_cmp",
            default_donor_name=donor_name,
            default_location=donor_location,
            current_radius=current_radius,
            post_and_match_fn=post_and_match_fn,
            donor_options=None,
            redirect_nav_key="donor_nav_section",
            redirect_section="Active Dispatches",
            theme_mode=theme_mode,
        )

    elif section == "Active Dispatches":
        render_page_header(
            section="Active Dispatches",
            title="Live Pickup Tracking & Handover PIN Verification",
            subtitle=f"Monitor incoming NGO responses for {donor_name}, verify the 4-digit Pickup Handover PIN on arrival, report no-shows, or rescind before collection.",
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
            st.button(
                "Post a Surplus Batch",
                type="primary",
                on_click=_queue_nav,
                args=("donor_nav_section", "Post Surplus"),
            )
            return

        for item in active_items:
            lid = int(item["id"])
            safe_dt = datetime.fromisoformat(item["safe_until"])
            mins_left, safe_label = _format_remaining(safe_dt, now)
            accepted = item["accepted_offer"]
            pending_p = item["pending_priority"]
            pending_b = item["pending_broadcasts"]

            split_suffix = f" · {item['split_label']}" if item.get("split_label") else ""
            urgent_suffix = " · URGENT AUTO-BROADCAST" if item.get("urgency_broadcast") else ""
            temp_sub = _format_storage_temp(item.get("storage_mode"), item.get("temperature_c"))
            st.markdown(
                f'<div class="sl-section-title">Batch #{lid}{split_suffix} · {item["food_item"]} ({item["quantity"]} meals · {"Veg" if item["is_veg"] else "Non-Veg"}){urgent_suffix}</div>',
                unsafe_allow_html=True,
            )
            _render_allergen_banner(item.get("allergens"), item.get("allergen_notes"))

            if item["status"] == "claimed" and accepted:
                p_dl = datetime.fromisoformat(item["pickup_deadline"]) if item.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                p_mins, p_label = _format_window_countdown(p_dl, now, "00:00 (Overdue)")
                render_kpi_grid(
                    [
                        {"label": "Claimed By NGO", "value": accepted["ngo_name"], "sub": f"~{accepted['distance_km']:.1f} km road distance"},
                        {"label": "Pickup Deadline", "value": p_label, "sub": f"{PICKUP_WINDOW_MINUTES}-min collection limit", "tone": "warn" if p_mins <= 10 else "positive"},
                        {"label": "Safe-Until Window", "value": safe_label, "sub": temp_sub, "tone": "warn" if mins_left <= 60 else "positive"},
                        {"label": "Assigned Transport", "value": "Assigned" if item.get("assigned_driver") else "Awaiting", "sub": item.get("assigned_driver") or ("Own vehicle" if accepted["has_vehicle"] else "Volunteer needed")},
                    ]
                )

                needs_vol = not bool(accepted["has_vehicle"])
                pending_drv = item.get("pending_driver_offer")
                pending_drv_b = item.get("pending_driver_broadcasts") or []
                if not item.get("assigned_driver"):
                    if pending_drv:
                        render_callout(
                            f"Opt-in Priority Offer #{pending_drv['escalated_rank']} "
                            f"is currently open to **{pending_drv['driver_name']}** (~{float(pending_drv.get('distance_km') or 0.0):.1f} km).",
                            kind="info",
                            title="Awaiting Volunteer Driver Opt-In",
                        )
                    elif pending_drv_b:
                        render_callout(
                            f"Pickup offer is broadcast to **{len(pending_drv_b)}** eligible volunteer driver(s).",
                            kind="warn",
                            title="Broadcast Volunteer Driver Pool",
                        )

                if item.get("assigned_driver"):
                    vol_opts = [item["assigned_driver"], "NGO Own Vehicle"]
                elif needs_vol:
                    vol_opts = ["Awaiting Volunteer Driver Accept", "NGO Own Vehicle"]
                else:
                    vol_opts = ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"]

                t_col, pin_col = st.columns([2, 1])
                chosen_driver = t_col.selectbox(
                    "Pickup Transport Status",
                    options=vol_opts,
                    index=0,
                    key=f"donor_drv_{lid}",
                )
                entered_pin = pin_col.text_input(
                    "4-Digit Pickup Handover PIN",
                    max_chars=4,
                    placeholder="Ask arriving NGO/driver",
                    key=f"donor_pin_{lid}",
                )
                donor_proof_photo = st.file_uploader(
                    "Optional Doorstep Handover Photo Proof (JPEG/PNG/WebP, max 2 MB)",
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"donor_deliv_photo_{lid}",
                )
                if item.get("handover_pin"):
                    st.caption(
                        f"Handover security: verify the 4-digit PIN held by {accepted['ngo_name']} or the volunteer driver "
                        f"(demo PIN for live walkthrough: {item['handover_pin']})."
                    )

                d_col1, d_col2 = st.columns(2)
                if d_col1.button("Verify PIN & Confirm Pickup Delivered", key=f"donor_deliver_{lid}", type="primary", use_container_width=True):
                    if chosen_driver == "Awaiting Volunteer Driver Accept":
                        render_callout(
                            "Wait for a volunteer driver to accept the offer, or switch Pickup Transport Status to 'NGO Own Vehicle' before confirming delivery.",
                            kind="warn",
                            title="Awaiting Volunteer Driver Opt-In",
                        )
                    else:
                        try:
                            p_bytes = donor_proof_photo.getvalue() if donor_proof_photo is not None else None
                            p_name = donor_proof_photo.name if donor_proof_photo is not None else None
                            p_mime = donor_proof_photo.type if donor_proof_photo is not None else None
                            mark_delivered(
                                lid,
                                assigned_driver=chosen_driver,
                                handover_pin=entered_pin,
                                require_pin=True,
                                delivery_photo_bytes=p_bytes,
                                delivery_photo_name=p_name,
                                delivery_photo_mime=p_mime,
                                db_path=DEFAULT_DB_PATH,
                            )
                            photo_note = " with verified handover photo proof" if p_bytes else ""
                            st.session_state["last_feedback"] = (
                                "success",
                                f"Handover PIN verified! Batch #{lid} delivered ({chosen_driver}){photo_note} and logged in your FSSAI Delivery Log.",
                            )
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger", title="Handover Verification Error")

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

                wa_claimed_url = build_whatsapp_dispatch_url(
                    recipient_phone=str(accepted.get("ngo_contact_phone") or ""),
                    listing_id=lid,
                    donor_name=donor_name,
                    donor_location=item["location"],
                    food_item=item["food_item"],
                    quantity=int(item["quantity"]),
                    is_veg=bool(item["is_veg"]),
                    perishability_type=str(item.get("perishability_type") or "perishable"),
                    allergens=item.get("allergens"),
                    allergen_notes=item.get("allergen_notes"),
                    ngo_name=accepted["ngo_name"],
                    handover_pin=item.get("handover_pin"),
                    pickup_deadline=item.get("pickup_deadline") or p_label,
                    donor_lat=item.get("latitude"),
                    donor_lng=item.get("longitude"),
                    stage="Claimed Pickup",
                )
                render_whatsapp_link_button(
                    wa_claimed_url,
                    label=f"WhatsApp {accepted['ngo_name']} Pickup Details & PIN (Free 1-Tap)",
                )
            else:
                if pending_b:
                    stage_val = f"Broadcast ({len(pending_b)} NGOs)"
                    win_val = "Open to first claim"
                elif pending_p:
                    stage_val = f"{pending_p['ngo_name']} (~{pending_p['distance_km']:.1f} km)"
                    offer_dl = datetime.fromisoformat(pending_p["created_at"]) + timedelta(minutes=15)
                    _, win_val = _format_window_countdown(offer_dl, now, "Ready to escalate")
                else:
                    stage_val = "Awaiting match"
                    win_val = "No eligible NGOs in radius"

                render_kpi_grid(
                    [
                        {"label": "Current Offer Target", "value": stage_val, "sub": "Verified & diet-matched Mysuru NGOs"},
                        {"label": "15-Min Reply Window", "value": win_val, "sub": "Sign in as NGO to accept/decline live"},
                        {"label": "Safe-Until Window", "value": safe_label, "sub": "FSSAI confirmed", "tone": "warn" if mins_left <= 60 else "positive"},
                    ]
                )
                target_phone = pending_p.get("ngo_contact_phone") if pending_p else ""
                target_ngo = pending_p["ngo_name"] if pending_p else ""
                wa_open_url = build_whatsapp_dispatch_url(
                    recipient_phone=str(target_phone or ""),
                    listing_id=lid,
                    donor_name=donor_name,
                    donor_location=item["location"],
                    food_item=item["food_item"],
                    quantity=int(item["quantity"]),
                    is_veg=bool(item["is_veg"]),
                    perishability_type=str(item.get("perishability_type") or "perishable"),
                    allergens=item.get("allergens"),
                    allergen_notes=item.get("allergen_notes"),
                    ngo_name=target_ngo,
                    donor_lat=item.get("latitude"),
                    donor_lng=item.get("longitude"),
                    stage="Priority Offer" if target_ngo else "Open Broadcast",
                )
                render_whatsapp_link_button(
                    wa_open_url,
                    label=(
                        f"WhatsApp {target_ngo} Priority Alert (Free 1-Tap)"
                        if target_ngo
                        else "Share Surplus Dispatch via WhatsApp (Free 1-Tap)"
                    ),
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
            subtitle="Auditable FSSAI attestation log, verified PIN handovers, and withdrawal history for your kitchen.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        records = summary["audit_records"]
        f1, f2 = st.columns([2, 1])
        q = f1.text_input("Search food item, allergens, NGO, or notes", placeholder="Filter kitchen history...", key="donor_log_q").strip().lower()
        st_filter = f2.selectbox(
            "Outcome",
            ["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"],
            key="donor_log_status",
        )

        table_rows = []
        filtered_raw_rows = []
        for row in records:
            disp_status = "Broadcast" if (row["status"] == "open" and row.get("broadcast_mode")) else row["status"].title()
            if st_filter != "All" and disp_status != st_filter:
                continue
            hay = " ".join(str(row.get(k) or "") for k in ("food_item", "allergens", "allergen_notes", "claimed_by_ngo", "assigned_driver", "cancel_reason")).lower()
            if q and q not in hay:
                continue
            filtered_raw_rows.append(row)
            table_rows.append(
                {
                    "ID": f"#{row['id']}" + (f" ({row['split_label']})" if row.get("split_label") else ""),
                    "Date": row["cooked_at"][:16].replace("T", " "),
                    "Food Item": row["food_item"],
                    "Meals": row["quantity"],
                    "Diet": "Veg" if row["is_veg"] else "Non-Veg",
                    "Allergens": _allergen_table_cell(row.get("allergens"), row.get("allergen_notes")),
                    "Storage & Temp": _format_storage_temp(row.get("storage_mode"), row.get("temperature_c")),
                    "FSSAI": "Confirmed" if row.get("fssai_confirmed") else "Refused",
                    "Claiming NGO": row.get("claimed_by_ngo") or "Unclaimed",
                    "Transport": row.get("assigned_driver") or "Pending",
                    "Proof": "Photo + PIN" if row.get("delivery_photo_name") else ("PIN Verified" if row["status"] == "delivered" else "—"),
                    "Outcome": disp_status,
                    "Notes": row.get("cancel_reason") or "—",
                }
            )
        if not table_rows:
            render_callout("No kitchen records match the selected filter.", kind="info")
        else:
            exp1, exp2, exp3 = st.columns([1.2, 1.4, 1.2])
            csv_data = build_audit_csv(filtered_raw_rows)
            exp1.download_button(
                "Download CSR & FSSAI CSV",
                data=csv_data,
                file_name=f"surpluslink_{donor_name.lower().replace(' ', '_')}_audit.csv",
                mime="text/csv",
                use_container_width=True,
                key="donor_download_csv",
            )
            cert_candidates = [r for r in filtered_raw_rows if r["status"] in ("delivered", "claimed")]
            if cert_candidates:
                cert_ids = [int(r["id"]) for r in cert_candidates]
                cert_map = {int(r["id"]): r for r in cert_candidates}
                chosen_cert_id = exp2.selectbox(
                    "Select Batch for FSSAI Receipt",
                    options=cert_ids,
                    format_func=lambda cid: f"Batch #{cid} · {cert_map[cid]['food_item']} ({cert_map[cid]['quantity']} meals)",
                    label_visibility="collapsed",
                    key="donor_cert_select",
                )
                cert_html = build_fssai_handover_certificate_html(chosen_cert_id, db_path=DEFAULT_DB_PATH)
                exp3.download_button(
                    "Download FSSAI Receipt (HTML)",
                    data=cert_html,
                    file_name=f"fssai_handover_batch_{chosen_cert_id}.html",
                    mime="text/html",
                    use_container_width=True,
                    key=f"donor_download_cert_{chosen_cert_id}",
                )
            render_styled_table(table_rows)


# =============================================================================
# NGO PORTAL
# =============================================================================
def render_ngo_portal(
    ngo_id: int,
    section: str,
    current_radius: float,
    header_ctx: str,
    theme_mode: str = "light",
) -> None:
    """Render the NGO Portal scoped exclusively to the signed-in Mysuru NGO."""
    data = get_ngo_portal_data(ngo_id=ngo_id, db_path=DEFAULT_DB_PATH)
    ngo = data["ngo"]
    now = datetime.now()
    diet_policy = "Veg-Only Policy" if ngo.get("veg_only") else "Veg & Non-Veg Accepted"
    breadcrumb_prefix = f"SurplusLink · NGO ({ngo['name']})"

    if section == "Incoming Offers":
        render_page_header(
            section="Incoming Offers",
            title=f"{ngo['name']} — Live Offer Inbox",
            subtitle=f"{ngo['location']} · Capacity {ngo['capacity']} meals · {diet_policy} · {'Own pickup vehicle' if ngo['has_vehicle'] else 'Uses Mysuru volunteer drivers'}.",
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
                "Incoming priority offers and broadcast claims are locked until an Admin approves your registration on the **Admin → NGO Management** page.",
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
                "When a Mysuru kitchen posts surplus matching your capacity and dietary policy, alerts appear here instantly.",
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
                all_str = format_allergen_display(offer.get("allergens"), offer.get("allergen_notes"))

                render_callout(
                    f"**Batch #{lid}: {offer['food_item']}** ({offer['quantity']} meals · {diet_str}) from **{offer['donor_name']}** "
                    f"({offer['donor_location']} · ~**{offer['distance_km']:.1f} km** road distance). Allergens: **{all_str}** · Safe window: **{safe_label}** · Reply window: **{win_label}** · FSSAI attested.",
                    kind="info",
                    title=f"Priority Offer #{offer['escalated_rank']}",
                )
                _render_allergen_banner(offer.get("allergens"), offer.get("allergen_notes"))
                a_col, d_col = st.columns(2)
                if a_col.button("Accept Offer & Generate Handover PIN", key=f"ngo_acc_{oid}", type="primary", use_container_width=True):
                    elapsed = max(1.0, min(15.0, (now - datetime.fromisoformat(offer["offer_created_at"])).total_seconds() / 60.0))
                    acc_res = respond_to_offer(
                        offer_id=oid,
                        accepted=True,
                        reply_minutes=round(elapsed, 1),
                        outcome="accepted",
                        db_path=DEFAULT_DB_PATH,
                    )
                    dl_hm = datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M") if acc_res.get("pickup_deadline") else ""
                    pin_code = acc_res.get("handover_pin", "----")
                    drv_offer = acc_res.get("driver_offer") or {}
                    drv_note = (
                        f" Sent Priority Driver Offer #{drv_offer['escalated_rank']} to **{drv_offer['driver_name']}**."
                        if acc_res.get("ngo_needs_driver") and drv_offer.get("created")
                        else ""
                    )
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Accepted **Batch #{lid} ({offer['food_item']})** from **{offer['donor_name']}**. "
                        f"Your 4-digit Pickup Handover PIN is **{pin_code}**. Collect before **{dl_hm}** ({PICKUP_WINDOW_MINUTES}-min limit).{drv_note}",
                    )
                    _queue_nav("ngo_nav_section", "My Claimed Pickups")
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
                all_str = format_allergen_display(b_offer.get("allergens"), b_offer.get("allergen_notes"))

                render_callout(
                    f"**Batch #{lid}: {b_offer['food_item']}** ({b_offer['quantity']} meals · {diet_str}) at **{b_offer['donor_name']}** "
                    f"({b_offer['donor_location']} · ~**{b_offer['distance_km']:.1f} km**). Allergens: **{all_str}** · Safe window: **{safe_label}**. First verified NGO to claim locks pickup.",
                    kind="warn",
                    title="Broadcast Alert",
                )
                _render_allergen_banner(b_offer.get("allergens"), b_offer.get("allergen_notes"))
                if st.button(f"Claim Batch #{lid} Now (30-Min Limit + PIN)", key=f"ngo_bcast_{oid}", type="primary"):
                    acc_res = respond_to_offer(
                        offer_id=oid,
                        accepted=True,
                        reply_minutes=3.0,
                        outcome="accepted",
                        db_path=DEFAULT_DB_PATH,
                    )
                    dl_hm = datetime.fromisoformat(acc_res["pickup_deadline"]).strftime("%H:%M") if acc_res.get("pickup_deadline") else ""
                    pin_code = acc_res.get("handover_pin", "----")
                    drv_offer = acc_res.get("driver_offer") or {}
                    drv_note = (
                        f" Sent Priority Driver Offer #{drv_offer['escalated_rank']} to **{drv_offer['driver_name']}**."
                        if acc_res.get("ngo_needs_driver") and drv_offer.get("created")
                        else ""
                    )
                    st.session_state["last_feedback"] = (
                        "success",
                        f"Claimed **Batch #{lid}** from Broadcast Pool! Handover PIN: **{pin_code}**. Collect before **{dl_hm}**.{drv_note}",
                    )
                    _queue_nav("ngo_nav_section", "My Claimed Pickups")
                    st.rerun()

    elif section == "My Claimed Pickups":
        render_page_header(
            section="My Claimed Pickups",
            title=f"{ngo['name']} — Active Pickup Commitments",
            subtitle=f"Present your 4-digit Pickup Handover PIN at the kitchen within the {PICKUP_WINDOW_MINUTES}-minute limit, or cancel early so the next Mysuru NGO can rescue the food.",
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

            split_txt = f" · {pk['split_label']}" if pk.get("split_label") else ""
            temp_txt = _format_storage_temp(pk.get("storage_mode"), pk.get("temperature_c"))
            st.markdown(
                f'<div class="sl-section-title">Batch #{lid}{split_txt} · {pk["food_item"]} ({pk["quantity"]} meals)</div>',
                unsafe_allow_html=True,
            )
            render_kpi_grid(
                [
                    {"label": "Pickup Handover PIN", "value": str(pk.get("handover_pin") or "----"), "sub": "Share with donor staff at pickup", "tone": "positive"},
                    {"label": "Pickup Kitchen", "value": pk["donor_name"], "sub": f"{pk['donor_location']} (~{pk['distance_km']:.1f} km)"},
                    {"label": f"{PICKUP_WINDOW_MINUTES}-Min Pickup Deadline", "value": p_label, "sub": "Auto-reassigns if missed", "tone": "warn" if p_mins <= 10 else "positive"},
                    {"label": "Safe-Until Expiry", "value": safe_label, "sub": temp_txt, "tone": "warn" if mins_left <= 60 else "positive"},
                ]
            )
            _render_allergen_banner(pk.get("allergens"), pk.get("allergen_notes"))

            # Interactive OpenStreetMap Donor -> NGO pickup route
            route_entry = [
                {
                    "listing_id": lid,
                    "donor_name": pk["donor_name"],
                    "donor_location": pk["donor_location"],
                    "donor_lat": pk["donor_lat"],
                    "donor_lng": pk["donor_lng"],
                    "ngo_name": ngo["name"],
                    "ngo_location": ngo["location"],
                    "ngo_lat": ngo["latitude"],
                    "ngo_lng": ngo["longitude"],
                    "food_item": pk["food_item"],
                    "quantity": pk["quantity"],
                    "is_veg": pk["is_veg"],
                    "allergens": pk.get("allergens") or "",
                    "allergen_notes": pk.get("allergen_notes") or "",
                    "listing_status": "claimed",
                    "distance_km": pk["distance_km"],
                    "assigned_driver": pk.get("assigned_driver") or "Pending assignment",
                }
            ]
            render_mysuru_osm_map(
                center_lat=(float(pk["donor_lat"]) + float(ngo["latitude"])) / 2.0,
                center_lng=(float(pk["donor_lng"]) + float(ngo["longitude"])) / 2.0,
                radius_km=current_radius,
                ngos=[ngo],
                kitchens=[
                    {
                        "name": pk["donor_name"],
                        "location": pk["donor_location"],
                        "latitude": pk["donor_lat"],
                        "longitude": pk["donor_lng"],
                        "active_count": 1,
                        "delivered_meals": 0,
                    }
                ],
                routes=route_entry,
                theme_mode=theme_mode,
                height_px=300,
                focus_label=f"Pickup Route · Batch #{lid}",
                show_radius_circle=False,
            )

            needs_vol = not bool(ngo["has_vehicle"])
            pending_drv = pk.get("pending_driver_offer")
            pending_drv_b = pk.get("pending_driver_broadcasts") or []

            if pk.get("assigned_driver"):
                render_callout(
                    f"Volunteer driver accepted & attached: **{pk['assigned_driver']}**. Handover PIN **{pk.get('handover_pin') or '----'}** is active for **{pk['donor_name']}**.",
                    kind="success",
                )
            else:
                drv_rank_res = rank_drivers_with_ml(
                    quantity=int(pk["quantity"]),
                    donor_lat=float(pk["donor_lat"]),
                    donor_lng=float(pk["donor_lng"]),
                    exclude_listing_id=lid,
                    perishability_type=str(pk.get("perishability_type") or "perishable"),
                    db_path=DEFAULT_DB_PATH,
                )
                if pending_drv:
                    drv_dl = datetime.fromisoformat(pending_drv["created_at"]) + timedelta(minutes=15)
                    _, drv_win = _format_window_countdown(drv_dl, now, "Ready to escalate")
                    render_callout(
                        f"Priority Driver Offer #{pending_drv['escalated_rank']} is currently waiting for **{pending_drv['driver_name']}** ({drv_win}). Only a driver who accepts is attached.",
                        kind="warn" if needs_vol else "info",
                        title="Awaiting Volunteer Driver Opt-In",
                    )
                elif pending_drv_b:
                    render_callout(
                        f"Broadcast Driver Pool is open to **{len(pending_drv_b)}** eligible volunteer driver(s).",
                        kind="warn",
                        title="Broadcast Volunteer Driver Pool Open",
                    )
                elif needs_vol:
                    render_callout(
                        f"**{ngo['name']}** relies on Mysuru volunteer transport. Send an opt-in offer to a ranked driver below.",
                        kind="warn",
                    )
                else:
                    render_callout(
                        f"**{ngo['name']}** operates its own vehicle, or you can request an opt-in Mysuru volunteer driver below if extra transport is needed.",
                        kind="info",
                    )
                if drv_rank_res["ranked_drivers"]:
                    render_styled_table(
                        [
                            {
                                "Rank": idx + 1,
                                "Driver": d["name"],
                                "Vehicle": d["vehicle"],
                                "Dist (km)": d["distance_km"],
                                "Pred Accept %": d["predicted_acceptance_pct"],
                                "Reply (min)": d["smoothed_wait_minutes"],
                                "Score": d["score"],
                                "Reason": d["explanation"],
                            }
                            for idx, d in enumerate(drv_rank_res["ranked_drivers"])
                        ]
                    )

            if pk.get("assigned_driver"):
                vol_opts = [pk["assigned_driver"], "NGO Own Vehicle"]
            elif needs_vol:
                vol_opts = ["Awaiting Volunteer Driver Accept", "NGO Own Vehicle"]
            else:
                vol_opts = ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"]

            chosen_driver = st.selectbox(
                "Pickup Transport Status",
                options=vol_opts,
                index=0,
                key=f"ngo_pk_drv_{lid}",
            )

            ngo_proof_photo = st.file_uploader(
                "Optional Doorstep Delivery Photo Proof (JPEG/PNG/WebP, max 2 MB)",
                type=["jpg", "jpeg", "png", "webp"],
                key=f"ngo_deliv_photo_{lid}",
            )

            if not pk.get("assigned_driver") and not pending_drv and not pending_drv_b and drv_rank_res["ranked_drivers"]:
                ngo_drv_opts = ["auto"] + [str(d["username"]) for d in drv_rank_res["ranked_drivers"]]
                ngo_drv_labels = {"auto": f"Top-Ranked Driver (#1: {drv_rank_res['ranked_drivers'][0]['name']})"}
                for d in drv_rank_res["ranked_drivers"]:
                    ngo_drv_labels[str(d["username"])] = (
                        f"{d['name']} — {d['vehicle']} (Cap {d['capacity_meals']} · ~{d['distance_km']:.1f} km)"
                    )
                sel_ngo_drv = st.selectbox(
                    "Choose Volunteer Driver for Opt-In Offer",
                    options=ngo_drv_opts,
                    format_func=lambda u: ngo_drv_labels.get(u, u),
                    key=f"ngo_drv_pick_{lid}",
                )
                act_c1, act_c2 = st.columns(2)
                if act_c1.button("Send Opt-In Offer to Selected Driver", key=f"ngo_offer_drv_{lid}", use_container_width=True):
                    try:
                        d_off = create_priority_driver_offer(
                            lid,
                            driver_username=None if sel_ngo_drv == "auto" else sel_ngo_drv,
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
                if act_c2.button("Broadcast Offer to All Eligible Drivers", key=f"ngo_bcast_drv_{lid}", use_container_width=True):
                    b_res = broadcast_to_remaining_drivers(
                        lid,
                        include_previously_declined=True,
                        db_path=DEFAULT_DB_PATH,
                    )
                    st.session_state["last_feedback"] = (
                        ("success", f"Broadcast opt-in pickup offer to: **{', '.join(b_res['driver_names'])}**.")
                        if b_res.get("broadcasted")
                        else ("warn", b_res.get("reason", "No eligible drivers available."))
                    )
                    st.rerun()

            if st.button("Mark Collected & Delivered (Auto-Verify My PIN)", key=f"ngo_done_{lid}", type="primary", use_container_width=True):
                if chosen_driver == "Awaiting Volunteer Driver Accept":
                    render_callout(
                        "Wait for a volunteer driver to accept the offer, or switch Pickup Transport Status to 'NGO Own Vehicle' before marking delivered.",
                        kind="warn",
                        title="Awaiting Volunteer Driver Opt-In",
                    )
                else:
                    try:
                        p_bytes = ngo_proof_photo.getvalue() if ngo_proof_photo is not None else None
                        p_name = ngo_proof_photo.name if ngo_proof_photo is not None else None
                        p_mime = ngo_proof_photo.type if ngo_proof_photo is not None else None
                        mark_delivered(
                            lid,
                            assigned_driver=chosen_driver,
                            handover_pin=pk.get("handover_pin"),
                            require_pin=True,
                            delivery_photo_bytes=p_bytes,
                            delivery_photo_name=p_name,
                            delivery_photo_mime=p_mime,
                            db_path=DEFAULT_DB_PATH,
                        )
                        photo_note = " with verified doorstep photo proof" if p_bytes else ""
                        st.session_state["last_feedback"] = (
                            "success",
                            f"Marked **Batch #{lid}** as collected and delivered ({chosen_driver}){photo_note}.",
                        )
                        st.rerun()
                    except ValueError as exc:
                        render_callout(str(exc), kind="danger", title="Delivery Proof Error")

            ngo_wa_url = build_whatsapp_dispatch_url(
                recipient_phone="",
                listing_id=lid,
                donor_name=pk["donor_name"],
                donor_location=pk["donor_location"],
                food_item=pk["food_item"],
                quantity=int(pk["quantity"]),
                is_veg=bool(pk["is_veg"]),
                perishability_type=str(pk.get("perishability_type") or "perishable"),
                allergens=pk.get("allergens"),
                allergen_notes=pk.get("allergen_notes"),
                ngo_name=ngo["name"],
                handover_pin=pk.get("handover_pin"),
                pickup_deadline=pk.get("pickup_deadline") or p_label,
                donor_lat=pk.get("donor_lat"),
                donor_lng=pk.get("donor_lng"),
                stage="Claimed Pickup",
            )
            render_whatsapp_link_button(
                ngo_wa_url,
                label="Share Pickup Confirmation & Handover PIN on WhatsApp (Free 1-Tap)",
            )

            with st.expander(f"Cancel Accepted Pickup for Batch #{lid} (Penalizes Reliability)", expanded=False):
                st.caption(
                    "Cancelling after accepting invalidates your Handover PIN and reduces your ML reliability score, while immediately alerting the next verified Mysuru NGO."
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
            f"**Dietary Policy:** {diet_policy} · **Area:** {ngo['location']} · **Capacity:** {ngo['capacity']} meals · "
            f"**Documents:** {ngo.get('documents_note', 'Verified')}.",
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
                    "Allergens": _allergen_table_cell(h.get("allergens"), h.get("allergen_notes")),
                    "Round": "Broadcast" if h["is_broadcast"] else f"Priority #{h['escalated_rank']}",
                    "Your Outcome": h["offer_status"].replace("_", " ").title(),
                    "Reply (min)": f"{h['reply_minutes']:.1f}" if h["reply_minutes"] is not None else "Pending",
                    "Notes": h.get("cancel_reason") or "—",
                }
                for h in data["recent_history"]
            ]
            render_styled_table(hist_rows)


# =============================================================================
# VOLUNTEER DRIVER PORTAL
# =============================================================================
def render_driver_portal(
    driver_name: str,
    section: str,
    header_ctx: str,
    theme_mode: str = "light",
) -> None:
    """Render the Volunteer Driver Portal with capacity filtering, busy-lock, OSM route & Handover PIN."""
    data = get_driver_portal_data(driver_name=driver_name, db_path=DEFAULT_DB_PATH)
    driver = data["driver"]
    active = data["active_pickup"]
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · Volunteer Driver ({driver['name']})"

    if section == "Available Pickups":
        render_page_header(
            section="Available Pickups",
            title=f"{driver['name']} — Mysuru Transport Dispatch",
            subtitle=f"{driver['vehicle']} · Max Capacity {driver['capacity_meals']} meals · Corridor: {driver['area']}.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        incoming_offers = data.get("incoming_driver_offers") or []
        offered_lids = {int(o["listing_id"]) for o in incoming_offers}
        other_open_pickups = [p for p in data["available_pickups"] if int(p["listing_id"]) not in offered_lids]

        render_kpi_grid(
            [
                {"label": "Vehicle Capacity", "value": f"{driver['capacity_meals']} meals", "sub": driver["vehicle"]},
                {
                    "label": "Dispatch Status",
                    "value": "On Pickup" if driver["is_busy"] else "Available",
                    "sub": driver["status_label"],
                    "tone": "warn" if driver["is_busy"] else "positive",
                },
                {
                    "label": "Pending Pickup Offers",
                    "value": f"{len(incoming_offers)}",
                    "sub": f"{len(other_open_pickups)} additional open batch(es)",
                    "tone": "positive" if (incoming_offers or other_open_pickups) else "",
                },
                {"label": "Completed Rescues", "value": f"{data['total_trips']}", "sub": f"{data['total_meals_transported']:,} meals transported"},
            ]
        )

        if driver["is_busy"] and active is not None:
            render_callout(
                f"Double-booking protection active: you are currently assigned to **Batch #{active['listing_id']} ({active['food_item']})** "
                f"from **{active['donor_name']}** to **{active['ngo_name']}**. Complete or release your active pickup before accepting another job.",
                kind="warn",
                title="Active Pickup Lock",
            )
            st.button(
                "Open My Active Pickup & Route",
                type="primary",
                on_click=_queue_nav,
                args=("driver_nav_section", "My Active Pickup"),
            )
            return

        if data["oversized_available_count"] > 0:
            render_callout(
                f"{data['oversized_available_count']} open claimed batch(es) exceed your vehicle's **{driver['capacity_meals']}-meal capacity** "
                "and are automatically reserved for larger Mysuru transport vans.",
                kind="info",
            )

        st.markdown('<div class="sl-section-title">Incoming Opt-In Pickup Offers Addressed to You</div>', unsafe_allow_html=True)
        if not incoming_offers:
            render_callout(
                "No exclusive priority or broadcast pickup offers are waiting for your reply right now.",
                kind="info",
            )
        else:
            for d_off in incoming_offers:
                doff_id = int(d_off["driver_offer_id"])
                lid = int(d_off["listing_id"])
                win_dl = datetime.fromisoformat(d_off["offer_created_at"]) + timedelta(minutes=15)
                _, win_label = _format_window_countdown(win_dl, now, "00:00 (Expiring)")
                p_dl = datetime.fromisoformat(d_off["pickup_deadline"]) if d_off.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                _, p_label = _format_window_countdown(p_dl, now, "Overdue")
                badge_title = "Broadcast Pickup Offer" if d_off.get("is_broadcast") else f"Priority Pickup Offer #{d_off['escalated_rank']}"
                all_str = format_allergen_display(d_off.get("allergens"), d_off.get("allergen_notes"))
                render_callout(
                    f"**Batch #{lid}: {d_off['food_item']}** ({d_off['quantity']} meals · {'Veg' if d_off['is_veg'] else 'Non-Veg'}) · "
                    f"Allergens: **{all_str}** · "
                    f"**Pickup:** {d_off['donor_name']} ({d_off['donor_location']}) → **Drop-off:** {d_off.get('ngo_name') or 'NGO'} ({d_off.get('ngo_location') or ''}) · "
                    f"~**{float(d_off.get('pickup_distance_km') or d_off['distance_km']):.1f} km** to kitchen · Reply window: **{win_label}** · Pickup deadline: **{p_label}**.",
                    kind="warn" if d_off.get("is_broadcast") else "info",
                    title=badge_title,
                )
                _render_allergen_banner(d_off.get("allergens"), d_off.get("allergen_notes"))
                d_c1, d_c2 = st.columns(2)
                elapsed_min = max(1.0, min(15.0, (now - datetime.fromisoformat(d_off["offer_created_at"])).total_seconds() / 60.0))
                if d_c1.button(f"Accept Pickup (Batch #{lid})", key=f"drv_offer_acc_{doff_id}", type="primary", use_container_width=True):
                    try:
                        respond_to_driver_offer(
                            driver_offer_id=doff_id,
                            accepted=True,
                            reply_minutes=round(elapsed_min, 1),
                            outcome="accepted",
                            db_path=DEFAULT_DB_PATH,
                        )
                        st.session_state["last_feedback"] = (
                            "success",
                            f"You accepted **Batch #{lid}**! Your vehicle is now locked on this pickup. View your OpenStreetMap route and 4-digit Handover PIN.",
                        )
                        _queue_nav("driver_nav_section", "My Active Pickup")
                        st.rerun()
                    except ValueError as exc:
                        render_callout(str(exc), kind="danger")
                if d_c2.button(f"Decline Pickup (Batch #{lid})", key=f"drv_offer_dec_{doff_id}", use_container_width=True):
                    dec_res = respond_to_driver_offer(
                        driver_offer_id=doff_id,
                        accepted=False,
                        reply_minutes=round(elapsed_min, 1),
                        outcome="declined",
                        db_path=DEFAULT_DB_PATH,
                    )
                    esc = dec_res.get("escalation") or {}
                    esc_msg = (
                        f" Escalated to **{esc['driver_name']}**."
                        if esc.get("escalated") and esc.get("driver_name")
                        else (" Opened Broadcast Pool to remaining Mysuru drivers." if esc.get("broadcasted") else "")
                    )
                    st.session_state["last_feedback"] = (
                        "info",
                        f"Declined pickup offer for **Batch #{lid}**.{esc_msg}",
                    )
                    st.rerun()

        st.markdown('<div class="sl-section-title">Other Open Claimed Pickups Matching Your Vehicle Capacity</div>', unsafe_allow_html=True)
        if not other_open_pickups:
            if not incoming_offers:
                render_callout(
                    "No unassigned claimed pickups matching your vehicle capacity right now. "
                    "Once a Mysuru NGO needing transport claims a surplus batch, an opt-in offer is sent to ranked drivers.",
                    kind="info",
                )
            else:
                st.caption("All unassigned batches matching your capacity are listed in your Incoming Opt-In Pickup Offers above.")
        else:
            for item in other_open_pickups:
                lid = int(item["listing_id"])
                p_dl = datetime.fromisoformat(item["pickup_deadline"]) if item.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                _, p_label = _format_window_countdown(p_dl, now, "Overdue")
                need_badge = "NGO Needs Volunteer Transport" if not item["ngo_has_vehicle"] else "Transport Open"
                all_str = format_allergen_display(item.get("allergens"), item.get("allergen_notes"))
                render_callout(
                    f"**Batch #{lid}: {item['food_item']}** ({item['quantity']} meals · {'Veg' if item['is_veg'] else 'Non-Veg'}) · "
                    f"Allergens: **{all_str}** · "
                    f"**Pickup:** {item['donor_name']} ({item['donor_location']}) → **Drop-off:** {item['ngo_name']} ({item['ngo_location']}) · "
                    f"~**{item['distance_km']:.1f} km** road route · Deadline: **{p_label}**.",
                    kind="info",
                    title=need_badge,
                )
                _render_allergen_banner(item.get("allergens"), item.get("allergen_notes"))
                if st.button(f"Accept Pickup Dispatch for Batch #{lid}", key=f"drv_accept_{lid}", type="primary"):
                    try:
                        opt_in_open_pickup_driver(lid, driver["name"], db_path=DEFAULT_DB_PATH)
                        st.session_state["last_feedback"] = (
                            "success",
                            f"Accepted & locked onto **Batch #{lid}**! View your OpenStreetMap route and 4-digit Handover PIN below.",
                        )
                        _queue_nav("driver_nav_section", "My Active Pickup")
                        st.rerun()
                    except ValueError as exc:
                        render_callout(str(exc), kind="danger")

    elif section == "My Active Pickup":
        render_page_header(
            section="My Active Pickup",
            title=f"{driver['name']} — Active Pickup Route & Handover PIN",
            subtitle="Present the 4-digit Pickup Handover PIN to kitchen staff when collecting food, then confirm drop-off at the destination NGO.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        if active is None:
            render_callout("You have no active pickup assigned right now. Browse available pickups matching your vehicle capacity.", kind="info")
            st.button(
                "View Available Pickups",
                type="primary",
                on_click=_queue_nav,
                args=("driver_nav_section", "Available Pickups"),
            )
            return

        lid = int(active["listing_id"])
        safe_dt = datetime.fromisoformat(active["safe_until"])
        mins_left, safe_label = _format_remaining(safe_dt, now)
        p_dl = datetime.fromisoformat(active["pickup_deadline"]) if active.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
        p_mins, p_label = _format_window_countdown(p_dl, now, "00:00 (Overdue)")

        render_kpi_grid(
            [
                {"label": "Pickup Handover PIN", "value": str(active.get("handover_pin") or "----"), "sub": "Show to kitchen staff at pickup", "tone": "positive"},
                {"label": "Road Route Distance", "value": f"~{active['distance_km']:.1f} km", "sub": f"{active['quantity']} meals ({'Veg' if active['is_veg'] else 'Non-Veg'})"},
                {"label": "30-Min Pickup Limit", "value": p_label, "sub": "Collect before deadline", "tone": "warn" if p_mins <= 10 else "positive"},
                {"label": "Safe-Until Window", "value": safe_label, "sub": "FSSAI attested batch", "tone": "warn" if mins_left <= 60 else "positive"},
            ]
        )

        all_manifest = format_allergen_display(active.get("allergens"), active.get("allergen_notes"))
        render_callout(
            f"**Pickup From:** {active['donor_name']} ({active['donor_location']}) → "
            f"**Deliver To:** {active['ngo_name']} ({active['ngo_location']}) · "
            f"**Cargo:** {active['food_item']} ({active['quantity']} meals) · **Allergens:** {all_manifest}.",
            kind="info",
            title=f"Batch #{lid} Route Manifest",
        )
        _render_allergen_banner(active.get("allergens"), active.get("allergen_notes"))

        # OpenStreetMap Donor -> NGO route map
        render_mysuru_osm_map(
            center_lat=(float(active["donor_lat"]) + float(active["ngo_lat"])) / 2.0,
            center_lng=(float(active["donor_lng"]) + float(active["ngo_lng"])) / 2.0,
            radius_km=6.0,
            ngos=[
                {
                    "name": active["ngo_name"],
                    "location": active["ngo_location"],
                    "latitude": active["ngo_lat"],
                    "longitude": active["ngo_lng"],
                    "capacity": active["quantity"],
                    "has_vehicle": bool(active["ngo_has_vehicle"]),
                    "veg_only": False,
                    "verification_status": "verified",
                    "smoothed_acceptance_rate": 0.9,
                    "registration_id": "Drop-off NGO",
                }
            ],
            kitchens=[
                {
                    "name": active["donor_name"],
                    "location": active["donor_location"],
                    "latitude": active["donor_lat"],
                    "longitude": active["donor_lng"],
                    "active_count": 1,
                    "delivered_meals": 0,
                }
            ],
            routes=[{**active, "listing_status": "claimed"}],
            theme_mode=theme_mode,
            height_px=340,
            focus_label=f"Batch #{lid} Transport Route",
            show_radius_circle=False,
        )

        pin_col, photo_col = st.columns([1, 1.3])
        pin_in = pin_col.text_input(
            "Enter 4-Digit Handover PIN to Confirm Drop-off",
            max_chars=4,
            value=str(active.get("handover_pin") or ""),
            key=f"drv_pin_confirm_{lid}",
        )
        drv_proof_photo = photo_col.file_uploader(
            "Optional Doorstep Delivery Photo Proof (JPEG/PNG/WebP, max 2 MB)",
            type=["jpg", "jpeg", "png", "webp"],
            key=f"drv_deliv_photo_{lid}",
        )
        c1, c2 = st.columns(2)
        if c1.button("Confirm Delivery Completed", type="primary", use_container_width=True, key=f"drv_complete_{lid}"):
            try:
                p_bytes = drv_proof_photo.getvalue() if drv_proof_photo is not None else None
                p_name = drv_proof_photo.name if drv_proof_photo is not None else None
                p_mime = drv_proof_photo.type if drv_proof_photo is not None else None
                mark_delivered(
                    lid,
                    assigned_driver=active["assigned_driver"],
                    handover_pin=pin_in,
                    require_pin=True,
                    delivery_photo_bytes=p_bytes,
                    delivery_photo_name=p_name,
                    delivery_photo_mime=p_mime,
                    db_path=DEFAULT_DB_PATH,
                )
                photo_note = " with verified doorstep photo proof" if p_bytes else ""
                st.session_state["last_feedback"] = (
                    "success",
                    f"Batch #{lid} delivered to **{active['ngo_name']}**{photo_note}! Your status is now **Available** for new Mysuru pickups.",
                )
                _queue_nav("driver_nav_section", "My Delivery History")
                st.rerun()
            except ValueError as exc:
                render_callout(str(exc), kind="danger", title="Handover Verification Error")

        if c2.button("Release Pickup Back to Fleet", use_container_width=True, key=f"drv_release_{lid}"):
            release_pickup_driver(lid, driver["name"], db_path=DEFAULT_DB_PATH)
            st.session_state["last_feedback"] = (
                "warn",
                f"Released Batch #{lid} back to the Mysuru volunteer fleet. Your status is now **Available**.",
            )
            _queue_nav("driver_nav_section", "Available Pickups")
            st.rerun()

        drv_wa_url = build_whatsapp_dispatch_url(
            recipient_phone=str(active.get("ngo_contact_phone") or ""),
            listing_id=lid,
            donor_name=active["donor_name"],
            donor_location=active["donor_location"],
            food_item=active["food_item"],
            quantity=int(active["quantity"]),
            is_veg=bool(active["is_veg"]),
            perishability_type=str(active.get("perishability_type") or "perishable"),
            allergens=active.get("allergens"),
            allergen_notes=active.get("allergen_notes"),
            ngo_name=active["ngo_name"],
            handover_pin=active.get("handover_pin"),
            pickup_deadline=active.get("pickup_deadline") or p_label,
            donor_lat=active.get("donor_lat"),
            donor_lng=active.get("donor_lng"),
            stage="Driver En Route",
        )
        render_whatsapp_link_button(
            drv_wa_url,
            label=f"WhatsApp {active['ngo_name']} Arrival ETA & PIN (Free 1-Tap)",
        )

    else:  # My Delivery History
        render_page_header(
            section="My Delivery History",
            title=f"{driver['name']} — Completed Mysuru Rescues",
            subtitle=f"Verified pickup and delivery log for {driver['vehicle']} ({driver['area']}).",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        kg_rescued = round(data["total_meals_transported"] * 0.4, 1)
        co2_saved = round(kg_rescued * 2.5, 1)
        render_kpi_grid(
            [
                {"label": "Completed Trips", "value": f"{data['total_trips']}", "sub": "Verified handovers"},
                {"label": "Meals Transported", "value": f"{data['total_meals_transported']:,}", "sub": "Delivered safely"},
                {"label": "Food Rescued", "value": f"{kg_rescued:,.1f} kg", "sub": "0.4 kg per meal"},
                {"label": "CO2e Avoided", "value": f"{co2_saved:,.1f} kg", "sub": "2.5 kg CO2e per kg"},
            ]
        )

        if not data["completed_deliveries"]:
            render_callout("No completed volunteer trips logged yet for your account.", kind="info")
        else:
            completed_rows = [
                {
                    "Batch": f"#{r['listing_id']}",
                    "Date": r["cooked_at"][:16].replace("T", " "),
                    "Donor Kitchen": r["donor_name"],
                    "Destination NGO": r.get("ngo_name") or "Verified Mysuru NGO",
                    "Food Item": r["food_item"],
                    "Allergens": _allergen_table_cell(r.get("allergens"), r.get("allergen_notes")),
                    "Meals": r["quantity"],
                    "Delivery Proof": "Photo + PIN" if r.get("delivery_photo_name") else "PIN Verified",
                }
                for r in data["completed_deliveries"]
            ]
            c_sel, c_dl = st.columns([1.6, 1])
            trip_ids = [int(r["listing_id"]) for r in data["completed_deliveries"]]
            trip_map = {int(r["listing_id"]): r for r in data["completed_deliveries"]}
            chosen_trip_id = c_sel.selectbox(
                "Download FSSAI Chain-of-Custody Receipt",
                options=trip_ids,
                format_func=lambda tid: f"Batch #{tid} · {trip_map[tid]['food_item']} ({trip_map[tid]['quantity']} meals)",
                label_visibility="collapsed",
                key="drv_cert_select",
            )
            cert_html = build_fssai_handover_certificate_html(chosen_trip_id, db_path=DEFAULT_DB_PATH)
            c_dl.download_button(
                "Download FSSAI Receipt (HTML)",
                data=cert_html,
                file_name=f"fssai_handover_batch_{chosen_trip_id}.html",
                mime="text/html",
                use_container_width=True,
                key=f"drv_download_cert_{chosen_trip_id}",
            )
            render_styled_table(completed_rows)

        st.markdown('<div class="sl-section-title">Mysuru Volunteer Driver Impact Leaderboard</div>', unsafe_allow_html=True)
        leaderboards = get_impact_leaderboards(db_path=DEFAULT_DB_PATH)
        if leaderboards["top_drivers"]:
            render_styled_table(leaderboards["top_drivers"])


# =============================================================================
# ADMIN FULL-CRUD APPROVED NGOs MANAGEMENT PAGE
# =============================================================================
def render_admin_ngo_management(
    current_radius: float,
    center_lat: float,
    center_lng: float,
    theme_mode: str,
    header_ctx: str,
) -> None:
    """Render Admin full-CRUD Approved NGOs page: Add, Edit, Approve, Suspend, and OSM map preview."""
    render_page_header(
        section="NGO Management",
        title="Approved Mysuru NGOs & Partner Directory",
        subtitle="Add new Mysuru NGO partners, edit capacity, neighborhood, dietary policy (Veg-Only vs Veg & Non-Veg), and approve or suspend registrations live.",
        context_text=header_ctx,
        breadcrumb_prefix="SurplusLink · Admin",
    )

    if st.session_state.get("last_feedback"):
        fb_kind, fb_msg = st.session_state["last_feedback"]
        render_callout(fb_msg, kind=fb_kind)
        st.session_state["last_feedback"] = None

    all_ngos = get_ngo_stats(db_path=DEFAULT_DB_PATH)
    pending_signups = get_pending_signups(db_path=DEFAULT_DB_PATH)
    verified_list = [n for n in all_ngos if n["verification_status"] == "verified"]
    pending_list = [n for n in all_ngos if n["verification_status"] == "pending"]
    suspended_list = [n for n in all_ngos if n["verification_status"] == "suspended"]
    total_cap = sum(int(n["capacity"]) for n in verified_list)

    render_kpi_grid(
        [
            {"label": "Verified NGOs", "value": f"{len(verified_list)}", "sub": "Eligible for live matching", "tone": "positive"},
            {
                "label": "Pending Approvals",
                "value": f"{len(pending_list) + len(pending_signups)}",
                "sub": f"{len(pending_list)} NGO(s) · {len(pending_signups)} signup(s)",
                "tone": "warn" if (pending_list or pending_signups) else "",
            },
            {"label": "Suspended NGOs", "value": f"{len(suspended_list)}", "sub": "Paused from alerts"},
            {"label": "Verified Meal Capacity", "value": f"{total_cap:,}", "sub": "Combined Mysuru capacity"},
        ]
    )

    # 0. SELF-SERVICE SIGNUP APPROVAL QUEUE (DONOR, NGO, VOLUNTEER DRIVER)
    if pending_signups:
        st.markdown(
            f'<div class="sl-section-title">Pending Self-Service Account Applications ({len(pending_signups)})</div>',
            unsafe_allow_html=True,
        )
        for app_row in pending_signups:
            uid = int(app_row["user_id"])
            role_label = {"donor": "Donor Kitchen", "ngo": "NGO Partner", "driver": "Volunteer Driver"}.get(
                app_row["role"], app_row["role"].title()
            )
            detail_bits = [f"Location: {app_row.get('applicant_location') or 'Mysuru'}"]
            if app_row["role"] == "driver":
                detail_bits.append(
                    f"Vehicle: {app_row.get('vehicle_type') or 'Hatchback'} (Cap {app_row.get('vehicle_capacity') or 80} meals)"
                )
            elif app_row["role"] == "ngo":
                detail_bits.append(f"Cap {app_row.get('ngo_capacity') or 100} meals")
                detail_bits.append("Veg-Only" if app_row.get("ngo_veg_only") else "Veg & Non-Veg")
                if app_row.get("ngo_reg_id"):
                    detail_bits.append(f"Reg {app_row['ngo_reg_id']}")
            if app_row.get("applicant_notes"):
                detail_bits.append(str(app_row["applicant_notes"]))

            s_info, s_app, s_rej = st.columns([3.2, 1, 0.9])
            s_info.markdown(f"**{app_row['display_name']}** (`@{app_row['username']}`) · **{role_label}**")
            s_info.caption(" · ".join(detail_bits))
            if s_app.button("Approve Account", key=f"approve_signup_{uid}", type="primary", use_container_width=True):
                res = review_pending_signup(uid, approve=True, db_path=DEFAULT_DB_PATH)
                st.session_state["last_feedback"] = (
                    "success",
                    f"Approved **{res['display_name']}** (`@{res['username']}`, {role_label}). They can now sign into their portal immediately.",
                )
                st.rerun()
            if s_rej.button("Reject", key=f"reject_signup_{uid}", use_container_width=True):
                res = review_pending_signup(uid, approve=False, db_path=DEFAULT_DB_PATH)
                st.session_state["last_feedback"] = (
                    "warn",
                    f"Rejected signup application for **{res['display_name']}** (`@{res['username']}`).",
                )
                st.rerun()
        st.markdown("---")

    # 1. ADD NEW MYSURU NGO (CREATE)
    with st.expander("Add New Mysuru NGO Partner (Auto-Provisions NGO Login)", expanded=False):
        with st.form("admin_add_ngo_form"):
            a1, a2 = st.columns(2)
            new_name = a1.text_input("Organization Name", placeholder="e.g., Brindavan Relief Kitchen Mysuru")
            new_loc = a2.selectbox("Mysuru Neighborhood", options=list(MYSURU_NEIGHBORHOOD_OPTIONS))

            a3, a4, a5, a5b = st.columns(4)
            new_cap = a3.number_input("Meal Capacity", min_value=20, max_value=1000, value=120, step=10)
            new_reg = a4.text_input("Registration ID", placeholder="NGO-MYS-9042")
            new_phone = a5.text_input("WhatsApp Phone", placeholder="+919845099999")
            new_status = a5b.selectbox("Initial Verification Status", options=["verified", "pending"], format_func=lambda s: s.title())

            a6, a7 = st.columns(2)
            new_veh = a6.checkbox("Operates own pickup vehicle", value=True)
            new_veg_only = a7.checkbox("Veg-Only dietary policy (blocks Non-Veg alerts)", value=False)

            new_docs = st.text_input(
                "Compliance & Document Notes",
                value="Trust Deed verified · FSSAI Handler Permit audited",
            )
            add_submit = st.form_submit_button("Add Mysuru NGO & Create Login", type="primary")

        if add_submit:
            try:
                created = create_ngo_with_account(
                    name=new_name,
                    location=new_loc,
                    capacity=int(new_cap),
                    has_vehicle=bool(new_veh),
                    veg_only=bool(new_veg_only),
                    registration_id=new_reg,
                    documents_note=new_docs,
                    verification_status=new_status,
                    contact_phone=new_phone,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["last_feedback"] = (
                    "success",
                    f"Added **{created['name']}** ({new_loc}, {created['verification_status'].upper()}). "
                    f"NGO Portal login provisioned: username **{created['username']}** (default demo passcode `ngo123`).",
                )
                st.rerun()
            except ValueError as exc:
                render_callout(str(exc), kind="danger")

    # 2. FILTER & DIRECTORY TABLE (READ)
    st.markdown('<div class="sl-section-title">Mysuru NGO Directory</div>', unsafe_allow_html=True)
    flt1, flt2 = st.columns([2, 1])
    search_ngo = flt1.text_input(
        "Search NGO name, Mysuru area, or registration ID",
        placeholder="Filter NGOs...",
        key="admin_ngo_search",
    ).strip().lower()
    status_tab = flt2.selectbox(
        "Status Filter",
        options=["All", "Verified", "Pending", "Suspended"],
        key="admin_ngo_status_filter",
    )

    filtered_ngos = []
    for n in all_ngos:
        st_name = n["verification_status"].title()
        if status_tab != "All" and st_name != status_tab:
            continue
        hay = f"{n['name']} {n['location']} {n.get('registration_id', '')} {n.get('documents_note', '')}".lower()
        if search_ngo and search_ngo not in hay:
            continue
        filtered_ngos.append(n)

    if not filtered_ngos:
        render_callout("No Mysuru NGOs match the selected filter.", kind="info")
    else:
        dir_rows = [
            {
                "NGO Name": n["name"],
                "Status": n["verification_status"].upper(),
                "Mysuru Area": n["location"],
                "Capacity": n["capacity"],
                "24h Load / Cap": f"{n.get('daily_load_meals', 0)} / {n.get('daily_cap_meals', max(120, int(n['capacity']) * 2))} ({n.get('daily_load_pct', 0):.0f}%)",
                "Dietary Policy": "Veg Only" if n.get("veg_only") else "Veg & Non-Veg",
                "Transport": "Own Vehicle" if n["has_vehicle"] else "Volunteer Needed",
                "Reliability": f"{n['smoothed_acceptance_rate'] * 100:.0f}%",
                "Reg ID": n.get("registration_id", "N/A"),
            }
            for n in filtered_ngos
        ]
        render_styled_table(dir_rows)

    # 3. QUICK APPROVE / SUSPEND & FULL INLINE EDIT (UPDATE)
    st.markdown('<div class="sl-section-title">Manage & Edit Selected NGO</div>', unsafe_allow_html=True)
    if all_ngos:
        ngo_ids = [int(n["ngo_id"]) for n in all_ngos]
        ngo_lookup = {int(n["ngo_id"]): n for n in all_ngos}
        selected_edit_id = st.selectbox(
            "Select NGO to Approve, Suspend, or Edit Profile",
            options=ngo_ids,
            format_func=lambda nid: f"{ngo_lookup[nid]['name']} ({ngo_lookup[nid]['verification_status'].upper()} · {ngo_lookup[nid]['location']})",
            key="admin_edit_ngo_select",
        )
        target = ngo_lookup[int(selected_edit_id)]
        t_status = target["verification_status"]

        q_info, q_btn1, q_btn2 = st.columns([3, 1, 1])
        with q_info:
            diet_txt = "Veg Only" if target.get("veg_only") else "Veg & Non-Veg"
            q_info.markdown(
                f"**{target['name']}** · Status: **{t_status.upper()}** · {diet_txt} · "
                f"Coords: `{target['latitude']:.4f}, {target['longitude']:.4f}`"
            )
            q_info.caption(f"Reg ID: {target.get('registration_id', 'N/A')} · {target.get('documents_note', '')}")

        with q_btn1:
            if t_status != "verified":
                if st.button("Approve NGO", key=f"crud_approve_{selected_edit_id}", type="primary", use_container_width=True):
                    set_ngo_verification_status(int(selected_edit_id), "verified", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("success", f"Approved **{target['name']}** for live Mysuru food-rescue matching.")
                    st.rerun()
            else:
                if st.button("Suspend NGO", key=f"crud_suspend_{selected_edit_id}", use_container_width=True):
                    set_ngo_verification_status(int(selected_edit_id), "suspended", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("warn", f"Suspended **{target['name']}**. They are now blocked from live offers.")
                    st.rerun()

        with q_btn2:
            if t_status == "suspended":
                if st.button("Move to Pending", key=f"crud_pending_{selected_edit_id}", use_container_width=True):
                    set_ngo_verification_status(int(selected_edit_id), "pending", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("info", f"Moved **{target['name']}** back to Pending Review.")
                    st.rerun()

        with st.form(f"edit_ngo_form_{selected_edit_id}"):
            e1, e2 = st.columns(2)
            ed_name = e1.text_input("Organization Name", value=target["name"])
            loc_options = list(MYSURU_NEIGHBORHOOD_OPTIONS)
            if target["location"] not in loc_options:
                loc_options.insert(0, target["location"])
            ed_loc = e2.selectbox("Mysuru Neighborhood", options=loc_options, index=loc_options.index(target["location"]))

            e3, e4, e5, e5b = st.columns(4)
            ed_cap = e3.number_input("Meal Capacity", min_value=10, max_value=1000, value=int(target["capacity"]), step=10)
            ed_reg = e4.text_input("Registration ID", value=str(target.get("registration_id", "")))
            ed_phone = e5.text_input("WhatsApp Phone", value=str(target.get("contact_phone") or ""))
            ed_status = e5b.selectbox(
                "Verification Status",
                options=["verified", "pending", "suspended"],
                index=["verified", "pending", "suspended"].index(t_status),
                format_func=lambda s: s.title(),
            )

            e6, e7 = st.columns(2)
            ed_veh = e6.checkbox("Operates own pickup vehicle", value=bool(target["has_vehicle"]))
            ed_veg_only = e7.checkbox("Veg-Only dietary policy", value=bool(target.get("veg_only")))

            ed_docs = st.text_input("Compliance & Document Notes", value=str(target.get("documents_note", "")))
            save_edit = st.form_submit_button("Save NGO Profile Changes", type="primary")

        if save_edit:
            try:
                updated = update_ngo_profile(
                    ngo_id=int(selected_edit_id),
                    name=ed_name,
                    location=ed_loc,
                    capacity=int(ed_cap),
                    has_vehicle=bool(ed_veh),
                    veg_only=bool(ed_veg_only),
                    registration_id=ed_reg,
                    documents_note=ed_docs,
                    verification_status=ed_status,
                    contact_phone=ed_phone,
                    db_path=DEFAULT_DB_PATH,
                )
                st.session_state["last_feedback"] = (
                    "success",
                    f"Updated **{updated['name']}** ({updated['location']}, Cap {updated['capacity']} meals, "
                    f"{'Veg-Only' if updated['veg_only'] else 'Veg & Non-Veg'}, {updated['verification_status'].upper()}).",
                )
                st.rerun()
            except Exception as exc:
                render_callout(str(exc), kind="danger")

    st.markdown('<div class="sl-section-title">Live Mysuru NGO Spatial Coverage (OpenStreetMap)</div>', unsafe_allow_html=True)
    overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
    render_mysuru_osm_map(
        center_lat=center_lat,
        center_lng=center_lng,
        radius_km=current_radius,
        ngos=overlay["ngos"],
        kitchens=overlay["kitchens"],
        routes=overlay["active_routes"],
        theme_mode=theme_mode,
        height_px=400,
        focus_label="Mysuru NGO Coverage Zone",
    )

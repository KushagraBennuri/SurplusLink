"""Role-focused Donor, NGO, Volunteer Driver, and Admin NGO Management views for SurplusLink Mysuru."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, Iterator

import streamlit as st

from db import (
    DEFAULT_DB_PATH,
    FSSAI_ALLERGENS,
    FSSAI_STORAGE_MODES,
    LARGE_ORDER_SPLIT_THRESHOLD,
    MIN_SURPLUS_PORTIONS,
    MYSURU_NEIGHBORHOOD_OPTIONS,
    NON_PERISHABLE_STORAGE_MODES,
    PICKUP_WINDOW_MINUTES,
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
    validate_food_name_and_suggest,
    validate_portion_count,
)
from ml_engine import rank_drivers_with_ml
from osm_map import render_mysuru_osm_map
from ui_theme import (
    render_batch_card_header,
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

CONTAINER_PRESET_OPTIONS = (
    "Auto-detect from photo / description",
    "Full Catering Steel Tray (GN 1/1 · ~28 portions each)",
    "Half Catering Steel Tray (GN 1/2 · ~14 portions each)",
    "Large Biryani Handi / Degchi (~45 portions each)",
    "Medium Steel Vessel / Patila (~22 portions each)",
    "Individual Meal Boxes (1 portion each)",
    "10 kg Dry Ration Sacks (~25 meal equivalents each)",
)


@contextmanager
def _action_panel(label: str) -> Iterator[Any]:
    """Use native st.popover when available, falling back cleanly to st.expander."""
    if hasattr(st, "popover"):
        with st.popover(label, use_container_width=True) as panel:
            yield panel
    else:
        with st.expander(label, expanded=False) as panel:
            yield panel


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
            f"**{prev_ngo}** {reason_phrase} (ML reliability updated). Opened **Broadcast Pool** to: {joined}.",
        )
    if res.get("reassigned"):
        return (
            "warn",
            f"**{prev_ngo}** {reason_phrase} (ML reliability updated). Alerted **{res['ngo_name']}** (Priority #{res['escalated_rank']}).",
        )
    return (
        "danger",
        f"**{prev_ngo}** {reason_phrase} (ML reliability updated). {res.get('reason', 'No remaining verified NGOs in radius.')}",
    )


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


# =============================================================================
# UNIFIED SINGLE-BAR + SINGLE-SUBMIT SURPLUS COMPOSER (DONOR & ADMIN)
# =============================================================================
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
    quick_templates: list[dict[str, Any]] | None = None,
    extra_admin_tests_fn: Callable[[], None] | None = None,
) -> None:
    """Unified single-input-bar (text + speech) with 2-step AI Review Before Posting.

    Step 1: One unified text + speech input bar with photo/vessel & example popovers and
    a single 'Analyze & Review Batch' CTA (plus an optional manual-entry toggle).
    Step 2: Editable AI Review Card displaying extracted dish, portions, dietary policy,
    storage temp check, AI expiry recommendation, detected allergens, multi-NGO split
    plan, and FSSAI attestation before the single 'Confirm & Post Surplus Batch' button.
    """
    k_note = f"{prefix}_note"
    k_parsed_note = f"{prefix}_last_parsed_note"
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
    k_allergens = f"{prefix}_allergens"
    k_allergen_notes = f"{prefix}_allergen_notes"
    k_offline = f"{prefix}_offline_mode"
    k_blocked = f"{prefix}_blocked_validation"
    k_qty_error = f"{prefix}_qty_error"
    k_review_active = f"{prefix}_review_active"
    k_expiry_ai_h = f"{prefix}_expiry_ai_hours"
    k_expiry_reason = f"{prefix}_expiry_reason"
    k_ai_summary = f"{prefix}_ai_summary"

    defaults: dict[str, Any] = {
        k_note: "",
        k_parsed_note: "",
        k_food: "",
        k_qty: int(st.session_state.get("ai_quantity", 50)),
        k_veg: True,
        k_diet_sel: "Vegetarian",
        k_perish: "perishable",
        k_safe: 4.0,
        k_pmin: None,
        k_pmax: None,
        k_pnote: "",
        k_status: None,
        k_expiry_ok: True,
        k_donor_loc: default_location,
        k_enable_split: False,
        k_allergens: [],
        k_allergen_notes: "",
        k_offline: False,
        k_blocked: None,
        k_qty_error: "",
        k_review_active: False,
        k_expiry_ai_h: 4.0,
        k_expiry_reason: "",
        k_ai_summary: "",
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val

    pending_apply_key = f"{prefix}_pending_composer_apply"
    queued = st.session_state.get(pending_apply_key)
    if isinstance(queued, dict) and queued:
        if "note" in queued:
            st.session_state[k_note] = str(queued["note"])
        if "food" in queued:
            st.session_state[k_food] = str(queued["food"])
        if "qty" in queued:
            new_qty = max(1, min(600, int(queued["qty"])))
            st.session_state[k_qty] = new_qty
            if new_qty > LARGE_ORDER_SPLIT_THRESHOLD:
                st.session_state[k_enable_split] = True
        if "is_veg" in queued:
            new_veg = bool(queued["is_veg"])
            st.session_state[k_veg] = new_veg
            st.session_state[k_diet_sel] = "Vegetarian" if new_veg else "Non-Vegetarian"
        if "perish" in queued:
            st.session_state[k_perish] = (
                "non_perishable" if str(queued["perish"]) == "non_perishable" else "perishable"
            )
        if "safe_hours" in queued:
            st.session_state[k_safe] = float(queued["safe_hours"])
        if "allergens" in queued:
            st.session_state[k_allergens] = [
                a for a in (queued.get("allergens") or []) if a in FSSAI_ALLERGENS
            ]
        if "allergen_notes" in queued:
            st.session_state[k_allergen_notes] = str(queued.get("allergen_notes") or "")
        if "review_active" in queued:
            st.session_state[k_review_active] = bool(queued["review_active"])
        if "pmin" in queued:
            st.session_state[k_pmin] = queued["pmin"]
        if "pmax" in queued:
            st.session_state[k_pmax] = queued["pmax"]
        if "pnote" in queued:
            st.session_state[k_pnote] = str(queued.get("pnote") or "")
        if "expiry_ai_h" in queued:
            st.session_state[k_expiry_ai_h] = float(queued["expiry_ai_h"])
        if "expiry_reason" in queued:
            st.session_state[k_expiry_reason] = str(queued.get("expiry_reason") or "")
        if "ai_summary" in queued:
            st.session_state[k_ai_summary] = str(queued.get("ai_summary") or "")
        st.session_state[pending_apply_key] = None

    pending_food_key = f"{prefix}_pending_food_fix"
    if st.session_state.get(pending_food_key):
        fix_name = str(st.session_state[pending_food_key])
        fix_qty = int(st.session_state.get(k_qty, 50))
        fix_perish = str(st.session_state.get(k_perish, "perishable"))
        fix_veg = bool(st.session_state.get(k_veg, True))
        fix_exp = suggest_expiry_window(
            food_name=fix_name,
            perishability_type=fix_perish,
            storage_mode=list(NON_PERISHABLE_STORAGE_MODES)[0] if fix_perish == "non_perishable" else list(FSSAI_STORAGE_MODES)[0],
            is_veg=fix_veg,
            offline_mode=bool(st.session_state.get(k_offline, False)),
        )
        rec_h = float(fix_exp.get("recommended_hours", 4.0))
        st.session_state[k_food] = fix_name
        st.session_state[k_note] = f"{fix_qty} portions of {fix_name}"
        st.session_state[k_parsed_note] = st.session_state[k_note]
        st.session_state[k_allergens] = [a for a in infer_allergens_from_food(fix_name)[0] if a in FSSAI_ALLERGENS]
        st.session_state[k_safe] = rec_h
        st.session_state[k_expiry_ai_h] = rec_h
        st.session_state[k_expiry_reason] = str(fix_exp.get("reason") or "")
        st.session_state[k_ai_summary] = f"Loaded suggestion **{fix_name}** ({fix_qty} portions). Review details below before posting."
        st.session_state[k_review_active] = True
        st.session_state[k_blocked] = None
        st.session_state[pending_food_key] = None

    # ---- SINGLE UNIFIED INPUT BAR (TEXT + SPEECH) ----
    resolved_theme = (
        theme_mode
        or st.session_state.get("theme_mode")
        or str(st.session_state.get("theme_label", "light")).lower()
    )
    or_status = get_openrouter_status()

    with st.container(border=True):
        note_val = st.text_input(
            "Surplus food note",
            key=k_note,
            label_visibility="collapsed",
            placeholder="Type or speak surplus food (e.g., 50 veg pulao ready now, safe 4 hours — English / Kannada / Hindi)",
        )
        render_browser_voice_dictation_widget(
            theme_mode="dark" if resolved_theme == "dark" else "light",
        )

        tb1, tb2, tb3 = st.columns(3)
        with tb1:
            with _action_panel("Attach Photo / Vessels"):
                uploaded_photo = st.file_uploader(
                    "Food / Vessel Photo",
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"{prefix}_photo_up",
                )
                container_choice = st.selectbox(
                    "Container / Vessel Type",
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
        with tb2:
            with _action_panel("Examples & Templates"):
                st.caption("Fill the bar with a sample or load a preset into Review.")
                if st.button("Kannada Sample (ಕನ್ನಡ)", use_container_width=True, key=f"{prefix}_load_kn"):
                    st.session_state[pending_apply_key] = {"note": KANNADA_SAMPLE_NOTE, "review_active": False}
                    st.rerun()
                if st.button("Hindi Sample (हिन्दी)", use_container_width=True, key=f"{prefix}_load_hi"):
                    st.session_state[pending_apply_key] = {"note": HINDI_SAMPLE_NOTE, "review_active": False}
                    st.rerun()
                if st.button("300-Meal Multi-NGO Split", use_container_width=True, key=f"{prefix}_load_split"):
                    st.session_state[pending_apply_key] = {
                        "note": "300 portions of wedding veg pulao and mysore pak ready now, hot held, safe for 4 hours",
                        "review_active": False,
                    }
                    st.rerun()
                if st.button("Dry Ration Packs (48h)", use_container_width=True, key=f"{prefix}_load_dry"):
                    st.session_state[pending_apply_key] = {
                        "note": "120 meal packs of sealed basmati rice, toor dal, and dry biscuits in unopened cartons, safe 48 hours",
                        "review_active": False,
                    }
                    st.rerun()
                if quick_templates:
                    st.markdown("---")
                    st.caption("Load preset into Review:")
                    for t_idx, tmpl in enumerate(quick_templates):
                        if st.button(tmpl["label"], use_container_width=True, key=f"{prefix}_qtmpl_{t_idx}"):
                            kw = tmpl["kwargs"]
                            t_food = str(kw.get("food_item") or "")
                            t_qty = int(kw.get("quantity") or 50)
                            t_veg = bool(kw.get("is_veg", True))
                            t_safe = float(kw.get("safe_hours") or 4.0)
                            t_perish = str(kw.get("perishability_type") or "perishable")
                            t_all = list(kw.get("allergens") or [])
                            st.session_state[pending_apply_key] = {
                                "note": f"{t_qty} portions of {t_food}, {'veg' if t_veg else 'non-veg'}, safe {t_safe:.0f} hours",
                                "food": t_food,
                                "qty": t_qty,
                                "is_veg": t_veg,
                                "perish": t_perish,
                                "safe_hours": t_safe,
                                "allergens": t_all,
                                "allergen_notes": str(kw.get("allergen_notes") or ""),
                                "expiry_ai_h": t_safe,
                                "expiry_reason": f"Preset recommendation for {t_food} ({t_safe:.1f}h).",
                                "ai_summary": f"Loaded template **{t_food}** ({t_qty} portions). Verify details below before posting.",
                                "review_active": True,
                            }
                            st.rerun()
                if extra_admin_tests_fn is not None:
                    st.markdown("---")
                    extra_admin_tests_fn()

        with tb3:
            offline_mode = st.toggle(
                "Offline Parser Only",
                key=k_offline,
            )
            engine_lbl = (
                "Offline Local Parser"
                if offline_mode
                else (f"OpenRouter ({or_status['model']})" if or_status["configured"] else "Instant Local Parser")
            )
            st.caption(f"Engine: {engine_lbl}")

    # ---- FEEDBACK & GIBBERISH SUGGESTIONS (ONLY WHEN NEEDED) ----
    if st.session_state.get(k_status):
        st_kind, st_msg = st.session_state[k_status]
        render_callout(st_msg, kind=st_kind)
        st.session_state[k_status] = None

    if st.session_state.get(k_qty_error):
        render_callout(
            str(st.session_state[k_qty_error]),
            kind="danger",
            title="Insufficient Portions",
        )

    blocked = st.session_state.get(k_blocked)
    if isinstance(blocked, dict) and blocked.get("reason"):
        render_callout(
            f"**{blocked['reason']}** Choose one of the valid suggestions below or edit your input bar.",
            kind="danger",
            title="Food Name Check",
        )
        sugg_list = list(blocked.get("suggestions") or [])[:3]
        if sugg_list:
            sg_cols = st.columns(len(sugg_list))
            for idx, suggestion in enumerate(sugg_list):
                if sg_cols[idx].button(
                    f"Use: {suggestion}",
                    key=f"{prefix}_sugg_{idx}_{abs(hash(suggestion)) % 10000}",
                    use_container_width=True,
                ):
                    st.session_state[pending_food_key] = suggestion
                    st.rerun()

    # ---- STEP 1 BUTTON: ANALYZE & REVIEW BEFORE POSTING ----
    review_active = bool(st.session_state.get(k_review_active))
    analyze_btn_label = "Re-Analyze Input" if review_active else "Analyze & Review Batch"
    analyze_btn_type = "secondary" if review_active else "primary"

    c_an, c_man = st.columns([2.2, 1]) if not review_active else (st.columns([1])[0], None)
    analyze_clicked = c_an.button(
        analyze_btn_label,
        type=analyze_btn_type,
        use_container_width=True,
        key=f"{prefix}_analyze_btn",
    )
    manual_clicked = False
    if not review_active and c_man is not None:
        manual_clicked = c_man.button(
            "Manual Entry Form",
            use_container_width=True,
            key=f"{prefix}_manual_open",
        )

    if manual_clicked:
        st.session_state[k_qty_error] = ""
        manual_qty = int(st.session_state.get(k_qty) or 50)
        st.session_state[pending_apply_key] = {
            "food": str(st.session_state.get(k_food) or "Vegetable Pulao & Kurma"),
            "qty": manual_qty if manual_qty >= MIN_SURPLUS_PORTIONS else 50,
            "ai_summary": "Manual entry mode — review and edit all fields below before posting.",
            "review_active": True,
        }
        st.rerun()

    if analyze_clicked:
        clean_note = (note_val or "").strip()
        img_bytes = uploaded_photo.getvalue() if uploaded_photo is not None else None
        img_mime = (uploaded_photo.type if uploaded_photo is not None else "image/jpeg") or "image/jpeg"

        if not clean_note and img_bytes is None and container_choice.startswith("Auto-detect"):
            render_callout(
                "Type or speak your surplus food details in the bar above (e.g., '50 veg pulao ready now, safe 4 hours'), or attach a vessel photo.",
                kind="warn",
            )
            return

        with st.spinner("Analyzing surplus food, portion estimate, allergens & FSSAI safety..."):
            parsed = parse_surplus_intake(
                text=clean_note,
                image_bytes=img_bytes,
                image_mime=img_mime,
                offline_mode=bool(offline_mode),
            )
            ext_food = str(parsed.get("food_name") or "").strip() or clean_note
            ext_perish = "non_perishable" if str(parsed.get("perishability_type")) == "non_perishable" else "perishable"
            ext_veg = bool(parsed.get("is_veg", True))
            ext_qty = max(1, min(600, int(parsed.get("quantity") or 50)))

            p_min, p_max, p_note = None, None, ""
            if img_bytes is not None or not container_choice.startswith("Auto-detect"):
                hint_str = "" if container_choice.startswith("Auto-detect") else f"{int(vessel_count)} x {container_choice}"
                est = estimate_portions_from_input(
                    text=clean_note or ext_food,
                    container_hint=hint_str,
                    image_bytes=img_bytes,
                    image_mime=img_mime,
                    perishability_type=ext_perish,
                    offline_mode=bool(offline_mode),
                )
                p_min = int(est["min_portions"])
                p_max = int(est["max_portions"])
                p_note = f"Est. {est['estimated_portions']} portions ({p_min}–{p_max}) · {est['vessel_summary']}"
                if not parsed.get("quantity_explicit", False) and int(est["estimated_portions"]) > 0:
                    ext_qty = max(1, min(600, int(est["estimated_portions"])))

            port_val = validate_portion_count(ext_qty, minimum=MIN_SURPLUS_PORTIONS)
            if not port_val["is_valid"]:
                st.session_state[pending_apply_key] = None
                st.session_state[k_qty_error] = port_val["reason"]
                st.session_state[k_blocked] = None
                st.session_state[k_qty] = ext_qty
                st.session_state[k_review_active] = False
                st.rerun()
                return

            val_res = validate_food_name_and_suggest(
                ext_food,
                perishability_type=ext_perish,
                offline_mode=bool(offline_mode),
            )
            if not val_res.get("is_valid"):
                st.session_state[k_qty_error] = ""
                st.session_state[k_blocked] = val_res
                st.session_state[k_qty] = ext_qty
                st.session_state[k_veg] = ext_veg
                st.session_state[k_perish] = ext_perish
                st.session_state[k_review_active] = False
                st.rerun()
                return

            st.session_state[k_qty_error] = ""
            st.session_state[k_blocked] = None
            default_storage = (
                list(NON_PERISHABLE_STORAGE_MODES)[0]
                if ext_perish == "non_perishable"
                else list(FSSAI_STORAGE_MODES)[0]
            )
            expiry_advice = suggest_expiry_window(
                food_name=ext_food,
                perishability_type=ext_perish,
                storage_mode=default_storage,
                is_veg=ext_veg,
                offline_mode=bool(offline_mode),
            )
            rec_hours = float(expiry_advice.get("recommended_hours", expiry_advice.get("suggested_hours", 4.0)))
            safe_val = float(parsed.get("safe_hours") or rec_hours)
            if ext_perish == "non_perishable" and safe_val < 12.0:
                safe_val = max(24.0, rec_hours)

            inferred_all, _ = infer_allergens_from_food(ext_food, clean_note)
            parsed_all = list(parsed.get("allergens") or [])
            merged_all = sorted(set(inferred_all + parsed_all))
            all_notes = str(parsed.get("allergen_notes") or "").strip()

            summary_parts = [
                f"**{ext_food}**",
                f"**{ext_qty} meals**",
                "Veg" if ext_veg else "Non-Veg",
                "Non-Perishable" if ext_perish == "non_perishable" else "Perishable",
                f"Safe {safe_val:.1f}h",
            ]
            if p_note:
                summary_parts.append(p_note)
            if merged_all:
                summary_parts.append(f"Allergens: {', '.join(merged_all)}")

            st.session_state[pending_apply_key] = {
                "food": ext_food,
                "qty": ext_qty,
                "is_veg": ext_veg,
                "perish": ext_perish,
                "safe_hours": safe_val,
                "allergens": merged_all,
                "allergen_notes": all_notes,
                "pmin": p_min,
                "pmax": p_max,
                "pnote": p_note,
                "expiry_ai_h": rec_hours,
                "expiry_reason": str(expiry_advice.get("reason") or ""),
                "ai_summary": "AI extracted: " + " · ".join(summary_parts) + ". Check and adjust any field below before posting.",
                "review_active": True,
            }
            st.rerun()

    # ---- STEP 2: EDITABLE AI REVIEW CARD BEFORE POSTING ----
    if st.session_state.get(k_review_active):
        st.markdown('<div class="sl-section-title">Step 2 · Review &amp; Confirm Before Posting</div>', unsafe_allow_html=True)
        with st.container(border=True):
            if st.session_state.get(k_ai_summary):
                render_callout(str(st.session_state[k_ai_summary]), kind="info", title="AI Intake Check")

            perish_choice = st.radio(
                "Food Category",
                options=["perishable", "non_perishable"],
                format_func=lambda v: (
                    "Perishable (Cooked / Fresh — Urgent)"
                    if v == "perishable"
                    else "Non-Perishable (Packaged / Dry — 24h–72h)"
                ),
                horizontal=True,
                key=k_perish,
            )
            is_non_perish = perish_choice == "non_perishable"

            if donor_options is not None:
                dc1, dc2 = st.columns(2)
                resolved_donor_name = dc1.selectbox("Donor Kitchen", options=donor_options, key=f"{prefix}_donor_sel")
                pickup_area = dc2.text_input("Pickup Area (Mysuru)", key=k_donor_loc)
            else:
                resolved_donor_name = default_donor_name
                pickup_area = st.text_input("Pickup Area (Mysuru)", key=k_donor_loc)

            fc1, fc2, fc3 = st.columns([2, 1, 1])
            final_food_in = fc1.text_input(
                "Dish / Food Item",
                key=k_food,
                placeholder="Verified dish name",
            )
            quantity_override = int(
                fc2.number_input("Portions", min_value=1, max_value=600, step=1, key=k_qty)
            )
            diet_label = fc3.selectbox("Diet Type", options=["Vegetarian", "Non-Vegetarian"], key=k_diet_sel)
            is_veg_override = diet_label == "Vegetarian"
            st.session_state[k_veg] = is_veg_override

            if quantity_override < MIN_SURPLUS_PORTIONS:
                render_callout(
                    f"Insufficient portions: entered {quantity_override} portion(s). Minimum {MIN_SURPLUS_PORTIONS} portions required for surplus dispatch.",
                    kind="danger",
                    title="Insufficient Portions",
                )

            if st.session_state.get(k_pnote):
                st.caption(f"Portion estimate: {st.session_state[k_pnote]}")

            if is_non_perish:
                storage_mode_val = st.selectbox(
                    "Packaged / Dry Storage Condition",
                    options=list(NON_PERISHABLE_STORAGE_MODES),
                    key=f"{prefix}_storage_dry",
                )
                parsed_temp_val: float | None = None
                temp_valid = True
                temp_err = ""
                hours_since_cooked_val = 0.0
            else:
                sc1, sc2, sc3 = st.columns([1.4, 1, 1])
                storage_mode_val = sc1.selectbox(
                    "FSSAI Storage Mode",
                    options=list(FSSAI_STORAGE_MODES),
                    key=f"{prefix}_storage_fresh",
                )
                temp_raw = sc2.text_input(
                    "Measured Temp °C (Optional)",
                    placeholder="e.g. 68 or 4",
                    key=f"{prefix}_temp_in",
                )
                hours_since_cooked_val = float(
                    sc3.slider("Hours Since Cooked", 0.0, 6.0, 0.5, 0.5, key=f"{prefix}_hrs_cooked")
                )
                temp_valid, parsed_temp_val, temp_err = _parse_optional_temp(temp_raw)

            al1, al2 = st.columns([1.4, 1])
            selected_allergens = al1.multiselect(
                "Allergens (Informational Warning to NGOs)",
                options=list(FSSAI_ALLERGENS),
                key=k_allergens,
            )
            allergen_notes_val = al2.text_input(
                "Allergen / Cross-Contact Notes",
                key=k_allergen_notes,
                placeholder="Optional notes...",
            )

            min_h = 12.0 if is_non_perish else 1.0
            max_h = 72.0 if is_non_perish else 8.0
            step_h = 6.0 if is_non_perish else 0.5
            if float(st.session_state[k_safe]) < min_h or float(st.session_state[k_safe]) > max_h:
                st.session_state[k_safe] = 24.0 if is_non_perish else 4.0
            safe_hours_override = float(
                st.slider("Safe Collection Window (hours)", min_h, max_h, step=step_h, key=k_safe)
            )
            ai_rec_h = float(st.session_state.get(k_expiry_ai_h) or (24.0 if is_non_perish else 4.0))
            if st.session_state.get(k_expiry_reason):
                st.caption(f"AI Expiry Guidance ({ai_rec_h:.1f}h suggested): {st.session_state[k_expiry_reason]}")

            expiry_approved_flag = True
            if not is_non_perish and safe_hours_override > max(ai_rec_h + 0.5, 4.5):
                expiry_approved_flag = st.checkbox(
                    f"Approve extended window ({safe_hours_override:.1f}h exceeds AI-suggested {ai_rec_h:.1f}h)",
                    value=True,
                    key=k_expiry_ok,
                )

            d_lat, d_lng = resolve_mysuru_coords(pickup_area.strip() or default_location)
            use_multi_split = st.checkbox(
                f"Split across multiple Mysuru NGOs (auto-enabled above {LARGE_ORDER_SPLIT_THRESHOLD} meals)",
                key=k_enable_split,
            )
            custom_splits_payload: list[dict[str, int]] | None = None
            split_sum_valid = True
            if use_multi_split:
                forced_plan = plan_multi_ngo_split(
                    quantity=quantity_override,
                    is_veg=is_veg_override,
                    donor_lat=d_lat,
                    donor_lng=d_lng,
                    max_distance_km=current_radius,
                    perishability_type=perish_choice,
                    force_split=True,
                    db_path=DEFAULT_DB_PATH,
                )
                allocs = forced_plan.get("allocations", [])
                if len(allocs) >= 2:
                    edited_splits: list[dict[str, int]] = []
                    sp_cols = st.columns(min(3, len(allocs)))
                    for idx, alloc in enumerate(allocs):
                        val_q = int(
                            sp_cols[idx % len(sp_cols)].number_input(
                                f"{alloc['ngo_name']} (~{alloc['distance_km']:.1f} km)",
                                min_value=0,
                                max_value=quantity_override,
                                value=int(alloc["quantity"]),
                                step=5,
                                key=f"{prefix}_split_qty_{alloc['ngo_id']}_{quantity_override}_{len(allocs)}",
                            )
                        )
                        if val_q > 0:
                            edited_splits.append({"ngo_id": int(alloc["ngo_id"]), "quantity": val_q})
                    if sum(s["quantity"] for s in edited_splits) != quantity_override:
                        split_sum_valid = False
                        render_callout("Split quantities must sum to total portions.", kind="warn")
                    elif len(edited_splits) >= 2:
                        custom_splits_payload = edited_splits

            fssai_label = (
                "Safety Attestation: Packaged items are sealed, undamaged, and within best-before date."
                if is_non_perish
                else "FSSAI Attestation: Food was prepared hygienically today, kept covered, and is safe to eat."
            )
            fssai_ok = st.checkbox(fssai_label, value=True, key=f"{prefix}_fssai_chk")

            post_col, cancel_col = st.columns([2.2, 1])
            confirm_post_clicked = post_col.button(
                "Confirm & Post Surplus Batch",
                type="primary",
                use_container_width=True,
                key=f"{prefix}_submit_dispatch",
            )
            if cancel_col.button("Discard Review", use_container_width=True, key=f"{prefix}_discard_review"):
                st.session_state[k_review_active] = False
                st.rerun()

            if confirm_post_clicked:
                clean_food = (final_food_in or "").strip()
                if not clean_food:
                    render_callout("Enter a dish name before posting.", kind="warn")
                    return
                port_post_val = validate_portion_count(quantity_override, minimum=MIN_SURPLUS_PORTIONS)
                if not port_post_val["is_valid"]:
                    render_callout(port_post_val["reason"], kind="danger", title="Insufficient Portions")
                    return
                if not temp_valid:
                    render_callout(temp_err, kind="danger", title="Invalid Temperature")
                    return
                if not split_sum_valid:
                    render_callout("Multi-NGO split quantities must match the total portion count.", kind="warn")
                    return

                val_post = validate_food_name_and_suggest(
                    clean_food,
                    perishability_type=perish_choice,
                    offline_mode=bool(offline_mode),
                )
                if not val_post.get("is_valid"):
                    st.session_state[k_blocked] = val_post
                    st.rerun()
                    return

                auto_split_flag = bool(use_multi_split or quantity_override > LARGE_ORDER_SPLIT_THRESHOLD)
                ok, msg, lid = post_and_match_fn(
                    donor_name=resolved_donor_name,
                    location=pickup_area.strip() or default_location,
                    food_item=clean_food,
                    quantity=quantity_override,
                    is_veg=is_veg_override,
                    safe_hours=safe_hours_override,
                    hours_since_cooked=0.0 if is_non_perish else hours_since_cooked_val,
                    fssai_confirmed=bool(fssai_ok),
                    storage_mode=storage_mode_val,
                    temperature_c=parsed_temp_val,
                    perishability_type=perish_choice,
                    ai_suggested_expiry_hours=ai_rec_h,
                    expiry_approved=bool(expiry_approved_flag),
                    portion_estimate_min=st.session_state.get(k_pmin),
                    portion_estimate_max=st.session_state.get(k_pmax),
                    portion_estimate_note=st.session_state.get(k_pnote) or None,
                    allergens=selected_allergens,
                    allergen_notes=allergen_notes_val.strip() or None,
                    auto_split=auto_split_flag,
                    custom_splits=custom_splits_payload,
                )
                if ok and lid is not None:
                    st.session_state["last_feedback"] = ("success", msg)
                    st.session_state[pending_apply_key] = {
                        "note": "",
                        "food": "",
                        "allergens": [],
                        "allergen_notes": "",
                        "pmin": None,
                        "pmax": None,
                        "pnote": "",
                        "ai_summary": "",
                        "review_active": False,
                    }
                    if redirect_nav_key and redirect_section:
                        _queue_nav(redirect_nav_key, redirect_section)
                    st.rerun()
                else:
                    render_callout(msg, kind="danger", title="Safety Gate Refused Listing")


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
    """Render the decluttered Donor Portal scoped to the signed-in Mysuru kitchen."""
    summary = get_donor_summary(donor_name=donor_name, db_path=DEFAULT_DB_PATH)
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · Donor ({donor_name})"

    if section == "My Kitchen Overview":
        render_page_header(
            section="Overview",
            title=donor_name,
            subtitle=f"{donor_location} · Surplus rescue metrics and nearby NGO coverage.",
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
                {"label": "CO2e Avoided", "value": f"{summary['co2e_avoided_kg']:,.1f} kg", "sub": "2.5 kg CO2e per kg"},
                {
                    "label": "Active Dispatches",
                    "value": f"{summary['active_batches']}",
                    "sub": "Awaiting reply or pickup",
                    "tone": "positive" if summary["active_batches"] > 0 else "",
                },
            ]
        )

        tab_ov, tab_lb = st.tabs(["Coverage Map & Active Batches", "Donor Leaderboard"])
        with tab_ov:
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
                height_px=340,
                focus_label=f"{donor_name} ({donor_location})",
            )

            if not summary["active_listings"]:
                render_callout(
                    f"No active batches for **{donor_name}** right now. Use **Post Surplus** to list food.",
                    kind="info",
                )
            else:
                rows = []
                for item in summary["active_listings"]:
                    safe_dt = datetime.fromisoformat(item["safe_until"])
                    _, safe_label = _format_remaining(safe_dt, now)
                    if item["status"] == "claimed" and item["accepted_offer"]:
                        stage = f"Claimed by {item['accepted_offer']['ngo_name']}"
                    elif item["pending_broadcasts"]:
                        stage = f"Broadcast ({len(item['pending_broadcasts'])} NGOs)"
                    elif item["pending_priority"]:
                        stage = f"Offered to {item['pending_priority']['ngo_name']}"
                    else:
                        stage = item["status"].title()
                    rows.append(
                        {
                            "ID": f"#{item['id']}" + (f" ({item['split_label']})" if item.get("split_label") else ""),
                            "Food Item": item["food_item"],
                            "Portions": item["quantity"],
                            "Diet": "Veg" if item["is_veg"] else "Non-Veg",
                            "Allergens": _allergen_table_cell(item.get("allergens"), item.get("allergen_notes")),
                            "Status": stage,
                            "Safe Window": safe_label,
                        }
                    )
                render_styled_table(rows)

        with tab_lb:
            leaderboards = get_impact_leaderboards(db_path=DEFAULT_DB_PATH)
            if leaderboards["top_donors"]:
                render_styled_table(leaderboards["top_donors"])
            else:
                st.caption("Complete a food rescue delivery to appear on the leaderboard.")

    elif section == "Post Surplus":
        render_page_header(
            section="Post Surplus",
            title="Post Surplus Food",
            subtitle=f"Speak or type in English, Kannada, or Hindi for {donor_name} ({donor_location}).",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        quick_templates = [
            {
                "label": "50 Veg Pulao & Kurma (4h)",
                "kwargs": {
                    "donor_name": donor_name,
                    "location": donor_location,
                    "food_item": "Vegetable Pulao & Kurma",
                    "quantity": 50,
                    "is_veg": True,
                    "safe_hours": 4.0,
                    "allergens": ["Dairy / Milk", "Tree Nuts"],
                },
            },
            {
                "label": "45 Bisi Bele Bath (4h)",
                "kwargs": {
                    "donor_name": donor_name,
                    "location": donor_location,
                    "food_item": "Bisi Bele Bath",
                    "quantity": 45,
                    "is_veg": True,
                    "safe_hours": 4.0,
                    "allergens": ["Mustard"],
                },
            },
            {
                "label": "80 Sealed Dry Ration Packs (48h)",
                "kwargs": {
                    "donor_name": donor_name,
                    "location": donor_location,
                    "food_item": "Sealed Rice & Toor Dal Dry Ration Packs",
                    "quantity": 80,
                    "is_veg": True,
                    "safe_hours": 48.0,
                    "storage_mode": "Sealed Dry Goods (Ambient)",
                    "perishability_type": "non_perishable",
                    "allergens": [],
                },
            },
        ]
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
            quick_templates=quick_templates,
        )

    elif section == "Active Dispatches":
        render_page_header(
            section="Active Dispatches",
            title="Active Dispatches & Handover PIN",
            subtitle=f"Verify the 4-digit Handover PIN on arrival or manage open dispatches for {donor_name}.",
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
                f"No active batches for **{donor_name}**. Post a batch to begin matching.",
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
            _, safe_label = _format_remaining(safe_dt, now)
            accepted = item["accepted_offer"]
            pending_p = item["pending_priority"]
            pending_b = item["pending_broadcasts"]
            split_suffix = f" · {item['split_label']}" if item.get("split_label") else ""
            diet_str = "Veg" if item["is_veg"] else "Non-Veg"
            all_str = _allergen_table_cell(item.get("allergens"), item.get("allergen_notes"))
            temp_sub = _format_storage_temp(item.get("storage_mode"), item.get("temperature_c"))

            if item["status"] == "claimed" and accepted:
                p_dl = (
                    datetime.fromisoformat(item["pickup_deadline"])
                    if item.get("pickup_deadline")
                    else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
                )
                _, p_label = _format_window_countdown(p_dl, now, "Overdue")
                transport_lbl = item.get("assigned_driver") or (
                    "NGO Own Vehicle" if accepted["has_vehicle"] else "Awaiting Volunteer Driver"
                )
                render_batch_card_header(
                    title=f"Batch #{lid}{split_suffix} · {item['food_item']} ({item['quantity']} {diet_str})",
                    meta_lines=[
                        f"NGO: {accepted['ngo_name']} (~{accepted['distance_km']:.1f} km) · Transport: {transport_lbl}",
                        f"Pickup limit: {p_label} · Safe: {safe_label} · {temp_sub} · Allergens: {all_str}",
                    ],
                    pin_code=str(item.get("handover_pin") or "----"),
                )

                needs_vol = not bool(accepted["has_vehicle"])
                if item.get("assigned_driver"):
                    vol_opts = [item["assigned_driver"], "NGO Own Vehicle"]
                elif needs_vol:
                    vol_opts = ["Awaiting Volunteer Driver Accept", "NGO Own Vehicle"]
                else:
                    vol_opts = ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"]

                d_tr, d_pin, d_photo = st.columns([1.3, 0.9, 1.3])
                chosen_driver = d_tr.selectbox(
                    "Transport Status",
                    options=vol_opts,
                    index=0,
                    key=f"donor_drv_{lid}",
                )
                entered_pin = d_pin.text_input(
                    "4-Digit PIN",
                    max_chars=4,
                    placeholder="Enter PIN",
                    key=f"donor_pin_{lid}",
                )
                donor_proof_photo = d_photo.file_uploader(
                    "Optional Handover Photo",
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"donor_deliv_photo_{lid}",
                )

                act_confirm, act_wa, act_more = st.columns([1.4, 1.2, 1])
                confirm_clicked = act_confirm.button(
                    "Confirm Delivered",
                    key=f"donor_deliver_{lid}",
                    type="primary",
                    use_container_width=True,
                )
                with act_wa:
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
                    render_whatsapp_link_button(wa_claimed_url, label=f"WhatsApp {accepted['ngo_name']}")
                with act_more:
                    with _action_panel("No-Show / Rescind"):
                        if st.button("Report NGO No-Show", key=f"donor_noshow_{lid}", use_container_width=True):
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
                        st.markdown("---")
                        reason_choice = st.selectbox(
                            "Rescind Reason",
                            options=list(DONOR_RESCIND_REASONS),
                            key=f"donor_portal_rescind_sel_{lid}",
                        )
                        custom_note = (
                            st.text_input("Specify reason", key=f"donor_portal_rescind_txt_{lid}")
                            if reason_choice.startswith("Other")
                            else ""
                        )
                        final_reason = custom_note.strip() if reason_choice.startswith("Other") else reason_choice
                        if st.button("Rescind Batch (No NGO Penalty)", key=f"donor_portal_rescind_btn_{lid}", use_container_width=True):
                            if not final_reason:
                                render_callout("Enter a reason before withdrawing.", kind="warn")
                            else:
                                r_res = rescind_listing_by_donor(listing_id=lid, reason=final_reason, db_path=DEFAULT_DB_PATH)
                                notified = ", ".join(r_res["notified_ngos"]) or "active queue"
                                st.session_state["last_feedback"] = (
                                    "info",
                                    f"Batch #{lid} rescinded ({final_reason}). Notified **{notified}**.",
                                )
                                st.rerun()

                if confirm_clicked:
                    if chosen_driver == "Awaiting Volunteer Driver Accept":
                        render_callout(
                            "Wait for a volunteer driver to accept, or switch Transport Status above to 'NGO Own Vehicle'.",
                            kind="warn",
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
                            st.session_state["last_feedback"] = (
                                "success",
                                f"Batch #{lid} confirmed delivered ({chosen_driver}).",
                            )
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger", title="PIN Verification Error")

            else:
                if pending_b:
                    stage_val = f"Broadcast ({len(pending_b)} NGOs)"
                elif pending_p:
                    offer_dl = datetime.fromisoformat(pending_p["created_at"]) + timedelta(minutes=15)
                    _, win_val = _format_window_countdown(offer_dl, now, "Ready to escalate")
                    stage_val = f"Offered to {pending_p['ngo_name']} ({win_val})"
                else:
                    stage_val = "Awaiting match"

                render_batch_card_header(
                    title=f"Batch #{lid}{split_suffix} · {item['food_item']} ({item['quantity']} {diet_str})",
                    meta_lines=[
                        f"{stage_val} · Safe: {safe_label} · {temp_sub} · Allergens: {all_str}",
                    ],
                    right_label="Open",
                )
                with _action_panel(f"Batch #{lid} Actions"):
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
                    render_whatsapp_link_button(wa_open_url, label="Share via WhatsApp")
                    reason_choice = st.selectbox(
                        "Rescind Reason",
                        options=list(DONOR_RESCIND_REASONS),
                        key=f"donor_portal_rescind_sel_{lid}",
                    )
                    custom_note = (
                        st.text_input("Specify reason", key=f"donor_portal_rescind_txt_{lid}")
                        if reason_choice.startswith("Other")
                        else ""
                    )
                    final_reason = custom_note.strip() if reason_choice.startswith("Other") else reason_choice
                    if st.button("Withdraw Batch (No Penalty)", key=f"donor_portal_rescind_btn_{lid}", use_container_width=True):
                        if not final_reason:
                            render_callout("Enter a reason before withdrawing.", kind="warn")
                        else:
                            r_res = rescind_listing_by_donor(listing_id=lid, reason=final_reason, db_path=DEFAULT_DB_PATH)
                            notified = ", ".join(r_res["notified_ngos"]) or "active queue"
                            st.session_state["last_feedback"] = (
                                "info",
                                f"Batch #{lid} rescinded ({final_reason}). Notified **{notified}**.",
                            )
                            st.rerun()

    else:  # My Delivery & FSSAI Log
        render_page_header(
            section="Delivery & FSSAI Log",
            title=f"{donor_name} — Audit & Receipts",
            subtitle="Searchable FSSAI attestation log, PIN handovers, and CSR exports.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        records = summary["audit_records"]
        f1, f2, f3 = st.columns([2, 1, 1])
        q = f1.text_input("Search", placeholder="Filter food, NGO, allergens...", label_visibility="collapsed", key="donor_log_q").strip().lower()
        st_filter = f2.selectbox(
            "Outcome",
            ["All", "Delivered", "Claimed", "Open", "Broadcast", "Cancelled", "Refused", "Expired"],
            label_visibility="collapsed",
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
                    "Claiming NGO": row.get("claimed_by_ngo") or "Unclaimed",
                    "Proof": "Photo + PIN" if row.get("delivery_photo_name") else ("PIN Verified" if row["status"] == "delivered" else "—"),
                    "Outcome": disp_status,
                }
            )
        with f3:
            with _action_panel("Exports"):
                if filtered_raw_rows:
                    st.download_button(
                        "Download CSV",
                        data=build_audit_csv(filtered_raw_rows),
                        file_name=f"surpluslink_{donor_name.lower().replace(' ', '_')}_audit.csv",
                        mime="text/csv",
                        use_container_width=True,
                        key="donor_download_csv",
                    )
                    cert_candidates = [r for r in filtered_raw_rows if r["status"] in ("delivered", "claimed")]
                    if cert_candidates:
                        cert_map = {int(r["id"]): r for r in cert_candidates}
                        chosen_cert_id = st.selectbox(
                            "Receipt Batch",
                            options=list(cert_map.keys()),
                            format_func=lambda cid: f"#{cid} · {cert_map[cid]['food_item']}",
                            key="donor_cert_select",
                        )
                        st.download_button(
                            "Download FSSAI Receipt",
                            data=build_fssai_handover_certificate_html(chosen_cert_id, db_path=DEFAULT_DB_PATH),
                            file_name=f"fssai_handover_batch_{chosen_cert_id}.html",
                            mime="text/html",
                            use_container_width=True,
                            key=f"donor_download_cert_{chosen_cert_id}",
                        )
                else:
                    st.caption("No rows to export.")

        render_styled_table(table_rows, empty_message="No kitchen records match the selected filter.")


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
    """Render the decluttered NGO Portal scoped exclusively to the signed-in Mysuru NGO."""
    data = get_ngo_portal_data(ngo_id=ngo_id, db_path=DEFAULT_DB_PATH)
    ngo = data["ngo"]
    now = datetime.now()
    diet_policy = "Veg-Only" if ngo.get("veg_only") else "Veg & Non-Veg"
    breadcrumb_prefix = f"SurplusLink · NGO ({ngo['name']})"

    if section == "Incoming Offers":
        render_page_header(
            section="Incoming Offers",
            title=f"{ngo['name']} — Offer Inbox",
            subtitle=f"{ngo['location']} · Capacity {ngo['capacity']} meals · {diet_policy}.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        if not data["is_verified"]:
            render_callout(
                f"Account status: **{data['verification_status'].upper()}** (Reg ID: **{ngo.get('registration_id', 'N/A')}**). "
                "Offers unlock once approved by an Admin.",
                kind="warn",
                title="Verification Required",
            )
            return

        render_kpi_grid(
            [
                {"label": "Priority Offers", "value": f"{len(data['priority_offers'])}", "sub": "15-min exclusive window", "tone": "positive" if data["priority_offers"] else ""},
                {"label": "Broadcast Alerts", "value": f"{len(data['broadcast_offers'])}", "sub": "First NGO to claim wins", "tone": "warn" if data["broadcast_offers"] else ""},
                {"label": "Active Pickups", "value": f"{len(data['claimed_pickups'])}", "sub": f"{PICKUP_WINDOW_MINUTES}-min collection limit"},
                {"label": "Acceptance Rate", "value": f"{ngo['smoothed_acceptance_rate'] * 100:.0f}%", "sub": f"{ngo['accepted_count']}/{ngo['total_decided']} offers"},
            ]
        )

        tab_pri, tab_bcast = st.tabs(
            [
                f"Priority Offers ({len(data['priority_offers'])})",
                f"Broadcast Pool ({len(data['broadcast_offers'])})",
            ]
        )
        with tab_pri:
            if not data["priority_offers"]:
                render_callout(f"No exclusive priority offers waiting for **{ngo['name']}**.", kind="info")
            else:
                for offer in data["priority_offers"]:
                    oid = int(offer["offer_id"])
                    lid = int(offer["listing_id"])
                    _, safe_label = _format_remaining(datetime.fromisoformat(offer["safe_until"]), now)
                    _, win_label = _format_window_countdown(
                        datetime.fromisoformat(offer["offer_created_at"]) + timedelta(minutes=15),
                        now,
                        "Expiring",
                    )
                    diet_str = "Veg" if offer["is_veg"] else "Non-Veg"
                    all_str = format_allergen_display(offer.get("allergens"), offer.get("allergen_notes"))
                    render_batch_card_header(
                        title=f"Batch #{lid} · {offer['food_item']} ({offer['quantity']} {diet_str})",
                        meta_lines=[
                            f"From: {offer['donor_name']} ({offer['donor_location']} · ~{offer['distance_km']:.1f} km)",
                            f"Reply window: {win_label} · Safe: {safe_label} · Allergens: {all_str}",
                        ],
                        right_label=f"Priority #{offer['escalated_rank']}",
                    )
                    a_col, d_col, w_col = st.columns([1.2, 1, 1])
                    if a_col.button("Accept & Get PIN", key=f"ngo_acc_{oid}", type="primary", use_container_width=True):
                        elapsed = max(1.0, min(15.0, (now - datetime.fromisoformat(offer["offer_created_at"])).total_seconds() / 60.0))
                        acc_res = respond_to_offer(
                            offer_id=oid, accepted=True, reply_minutes=round(elapsed, 1), outcome="accepted", db_path=DEFAULT_DB_PATH
                        )
                        st.session_state["last_feedback"] = (
                            "success",
                            f"Accepted **Batch #{lid}**. Handover PIN: **{acc_res.get('handover_pin', '----')}**.",
                        )
                        _queue_nav("ngo_nav_section", "My Claimed Pickups")
                        st.rerun()
                    if d_col.button("Decline (Escalate)", key=f"ngo_dec_{oid}", use_container_width=True):
                        escalate_offer(
                            listing_id=lid, timeout_minutes=3.0, max_distance_km=current_radius, mark_outcome="declined", db_path=DEFAULT_DB_PATH
                        )
                        st.session_state["last_feedback"] = ("warn", f"Declined Batch #{lid} and escalated.")
                        st.rerun()
                    with w_col:
                        wa_off_url = build_whatsapp_dispatch_url(
                            recipient_phone=str(ngo.get("contact_phone") or ""),
                            listing_id=lid,
                            donor_name=offer["donor_name"],
                            donor_location=offer["donor_location"],
                            food_item=offer["food_item"],
                            quantity=int(offer["quantity"]),
                            is_veg=bool(offer["is_veg"]),
                            perishability_type=str(offer.get("perishability_type") or "perishable"),
                            allergens=offer.get("allergens"),
                            allergen_notes=offer.get("allergen_notes"),
                            ngo_name=ngo["name"],
                            donor_lat=offer.get("donor_lat"),
                            donor_lng=offer.get("donor_lng"),
                            stage="Priority Offer",
                        )
                        render_whatsapp_link_button(wa_off_url, label="Share Offer Alert")

        with tab_bcast:
            if not data["broadcast_offers"]:
                render_callout("No open broadcast pool alerts right now.", kind="info")
            else:
                for b_offer in data["broadcast_offers"]:
                    oid = int(b_offer["offer_id"])
                    lid = int(b_offer["listing_id"])
                    _, safe_label = _format_remaining(datetime.fromisoformat(b_offer["safe_until"]), now)
                    diet_str = "Veg" if b_offer["is_veg"] else "Non-Veg"
                    all_str = format_allergen_display(b_offer.get("allergens"), b_offer.get("allergen_notes"))
                    render_batch_card_header(
                        title=f"Batch #{lid} · {b_offer['food_item']} ({b_offer['quantity']} {diet_str})",
                        meta_lines=[
                            f"From: {b_offer['donor_name']} ({b_offer['donor_location']} · ~{b_offer['distance_km']:.1f} km)",
                            f"Safe: {safe_label} · Allergens: {all_str} · First verified NGO wins",
                        ],
                        right_label="Broadcast",
                    )
                    if st.button(f"Claim Batch #{lid}", key=f"ngo_bcast_{oid}", type="primary", use_container_width=True):
                        acc_res = respond_to_offer(
                            offer_id=oid, accepted=True, reply_minutes=3.0, outcome="accepted", db_path=DEFAULT_DB_PATH
                        )
                        st.session_state["last_feedback"] = (
                            "success",
                            f"Claimed **Batch #{lid}**! Handover PIN: **{acc_res.get('handover_pin', '----')}**.",
                        )
                        _queue_nav("ngo_nav_section", "My Claimed Pickups")
                        st.rerun()

    elif section == "My Claimed Pickups":
        render_page_header(
            section="Claimed Pickups",
            title=f"{ngo['name']} — Pickup Coordination & Handover",
            subtitle=f"Coordinate NGO vehicle or Mysuru volunteer driver opt-in, upload proof, and verify the 4-digit PIN within {PICKUP_WINDOW_MINUTES} minutes.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        pickups = data["claimed_pickups"]
        if not pickups:
            render_callout("No active claimed pickups. Check **Incoming Offers**.", kind="info")
            st.button(
                "View Incoming Offers",
                type="primary",
                on_click=_queue_nav,
                args=("ngo_nav_section", "Incoming Offers"),
            )
            return

        for pk in pickups:
            lid = int(pk["listing_id"])
            _, safe_label = _format_remaining(datetime.fromisoformat(pk["safe_until"]), now)
            p_dl = datetime.fromisoformat(pk["pickup_deadline"]) if pk.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
            _, p_label = _format_window_countdown(p_dl, now, "Overdue")
            all_str = format_allergen_display(pk.get("allergens"), pk.get("allergen_notes"))
            needs_vol = not bool(ngo["has_vehicle"])
            pending_drv = pk.get("pending_driver_offer")
            pending_drv_b = pk.get("pending_driver_broadcasts") or []

            drv_summary = (
                pk["assigned_driver"]
                if pk.get("assigned_driver")
                else ("Driver offer pending" if (pending_drv or pending_drv_b) else ("Volunteer driver needed" if needs_vol else "NGO Own Vehicle"))
            )
            with st.container(border=True):
                render_batch_card_header(
                    title=f"Batch #{lid} · {pk['food_item']} ({pk['quantity']} meals)",
                    meta_lines=[
                        f"Pickup: {pk['donor_name']} ({pk['donor_location']} · ~{pk['distance_km']:.1f} km) · Transport: {drv_summary}",
                        f"Deadline: {p_label} · Safe: {safe_label} · Allergens: {all_str}",
                    ],
                    pin_code=str(pk.get("handover_pin") or "----"),
                )

                # ---- INLINE TRANSPORT & VOLUNTEER DRIVER COORDINATION ----
                if pk.get("assigned_driver"):
                    vol_opts = [pk["assigned_driver"], "NGO Own Vehicle"]
                elif needs_vol:
                    vol_opts = ["Awaiting Volunteer Driver Accept", "NGO Own Vehicle"]
                else:
                    vol_opts = ["NGO Own Vehicle", "Awaiting Volunteer Driver Accept"]

                st.markdown("**Transport & Volunteer Driver Dispatch**")
                if pk.get("assigned_driver"):
                    render_callout(
                        f"Volunteer driver confirmed: **{pk['assigned_driver']}** will present PIN `{pk.get('handover_pin') or '----'}` at **{pk['donor_name']}**.",
                        kind="success",
                    )
                elif pending_drv:
                    d_win_dt = datetime.fromisoformat(pending_drv["created_at"]) + timedelta(minutes=15)
                    _, d_win_lbl = _format_window_countdown(d_win_dt, now, "Auto-escalating")
                    render_callout(
                        f"Awaiting reply from Priority Driver #{pending_drv['escalated_rank']}: **{pending_drv['driver_name']}** ({d_win_lbl}).",
                        kind="info",
                    )
                    if st.button("Broadcast to All Available Drivers Now", key=f"ngo_bcast_escalate_{lid}"):
                        b_res = broadcast_to_remaining_drivers(lid, include_previously_declined=True, db_path=DEFAULT_DB_PATH)
                        st.session_state["last_feedback"] = (
                            ("success", f"Broadcast opt-in alert to: {', '.join(b_res['driver_names'])}.")
                            if b_res.get("broadcasted")
                            else ("warn", b_res.get("reason", "No other eligible drivers."))
                        )
                        st.rerun()
                elif pending_drv_b:
                    names_list = ", ".join(str(b["driver_name"]) for b in pending_drv_b)
                    render_callout(
                        f"Driver Broadcast Pool active ({len(pending_drv_b)} driver(s) notified: {names_list}). First driver to opt in gets the pickup.",
                        kind="warn",
                    )
                else:
                    if needs_vol:
                        render_callout(
                            f"**{ngo['name']}** does not operate its own vehicle — request an ML-ranked Mysuru volunteer driver below.",
                            kind="warn",
                        )
                    drv_rank_res = rank_drivers_with_ml(
                        quantity=int(pk["quantity"]),
                        donor_lat=float(pk["donor_lat"]),
                        donor_lng=float(pk["donor_lng"]),
                        exclude_listing_id=lid,
                        perishability_type=str(pk.get("perishability_type") or "perishable"),
                        db_path=DEFAULT_DB_PATH,
                    )
                    if drv_rank_res["ranked_drivers"]:
                        ngo_drv_opts = ["auto"] + [str(d["username"]) for d in drv_rank_res["ranked_drivers"]]
                        ngo_drv_labels = {"auto": f"Auto-Pick #1 Ranked: {drv_rank_res['ranked_drivers'][0]['name']} (~{drv_rank_res['ranked_drivers'][0]['distance_km']:.1f} km)"}
                        for d in drv_rank_res["ranked_drivers"]:
                            ngo_drv_labels[str(d["username"])] = f"{d['name']} · {d['vehicle']} (Cap {d['capacity_meals']} · ~{d['distance_km']:.1f} km)"
                        dsel_c, db1_c, db2_c = st.columns([1.8, 1.1, 1.1])
                        sel_ngo_drv = dsel_c.selectbox(
                            "Request Volunteer Driver",
                            options=ngo_drv_opts,
                            format_func=lambda u: ngo_drv_labels.get(u, u),
                            label_visibility="collapsed",
                            key=f"ngo_drv_pick_{lid}",
                        )
                        if db1_c.button("Send Opt-In Offer", key=f"ngo_offer_drv_{lid}", use_container_width=True):
                            d_off = create_priority_driver_offer(
                                lid,
                                driver_username=None if sel_ngo_drv == "auto" else sel_ngo_drv,
                                db_path=DEFAULT_DB_PATH,
                            )
                            st.session_state["last_feedback"] = (
                                ("success", f"Sent driver offer to **{d_off['driver_name']}**.")
                                if d_off.get("created")
                                else ("warn", d_off.get("reason", "No eligible driver."))
                            )
                            st.rerun()
                        if db2_c.button("Broadcast All Drivers", key=f"ngo_bcast_drv_{lid}", use_container_width=True):
                            b_res = broadcast_to_remaining_drivers(lid, include_previously_declined=True, db_path=DEFAULT_DB_PATH)
                            st.session_state["last_feedback"] = (
                                ("success", f"Broadcast to: {', '.join(b_res['driver_names'])}.")
                                if b_res.get("broadcasted")
                                else ("warn", b_res.get("reason", "No eligible drivers."))
                            )
                            st.rerun()
                    else:
                        st.caption("No spare volunteer drivers within capacity right now — use NGO Own Vehicle or wait for a driver to clear.")

                # ---- INLINE HANDOVER CONFIRMATION, PHOTO PROOF & WHATSAPP ----
                st.markdown("---")
                h_tr, h_ph = st.columns([1.1, 1.4])
                chosen_driver = h_tr.selectbox("Pickup Transport Mode", options=vol_opts, key=f"ngo_pk_drv_{lid}")
                ngo_proof_photo = h_ph.file_uploader(
                    "Doorstep Delivery Photo Proof (Optional)",
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"ngo_deliv_photo_{lid}",
                )

                c_done, c_wa, c_cancel = st.columns([1.5, 1.2, 1])
                done_clicked = c_done.button(
                    "Mark Collected & Delivered",
                    key=f"ngo_done_{lid}",
                    type="primary",
                    use_container_width=True,
                )
                with c_wa:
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
                    render_whatsapp_link_button(ngo_wa_url, label="WhatsApp PIN & Route")
                with c_cancel:
                    with _action_panel("Cancel Pickup"):
                        c_choice = st.selectbox("Cancel Reason", options=list(NGO_CANCEL_REASONS), key=f"ngo_portal_cancel_sel_{lid}")
                        c_custom = st.text_input("Specify reason", key=f"ngo_portal_cancel_txt_{lid}") if c_choice.startswith("Other") else ""
                        final_reason = c_custom.strip() if c_choice.startswith("Other") else c_choice
                        if st.button("Confirm Cancel & Reassign", key=f"ngo_portal_cancel_btn_{lid}", use_container_width=True):
                            if not final_reason:
                                render_callout("Enter a cancellation reason.", kind="warn")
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

                if done_clicked:
                    if chosen_driver == "Awaiting Volunteer Driver Accept":
                        render_callout("Wait for a volunteer driver to accept above, or switch Pickup Transport Mode to 'NGO Own Vehicle'.", kind="warn")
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
                            st.session_state["last_feedback"] = ("success", f"Batch #{lid} delivered ({chosen_driver}).")
                            st.rerun()
                        except ValueError as exc:
                            render_callout(str(exc), kind="danger", title="Delivery Proof Error")

        # Single shared route map instead of N repeated maps
        st.markdown('<div class="sl-section-title">Pickup Route Map</div>', unsafe_allow_html=True)
        pk_map_target = pickups[0]
        if len(pickups) > 1:
            pk_lookup = {int(p["listing_id"]): p for p in pickups}
            chosen_lid = st.selectbox(
                "View Route For",
                options=list(pk_lookup.keys()),
                format_func=lambda x: f"Batch #{x} · {pk_lookup[x]['donor_name']}",
                key="ngo_shared_map_sel",
            )
            pk_map_target = pk_lookup[int(chosen_lid)]
        render_mysuru_osm_map(
            center_lat=(float(pk_map_target["donor_lat"]) + float(ngo["latitude"])) / 2.0,
            center_lng=(float(pk_map_target["donor_lng"]) + float(ngo["longitude"])) / 2.0,
            radius_km=current_radius,
            ngos=[ngo],
            kitchens=[
                {
                    "name": pk_map_target["donor_name"],
                    "location": pk_map_target["donor_location"],
                    "latitude": pk_map_target["donor_lat"],
                    "longitude": pk_map_target["donor_lng"],
                    "active_count": 1,
                    "delivered_meals": 0,
                }
            ],
            routes=[
                {
                    "listing_id": int(pk_map_target["listing_id"]),
                    "donor_name": pk_map_target["donor_name"],
                    "donor_location": pk_map_target["donor_location"],
                    "donor_lat": pk_map_target["donor_lat"],
                    "donor_lng": pk_map_target["donor_lng"],
                    "ngo_name": ngo["name"],
                    "ngo_location": ngo["location"],
                    "ngo_lat": ngo["latitude"],
                    "ngo_lng": ngo["longitude"],
                    "food_item": pk_map_target["food_item"],
                    "quantity": pk_map_target["quantity"],
                    "is_veg": pk_map_target["is_veg"],
                    "allergens": pk_map_target.get("allergens") or "",
                    "allergen_notes": pk_map_target.get("allergen_notes") or "",
                    "listing_status": "claimed",
                    "distance_km": pk_map_target["distance_km"],
                    "assigned_driver": pk_map_target.get("assigned_driver") or "Pending",
                }
            ],
            theme_mode=theme_mode,
            height_px=320,
            focus_label=f"Pickup Route · Batch #{pk_map_target['listing_id']}",
            show_radius_circle=False,
        )

    else:  # My Reliability & Impact
        render_page_header(
            section="Reliability & Impact",
            title=f"{ngo['name']} — Scorecard",
            subtitle=f"{diet_policy} · {ngo['location']} · Capacity {ngo['capacity']} meals · Reg {ngo.get('registration_id', 'N/A')}.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        render_kpi_grid(
            [
                {"label": "Meals Rescued", "value": f"{data['meals_rescued']:,}", "sub": f"{data['deliveries_completed']} pickups · {data['food_rescued_kg']:,.1f} kg"},
                {
                    "label": "Smoothed Acceptance",
                    "value": f"{ngo['smoothed_acceptance_rate'] * 100:.0f}%",
                    "sub": f"{ngo['accepted_count']} / {ngo['total_decided']} decided",
                    "tone": "positive" if ngo["smoothed_acceptance_rate"] >= 0.70 else "warn",
                },
                {"label": "Avg Reply Time", "value": f"{ngo['avg_reply_minutes']:.1f} min", "sub": "Faster replies rank higher"},
                {"label": "Cancels / No-Shows", "value": f"{ngo.get('no_show_cancel_count', 0)}", "sub": "Donor rescinds excluded"},
            ]
        )
        hist_rows = [
            {
                "Date": h["created_at"][:16].replace("T", " "),
                "Batch": f"#{h['listing_id']}",
                "Donor": h["donor_name"],
                "Food": h["food_item"],
                "Meals": h["quantity"],
                "Allergens": _allergen_table_cell(h.get("allergens"), h.get("allergen_notes")),
                "Outcome": h["offer_status"].replace("_", " ").title(),
                "Reply (min)": f"{h['reply_minutes']:.1f}" if h["reply_minutes"] is not None else "Pending",
            }
            for h in data["recent_history"]
        ]
        render_styled_table(hist_rows, empty_message="No historical offers recorded yet.")


# =============================================================================
# VOLUNTEER DRIVER PORTAL
# =============================================================================
def render_driver_portal(
    driver_name: str,
    section: str,
    header_ctx: str,
    theme_mode: str = "light",
) -> None:
    """Render the decluttered Volunteer Driver Portal."""
    data = get_driver_portal_data(driver_name=driver_name, db_path=DEFAULT_DB_PATH)
    driver = data["driver"]
    active = data["active_pickup"]
    now = datetime.now()
    breadcrumb_prefix = f"SurplusLink · Driver ({driver['name']})"

    if section == "Available Pickups":
        render_page_header(
            section="Available Pickups",
            title=f"{driver['name']} — Dispatch Feed",
            subtitle=f"{driver['vehicle']} · Capacity {driver['capacity_meals']} meals · {driver['area']}.",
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
                {"label": "Capacity", "value": f"{driver['capacity_meals']} meals", "sub": driver["vehicle"]},
                {
                    "label": "Status",
                    "value": "On Pickup" if driver["is_busy"] else "Available",
                    "sub": driver["status_label"],
                    "tone": "warn" if driver["is_busy"] else "positive",
                },
                {"label": "Open Offers", "value": f"{len(incoming_offers) + len(other_open_pickups)}", "sub": f"{len(incoming_offers)} direct · {len(other_open_pickups)} open"},
                {"label": "Completed Trips", "value": f"{data['total_trips']}", "sub": f"{data['total_meals_transported']:,} meals"},
            ]
        )

        if driver["is_busy"] and active is not None:
            render_callout(
                f"Locked onto **Batch #{active['listing_id']} ({active['food_item']})** ({active['donor_name']} → {active['ngo_name']}).",
                kind="warn",
                title="Active Pickup In Progress",
            )
            st.button(
                "Open My Active Pickup",
                type="primary",
                on_click=_queue_nav,
                args=("driver_nav_section", "My Active Pickup"),
            )
            return

        if not incoming_offers and not other_open_pickups:
            render_callout("No pickups matching your capacity right now.", kind="info")
            return

        for d_off in incoming_offers:
            doff_id = int(d_off["driver_offer_id"])
            lid = int(d_off["listing_id"])
            _, win_label = _format_window_countdown(
                datetime.fromisoformat(d_off["offer_created_at"]) + timedelta(minutes=15), now, "Expiring"
            )
            all_str = format_allergen_display(d_off.get("allergens"), d_off.get("allergen_notes"))
            render_batch_card_header(
                title=f"Batch #{lid} · {d_off['food_item']} ({d_off['quantity']} {'Veg' if d_off['is_veg'] else 'Non-Veg'})",
                meta_lines=[
                    f"{d_off['donor_name']} ({d_off['donor_location']}) → {d_off.get('ngo_name') or 'NGO'} (~{float(d_off.get('pickup_distance_km') or d_off['distance_km']):.1f} km)",
                    f"Reply window: {win_label} · Allergens: {all_str}",
                ],
                right_label="Broadcast" if d_off.get("is_broadcast") else f"Priority #{d_off['escalated_rank']}",
            )
            c1, c2 = st.columns(2)
            elapsed_min = max(1.0, min(15.0, (now - datetime.fromisoformat(d_off["offer_created_at"])).total_seconds() / 60.0))
            if c1.button("Accept Pickup", key=f"drv_offer_acc_{doff_id}", type="primary", use_container_width=True):
                respond_to_driver_offer(
                    driver_offer_id=doff_id, accepted=True, reply_minutes=round(elapsed_min, 1), outcome="accepted", db_path=DEFAULT_DB_PATH
                )
                st.session_state["last_feedback"] = ("success", f"Accepted **Batch #{lid}**!")
                _queue_nav("driver_nav_section", "My Active Pickup")
                st.rerun()
            if c2.button("Decline", key=f"drv_offer_dec_{doff_id}", use_container_width=True):
                respond_to_driver_offer(
                    driver_offer_id=doff_id, accepted=False, reply_minutes=round(elapsed_min, 1), outcome="declined", db_path=DEFAULT_DB_PATH
                )
                st.session_state["last_feedback"] = ("info", f"Declined Batch #{lid}.")
                st.rerun()

        for item in other_open_pickups:
            lid = int(item["listing_id"])
            all_str = format_allergen_display(item.get("allergens"), item.get("allergen_notes"))
            render_batch_card_header(
                title=f"Batch #{lid} · {item['food_item']} ({item['quantity']} {'Veg' if item['is_veg'] else 'Non-Veg'})",
                meta_lines=[
                    f"{item['donor_name']} ({item['donor_location']}) → {item['ngo_name']} (~{item['distance_km']:.1f} km)",
                    f"Allergens: {all_str}",
                ],
                right_label="Open Pool",
            )
            if st.button(f"Accept Pickup (#{lid})", key=f"drv_accept_{lid}", type="primary", use_container_width=True):
                opt_in_open_pickup_driver(lid, driver["name"], db_path=DEFAULT_DB_PATH)
                st.session_state["last_feedback"] = ("success", f"Accepted **Batch #{lid}**!")
                _queue_nav("driver_nav_section", "My Active Pickup")
                st.rerun()

    elif section == "My Active Pickup":
        render_page_header(
            section="Active Pickup",
            title=f"{driver['name']} — Route & PIN",
            subtitle="Show the 4-digit PIN at pickup, then enter it to confirm drop-off.",
            context_text=header_ctx,
            breadcrumb_prefix=breadcrumb_prefix,
        )
        if st.session_state.get("last_feedback"):
            fb_kind, fb_msg = st.session_state["last_feedback"]
            render_callout(fb_msg, kind=fb_kind)
            st.session_state["last_feedback"] = None

        if active is None:
            render_callout("No active pickup assigned.", kind="info")
            st.button(
                "View Available Pickups",
                type="primary",
                on_click=_queue_nav,
                args=("driver_nav_section", "Available Pickups"),
            )
            return

        lid = int(active["listing_id"])
        _, safe_label = _format_remaining(datetime.fromisoformat(active["safe_until"]), now)
        p_dl = datetime.fromisoformat(active["pickup_deadline"]) if active.get("pickup_deadline") else now + timedelta(minutes=PICKUP_WINDOW_MINUTES)
        _, p_label = _format_window_countdown(p_dl, now, "Overdue")
        all_manifest = format_allergen_display(active.get("allergens"), active.get("allergen_notes"))

        render_batch_card_header(
            title=f"Batch #{lid} · {active['food_item']} ({active['quantity']} meals)",
            meta_lines=[
                f"{active['donor_name']} ({active['donor_location']}) → {active['ngo_name']} ({active['ngo_location']}) · ~{active['distance_km']:.1f} km",
                f"Pickup limit: {p_label} · Safe: {safe_label} · Allergens: {all_manifest}",
            ],
            pin_code=str(active.get("handover_pin") or "----"),
        )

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
            height_px=330,
            focus_label=f"Batch #{lid} Transport Route",
            show_radius_circle=False,
        )

        pin_col, photo_col = st.columns([1, 1.6])
        pin_in = pin_col.text_input(
            "4-Digit Handover PIN",
            max_chars=4,
            value=str(active.get("handover_pin") or ""),
            placeholder="4-digit PIN",
            key=f"drv_pin_confirm_{lid}",
        )
        drv_proof_photo = photo_col.file_uploader(
            "Doorstep Delivery Photo Proof (Optional)",
            type=["jpg", "jpeg", "png", "webp"],
            key=f"drv_deliv_photo_{lid}",
        )

        btn_col, wa_col, rel_col = st.columns([1.4, 1.2, 1])
        complete_clicked = btn_col.button(
            "Confirm Delivery",
            type="primary",
            use_container_width=True,
            key=f"drv_complete_{lid}",
        )
        with wa_col:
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
            render_whatsapp_link_button(drv_wa_url, label=f"WhatsApp {active['ngo_name']}")
        with rel_col:
            with _action_panel("Release Pickup"):
                st.caption("Free this batch back to the Mysuru volunteer pool if you cannot reach pickup.")
                if st.button("Confirm Release to Fleet", use_container_width=True, key=f"drv_release_{lid}"):
                    release_pickup_driver(lid, driver["name"], db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("warn", f"Released Batch #{lid} back to fleet.")
                    _queue_nav("driver_nav_section", "Available Pickups")
                    st.rerun()

        if complete_clicked:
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
                st.session_state["last_feedback"] = ("success", f"Batch #{lid} delivered!")
                _queue_nav("driver_nav_section", "My Delivery History")
                st.rerun()
            except ValueError as exc:
                render_callout(str(exc), kind="danger", title="Handover Verification Error")

    else:  # My Delivery History
        render_page_header(
            section="Delivery History",
            title=f"{driver['name']} — Completed Rescues",
            subtitle=f"{driver['vehicle']} ({driver['area']}).",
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

        tab_trips, tab_lb = st.tabs(["My Trips & FSSAI Receipts", "Driver Leaderboard"])
        with tab_trips:
            if not data["completed_deliveries"]:
                render_callout("No completed trips logged yet.", kind="info")
            else:
                c_sel, c_dl = st.columns([2, 1])
                trip_map = {int(r["listing_id"]): r for r in data["completed_deliveries"]}
                chosen_trip_id = c_sel.selectbox(
                    "Receipt Batch",
                    options=list(trip_map.keys()),
                    format_func=lambda tid: f"Batch #{tid} · {trip_map[tid]['food_item']} ({trip_map[tid]['quantity']} meals)",
                    label_visibility="collapsed",
                    key="drv_cert_select",
                )
                c_dl.download_button(
                    "Download FSSAI Receipt",
                    data=build_fssai_handover_certificate_html(chosen_trip_id, db_path=DEFAULT_DB_PATH),
                    file_name=f"fssai_handover_batch_{chosen_trip_id}.html",
                    mime="text/html",
                    use_container_width=True,
                    key=f"drv_download_cert_{chosen_trip_id}",
                )
                completed_rows = [
                    {
                        "Batch": f"#{r['listing_id']}",
                        "Date": r["cooked_at"][:16].replace("T", " "),
                        "Donor": r["donor_name"],
                        "NGO": r.get("ngo_name") or "Mysuru NGO",
                        "Food": r["food_item"],
                        "Meals": r["quantity"],
                        "Proof": "Photo + PIN" if r.get("delivery_photo_name") else "PIN Verified",
                    }
                    for r in data["completed_deliveries"]
                ]
                render_styled_table(completed_rows)
        with tab_lb:
            leaderboards = get_impact_leaderboards(db_path=DEFAULT_DB_PATH)
            render_styled_table(leaderboards["top_drivers"], empty_message="No driver records yet.")


# =============================================================================
# ADMIN FULL-CRUD APPROVED NGOs MANAGEMENT PAGE (TABBED)
# =============================================================================
def render_admin_ngo_management(
    current_radius: float,
    center_lat: float,
    center_lng: float,
    theme_mode: str,
    header_ctx: str,
) -> None:
    """Render Admin NGO Management organized cleanly into 3 tabs."""
    render_page_header(
        section="NGO Management",
        title="Mysuru NGOs & Partner Approvals",
        subtitle="Filter partners, approve pending applications, and manage NGO profiles.",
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
            {"label": "Verified NGOs", "value": f"{len(verified_list)}", "sub": "Eligible for matching", "tone": "positive"},
            {"label": "Pending Approvals", "value": f"{len(pending_list) + len(pending_signups)}", "sub": f"{len(pending_list)} NGO · {len(pending_signups)} signup", "tone": "warn" if (pending_list or pending_signups) else ""},
            {"label": "Suspended", "value": f"{len(suspended_list)}", "sub": "Paused from alerts"},
            {"label": "Verified Capacity", "value": f"{total_cap:,}", "sub": "Combined meals"},
        ]
    )

    tab_dir, tab_crud, tab_queue = st.tabs(
        [
            f"Directory ({len(all_ngos)})",
            "Add / Edit NGO",
            f"Pending Signups ({len(pending_signups)}) & Map",
        ]
    )

    with tab_dir:
        flt1, flt2 = st.columns([2, 1])
        search_ngo = flt1.text_input(
            "Search NGOs",
            placeholder="Filter by name, area, or registration ID...",
            label_visibility="collapsed",
            key="admin_ngo_search",
        ).strip().lower()
        status_tab = flt2.selectbox(
            "Status Filter",
            options=["All", "Verified", "Pending", "Suspended"],
            label_visibility="collapsed",
            key="admin_ngo_status_filter",
        )

        filtered_ngos = [
            n for n in all_ngos
            if (status_tab == "All" or n["verification_status"].title() == status_tab)
            and (
                not search_ngo
                or search_ngo in f"{n['name']} {n['location']} {n.get('registration_id', '')}".lower()
            )
        ]
        dir_rows = [
            {
                "NGO Name": n["name"],
                "Status": n["verification_status"].title(),
                "Area": n["location"],
                "Capacity": n["capacity"],
                "24h Load": f"{n.get('daily_load_meals', 0)}/{n.get('daily_cap_meals', max(120, int(n['capacity']) * 2))}",
                "Diet": "Veg Only" if n.get("veg_only") else "Veg & Non-Veg",
                "Transport": "Own Vehicle" if n["has_vehicle"] else "Volunteer Needed",
                "Reliability": f"{n['smoothed_acceptance_rate'] * 100:.0f}%",
            }
            for n in filtered_ngos
        ]
        render_styled_table(dir_rows, empty_message="No NGOs match this filter.")

        if all_ngos:
            ngo_lookup = {int(n["ngo_id"]): n for n in all_ngos}
            q_sel, q_b1, q_b2 = st.columns([2.4, 1, 1])
            sel_id = q_sel.selectbox(
                "Quick Status Action",
                options=list(ngo_lookup.keys()),
                format_func=lambda nid: f"{ngo_lookup[nid]['name']} ({ngo_lookup[nid]['verification_status'].title()})",
                label_visibility="collapsed",
                key="admin_dir_quick_sel",
            )
            tgt = ngo_lookup[int(sel_id)]
            if tgt["verification_status"] != "verified":
                if q_b1.button("Approve NGO", key=f"crud_approve_{sel_id}", type="primary", use_container_width=True):
                    set_ngo_verification_status(int(sel_id), "verified", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("success", f"Approved **{tgt['name']}**.")
                    st.rerun()
            else:
                if q_b1.button("Suspend NGO", key=f"crud_suspend_{sel_id}", use_container_width=True):
                    set_ngo_verification_status(int(sel_id), "suspended", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("warn", f"Suspended **{tgt['name']}**.")
                    st.rerun()
            if tgt["verification_status"] == "suspended":
                if q_b2.button("Set Pending", key=f"crud_pending_{sel_id}", use_container_width=True):
                    set_ngo_verification_status(int(sel_id), "pending", db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("info", f"Moved **{tgt['name']}** to Pending.")
                    st.rerun()

    with tab_crud:
        crud_mode = st.radio(
            "Action",
            options=["Edit Existing NGO", "Add New NGO"],
            horizontal=True,
            label_visibility="collapsed",
            key="admin_ngo_crud_mode",
        )
        if crud_mode == "Add New NGO":
            with st.form("admin_add_ngo_form"):
                a1, a2 = st.columns(2)
                new_name = a1.text_input("Organization Name", placeholder="e.g., Brindavan Relief Kitchen")
                new_loc = a2.selectbox("Mysuru Neighborhood", options=list(MYSURU_NEIGHBORHOOD_OPTIONS))
                a3, a4, a5, a5b = st.columns(4)
                new_cap = a3.number_input("Meal Capacity", 20, 1000, 120, 10)
                new_reg = a4.text_input("Registration ID", placeholder="NGO-MYS-9042")
                new_phone = a5.text_input("WhatsApp Phone", placeholder="+919845099999")
                new_status = a5b.selectbox("Initial Status", options=["verified", "pending"], format_func=lambda s: s.title())
                a6, a7 = st.columns(2)
                new_veh = a6.checkbox("Operates own pickup vehicle", value=True)
                new_veg_only = a7.checkbox("Veg-Only dietary policy", value=False)
                new_docs = st.text_input("Compliance Notes", value="Trust Deed verified · FSSAI Handler Permit")
                if st.form_submit_button("Add NGO & Create Login", type="primary", use_container_width=True):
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
                            f"Added **{created['name']}** (login: `{created['username']}`, passcode `ngo123`).",
                        )
                        st.rerun()
                    except ValueError as exc:
                        render_callout(str(exc), kind="danger")
        elif all_ngos:
            ngo_lookup = {int(n["ngo_id"]): n for n in all_ngos}
            selected_edit_id = st.selectbox(
                "Select NGO to Edit",
                options=list(ngo_lookup.keys()),
                format_func=lambda nid: f"{ngo_lookup[nid]['name']} ({ngo_lookup[nid]['location']})",
                key="admin_edit_ngo_select",
            )
            target = ngo_lookup[int(selected_edit_id)]
            with st.form(f"edit_ngo_form_{selected_edit_id}"):
                e1, e2 = st.columns(2)
                ed_name = e1.text_input("Organization Name", value=target["name"])
                loc_options = list(MYSURU_NEIGHBORHOOD_OPTIONS)
                if target["location"] not in loc_options:
                    loc_options.insert(0, target["location"])
                ed_loc = e2.selectbox("Mysuru Neighborhood", options=loc_options, index=loc_options.index(target["location"]))
                e3, e4, e5, e5b = st.columns(4)
                ed_cap = e3.number_input("Meal Capacity", 10, 1000, int(target["capacity"]), 10)
                ed_reg = e4.text_input("Registration ID", value=str(target.get("registration_id", "")))
                ed_phone = e5.text_input("WhatsApp Phone", value=str(target.get("contact_phone") or ""))
                ed_status = e5b.selectbox(
                    "Status",
                    options=["verified", "pending", "suspended"],
                    index=["verified", "pending", "suspended"].index(target["verification_status"]),
                    format_func=lambda s: s.title(),
                )
                e6, e7 = st.columns(2)
                ed_veh = e6.checkbox("Operates own pickup vehicle", value=bool(target["has_vehicle"]))
                ed_veg_only = e7.checkbox("Veg-Only dietary policy", value=bool(target.get("veg_only")))
                ed_docs = st.text_input("Compliance Notes", value=str(target.get("documents_note", "")))
                if st.form_submit_button("Save NGO Changes", type="primary", use_container_width=True):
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
                        st.session_state["last_feedback"] = ("success", f"Updated **{updated['name']}**.")
                        st.rerun()
                    except Exception as exc:
                        render_callout(str(exc), kind="danger")

    with tab_queue:
        if pending_signups:
            for app_row in pending_signups:
                uid = int(app_row["user_id"])
                role_label = {"donor": "Donor", "ngo": "NGO", "driver": "Driver"}.get(app_row["role"], app_row["role"].title())
                s_info, s_app, s_rej = st.columns([3, 1, 0.9])
                s_info.markdown(f"**{app_row['display_name']}** (`@{app_row['username']}`) · {role_label} · {app_row.get('applicant_location') or 'Mysuru'}")
                if s_app.button("Approve", key=f"approve_signup_{uid}", type="primary", use_container_width=True):
                    res = review_pending_signup(uid, approve=True, db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("success", f"Approved **{res['display_name']}**.")
                    st.rerun()
                if s_rej.button("Reject", key=f"reject_signup_{uid}", use_container_width=True):
                    res = review_pending_signup(uid, approve=False, db_path=DEFAULT_DB_PATH)
                    st.session_state["last_feedback"] = ("warn", f"Rejected **{res['display_name']}**.")
                    st.rerun()
        else:
            st.caption("No pending self-service partner applications.")

        overlay = get_map_overlay_data(db_path=DEFAULT_DB_PATH)
        render_mysuru_osm_map(
            center_lat=center_lat,
            center_lng=center_lng,
            radius_km=current_radius,
            ngos=overlay["ngos"],
            kitchens=overlay["kitchens"],
            routes=overlay["active_routes"],
            theme_mode=theme_mode,
            height_px=380,
            focus_label="Mysuru NGO Coverage Zone",
        )

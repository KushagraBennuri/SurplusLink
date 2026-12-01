"""Byte Crew (Team 26NGB20260) — Judge-Ready Streamlit Prototype for SurplusLink Mysuru."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import streamlit as st

from db import (
    DEFAULT_DB_PATH,
    MYSURU_VOLUNTEERS,
    create_listing,
    create_priority_offer,
    escalate_offer,
    expire_stale_listings,
    get_connection,
    get_impact_summary,
    get_last_30_days_meals,
    get_listings,
    get_ngos,
    get_recent_notifications,
    mark_delivered,
    respond_to_offer,
    set_ngo_verified,
)
from intake_ai import parse_surplus_intake
from ml_engine import rank_ngos_with_ml, train_acceptance_model
from seed import MYSURU_DONORS, seed_database
from simulation import forecast_tomorrow_and_backtest, run_400_listing_simulation

st.set_page_config(
    page_title="SurplusLink Mysuru — Byte Crew",
    page_icon="🍱",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Auto-initialize & seed surplus.db on fresh Streamlit Community Cloud containers
if not DEFAULT_DB_PATH.exists():
    seed_database(DEFAULT_DB_PATH, reset=True)

expire_stale_listings(db_path=DEFAULT_DB_PATH)


def _init_session_state() -> None:
    defaults = {
        "ai_food_name": "Vegetable Pulao & Kurma",
        "ai_is_veg": True,
        "ai_quantity": 50,
        "ai_safe_hours": 4.0,
        "ai_status_msg": "",
        "ai_status_kind": "info",
        "sim_results": None,
        "assigned_volunteers": {},
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def _post_and_match_now(
    donor_name: str,
    location: str,
    food_item: str,
    quantity: int,
    is_veg: bool,
    safe_hours: float,
) -> tuple[bool, str]:
    """Post a fresh cooked-food listing, run safety check, and dispatch Priority Offer #1."""
    now = datetime.now()
    res = create_listing(
        donor_name=donor_name,
        location=location,
        food_item=food_item,
        quantity=quantity,
        is_veg=is_veg,
        cooked_at=now,
        safe_hours=safe_hours,
        now=now,
        db_path=DEFAULT_DB_PATH,
    )
    if not res["accepted"]:
        return False, res["reason"]

    ranking = rank_ngos_with_ml(
        quantity=int(quantity),
        weekday=res["weekday"],
        hour_of_day=now.hour,
        db_path=DEFAULT_DB_PATH,
    )["ranked_ngos"]
    if not ranking:
        return True, f"Listing #{res['listing_id']} posted, but no verified NGO has capacity for {quantity} meals."

    offer = create_priority_offer(
        listing_id=res["listing_id"],
        ngo_id=int(ranking[0]["ngo_id"]),
        created_at=now,
        db_path=DEFAULT_DB_PATH,
    )
    return (
        True,
        f"Listing #{res['listing_id']} posted! Priority Offer #1 sent to **{offer['ngo_name']}**. "
        "Open Tab 2 to watch live matching & escalation.",
    )


_init_session_state()

# =============================================================================
# SIDEBAR: Live Notifications, Admin Verification, Volunteers & Judge Guide
# =============================================================================
with st.sidebar:
    st.markdown("### 🍱 SurplusLink Mysuru")
    st.caption("Byte Crew • Team ID: `26NGB20260` • VVCE")

    notifications = get_recent_notifications(limit=6, db_path=DEFAULT_DB_PATH)
    with st.expander(f"🔔 Notifications ({len(notifications)})", expanded=True):
        if not notifications:
            st.caption("No recent events yet.")
        else:
            for item in notifications:
                icon = "✅" if item["kind"] == "success" else ("⚠️" if item["kind"] == "warning" else "🕒")
                st.markdown(f"**{item['timestamp']}** {icon}  \n{item['text']}")

    with st.expander("🛡️ Admin: Verified NGOs", expanded=False):
        st.caption("Unverified NGOs are blocked from claiming surplus.")
        all_ngos = get_ngos(verified_only=False, db_path=DEFAULT_DB_PATH)
        for ngo in all_ngos:
            checked = st.checkbox(
                f"{ngo['name']} ({ngo['distance_km']} km)",
                value=bool(ngo["is_verified"]),
                key=f"verify_ngo_{ngo['id']}",
            )
            if checked != bool(ngo["is_verified"]):
                set_ngo_verified(int(ngo["id"]), checked, db_path=DEFAULT_DB_PATH)
                st.rerun()

    with st.expander("🚐 Mysuru Volunteer Pool", expanded=False):
        for vol in MYSURU_VOLUNTEERS:
            st.markdown(f"- **{vol['name']}** ({vol['vehicle']}) — _{vol['area']}_")

    with st.expander("🎤 3-Minute Judge Walkthrough", expanded=False):
        st.markdown(
            "1. **Tab 1 (Perceive)**: Click *Sample: 30 Boxes Veg Biryani* → *Auto-fill with AI* → *Confirm & Post* (or test *Refuse Expired Food*).\n"
            "2. **Tab 2 (Decide & Learn)**: Show judges why **Hope Kitchen (1.0 km)** is demoted below reliable NGOs, then click **Ignore (15m Escalate)** and **Accept** to watch ML stats adapt live.\n"
            "3. **Tab 3 (Explain & Prove)**: Show **30-Day Meals Chart**, **Weekday Forecast vs. Simple Avg**, and **Run 400-Donation Simulation**."
        )

    st.markdown("---")
    if st.button("🔄 Reset Demo Data (Re-seed Mysuru)", use_container_width=True):
        seed_database(DEFAULT_DB_PATH, reset=True)
        st.session_state["sim_results"] = None
        st.session_state["assigned_volunteers"] = {}
        st.session_state["ai_status_msg"] = ""
        st.success("Fresh Mysuru demo dataset restored!")
        st.rerun()

# =============================================================================
# HEADER & IMPACT METRICS
# =============================================================================
st.title("SurplusLink Mysuru — Intelligent Surplus Food Redistribution")
st.caption("Closed-Loop Intelligent System: Perceive → Predict → Decide → Act → Learn → Explain")

impact = get_impact_summary(db_path=DEFAULT_DB_PATH)
m1, m2, m3, m4 = st.columns(4)
m1.metric("Meals Delivered", f"{impact['meals_delivered']:,}")
m2.metric("Food Rescued", f"{impact['food_rescued_kg']:,.1f} kg")
m3.metric("CO2e Avoided", f"{impact['co2e_avoided_kg']:,.1f} kg")
m4.metric("Confirmed Deliveries", f"{impact['deliveries']}")

tab1, tab2, tab3 = st.tabs(
    [
        "1. Perceive & Post Surplus",
        "2. Predict, Decide & Learn",
        "3. Explain & Prove (Impact & Sim)",
    ]
)

# =============================================================================
# TAB 1: Perceive & Post Surplus Food
# =============================================================================
with tab1:
    st.subheader("One-Tap Repeat Donation (For Busy Kitchens)")
    r1, r2, r3 = st.columns(3)
    if r1.button("⚡ Hotel Pai Vista: 60 Veg Pulao", use_container_width=True):
        ok, msg = _post_and_match_now(
            "Hotel Pai Vista", "Bannimantap, Mysuru", "Vegetable Pulao & Kurma", 60, True, 4.0
        )
        (st.success if ok else st.error)(msg)
    if r2.button("⚡ Lalitha Mahal: 55 Bisi Bele Bath", use_container_width=True):
        ok, msg = _post_and_match_now(
            "Lalitha Mahal Palace Kitchen", "Siddhartha Nagar, Mysuru", "Bisi Bele Bath", 55, True, 4.0
        )
        (st.success if ok else st.error)(msg)
    if r3.button("⚡ Ruchi Darshini: 45 Masala Dosa", use_container_width=True):
        ok, msg = _post_and_match_now(
            "Ruchi Veg Darshini", "Saraswathipuram, Mysuru", "Masala Dosa & Sambar", 45, True, 3.5
        )
        (st.success if ok else st.error)(msg)

    st.markdown("---")
    st.subheader("1. Perceive — Photo or Sentence Intake")
    st.write(
        "Upload a food photo or type one sentence. Google Gemini parses the details (with automatic offline smart fallback)."
    )

    sample_col1, sample_col2, sample_col3 = st.columns(3)
    if sample_col1.button("Sample: 30 Boxes Veg Biryani", use_container_width=True):
        st.session_state["intake_sentence"] = "30 boxes of veg biryani ready now"
    if sample_col2.button("Sample: Palace Non-Veg Biryani", use_container_width=True):
        st.session_state["intake_sentence"] = (
            "80 portions of chicken biryani from Mysuru Palace Event Caterers, safe for 3.5 hours."
        )
    if sample_col3.button("Test Safety Gate: Expired Batch", use_container_width=True):
        now = datetime.now()
        expired_res = create_listing(
            donor_name="Hotel Siddhartha Banquet",
            location="Nazarbad, Mysuru",
            food_item="Curd Rice (Cooked 6h ago)",
            quantity=35,
            is_veg=True,
            cooked_at=now - timedelta(hours=6),
            safe_hours=4.0,
            now=now,
            db_path=DEFAULT_DB_PATH,
        )
        st.error(expired_res["reason"])

    intake_col, photo_col = st.columns([2, 1])
    with intake_col:
        donor_note = st.text_area(
            "Describe the surplus food in plain English",
            key="intake_sentence",
            placeholder="e.g., 30 boxes of veg biryani ready now",
            height=96,
        )
    with photo_col:
        uploaded_photo = st.file_uploader(
            "Optional food photo",
            type=["jpg", "jpeg", "png", "webp"],
        )

    if st.button("✨ Auto-fill with AI", type="secondary"):
        img_bytes = uploaded_photo.getvalue() if uploaded_photo is not None else None
        img_mime = uploaded_photo.type if uploaded_photo is not None else "image/jpeg"
        with st.spinner("Reading input with Google Gemini (8s timeout)..."):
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
            st.session_state["ai_status_kind"] = "warning"
            st.session_state["ai_status_msg"] = parsed["message"]

    if st.session_state["ai_status_msg"]:
        kind = st.session_state["ai_status_kind"]
        if kind == "success":
            st.success(st.session_state["ai_status_msg"])
        elif kind == "info":
            st.info(st.session_state["ai_status_msg"])
        else:
            st.warning(st.session_state["ai_status_msg"])

    with st.form("confirm_surplus_form"):
        c1, c2 = st.columns(2)
        donor_options = [d[0] for d in MYSURU_DONORS] + ["Other Mysuru Kitchen"]
        donor_choice = c1.selectbox("Donor Kitchen", donor_options)
        donor_location = c2.text_input("Pickup Area", value="Bannimantap, Mysuru")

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
            "Hours Since Cooked (0 = just cooked)",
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

        st.caption(
            "Human-in-the-loop safety rule: Donor reviews and clicks Confirm (AI never certifies food safety on its own)."
        )
        submitted = st.form_submit_button("Confirm & Post Surplus", type="primary")
        if submitted:
            now = datetime.now()
            cooked_at = now - timedelta(hours=float(hours_since_cooked))
            res = create_listing(
                donor_name=donor_choice,
                location=donor_location,
                food_item=food_item.strip() or "Cooked Surplus Meal",
                quantity=int(quantity),
                is_veg=(diet_label == "Veg"),
                cooked_at=cooked_at,
                safe_hours=float(safe_hours),
                now=now,
                db_path=DEFAULT_DB_PATH,
            )
            if not res["accepted"]:
                st.error(res["reason"])
            else:
                ranking = rank_ngos_with_ml(
                    quantity=int(quantity),
                    weekday=res["weekday"],
                    hour_of_day=cooked_at.hour,
                    db_path=DEFAULT_DB_PATH,
                )["ranked_ngos"]
                if ranking:
                    offer = create_priority_offer(
                        listing_id=res["listing_id"],
                        ngo_id=int(ranking[0]["ngo_id"]),
                        created_at=now,
                        db_path=DEFAULT_DB_PATH,
                    )
                    st.success(
                        f"Listing #{res['listing_id']} posted! Priority Offer #1 dispatched to "
                        f"**{offer['ngo_name']}**. Open Tab 2 to simulate NGO reply & live learning."
                    )
                else:
                    st.warning("Listing saved, but no verified NGO currently has enough capacity.")


# =============================================================================
# TAB 2: Predict, Decide, Act & Learn
# =============================================================================
with tab2:
    st.subheader("2. Predict, Decide, Act & Learn — Smart NGO Matching")

    open_listings = get_listings(status="open", db_path=DEFAULT_DB_PATH)
    claimed_listings = get_listings(status="claimed", db_path=DEFAULT_DB_PATH)
    active_pool = open_listings + claimed_listings

    if not active_pool:
        st.info("No active open or claimed listings right now. Post one in Tab 1 or launch a quick demo batch below.")
        if st.button("Create Quick Mysuru Demo Batch (50 meals)", type="primary"):
            ok, msg = _post_and_match_now(
                "Hotel Pai Vista", "Bannimantap, Mysuru", "Vegetable Pulao & Kurma", 50, True, 4.0
            )
            if ok:
                st.rerun()
        st.markdown("---")
        selected_listing = None
        preview_qty = 50
    else:
        options = {
            f"#{item['id']} — {item['food_item']} ({item['quantity']} meals, {item['donor_name']}, {item['status'].upper()})": item
            for item in active_pool
        }
        selected_label = st.selectbox("Active Listing", list(options.keys()))
        selected_listing = options[selected_label]
        preview_qty = int(selected_listing["quantity"])

        safe_dt = datetime.fromisoformat(selected_listing["safe_until"])
        mins_left = max(0, int((safe_dt - datetime.now()).total_seconds() // 60))
        s1, s2, s3 = st.columns(3)
        s1.metric("Quantity", f"{selected_listing['quantity']} meals")
        s2.metric("Status", selected_listing["status"].upper())
        s3.metric("Safe-Until Countdown", f"{mins_left} min left")
        if mins_left <= 60:
            st.warning(f"Urgent safety alert: only {mins_left} minutes left before expiry!")

    cooked_dt = (
        datetime.fromisoformat(selected_listing["cooked_at"])
        if selected_listing
        else datetime.now()
    )
    ml_result = rank_ngos_with_ml(
        quantity=preview_qty,
        weekday=selected_listing["weekday"] if selected_listing else None,
        hour_of_day=cooked_dt.hour,
        db_path=DEFAULT_DB_PATH,
    )

    st.info(f"**Why NGOs are ordered this way:** {ml_result['why_summary']}")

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

    # Live offer simulation controls + Volunteer Driver Dispatch
    if selected_listing is not None:
        with get_connection(DEFAULT_DB_PATH) as conn:
            offers_for_listing = conn.execute(
                """
                SELECT o.*, n.name AS ngo_name, n.has_vehicle
                FROM offers o
                JOIN ngos n ON n.id = o.ngo_id
                WHERE o.listing_id = ?
                ORDER BY o.id DESC
                """,
                (selected_listing["id"],),
            ).fetchall()

        pending_offer = next((dict(o) for o in offers_for_listing if o["status"] == "pending"), None)
        accepted_offer = next((dict(o) for o in offers_for_listing if o["status"] == "accepted"), None)

        if selected_listing["status"] == "open" and pending_offer is not None:
            st.markdown(
                f"#### Current Priority Offer #{pending_offer['escalated_rank']}: "
                f"**{pending_offer['ngo_name']}** (awaiting reply)"
            )
            b1, b2, b3 = st.columns(3)
            if b1.button("✅ Simulate NGO Accept", type="primary", use_container_width=True):
                respond_to_offer(
                    offer_id=int(pending_offer["id"]),
                    accepted=True,
                    reply_minutes=4.5,
                    outcome="accepted",
                    db_path=DEFAULT_DB_PATH,
                )
                st.success(f"{pending_offer['ngo_name']} accepted! ML stats updated.")
                st.rerun()

            if b2.button("❌ Simulate NGO Decline", use_container_width=True):
                respond_to_offer(
                    offer_id=int(pending_offer["id"]),
                    accepted=False,
                    reply_minutes=3.5,
                    outcome="declined",
                    db_path=DEFAULT_DB_PATH,
                )
                next_esc = create_priority_offer(
                    listing_id=int(selected_listing["id"]),
                    db_path=DEFAULT_DB_PATH,
                )
                if next_esc.get("created"):
                    st.warning(
                        f"{pending_offer['ngo_name']} declined. Escalated immediately to "
                        f"**{next_esc['ngo_name']}** (Rank #{next_esc['escalated_rank']})."
                    )
                st.rerun()

            if b3.button("⏳ Simulate NGO Ignore (15m Escalate)", use_container_width=True):
                esc = escalate_offer(
                    listing_id=int(selected_listing["id"]),
                    timeout_minutes=15.0,
                    db_path=DEFAULT_DB_PATH,
                )
                if esc.get("escalated"):
                    st.warning(
                        f"{pending_offer['ngo_name']} ignored the offer. Auto-escalated to "
                        f"**{esc['ngo_name']}** (Rank #{esc['escalated_rank']})."
                    )
                else:
                    st.error(esc.get("reason", "Escalation ended."))
                st.rerun()

        elif selected_listing["status"] == "claimed":
            needs_volunteer = accepted_offer is not None and not bool(accepted_offer["has_vehicle"])
            listing_key = str(selected_listing["id"])

            if needs_volunteer:
                st.warning(
                    f"**{accepted_offer['ngo_name']}** does not have its own pickup vehicle. "
                    "Assign a volunteer driver from the Mysuru pool below:"
                )
            volunteer_options = ["NGO Own Vehicle"] + [
                f"{v['name']} — {v['vehicle']} ({v['area']})" for v in MYSURU_VOLUNTEERS
            ]
            default_idx = 1 if needs_volunteer else 0
            chosen_driver = st.selectbox(
                "Pickup Transport",
                volunteer_options,
                index=default_idx,
                key=f"driver_select_{listing_key}",
            )
            st.session_state["assigned_volunteers"][listing_key] = chosen_driver

            if st.button("🚚 Confirm Pickup & Delivery Complete", type="primary"):
                mark_delivered(int(selected_listing["id"]), db_path=DEFAULT_DB_PATH)
                st.success(f"Delivery confirmed ({chosen_driver}) and logged to impact metrics!")
                st.rerun()

        if offers_for_listing:
            with st.expander("Offer Learning & Escalation Trail"):
                st.dataframe(
                    pd.DataFrame([dict(o) for o in offers_for_listing])[
                        ["escalated_rank", "ngo_name", "status", "reply_minutes", "created_at"]
                    ],
                    use_container_width=True,
                    hide_index=True,
                )


# =============================================================================
# TAB 3: Explain & Prove (Impact, Forecast & Simulation)
# =============================================================================
with tab3:
    st.subheader("3. Explain & Prove — Impact, Forecast vs. Simple Average & 400-Donation Simulation")

    st.markdown("#### Meals Delivered in the Last 30 Days")
    meals_30_df = pd.DataFrame(get_last_30_days_meals(days=30, db_path=DEFAULT_DB_PATH))
    st.bar_chart(meals_30_df.set_index("date")["meals_delivered"])
    st.caption("Impact estimates assume 0.4 kg of food per meal and 2.5 kg CO2e avoided per kg rescued (FAO).")

    st.markdown("---")
    model_info = train_acceptance_model(db_path=DEFAULT_DB_PATH)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Classifier", "Logistic Regression")
    c2.metric(
        "Test Accuracy",
        f"{model_info['test_accuracy'] * 100:.1f}%" if model_info["test_accuracy"] is not None else "N/A",
    )
    c3.metric("Train / Test Split", f"{model_info['train_size']} / {model_info['test_size']}")
    c4.metric("Decided Historical Offers", f"{model_info['total_offers']}")

    st.markdown("---")
    forecast_data = forecast_tomorrow_and_backtest(db_path=DEFAULT_DB_PATH)

    st.markdown(f"#### Tomorrow's Surplus Forecast ({forecast_data['tomorrow_weekday']})")
    f1, f2, f3, f4 = st.columns(4)
    f1.metric("Weekday Forecast", f"{forecast_data['tomorrow_forecast_meals']:.1f} meals")
    f2.metric(
        "Zero-Surplus Days Counted",
        f"{forecast_data['tomorrow_zero_days']} / {forecast_data['tomorrow_total_days']}",
    )
    f3.metric(
        "Weekday Forecaster MAE",
        f"{forecast_data['backtest_mae']:.1f} meals",
        delta=f"{forecast_data['backtest_mae'] - forecast_data['simple_avg_mae']:.1f} vs. Simple Avg ({forecast_data['simple_avg_mae']:.1f})",
        delta_color="inverse",
    )
    f4.metric(
        "Beats Simple Average?",
        "YES" if forecast_data["beats_simple_average"] else "CLOSE",
    )

    fc_col, bt_col = st.columns(2)
    with fc_col:
        st.caption("Same-Weekday Averages (counting zero-surplus days to avoid upward bias)")
        wk_df = forecast_data["weekday_table"]
        st.bar_chart(wk_df.set_index("weekday")["avg_meals"])
    with bt_col:
        st.caption("Back-Test: Same-Weekday Forecaster vs. Simple Overall Average")
        st.dataframe(forecast_data["backtest_table"], use_container_width=True, hide_index=True)

    st.markdown("---")
    st.markdown("#### 400-Donation Multi-Seed Simulation (Proving Lower Waiting Time)")
    if st.button("Run 400-Donation Simulation", type="primary"):
        with st.spinner("Running 400-donation simulation across 5 random seeds..."):
            st.session_state["sim_results"] = run_400_listing_simulation(
                n_listings=400,
                db_path=DEFAULT_DB_PATH,
            )

    sim = st.session_state["sim_results"]
    if sim is not None:
        s_col1, s_col2, s_col3 = st.columns(3)
        s_col1.metric(
            "Smart Matching Avg Wait Time",
            f"{sim['smart_avg_wait_min']} min",
            delta=f"{sim['smart_avg_wait_min'] - sim['baseline_avg_wait_min']:.1f} min vs. Distance-Only ({sim['baseline_avg_wait_min']} min)",
            delta_color="inverse",
        )
        s_col2.metric(
            "Byte Crew Rescue Rate",
            f"{sim['smart_rescue_pct']}%",
            delta=f"+{sim['rescue_gain_pct']}% vs. Distance-Only",
        )
        s_col3.metric(
            "Extra Meals Rescued / 400",
            f"+{sim['extra_meals_per_400']:,} meals",
        )

        chart_col, table_col = st.columns(2)
        with chart_col:
            comp_df = sim["comparison_table"]
            st.bar_chart(comp_df.set_index("Strategy")["Avg Time to Claim (min)"])
        with table_col:
            st.dataframe(sim["comparison_table"], use_container_width=True, hide_index=True)
    else:
        st.info(
            "Click **Run 400-Donation Simulation** above to prove smart matching cuts waiting time compared to distance-only rules."
        )

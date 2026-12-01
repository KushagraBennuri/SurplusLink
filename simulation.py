"""Same-weekday surplus forecasting and 400-listing multi-seed simulation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import random
from typing import Any

import pandas as pd

from db import (
    MYSURU_NEIGHBORHOOD_OPTIONS,
    WEEKDAYS,
    compute_mysuru_distance_km,
    get_connection,
    get_ngo_stats,
    get_weekday_surplus_average,
    resolve_mysuru_coords,
)
from ml_engine import rank_ngos_with_ml, train_acceptance_model


def compute_weekday_forecasts(db_path: str | Path | None = None) -> pd.DataFrame:
    """Return unbiased same-weekday surplus averages (counting zero-surplus days)."""
    rows = [get_weekday_surplus_average(day, db_path=db_path) for day in WEEKDAYS]
    return pd.DataFrame(rows)


def forecast_tomorrow_and_backtest(
    reference_date: datetime | None = None,
    lookback_days: int = 14,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Predict tomorrow's surplus using same-weekday averages and generate a back-test table."""
    today = reference_date or datetime.now()
    tomorrow_weekday = WEEKDAYS[(today.weekday() + 1) % 7]

    weekday_df = compute_weekday_forecasts(db_path=db_path)
    avg_by_weekday = {
        row["weekday"]: float(row["avg_meals"])
        for _, row in weekday_df.iterrows()
    }
    tomorrow_info = get_weekday_surplus_average(tomorrow_weekday, db_path=db_path)

    with get_connection(db_path) as conn:
        all_daily_rows = conn.execute(
            """
            SELECT SUBSTR(cooked_at, 1, 10) AS day_date, weekday, SUM(quantity) AS actual_meals
            FROM listings
            WHERE status NOT IN ('refused', 'cancelled')
            GROUP BY SUBSTR(cooked_at, 1, 10), weekday
            ORDER BY day_date DESC
            """
        ).fetchall()

    simple_overall_avg = (
        round(sum(int(r["actual_meals"] or 0) for r in all_daily_rows) / len(all_daily_rows), 1)
        if all_daily_rows
        else 0.0
    )
    daily_rows = all_daily_rows[: int(lookback_days)]

    backtest_records: list[dict[str, Any]] = []
    for r in reversed(daily_rows):
        actual = int(r["actual_meals"] or 0)
        weekday_forecast = round(avg_by_weekday.get(r["weekday"], 0.0), 1)
        backtest_records.append(
            {
                "Date": r["day_date"],
                "Weekday": r["weekday"],
                "Actual Meals": actual,
                "Weekday Forecast": weekday_forecast,
                "Simple Avg Baseline": simple_overall_avg,
                "Weekday Abs Error": round(abs(actual - weekday_forecast), 1),
                "Simple Avg Abs Error": round(abs(actual - simple_overall_avg), 1),
            }
        )

    backtest_df = pd.DataFrame(backtest_records)
    mae = round(float(backtest_df["Weekday Abs Error"].mean()), 2) if not backtest_df.empty else 0.0
    simple_mae = (
        round(float(backtest_df["Simple Avg Abs Error"].mean()), 2)
        if not backtest_df.empty
        else 0.0
    )

    return {
        "tomorrow_weekday": tomorrow_weekday,
        "tomorrow_forecast_meals": tomorrow_info["avg_meals"],
        "tomorrow_zero_days": tomorrow_info["zero_surplus_days"],
        "tomorrow_total_days": tomorrow_info["total_days"],
        "simple_overall_avg": simple_overall_avg,
        "weekday_table": weekday_df,
        "backtest_table": backtest_df,
        "backtest_mae": mae,
        "simple_avg_mae": simple_mae,
        "beats_simple_average": mae <= simple_mae,
    }


def run_400_listing_simulation(
    n_listings: int = 400,
    seeds: tuple[int, ...] = (7, 21, 42, 84, 128),
    max_distance_km: float | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compare Proximity-Only dispatch vs. SurplusLink ML Ranking + 15-min Escalation + Broadcast-All."""
    ngo_stats = [n for n in get_ngo_stats(db_path=db_path) if n["is_verified"]]
    model_bundle = train_acceptance_model(db_path=db_path)
    true_probs = {
        ngo["name"]: max(0.08, min(0.95, float(ngo["raw_acceptance_rate"])))
        for ngo in ngo_stats
    }

    sim_locations = [resolve_mysuru_coords(loc) for loc in MYSURU_NEIGHBORHOOD_OPTIONS[:7]]
    seed_results: list[dict[str, Any]] = []

    for seed in seeds:
        rng = random.Random(seed)
        baseline_rescued = 0
        baseline_meals = 0
        baseline_wait_total = 0.0

        smart_rescued = 0
        smart_meals = 0
        smart_wait_total = 0.0

        for _ in range(n_listings):
            qty = rng.randint(25, 95)
            weekday = rng.choice(WEEKDAYS)
            hour = rng.choice([14, 15, 20, 21, 22])
            safe_minutes = rng.choice([180.0, 210.0, 240.0])
            is_veg = rng.random() < 0.78
            donor_lat, donor_lng = rng.choice(sim_locations)

            eligible = []
            for n in ngo_stats:
                if int(n["capacity"]) < qty:
                    continue
                if (not is_veg) and bool(n.get("veg_only")):
                    continue
                dist = compute_mysuru_distance_km(donor_lat, donor_lng, n["latitude"], n["longitude"])
                if max_distance_km is not None and dist > float(max_distance_km):
                    continue
                eligible.append({**n, "eff_dist": dist})

            if not eligible:
                continue

            # Strategy 1: Baseline (Nearest distance first, no ML demotion, slow manual retry)
            nearest_first = sorted(eligible, key=lambda n: n["eff_dist"])
            chosen_base = nearest_first[0]
            if rng.random() < true_probs[chosen_base["name"]]:
                baseline_rescued += 1
                baseline_meals += qty
                baseline_wait_total += rng.uniform(5.0, 12.0)
            else:
                if len(nearest_first) > 1 and safe_minutes >= 180 and rng.random() < (
                    true_probs[nearest_first[1]["name"]] * 0.55
                ):
                    baseline_rescued += 1
                    baseline_meals += qty
                    baseline_wait_total += rng.uniform(35.0, 55.0)
                else:
                    baseline_wait_total += 45.0

            # Strategy 2: SurplusLink (ML Ranking -> Priority #1 -> Priority #2 -> Broadcast to all remaining)
            ml_ranked = rank_ngos_with_ml(
                quantity=qty,
                weekday=weekday,
                hour_of_day=hour,
                max_distance_km=max_distance_km,
                is_veg=is_veg,
                donor_lat=donor_lat,
                donor_lng=donor_lng,
                model_bundle=model_bundle,
                db_path=db_path,
            )["ranked_ngos"]

            elapsed = 0.0
            claimed = False
            for ngo in ml_ranked[:2]:
                if elapsed + 15.0 > safe_minutes:
                    break
                if rng.random() < true_probs[ngo["name"]]:
                    reply = rng.uniform(3.0, min(11.0, float(ngo["avg_reply_minutes"]) + 2.0))
                    smart_rescued += 1
                    smart_meals += qty
                    smart_wait_total += elapsed + reply
                    claimed = True
                    break
                elapsed += 15.0

            if not claimed and len(ml_ranked) > 2 and elapsed + 15.0 <= safe_minutes:
                broadcast_replies: list[float] = []
                for ngo in ml_ranked[2:]:
                    if rng.random() < true_probs[ngo["name"]]:
                        broadcast_replies.append(
                            rng.uniform(2.5, min(10.0, float(ngo["avg_reply_minutes"]) + 1.5))
                        )
                if broadcast_replies:
                    smart_rescued += 1
                    smart_meals += qty
                    smart_wait_total += elapsed + min(broadcast_replies)
                    claimed = True
                else:
                    elapsed += 15.0

            if not claimed:
                smart_wait_total += elapsed

        seed_results.append(
            {
                "seed": seed,
                "baseline_rescue_pct": round((baseline_rescued / n_listings) * 100.0, 1),
                "smart_rescue_pct": round((smart_rescued / n_listings) * 100.0, 1),
                "baseline_meals": baseline_meals,
                "smart_meals": smart_meals,
                "baseline_avg_wait_min": round(baseline_wait_total / n_listings, 1),
                "smart_avg_wait_min": round(smart_wait_total / n_listings, 1),
            }
        )

    per_seed_df = pd.DataFrame(seed_results)
    avg_base_pct = round(float(per_seed_df["baseline_rescue_pct"].mean()), 1)
    avg_smart_pct = round(float(per_seed_df["smart_rescue_pct"].mean()), 1)
    avg_base_wait = round(float(per_seed_df["baseline_avg_wait_min"].mean()), 1)
    avg_smart_wait = round(float(per_seed_df["smart_avg_wait_min"].mean()), 1)
    avg_base_meals = int(round(float(per_seed_df["baseline_meals"].mean())))
    avg_smart_meals = int(round(float(per_seed_df["smart_meals"].mean())))

    comparison_df = pd.DataFrame(
        [
            {
                "Strategy": "Proximity-Only (Baseline)",
                "Rescue Rate (%)": avg_base_pct,
                "Avg Time to Claim (min)": avg_base_wait,
                "Meals Rescued (per 400)": avg_base_meals,
            },
            {
                "Strategy": "SurplusLink (ML + 15m + Broadcast)",
                "Rescue Rate (%)": avg_smart_pct,
                "Avg Time to Claim (min)": avg_smart_wait,
                "Meals Rescued (per 400)": avg_smart_meals,
            },
        ]
    )

    return {
        "n_listings": n_listings,
        "seeds": list(seeds),
        "comparison_table": comparison_df,
        "per_seed_table": per_seed_df,
        "baseline_rescue_pct": avg_base_pct,
        "smart_rescue_pct": avg_smart_pct,
        "rescue_gain_pct": round(avg_smart_pct - avg_base_pct, 1),
        "baseline_avg_wait_min": avg_base_wait,
        "smart_avg_wait_min": avg_smart_wait,
        "extra_meals_per_400": avg_smart_meals - avg_base_meals,
    }

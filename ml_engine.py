"""ML acceptance classifier (scikit-learn Logistic Regression) and fair, transparent NGO ranking engine.

Incorporates:
- Exposure-weighted, L2-tuned Logistic Regression with counterfactual baseline inference
- Dynamic Donor <-> Mysuru NGO road distances (Haversine x 1.25)
- Veg-Only NGO dietary policy filtering
- 24-hour NGO Daily Load Cap & saturation penalty (prevents overloading one partner)
- Cold-Start Exploration Bonus for newly verified NGOs (< 3 decided offers)
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, log_loss
from sklearn.model_selection import StratifiedKFold, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from db import (
    apply_deterministic_tie_breaker,
    compute_composite_match_score,
    compute_exposure_sample_weights,
    compute_mysuru_distance_km,
    get_cold_start_alpha,
    get_driver_offer_history,
    get_driver_stats,
    get_ngo_stats,
    get_offer_history,
    prepare_debias_feature_row,
)

CONTEXT_NUMERIC_COLUMNS = [
    "distance_km",
    "hour_of_day",
    "quantity",
    "capacity_utilization",
    "has_vehicle",
    "is_veg",
    "is_broadcast",
]
FEATURE_COLUMNS = ["ngo_name", "weekday", *CONTEXT_NUMERIC_COLUMNS]
DRIVER_FEATURE_COLUMNS = ["driver_name", "weekday", *CONTEXT_NUMERIC_COLUMNS]
L2_CANDIDATE_CS = (0.15, 0.25, 0.35, 0.6)


def _build_acceptance_preprocessor(entity_col: str) -> ColumnTransformer:
    return ColumnTransformer(
        transformers=[
            (
                "cat",
                OneHotEncoder(handle_unknown="ignore"),
                [entity_col, "weekday"],
            ),
            (
                "num",
                StandardScaler(),
                CONTEXT_NUMERIC_COLUMNS,
            ),
        ]
    )


def _select_best_l2_c(
    X_train: pd.DataFrame,
    y_train: pd.Series,
    w_train: pd.Series,
    entity_col: str,
    candidate_cs: tuple[float, ...] = L2_CANDIDATE_CS,
    random_state: int = 42,
) -> float:
    """Tune L2 regularization strength C via stratified cross-validated log-loss."""
    class_counts = y_train.value_counts()
    min_class_count = int(class_counts.min()) if len(class_counts) >= 2 else 0
    if min_class_count < 2 or len(X_train) < 12:
        return 0.25

    n_splits = min(4, min_class_count)
    skf = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=random_state)
    best_c = 0.25
    best_loss = float("inf")

    for c_val in candidate_cs:
        fold_losses: list[float] = []
        for tr_idx, va_idx in skf.split(X_train, y_train):
            y_tr = y_train.iloc[tr_idx]
            y_va = y_train.iloc[va_idx]
            if y_tr.nunique() < 2:
                continue
            fold_pipe = Pipeline(
                steps=[
                    ("prep", _build_acceptance_preprocessor(entity_col)),
                    ("clf", LogisticRegression(C=float(c_val), max_iter=1000, random_state=random_state)),
                ]
            )
            fold_pipe.fit(
                X_train.iloc[tr_idx],
                y_tr,
                clf__sample_weight=w_train.iloc[tr_idx].to_numpy(),
            )
            probs = fold_pipe.predict_proba(X_train.iloc[va_idx])
            fold_losses.append(
                float(
                    log_loss(
                        y_va,
                        probs,
                        sample_weight=w_train.iloc[va_idx].to_numpy(),
                        labels=[0, 1],
                    )
                )
            )
        if fold_losses:
            mean_loss = sum(fold_losses) / float(len(fold_losses))
            if mean_loss < best_loss - 1e-6:
                best_loss = mean_loss
                best_c = float(c_val)

    return best_c


def _train_binary_acceptance_pipeline(
    decided: list[dict[str, Any]],
    entity_col: str,
    test_size: float = 0.25,
    random_state: int = 42,
    trained_note: str = "Debiased Logistic Regression trained with exposure weighting and L2 tuning.",
) -> dict[str, Any]:
    """Shared debiased Logistic Regression pipeline builder for NGO and Volunteer Driver acceptance."""
    feature_cols = [entity_col, "weekday", *CONTEXT_NUMERIC_COLUMNS]
    if len(decided) < 12:
        return {
            "trained": False,
            "model": None,
            "entity_col": entity_col,
            "features": feature_cols,
            "best_c": None,
            "bias_mitigation": "exposure_weighted_l2_counterfactual",
            "train_accuracy": None,
            "test_accuracy": None,
            "train_size": len(decided),
            "test_size": 0,
            "total_offers": len(decided),
            "note": "Insufficient decided offers for train/test split; using smoothed empirical fallback.",
        }

    prepared_rows = [
        prepare_debias_feature_row(row, entity_col=entity_col, neutral_inference=False)
        for row in decided
    ]
    sample_weights = compute_exposure_sample_weights(decided, entity_col=entity_col)

    X = pd.DataFrame(prepared_rows)[feature_cols]
    y = pd.Series([1 if int(row.get("accepted") or 0) == 1 else 0 for row in decided], dtype=int)
    w = pd.Series(sample_weights, dtype=float)

    if y.nunique() < 2:
        return {
            "trained": False,
            "model": None,
            "entity_col": entity_col,
            "features": feature_cols,
            "best_c": None,
            "bias_mitigation": "exposure_weighted_l2_counterfactual",
            "train_accuracy": None,
            "test_accuracy": None,
            "train_size": len(decided),
            "test_size": 0,
            "total_offers": len(decided),
            "note": "Single-class offer history so far; using smoothed empirical fallback.",
        }

    stratify_target = y if y.nunique() > 1 and y.value_counts().min() >= 2 else None
    X_train, X_test, y_train, y_test, w_train, _w_test = train_test_split(
        X,
        y,
        w,
        test_size=test_size,
        random_state=random_state,
        stratify=stratify_target,
    )

    best_c = _select_best_l2_c(
        X_train=X_train,
        y_train=y_train,
        w_train=w_train,
        entity_col=entity_col,
        random_state=random_state,
    )

    pipeline = Pipeline(
        steps=[
            ("prep", _build_acceptance_preprocessor(entity_col)),
            ("clf", LogisticRegression(C=best_c, max_iter=1000, random_state=random_state)),
        ]
    )
    pipeline.fit(X_train, y_train, clf__sample_weight=w_train.to_numpy())

    train_acc = float(accuracy_score(y_train, pipeline.predict(X_train)))
    test_acc = float(accuracy_score(y_test, pipeline.predict(X_test)))

    return {
        "trained": True,
        "model": pipeline,
        "entity_col": entity_col,
        "features": feature_cols,
        "best_c": best_c,
        "bias_mitigation": "exposure_weighted_l2_counterfactual",
        "train_accuracy": round(train_acc, 4),
        "test_accuracy": round(test_acc, 4),
        "train_size": int(len(X_train)),
        "test_size": int(len(X_test)),
        "total_offers": int(len(X)),
        "acceptance_base_rate": round(float(y.mean()), 4),
        "note": trained_note,
    }


def train_acceptance_model(
    db_path: str | Path | None = None,
    test_size: float = 0.25,
    random_state: int = 42,
) -> dict[str, Any]:
    """Train an exposure-weighted, L2-tuned Logistic Regression classifier on NGO offer responses."""
    history = get_offer_history(db_path=db_path)
    decided = [
        row
        for row in history
        if row["offer_status"] in ("accepted", "declined", "ignored", "expired", "ngo_cancelled", "no_show")
    ]
    return _train_binary_acceptance_pipeline(
        decided=decided,
        entity_col="ngo_name",
        test_size=test_size,
        random_state=random_state,
        trained_note=(
            "Exposure-weighted, L2-tuned Logistic Regression trained on NGO, dynamic Mysuru distance, "
            "capacity utilization, transport/dietary context, escalation stage, hour, weekday, and quantity."
        ),
    )


def train_driver_acceptance_model(
    db_path: str | Path | None = None,
    test_size: float = 0.25,
    random_state: int = 42,
) -> dict[str, Any]:
    """Train an exposure-weighted, L2-tuned Logistic Regression classifier on Volunteer Driver responses."""
    history = get_driver_offer_history(db_path=db_path)
    decided = [
        row
        for row in history
        if row["offer_status"] in ("accepted", "declined", "ignored", "driver_released")
    ]
    return _train_binary_acceptance_pipeline(
        decided=decided,
        entity_col="driver_name",
        test_size=test_size,
        random_state=random_state,
        trained_note=(
            "Exposure-weighted, L2-tuned Logistic Regression trained on volunteer driver, pickup distance, "
            "capacity utilization, escalation stage, time of day, weekday, and batch size."
        ),
    )


def _predict_entity_acceptance_probability(
    model_bundle: dict[str, Any],
    entity_col: str,
    entity_name: str,
    distance_km: float,
    hour_of_day: int,
    weekday: str,
    quantity: int,
    fallback_rate: float = 0.5,
    capacity: int | None = None,
    capacity_utilization: float | None = None,
    has_vehicle: bool | int | None = None,
    is_veg: bool = True,
) -> float:
    model = model_bundle.get("model") if model_bundle else None
    if model is None:
        return float(fallback_rate)

    row_input: dict[str, Any] = {
        entity_col: entity_name,
        "distance_km": float(distance_km),
        "hour_of_day": int(hour_of_day),
        "weekday": weekday,
        "quantity": int(quantity),
        "is_veg": 1 if is_veg else 0,
    }
    if capacity is not None:
        if entity_col == "driver_name":
            row_input["capacity_meals"] = int(capacity)
        else:
            row_input["capacity"] = int(capacity)
    if capacity_utilization is not None:
        row_input["capacity_utilization"] = float(capacity_utilization)
    if has_vehicle is not None:
        row_input["has_vehicle"] = 1 if has_vehicle else 0

    feature_cols = model_bundle.get("features") or [entity_col, "weekday", *CONTEXT_NUMERIC_COLUMNS]
    prepared = prepare_debias_feature_row(row_input, entity_col=entity_col, neutral_inference=True)
    sample = pd.DataFrame([prepared])[feature_cols]
    prob = float(model.predict_proba(sample)[0][1])
    return max(0.01, min(0.99, prob))


def predict_acceptance_probability(
    model_bundle: dict[str, Any],
    ngo_name: str,
    distance_km: float,
    hour_of_day: int,
    weekday: str,
    quantity: int,
    fallback_rate: float = 0.5,
    capacity: int | None = None,
    has_vehicle: bool | int | None = None,
    is_veg: bool = True,
) -> float:
    """Predict counterfactual acceptance probability [0.01, 0.99] for an NGO on a specific listing."""
    return _predict_entity_acceptance_probability(
        model_bundle=model_bundle,
        entity_col="ngo_name",
        entity_name=ngo_name,
        distance_km=distance_km,
        hour_of_day=hour_of_day,
        weekday=weekday,
        quantity=quantity,
        fallback_rate=fallback_rate,
        capacity=capacity,
        has_vehicle=has_vehicle,
        is_veg=is_veg,
    )


def rank_ngos_with_ml(
    quantity: int,
    weekday: str | None = None,
    hour_of_day: int | None = None,
    exclude_ngo_ids: set[int] | None = None,
    require_verified: bool = True,
    max_distance_km: float | None = None,
    is_veg: bool = True,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    enforce_daily_cap: bool = True,
    perishability_type: str = "perishable",
    cold_start_alpha: float | None = None,
    model_bundle: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Rank eligible NGOs by ML acceptance, wait time, road distance, 24h load cap, UCB cold-start, and deterministic tie-breaking."""
    now = datetime.now()
    resolved_weekday = weekday or now.strftime("%A")
    resolved_hour = int(hour_of_day if hour_of_day is not None else now.hour)
    excluded = exclude_ngo_ids or set()
    perish = "non_perishable" if str(perishability_type or "").lower() == "non_perishable" else "perishable"
    eff_alpha = (
        float(cold_start_alpha)
        if cold_start_alpha is not None
        else get_cold_start_alpha(db_path=db_path)
    )

    bundle = model_bundle or train_acceptance_model(db_path=db_path)
    ngo_stats = get_ngo_stats(db_path=db_path)
    total_network_offers = max(1, sum(int(n.get("total_decided") or 0) for n in ngo_stats))

    ranked: list[dict[str, Any]] = []
    excluded_veg_only: list[str] = []
    excluded_daily_cap: list[str] = []

    for ngo in ngo_stats:
        if ngo["ngo_id"] in excluded:
            continue
        if require_verified and not ngo["is_verified"]:
            continue
        if int(ngo["capacity"]) < int(quantity):
            continue
        if (not is_veg) and bool(ngo.get("veg_only")):
            excluded_veg_only.append(str(ngo["name"]))
            continue

        remaining_daily = int(ngo.get("remaining_daily_cap", int(ngo["capacity"]) * 2))
        daily_load = int(ngo.get("daily_load_meals", 0))
        daily_cap = int(ngo.get("daily_cap_meals", max(120, int(ngo["capacity"]) * 2)))
        daily_load_pct = float(ngo.get("daily_load_pct", 0.0))

        if enforce_daily_cap and remaining_daily < int(quantity):
            excluded_daily_cap.append(f"{ngo['name']} ({daily_load}/{daily_cap} meals today)")
            continue

        if (
            donor_lat is not None
            and donor_lng is not None
            and ngo.get("latitude") is not None
            and ngo.get("longitude") is not None
        ):
            eff_dist = compute_mysuru_distance_km(donor_lat, donor_lng, ngo["latitude"], ngo["longitude"])
        else:
            eff_dist = float(ngo["distance_km"])

        if max_distance_km is not None and eff_dist > float(max_distance_km):
            continue

        ml_prob = predict_acceptance_probability(
            model_bundle=bundle,
            ngo_name=ngo["name"],
            distance_km=eff_dist,
            hour_of_day=resolved_hour,
            weekday=resolved_weekday,
            quantity=quantity,
            fallback_rate=ngo["smoothed_acceptance_rate"],
            capacity=int(ngo["capacity"]),
            has_vehicle=bool(ngo.get("has_vehicle")),
            is_veg=bool(is_veg),
        )
        blended_acceptance = 0.70 * ml_prob + 0.30 * float(ngo["smoothed_acceptance_rate"])

        decided = int(ngo["total_decided"])
        smoothed_wait = (float(ngo["avg_reply_minutes"]) * decided + 8.0 * 2.0) / (decided + 2.0)
        vehicle_bonus = 0.05 if ngo["has_vehicle"] else -0.05
        metrics = compute_composite_match_score(
            acceptance_prob=blended_acceptance,
            avg_reply_minutes=smoothed_wait,
            distance_km=eff_dist,
            decided_offers=decided,
            total_network_offers=total_network_offers,
            daily_load_meals=daily_load,
            daily_cap_meals=daily_cap,
            perishability_type=perish,
            extra_bonus=vehicle_bonus,
            cold_start_alpha=eff_alpha,
        )
        waiting_penalty = metrics["waiting_penalty"]
        distance_penalty = metrics["distance_penalty"]
        cold_start_bonus = metrics["cold_start_bonus"]
        load_penalty = metrics["load_penalty"]
        score = metrics["score"]
        vehicle_label = "Own vehicle" if ngo["has_vehicle"] else "Volunteer driver needed"
        dietary_policy = "Veg Only" if ngo.get("veg_only") else "Veg & Non-Veg"

        fairness_parts: list[str] = []
        if cold_start_bonus > 0:
            fairness_parts.append(f"+{cold_start_bonus:.3f} UCB cold-start")
        if load_penalty > 0:
            fairness_parts.append(f"-{load_penalty:.2f} high daily load")
        if perish == "non_perishable":
            fairness_parts.append("Flexible dry-goods pace")
        fairness_note = ", ".join(fairness_parts) if fairness_parts else "Standard"
        daily_load_label = f"{daily_load}/{daily_cap} ({daily_load_pct:.0f}%)"

        explanation = (
            f"{ngo['name']} ({eff_dist:.1f} km): "
            f"{blended_acceptance * 100:.0f}% predicted acceptance, "
            f"{smoothed_wait:.1f} min typical reply, 24h load {daily_load_label}, "
            f"{vehicle_label.lower()}, {dietary_policy}."
        )

        ranked.append(
            {
                **ngo,
                "hub_distance_km": float(ngo["distance_km"]),
                "distance_km": eff_dist,
                "ml_acceptance_pct": round(ml_prob * 100.0, 1),
                "predicted_acceptance_pct": round(blended_acceptance * 100.0, 1),
                "smoothed_wait_minutes": round(smoothed_wait, 1),
                "waiting_penalty": round(waiting_penalty, 4),
                "distance_penalty": round(distance_penalty, 4),
                "cold_start_bonus": cold_start_bonus,
                "exploration_bonus": cold_start_bonus,
                "load_penalty": load_penalty,
                "daily_load_label": daily_load_label,
                "fairness_note": fairness_note,
                "perishability_type": perish,
                "score": round(score, 4),
                "vehicle_label": vehicle_label,
                "dietary_policy": dietary_policy,
                "explanation": explanation,
            }
        )

    ranked = apply_deterministic_tie_breaker(ranked)

    why_summary = _build_plain_english_summary(
        ranked,
        max_distance_km=max_distance_km,
        is_veg=is_veg,
        perishability_type=perish,
        cold_start_alpha=eff_alpha,
        excluded_veg_only=excluded_veg_only,
        excluded_daily_cap=excluded_daily_cap,
    )
    return {
        "ranked_ngos": ranked,
        "excluded_veg_only": excluded_veg_only,
        "excluded_daily_cap": excluded_daily_cap,
        "perishability_type": perish,
        "cold_start_alpha": round(eff_alpha, 3),
        "why_summary": why_summary,
        "model_metrics": {
            "trained": bundle.get("trained", False),
            "train_accuracy": bundle.get("train_accuracy"),
            "test_accuracy": bundle.get("test_accuracy"),
            "total_offers": bundle.get("total_offers", 0),
            "best_c": bundle.get("best_c"),
            "bias_mitigation": bundle.get("bias_mitigation"),
        },
    }


def _build_plain_english_summary(
    ranked: list[dict[str, Any]],
    max_distance_km: float | None = None,
    is_veg: bool = True,
    perishability_type: str = "perishable",
    cold_start_alpha: float = 0.12,
    excluded_veg_only: list[str] | None = None,
    excluded_daily_cap: list[str] | None = None,
) -> str:
    """Create a plain-English summary explaining why NGOs are ordered this way."""
    if not ranked:
        radius_note = f" within {max_distance_km:.0f} km" if max_distance_km is not None else ""
        diet_note = " accepting Non-Veg food" if not is_veg else ""
        cap_note = f" Daily cap reached for: {', '.join(excluded_daily_cap)}." if excluded_daily_cap else ""
        return (
            f"No single verified NGO{diet_note} currently has enough remaining capacity{radius_note} for this full batch."
            f"{cap_note} Use Multi-NGO Split Dispatch to divide this donation across multiple verified NGOs."
        )

    top = ranked[0]
    lines = [
        f"**{top['name']}** is ranked #1 ({top['predicted_acceptance_pct']:.0f}% predicted acceptance, "
        f"~{top['smoothed_wait_minutes']:.1f} min typical reply, {top['distance_km']:.1f} km road distance, "
        f"24h load {top['daily_load_label']})."
    ]

    if top.get("tie_break_reason"):
        lines.append(f"**Deterministic Tie-Breaker**: {top['tie_break_reason']}")

    if perishability_type == "non_perishable":
        lines.append(
            "Non-perishable dry/packaged batch: relaxed urgency weighting prioritizes NGO capacity and fair rotation over rapid-spoilage sprint speed."
        )

    demoted_nearby = [
        ngo for ngo in ranked[1:] if float(ngo["distance_km"]) < float(top["distance_km"])
    ]
    if demoted_nearby:
        closest_demoted = demoted_nearby[0]
        lines.append(
            f"Although **{closest_demoted['name']}** is closer ({closest_demoted['distance_km']:.1f} km), "
            f"it is demoted to #{ranked.index(closest_demoted) + 1} due to lower predicted acceptance "
            f"(**{closest_demoted['predicted_acceptance_pct']:.0f}%**) and a slower "
            f"~{closest_demoted['smoothed_wait_minutes']:.1f} min reply time—reducing spoilage risk."
        )
    else:
        lines.append(
            "Rankings weigh predicted acceptance likelihood, reply speed, 24-hour daily load balance, UCB cold-start fairness, and Mysuru road distance."
        )

    boosted = [
        f"{n['name']} (+{float(n.get('cold_start_bonus', 0.0)):.3f})"
        for n in ranked
        if float(n.get("cold_start_bonus", 0.0)) > 0
    ]
    if boosted:
        lines.append(
            f"UCB Cold-Start Exploration (alpha={cold_start_alpha:.2f}) active for new partner(s): **{', '.join(boosted)}**."
        )

    if (not is_veg) and excluded_veg_only:
        skipped = ", ".join(excluded_veg_only)
        lines.append(f"Dietary filter automatically excluded Veg-Only NGO(s): **{skipped}**.")

    if excluded_daily_cap:
        lines.append(f"24h daily load cap protected saturated NGO(s): **{', '.join(excluded_daily_cap)}**.")

    return " ".join(lines)


def rank_drivers_with_ml(
    quantity: int,
    donor_lat: float | None = None,
    donor_lng: float | None = None,
    weekday: str | None = None,
    hour_of_day: int | None = None,
    exclude_driver_usernames: set[str] | None = None,
    exclude_listing_id: int | None = None,
    perishability_type: str = "perishable",
    cold_start_alpha: float | None = None,
    is_veg: bool = True,
    model_bundle: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Rank eligible volunteer drivers using the shared composite scoring & ML acceptance framework."""
    now = datetime.now()
    resolved_weekday = weekday or now.strftime("%A")
    resolved_hour = int(hour_of_day if hour_of_day is not None else now.hour)
    excluded = {u.strip().lower() for u in (exclude_driver_usernames or set()) if u}
    perish = "non_perishable" if str(perishability_type or "").lower() == "non_perishable" else "perishable"
    eff_alpha = (
        float(cold_start_alpha)
        if cold_start_alpha is not None
        else get_cold_start_alpha(db_path=db_path)
    )

    bundle = model_bundle or train_driver_acceptance_model(db_path=db_path)
    driver_stats = get_driver_stats(
        quantity=int(quantity),
        exclude_listing_id=exclude_listing_id,
        db_path=db_path,
    )
    total_network_offers = max(1, sum(int(d.get("total_decided") or 0) for d in driver_stats))

    ranked: list[dict[str, Any]] = []
    excluded_busy: list[str] = []
    excluded_capacity: list[str] = []

    for drv in driver_stats:
        if str(drv["username"]).lower() in excluded:
            continue
        if drv["is_busy"]:
            excluded_busy.append(f"{drv['name']} ({drv['busy_summary']})")
            continue
        if not drv["capacity_ok"]:
            excluded_capacity.append(f"{drv['name']} (max {drv['capacity_meals']} meals)")
            continue

        if donor_lat is not None and donor_lng is not None:
            eff_dist = compute_mysuru_distance_km(donor_lat, donor_lng, drv["latitude"], drv["longitude"])
        else:
            eff_dist = compute_mysuru_distance_km(12.3052, 76.6552, drv["latitude"], drv["longitude"])

        ml_prob = _predict_entity_acceptance_probability(
            model_bundle=bundle,
            entity_col="driver_name",
            entity_name=drv["name"],
            distance_km=eff_dist,
            hour_of_day=resolved_hour,
            weekday=resolved_weekday,
            quantity=int(quantity),
            fallback_rate=drv["smoothed_acceptance_rate"],
            capacity=int(drv["capacity_meals"]),
            has_vehicle=1,
            is_veg=bool(is_veg),
        )
        blended_acceptance = 0.70 * ml_prob + 0.30 * float(drv["smoothed_acceptance_rate"])

        decided = int(drv["total_decided"])
        smoothed_wait = (float(drv["avg_reply_minutes"]) * decided + 8.0 * 2.0) / (decided + 2.0)
        availability_bonus = 0.05 if not drv["is_busy"] else -0.25
        metrics = compute_composite_match_score(
            acceptance_prob=blended_acceptance,
            avg_reply_minutes=smoothed_wait,
            distance_km=eff_dist,
            decided_offers=decided,
            total_network_offers=total_network_offers,
            daily_load_meals=int(drv["daily_load_meals"]),
            daily_cap_meals=int(drv["daily_cap_meals"]),
            perishability_type=perish,
            extra_bonus=availability_bonus,
            cold_start_alpha=eff_alpha,
        )
        cold_start_bonus = metrics["cold_start_bonus"]
        load_penalty = metrics["load_penalty"]
        score = metrics["score"]

        fairness_parts: list[str] = []
        if cold_start_bonus > 0:
            fairness_parts.append(f"+{cold_start_bonus:.3f} UCB cold-start")
        if load_penalty > 0:
            fairness_parts.append(f"-{load_penalty:.2f} high daily load")
        fairness_note = ", ".join(fairness_parts) if fairness_parts else "Available"

        explanation = (
            f"{drv['name']} ({eff_dist:.1f} km · {drv['vehicle']}): "
            f"{blended_acceptance * 100:.0f}% predicted acceptance, "
            f"{smoothed_wait:.1f} min typical reply, capacity {drv['capacity_meals']} meals, Available."
        )

        ranked.append(
            {
                **drv,
                "distance_km": eff_dist,
                "ml_acceptance_pct": round(ml_prob * 100.0, 1),
                "predicted_acceptance_pct": round(blended_acceptance * 100.0, 1),
                "smoothed_wait_minutes": round(smoothed_wait, 1),
                "waiting_penalty": metrics["waiting_penalty"],
                "distance_penalty": metrics["distance_penalty"],
                "cold_start_bonus": cold_start_bonus,
                "exploration_bonus": cold_start_bonus,
                "load_penalty": load_penalty,
                "fairness_note": fairness_note,
                "perishability_type": perish,
                "score": score,
                "explanation": explanation,
            }
        )

    ranked = apply_deterministic_tie_breaker(ranked)
    why_summary = _build_driver_plain_english_summary(
        ranked=ranked,
        quantity=int(quantity),
        excluded_busy=excluded_busy,
        excluded_capacity=excluded_capacity,
    )
    return {
        "ranked_drivers": ranked,
        "excluded_busy": excluded_busy,
        "excluded_capacity": excluded_capacity,
        "why_summary": why_summary,
        "model_metrics": {
            "trained": bundle.get("trained", False),
            "train_accuracy": bundle.get("train_accuracy"),
            "test_accuracy": bundle.get("test_accuracy"),
            "total_offers": bundle.get("total_offers", 0),
            "best_c": bundle.get("best_c"),
            "bias_mitigation": bundle.get("bias_mitigation"),
        },
    }


def _build_driver_plain_english_summary(
    ranked: list[dict[str, Any]],
    quantity: int,
    excluded_busy: list[str] | None = None,
    excluded_capacity: list[str] | None = None,
) -> str:
    """Create a plain-English summary explaining why volunteer drivers are ordered this way."""
    if not ranked:
        details: list[str] = []
        if excluded_busy:
            details.append(f"Busy on active pickup: {', '.join(excluded_busy)}.")
        if excluded_capacity:
            details.append(f"Under {quantity}-meal capacity: {', '.join(excluded_capacity)}.")
        extra = " ".join(details)
        return f"No eligible available volunteer drivers match this {quantity}-meal batch right now. {extra}".strip()

    top = ranked[0]
    lines = [
        f"**{top['name']}** ({top['vehicle']}, {top['capacity_meals']}-meal cap) is ranked #1 "
        f"({top['predicted_acceptance_pct']:.0f}% predicted acceptance, ~{top['smoothed_wait_minutes']:.1f} min typical reply, "
        f"{top['distance_km']:.1f} km from pickup)."
    ]
    if top.get("tie_break_reason"):
        lines.append(f"**Deterministic Tie-Breaker**: {top['tie_break_reason']}")
    if excluded_busy:
        lines.append(f"Busy-lock excluded: **{', '.join(excluded_busy)}**.")
    if excluded_capacity:
        lines.append(f"Vehicle capacity filter excluded: **{', '.join(excluded_capacity)}**.")
    return " ".join(lines)

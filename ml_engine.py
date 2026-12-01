"""ML acceptance classifier (scikit-learn Logistic Regression) and transparent NGO ranking engine."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from db import WEEKDAYS, get_ngo_stats, get_offer_history

FEATURE_COLUMNS = ["ngo_name", "distance_km", "hour_of_day", "weekday", "quantity"]


def train_acceptance_model(
    db_path: str | Path | None = None,
    test_size: float = 0.25,
    random_state: int = 42,
) -> dict[str, Any]:
    """Train a Logistic Regression classifier on historical NGO offer responses."""
    history = get_offer_history(db_path=db_path)
    decided = [
        row
        for row in history
        if row["offer_status"] in ("accepted", "declined", "ignored", "expired", "ngo_cancelled", "no_show")
    ]

    if len(decided) < 12:
        return {
            "trained": False,
            "model": None,
            "train_accuracy": None,
            "test_accuracy": None,
            "train_size": len(decided),
            "test_size": 0,
            "total_offers": len(decided),
            "note": "Insufficient decided offers for train/test split; using smoothed empirical fallback.",
        }

    df = pd.DataFrame(decided)
    X = df[FEATURE_COLUMNS]
    y = df["accepted"].astype(int)

    stratify_target = y if y.nunique() > 1 and y.value_counts().min() >= 2 else None
    X_train, X_test, y_train, y_test = train_test_split(
        X,
        y,
        test_size=test_size,
        random_state=random_state,
        stratify=stratify_target,
    )

    preprocessor = ColumnTransformer(
        transformers=[
            (
                "cat",
                OneHotEncoder(handle_unknown="ignore"),
                ["ngo_name", "weekday"],
            ),
            (
                "num",
                StandardScaler(),
                ["distance_km", "hour_of_day", "quantity"],
            ),
        ]
    )

    pipeline = Pipeline(
        steps=[
            ("prep", preprocessor),
            ("clf", LogisticRegression(max_iter=1000, random_state=random_state)),
        ]
    )
    pipeline.fit(X_train, y_train)

    train_acc = float(accuracy_score(y_train, pipeline.predict(X_train)))
    test_acc = float(accuracy_score(y_test, pipeline.predict(X_test)))

    return {
        "trained": True,
        "model": pipeline,
        "train_accuracy": round(train_acc, 4),
        "test_accuracy": round(test_acc, 4),
        "train_size": int(len(X_train)),
        "test_size": int(len(X_test)),
        "total_offers": int(len(df)),
        "acceptance_base_rate": round(float(y.mean()), 4),
        "note": "Logistic Regression trained on NGO, distance, time of day, weekday, and quantity.",
    }


def predict_acceptance_probability(
    model_bundle: dict[str, Any],
    ngo_name: str,
    distance_km: float,
    hour_of_day: int,
    weekday: str,
    quantity: int,
    fallback_rate: float = 0.5,
) -> float:
    """Predict acceptance probability [0.01, 0.99] for an NGO on a specific listing."""
    model = model_bundle.get("model") if model_bundle else None
    if model is None:
        return float(fallback_rate)

    clamped_hour = max(12, min(23, int(hour_of_day)))
    sample = pd.DataFrame(
        [
            {
                "ngo_name": ngo_name,
                "distance_km": float(distance_km),
                "hour_of_day": clamped_hour,
                "weekday": weekday if weekday in WEEKDAYS else "Monday",
                "quantity": int(quantity),
            }
        ]
    )
    prob = float(model.predict_proba(sample)[0][1])
    return max(0.01, min(0.99, prob))


def rank_ngos_with_ml(
    quantity: int,
    weekday: str | None = None,
    hour_of_day: int | None = None,
    exclude_ngo_ids: set[int] | None = None,
    require_verified: bool = True,
    max_distance_km: float | None = None,
    model_bundle: dict[str, Any] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Rank eligible NGOs by ML predicted acceptance, smoothed waiting penalty, radius, and distance."""
    now = datetime.now()
    resolved_weekday = weekday or now.strftime("%A")
    resolved_hour = int(hour_of_day if hour_of_day is not None else now.hour)
    excluded = exclude_ngo_ids or set()

    bundle = model_bundle or train_acceptance_model(db_path=db_path)
    ngo_stats = get_ngo_stats(db_path=db_path)

    ranked: list[dict[str, Any]] = []
    for ngo in ngo_stats:
        if ngo["ngo_id"] in excluded:
            continue
        if require_verified and not ngo["is_verified"]:
            continue
        if int(ngo["capacity"]) < int(quantity):
            continue
        if max_distance_km is not None and float(ngo["distance_km"]) > float(max_distance_km):
            continue

        ml_prob = predict_acceptance_probability(
            model_bundle=bundle,
            ngo_name=ngo["name"],
            distance_km=ngo["distance_km"],
            hour_of_day=resolved_hour,
            weekday=resolved_weekday,
            quantity=quantity,
            fallback_rate=ngo["smoothed_acceptance_rate"],
        )
        blended_acceptance = 0.70 * ml_prob + 0.30 * float(ngo["smoothed_acceptance_rate"])

        decided = int(ngo["total_decided"])
        smoothed_wait = (float(ngo["avg_reply_minutes"]) * decided + 8.0 * 2.0) / (decided + 2.0)
        waiting_penalty = (smoothed_wait / 15.0) * 0.25
        distance_penalty = (float(ngo["distance_km"]) / 10.0) * 0.15
        vehicle_bonus = 0.05 if ngo["has_vehicle"] else -0.05

        score = blended_acceptance + vehicle_bonus - waiting_penalty - distance_penalty
        vehicle_label = "Own vehicle" if ngo["has_vehicle"] else "Volunteer driver needed"

        explanation = (
            f"{ngo['name']} ({ngo['distance_km']:.1f} km): "
            f"{blended_acceptance * 100:.0f}% predicted acceptance, "
            f"{smoothed_wait:.1f} min typical reply, {vehicle_label.lower()}."
        )

        ranked.append(
            {
                **ngo,
                "ml_acceptance_pct": round(ml_prob * 100.0, 1),
                "predicted_acceptance_pct": round(blended_acceptance * 100.0, 1),
                "smoothed_wait_minutes": round(smoothed_wait, 1),
                "waiting_penalty": round(waiting_penalty, 4),
                "distance_penalty": round(distance_penalty, 4),
                "score": round(score, 4),
                "vehicle_label": vehicle_label,
                "explanation": explanation,
            }
        )

    ranked.sort(key=lambda item: (-item["score"], item["distance_km"], item["ngo_id"]))

    why_summary = _build_plain_english_summary(ranked, max_distance_km=max_distance_km)
    return {
        "ranked_ngos": ranked,
        "why_summary": why_summary,
        "model_metrics": {
            "trained": bundle.get("trained", False),
            "train_accuracy": bundle.get("train_accuracy"),
            "test_accuracy": bundle.get("test_accuracy"),
            "total_offers": bundle.get("total_offers", 0),
        },
    }


def _build_plain_english_summary(
    ranked: list[dict[str, Any]],
    max_distance_km: float | None = None,
) -> str:
    """Create a plain-English summary explaining why NGOs are ordered this way."""
    if not ranked:
        radius_note = f" within {max_distance_km:.0f} km" if max_distance_km is not None else ""
        return f"No verified NGOs currently have enough capacity{radius_note} for this quantity."

    top = ranked[0]
    lines = [
        f"**{top['name']}** is ranked #1 ({top['predicted_acceptance_pct']:.0f}% predicted acceptance, "
        f"~{top['smoothed_wait_minutes']:.1f} min typical reply, {top['distance_km']:.1f} km away)."
    ]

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
            "Rankings weigh predicted acceptance likelihood, smoothed reply speed, vehicle readiness, and distance."
        )
    return " ".join(lines)

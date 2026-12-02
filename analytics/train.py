import json
import os
from datetime import datetime, timezone
from pathlib import Path

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

from features import ACTIVITY_FEATURES, FEATURES, HORIZON, prepare

ANALYTIC_DIR = Path(__file__).resolve().parent
MODEL = Path(os.getenv("STREET_MODEL", str(ANALYTIC_DIR / "model.joblib")))
META = MODEL.with_suffix(".meta.json")
EVAL_PLOT = ANALYTIC_DIR / "forecast_evaluation.png"

MIN_CALENDAR_DAYS = 7
MIN_USABLE_WINDOWS = 144  # 144 x 10-min slots = 24 hours of contiguous non-reset slots across >= 7 days


def calc_metrics(actual, predicted):
    return {
        "MAE": float(mean_absolute_error(actual, predicted)),
        "RMSE": float(mean_squared_error(actual, predicted) ** 0.5),
        "R2": float(r2_score(actual, predicted, force_finite=False)) if actual.nunique() > 1 else None,
    }


def select_best(candidates):
    return min(
        candidates.keys(),
        key=lambda k: (candidates[k]["RMSE"], 0 if k != "random_forest" else 1),
    )


def has_required_span(df: pd.DataFrame) -> bool:
    if df.empty or len(df) < MIN_USABLE_WINDOWS:
        return False
    return (df.index[-1] - df.index[0]) >= pd.Timedelta(days=MIN_CALENDAR_DAYS)


def train():
    raw_df = prepare()

    # --- A. Next-Hour Energy Forecast Model ---
    data = raw_df.dropna(subset=[*FEATURES, "target_wh"])
    energy_ready = has_required_span(data)

    # --- B. Busy / Quiet Object-Detection Activity Model (independent of electrical calibration) ---
    act_df = raw_df.dropna(subset=[*ACTIVITY_FEATURES, "target_detections_next_hr"])
    activity_ready = has_required_span(act_df)

    if not energy_ready and not activity_ready:
        span_days = round((raw_df.index[-1] - raw_df.index[0]).total_seconds() / 86400.0, 2) if len(raw_df) > 1 else 0.0
        raise SystemExit(
            f"Awaiting >= {MIN_CALENDAR_DAYS} calendar days and >= {MIN_USABLE_WINDOWS} usable windows "
            f"(currently {span_days} days, {len(act_df)} activity windows, {len(data)} energy windows)."
        )

    rf = None
    selected_energy_model = None
    energy_candidates = {}
    coverage_pct = 0.0
    test_from_utc = None
    test_to_utc = None
    train_windows = 0
    test_windows = 0
    rf_pred = None
    testing = pd.DataFrame()

    if energy_ready:
        cutoff = data.index[int(len(data) * 0.8)]
        # Non-overlapping split: target at t covers (t, t + 1h], so t + 1h <= cutoff prevents target leakage.
        training = data[data.index + HORIZON <= cutoff]
        testing = data[data.index >= cutoff]
        if len(training) >= 50 and len(testing) >= 20:
            expected_test_bins = max(1, int((testing.index[-1] - testing.index[0]).total_seconds() // 600) + 1)
            coverage_pct = round(100.0 * len(testing) / expected_test_bins, 2)
            train_windows = int(len(training))
            test_windows = int(len(testing))
            test_from_utc = testing.index[0].isoformat()
            test_to_utc = testing.index[-1].isoformat()

            rf = RandomForestRegressor(n_estimators=250, min_samples_leaf=4, random_state=42, n_jobs=-1)
            rf.fit(training[FEATURES], training.target_wh)
            rf_pred = rf.predict(testing[FEATURES])

            energy_candidates = {
                "random_forest": calc_metrics(testing.target_wh, rf_pred),
                "previous_hour": calc_metrics(testing.target_wh, testing.previous_hour_wh),
            }
            if testing["same_hour_baseline_wh"].notna().all():
                energy_candidates["same_hour_history"] = calc_metrics(testing.target_wh, testing.same_hour_baseline_wh)
            selected_energy_model = select_best(energy_candidates)

    act_rf = None
    selected_activity_model = None
    activity_candidates = {}
    q_low, q_high = 1.0, 5.0
    act_train_windows = 0
    act_test_windows = 0
    act_from_utc = None
    act_to_utc = None

    if activity_ready:
        act_cutoff = act_df.index[int(len(act_df) * 0.8)]
        act_train = act_df[act_df.index + HORIZON <= act_cutoff]
        act_test = act_df[act_df.index >= act_cutoff]
        if len(act_train) >= 50 and len(act_test) >= 20:
            act_train_windows = int(len(act_train))
            act_test_windows = int(len(act_test))
            act_from_utc = act_test.index[0].isoformat()
            act_to_utc = act_test.index[-1].isoformat()
            q_low = float(act_train["target_detections_next_hr"].quantile(0.33))
            q_high = float(max(q_low + 1.0, act_train["target_detections_next_hr"].quantile(0.67)))
            act_rf = RandomForestRegressor(n_estimators=200, min_samples_leaf=4, random_state=42, n_jobs=-1)
            act_rf.fit(act_train[ACTIVITY_FEATURES], act_train.target_detections_next_hr)
            act_pred = act_rf.predict(act_test[ACTIVITY_FEATURES])
            activity_candidates = {
                "random_forest": calc_metrics(act_test.target_detections_next_hr, act_pred),
                "previous_hour": calc_metrics(act_test.target_detections_next_hr, act_test.traffic_last_hour),
            }
            if act_test["same_hour_detections_baseline"].notna().all():
                activity_candidates["same_hour_history"] = calc_metrics(
                    act_test.target_detections_next_hr, act_test.same_hour_detections_baseline
                )
            selected_activity_model = select_best(activity_candidates)

    if selected_energy_model is None and selected_activity_model is None:
        raise SystemExit("Awaiting enough non-overlapping chronological training and test windows.")

    result = {
        "trained_at_utc": datetime.now(timezone.utc).isoformat(),
        "min_calendar_days_required": MIN_CALENDAR_DAYS,
        "min_usable_windows_required": MIN_USABLE_WINDOWS,
        "energy_ready": selected_energy_model is not None,
        "train_windows": train_windows,
        "test_windows": test_windows,
        "test_coverage_pct": coverage_pct,
        "test_from_utc": test_from_utc,
        "test_to_utc": test_to_utc,
        "selected_model": selected_energy_model,
        "energy_candidates": energy_candidates,
        "activity_ready": selected_activity_model is not None,
        "activity_train_windows": act_train_windows,
        "activity_test_windows": act_test_windows,
        "activity_test_from_utc": act_from_utc,
        "activity_test_to_utc": act_to_utc,
        "selected_activity_model": selected_activity_model,
        "activity_candidates": activity_candidates,
        "activity_thresholds": {"low_max": q_low, "high_min": q_high},
    }
    print(json.dumps(result, indent=2))

    bundle = {
        "selected_model": selected_energy_model,
        "rf_model": rf,
        "features": FEATURES,
        "selected_activity_model": selected_activity_model,
        "activity_rf_model": act_rf,
        "activity_features": ACTIVITY_FEATURES,
        "activity_thresholds": result["activity_thresholds"],
        "trained_at_utc": result["trained_at_utc"],
        "metrics": result,
    }
    tmp = MODEL.with_suffix(".tmp")
    joblib.dump(bundle, tmp)
    tmp.replace(MODEL)
    META.write_text(json.dumps(result, indent=2), encoding="utf-8")

    if selected_energy_model is not None and not testing.empty and rf_pred is not None:
        fig, ax = plt.subplots(figsize=(10, 4))
        ax.plot(testing.index, testing.target_wh, label="Measured Wh")
        ax.plot(testing.index, rf_pred, label="Random Forest")
        ax.plot(testing.index, testing.previous_hour_wh, label="Previous-Hour Baseline", alpha=0.6)
        ax.set_ylabel("Next-hour energy (Wh)")
        ax.set_title(f"Selected: {selected_energy_model} (Test coverage: {coverage_pct}%)")
        ax.legend()
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(str(EVAL_PLOT), dpi=150)


if __name__ == "__main__":
    try:
        train()
    except FileNotFoundError:
        raise SystemExit("Awaiting telemetry CSV.") from None

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import joblib
import pandas as pd

from blynk_api import Blynk
from collect import BASELINE_POLICY, CSV, LOCAL
from faults import detect_faults
from features import ACTIVITY_FEATURES, FEATURES, prepare
from train import MIN_CALENDAR_DAYS, MIN_USABLE_WINDOWS, MODEL

STATUS_JSON = Path(__file__).resolve().parent / "ai_status.json"


def classify_activity(est_count: float, thresholds: dict) -> str:
    low_max = float(thresholds.get("low_max", 1.0))
    high_min = float(thresholds.get("high_min", 5.0))
    if est_count <= low_max:
        return "Low"
    if est_count >= high_min:
        return "High"
    return "Normal"


def build_recommendation(row, pred_wh, pred_saved_pct, activity_label, est_detections, faults, model_name):
    stamp = datetime.now(LOCAL).strftime("%H:%M")
    if faults:
        return f"[{stamp}] {faults[0]['message']}"[:255]
    if row.night == 0:
        return f"[{stamp}] Daylight; LEDs OFF. Est {pred_wh:.3f} Wh ({activity_label} detections ~{est_detections:.0f}, {model_name})."[:255]
    savings_note = f", ~{pred_saved_pct:.0f}% est saved" if pred_saved_pct is not None else ""
    return f"[{stamp}] Dark: est {pred_wh:.3f} Wh next hr ({activity_label} activity ~{est_detections:.0f}{savings_note})."[:255]


def write_status(payload: dict):
    STATUS_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def summarize_collection_progress():
    if not CSV.exists() or CSV.stat().st_size == 0:
        return {
            "total_rows": 0,
            "last_collection_utc": None,
            "calendar_span_days": 0.0,
            "usable_activity_windows": 0,
            "usable_energy_windows": 0,
            "recent_observations": [],
        }, None

    raw_df = pd.read_csv(CSV)
    if raw_df.empty:
        return {
            "total_rows": 0,
            "last_collection_utc": None,
            "calendar_span_days": 0.0,
            "usable_activity_windows": 0,
            "usable_energy_windows": 0,
            "recent_observations": [],
        }, None

    data = prepare()
    span_days = round((data.index[-1] - data.index[0]).total_seconds() / 86400.0, 2) if len(data) > 1 else 0.0
    act_windows = int(data.dropna(subset=[*ACTIVITY_FEATURES, "target_detections_next_hr"]).shape[0])
    eng_windows = int(data.dropna(subset=[*FEATURES, "target_wh"]).shape[0])

    tail = raw_df.tail(24)
    recent_obs = []
    for _, r in tail.iterrows():
        recent_obs.append({
            "timestamp": r.get("timestamp"),
            "distance_cm": None if pd.isna(r.get("distance_cm")) else float(r.get("distance_cm")),
            "night": None if pd.isna(r.get("night")) else int(r.get("night")),
            "vehicle_count": None if pd.isna(r.get("vehicle_count")) else int(r.get("vehicle_count")),
            "vehicle_delta": None if pd.isna(r.get("vehicle_delta")) else int(r.get("vehicle_delta")),
            "led1_pct": None if pd.isna(r.get("led1_pct")) else int(r.get("led1_pct")),
        })

    return {
        "total_rows": int(len(raw_df)),
        "last_collection_utc": str(raw_df["timestamp"].iloc[-1]),
        "calendar_span_days": span_days,
        "min_calendar_days": MIN_CALENDAR_DAYS,
        "min_usable_windows": MIN_USABLE_WINDOWS,
        "usable_activity_windows": act_windows,
        "usable_energy_windows": eng_windows,
        "recent_observations": recent_obs,
    }, (raw_df, data)


def predict(client):
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(LOCAL)

    progress, dfs = summarize_collection_progress()
    raw_faults = detect_faults(dfs[0]) if dfs is not None else []
    meter_cal = os.getenv("STREET_METER_CALIBRATED") == "1"

    base_status = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_local": now_local.isoformat(),
        "progress": progress,
        "faults": raw_faults,
        "v15": None,
    }

    if progress["total_rows"] == 0:
        msg = f"[{now_local.strftime('%H:%M')}] Collector hasn't saved a sample yet. Forecast unavailable."
        client.publish(msg)
        write_status({**base_status, "freshness": "no_data", "v14": msg})
        print(msg)
        return

    data = dfs[1]
    age = pd.Timestamp.now(tz="UTC") - data.index[-1]
    if age > pd.Timedelta(minutes=20):
        msg = f"[{now_local.strftime('%H:%M')}] Telemetry stale ({int(age.total_seconds() // 60)}m old). Forecast expired."
        client.publish(msg)
        write_status({**base_status, "freshness": "stale", "age_minutes": int(age.total_seconds() // 60), "v14": msg})
        print(msg)
        return

    if not MODEL.exists():
        cal_note = "" if meter_cal else " Meter calibration pending."
        msg = (
            f"[{now_local.strftime('%H:%M')}] Collecting data: {progress['total_rows']} rows, "
            f"{progress['calendar_span_days']}/{MIN_CALENDAR_DAYS}d, "
            f"{progress['usable_activity_windows']}/{MIN_USABLE_WINDOWS} act win.{cal_note}"
        )[:255]
        client.publish(msg)
        write_status({**base_status, "freshness": "uncalibrated" if not meter_cal else "insufficient_history", "v14": msg})
        print(msg)
        return

    bundle = joblib.load(MODEL)
    row = data.iloc[-1]

    # Activity forecast (can run independently of electrical calibration)
    act_selected = bundle.get("selected_activity_model")
    act_rf = bundle.get("activity_rf_model")
    est_detections = None
    activity_label = None
    if act_selected and not data.iloc[-1][ACTIVITY_FEATURES].isna().any():
        if act_selected == "random_forest" and act_rf is not None:
            est_detections = float(act_rf.predict(data[ACTIVITY_FEATURES].tail(1))[0])
        elif act_selected == "same_hour_history" and pd.notna(row.get("same_hour_detections_baseline")):
            est_detections = float(row.same_hour_detections_baseline)
        else:
            est_detections = float(row.traffic_last_hour)
        est_detections = max(0.0, est_detections)
        activity_label = classify_activity(est_detections, bundle.get("activity_thresholds", {}))

    if not meter_cal or not bundle.get("selected_model") or data.iloc[-1][FEATURES].isna().any():
        act_note = f" Activity est: {activity_label} (~{est_detections:.0f} det/hr)." if activity_label else ""
        msg = f"[{now_local.strftime('%H:%M')}] Energy forecast awaiting calibration/7d history.{act_note}"[:255]
        client.publish(msg)
        write_status({
            **base_status,
            "freshness": "uncalibrated" if not meter_cal else "insufficient_history",
            "activity_model": act_selected,
            "est_detections_next_hr": round(est_detections, 1) if est_detections is not None else None,
            "activity_level": activity_label,
            "v14": msg,
        })
        print(msg)
        return

    # Full Energy + Activity + Savings prediction
    selected = bundle["selected_model"]
    if selected == "previous_hour":
        pred_wh = float(row.previous_hour_wh)
    elif selected == "same_hour_history" and pd.notna(row.get("same_hour_baseline_wh")):
        pred_wh = float(row.same_hour_baseline_wh)
    else:
        pred_wh = float(bundle["rf_model"].predict(data[FEATURES].tail(1))[0])
        selected = "random_forest"
    pred_wh = max(0.0, pred_wh)

    full_w_env = os.getenv("STREET_FULL_WATTS")
    pred_baseline_wh = None
    pred_saved_wh = None
    pred_saved_pct = None
    if full_w_env:
        full_w = float(full_w_env)
        eligible = (BASELINE_POLICY == "24x7") or (row.night == 1)
        pred_baseline_wh = full_w * 1.0 if eligible else 0.0
        if pred_baseline_wh > 0:
            pred_saved_wh = pred_baseline_wh - pred_wh
            pred_saved_pct = 100.0 * pred_saved_wh / pred_baseline_wh

    msg = build_recommendation(row, pred_wh, pred_saved_pct, activity_label or "Normal", est_detections or 0.0, raw_faults, selected)
    extra_pins = {}
    if os.getenv("STREET_EXTENDED_BLYNK") == "1":
        extra_pins["v19"] = f"{activity_label} (~{est_detections:.0f} det/hr)"
        extra_pins["v20"] = raw_faults[0]["message"][:255] if raw_faults else f"Fresh ({now_local.strftime('%H:%M')})"

    client.publish(msg, pred_wh, **extra_pins)
    write_status({
        **base_status,
        "freshness": "fresh",
        "energy_model": selected,
        "pred_energy_next_hr_wh": round(pred_wh, 4),
        "activity_model": act_selected,
        "est_detections_next_hr": round(est_detections, 1) if est_detections is not None else None,
        "activity_level": activity_label,
        "pred_baseline_next_hr_wh": round(pred_baseline_wh, 4) if pred_baseline_wh is not None else None,
        "pred_saved_next_hr_wh": round(pred_saved_wh, 4) if pred_saved_wh is not None else None,
        "pred_saved_next_hr_pct": round(pred_saved_pct, 2) if pred_saved_pct is not None else None,
        "v14": msg,
        "v15": round(pred_wh, 4),
    })
    print(f"Published V14/V15 at {now_utc.isoformat()}: V15={pred_wh:.4f} | Activity={activity_label} | V14={msg}")


if __name__ == "__main__":
    predict(Blynk())

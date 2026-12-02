"""Reproducible energy comparison, AI status, and external benchmark summary."""
import json
from pathlib import Path

import pandas as pd
from collect import BASELINE_POLICY, CSV
from faults import detect_faults

ANALYTIC_DIR = Path(__file__).resolve().parent
BENCHMARK_JSON = ANALYTIC_DIR / "datasets" / "clean" / "benchmark_summary.json"
AI_STATUS_JSON = ANALYTIC_DIR / "ai_status.json"


def summarize_prototype():
    if not CSV.exists() or CSV.stat().st_size == 0:
        return {
            "status": "Awaiting calibrated measurement (no telemetry.csv rows recorded yet)",
            "baseline_policy": BASELINE_POLICY,
            "time_window": None,
            "coverage_pct": 0.0,
            "actual_wh": None,
            "baseline_wh": None,
            "saved_wh": None,
            "saved_pct": None,
            "faults": [],
        }

    df = pd.read_csv(CSV)
    df["timestamp"] = pd.to_datetime(df["timestamp"], format="mixed", utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp")
    faults = detect_faults(df)
    cal = df[(df["meter_calibrated"] == 1) & df["energy_wh"].notna()]
    if cal.empty:
        return {
            "status": f"Awaiting calibrated measurement ({len(df)} uncalibrated rows recorded)",
            "baseline_policy": BASELINE_POLICY,
            "time_window": f"{df['timestamp'].iloc[0].isoformat()} -> {df['timestamp'].iloc[-1].isoformat()}",
            "coverage_pct": 0.0,
            "actual_wh": None,
            "baseline_wh": None,
            "saved_wh": None,
            "saved_pct": None,
            "faults": faults,
        }

    # Sum per-session final Wh (no double counting across restarts).
    sessions = cal.groupby("session_id").last()
    actual_wh = float(sessions["energy_wh"].sum())
    baseline_wh = float(sessions["baseline_wh"].dropna().sum()) if sessions["baseline_wh"].notna().any() else None
    saved_wh = (baseline_wh - actual_wh) if baseline_wh is not None else None
    saved_pct = (100.0 * saved_wh / baseline_wh) if (baseline_wh and baseline_wh > 0) else None

    span_bins = max(1, int((cal["timestamp"].iloc[-1] - cal["timestamp"].iloc[0]).total_seconds() // 600) + 1)
    coverage_pct = round(100.0 * len(cal) / span_bins, 2)

    return {
        "status": "Measured",
        "baseline_policy": BASELINE_POLICY,
        "time_window": f"{cal['timestamp'].iloc[0].isoformat()} -> {cal['timestamp'].iloc[-1].isoformat()}",
        "coverage_pct": coverage_pct,
        "sessions": int(len(sessions)),
        "actual_wh": round(actual_wh, 5),
        "baseline_wh": round(baseline_wh, 5) if baseline_wh is not None else "Awaiting baseline calibration",
        "saved_wh": round(saved_wh, 5) if saved_wh is not None else "Awaiting baseline calibration",
        "saved_pct": round(saved_pct, 2) if saved_pct is not None else "Awaiting baseline calibration",
        "faults": faults,
    }


def load_benchmarks():
    if BENCHMARK_JSON.exists():
        return json.loads(BENCHMARK_JSON.read_text(encoding="utf-8"))
    return {"note": "Run python fetch_benchmarks.py to download and normalize external datasets."}


def load_ai_status():
    if AI_STATUS_JSON.exists():
        return json.loads(AI_STATUS_JSON.read_text(encoding="utf-8"))
    return {"status": "Run python predict.py (with BLYNK_TOKEN set) to generate ai_status.json."}


if __name__ == "__main__":
    print("=== PROTOTYPE ENERGY COMPARISON ===")
    print(json.dumps(summarize_prototype(), indent=2))
    print("\n=== AI PIPELINE STATUS ===")
    print(json.dumps(load_ai_status(), indent=2))
    print("\n=== EXTERNAL MUNICIPAL BENCHMARKS (SEPARATE FROM PROTOTYPE) ===")
    print(json.dumps(load_benchmarks(), indent=2))

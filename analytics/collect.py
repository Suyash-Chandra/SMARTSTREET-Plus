import csv
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from blynk_api import Blynk

ANALYTIC_DIR = Path(__file__).resolve().parent
CALIBRATION_H = ANALYTIC_DIR.parent / "firmware" / "SmartStreet" / "calibration.h"
CSV = Path(os.getenv("STREET_DATA", str(ANALYTIC_DIR / "telemetry.csv")))
LOCAL = ZoneInfo(os.getenv("STREET_TZ", "Asia/Kolkata"))
BASELINE_POLICY = os.getenv("STREET_BASELINE_POLICY", "night_only")  # night_only or 24x7
SAMPLE_CADENCE_S = int(os.getenv("STREET_SAMPLE_SECONDS", "600"))

FIELDS = [
    "timestamp", "local_timestamp", "hour", "day_of_week",
    "online", "meter_calibrated", "baseline_calibrated", "echo_valid",
    "duplicate_snapshot", "session_restart", "session_id", "detect_cm_threshold",
    "distance_cm", "bare_ldr", "ldr_module",
    "current_a", "voltage_v", "power_w", "energy_wh", "baseline_wh", "saved_wh", "energy_saved_pct",
    "vehicle_count", "vehicle_delta", "night",
    "led1_pct", "led2_pct", "led3_pct", "led4_pct",
    "vehicle_detected", "baseline_policy",
]


def active_detect_cm():
    env_val = os.getenv("STREET_DETECT_CM")
    if env_val:
        return float(env_val)
    if CALIBRATION_H.exists():
        m = re.search(r"constexpr\s+float\s+detectCm\s*=\s*([0-9.]+)", CALIBRATION_H.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return float(m.group(1))
    return 25.0

# Format: (min_val, max_val) per V0..V13. Note v7 allows negative savings when actual > baseline.
BOUNDS = [
    (0.0, 400.0),      # v0 distance_cm
    (0.0, 4095.0),     # v1 bare_ldr
    (0.0, 1.0),        # v2 ldr_module
    (0.0, 20.0),       # v3 current_a
    (0.0, 60.0),       # v4 voltage_v
    (0.0, 1200.0),     # v5 power_w
    (0.0, 100000.0),   # v6 energy_wh
    (-1000.0, 100.0),  # v7 energy_saved_pct (negative preserved)
    (0.0, 1e7),        # v8 vehicle_count
    (0.0, 1.0),        # v9 night
    (0.0, 100.0),      # v10 led1_pct
    (0.0, 100.0),      # v11 led2_pct
    (0.0, 100.0),      # v12 led3_pct
    (0.0, 100.0),      # v13 led4_pct
]


def number(value, bounds):
    low, high = bounds
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and low <= parsed <= high else None


def read_last_row(path: Path):
    if not path.exists() or path.stat().st_size == 0:
        return None
    with path.open("r", newline="") as handle:
        rows = list(csv.DictReader(handle))
        return rows[-1] if rows else None


def parse_float(val):
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def collect(client):
    is_online = client.online()
    if not is_online:
        print("Device offline. No row recorded.")
        return

    values = client.read()
    if not all(f"v{i}" in values for i in (2, 8, 9, 10, 11, 12, 13)):
        print("Waiting for the first complete device snapshot.")
        return

    data = [number(values.get(f"v{i}"), b) for i, b in enumerate(BOUNDS)]
    if os.getenv("STREET_BARE_LDR_CONNECTED", "0") != "1":
        data[1] = None
    distance = data[0]
    echo_valid = 1 if (distance is not None and distance > 0.0) else 0
    if not echo_valid:
        data[0] = None

    meter_cal = 1 if os.getenv("STREET_METER_CALIBRATED") == "1" else 0
    base_cal = 1 if os.getenv("STREET_BASELINE_CALIBRATED") == "1" else 0

    if not meter_cal:
        data[3:8] = [None] * 5
    elif not base_cal:
        data[7] = None

    actual_wh = data[6]
    saved_pct = data[7]
    baseline_wh = None
    saved_wh = None
    if actual_wh is not None and saved_pct is not None and saved_pct < 100.0:
        denom = 1.0 - (saved_pct / 100.0)
        if denom > 0:
            baseline_wh = actual_wh / denom
            saved_wh = baseline_wh - actual_wh

    now = datetime.now(timezone.utc)
    local = now.astimezone(LOCAL)
    detect_cm = active_detect_cm()
    detected = None if not echo_valid else int(distance < detect_cm)

    prev = read_last_row(CSV)
    session_id = 1
    session_restart = 0
    duplicate_snapshot = 0
    vehicle_delta = None
    cur_vehicles = data[8]

    if prev:
        prev_sid = int(parse_float(prev.get("session_id")) or 1)
        prev_wh = parse_float(prev.get("energy_wh"))
        prev_veh = parse_float(prev.get("vehicle_count"))
        if (prev_wh is not None and actual_wh is not None and actual_wh + 1e-6 < prev_wh) or (
            prev_veh is not None and cur_vehicles is not None and cur_vehicles < prev_veh
        ):
            session_restart = 1
            session_id = prev_sid + 1
        else:
            session_id = prev_sid
            if prev_veh is not None and cur_vehicles is not None:
                vehicle_delta = cur_vehicles - prev_veh

        try:
            prev_ts = datetime.fromisoformat(prev["timestamp"])
            if (now - prev_ts).total_seconds() < max(10, SAMPLE_CADENCE_S // 10):
                duplicate_snapshot = 1
        except (KeyError, ValueError):
            pass

    row = [
        now.isoformat(),
        local.isoformat(),
        local.hour,
        local.weekday(),
        1,
        meter_cal,
        base_cal,
        echo_valid,
        duplicate_snapshot,
        session_restart,
        session_id,
        detect_cm,
        *data[:7],      # distance_cm .. energy_wh
        round(baseline_wh, 6) if baseline_wh is not None else None,
        round(saved_wh, 6) if saved_wh is not None else None,
        data[7],        # energy_saved_pct
        data[8],        # vehicle_count
        vehicle_delta,
        *data[9:],      # night, led1..led4
        detected,
        BASELINE_POLICY,
    ]

    create_header = not CSV.exists() or CSV.stat().st_size == 0
    CSV.parent.mkdir(parents=True, exist_ok=True)
    with CSV.open("a", newline="") as output:
        writer = csv.writer(output)
        if create_header:
            writer.writerow(FIELDS)
        writer.writerow(row)
    print(f"Logged row ts={now.isoformat()} session={session_id} restart={session_restart} meter_cal={meter_cal}")


if __name__ == "__main__":
    collect(Blynk())

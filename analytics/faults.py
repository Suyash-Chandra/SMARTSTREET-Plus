"""Feature C: Data-driven lighting and sensor fault detection."""
import os
import pandas as pd


def learn_power_bounds(df: pd.DataFrame):
    """Learn normal ON/OFF wattage bounds from calibrated observations."""
    cal = df[(df.get("meter_calibrated", 1) == 1) & df["power_w"].notna()]
    on_rows = cal[cal["led1_pct"] >= 90]["power_w"]
    off_rows = cal[cal["led1_pct"] == 0]["power_w"]

    env_full_w = os.getenv("STREET_FULL_WATTS")
    expected_on = float(env_full_w) if env_full_w else (float(on_rows.median()) if len(on_rows) >= 3 else None)
    expected_off_max = float(off_rows.quantile(0.95)) if len(off_rows) >= 3 else 0.15
    return expected_on, max(0.15, expected_off_max)


def detect_faults(df: pd.DataFrame, min_samples: int = 3):
    """Return list of cautious 'Possible ...' fault findings from recent telemetry."""
    if df.empty or len(df) < min_samples:
        return []

    findings = []
    recent = df.tail(min_samples)

    # 1. Electrical mismatch checks (only when meter is calibrated)
    if (recent.get("meter_calibrated", 0) == 1).all() and recent["power_w"].notna().all():
        expected_on, expected_off_max = learn_power_bounds(df)

        # Commanded 100% ON across >= 3 consecutive samples, yet measured power is abnormally low
        if (recent["led1_pct"] >= 90).all():
            low_threshold = (0.30 * expected_on) if (expected_on and expected_on > 0) else 0.01
            if (recent["power_w"] <= low_threshold).all() and (recent["voltage_v"].fillna(0) > 0).all():
                findings.append({
                    "code": "possible_led_open_circuit",
                    "severity": "warning",
                    "message": "Possible LED/circuit fault: LEDs commanded ON for 3+ samples with near-zero power. Run 't' pin test and check LED wiring/ground.",
                })

        # Commanded 0% OFF across >= 3 consecutive samples, yet measured power stays high
        if (recent["led1_pct"] == 0).all():
            high_threshold = max(0.25, expected_off_max * 2.0)
            if expected_on and expected_on > 0:
                high_threshold = max(high_threshold, 0.30 * expected_on)
            if (recent["power_w"] >= high_threshold).all():
                findings.append({
                    "code": "possible_parasitic_or_stuck_load",
                    "severity": "warning",
                    "message": "Possible stuck-ON load: LEDs commanded OFF for 3+ samples while load power remains elevated. Check GPIO wiring and polarity.",
                })

    # 2. Sensor health checks (across longer window to avoid false alarms in static rooms)
    if len(df) >= 6:
        tail6 = df.tail(6)
        if "echo_valid" in tail6.columns and (tail6["echo_valid"] == 0).all() and (tail6["night"] == 1).any():
            findings.append({
                "code": "possible_ultrasonic_no_echo",
                "severity": "info",
                "message": "Possible ultrasonic no-echo state (6+ samples cm=0.0). Normal if clear >4m; if blocked at ~10cm, check 5V VCC and GPIO25 divider.",
            })

    if len(df) >= 18:
        tail18 = df.tail(18)
        if "ldr_module" in tail18.columns and tail18["ldr_module"].nunique(dropna=True) == 1:
            findings.append({
                "code": "possible_stuck_ldr",
                "severity": "info",
                "message": "Possible stuck digital LDR (DO unchanged across 18 samples / ~3h). Normal overnight or steady light; verify DO toggles when covered/lit.",
            })

    return findings

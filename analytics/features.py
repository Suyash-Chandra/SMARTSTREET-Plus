import numpy as np
import pandas as pd

from collect import CSV, LOCAL

STEP = pd.Timedelta(minutes=10)
HORIZON = pd.Timedelta(hours=1)
STEPS_PER_HOUR = 6
FEATURES = [
    "power_w",
    "ldr_module",
    "night",
    "led1_pct",
    "traffic_last_hour",
    "previous_hour_wh",
    "hour_sin",
    "hour_cos",
    "day_of_week",
]
ACTIVITY_FEATURES = [
    "ldr_module",
    "night",
    "traffic_last_hour",
    "hour_sin",
    "hour_cos",
    "day_of_week",
]


def prepare(path=CSV):
    raw = pd.read_csv(path)
    raw["timestamp"] = pd.to_datetime(raw["timestamp"], format="mixed", utc=True, errors="coerce")
    raw = raw.dropna(subset=["timestamp"]).sort_values("timestamp")
    raw = raw.drop_duplicates(subset=["timestamp"], keep="last").set_index("timestamp")

    numeric = raw.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    # Keep last observation per 10-minute bin; missing intervals stay NaN (never interpolated).
    data = numeric.resample(STEP, label="right", closed="right").last()

    same_session = data.session_id.diff() == 0 if "session_id" in data.columns else pd.Series(True, index=data.index)
    count_delta = data.vehicle_count.diff()
    valid_count_step = count_delta.where(same_session & (count_delta >= 0))

    # Require all 6 contiguous 10-min intervals with no reset or gap.
    data["traffic_last_hour"] = valid_count_step.rolling(STEPS_PER_HOUR, min_periods=STEPS_PER_HOUR).sum()
    data["target_detections_next_hr"] = (
        valid_count_step.rolling(STEPS_PER_HOUR, min_periods=STEPS_PER_HOUR).sum().shift(-STEPS_PER_HOUR)
    )

    energy_step = data.energy_wh.diff()
    valid_energy_step = energy_step.where(
        same_session & energy_step.between(0, 125 / STEPS_PER_HOUR * 1.2) & (count_delta >= 0)
    )
    data["previous_hour_wh"] = valid_energy_step.rolling(STEPS_PER_HOUR, min_periods=STEPS_PER_HOUR).sum()
    data["target_wh"] = valid_energy_step.rolling(STEPS_PER_HOUR, min_periods=STEPS_PER_HOUR).sum().shift(-STEPS_PER_HOUR)

    local = data.index.tz_convert(LOCAL)
    hour_frac = local.hour + local.minute / 60.0
    data["local_hour"] = local.hour
    data["is_weekend"] = (local.dayofweek >= 5).astype(int)
    data["hour_sin"] = np.sin(2 * np.pi * hour_frac / 24.0)
    data["hour_cos"] = np.cos(2 * np.pi * hour_frac / 24.0)
    data["day_of_week"] = local.dayofweek

    # Causal same-hour comparable-day baselines (shifted >= 24h to prevent leakage).
    past_wh = data["target_wh"].shift(STEPS_PER_HOUR * 24)
    data["same_hour_baseline_wh"] = (
        past_wh.groupby([data["local_hour"], data["is_weekend"]]).transform(lambda s: s.expanding().mean())
    )
    past_det = data["target_detections_next_hr"].shift(STEPS_PER_HOUR * 24)
    data["same_hour_detections_baseline"] = (
        past_det.groupby([data["local_hour"], data["is_weekend"]]).transform(lambda s: s.expanding().mean())
    )
    return data

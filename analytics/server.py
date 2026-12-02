"""SMARTSTREET+ backend: 1 Hz Blynk poller, 3-mode control (Auto/Off/Manual), strict validity states, replay, and UI server."""
import json
import math
import os
import re
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from blynk_api import Blynk
from collect import CSV as TELEMETRY_CSV
from predict import summarize_collection_progress
from report import load_ai_status, load_benchmarks, summarize_prototype

HOST = os.getenv("STREET_SERVER_HOST", "127.0.0.1")
PORT = int(os.getenv("STREET_SERVER_PORT", "8000"))

ANALYTIC_DIR = Path(__file__).resolve().parent
STATIC_DIR = ANALYTIC_DIR / "static"
RECORDINGS_DIR = ANALYTIC_DIR / "recordings"
LOGS_DIR = ANALYTIC_DIR / "logs"
CALIBRATION_PATH = ANALYTIC_DIR.parent / "firmware" / "SmartStreet" / "calibration.h"
MODEL_META_PATH = ANALYTIC_DIR / "model.meta.json"

POLL_HEALTHY_S = 1.0
POLL_ERROR_BACKOFF_S = 15.0
POLL_RATE_LIMIT_S = 60.0
STALE_AFTER_S = 10.0
COMMAND_ACK_TIMEOUT_S = 12.0


def parse_calibration_header():
    """Read firmware/SmartStreet/calibration.h accurately without exposing secrets."""
    info = {
        "build_id": "unknown",
        "blynk_host": "blr1.blynk.cloud",
        "detect_cm": 25.0,
        "manual_timeout_s": 120,
        "dark_adc": -1,
        "bright_adc": -1,
        "default_digital_ldr": True,
        "bare_ldr_connected": False,
        "module_night_level": "HIGH",
        "baseline_policy": "night_only",
        "publish_extended_streams": False,
        "meter_boundary_matched": False,
        "meter_verified": False,
        "current_calibrated": False,
        "voltage_calibrated": False,
        "baseline_calibrated": False,
        "meter_calibrated": False,
        "electrical_status": "uncalibrated",
        "constants": {},
    }
    if not CALIBRATION_PATH.exists():
        return info

    text = CALIBRATION_PATH.read_text(encoding="utf-8", errors="ignore")

    def str_val(name, default):
        m = re.search(rf'constexpr\s+char\s+{name}\[\]\s*=\s*"([^"]+)"', text)
        return m.group(1) if m else default

    def bool_val(name, default):
        m = re.search(rf'constexpr\s+bool\s+{name}\s*=\s*(true|false|HIGH|LOW)', text)
        if not m:
            return default
        return m.group(1) in ("true", "HIGH")

    def int_val(name, default):
        m = re.search(rf'constexpr\s+(?:unsigned\s+long|unsigned|int)\s+{name}\s*=\s*(-?\d+)', text)
        return int(m.group(1)) if m else default

    def float_or_nan(name):
        m = re.search(rf'constexpr\s+float\s+{name}\s*=\s*([^;]+);', text, flags=re.MULTILINE)
        if not m:
            return None
        raw = m.group(1).strip()
        if "NAN" in raw.upper():
            return None
        # Resolve simple arithmetic expressions using previously defined constants
        expr = raw.replace("f", "").replace("F", "")
        for k, v in resolved.items():
            if v is not None:
                expr = re.sub(rf'\b{k}\b', str(v), expr)
        if not re.fullmatch(r'[0-9.+\-*/()\s]+', expr):
            return None
        try:
            v = float(eval(expr, {"__builtins__": {}}, {}))
            return round(v, 6) if math.isfinite(v) else None
        except Exception:
            return None

    resolved = {}
    for cname in ("currentZeroMv", "currentSensitivityMvPerAmp", "currentDividerRatio",
                  "currentAmpsPerMv", "voltageVoltsPerMv", "voltageOffset", "fullBrightnessWatts"):
        resolved[cname] = float_or_nan(cname)

    info["build_id"] = str_val("buildId", info["build_id"])
    info["blynk_host"] = str_val("blynkHost", info["blynk_host"])
    info["default_digital_ldr"] = bool_val("defaultUseDigitalLdr", True)
    info["bare_ldr_connected"] = bool_val("bareLdrConnected", False)
    info["dark_adc"] = int_val("darkAdc", -1)
    info["bright_adc"] = int_val("brightAdc", -1)
    info["module_night_level"] = "HIGH" if bool_val("moduleNightLevel", True) else "LOW"
    info["baseline_policy"] = "night_only" if bool_val("baselineNightOnly", True) else "24x7"
    info["publish_extended_streams"] = bool_val("publishExtendedStreams", False)
    info["meter_boundary_matched"] = bool_val("meterBoundaryMatched", False)
    info["meter_verified"] = bool_val("meterVerified", False)
    info["manual_timeout_s"] = max(10, int_val("manualTimeoutMs", 120000) // 1000)

    detect_m = re.search(r'constexpr\s+float\s+detectCm\s*=\s*([0-9.]+)', text)
    if detect_m:
        info["detect_cm"] = float(detect_m.group(1))

    consts = {k: resolved[k] for k in ("currentZeroMv", "currentAmpsPerMv", "voltageVoltsPerMv", "voltageOffset", "fullBrightnessWatts")}
    info["constants"] = consts
    has_i = consts["currentZeroMv"] is not None and consts["currentAmpsPerMv"] is not None
    has_v = consts["voltageVoltsPerMv"] is not None and consts["voltageOffset"] is not None
    has_base = consts["fullBrightnessWatts"] is not None

    env_cal = os.getenv("STREET_METER_CALIBRATED") == "1"
    verified = (info["meter_verified"] and info["meter_boundary_matched"] and has_i and has_v) or env_cal

    info["current_calibrated"] = has_i and verified
    info["voltage_calibrated"] = has_v and verified
    info["baseline_calibrated"] = has_base and verified
    info["meter_calibrated"] = verified
    if verified:
        info["electrical_status"] = "verified"
    elif has_i or has_v:
        info["electrical_status"] = "nominal_unvalidated"
    else:
        info["electrical_status"] = "uncalibrated"
    return info


def to_float(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def to_int(v):
    f = to_float(v)
    return int(round(f)) if f is not None else None


class BlynkPoller:
    """Single server-side 1s poller + command ack tracker."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._history = deque(maxlen=360)
        self._events = deque(maxlen=80)
        self._prev_state = {}
        self._recording_file = None
        self._recording_name = None
        self._recording_started_utc = None
        self._recording_count = 0

        self.ok_count = 0
        self.fail_count = 0
        self.last_http_status = None
        self.poll_state = "initializing"
        self.backoff_s = POLL_HEALTHY_S
        self.last_poll_utc = None
        self.last_ok_utc = None
        self.last_hardware_utc = None
        self.last_value_change_utc = None
        self.last_error = None
        self.online = False
        self.raw_pins = {}
        self.v17_supported = None  # None = unchecked, True = exists, False = HTTP 400
        self.v17_checked_utc = None
        self.cmd_state = {
            "status": "idle",        # idle | pending | confirmed | timeout | offline | blocked
            "requested_mode": None,  # auto | off | manual
            "requested_mask": None,
            "requested_at_utc": None,
            "manual_expires_utc": None,
            "message": "Following device state",
        }
        self._client = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="BlynkPoller", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _get_client(self):
        if self._client is None:
            self._client = Blynk()
        return self._client

    def _push_event(self, ts_iso, kind, title, detail=""):
        self._events.appendleft({
            "timestamp_utc": ts_iso,
            "kind": kind,
            "title": title,
            "detail": detail,
        })

    def probe_v17(self):
        try:
            client = self._get_client()
            client.request("get", v17="")
            with self._lock:
                self.v17_supported = True
                self.v17_checked_utc = datetime.now(timezone.utc).isoformat()
            return True
        except Exception:
            with self._lock:
                self.v17_supported = False
                self.v17_checked_utc = datetime.now(timezone.utc).isoformat()
            return False

    def poll_once(self):
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        next_sleep = POLL_HEALTHY_S

        try:
            client = self._get_client()
            is_online = client.online()
            pins = client.read()

            if self.v17_supported is None:
                self.probe_v17()

            with self._lock:
                self.ok_count += 1
                self.last_http_status = 200
                self.last_poll_utc = now_iso
                self.last_ok_utc = now_iso
                self.last_error = None
                self.poll_state = "healthy"
                self.backoff_s = POLL_HEALTHY_S

                was_online = self._prev_state.get("online")
                if was_online is not None and was_online != is_online:
                    self._push_event(
                        now_iso,
                        "connectivity",
                        "ESP32 connected" if is_online else "ESP32 disconnected",
                        "Live Blynk telemetry active" if is_online else "Local Auto rule continues offline",
                    )
                elif was_online is None and is_online:
                    self._push_event(now_iso, "connectivity", "ESP32 online", "Connected to blr1.blynk.cloud")
                self._prev_state["online"] = is_online

                self.online = is_online
                changed = any(self.raw_pins.get(k) != pins.get(k) for k in ("v0", "v2", "v8", "v9", "v10", "v11", "v12", "v13", "v16"))
                self.raw_pins = pins

                if is_online:
                    self.last_hardware_utc = now_iso
                    if changed or self.last_value_change_utc is None:
                        self.last_value_change_utc = now_iso

                    night_now = to_int(pins.get("v9"))
                    leds_now = tuple(to_int(pins.get(f"v{p}")) for p in range(10, 14))
                    det_now = to_int(pins.get("v8"))
                    auto_now = to_int(pins.get("v16"))
                    dist_now = to_float(pins.get("v0"))

                    if self._prev_state.get("night") is not None and night_now != self._prev_state["night"]:
                        self._push_event(now_iso, "ldr", "Darkness detected" if night_now == 1 else "Daylight detected", f"Digital LDR DO={pins.get('v2')}")
                    if self._prev_state.get("leds") is not None and leds_now != self._prev_state["leds"]:
                        on_count = sum(1 for x in leds_now if x == 100)
                        self._push_event(now_iso, "led", f"Lamps updated ({on_count}/4 ON)", f"Distance={dist_now} cm")
                    if self._prev_state.get("det") is not None and det_now is not None and det_now > self._prev_state["det"]:
                        self._push_event(now_iso, "detection", f"Object detection #{det_now}", f"Measured range: {dist_now} cm")
                    if self._prev_state.get("auto") is not None and auto_now != self._prev_state["auto"]:
                        self._push_event(now_iso, "mode", f"Blynk V16 {'Auto (1)' if auto_now == 1 else 'Off (0)'}", "Confirmed by device")

                    self._prev_state.update({"night": night_now, "leds": leds_now, "det": det_now, "auto": auto_now})

                    sample = {"timestamp_utc": now_iso, "online": True, "pins": dict(pins)}
                    self._history.append(sample)
                    if self._recording_file is not None:
                        self._recording_file.write(json.dumps(sample) + "\n")
                        self._recording_file.flush()
                        self._recording_count += 1

                    # Command acknowledgement check
                    if self.cmd_state["status"] == "pending":
                        req_mode = self.cmd_state["requested_mode"]
                        req_mask = self.cmd_state["requested_mask"]
                        req_age = compute_age_s(self.cmd_state["requested_at_utc"]) or 0.0
                        if req_mode == "auto" and auto_now == 1:
                            self.cmd_state["status"] = "confirmed"
                            self.cmd_state["message"] = "Confirmed by device (Auto ON)"
                        elif req_mode == "off" and auto_now == 0 and all(x == 0 for x in leds_now):
                            self.cmd_state["status"] = "confirmed"
                            self.cmd_state["message"] = "Confirmed by device (All LEDs OFF)"
                        elif req_mode == "manual":
                            expected = tuple(100 if (req_mask & (1 << i)) else 0 for i in range(4))
                            if leds_now == expected:
                                self.cmd_state["status"] = "confirmed"
                                self.cmd_state["message"] = "Confirmed by device (Manual active)"
                            elif req_age > COMMAND_ACK_TIMEOUT_S:
                                self.cmd_state["status"] = "timeout"
                                self.cmd_state["message"] = "Timed out waiting for device LED confirmation"
                        elif req_age > COMMAND_ACK_TIMEOUT_S:
                            self.cmd_state["status"] = "timeout"
                            self.cmd_state["message"] = "Timed out waiting for device acknowledgement"
                else:
                    if self.cmd_state["status"] == "pending":
                        self.cmd_state["status"] = "offline"
                        self.cmd_state["message"] = "ESP32 offline — manual/mode change unconfirmed"

        except Exception as exc:
            err_str = str(exc)
            status_m = re.search(r"HTTP (\d+)", err_str)
            code = int(status_m.group(1)) if status_m else -1
            if code == 429:
                next_sleep = POLL_RATE_LIMIT_S
                pstate = "rate_limited"
            else:
                next_sleep = POLL_ERROR_BACKOFF_S
                pstate = "degraded"

            with self._lock:
                self.fail_count += 1
                self.last_http_status = code
                self.last_poll_utc = now_iso
                self.last_error = err_str
                self.poll_state = pstate
                self.backoff_s = next_sleep

        return next_sleep

    def _run(self):
        while not self._stop.is_set():
            wait_s = self.poll_once()
            self._stop.wait(wait_s)

    def set_mode(self, mode: str, mask: int = 0):
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        client = self._get_client()

        if mode not in ("auto", "off", "manual"):
            raise ValueError("Invalid mode; expected auto, off, or manual")
        if mode == "manual" and not (0 <= mask <= 15):
            raise ValueError("Invalid lamp mask; expected 0..15")

        if mode in ("auto", "off"):
            v16_val = 1 if mode == "auto" else 0
            params = {"v16": v16_val}
            if self.v17_supported:
                params["v17"] = 0
            client.request("batch/update", **params)
            with self._lock:
                self.cmd_state = {
                    "status": "pending" if self.online else "offline",
                    "requested_mode": mode,
                    "requested_mask": 0,
                    "requested_at_utc": now_iso,
                    "manual_expires_utc": None,
                    "message": "Sent to Blynk; waiting for device ack" if self.online else "Sent to Blynk while ESP32 offline",
                }
                self._push_event(now_iso, "command", f"Requested {mode.upper()} mode", "Awaiting device confirmation")
            self.poll_once()
            return {"ok": True, "cmd_state": dict(self.cmd_state)}

        # Manual mode requires V17 datastream in SMARTSTREETAI
        if not self.v17_supported and not self.probe_v17():
            with self._lock:
                self.cmd_state = {
                    "status": "blocked",
                    "requested_mode": "manual",
                    "requested_mask": mask,
                    "requested_at_utc": now_iso,
                    "manual_expires_utc": None,
                    "message": "Manual per-lamp control blocked: V17 datastream is not created in SMARTSTREETAI (Blynk returned HTTP 400). Auto and Off (V16) remain active.",
                }
            return {
                "ok": False,
                "blocked_by": "blynk_template_or_plan",
                "cmd_state": dict(self.cmd_state),
            }

        cal = parse_calibration_header()
        exp_iso = datetime.fromtimestamp(now_dt.timestamp() + cal["manual_timeout_s"], tz=timezone.utc).isoformat()
        client.request("batch/update", v17=16 + mask)
        with self._lock:
            self.cmd_state = {
                "status": "pending" if self.online else "offline",
                "requested_mode": "manual",
                "requested_mask": mask,
                "requested_at_utc": now_iso,
                "manual_expires_utc": exp_iso,
                "message": "Manual command sent; waiting for LED confirmation" if self.online else "ESP32 offline — manual command will not replay after reconnect",
            }
            self._push_event(now_iso, "command", f"Requested MANUAL (mask {mask:04b})", f"Expires in {cal['manual_timeout_s']}s")
        self.poll_once()
        return {"ok": True, "cmd_state": dict(self.cmd_state)}

    def start_recording(self, label: str = ""):
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe_label = re.sub(r"[^a-zA-Z0-9_-]", "", label)[:24]
        name = f"run_{stamp}_{safe_label}.jsonl" if safe_label else f"run_{stamp}.jsonl"
        path = RECORDINGS_DIR / name
        with self._lock:
            if self._recording_file is not None:
                self._recording_file.close()
            self._recording_file = path.open("a", encoding="utf-8")
            self._recording_name = name
            self._recording_started_utc = datetime.now(timezone.utc).isoformat()
            self._recording_count = 0
        return {"ok": True, "filename": name}

    def stop_recording(self):
        with self._lock:
            name = self._recording_name
            count = self._recording_count
            if self._recording_file is not None:
                self._recording_file.close()
                self._recording_file = None
            self._recording_name = None
            self._recording_started_utc = None
            self._recording_count = 0
        return {"ok": True, "filename": name, "samples": count}

    def snapshot(self):
        with self._lock:
            return {
                "online": self.online,
                "poll_state": self.poll_state,
                "backoff_s": self.backoff_s,
                "last_http_status": self.last_http_status,
                "ok_count": self.ok_count,
                "fail_count": self.fail_count,
                "last_poll_utc": self.last_poll_utc,
                "last_ok_utc": self.last_ok_utc,
                "last_hardware_utc": self.last_hardware_utc,
                "last_value_change_utc": self.last_value_change_utc,
                "last_error": self.last_error,
                "pins": dict(self.raw_pins),
                "history": list(self._history),
                "events": list(self._events),
                "v17_supported": self.v17_supported,
                "v17_checked_utc": self.v17_checked_utc,
                "cmd_state": dict(self.cmd_state),
                "recording": {
                    "active": self._recording_file is not None,
                    "filename": self._recording_name,
                    "started_utc": self._recording_started_utc,
                    "samples": self._recording_count,
                },
            }


POLLER = BlynkPoller()


def metric_obj(state, value=None, display="—", unit="", source="", timestamp_utc=None, age_s=None, reason=""):
    return {
        "state": state,
        "value": value,
        "display": display,
        "unit": unit,
        "source": source,
        "timestamp_utc": timestamp_utc,
        "age_s": age_s,
        "reason": reason,
    }


def compute_age_s(ts_iso):
    if not ts_iso:
        return None
    try:
        dt = datetime.fromisoformat(ts_iso)
        return max(0.0, round((datetime.now(timezone.utc) - dt).total_seconds(), 1))
    except ValueError:
        return None


def interpret_telemetry(raw_pins, online, last_hw_utc, cal, ai_status, proto, mode="live", replay_meta=None):
    age_s = compute_age_s(last_hw_utc) if mode == "live" else None
    is_fresh = bool(online and last_hw_utc is not None and (mode == "replay" or (age_s is not None and age_s <= STALE_AFTER_S)))
    reading_state = "fresh" if is_fresh else ("stale" if last_hw_utc else "offline")

    dist = to_float(raw_pins.get("v0"))
    do_val = to_int(raw_pins.get("v2"))
    night_val = to_int(raw_pins.get("v9"))
    auto_val = to_int(raw_pins.get("v16"))
    det_val = to_int(raw_pins.get("v8"))
    leds = [to_int(raw_pins.get(f"v{p}")) for p in range(10, 14)]

    cur_raw = to_float(raw_pins.get("v3"))
    volt_raw = to_float(raw_pins.get("v4"))
    pwr_raw = to_float(raw_pins.get("v5"))
    eng_raw = to_float(raw_pins.get("v6"))
    sav_raw = to_float(raw_pins.get("v7"))
    base_raw = to_float(raw_pins.get("v17"))
    sav_wh_raw = to_float(raw_pins.get("v18"))

    detect_cm = cal["detect_cm"]
    echo_valid = dist is not None and dist > 0.0
    close_target = echo_valid and dist < detect_cm
    lit_count = sum(1 for x in leds if x == 100)
    lamps_any_on = lit_count > 0

    if not online and last_hw_utc is None:
        dist_m = metric_obj("offline", None, "Awaiting reading", "cm", "HC-SR04 (GPIO25/26)", None, None, "ESP32 offline")
    elif not online:
        disp = f"{dist:.1f} cm (cached)" if echo_valid else "No valid echo (cached)"
        dist_m = metric_obj("offline", dist, disp, "cm", "HC-SR04 (GPIO25/26)", last_hw_utc, age_s, "Device offline")
    elif not echo_valid:
        dist_m = metric_obj(reading_state, 0.0, "No valid echo", "cm", "HC-SR04 (GPIO25/26)", last_hw_utc, age_s, "Timeout or out of 2–400 cm range")
    else:
        dist_m = metric_obj(reading_state, round(dist, 1), f"{dist:.1f} cm", "cm", "HC-SR04 (GPIO25/26)", last_hw_utc, age_s, "")

    # Strict separation: verified calibrated vs nominal unvalidated vs uncalibrated
    def elec_metric(verified_flag, raw_val, fmt, unit, source, uncal_reason):
        if not verified_flag:
            if cal["electrical_status"] == "nominal_unvalidated" and raw_val is not None and (online or last_hw_utc):
                return metric_obj("unvalidated", raw_val, "Unvalidated", unit, source, last_hw_utc, age_s, f"Nominal est {fmt.format(raw_val)} — excluded from Wh/ML")
            return metric_obj("uncalibrated", None, "Calibration required", unit, source, None, None, uncal_reason)
        if not online and last_hw_utc is None:
            return metric_obj("offline", None, "Awaiting reading", unit, source, None, None, "ESP32 offline")
        if raw_val is None:
            return metric_obj("unavailable", None, "Unavailable", unit, source, last_hw_utc, age_s, "No valid reading received")
        st = reading_state if online else "offline"
        return metric_obj(st, raw_val, fmt.format(raw_val), unit, source, last_hw_utc, age_s, "")

    current_m = elec_metric(cal["current_calibrated"], cur_raw, "{:.3f} A", "A", "ACS712 (GPIO34)", "Needs repeatable zero-load & load validation")
    voltage_m = elec_metric(cal["voltage_calibrated"], volt_raw, "{:.2f} V", "V", "Voltage divider (GPIO33)", "Confirm measured rail (3.3V vs 5V)")
    power_m = elec_metric(cal["meter_calibrated"], pwr_raw, "{:.3f} W", "W", "Paired V × A", "Requires same-branch verified V & A")
    energy_m = elec_metric(cal["meter_calibrated"], eng_raw, "{:.4f} Wh", "Wh", "Session integration", "Requires verified branch power")

    if not cal["meter_calibrated"]:
        savings_m = metric_obj("uncalibrated", None, "Unavailable", "%", "Actual vs baseline", None, None, "Needs verified branch power & baseline")
        baseline_m = metric_obj("uncalibrated", None, "Unavailable", "Wh", f"Policy: {cal['baseline_policy']}", None, None, "Set verified fullBrightnessWatts")
        saved_wh_m = metric_obj("uncalibrated", None, "Unavailable", "Wh", "Baseline - Actual", None, None, "Needs verified energy & baseline")
    elif not cal["baseline_calibrated"]:
        savings_m = metric_obj("uncalibrated", None, "Baseline required", "%", "Actual vs baseline", last_hw_utc, age_s, "Set fullBrightnessWatts in calibration.h")
        baseline_m = metric_obj("uncalibrated", None, "Baseline required", "Wh", f"Policy: {cal['baseline_policy']}", last_hw_utc, age_s, "Set fullBrightnessWatts in calibration.h")
        saved_wh_m = metric_obj("uncalibrated", None, "Baseline required", "Wh", "Baseline - Actual", last_hw_utc, age_s, "Set fullBrightnessWatts in calibration.h")
    else:
        st = reading_state if online else "offline"
        savings_m = metric_obj(st, sav_raw, f"{sav_raw:.1f}%" if sav_raw is not None else "Awaiting dark window", "%", "Actual vs baseline", last_hw_utc, age_s, "")
        baseline_m = metric_obj(st, base_raw, f"{base_raw:.4f} Wh" if base_raw is not None else "In Serial / V17", "Wh", f"Policy: {cal['baseline_policy']}", last_hw_utc, age_s, "")
        saved_wh_m = metric_obj(st, sav_wh_raw, f"{sav_wh_raw:.4f} Wh" if sav_wh_raw is not None else "In Serial / V18", "Wh", "Baseline - Actual", last_hw_utc, age_s, "")

    if not online and mode == "live":
        decision_text = f"Device offline · last seen {int(age_s)}s ago" if last_hw_utc else "Awaiting first hardware sample"
        lamps_commanded = None
    elif auto_val == 0 and not lamps_any_on:
        decision_text = "Lights off · Off mode (V16 = 0)"
        lamps_commanded = False
    elif auto_val == 0 and lamps_any_on:
        decision_text = f"Manual override · {lit_count}/4 lamps ON"
        lamps_commanded = True
    elif night_val == 0:
        decision_text = f"Lights off · daylight · {f'object at {dist:.1f} cm' if echo_valid else 'no valid echo'}"
        lamps_commanded = False
    elif not echo_valid:
        decision_text = "Lights off · dark · no valid ultrasonic echo"
        lamps_commanded = False
    elif not close_target:
        decision_text = f"Lights off · dark · object at {dist:.1f} cm (>= {detect_cm:.0f} cm)"
        lamps_commanded = False
    elif lit_count == 4:
        decision_text = f"Lights on · dark · object at {dist:.1f} cm"
        lamps_commanded = True
    else:
        decision_text = f"Rule active (dark · {dist:.1f} cm) · syncing LED state"
        lamps_commanded = lamps_any_on

    electrical_confirmed = bool(cal["meter_calibrated"] and is_fresh and lamps_any_on and pwr_raw is not None and pwr_raw > 0.01)
    lighting_label = "Verified lighting" if electrical_confirmed else "Commanded lighting"

    freshness = ai_status.get("freshness")
    has_real_model = MODEL_META_PATH.exists() and freshness == "fresh"
    model_meta = json.loads(MODEL_META_PATH.read_text(encoding="utf-8")) if MODEL_META_PATH.exists() else None

    if not cal["meter_calibrated"]:
        forecast_m = metric_obj("uncalibrated", None, "Calibration required", "Wh", "Next-hr ML", None, None, "Needs verified electrical calibration")
        fault_status = {"state": "unavailable", "display": "Assessment unavailable", "reason": "Requires verified branch current & voltage", "items": []}
    elif not has_real_model:
        prog = ai_status.get("progress", {})
        wins = prog.get("usable_energy_windows", 0)
        forecast_m = metric_obj("unavailable", None, "Collecting training data", "Wh", "Next-hr ML", ai_status.get("generated_at_utc"), None, f"{wins}/144 windows across {prog.get('calendar_span_days', 0)}/7 days")
        faults_list = proto.get("faults") or ai_status.get("faults") or []
        fault_status = {
            "state": "monitoring" if proto.get("status") == "Measured" else "unavailable",
            "display": f"{len(faults_list)} possible fault(s)" if faults_list else ("No sustained faults" if proto.get("status") == "Measured" else "Assessment unavailable"),
            "reason": "" if proto.get("status") == "Measured" else "Requires >= 3 calibrated samples",
            "items": faults_list,
        }
    else:
        pred_v15 = ai_status.get("v15")
        forecast_m = metric_obj("fresh", pred_v15, f"{pred_v15:.3f} Wh", "Wh", ai_status.get("energy_model", "model"), ai_status.get("generated_at_utc"), compute_age_s(ai_status.get("generated_at_utc")), "")
        faults_list = ai_status.get("faults") or []
        fault_status = {"state": "monitoring", "display": f"{len(faults_list)} possible fault(s)" if faults_list else "No sustained faults", "reason": "", "items": faults_list}

    return {
        "mode": mode,
        "replay_meta": replay_meta,
        "online": online,
        "is_fresh": is_fresh,
        "last_hardware_utc": last_hw_utc,
        "age_s": age_s,
        "lighting_label": lighting_label,
        "lamps_commanded": lamps_commanded,
        "electrical_confirmed": electrical_confirmed,
        "decision_text": decision_text,
        "rules": {
            "auto_mode": auto_val == 1 if auto_val is not None else None,
            "is_dark": (night_val == 1 if night_val is not None else None) if (online or last_hw_utc) else None,
            "echo_valid": echo_valid if (online or last_hw_utc) else None,
            "within_threshold": close_target if (online or last_hw_utc) else None,
            "do_raw": do_val if (online or last_hw_utc) else None,
            "led_pct": leds if (online or last_hw_utc) else [None, None, None, None],
            "detections": det_val if (online or last_hw_utc) else None,
        },
        "metrics": {
            "distance": dist_m,
            "current": current_m,
            "voltage": voltage_m,
            "power": power_m,
            "energy": energy_m,
            "savings_pct": savings_m,
            "baseline_wh": baseline_m,
            "saved_wh": saved_wh_m,
            "forecast_wh": forecast_m,
        },
        "faults": fault_status,
        "ai_status": ai_status,
        "model_meta": model_meta,
    }


def list_recordings():
    items = []
    if RECORDINGS_DIR.exists():
        for p in sorted(RECORDINGS_DIR.glob("*.jsonl"), reverse=True):
            lines = [ln for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if lines:
                first = json.loads(lines[0])
                last = json.loads(lines[-1])
                items.append({
                    "id": p.name,
                    "source": "recorded_run",
                    "samples": len(lines),
                    "start_utc": first.get("timestamp_utc"),
                    "end_utc": last.get("timestamp_utc"),
                })
    return items


def load_recording(rec_id: str):
    if rec_id == "ui_test_fixture":
        return {
            "id": "ui_test_fixture",
            "is_synthetic_ui_fixture": True,
            "samples": [
                {"timestamp_utc": "2026-12-01T18:00:00+00:00", "online": True, "pins": {"v0": "20.4", "v2": "0", "v8": "0", "v9": "0", "v10": "0", "v11": "0", "v12": "0", "v13": "0", "v16": "1"}},
                {"timestamp_utc": "2026-12-01T18:00:05+00:00", "online": True, "pins": {"v0": "20.4", "v2": "1", "v8": "1", "v9": "1", "v10": "100", "v11": "100", "v12": "100", "v13": "100", "v16": "1"}},
                {"timestamp_utc": "2026-12-01T18:00:10+00:00", "online": True, "pins": {"v0": "30.0", "v2": "1", "v8": "1", "v9": "1", "v10": "0", "v11": "0", "v12": "0", "v13": "0", "v16": "1"}},
                {"timestamp_utc": "2026-12-01T18:00:15+00:00", "online": True, "pins": {"v0": "0.0", "v2": "1", "v8": "1", "v9": "1", "v10": "0", "v11": "0", "v12": "0", "v13": "0", "v16": "1"}},
            ],
        }
    safe_name = Path(rec_id).name
    path = RECORDINGS_DIR / safe_name
    if not path.exists():
        return None
    samples = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return {"id": safe_name, "is_synthetic_ui_fixture": False, "samples": samples}


def derive_replay_events(samples):
    events = []
    prev_night = None
    prev_leds = None
    prev_det = None
    for idx, s in enumerate(samples):
        pins = s.get("pins", {})
        ts = s.get("timestamp_utc")
        night = to_int(pins.get("v9"))
        leds = tuple(to_int(pins.get(f"v{p}")) for p in range(10, 14))
        det = to_int(pins.get("v8"))
        dist = to_float(pins.get("v0"))
        if idx == 0:
            events.append({"timestamp_utc": ts, "kind": "snapshot", "title": "Recording started", "detail": f"Distance={dist} cm", "idx": idx})
        if prev_night is not None and night != prev_night:
            events.append({"timestamp_utc": ts, "kind": "ldr", "title": "Darkness detected" if night == 1 else "Daylight detected", "detail": f"DO={pins.get('v2')}", "idx": idx})
        if prev_leds is not None and leds != prev_leds:
            on_count = sum(1 for x in leds if x == 100)
            events.append({"timestamp_utc": ts, "kind": "led", "title": f"Lamps updated ({on_count}/4 ON)", "detail": f"Distance={dist} cm", "idx": idx})
        if prev_det is not None and det is not None and det > prev_det:
            events.append({"timestamp_utc": ts, "kind": "detection", "title": f"Object detection #{det}", "detail": f"Distance={dist} cm", "idx": idx})
        prev_night, prev_leds, prev_det = night, leds, det
    return list(reversed(events))


def get_scheduler_status():
    tasks = []
    log_map = {
        "SmartStreet_Collect_10m": LOGS_DIR / "collect.log",
        "SmartStreet_Predict_1h": LOGS_DIR / "predict.log",
        "SmartStreet_Train_Daily": LOGS_DIR / "train.log",
    }
    for name, log_path in log_map.items():
        last_line = "No log yet"
        if log_path.exists():
            lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if lines:
                last_line = lines[-1][:120]
        try:
            res = subprocess.run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"], capture_output=True, text=True, timeout=3)
            if res.returncode == 0:
                next_run = last_run = last_result = status = "—"
                for ln in res.stdout.splitlines():
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        k, v = k.strip(), v.strip()
                        if k == "Next Run Time": next_run = v
                        elif k == "Last Run Time": last_run = v
                        elif k == "Last Result": last_result = v
                        elif k == "Status": status = v
                tasks.append({"name": name, "status": status, "next_run": next_run, "last_run": last_run, "last_result": last_result, "last_log": last_line})
            else:
                tasks.append({"name": name, "status": "Not registered", "next_run": "—", "last_run": "—", "last_result": "—", "last_log": last_line})
        except Exception:
            tasks.append({"name": name, "status": "Unavailable", "next_run": "—", "last_run": "—", "last_result": "—", "last_log": last_line})
    return tasks


def compute_operational_comparison(live_history, replay_samples=None):
    """Compute real commanded lamp on-time vs 4-lamp always-on reference over observed dark intervals."""
    # Prefer replay samples when in Replay mode; otherwise combine persisted telemetry.csv + current 1 Hz buffer
    intervals = []
    source_label = "Persisted CSV + live stream"

    def process_series(rows, max_gap_s, is_csv=False):
        dark_s = 0.0
        lamp_on_s = 0.0
        total_valid_s = 0.0
        excluded_gaps = 0
        bars = []

        for i in range(1, len(rows)):
            prev, cur = rows[i - 1], rows[i]
            try:
                t0 = datetime.fromisoformat(prev["timestamp"])
                t1 = datetime.fromisoformat(cur["timestamp"])
            except Exception:
                continue
            dt = (t1 - t0).total_seconds()
            if dt <= 0:
                continue
            if is_csv and prev.get("session_id") != cur.get("session_id"):
                excluded_gaps += 1
                continue
            if dt > max_gap_s:
                excluded_gaps += 1
                continue

            total_valid_s += dt
            if cur.get("night") == 1 and prev.get("night") == 1:
                dark_s += dt
                # Average commanded duty across the interval for all 4 lamps
                avg_lamps_on = sum((prev["leds"][k] + cur["leds"][k]) / 200.0 for k in range(4))
                on_sec = dt * avg_lamps_on
                lamp_on_s += on_sec
                bars.append({
                    "t": cur["timestamp"],
                    "ref_lamp_s": round(4.0 * dt, 1),
                    "cmd_lamp_s": round(on_sec, 1),
                    "dt_s": round(dt, 1),
                })

        return dark_s, lamp_on_s, total_valid_s, excluded_gaps, bars

    if replay_samples is not None:
        source_label = "Recorded replay run"
        parsed = []
        for s in replay_samples:
            pins = s.get("pins", {})
            night = to_int(pins.get("v9"))
            leds = [to_int(pins.get(f"v{p}")) for p in range(10, 14)]
            if night is not None and all(x is not None for x in leds):
                parsed.append({"timestamp": s.get("timestamp_utc"), "night": night, "leds": leds, "session_id": 1})
        dark_s, lamp_on_s, total_valid_s, excluded_gaps, bars = process_series(parsed, max_gap_s=15.0)
        session_span_s = 0.0
        if len(parsed) >= 2:
            try:
                session_span_s = max(0.0, (datetime.fromisoformat(parsed[-1]["timestamp"]) - datetime.fromisoformat(parsed[0]["timestamp"])).total_seconds())
            except Exception:
                pass
    else:
        csv_rows = []
        if TELEMETRY_CSV.exists() and TELEMETRY_CSV.stat().st_size > 0:
            import csv as _csv
            with TELEMETRY_CSV.open("r", newline="") as f:
                for r in _csv.DictReader(f):
                    night = to_int(r.get("night"))
                    leds = [to_int(r.get(f"led{k}_pct")) for k in range(1, 5)]
                    sid = to_int(r.get("session_id"))
                    if r.get("online") == "1" and night is not None and all(x is not None for x in leds):
                        csv_rows.append({"timestamp": r["timestamp"], "night": night, "leds": leds, "session_id": sid})

        dark_s, lamp_on_s, total_valid_s, excluded_gaps, bars = process_series(csv_rows, max_gap_s=900.0, is_csv=True)
        # Also include recent 1 Hz live buffer after the last CSV timestamp
        last_csv_ts = csv_rows[-1]["timestamp"] if csv_rows else None
        live_rows = []
        for s in live_history:
            ts = s.get("timestamp_utc")
            if last_csv_ts and ts <= last_csv_ts:
                continue
            pins = s.get("pins", {})
            night = to_int(pins.get("v9"))
            leds = [to_int(pins.get(f"v{p}")) for p in range(10, 14)]
            if night is not None and all(x is not None for x in leds):
                live_rows.append({"timestamp": ts, "night": night, "leds": leds, "session_id": 999})
        l_dark, l_on, l_valid, l_gaps, l_bars = process_series(live_rows, max_gap_s=10.0)
        dark_s += l_dark
        lamp_on_s += l_on
        total_valid_s += l_valid
        excluded_gaps += l_gaps
        bars.extend(l_bars)
        session_span_s = total_valid_s
        if len(csv_rows) >= 2:
            try:
                end_ts = live_rows[-1]["timestamp"] if live_rows else csv_rows[-1]["timestamp"]
                session_span_s = max(total_valid_s, (datetime.fromisoformat(end_ts) - datetime.fromisoformat(csv_rows[0]["timestamp"])).total_seconds())
            except Exception:
                pass

    ref_lamp_s = 4.0 * dark_s
    avoided_lamp_s = ref_lamp_s - lamp_on_s
    avoided_pct = round(100.0 * avoided_lamp_s / ref_lamp_s, 1) if ref_lamp_s > 0 else None
    coverage_pct = round(100.0 * total_valid_s / session_span_s, 1) if session_span_s > 0 else 0.0

    return {
        "source": source_label,
        "observed_dark_s": round(dark_s, 1),
        "observed_dark_min": round(dark_s / 60.0, 1),
        "commanded_lamp_on_s": round(lamp_on_s, 1),
        "always_on_ref_lamp_s": round(ref_lamp_s, 1),
        "avoided_lamp_s": round(avoided_lamp_s, 1),
        "avoided_pct": avoided_pct,
        "valid_observed_s": round(total_valid_s, 1),
        "session_span_min": round(session_span_s / 60.0, 1),
        "coverage_pct": min(100.0, coverage_pct),
        "excluded_gaps": excluded_gaps,
        "intervals": bars[-16:],
    }


def build_rule_advisory(view, op_comp, progress):
    """Rule-based advisory grounded strictly in today's real observations (distinct from trained ML)."""
    det_total = progress.get("total_rows", 0)
    obs = progress.get("recent_observations", [])
    latest_det = obs[-1]["vehicle_count"] if obs and obs[-1].get("vehicle_count") is not None else view["rules"].get("detections")
    avoided = op_comp.get("avoided_pct")

    if not view["online"] and view["mode"] == "live":
        return "Rule-based advisory: ESP32 is offline. Local < 25.0 cm + GPIO35 darkness rule continues autonomously on device."
    if view["rules"].get("auto_mode") is False:
        return "Rule-based advisory: Automatic Mode is OFF (V16=0). Re-enable Auto for adaptive < 25.0 cm presence lighting."
    if view["rules"].get("is_dark") is False:
        return f"Rule-based advisory: Daylight detected on GPIO35 DO; all 4 lamps remain OFF ({det_total} persisted snapshots)."
    if avoided is not None and op_comp["observed_dark_s"] >= 60:
        return f"Rule-based advisory: Dark corridor active ({latest_det or 0} detections); adaptive control has avoided {avoided:.1f}% of 4-lamp dark on-time."
    return f"Rule-based advisory: Monitoring dark corridor (< 25.0 cm trigger); {det_total} persisted snapshots collected."


def build_payload(replay_id=None, replay_idx=0):
    cal = parse_calibration_header()
    ai = load_ai_status()
    progress, _ = summarize_collection_progress()
    proto = summarize_prototype()
    bench = load_benchmarks()
    snap = POLLER.snapshot()

    if replay_id:
        rec = load_recording(replay_id)
        if rec and rec["samples"]:
            idx = max(0, min(int(replay_idx), len(rec["samples"]) - 1))
            sample = rec["samples"][idx]
            meta = {
                "id": rec["id"],
                "index": idx,
                "total": len(rec["samples"]),
                "is_synthetic_ui_fixture": rec["is_synthetic_ui_fixture"],
                "sample_timestamp_utc": sample.get("timestamp_utc"),
            }
            view = interpret_telemetry(sample.get("pins", {}), True, sample.get("timestamp_utc"), cal, ai, proto, mode="replay", replay_meta=meta)
            events = derive_replay_events(rec["samples"])
            op_comp = compute_operational_comparison([], replay_samples=rec["samples"][: idx + 1])
            history_points = [
                {
                    "t": s.get("timestamp_utc"),
                    "power_w": to_float(s.get("pins", {}).get("v5")) if cal["meter_calibrated"] else None,
                    "energy_wh": to_float(s.get("pins", {}).get("v6")) if cal["meter_calibrated"] else None,
                    "detections": to_int(s.get("pins", {}).get("v8")),
                }
                for s in rec["samples"][: idx + 1]
            ]
        else:
            view = interpret_telemetry({}, False, None, cal, ai, proto, mode="replay", replay_meta={"id": replay_id, "error": "Recording not found"})
            events = []
            op_comp = compute_operational_comparison([], replay_samples=[])
            history_points = []
    else:
        view = interpret_telemetry(snap["pins"], snap["online"], snap["last_hardware_utc"], cal, ai, proto, mode="live")
        events = snap["events"]
        op_comp = compute_operational_comparison(snap["history"])
        history_points = [
            {
                "t": s.get("timestamp_utc"),
                "power_w": to_float(s.get("pins", {}).get("v5")) if cal["meter_calibrated"] else None,
                "energy_wh": to_float(s.get("pins", {}).get("v6")) if cal["meter_calibrated"] else None,
                "detections": to_int(s.get("pins", {}).get("v8")),
            }
            for s in snap["history"]
        ]

    return {
        "server_time_utc": datetime.now(timezone.utc).isoformat(),
        "view": view,
        "events": events,
        "history": history_points,
        "operational_comparison": op_comp,
        "rule_advisory": build_rule_advisory(view, op_comp, progress),
        "collection_progress": progress,
        "poller": {
            "poll_state": snap["poll_state"],
            "backoff_s": snap["backoff_s"],
            "last_http_status": snap["last_http_status"],
            "ok_count": snap["ok_count"],
            "fail_count": snap["fail_count"],
            "last_poll_utc": snap["last_poll_utc"],
            "last_ok_utc": snap["last_ok_utc"],
            "last_value_change_utc": snap["last_value_change_utc"],
            "last_error": snap["last_error"],
            "v17_supported": snap["v17_supported"],
            "cmd_state": snap["cmd_state"],
            "recording": snap["recording"],
        },
        "calibration": cal,
        "prototype": proto,
        "benchmarks": bench,
        "recordings": list_recordings(),
        "diagnostics": {
            "raw_pins": snap["pins"],
            "scheduler": get_scheduler_status(),
            "template_id": "TMPL3idnXdwwL",
            "template_name": "SMARTSTREETAI",
            "device_name": "SMARTSTREET_PLUS",
            "pin_map": {
                "leds_pwm": [13, 12, 14, 27],
                "ultrasonic_trig": 26,
                "ultrasonic_echo": 25,
                "digital_ldr_do": 35,
                "bare_ldr_adc": "32 (retired)",
                "acs712_current_adc": 34,
                "voltage_sensor_adc": 33,
            },
        },
    }


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path == "/api/status":
            replay_id = qs.get("replay", [None])[0]
            if not replay_id and qs.get("fixture", [None])[0] == "ui_test":
                replay_id = "ui_test_fixture"
            idx = int(qs.get("idx", ["0"])[0])
            self._send_json(build_payload(replay_id=replay_id, replay_idx=idx))
            return

        if parsed.path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    payload = build_payload()
                    msg = f"data: {json.dumps(payload)}\n\n".encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                    time.sleep(1.0)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        rel = "index.html" if parsed.path in ("/", "") else parsed.path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        body = target.read_bytes()
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if body.get("replay"):
            self._send_json({"ok": False, "error": "Live controls are disabled during Replay."}, status=403)
            return

        if parsed.path == "/api/mode":
            try:
                mode = str(body.get("mode", "")).lower()
                mask = int(body.get("mask", 0))
                res = POLLER.set_mode(mode, mask)
                self._send_json(res, status=200 if res.get("ok") else 409)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=502)
            return

        if parsed.path == "/api/auto-mode":
            try:
                enabled = bool(body.get("enabled", True))
                res = POLLER.set_mode("auto" if enabled else "off", 0)
                self._send_json(res)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=502)
            return

        if parsed.path == "/api/record/start":
            self._send_json(POLLER.start_recording(str(body.get("label", ""))))
            return

        if parsed.path == "/api/record/stop":
            self._send_json(POLLER.stop_recording())
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    POLLER.start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"SMARTSTREET+ console listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()

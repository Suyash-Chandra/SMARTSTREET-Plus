import json
import os
import re
from pathlib import Path
import requests


def _load_token():
    env_token = os.getenv("BLYNK_TOKEN", "").strip()
    if env_token:
        return env_token
    secrets_path = Path(__file__).resolve().parent.parent / "firmware" / "SmartStreet" / "secrets.h"
    if secrets_path.exists():
        text = secrets_path.read_text(encoding="utf-8", errors="ignore")
        match = re.search(r'#define\s+BLYNK_AUTH_TOKEN\s+"([^"]+)"', text)
        if match and match.group(1) and match.group(1) != "YOUR_DEVICE_TOKEN":
            return match.group(1).strip()
    raise RuntimeError("BLYNK_TOKEN is not set in environment and no valid token found in secrets.h")


class Blynk:
    def __init__(self):
        self.token = _load_token()
        self.host = os.getenv("BLYNK_HOST", "blr1.blynk.cloud")
        allowed = {"blynk.cloud", "blr1.blynk.cloud"}
        if self.host not in allowed:
            raise ValueError("Set BLYNK_HOST to blynk.cloud or blr1.blynk.cloud")

    def request(self, endpoint, **parameters):
        try:
            response = requests.get(
                f"https://{self.host}/external/api/{endpoint}",
                params={"token": self.token, **parameters},
                timeout=15,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError("Blynk request failed (network/TLS error)") from None
        if response.status_code != 200:
            raise RuntimeError(f"Blynk {endpoint} returned HTTP {response.status_code}")
        return response

    def online(self):
        return self.request("isHardwareConnected").json() is True

    def read(self):
        return {key.lower(): value for key, value in self.request("getAll").json().items()}

    def publish(self, recommendation, prediction=None, **extra):
        pins = {"v14": str(recommendation)[:255]}
        if prediction is not None:
            pins["v15"] = round(float(prediction), 4)
        for key, value in extra.items():
            if value is not None:
                pins[key] = value
        self.request("batch/update", **pins)


if __name__ == "__main__":
    client = Blynk()
    is_online = client.online()
    pins = client.read()
    summary = {
        "host": client.host,
        "online": is_online,
        "present_pins": sorted(pins.keys()),
        "v0_distance_cm": pins.get("v0"),
        "v2_ldr_do": pins.get("v2"),
        "v3_current_a": pins.get("v3"),
        "v4_voltage_v": pins.get("v4"),
        "v5_power_w": pins.get("v5"),
        "v6_energy_wh": pins.get("v6"),
        "v7_saved_pct": pins.get("v7"),
        "v8_detections": pins.get("v8"),
        "v9_night": pins.get("v9"),
        "v10_led1": pins.get("v10"),
        "v14_recommendation": pins.get("v14"),
        "v15_forecast_wh": pins.get("v15"),
        "v16_auto_mode": pins.get("v16"),
    }
    print(json.dumps(summary, indent=2))

# SMARTSTREET-Plus

**SMARTSTREET+** — Edge-Autonomous Adaptive Street Lighting, Live Companion Console & ML Forecasting System

SMARTSTREET+ is an ESP32-based adaptive streetlighting prototype built around **deterministic edge control**, **Blynk Cloud telemetry (`SMARTSTREETAI` / `SMARTSTREET_PLUS`)**, a **local 1 Hz companion web console (`http://127.0.0.1:8000`)**, and a **leak-free ML pipeline** for activity and energy forecasting.

---

## Key Features

- **Offline-Safe Edge Control (`250 ms` loop):** All four PWM streetlamp channels turn ON (`100%`) strictly when Automatic mode is active (`V16=1`), ambient light reads dark (`GPIO35 DO = HIGH`), and ultrasonic range is valid within **`0.0 < distance < 25.0 cm`**. Lighting continues locally without Wi-Fi or cloud connectivity.
- **Confirmed Mode Control (`Auto` / `Off` / `Manual`):** Supports remote `Auto` (`1`) and `Off` (`0`) over Blynk `V16` with device acknowledgement tracking, plus firmware support for per-lamp `Manual` bitmask control (`V17`, `120 s` auto-return timeout and reconnect anti-replay guard) and USB Serial commands.
- **Custom Companion Web Console (`analytics/server.py`):**
  - **Overview:** Animated 4-lamp SVG street scene, live `< 25.0 cm` trigger visualization, plain-language lighting decisions, device control toggles, operational KPI cards, and live event timeline via Server-Sent Events (`/api/events`).
  - **Energy:** Commanded lamp on-time vs. 4-lamp always-on reference comparison over observed same-session dark intervals (excluding gaps and daylight), plus normalized City of Boston & US DOE/OSTI context benchmarks.
  - **Intelligence:** Rule-based operational advisory, observed detection timeline from `telemetry.csv`, and chronological Random Forest vs. causal baseline evaluation once `>= 7` calendar days and `>= 144` non-reset 10-minute slots are collected.
  - **Diagnostics & Replay:** Poller health, Task Scheduler status, live `.jsonl` session recording (`/api/record/start`, `/api/record/stop`), read-only Replay scrubber, calibration flags, GPIO/virtual-pin map, and sanitized raw pin snapshots.
- **Fail-Closed Data & Calibration Gates:** Unverified current/voltage estimates (`meterVerified = false`, `fullBrightnessWatts = NAN`) are kept out of Watt-hour claims and ML training until bench-calibrated against a reference meter, while the activity forecasting track remains independently evaluable.

---

## System Architecture

```mermaid
flowchart LR
  subgraph EDGE["ESP32 Edge Node"]
    SEN["HC-SR04 (GPIO26/25) · Digital LDR DO (GPIO35) · ACS712/Volt ADC (GPIO34/33)"] --> LOOP["250 ms Edge Rule & Mode Lock"]
    LOOP --> LEDS["4× PWM LEDs (GPIO13, 12, 14, 27)"]
    LOOP -->|"xQueueOverwrite"| NET["FreeRTOS Wi-Fi / TLS Task (1 Hz)"]
  end

  subgraph CLOUD["Blynk Cloud (blr1.blynk.cloud)"]
    NET -->|"HTTPS batch/update (V0–V13)"| BLYNK["SMARTSTREETAI / SMARTSTREET_PLUS"]
    BLYNK -->|"V16 Auto/Off (& optional V17 Manual)"| NET
  end

  subgraph HOST["Python Companion & Analytics (Host)"]
    BLYNK -->|"1 Hz Poll"| SRV["analytics/server.py (127.0.0.1:8000)"]
    SRV -->|"SSE + REST"| UI["Web Console & Replay"]
    BLYNK -->|"10-min Task Scheduler"| COL["collect.py -> telemetry.csv"]
    COL -->|"features.py + faults.py"| TRN["train.py -> model.joblib"]
    COL --> PRD["predict.py -> ai_status.json + V14/V15"]
    TRN --> PRD
  end
```

---

## Repository Structure

```text
SMARTSTREET_PLUS/
├── firmware/
│   └── SmartStreet/
│       ├── SmartStreet.ino          # Dual-task ESP32 firmware (250 ms sensing + 1 Hz Blynk TLS)
│       ├── calibration.h            # Thresholds, ADC constants, and meter verification gates
│       └── secrets.example.h        # Template for local secrets.h (never commit secrets.h)
├── analytics/
│   ├── server.py                    # Companion HTTP/SSE server, Replay, operational savings engine
│   ├── blynk_api.py                 # Blynk HTTPS client wrapper (env or local secrets.h)
│   ├── collect.py                   # 10-minute telemetry CSV logger with reset & echo guards
│   ├── features.py                  # Non-interpolated 10-min resampling & causal baselines
│   ├── faults.py                    # Cautious sensor & calibrated load fault checks
│   ├── train.py                     # Chronological Random Forest training & baseline selection
│   ├── predict.py                   # Hourly inference, readiness status & Blynk V14/V15 updates
│   ├── report.py                    # Prototype + external municipal benchmark CLI summary
│   ├── fetch_benchmarks.py          # Normalizes City of Boston & DOE/OSTI reference datasets
│   ├── setup_scheduler.ps1          # Registers Windows Task Scheduler 10m / 1h / daily jobs
│   ├── run_collect.cmd / run_predict.cmd / run_train.cmd
│   ├── telemetry_schema.csv         # 31-column telemetry CSV header definition
│   ├── requirements.txt             # Python dependencies
│   ├── static/                      # Companion frontend (index.html, app.js, styles.css)
│   ├── recordings/                  # Recorded 1 Hz .jsonl bench sessions for Replay mode
│   └── datasets/                    # Raw & normalized municipal benchmark datasets (context only)
└── HANDOVER.md                      # Blynk datastream map, calibration equations & demo checklist
```

---

## Hardware Pin Map (Low-Voltage DC Prototype)

> **Safety:** Designed strictly for isolated low-voltage DC breadboard prototyping (0–3.3 V GPIO/ADC limits). Never connect AC mains circuits.

| Component | ESP32 GPIO | Signal / Notes |
| :--- | :--- | :--- |
| **LED 1–4 (PWM, `1 kHz`)** | `13`, `12`, `14`, `27` | LED anode via series resistor to cathode GND (`0%` or `100%` commanded; avoid pulling `GPIO12` HIGH on boot) |
| **HC-SR04 Trigger** | `26` | `10 µs` trigger pulse |
| **HC-SR04 Echo** | `25` | `5 V` echo level-shifted to `~3.0 V` (e.g., `2.2 kΩ` series / `3.3 kΩ` to GND); valid range `2–400 cm` |
| **Digital LDR (`DO`)** | `35` | Input-only primary ambient sensor (`moduleNightLevel = HIGH`) |
| **Bare Analog LDR** | `32` | Retired (`bareLdrConnected = false`) |
| **ACS712 Current (`OUT`)** | `34` | Input-only ADC (`12-bit`, `ADC_11db`); `16`-sample averaged `mV` |
| **DC Voltage Module (`S`)** | `33` | ADC (`12-bit`, `ADC_11db`); nominal 5:1 divider estimate |

---

## Setup & Running Locally

### 1. Flash ESP32 Firmware
1. Open `firmware/SmartStreet/SmartStreet.ino` in Arduino IDE with the **ESP32** board package and **Blynk** library installed (supports both ESP32 core `2.x` and `3.x` LEDC PWM APIs).
2. Copy `firmware/SmartStreet/secrets.example.h` to `firmware/SmartStreet/secrets.h` and fill in your Wi-Fi credentials and Blynk Device Auth Token (`secrets.h` is git-ignored).
3. Review `firmware/SmartStreet/calibration.h` (`detectCm = 25.0f`, `moduleNightLevel = HIGH`).
4. Upload and open Serial Monitor at **`115200` baud**. Supported interactive Serial commands:
   - `t` — 1-second sequential GPIO LED pin test (`13, 12, 14, 27`)
   - `b` — Print software boundary verification (`0.0, 10.0, 24.9, 25.0, 25.1 cm`)
   - `a` / `o` — Switch to `AUTO` / `OFF`
   - `m0`–`m15` — Switch to `MANUAL` with 4-bit lamp mask (`120 s` auto-timeout)

### 2. Start the Companion Dashboard & Analytics
Requires **Python 3.11+**:

```powershell
cd analytics
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Optional if not using firmware/SmartStreet/secrets.h locally:
# $env:BLYNK_TOKEN = "<your-blynk-token>"

python server.py
```

Open **`http://127.0.0.1:8000`** in your browser.

### 3. Scheduled Telemetry Collection & ML Pipeline
Run on demand or register the recurring Windows Task Scheduler jobs (`10 min` collector, `1 hr` predictor, `02:00` daily trainer):

```powershell
cd analytics
python collect.py
python predict.py
python train.py     # Activates after >= 7 calendar days and >= 144 contiguous 10-min slots
python report.py

# Register automated background jobs:
.\setup_scheduler.ps1
```

---

## Calibration, Operational Savings & ML Gates

- **Commanded Lamp On-Time Avoided:** Until electrical calibration (`meterVerified = true` and `fullBrightnessWatts`) is completed with a reference meter or shunt monitor (e.g., `INA219`), the console evaluates **commanded lamp-seconds** across observed same-session dark intervals against a 4-lamp always-on reference (`4 × observed_dark_s`), strictly excluding daylight, resets, and sampling gaps.
- **Electrical Safety Flags (`calibration.h`):** Keep `meterBoundaryMatched = false` and `meterVerified = false` until the load current and voltage measurement boundary is verified above ADC noise.
- **ML Readiness Gate (`train.py`):** Chronological 80/20 split drops cross-boundary training targets (`t + 1h <= cutoff`), requires `>= 7` calendar days and `>= 144` reset-free 10-minute slots, and selects the lowest-`RMSE` candidate among `RandomForestRegressor`, `previous_hour`, and `same_hour_history`.
- **External Benchmarks (`analytics/datasets/`):** Normalized City of Boston streetlight retrofits/control-box metering and US DOE/OSTI adaptive lighting reports (`10.2172/2569693`) are stored for architectural context only and are never mixed into prototype measurements or model training.

---

## Troubleshooting

| Symptom | What to Check |
| :--- | :--- |
| Distance reads `0.0` / `No valid echo` | `0.0` indicates ultrasonic timeout or out-of-range (`< 2 cm` or `> 400 cm`). Check `GPIO26` TRIG, level-shifted `GPIO25` ECHO, and 5 V supply. |
| LEDs stay OFF in the dark | Verify `V16 = 1` (Auto mode), `GPIO35 DO = 1` when covered (`night = 1`), and target distance is strictly `< 25.0 cm`. Run `'t'` in Serial Monitor to test LED GPIOs. |
| Day/Night polarity is inverted | Test `do=` covered vs. flashlight in Serial Monitor (`115200`) and toggle `moduleNightLevel` (`HIGH` / `LOW`) in `calibration.h`. |
| Manual mode button not shown in UI | `V17` datastream must exist in the Blynk template (`SMARTSTREETAI`); `server.py` automatically hides Manual if `V17` returns `HTTP 400`. |
| Electrical metrics show `Unvalidated` | Expected while `meterVerified = false` and `fullBrightnessWatts = NAN` in `calibration.h`. See Diagnostics drawer and [HANDOVER.md](HANDOVER.md) for bench calibration formulas. |
| ML forecast unavailable | `train.py` stays gated until `>= 7` days and `>= 144` non-reset 10-minute slots accumulate in `telemetry.csv`. |

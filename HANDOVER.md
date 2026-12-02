# SMARTSTREET+ Handover, Dashboard Map & Calibration Guide

## 1. Blynk Dashboard Blueprint (SMARTSTREETAI / SMARTSTREET_PLUS)

Reuse the existing **SMARTSTREETAI** template (`TMPL3idnXdwwL`) and **SMARTSTREET_PLUS** device (`blr1.blynk.cloud`).

### Datastream & Widget Map

| Section | Virtual Pin | Label & Units | Widget Type | Precision / Range | Notes |
|---|---|---|---|---|---|
| **1. System Status & Control** | Online / Offline | Device Status | Built-in Header / LED | — | Driven by `BlynkSimpleEsp32_SSL` |
| | `V16` | Automatic Mode | Switch (`0` / `1`) | Integer `0..1` | Enables/disables auto rule (`1` = ON) |
| | `V9` | Night State (`0=Day, 1=Night`) | LED / Value Display | Integer `0..1` | Derived from `GPIO35` DO (`moduleNightLevel`) |
| | `V14` | AI Status / Faults / Advice | Label / Text Display | String `<=255` | Timestamped; shows fault alerts or data status |
| **2. Live Streetlight Operation** | `V0` | Ultrasonic Distance (`cm`) | Gauge / Value | Double `0..400`, `0.1` | `0.0` = timeout / invalid echo |
| | `V2` | Digital LDR DO (`GPIO35`) | LED / Status | Integer `0..1` | Raw comparator state |
| | `V1` | Bare LDR Raw (`GPIO32`) | Value Display *(hide/N/A)* | Integer `0..4095` | **Withheld** while `bareLdrConnected = false` |
| | `V8` | Object Detections (session) | Value Display | Integer `0+` | Counted after 2 near + 3 clear samples |
| | `V10–V13` | Commanded LED 1–4 (`%`) | 4× Gauge / LED (`0–100%`) | Integer `0..100` | Commanded output (`0%` or `100%` only) |
| **3. Live Electrical & Energy** | `V3` | Load Current (`A`) | Value / Gauge | Double `0..5`, `0.001` | Withheld until `currentZeroMv`/`currentAmpsPerMv` set |
| | `V4` | DC Voltage (`V`) | Value / Gauge | Double `0..25`, `0.01` | Withheld until `voltageVoltsPerMv`/`voltageOffset` set |
| | `V5` | DC Power (`W`) | Value / Gauge | Double `0..125`, `0.01` | Computed as `V × A` when both valid |
| | `V6` | Measured Energy Used (`Wh`) | Value Display | Double `0..1000`, `0.001` | Trapezoidal integration (`validInterval` guarded) |
| | `V7` | Energy Saved (`%`) | Value / Gauge | Double **`-100..100`** | Widen min to `-100` in template to keep negative savings |
| **4. AI Forecast & Advice** | `V15` | Next-Hour Forecast (`Wh`) | Value Display | Double `0..125`, `0.001` | Read only with fresh `V14` timestamp |
| **Optional Extended (Plan-Dependent)** | `V17` | Baseline Energy (`Wh`) | Value Display | Double `0..1000` | Set `publishExtendedStreams = true` in `calibration.h` |
| | `V18` | Saved Energy (`Wh`) | Value Display | Double `-1000..1000` | Set `publishExtendedStreams = true` in `calibration.h` |
| | `V19` | Activity Forecast | Label | String | Set `STREET_EXTENDED_BLYNK=1` in Python env |
| | `V20` | Fault / Freshness Tag | Label | String | Set `STREET_EXTENDED_BLYNK=1` in Python env |
| **5. History & Benchmarks** | `V5`, `V6`, `V8`, `V7` | SuperChart | Time-series Chart | `1h / 6h / 1d / 1w` | Label baseline policy (`night_only`) & external benchmarks separately |

---

## 2. Calibration Worksheet (`firmware/SmartStreet/calibration.h`)

1. **Digital LDR Polarity (`GPIO35`):**
   - Cover module 3 s → record `do=` (`0` or `1`). Set `moduleNightLevel = HIGH` (if `1`) or `LOW` (if `0`).
   - Flashlight 3 s → confirm `do` flips to opposite state and `night=0`.
2. **Voltage Sensor (`GPIO33`):**
   - Measure two safe DC voltages $V_1, V_2$ with a multimeter and read `adcV` ($m_1, m_2$ in mV):
     $$\text{voltageVoltsPerMv} = \frac{V_2 - V_1}{m_2 - m_1}, \qquad \text{voltageOffset} = V_1 - \text{voltageVoltsPerMv} \cdot m_1$$
3. **ACS712 Current (`GPIO34`):**
   - With 0 A load (LEDs OFF), record `adcI` → `currentZeroMv`.
   - With known nonzero DC load $I_{\text{ref}}$ (in Amps) and `adcI` ($m_{\text{load}}$ in mV):
     $$\text{currentAmpsPerMv} = \frac{I_{\text{ref}}}{m_{\text{load}} - \text{currentZeroMv}}$$
   - *(Note: An ACS712-05B sensitivity is ~185 mV/A, so 50 mA shifts only ~9 mV before divider scaling. If 4 indicator LEDs draw too little current relative to ADC noise, use a higher-current LED load/driver or an INA219 shunt monitor.)*
4. **Full-Brightness Baseline (`fullBrightnessWatts`):**
   - With all 4 LEDs ON at 100% on the exact same measurement boundary, record $V_{\text{full}} \times I_{\text{full}}$ → `fullBrightnessWatts`.

---

## 3. Scheduler & Live Demo Script

### Scheduler (`analytics/setup_scheduler.ps1`)
```powershell
[Environment]::SetEnvironmentVariable("BLYNK_TOKEN", "<your-device-token>", "User")
# After bench calibration:
[Environment]::SetEnvironmentVariable("STREET_METER_CALIBRATED", "1", "User")
[Environment]::SetEnvironmentVariable("STREET_BASELINE_CALIBRATED", "1", "User")
# Register Task Scheduler jobs (10-min collect, 1-hr predict, 2 AM daily train):
.\analytics\setup_scheduler.ps1
```

### 2-Minute Live Demo Script
1. Open Blynk **Live** view on `SMARTSTREET_PLUS` and Serial Monitor at **115200 baud**. Confirm `Online`, `V16 = ON`, and `Blynk telemetry HTTP status: 200`.
2. **Daylight + near object:** Shine flashlight on LDR module and hold target at 10 cm → Serial shows `night=0 pwm=0%`, all 4 LEDs OFF, Blynk `V9=0`, `V10–V13=0`.
3. **Dark + near object:** Cover LDR module and hold flat target at ~20 cm → Serial shows `night=1 echo=1 cm=~20 pwm=100%`, all 4 LEDs ON continuously, Blynk `V9=1`, `V10–V13=100`, `V8` increments.
4. **Distance boundary & invalid echo:** Move target to 25.0 cm or farther (e.g. 30 cm, or remove it so `echo=0 cm=0.0`) while covered → all 4 LEDs turn OFF immediately (`pwm=0%`).
5. **Manual override (`V16` OFF) & Wi-Fi resilience:** Toggle `V16` OFF → LEDs turn OFF even when dark + 20 cm. Toggle `V16` ON and disconnect Wi-Fi → local dark + < 25 cm rule continues uninterrupted.
6. **Electrical & AI check:** Point out `V3–V7` (calibrated load response + `night_only` baseline savings) and `V14`/`V15` (timestamped recommendation + forecast or `"Collecting calibrated data..."` status).

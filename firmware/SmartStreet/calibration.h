#pragma once

#include <Arduino.h>
#include <math.h>

constexpr char buildId[] = "SMARTSTREET_PLUS_2026-12-01_CTRL_FINAL";
constexpr char blynkHost[] = "blr1.blynk.cloud";

// ACS712 current on GPIO34.
// Note: Nominal 05B + 0.5 divider shown below; 4 GPIO LEDs (~40-80 mA) shift
// GPIO34 by only ~4-7 mV, which is smaller than observed +/-30-190 mV drift.
constexpr float currentZeroMv = 1757.2f;
constexpr float currentSensitivityMvPerAmp = 185.0f;
constexpr float currentDividerRatio = 0.5f;
constexpr float currentAmpsPerMv =
    1.0f / (currentSensitivityMvPerAmp * currentDividerRatio);

// Voltage sensor on GPIO33 (nominal 5:1 divider estimate; confirm rail before combining with current).
constexpr float voltageVoltsPerMv = 0.005f;
constexpr float voltageOffset = 0.0f;

// Safety gate: set true ONLY after confirming GPIO34 current and GPIO33 voltage
// measure the exact same DC branch and OFF->ON->OFF shift is verified above noise.
constexpr bool meterBoundaryMatched = false;
constexpr bool meterVerified = false;

// Enter a verified full-brightness reference (W) on the same measured branch to enable savings.
constexpr float fullBrightnessWatts = NAN;
constexpr bool baselineNightOnly = true;

// Digital LDR on GPIO35. Bare analog LDR on GPIO32 is retired.
constexpr bool defaultUseDigitalLdr = true;
constexpr bool bareLdrConnected = false;
constexpr int darkAdc = -1;
constexpr int brightAdc = -1;
constexpr bool moduleNightLevel = HIGH;

constexpr unsigned sampleMs = 250;
constexpr unsigned publishMs = 1000;
constexpr unsigned long manualTimeoutMs = 120000; // 2-minute manual override timeout -> Auto
constexpr float detectCm = 25.0f;

constexpr bool publishExtendedStreams = false;

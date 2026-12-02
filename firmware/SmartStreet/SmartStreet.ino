#include "secrets.h"
#include <WiFi.h>
#include <HTTPClient.h>
#include <BlynkSimpleEsp32_SSL.h>
#include <esp_arduino_version.h>
#include "calibration.h"

constexpr int lights[] = {13, 12, 14, 27};
constexpr int trig = 26, echoPin = 25, ldr = 32, ldrModule = 35;
constexpr int currentPin = 34, voltagePin = 33;

enum ControlMode : uint8_t {
  MODE_OFF = 0,
  MODE_AUTO = 1,
  MODE_MANUAL = 2,
};

struct Reading {
  float distance, current, voltage, power, wh, baselineWh, savedWh, saving;
  int ambient, module, night;
  int ledPct[4];
  uint8_t mode;
  uint8_t manualMask;
  unsigned manualRemS;
  unsigned vehicles;
};

QueueHandle_t telemetry;
portMUX_TYPE modeLock = portMUX_INITIALIZER_UNLOCKED;
ControlMode controlMode = MODE_AUTO;
uint8_t manualMask = 0; // Bit 0..3 -> Lamp 1..4 (starts at 0 = all off on entering Manual)
unsigned long manualStartMs = 0;
unsigned long manualAcceptAfterMs = 0;
volatile bool syncAutoBackToBlynk = false;

bool useDigitalLdr = defaultUseDigitalLdr || !bareLdrConnected || darkAdc < 0 || brightAdc < 0 || darkAdc == brightAdc;

const char *lightSourceName() {
  return useDigitalLdr ? "GPIO35_DO" : "GPIO32_ADC";
}

const char *modeName(uint8_t m) {
  if (m == MODE_MANUAL) return "MANUAL";
  if (m == MODE_OFF) return "OFF";
  return "AUTO";
}

bool isCloseTarget(float cm) {
  return cm > 0.0f && cm < detectCm;
}

// V16 keeps standard Switch compatibility: 1 = Auto, 0 = Off.
BLYNK_WRITE(V16) {
  const int val = param.asInt();
  portENTER_CRITICAL(&modeLock);
  controlMode = (val == 1) ? MODE_AUTO : MODE_OFF;
  manualMask = 0;
  manualStartMs = 0;
  portEXIT_CRITICAL(&modeLock);
}

// V17 encodes Manual lamp mask without colliding with V16:
//   16..31 => enter/refresh MODE_MANUAL with mask = (val - 16) [16 = All Off, 31 = All On]
//   0      => exit Manual back to MODE_AUTO
BLYNK_WRITE(V17) {
  if (millis() < manualAcceptAfterMs) return; // Never replay stale/queued manual commands on reconnect
  const int val = param.asInt();
  portENTER_CRITICAL(&modeLock);
  if (val >= 16 && val <= 31) {
    controlMode = MODE_MANUAL;
    manualMask = static_cast<uint8_t>(val - 16);
    manualStartMs = millis();
  } else if (val == 0) {
    controlMode = MODE_AUTO;
    manualMask = 0;
    manualStartMs = 0;
    syncAutoBackToBlynk = true;
  }
  portEXIT_CRITICAL(&modeLock);
}

BLYNK_CONNECTED() {
  // Sync ONLY V16 (Auto/Off). Never sync V17 so expired/queued manual commands never replay.
  manualAcceptAfterMs = millis() + 3000;
  Blynk.syncVirtual(V16);
}

int publishReading(HTTPClient &http, WiFiClientSecure &client, const Reading &r) {
  String url = "https://";
  url.reserve(460);
  url += blynkHost;
  url += "/external/api/batch/update?token=";
  url += BLYNK_AUTH_TOKEN;
  url += "&v0=" + String(r.distance, 2);
  if (r.ambient >= 0) url += "&v1=" + String(r.ambient);
  url += "&v2=" + String(r.module);
  if (isfinite(r.current)) url += "&v3=" + String(r.current, 4);
  if (isfinite(r.voltage)) url += "&v4=" + String(r.voltage, 4);
  if (meterBoundaryMatched && isfinite(r.power)) {
    url += "&v5=" + String(r.power, 4);
    url += "&v6=" + String(r.wh, 6);
  }
  if (meterBoundaryMatched && isfinite(r.saving)) url += "&v7=" + String(r.saving, 2);
  url += "&v8=" + String(r.vehicles);
  url += "&v9=" + String(r.night);
  for (int i = 0; i < 4; ++i) {
    url += "&v" + String(10 + i) + "=" + String(r.ledPct[i]);
  }
  if (publishExtendedStreams) {
    if (meterBoundaryMatched && isfinite(r.baselineWh) && r.baselineWh > 0.0f) {
      url += "&v17=" + String(r.baselineWh, 6);
    }
    if (meterBoundaryMatched && isfinite(r.savedWh)) {
      url += "&v18=" + String(r.savedWh, 6);
    }
  }

  if (!http.begin(client, url)) return -1;
  const int status = http.GET();
  if (status > 0) http.getString();
  http.end();
  return status;
}

void network(void *) {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(STREET_WIFI_SSID, STREET_WIFI_PASSWORD);
  Blynk.config(BLYNK_AUTH_TOKEN, blynkHost, BLYNK_DEFAULT_PORT_SSL);

  WiFiClientSecure cloudClient;
  cloudClient.setCACert(BLYNK_DEFAULT_ROOT_CA);
  cloudClient.setHandshakeTimeout(5);
  HTTPClient http;
  http.setReuse(true);
  http.setConnectTimeout(3000);
  http.setTimeout(3000);

  unsigned lastConnect = millis() - 15000;
  unsigned lastSend = millis() - publishMs;
  unsigned lastReport = millis();
  unsigned retryInterval = publishMs;
  int lastStatus = 0;
  unsigned long okCount = 0;
  unsigned long failCount = 0;

  while (true) {
    const unsigned now = millis();

    if (WiFi.status() == WL_CONNECTED) {
      if (!Blynk.connected() && now - lastConnect >= 15000) {
        lastConnect = now;
        Serial.println("Wi-Fi connected. Connecting to Blynk...");
        if (Blynk.connect(5000)) {
          Serial.println("Blynk connected. Select Live on the dashboard.");
        } else {
          Serial.println("Blynk device connection failed. Check token, host, and Internet.");
        }
      }
      if (Blynk.connected()) {
        if (syncAutoBackToBlynk) {
          syncAutoBackToBlynk = false;
          Blynk.virtualWrite(V16, 1);
        }
        Blynk.run();
      }

      const unsigned sendTime = millis();
      Reading reading;
      if (sendTime - lastSend >= retryInterval &&
          xQueuePeek(telemetry, &reading, 0) == pdTRUE) {
        lastSend = sendTime;
        const int status = publishReading(http, cloudClient, reading);
        if (status == 200) {
          ++okCount;
        } else {
          ++failCount;
        }
        if (status != lastStatus) {
          if (status < 0) {
            Serial.printf("Blynk telemetry transport error %d (%s).\n",
                          status, http.errorToString(status).c_str());
          } else {
            Serial.printf("Blynk telemetry HTTP status: %d (200 = success).\n", status);
          }
          lastStatus = status;
        }
        if (status < 0) {
          cloudClient.stop();
        }
        retryInterval = status == 200 ? publishMs : 15000;
        if (status == 429) retryInterval = 60000;
      }

      if (now - lastReport >= 10000) {
        lastReport = now;
        Serial.printf("Blynk telemetry summary: lastStatus=%d ok=%lu fail=%lu interval=%ums\n",
                      lastStatus, okCount, failCount, retryInterval);
      }
    } else if (now - lastConnect >= 15000) {
      lastConnect = now;
      Blynk.disconnect();
      cloudClient.stop();
      Serial.printf("Wi-Fi disconnected (status %d). Retrying...\n", int(WiFi.status()));
      WiFi.reconnect();
    }

    vTaskDelay(pdMS_TO_TICKS(20));
  }
}

float distanceCm() {
  digitalWrite(trig, LOW);
  delayMicroseconds(2);
  digitalWrite(trig, HIGH);
  delayMicroseconds(10);
  digitalWrite(trig, LOW);
  const unsigned long durationUs = pulseIn(echoPin, HIGH, 26000);
  if (durationUs == 0) return 0.0f;
  const float cm = durationUs * 0.01715f;
  return (cm >= 2.0f && cm <= 400.0f) ? cm : 0.0f;
}

float meanMv(int pin) {
  unsigned sum = 0;
  for (int i = 0; i < 16; ++i) sum += analogReadMilliVolts(pin);
  return sum / 16.0f;
}

void setLedChannel(int index, int percent) {
  const int duty = (percent * 255 + 50) / 100;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(lights[index], duty);
#else
  ledcWrite(index, duty);
#endif
}

void setLedOutputs(const int pct[4]) {
  for (int i = 0; i < 4; ++i) {
    setLedChannel(i, pct[i]);
  }
}

void setBrightness(int percent) {
  const int pct[4] = {percent, percent, percent, percent};
  setLedOutputs(pct);
}

void runLedPinTest() {
  Serial.println("Starting LED pin test (1s per GPIO: 13, 12, 14, 27)...");
  setBrightness(0);
  for (int i = 0; i < 4; ++i) {
    Serial.printf("LED pin test: GPIO%d ON (100%%)\n", lights[i]);
    setLedChannel(i, 100);
    delay(1000);
    setLedChannel(i, 0);
  }
  Serial.println("LED pin test complete. Resuming active mode.");
}

void runBoundaryCheck() {
  const float samples[] = {0.0f, 10.0f, detectCm - 0.1f, detectCm, detectCm + 0.1f};
  Serial.println("Boundary check (detectCm=" + String(detectCm, 1) + " cm):");
  for (float d : samples) {
    const bool valid = d > 0.0f;
    const bool close = isCloseTarget(d);
    Serial.printf("  cm=%.1f echoValid=%d isCloseTarget=%d\n", d, valid ? 1 : 0, close ? 1 : 0);
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  analogReadResolution(12);
  analogSetPinAttenuation(ldr, ADC_11db);
  analogSetPinAttenuation(currentPin, ADC_11db);
  analogSetPinAttenuation(voltagePin, ADC_11db);
  pinMode(trig, OUTPUT);
  digitalWrite(trig, LOW);
  pinMode(echoPin, INPUT);
  pinMode(ldr, INPUT);
  pinMode(ldrModule, INPUT);
  pinMode(currentPin, INPUT);
  pinMode(voltagePin, INPUT);
  for (int i = 0; i < 4; ++i) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    if (!ledcAttach(lights[i], 1000, 8)) Serial.printf("PWM setup failed on GPIO %d\n", lights[i]);
#else
    ledcSetup(i, 1000, 8);
    ledcAttachPin(lights[i], i);
#endif
  }
  setBrightness(0);
  Serial.printf("SMARTSTREET+ build=%s lightSrc=%s darkAdc=%d brightAdc=%d moduleNight=%d detectCm=%.1f baseline=%s meterVerified=%d\n",
                buildId, lightSourceName(), darkAdc, brightAdc, moduleNightLevel ? 1 : 0, detectCm,
                baselineNightOnly ? "night_only" : "24x7", meterVerified ? 1 : 0);
  runBoundaryCheck();
  Serial.println("Commands: 't'=LED pin test, 'b'=boundary check, 'a'=Auto, 'o'=Off, 'm0'..'m15'=Manual mask");
  telemetry = xQueueCreate(1, sizeof(Reading));
  if (!telemetry || xTaskCreate(network, "network", 8192, nullptr, 1, nullptr) != pdPASS) {
    Serial.println("Network task unavailable. Local lighting continues.");
  }
}

void loop() {
  static unsigned long lastSample = millis(), lastPrint = 0;
  static unsigned nearSamples = 0, clearSamples = 0, vehicles = 0;
  static bool occupied = false, night = false;
  static bool lightInitialized = false;
  static float previousPower = NAN;
  static double energy = 0, baseline = 0;

  if (Serial.available() > 0) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.equalsIgnoreCase("t")) {
      runLedPinTest();
      previousPower = NAN;
      lastSample = millis();
    } else if (cmd.equalsIgnoreCase("b")) {
      runBoundaryCheck();
    } else if (cmd.equalsIgnoreCase("a")) {
      portENTER_CRITICAL(&modeLock);
      controlMode = MODE_AUTO;
      manualMask = 0;
      manualStartMs = 0;
      syncAutoBackToBlynk = true;
      portEXIT_CRITICAL(&modeLock);
      Serial.println("Serial mode -> AUTO");
    } else if (cmd.equalsIgnoreCase("o")) {
      portENTER_CRITICAL(&modeLock);
      controlMode = MODE_OFF;
      manualMask = 0;
      manualStartMs = 0;
      portEXIT_CRITICAL(&modeLock);
      Serial.println("Serial mode -> OFF");
    } else if ((cmd.startsWith("m") || cmd.startsWith("M")) && cmd.length() >= 2) {
      const int mval = constrain(cmd.substring(1).toInt(), 0, 15);
      portENTER_CRITICAL(&modeLock);
      controlMode = MODE_MANUAL;
      manualMask = static_cast<uint8_t>(mval);
      manualStartMs = millis();
      portEXIT_CRITICAL(&modeLock);
      Serial.printf("Serial mode -> MANUAL mask=%d (120s timeout)\n", mval);
    }
  }

  unsigned long now = millis(), elapsed = now - lastSample;
  if (elapsed < sampleMs) { delay(1); return; }
  lastSample = now;
  const bool validInterval = elapsed <= sampleMs * 4;
  float cm = distanceCm();
  const bool echoValid = cm > 0.0f;
  const bool closeObject = isCloseTarget(cm);
  if (closeObject) {
    clearSamples = 0;
    if (nearSamples < 2) ++nearSamples;
    if (nearSamples >= 2) {
      if (!occupied) ++vehicles;
      occupied = true;
    }
  } else {
    nearSamples = 0;
    if (clearSamples < 3) ++clearSamples;
    if (clearSamples >= 3) occupied = false;
  }

  const int module = digitalRead(ldrModule);
  const int ambient = bareLdrConnected ? analogRead(ldr) : -1;
  if (!useDigitalLdr && bareLdrConnected && darkAdc >= 0 && brightAdc >= 0 && darkAdc != brightAdc) {
    if (!lightInitialized) {
      const int midpoint = (darkAdc + brightAdc) / 2;
      night = darkAdc < brightAdc ? ambient < midpoint : ambient > midpoint;
      lightInitialized = true;
    }
    if (darkAdc < brightAdc) {
      if (ambient <= darkAdc) night = true;
      if (ambient >= brightAdc) night = false;
    } else {
      if (ambient >= darkAdc) night = true;
      if (ambient <= brightAdc) night = false;
    }
  } else {
    night = module == moduleNightLevel;
  }

  uint8_t activeMode;
  uint8_t activeMask;
  unsigned manualRemS = 0;
  portENTER_CRITICAL(&modeLock);
  if (controlMode == MODE_MANUAL) {
    const unsigned long heldMs = now - manualStartMs;
    if (heldMs >= manualTimeoutMs) {
      controlMode = MODE_AUTO;
      manualMask = 0;
      manualStartMs = 0;
      syncAutoBackToBlynk = true;
    } else {
      manualRemS = static_cast<unsigned>((manualTimeoutMs - heldMs + 999) / 1000);
    }
  }
  activeMode = controlMode;
  activeMask = manualMask;
  portEXIT_CRITICAL(&modeLock);

  int ledPct[4] = {0, 0, 0, 0};
  if (activeMode == MODE_AUTO) {
    const int p = (night && echoValid && closeObject) ? 100 : 0;
    for (int i = 0; i < 4; ++i) ledPct[i] = p;
  } else if (activeMode == MODE_MANUAL) {
    for (int i = 0; i < 4; ++i) ledPct[i] = (activeMask & (1 << i)) ? 100 : 0;
  }
  setLedOutputs(ledPct);

  float iMv = meanMv(currentPin), vMv = meanMv(voltagePin);
  float amps = (iMv - currentZeroMv) * currentAmpsPerMv;
  float volts = vMv * voltageVoltsPerMv + voltageOffset;
  float watts = NAN;
  if (isfinite(amps)) amps = fmaxf(0.0f, amps);
  if (isfinite(volts)) volts = fmaxf(0.0f, volts);
  if (meterBoundaryMatched && isfinite(amps) && isfinite(volts)) {
    watts = amps * volts;
    if (validInterval && isfinite(previousPower)) {
      const double elapsedHours = elapsed / 3600000.0;
      energy += (previousPower + watts) * 0.5 * elapsedHours;
      const bool baselineEligible = !baselineNightOnly || night;
      if (fullBrightnessWatts > 0 && baselineEligible) {
        baseline += fullBrightnessWatts * elapsedHours;
      }
    }
  }
  previousPower = watts;
  const float savedWh = (meterBoundaryMatched && baseline > 0 && isfinite(watts)) ? float(baseline - energy) : NAN;
  const float savings = (meterBoundaryMatched && baseline > 0 && isfinite(watts)) ? float(100.0 * (baseline - energy) / baseline) : NAN;

  Reading r{cm, amps, volts, watts, float(energy), float(baseline), savedWh, savings, ambient, module, night, {ledPct[0], ledPct[1], ledPct[2], ledPct[3]}, activeMode, activeMask, manualRemS, vehicles};
  if (telemetry) xQueueOverwrite(telemetry, &r);

  if (now - lastPrint >= 1000) {
    lastPrint = now;
    Serial.printf("mode=%s mask=%u rem=%us cm=%.1f echo=%d do=%d src=%s night=%d vehicles=%u pwm=[%d,%d,%d,%d] adcI=%.1fmV adcV=%.1fmV V=%.3f A=%.3f W=%.3f Wh=%.5f baseWh=%.5f savedWh=%.5f saved=%.2f%%\n",
                  modeName(activeMode), activeMask, manualRemS, cm, echoValid ? 1 : 0, module, lightSourceName(), night ? 1 : 0, vehicles,
                  ledPct[0], ledPct[1], ledPct[2], ledPct[3], iMv, vMv, volts, amps, watts, float(energy), float(baseline), savedWh, savings);
  }
}

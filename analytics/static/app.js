const state = {
  activeTab: "overview",
  mode: "live",
  replayId: null,
  replayIdx: 0,
  replayTotal: 0,
  replayPlaying: false,
  replayTimer: null,
  eventSource: null,
  latestPayload: null,
  manualOpen: false,
  manualMask: 0,
};

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(iso) {
  if (!iso) return "Awaiting";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.setAttribute("aria-selected", btn.dataset.tab === tabName ? "true" : "false");
  });
  document.querySelectorAll(".view-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.id !== `panel-${tabName}`);
  });
}

function toggleDrawer(open) {
  document.getElementById("diag-backdrop").classList.toggle("hidden", !open);
  document.getElementById("diag-drawer").classList.toggle("hidden", !open);
}

function setupNav() {
  const tabs = Array.from(document.querySelectorAll(".tab-btn"));
  tabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") {
        const next = tabs[(idx + 1) % tabs.length];
        next.focus();
        switchTab(next.dataset.tab);
      } else if (e.key === "ArrowLeft") {
        const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
        prev.focus();
        switchTab(prev.dataset.tab);
      }
    });
  });

  document.querySelectorAll("[data-jump]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.jump));
  });

  document.getElementById("btn-open-diag").addEventListener("click", () => toggleDrawer(true));
  document.getElementById("btn-close-diag").addEventListener("click", () => toggleDrawer(false));
  document.getElementById("diag-backdrop").addEventListener("click", () => toggleDrawer(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") toggleDrawer(false);
  });
}

function renderStreetScene(view, cal) {
  const sky = document.getElementById("scene-sky");
  const celestial = document.getElementById("scene-celestial");
  const targetMarker = document.getElementById("target-marker");
  const targetBox = document.getElementById("target-box");
  const targetLabel = document.getElementById("target-label");
  const noEchoLabel = document.getElementById("no-echo-label");
  const scrim = document.getElementById("scene-offline-scrim");
  const dayNightTag = document.getElementById("scene-daynight-tag");
  const lightLabel = document.getElementById("scene-lighting-label");

  lightLabel.textContent = view.lighting_label;
  lightLabel.className = view.electrical_confirmed ? "tag mint" : "tag cobalt";

  const isDark = view.rules.is_dark;
  if (isDark === true) {
    sky.setAttribute("fill", "url(#sky-night)");
    celestial.setAttribute("fill", "#cbd5e1");
    celestial.setAttribute("opacity", "0.75");
    dayNightTag.textContent = "Night · GPIO35";
    dayNightTag.className = "tag cobalt";
  } else if (isDark === false) {
    sky.setAttribute("fill", "url(#sky-day)");
    celestial.setAttribute("fill", "#fde047");
    celestial.setAttribute("opacity", "0.95");
    dayNightTag.textContent = "Daylight · GPIO35";
    dayNightTag.className = "tag amber";
  } else {
    sky.setAttribute("fill", "url(#sky-night)");
    dayNightTag.textContent = "Day/Night Unknown";
    dayNightTag.className = "tag";
  }

  const ledPcts = view.rules.led_pct || [0, 0, 0, 0];
  const offline = !view.online && view.mode === "live";
  if (offline) {
    scrim.classList.remove("hidden");
    document.getElementById("offline-headline").textContent = view.last_hardware_utc
      ? `Last seen ${Math.round(view.age_s ?? 0)}s ago (${fmtTime(view.last_hardware_utc)})`
      : "Awaiting first reading";
    for (let i = 0; i < 4; i++) {
      document.getElementById(`pool-${i}`).setAttribute("opacity", "0");
      document.getElementById(`bulb-${i}`).setAttribute("fill", "#334155");
    }
  } else {
    scrim.classList.add("hidden");
    for (let i = 0; i < 4; i++) {
      const on = ledPcts[i] === 100;
      document.getElementById(`pool-${i}`).setAttribute("opacity", on ? "1" : "0");
      document.getElementById(`bulb-${i}`).setAttribute("fill", on ? "#fbbf24" : "#334155");
    }
  }

  const distVal = view.metrics.distance.value;
  const echoValid = view.rules.echo_valid === true && distVal !== null && distVal > 0;
  const limitCm = cal.detect_cm || 25.0;
  document.getElementById("scene-limit-label").textContent = `< ${limitCm.toFixed(1)} cm trigger limit`;

  if (echoValid) {
    noEchoLabel.setAttribute("opacity", "0");
    targetMarker.setAttribute("opacity", "1");
    const clamped = Math.max(2, Math.min(limitCm * 2, distVal));
    const x = Math.round(62 + (clamped / limitCm) * 300 - 13);
    targetBox.setAttribute("x", String(x));
    targetBox.setAttribute("fill", distVal < limitCm ? "#f59e0b" : "#3b82f6");
    targetLabel.setAttribute("x", String(x + 13));
    targetLabel.textContent = `${distVal.toFixed(1)} cm`;
  } else {
    targetMarker.setAttribute("opacity", "0");
    noEchoLabel.setAttribute("opacity", view.online || view.mode === "replay" ? "1" : "0");
  }
}

function renderModeControls(view, calibration, poller) {
  const btnAuto = document.getElementById("btn-mode-auto");
  const btnOff = document.getElementById("btn-mode-off");
  const btnManual = document.getElementById("btn-mode-manual");
  const manualPanel = document.getElementById("manual-panel");
  const autoSub = document.getElementById("auto-status-sub");

  const cmd = poller.cmd_state || {};
  const replay = view.mode === "replay";
  const v17Ok = poller.v17_supported === true;
  // Expose only verified controls on main presentation screen
  btnManual.classList.toggle("hidden", !v17Ok);

  const isAuto = view.rules.auto_mode === true && !state.manualOpen;
  const isManual = v17Ok && state.manualOpen && !replay;

  btnAuto.className = isAuto ? "mode-btn active-live" : "mode-btn";
  btnOff.className = (!isAuto && !isManual && view.rules.auto_mode === false) ? "mode-btn active-replay" : "mode-btn";
  btnManual.className = isManual ? "mode-btn active-replay" : "mode-btn";

  btnAuto.disabled = replay;
  btnOff.disabled = replay;
  btnManual.disabled = replay;
  manualPanel.classList.toggle("hidden", !isManual);

  if (replay) {
    autoSub.textContent = "Read-only Replay · live controls disabled";
  } else if (cmd.status && cmd.status !== "idle") {
    autoSub.textContent = `${cmd.status.toUpperCase()}: ${cmd.message}`;
  } else if (!view.online) {
    autoSub.textContent = "ESP32 offline · local Auto rule active";
  } else {
    autoSub.textContent = view.rules.auto_mode
      ? `Confirmed: Auto (< ${(calibration.detect_cm || 25.0).toFixed(1)} cm rule)`
      : "Confirmed: Off (V16 = 0)";
  }

  if (isManual) {
    const expIso = cmd.manual_expires_utc;
    let remText = `${calibration.manual_timeout_s}s timeout → Auto`;
    if (expIso) {
      const rem = Math.max(0, Math.round((new Date(expIso).getTime() - Date.now()) / 1000));
      remText = rem > 0 ? `Auto-return in ${rem}s` : "Expired → returning to Auto";
      if (rem === 0 && cmd.requested_mode === "manual") {
        state.manualOpen = false;
        state.manualMask = 0;
      }
    }
    document.getElementById("manual-timer-label").textContent = remText;
    const disableManualBtns = !v17Ok || !view.online;
    document.getElementById("btn-manual-all-on").disabled = disableManualBtns;
    document.getElementById("btn-manual-all-off").disabled = disableManualBtns;
    document.querySelectorAll(".lamp-btn").forEach((b) => {
      const i = Number(b.dataset.lamp);
      const on = Boolean(state.manualMask & (1 << i));
      b.disabled = disableManualBtns;
      b.className = on ? "btn btn-primary lamp-btn" : "btn lamp-btn";
    });
  }
}

function renderOverview(payload) {
  const { view, calibration, poller, events, operational_comparison: op, collection_progress: prog } = payload;
  renderStreetScene(view, calibration);
  renderModeControls(view, calibration, poller);

  const headline = document.getElementById("decision-headline");
  headline.textContent = view.decision_text;
  headline.className = view.lamps_commanded === true ? "decision-box on" : "decision-box";

  const freshTag = document.getElementById("decision-fresh-tag");
  if (view.mode === "replay") {
    freshTag.textContent = "Replay";
    freshTag.className = "tag amber";
  } else if (view.is_fresh) {
    freshTag.textContent = "Live";
    freshTag.className = "tag mint";
  } else if (view.last_hardware_utc) {
    freshTag.textContent = `Stale (${Math.round(view.age_s ?? 0)}s)`;
    freshTag.className = "tag warn";
  } else {
    freshTag.textContent = "Offline";
    freshTag.className = "tag warn";
  }

  const limitCm = (calibration.detect_cm || 25.0).toFixed(1);
  const cachedSuffix = !view.online && view.mode === "live" && view.last_hardware_utc ? " (cached)" : "";
  document.getElementById("rule-ambient").textContent =
    view.rules.is_dark === null ? "Awaiting reading" : `${view.rules.is_dark ? "Dark" : "Daylight"} (DO=${view.rules.do_raw})${cachedSuffix}`;
  document.getElementById("rule-distance-label").textContent = `Distance (< ${limitCm} cm)`;
  document.getElementById("rule-distance").textContent = view.metrics.distance.display;
  document.getElementById("rule-echo").textContent =
    view.rules.echo_valid === null ? "Awaiting reading" : `${view.rules.echo_valid ? "Valid" : "No valid echo"}${cachedSuffix}`;
  document.getElementById("rule-detections").textContent =
    view.rules.detections === null ? "Awaiting" : `${view.rules.detections}${cachedSuffix}`;

  // Clean, real operational KPI strip (zero NaN/Unvalidated placeholders)
  document.getElementById("strip-distance").textContent = view.metrics.distance.display;
  document.getElementById("strip-distance-sub").textContent = view.rules.within_threshold === true ? "Inside trigger zone" : (view.rules.echo_valid ? "Outside trigger zone" : "Waiting for echo");

  document.getElementById("strip-dark").textContent = `${op.observed_dark_min.toFixed(1)} min`;
  document.getElementById("strip-dark-sub").textContent = `Coverage: ${op.coverage_pct}% · ${prog.total_rows || 0} rows`;

  const avoidedEl = document.getElementById("strip-avoided");
  if (op.avoided_pct !== null) {
    avoidedEl.textContent = `${op.avoided_pct.toFixed(1)}%`;
    avoidedEl.className = "kpi-value mint tabular";
    document.getElementById("strip-avoided-sub").textContent = `${op.commanded_lamp_on_s} vs ${op.always_on_ref_lamp_s} lamp-s`;
  } else {
    avoidedEl.textContent = "Awaiting dark interval";
    avoidedEl.className = "kpi-value muted";
    document.getElementById("strip-avoided-sub").textContent = "Needs >= 2 dark samples";
  }

  const detCount = view.rules.detections ?? (prog.recent_observations?.slice(-1)[0]?.vehicle_count ?? 0);
  document.getElementById("strip-advisory").textContent = `${detCount} detections`;
  document.getElementById("strip-advisory-sub").textContent = view.model_meta ? "ML forecast active" : "Rule-based advisory";

  const tlEl = document.getElementById("event-timeline");
  if (!events || !events.length) {
    tlEl.innerHTML = `<div class="meta-stamp">${view.online ? "Monitoring live stream — transitions will appear here." : "No transitions recorded yet while ESP32 is offline."}</div>`;
  } else {
    tlEl.innerHTML = events.slice(0, 20).map((ev) => {
      const clickable = view.mode === "replay" && ev.idx != null ? `clickable" data-seek-idx="${ev.idx}` : `"`;
      return `<div class="timeline-item ${clickable}">
        <div><strong>${esc(ev.title)}</strong> <span class="meta-stamp">${esc(ev.detail)}</span></div>
        <span class="timeline-time tabular">${esc(fmtTime(ev.timestamp_utc))}</span>
      </div>`;
    }).join("");
    tlEl.querySelectorAll("[data-seek-idx]").forEach((row) => {
      row.addEventListener("click", () => { state.replayIdx = Number(row.dataset.seekIdx); fetchStatus(); });
    });
  }
}

function renderEnergy(payload) {
  const { operational_comparison: op, calibration, benchmarks } = payload;
  document.getElementById("energy-policy-tag").textContent = `${op.source} · Coverage ${op.coverage_pct}%`;

  const kpis = [
    ["Lamp On-Time Avoided", op.avoided_pct !== null ? `${op.avoided_pct.toFixed(1)}%` : "Awaiting dark data", op.avoided_pct !== null ? "mint" : "muted", "Adaptive vs 4-lamp always-on"],
    ["Adaptive Commanded On-Time", `${op.commanded_lamp_on_s.toFixed(0)} lamp-s`, "tabular", "Sum of Lamp 1–4 active seconds"],
    ["4-Lamp Always-On Reference", `${op.always_on_ref_lamp_s.toFixed(0)} lamp-s`, "tabular", `4 × ${op.observed_dark_min.toFixed(1)} min dark`],
    ["Valid Observed Window", `${op.observed_dark_min.toFixed(1)} min dark`, "tabular", `Session: ${op.session_span_min.toFixed(1)} min · Gaps excluded: ${op.excluded_gaps}`],
  ];

  document.getElementById("energy-kpi-grid").innerHTML = kpis.map(([label, val, cls, sub]) => `
    <div class="kpi-item">
      <span class="kpi-label">${esc(label)}</span>
      <span class="kpi-value ${cls}">${esc(val)}</span>
      <span class="meta-stamp">${esc(sub)}</span>
    </div>`).join("");

  // Compact operational bar chart: Always-On Reference vs Commanded Lamp On-Time
  const chartArea = document.getElementById("energy-chart-area");
  if (op.always_on_ref_lamp_s <= 0) {
    chartArea.innerHTML = `<p class="meta-stamp">Collect at least two valid dark samples to plot the always-on vs. adaptive lamp-on comparison bar chart.</p>`;
  } else {
    const maxS = Math.max(1, op.always_on_ref_lamp_s);
    const wRef = Math.round((op.always_on_ref_lamp_s / maxS) * 500);
    const wCmd = Math.round((op.commanded_lamp_on_s / maxS) * 500);
    const whNote = calibration.meter_calibrated && calibration.baseline_calibrated
      ? ""
      : `<p class="meta-stamp" style="margin:8px 0 0;">Electrical Wh comparison &amp; raw ADC diagnostics are in the <strong>Diagnostics</strong> drawer until <code>fullBrightnessWatts</code> and sensor boundaries are bench-verified.</p>`;
    chartArea.innerHTML = `
      <svg class="chart-svg" style="height:135px;" viewBox="0 0 740 125" role="img" aria-label="Lamp on-time avoided comparison bar chart">
        <text x="10" y="34" fill="#94a3b8" font-size="12">Always-On Reference (4 lamps)</text>
        <rect x="215" y="18" width="${wRef}" height="24" rx="5" fill="#334155"/>
        <text x="${222 + wRef}" y="35" fill="#e2e8f0" font-size="12">${op.always_on_ref_lamp_s.toFixed(0)} lamp-s</text>
        <text x="10" y="78" fill="#94a3b8" font-size="12">Adaptive Commanded On-Time</text>
        <rect x="215" y="62" width="${Math.max(4, wCmd)}" height="24" rx="5" fill="#2dd4bf"/>
        <text x="${222 + Math.max(4, wCmd)}" y="79" fill="#5eead4" font-size="12">${op.commanded_lamp_on_s.toFixed(0)} lamp-s (${op.avoided_pct.toFixed(1)}% avoided)</text>
        <text x="10" y="112" fill="#94a3b8" font-size="11">Computed strictly from observed same-session dark intervals (stale/daylight/gaps excluded).</text>
      </svg>${whNote}`;
  }

  const retro = benchmarks.boston_retrofits_2014 || {};
  const boxes = benchmarks.boston_control_box_2014 || {};
  const doe = benchmarks.doe_osti_2569693 || {};
  document.getElementById("benchmarks-table").innerHTML = `
    <table><thead><tr><th>Source</th><th>Scope &amp; Units</th><th>Normalized Benchmark</th></tr></thead>
    <tbody>
      <tr><td>Boston Retrofits (2014, PDDL)</td><td>${esc(retro.rows_clean ?? "—")} municipal lamps (kW, kWh/yr)</td><td class="tabular">${esc(retro.mean_existing_w ?? "—")}W → ${esc(retro.mean_new_led_w ?? "—")}W (${esc(retro.mean_wh_per_lamp_hr_after ?? "—")} Wh/lamp-hr)</td></tr>
      <tr><td>Boston Control Boxes (2014, PDDL)</td><td>${esc(boxes.control_box_sites ?? "—")} metered feeders (kWh/mo)</td><td class="tabular">${esc(boxes.mean_kwh_per_site_day ?? "—")} kWh/site/day</td></tr>
      <tr><td>US DOE / OSTI (10.2172/2569693)</td><td>Adaptive dimming field study</td><td class="tabular">${esc(doe.reported_adaptive_savings_pct ?? "36%–55%")} beyond static LED</td></tr>
    </tbody></table>`;
}

function renderIntelligence(payload) {
  const { view, collection_progress: prog, rule_advisory, operational_comparison: op } = payload;
  const ai = view.ai_status || {};
  const meta = view.model_meta;

  document.getElementById("intel-mode-tag").textContent = meta ? "Trained ML Active" : "Rule-based advisory";
  document.getElementById("intel-mode-tag").className = meta ? "tag mint" : "tag cobalt";
  document.getElementById("intel-advisory-box").textContent = meta ? (ai.v14 || rule_advisory) : rule_advisory;

  const obs = prog.recent_observations || [];
  const totalRows = prog.total_rows || 0;
  const darkRows = obs.filter((o) => o.night === 1).length;
  const totalDelta = obs.reduce((acc, o) => acc + (o.vehicle_delta || 0), 0);

  document.getElementById("intel-kpis").innerHTML = [
    ["Persisted Observations", `${totalRows} rows`, "Since collection start"],
    ["Recent Detection Events", `+${totalDelta} det`, `Across last ${obs.length} snapshots`],
    ["Observed Dark Share", `${darkRows} / ${obs.length} samples`, "Recent logged intervals"],
    ["Last Collection", fmtTime(prog.last_collection_utc), "Scheduled 10-min logger"],
  ].map(([k, v, sub]) => `
    <div class="kpi-item">
      <span class="kpi-label">${esc(k)}</span>
      <span class="kpi-value tabular">${esc(v)}</span>
      <span class="meta-stamp">${esc(sub)}</span>
    </div>`).join("");

  const chartEl = document.getElementById("obs-act-chart");
  const obsEl = document.getElementById("obs-act-body");
  if (!obs.length) {
    chartEl.innerHTML = "";
    obsEl.innerHTML = `<p class="meta-stamp">Collector hasn't saved a sample into <code>telemetry.csv</code> yet.</p>`;
  } else {
    const maxD = Math.max(1, ...obs.map((o) => o.vehicle_delta || 0));
    const barW = Math.max(8, Math.floor(340 / obs.length) - 4);
    const bars = obs.map((o, i) => {
      const d = o.vehicle_delta || 0;
      const h = Math.max(3, Math.round((d / maxD) * 65));
      const x = 10 + i * (barW + 4);
      const fill = o.led1_pct === 100 ? "#f59e0b" : "#3b82f6";
      return `<rect x="${x}" y="${78 - h}" width="${barW}" height="${h}" rx="2" fill="${fill}"><title>${fmtTime(o.timestamp)}: +${d} det</title></rect>`;
    }).join("");
    chartEl.innerHTML = `<svg style="width:100%;height:95px;display:block;" viewBox="0 0 380 95">${bars}<text x="10" y="92" fill="#94a3b8" font-size="10">Observed detection increments (amber = LEDs ON, blue = OFF)</text></svg>`;

    const rows = obs.slice(-6).reverse().map((o) => `
      <tr>
        <td class="tabular">${esc(fmtTime(o.timestamp))}</td>
        <td class="tabular">${o.distance_cm !== null ? `${o.distance_cm.toFixed(1)} cm` : "No echo"}</td>
        <td>${o.night === 1 ? "Dark" : "Day"}</td>
        <td class="tabular">${esc(o.vehicle_count ?? "—")}${o.vehicle_delta != null ? ` (+${o.vehicle_delta})` : ""}</td>
      </tr>`).join("");
    obsEl.innerHTML = `<div class="table-wrap"><table><thead><tr><th>Time</th><th>Distance</th><th>Light</th><th>Detections</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  const resEl = document.getElementById("ml-results-body");
  if (!meta) {
    document.getElementById("model-eval-tag").textContent = `${prog.calendar_span_days || 0}/7d · ${prog.usable_activity_windows || 0}/144 win`;
    resEl.innerHTML = `
      <p class="meta-stamp" style="margin-top:0;">Trained forecasting models require <strong>7 calendar days</strong> and <strong>144 reset-free 10-minute slots</strong> (currently ${esc(prog.calendar_span_days)} days, ${esc(prog.usable_activity_windows)} activity windows, ${esc(prog.usable_energy_windows)} energy windows). Detailed readiness &amp; logs are in <strong>Diagnostics</strong>.</p>
      <div class="kv-list">
        <div class="kv-row"><span class="kv-label">Operational Avoidance (Observed)</span><span class="tabular">${op.avoided_pct !== null ? `${op.avoided_pct.toFixed(1)}% lamp on-time avoided` : "Awaiting dark interval"}</span></div>
        <div class="kv-row"><span class="kv-label">Blynk V14 Status</span><span class="tabular">${esc(ai.v14 || "Pending")}</span></div>
      </div>`;
  } else {
    document.getElementById("model-eval-tag").textContent = `Winner: ${meta.selected_model || meta.selected_activity_model}`;
    document.getElementById("model-eval-tag").className = "tag mint";
    const rows = Object.entries(meta.energy_candidates || {}).map(([name, m]) => `
      <tr><td>${esc(name)}${name === meta.selected_model ? ' <span class="tag mint">Selected</span>' : ""}</td><td class="tabular">${m.MAE.toFixed(4)}</td><td class="tabular">${m.RMSE.toFixed(4)}</td><td class="tabular">${m.R2 !== null ? m.R2.toFixed(3) : "—"}</td></tr>`).join("");
    resEl.innerHTML = `
      <p class="meta-stamp">Next-hour energy: <strong>${esc(ai.v15 ?? "Unavailable")} Wh</strong> · Activity: <strong>${esc(ai.activity_level ?? "—")}</strong> · Freshness: <strong>${esc(ai.freshness)}</strong></p>
      <div class="table-wrap"><table><thead><tr><th>Candidate</th><th>MAE (Wh)</th><th>RMSE (Wh)</th><th>R²</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }
}

function renderDiagnostics(payload) {
  const { poller, diagnostics, calibration, collection_progress: prog } = payload;
  const pTag = document.getElementById("poller-tag");
  pTag.textContent = `${poller.poll_state} (HTTP ${poller.last_http_status ?? "—"})`;
  pTag.className = poller.poll_state === "healthy" ? "tag mint" : "tag warn";

  const rawV3 = diagnostics.raw_pins?.v3;
  const rawV4 = diagnostics.raw_pins?.v4;
  document.getElementById("poller-details").innerHTML = [
    ["Firmware Build (Disk)", calibration.build_id],
    ["Active Rule", `< ${calibration.detect_cm} cm (${calibration.module_night_level}=dark)`],
    ["Manual V17 Pin", poller.v17_supported ? "Available" : "Hidden (HTTP 400 in SMARTSTREETAI)"],
    ["Poll Cadence / Backoff", `${poller.backoff_s} s (OK ${poller.ok_count} / Fail ${poller.fail_count})`],
    ["Last Provider Poll", fmtTime(poller.last_ok_utc)],
    ["Last Value Change", fmtTime(poller.last_value_change_utc)],
    ["Last Error", poller.last_error || "None"],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-label">${esc(k)}</span><span class="tabular">${esc(v)}</span></div>`).join("");

  document.getElementById("diag-elec-tag").textContent = calibration.electrical_status;
  document.getElementById("diag-cal-checklist").innerHTML = [
    ["Nominal Live Pins (Excluded)", `V3=${rawV3 ?? "—"} A, V4=${rawV4 ?? "—"} V (5V-rail mismatch & ACS712 noise unverified)`],
    ["ACS712 Zero / Slope", `zero=${calibration.constants.currentZeroMv ?? "NAN"} mV, slope=${calibration.constants.currentAmpsPerMv ?? "NAN"} A/mV`],
    ["Voltage Divider (GPIO33)", `${calibration.constants.voltageVoltsPerMv ?? "NAN"} V/mV (offset ${calibration.constants.voltageOffset ?? "NAN"})`],
    ["Baseline (baseWh=0)", `fullBrightnessWatts=${calibration.constants.fullBrightnessWatts ?? "NAN"} (required for Wh savings)`],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-label">${esc(k)}</span><span class="tabular" style="text-align:right;max-width:65%;">${esc(v)}</span></div>`).join("");

  document.getElementById("diag-ml-tag").textContent = `${prog.total_rows || 0} rows`;
  document.getElementById("diag-ml-readiness").innerHTML = [
    ["Calendar Span", `${prog.calendar_span_days || 0} / ${prog.min_calendar_days || 7} days`],
    ["Activity Windows", `${prog.usable_activity_windows || 0} / ${prog.min_usable_windows || 144} contiguous slots`],
    ["Calibrated Energy Windows", `${prog.usable_energy_windows || 0} / ${prog.min_usable_windows || 144} contiguous slots`],
    ["Last CSV Row", fmtTime(prog.last_collection_utc)],
  ].map(([k, v]) => `<div class="kv-row"><span class="kv-label">${esc(k)}</span><span class="tabular">${esc(v)}</span></div>`).join("");

  const rec = poller.recording;
  document.getElementById("rec-status-text").textContent = rec.active ? `Recording ${rec.filename} (${rec.samples} samples)` : "Not recording";
  document.getElementById("btn-rec-start").disabled = rec.active || state.mode === "replay";
  document.getElementById("btn-rec-stop").disabled = !rec.active;

  document.getElementById("scheduler-table").innerHTML = `
    <table><thead><tr><th>Job</th><th>Last Run / Exit</th><th>Last Log</th></tr></thead>
    <tbody>${(diagnostics.scheduler || []).map((t) => `<tr><td>${esc(t.name)}</td><td class="tabular">${esc(t.last_run)} (${esc(t.last_result)})</td><td>${esc(t.last_log)}</td></tr>`).join("")}</tbody></table>`;

  const pins = diagnostics.pin_map;
  document.getElementById("pinmap-table").innerHTML = `
    <table><thead><tr><th>Signal</th><th>GPIO / Blynk</th></tr></thead>
    <tbody>
      <tr><td>4 LEDs (PWM)</td><td class="tabular">GPIO ${esc(pins.leds_pwm.join(", "))} · V10–V13</td></tr>
      <tr><td>HC-SR04</td><td class="tabular">TRIG ${esc(pins.ultrasonic_trig)}, ECHO ${esc(pins.ultrasonic_echo)} · V0, V8</td></tr>
      <tr><td>Digital LDR DO</td><td class="tabular">GPIO ${esc(pins.digital_ldr_do)} · V2, V9</td></tr>
      <tr><td>Bare LDR (Retired)</td><td class="tabular">GPIO ${esc(pins.bare_ldr_adc)} · V1 hidden</td></tr>
      <tr><td>ACS712 / Voltage</td><td class="tabular">GPIO ${esc(pins.acs712_current_adc)} (V3) / GPIO ${esc(pins.voltage_sensor_adc)} (V4)</td></tr>
      <tr><td>Mode Controls</td><td class="tabular">V16 (Auto/Off), V17 (Manual optional)</td></tr>
    </tbody></table>`;

  document.getElementById("raw-json").textContent = JSON.stringify({
    online: payload.view.online,
    raw_pins: diagnostics.raw_pins,
    calibration_constants: calibration.constants,
  }, null, 2);
}

function renderReplayControls(payload) {
  const banner = document.getElementById("replay-banner");
  const select = document.getElementById("replay-select");
  const recs = payload.recordings || [];
  if (state.mode !== "replay") {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  const options = recs.length
    ? recs.map((r) => `<option value="${esc(r.id)}">${esc(r.id)} (${r.samples} samples)</option>`).join("")
    : `<option value="">No recorded run saved yet</option>`;
  if (select.dataset.lastCount !== String(recs.length)) {
    select.innerHTML = options;
    select.dataset.lastCount = String(recs.length);
  }
  if (state.replayId && select.value !== state.replayId) select.value = state.replayId;

  const meta = payload.view.replay_meta || {};
  state.replayTotal = meta.total || 0;
  document.getElementById("replay-counter").textContent = meta.total ? `${meta.index + 1} / ${meta.total}` : "0 / 0";
  document.getElementById("replay-title").textContent = meta.is_synthetic_ui_fixture
    ? "INTERNAL UI TEST FIXTURE (NOT EXPERIMENTAL DATA)"
    : "REPLAY · READ-ONLY RECORDED RUN";
  document.getElementById("replay-meta").textContent = meta.sample_timestamp_utc
    ? ` · Sample: ${fmtTime(meta.sample_timestamp_utc)} (${meta.sample_timestamp_utc})`
    : " · Record a real bench run in Diagnostics when ESP32 is online.";
}

function renderAll(payload) {
  state.latestPayload = payload;
  const { view, poller } = payload;

  const connPill = document.getElementById("conn-pill");
  const connText = document.getElementById("conn-text");
  if (state.mode === "replay") {
    connPill.className = "pill degraded";
    connText.textContent = "Replay Mode";
  } else if (poller.poll_state === "rate_limited" || poller.poll_state === "degraded") {
    connPill.className = "pill degraded";
    connText.textContent = poller.poll_state === "rate_limited" ? "Rate-Limited" : "Blynk Degraded";
  } else if (view.online) {
    connPill.className = "pill online";
    connText.textContent = "Device Online";
  } else {
    connPill.className = "pill offline";
    connText.textContent = "Device Offline";
  }

  document.getElementById("last-hw-stamp").textContent = view.last_hardware_utc
    ? `Last sample: ${fmtTime(view.last_hardware_utc)}${view.age_s != null ? ` (${Math.round(view.age_s)}s ago)` : ""}`
    : "Last sample: Awaiting";

  renderReplayControls(payload);
  renderOverview(payload);
  renderEnergy(payload);
  renderIntelligence(payload);
  renderDiagnostics(payload);
}

async function fetchStatus() {
  const qs = new URLSearchParams();
  if (state.mode === "replay") {
    if (state.replayId === "ui_test_fixture") qs.set("fixture", "ui_test");
    else if (state.replayId) qs.set("replay", state.replayId);
    qs.set("idx", String(state.replayIdx));
  }
  const resp = await fetch(`/api/status?${qs.toString()}`, { cache: "no-store" });
  renderAll(await resp.json());
}

function startLiveStream() {
  stopLiveStream();
  if (state.mode !== "live" || !window.EventSource) return;
  state.eventSource = new EventSource("/api/events");
  state.eventSource.onmessage = (evt) => {
    if (state.mode === "live") renderAll(JSON.parse(evt.data));
  };
}

function stopLiveStream() {
  if (state.eventSource) { state.eventSource.close(); state.eventSource = null; }
}

function stopReplayPlayback() {
  state.replayPlaying = false;
  document.getElementById("replay-play").textContent = "Play";
  if (state.replayTimer) { clearInterval(state.replayTimer); state.replayTimer = null; }
}

async function sendModeCommand(mode, mask = 0) {
  if (state.mode !== "live") return;
  await fetch("/api/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, mask }),
  });
  fetchStatus();
}

function setupControls() {
  const btnLive = document.getElementById("btn-mode-live");
  const btnReplay = document.getElementById("btn-mode-replay");

  btnLive.addEventListener("click", () => {
    stopReplayPlayback();
    state.mode = "live";
    btnLive.className = "mode-btn active-live";
    btnReplay.className = "mode-btn";
    fetchStatus();
    startLiveStream();
  });

  btnReplay.addEventListener("click", () => {
    stopLiveStream();
    state.mode = "replay";
    state.manualOpen = false;
    btnLive.className = "mode-btn";
    btnReplay.className = "mode-btn active-replay";
    const recs = state.latestPayload?.recordings || [];
    if (!state.replayId && recs.length) state.replayId = recs[0].id;
    state.replayIdx = 0;
    fetchStatus();
  });

  document.getElementById("replay-select").addEventListener("change", (e) => {
    stopReplayPlayback();
    state.replayId = e.target.value || null;
    state.replayIdx = 0;
    fetchStatus();
  });
  document.getElementById("replay-prev").addEventListener("click", () => {
    if (state.replayTotal > 0) { state.replayIdx = Math.max(0, state.replayIdx - 1); fetchStatus(); }
  });
  document.getElementById("replay-next").addEventListener("click", () => {
    if (state.replayTotal > 0) { state.replayIdx = (state.replayIdx + 1) % state.replayTotal; fetchStatus(); }
  });
  document.getElementById("replay-play").addEventListener("click", () => {
    if (state.replayPlaying) { stopReplayPlayback(); return; }
    if (state.replayTotal <= 1) return;
    state.replayPlaying = true;
    document.getElementById("replay-play").textContent = "Pause";
    state.replayTimer = setInterval(() => { state.replayIdx = (state.replayIdx + 1) % state.replayTotal; fetchStatus(); }, 1200);
  });

  document.getElementById("btn-mode-auto").addEventListener("click", () => {
    state.manualOpen = false;
    state.manualMask = 0;
    sendModeCommand("auto", 0);
  });
  document.getElementById("btn-mode-off").addEventListener("click", () => {
    state.manualOpen = false;
    state.manualMask = 0;
    sendModeCommand("off", 0);
  });
  document.getElementById("btn-mode-manual").addEventListener("click", () => {
    state.manualOpen = true;
    state.manualMask = 0;
    sendModeCommand("manual", 0);
  });
  document.getElementById("btn-manual-all-on").addEventListener("click", () => {
    state.manualMask = 15;
    sendModeCommand("manual", 15);
  });
  document.getElementById("btn-manual-all-off").addEventListener("click", () => {
    state.manualMask = 0;
    sendModeCommand("manual", 0);
  });
  document.querySelectorAll(".lamp-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const bit = 1 << Number(btn.dataset.lamp);
      state.manualMask ^= bit;
      sendModeCommand("manual", state.manualMask);
    });
  });

  document.getElementById("btn-rec-start").addEventListener("click", async () => {
    await fetch("/api/record/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ label: "bench" }) });
    fetchStatus();
  });
  document.getElementById("btn-rec-stop").addEventListener("click", async () => {
    await fetch("/api/record/stop", { method: "POST" });
    fetchStatus();
  });
}

window.addEventListener("DOMContentLoaded", () => {
  setupNav();
  setupControls();
  const params = new URLSearchParams(window.location.search);
  if (params.get("fixture") === "ui_test") {
    state.mode = "replay";
    state.replayId = "ui_test_fixture";
    state.replayIdx = Number(params.get("idx") || "0");
    document.getElementById("btn-mode-live").className = "mode-btn";
    document.getElementById("btn-mode-replay").className = "mode-btn active-replay";
    fetchStatus();
  } else {
    fetchStatus().then(startLiveStream);
  }
});

"""Reproducible download and normalization workflow for external streetlight datasets."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE_DIR = Path(__file__).resolve().parent / "datasets"
RAW_DIR = BASE_DIR / "raw"
CLEAN_DIR = BASE_DIR / "clean"
HEADERS = {"User-Agent": "SMARTSTREET-Research/1.0"}

SOURCES = [
    {
        "id": "boston_control_box_usage_2014",
        "title": "City of Boston — Street Light Control Box, Electric Power Cost & Usage Details",
        "official_url": "https://data.boston.gov/dataset/d7112e58-9531-42fc-9dcc-95c5b03b781b/resource/b056ffa3-9c22-4d01-9c8f-b91dd47f38f3/download/street-light-control-box-electric-power-cost-usage-details.csv",
        "portal_url": "https://data.boston.gov/dataset/street-light-control-box-electric-power-cost-usage-details",
        "license": "Open Data Commons Public Domain Dedication and License (PDDL)",
        "location": "Boston, MA, USA",
        "period": "Feb 2014 – Sep 2014",
        "units": "kWh (monthly metered volume) and USD (cost)",
        "time_resolution": "Monthly per control box site",
        "raw_filename": "boston_streetlight_control_box_usage_2014.csv",
        "reason": "Provides real metered municipal streetlight control-box kWh load profiles across seasonal months.",
        "training_compatible": False,
        "training_exclusion_reason": "Monthly control-box aggregates (multi-fixture AC feeders) are incompatible with 10-min 4-LED DC prototype Wh prediction.",
    },
    {
        "id": "boston_streetlight_retrofits_2014",
        "title": "City of Boston — Street Light Retrofits (2014)",
        "official_url": "https://data.boston.gov/dataset/3967f151-24bc-4669-8871-43434ef2cd41/resource/aa3a03c5-003a-485e-997b-cf483add3ba2/download/street-light-retrofits2014.csv",
        "portal_url": "https://data.boston.gov/dataset/street-light-retrofits-2014",
        "license": "Open Data Commons Public Domain Dedication and License (PDDL)",
        "location": "Boston, MA, USA",
        "period": "2014 retrofit inventory",
        "units": "kW (column labeled Wattage, e.g. 0.192 kW = 192 W), kWh/year, USD/year",
        "time_resolution": "Annualized per fixture (before vs after LED retrofit)",
        "raw_filename": "boston_streetlight_retrofits_2014.csv",
        "reason": "Quantifies per-fixture before/after LED wattage and annual kWh savings across real municipal street lamps.",
        "training_compatible": False,
        "training_exclusion_reason": "Static annual fixture inventory (HPS-to-LED) has no 10-minute presence/traffic time series.",
    },
    {
        "id": "doe_osti_2569693_adaptive_lighting",
        "title": "US DOE / OSTI (VTTI) — Adaptive Lighting for Streets and Residential Areas (DOE-08714)",
        "official_url": "https://www.osti.gov/api/v1/records?osti_id=2569693",
        "portal_url": "https://www.osti.gov/biblio/2569693",
        "pdf_url": "https://www.osti.gov/servlets/purl/2569693",
        "doi": "10.2172/2569693",
        "license": "U.S. Department of Energy / OSTI Public Technical Report",
        "location": "Cambridge, MA & US field testbeds",
        "period": "Published Jun 2025 (DOE-08714)",
        "units": "Percent lifecycle energy reduction (%)",
        "time_resolution": "Field study lifecycle summary (36% end-of-life to 55% initial dimming savings)",
        "raw_filename": "osti_2569693_record.json",
        "reason": "Peer-reviewed DOE adaptive dimming field benchmark (distinguishes LED+dimming control savings from legacy retrofits).",
        "training_compatible": False,
        "training_exclusion_reason": "Summary report metadata/PDF rather than compatible 10-min telemetry time series.",
    },
]


def download_sources(include_pdf=False):
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for src in SOURCES:
        out = RAW_DIR / src["raw_filename"]
        resp = requests.get(src["official_url"], headers=HEADERS, timeout=30)
        resp.raise_for_status()
        out.write_bytes(resp.content)
        src["raw_bytes"] = len(resp.content)
        if include_pdf and "pdf_url" in src:
            pdf_path = RAW_DIR / "osti_2569693_report.pdf"
            pdf_resp = requests.get(src["pdf_url"], headers=HEADERS, timeout=60)
            pdf_resp.raise_for_status()
            pdf_path.write_bytes(pdf_resp.content)
            src["pdf_bytes"] = len(pdf_resp.content)


def normalize_retrofits():
    raw_path = RAW_DIR / "boston_streetlight_retrofits_2014.csv"
    df = pd.read_csv(raw_path, low_memory=False)
    col_map = {
        "Street": "street",
        "District": "district",
        "ExistingWattage": "existing_kw_raw",
        "Type": "existing_type",
        "KWH/YR": "existing_kwh_yr",
        "NewWattage": "new_kw_raw",
        "TYPE1": "new_type",
        "KWH /Yr": "new_kwh_yr",
        "kWh/Yr# Savings": "saved_kwh_yr",
    }
    available = {k: v for k, v in col_map.items() if k in df.columns}
    clean = df[list(available.keys())].rename(columns=available).copy()
    for col in ("existing_kw_raw", "existing_kwh_yr", "new_kw_raw", "new_kwh_yr", "saved_kwh_yr"):
        if col in clean.columns:
            clean[col] = pd.to_numeric(clean[col], errors="coerce")

    clean = clean.dropna(subset=["existing_kw_raw", "new_kw_raw", "existing_kwh_yr", "new_kwh_yr"])
    clean = clean[(clean["existing_kw_raw"] > 0) & (clean["new_kw_raw"] > 0) & (clean["existing_kwh_yr"] > 0)]

    # Raw values < 5 are in kW (e.g. 0.192 = 192 W, 0.043 = 43 W); >= 5 would already be in W.
    clean["existing_w"] = np.where(clean["existing_kw_raw"] < 5.0, clean["existing_kw_raw"] * 1000.0, clean["existing_kw_raw"])
    clean["new_led_w"] = np.where(clean["new_kw_raw"] < 5.0, clean["new_kw_raw"] * 1000.0, clean["new_kw_raw"])

    # Implied annual operating hours from metered/tariff kWh/yr and fixture wattage
    clean["implied_hours_yr"] = (clean["existing_kwh_yr"] * 1000.0) / clean["existing_w"]
    clean = clean[clean["implied_hours_yr"].between(1000, 8760)]
    clean["wh_per_lamp_hr_before"] = (clean["existing_kwh_yr"] * 1000.0) / clean["implied_hours_yr"]
    clean["wh_per_lamp_hr_after"] = (clean["new_kwh_yr"] * 1000.0) / clean["implied_hours_yr"]
    clean["kwh_per_fixture_night_before"] = clean["existing_kwh_yr"] / 365.0
    clean["kwh_per_fixture_night_after"] = clean["new_kwh_yr"] / 365.0
    clean["saved_kwh_yr"] = clean["existing_kwh_yr"] - clean["new_kwh_yr"]
    clean["saved_pct"] = 100.0 * clean["saved_kwh_yr"] / clean["existing_kwh_yr"]

    out_path = CLEAN_DIR / "boston_retrofits_normalized.csv"
    clean.to_csv(out_path, index=False)

    return {
        "rows_clean": int(len(clean)),
        "mean_existing_w": round(float(clean["existing_w"].mean()), 2),
        "mean_new_led_w": round(float(clean["new_led_w"].mean()), 2),
        "mean_wh_per_lamp_hr_before": round(float(clean["wh_per_lamp_hr_before"].mean()), 2),
        "mean_wh_per_lamp_hr_after": round(float(clean["wh_per_lamp_hr_after"].mean()), 2),
        "mean_kwh_per_fixture_night_after": round(float(clean["kwh_per_fixture_night_after"].mean()), 4),
        "mean_saved_pct": round(float(clean["saved_pct"].mean()), 2),
        "total_saved_kwh_yr": round(float(clean["saved_kwh_yr"].sum()), 1),
    }


def normalize_control_boxes():
    raw_path = RAW_DIR / "boston_streetlight_control_box_usage_2014.csv"
    df = pd.read_csv(raw_path)
    months = ["Feb 14", "Mar 14", "Apr 14", "May 14", "Jun 14", "Jul 14", "Aug 14", "Sep 14"]
    days_in_month = {"Feb 14": 28, "Mar 14": 31, "Apr 14": 30, "May 14": 31, "Jun 14": 30, "Jul 14": 31, "Aug 14": 31, "Sep 14": 30}
    vol = df[df["UOM"].astype(str).str.upper() == "KWH"].copy()
    melted = vol.melt(id_vars=["Site", "Type", "Category", "UOM"], value_vars=[m for m in months if m in vol.columns],
                      var_name="month", value_name="kwh")
    melted["kwh"] = pd.to_numeric(melted["kwh"], errors="coerce")
    melted = melted.dropna(subset=["kwh"])
    melted = melted[melted["kwh"] >= 0]
    melted["days"] = melted["month"].map(days_in_month)
    melted["kwh_per_day"] = melted["kwh"] / melted["days"]
    out_path = CLEAN_DIR / "boston_control_box_monthly_normalized.csv"
    melted.to_csv(out_path, index=False)

    return {
        "control_box_sites": int(melted["Site"].nunique()),
        "monthly_observations": int(len(melted)),
        "mean_kwh_per_site_day": round(float(melted["kwh_per_day"].mean()), 2),
        "total_metered_kwh_feb_sep_2014": round(float(melted["kwh"].sum()), 1),
    }


def build_manifest(retro_stats, box_stats):
    osti_path = RAW_DIR / "osti_2569693_record.json"
    osti_data = json.loads(osti_path.read_text(encoding="utf-8"))
    osti_rec = osti_data[0] if isinstance(osti_data, list) and osti_data else osti_data

    summary = {
        "boston_retrofits_2014": retro_stats,
        "boston_control_box_2014": box_stats,
        "doe_osti_2569693": {
            "title": osti_rec.get("title"),
            "doi": osti_rec.get("doi"),
            "publication_date": osti_rec.get("publication_date"),
            "reported_adaptive_savings_pct": "36% (end-of-life) to 55% (initial)",
        },
    }
    (CLEAN_DIR / "benchmark_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    manifest = {"sources": SOURCES, "normalized_summary": summary}
    (BASE_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    md = [
        "# External Streetlight Datasets Manifest",
        "",
        "> Raw files are preserved unmodified in `datasets/raw/`; cleaned/normalized tables are in `datasets/clean/`.",
        "> **Prototype separation rule:** These municipal AC fixtures and DOE field averages are external benchmarks only and are **not** mixed into our 4-LED DC prototype's measured energy or ML training.",
        "",
        "| Source ID | Location | Period | License / Terms | Units & Resolution | Reason Used |",
        "|---|---|---|---|---|---|",
    ]
    for s in SOURCES:
        md.append(
            f"| `{s['id']}` | {s['location']} | {s['period']} | {s['license']} | {s['units']} ({s['time_resolution']}) | {s['reason']} |"
        )
    md.extend([
        "",
        "## Normalized Benchmark Highlights",
        "",
        f"- **Boston Street Light Retrofits (2014):** {retro_stats['rows_clean']} fixtures normalized; mean wattage reduced from **{retro_stats['mean_existing_w']} W** to **{retro_stats['mean_new_led_w']} W LED** (**{retro_stats['mean_wh_per_lamp_hr_after']} Wh/lamp-hr**, **{retro_stats['mean_kwh_per_fixture_night_after']} kWh/fixture-night**, **{retro_stats['mean_saved_pct']}%** fixed-LED retrofit savings).",
        f"- **Boston Control Box Usage (Feb–Sep 2014):** {box_stats['control_box_sites']} metered sites ({box_stats['monthly_observations']} monthly records), averaging **{box_stats['mean_kwh_per_site_day']} kWh/control-box/day** across **{box_stats['total_metered_kwh_feb_sep_2014']} kWh** total metered load.",
        "- **US DOE / OSTI (`10.2172/2569693`):** Adaptive dimming yields **36%–55%** lifecycle energy savings beyond non-dimmed LED schedules.",
    ])
    (BASE_DIR / "MANIFEST.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-pdf", action="store_true", help="Also download the 10.5 MB DOE OSTI PDF report")
    parser.add_argument("--no-download", action="store_true", help="Normalize already-downloaded raw files without re-fetching")
    args = parser.parse_args()
    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    if not args.no_download:
        download_sources(include_pdf=args.with_pdf)
    retro = normalize_retrofits()
    boxes = normalize_control_boxes()
    summary = build_manifest(retro, boxes)
    print(json.dumps(summary, indent=2))

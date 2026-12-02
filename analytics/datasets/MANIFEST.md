# External Streetlight Datasets Manifest

> Raw files are preserved unmodified in `datasets/raw/`; cleaned/normalized tables are in `datasets/clean/`.
> **Prototype separation rule:** These municipal AC fixtures and DOE field averages are external benchmarks only and are **not** mixed into our 4-LED DC prototype's measured energy or ML training.

| Source ID | Location | Period | License / Terms | Units & Resolution | Reason Used |
|---|---|---|---|---|---|
| `boston_control_box_usage_2014` | Boston, MA, USA | Feb 2014 – Sep 2014 | Open Data Commons Public Domain Dedication and License (PDDL) | kWh (monthly metered volume) and USD (cost) (Monthly per control box site) | Provides real metered municipal streetlight control-box kWh load profiles across seasonal months. |
| `boston_streetlight_retrofits_2014` | Boston, MA, USA | 2014 retrofit inventory | Open Data Commons Public Domain Dedication and License (PDDL) | kW (column labeled Wattage, e.g. 0.192 kW = 192 W), kWh/year, USD/year (Annualized per fixture (before vs after LED retrofit)) | Quantifies per-fixture before/after LED wattage and annual kWh savings across real municipal street lamps. |
| `doe_osti_2569693_adaptive_lighting` | Cambridge, MA & US field testbeds | Published Jun 2025 (DOE-08714) | U.S. Department of Energy / OSTI Public Technical Report | Percent lifecycle energy reduction (%) (Field study lifecycle summary (36% end-of-life to 55% initial dimming savings)) | Peer-reviewed DOE adaptive dimming field benchmark (distinguishes LED+dimming control savings from legacy retrofits). |

## Normalized Benchmark Highlights

- **Boston Street Light Retrofits (2014):** 9789 fixtures normalized; mean wattage reduced from **260.04 W** to **62.98 W LED** (**63.0 Wh/lamp-hr**, **0.7247 kWh/fixture-night**, **74.16%** fixed-LED retrofit savings).
- **Boston Control Box Usage (Feb–Sep 2014):** 1381 metered sites (10484 monthly records), averaging **54.38 kWh/control-box/day** across **17166642.0 kWh** total metered load.
- **US DOE / OSTI (`10.2172/2569693`):** Adaptive dimming yields **36%–55%** lifecycle energy savings beyond non-dimmed LED schedules.

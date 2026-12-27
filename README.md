# Last-Mile Ops Analytics: Punjab, Himachal Pradesh, J&K

[![Daily MIS](../../actions/workflows/daily_mis.yml/badge.svg)](../../actions/workflows/daily_mis.yml)

An end-to-end quick-commerce last-mile pipeline: synthetic data, a SQL cleaning layer, SLA and bottleneck KPIs, and an automated Daily MIS. Hub: Jalandhar.

> ## ⚠️ Synthetic Portfolio Data
> **Every record in this project is machine-generated.** It is not Blinkit data, and this project is not affiliated with or endorsed by Blinkit. Store names, riders, orders, weather and payouts are invented. The findings below follow from the rules written into `generate_data.py`, so they show the **analysis method**, not how any real network performs.

## Questions it answers

- Which dark stores are breaching SLA today, and why?
- Is the delay in packing, waiting for a rider, or transit?
- How much do peak hours and bad weather hurt, in the plains versus the hills?
- How productive are rider hours at each store?

## Architecture

```text
 generate_data.py  (seed 42, pandas + numpy)
        |
        v
 data/*.csv   dark_stores | riders | weather_logs | orders | rider_shifts
        |
        v
 +-------------------- DuckDB (same SQL runs on PostgreSQL) --------------------+
 |                                                                              |
 |  01 lm_raw              02 lm_clean                 03 lm_mis                |
 |  tables + indexes  -->  dedupe, fix casing,    -->  P50/P90/P95, root cause, |
 |  (dirty data kept)      flag bad timestamps         weather, rider queue,    |
 |                         fact_orders view            OPRH, top 3 stores       |
 +------------------------------------------------------------------------------+
        |
        v
 generate_mis_report.py  -->  reports/daily_mis_<date>.html + .md
        ^
        |
 GitHub Actions (daily 08:00 IST)  -->  downloadable artifact
```

## Key insights

Sample run: 90 days to **26 Dec 2026**, default settings.

**1. Rider shortage is the biggest cause of SLA breaches.** Rider wait is the main cause in 60% of breaches in Punjab, 77% in HP and 70% in J&K.

**2. Peak hours and severe weather compound each other.**

| Terrain | Condition | Avg rider wait | P90 rider wait | No-rider cancels |
|---|---|---|---|---|
| Plains | Off-peak, normal weather | 1.6 min | 1.6 min | 0.7% |
| Plains | Peak, severe weather | 4.6 min | 13.9 min | 6.7% |
| Hilly | Off-peak, normal weather | 2.0 min | 3.1 min | 2.2% |
| Hilly | Peak, severe weather | 5.0 min | 16.1 min | 21.5% |

**3. Weather roughly triples hill-store breaches.** Breach rate is 16% on clear days against 48–49% in fog, heavy rain or snow.

**4. The plains promise is tighter.** Punjab delivers faster (P90 15.2 min, against 23.4 in HP and 21.0 in J&K) but breaches more often (28%, against 24% and 20%), because its SLA is 10 minutes against 15–18.

**5. Stores flagged on 26 Dec:** Jalandhar Urban Estate (62% breach, fog), Srinagar Rajbagh (56%, heavy rain) and Chandigarh Sector 35 (50%, fog).

**Actions I would test**
- Book more riders into the 7–10 AM and 6–10 PM slots.
- Trigger a rain, fog or snow incentive from the previous day's forecast.
- Show a longer promise time at hill stores on severe-weather days.

## Setup

Tested with Python 3.13; the GitHub workflow uses 3.12.

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python generate_data.py          # writes ./data/*.csv
python generate_mis_report.py    # writes ./reports/daily_mis_<date>.html and .md
```

Other dates:

```bash
python generate_mis_report.py --date 2026-12-20    # earlier day in the same data
python generate_data.py --end-date 2027-03-31      # roll the whole 90-day window
```

PostgreSQL is optional. The load commands are at the top of `sql/01_schema_and_indexes.sql`. That script drops and recreates the `lm_raw`, `lm_clean` and `lm_mis` schemas.

## Repository layout

```text
.
├── .github/workflows/daily_mis.yml
├── sql/
│   ├── 01_schema_and_indexes.sql
│   ├── 02_data_cleaning.sql
│   └── 03_sla_and_bottleneck_kpis.sql
├── generate_data.py
├── generate_mis_report.py
├── requirements.txt
└── README.md
```

## Data quality layer

About 2.5% of order rows are deliberately broken. The raw tables are never edited; clean views handle the problems.

| Injected problem | Rows | Handling |
|---|---|---|
| Duplicate `order_id` | 300 | Keep one with `ROW_NUMBER()` |
| Delivered with no `delivered_ts` | 200 | Flagged, left out of time metrics |
| Delivered before dispatched | 250 | Flagged, left out of time metrics |
| Messy `order_status` | 500 | `LOWER(TRIM())` and remap |
| Messy `city` | 2 | Trim and fix casing |

## KPI definitions

| KPI | Definition |
|---|---|
| Delivery time | Order placed to delivered |
| SLA breach % | Delivery time above the store's `base_sla_mins`, over delivered orders with valid timestamps |
| Primary cause | Stage furthest over budget: packing 2.5 min, rider wait 1.5 min, transit SLA − 4 min |
| Peak | 07:00–09:59 and 18:00–21:59 |
| Severe weather | Heavy rain, snow or fog |
| OPRH | Delivered orders per rider login hour |

## Automation

`.github/workflows/daily_mis.yml` runs every day at 08:00 IST and can also be started by hand from the **Actions** tab. Each run generates a window ending yesterday, builds the report, shows it on the run page and uploads it as an artifact kept for 30 days.

Because the data is synthetic, a new date produces a new simulated history, not an update to the previous day's. GitHub runs schedules only from the default branch, may start them late, and pauses them in public repositories after 60 days without activity.

## Screenshots

Save images in `docs/screenshots/`, then remove the comment markers.

> 📸 **Placeholder 1:** Executive summary and Top 3 stores
<!-- ![Executive summary](docs/screenshots/executive_summary.png) -->

> 📸 **Placeholder 2:** Rider queue and root-cause tables
<!-- ![Rider queue](docs/screenshots/rider_queue.png) -->

> 📸 **Placeholder 3:** A successful GitHub Actions run with its artifact
<!-- ![Actions run](docs/screenshots/actions_run.png) -->

## Assumptions and limitations

- **Supply model:** short booked shift blocks, fewer logins on severe days, and staffing that lags peak demand. The settings are at the top of `generate_data.py`.
- **Queue limit:** an order with no free rider within 20 minutes is cancelled.
- **Low productivity:** 50,000 orders is small for 15 stores over 90 days. Riders average about 70% idle and roughly 1 order per hour, so compare stores with each other only.
- **Weather and stage budgets:** illustrative assumptions, not IMD climatology or an industry standard.
- **Geography:** Chandigarh (a Union Territory) is grouped under Punjab, and Jammu city is classed as hilly.

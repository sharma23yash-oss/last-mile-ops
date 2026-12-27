#!/usr/bin/env python3
"""
generate_data.py - Synthetic quick-commerce last-mile dataset (Punjab, HP, J&K).

All data is SYNTHETIC, built for a portfolio project. It is not real Blinkit data.

Run:     python generate_data.py                          # default window
         python generate_data.py --end-date 2027-03-31    # roll the 90-day window
Output:  ./data/{dark_stores,riders,weather_logs,orders,rider_shifts}.csv
Needs:   pandas, numpy
"""

import argparse
import datetime as dt
import time
from pathlib import Path

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
SEED = 42
END_DATE = "2026-12-26"          # fixed (not "today") so every run is identical
N_DAYS = 90
N_RIDERS = 450
N_ORDERS = 50_000                # final rows in orders.csv, duplicates included
N_SHIFTS = 15_000
OUT_DIR = Path("data")

# Dirty rows in orders.csv (total = 2.5% of rows)
N_DUPLICATES = 300               # 0.6%
N_NULL_DELIVERED = 200           # 0.4%
N_NEGATIVE_TRANSIT = 250         # 0.5%
N_BAD_STATUS = 500               # 1.0%
N_BAD_CITY = 2                   # dark_stores.csv

SEVERE = ["Heavy_Rain", "Snow", "Fog"]
CONDITIONS = np.array(["Clear", "Rain", "Heavy_Rain", "Fog", "Snow"])
PEAK_HOURS = [7, 8, 9, 18, 19, 20, 21]     # 07:00-09:59 and 18:00-21:59
DAY = 86_400
HOUR = 3_600

# --- Rider supply model (assumptions: tune these to change queue pressure) ---
# Shift blocks in clock hours. Full-time riders often book two in a row.
BLOCKS = [(6, 8), (8, 10), (10, 12), (12, 14), (14, 16), (16, 18), (18, 20), (20, 22),
          (22, 24.6)]
BLOCK_DEMAND = np.array([8, 15, 7, 8, 6, 8, 20, 19, 6], float)
SUPPLY_ELASTICITY = 0.45    # below 1 = staffing lags demand, so peaks queue
MIN_RIDERS_PER_BLOCK = 1.5
DOUBLE_BLOCK_SHARE = 0.70   # share of full-time shifts that span two blocks
SEVERE_ATTENDANCE = 0.75    # fewer riders log in on Heavy_Rain / Snow / Fog days
HILLY_STAFFING = 1.35       # longer trips, so hill stores book more shifts
TRIP_OVERHEAD_MIN = 5       # address, handover and re-queue time per drop
MAX_QUEUE_MIN = 20          # cancel as NoRider if no rider frees up within this

# city, locality, state, terrain, base_sla, demand_weight, riders, snow_factor, winter_temp_offset
STORES = [
    ("Jalandhar",   "Model Town",    "Punjab",           "Plains", 10, 1.25, 38, 0.00,  0),
    ("Ludhiana",    "Sarabha Nagar", "Punjab",           "Plains", 10, 1.60, 45, 0.00,  0),
    ("Amritsar",    "Ranjit Avenue", "Punjab",           "Plains", 10, 1.35, 40, 0.00, -1),
    ("Chandigarh",  "Sector 35",     "Punjab",           "Plains", 10, 1.50, 42, 0.00,  0),
    ("Patiala",     "Urban Estate",  "Punjab",           "Plains", 10, 0.90, 30, 0.00,  0),
    ("Shimla",      "Sanjauli",      "Himachal Pradesh", "Hilly",  17, 0.85, 30, 1.00, -10),
    ("Dharamshala", "Kotwali Bazar", "Himachal Pradesh", "Hilly",  16, 0.65, 24, 0.35, -7),
    ("Solan",       "Mall Road",     "Himachal Pradesh", "Hilly",  15, 0.55, 22, 0.20, -6),
    ("Mandi",       "Paddal",        "Himachal Pradesh", "Hilly",  15, 0.50, 20, 0.10, -3),
    ("Jammu",       "Gandhi Nagar",  "Jammu & Kashmir",  "Hilly",  15, 1.20, 38, 0.00,  1),
    ("Srinagar",    "Rajbagh",       "Jammu & Kashmir",  "Hilly",  18, 1.00, 36, 1.00, -12),
    ("Katra",       "Reasi Road",    "Jammu & Kashmir",  "Hilly",  16, 0.55, 30, 0.15, -3),
    ("Udhampur",    "Shiv Nagar",    "Jammu & Kashmir",  "Hilly",  15, 0.45, 28, 0.10, -2),
    # 13 cities but 15 rows required: Jalandhar (hub) and Jammu get a second store
    ("Jalandhar",   "Urban Estate",  "Punjab",           "Plains", 10, 0.80, 15, 0.00,  0),
    ("Jammu",       "Trikuta Nagar", "Jammu & Kashmir",  "Hilly",  15, 0.60, 12, 0.00,  1),
]


def fmt_date(values):
    return pd.to_datetime(values).strftime("%Y-%m-%d")


def build_stores():
    rows = []
    for i, s in enumerate(STORES, 1):
        city, locality, state, terrain, sla, _, n_riders, _, _ = s
        rows.append((f"DS{i:03d}", f"{city} - {locality}", city, state, terrain, sla))
    df = pd.DataFrame(rows, columns=["store_id", "store_name", "city", "state",
                                     "terrain_type", "base_sla_mins"])
    n_riders = np.array([s[6] for s in STORES])
    df["max_riders_capacity"] = n_riders + np.random.randint(2, 11, len(df))
    return df


def build_riders(stores, start):
    counts = np.array([s[6] for s in STORES], dtype=float)
    counts = np.floor(counts / counts.sum() * N_RIDERS).astype(int)
    counts[np.argsort(-counts)[: N_RIDERS - counts.sum()]] += 1

    home = np.repeat(np.arange(len(stores)), counts)
    hilly = (stores["terrain_type"].values == "Hilly")[home]
    join = start - pd.to_timedelta(np.random.randint(1, 730, N_RIDERS), unit="D")
    vehicle = np.where(np.random.rand(N_RIDERS) < np.where(hilly, 0.35, 0.70),
                       "EV_Scooter", "Petrol_Bike")
    employment = np.where(np.random.rand(N_RIDERS) < 0.65, "Full_Time", "Part_Time")
    active = np.random.rand(N_RIDERS) < 0.90
    # Inactive riders left part-way through the window (hidden helper, not exported)
    last_day = np.where(active, N_DAYS - 1, np.random.randint(10, 75, N_RIDERS))

    df = pd.DataFrame({
        "rider_id": [f"R{i:04d}" for i in range(1, N_RIDERS + 1)],
        "home_store_id": stores["store_id"].values[home],
        "join_date": fmt_date(join),
        "vehicle_type": vehicle,
        "employment_type": employment,
        "active_status": np.where(active, "Active", "Inactive"),
    })
    return df, home, last_day


def build_weather(stores, dates):
    n_stores = len(stores)
    month = dates.month.values
    hilly = stores["terrain_type"].values == "Hilly"
    snow_factor = np.array([s[7] for s in STORES])
    temp_off = np.array([s[8] for s in STORES])

    #  month:     (Rain, Heavy, Fog) - illustrative climatology, not IMD data
    plains = {1: (.07, .01, .47), 2: (.09, .01, .25), 3: (.08, .01, .02), 4: (.05, .01, .00),
              5: (.06, .01, .00), 6: (.15, .05, .00), 7: (.28, .15, .00), 8: (.28, .13, .00),
              9: (.17, .05, .00), 10: (.06, .01, .03), 11: (.04, .00, .21), 12: (.07, .01, .47)}
    hills = {1: (.16, .10, .10), 2: (.20, .11, .06), 3: (.22, .10, .02), 4: (.20, .07, .01),
             5: (.20, .07, .00), 6: (.28, .12, .01), 7: (.35, .25, .03), 8: (.35, .23, .03),
             9: (.30, .13, .02), 10: (.18, .06, .04), 11: (.17, .07, .08), 12: (.18, .11, .10)}
    snow_base = {1: .40, 2: .30, 3: .08, 11: .08, 12: .35}
    base_temp = {1: 12, 2: 16, 3: 22, 4: 28, 5: 33, 6: 34, 7: 31, 8: 30,
                 9: 30, 10: 27, 11: 21, 12: 14}

    # Stores in the same region usually share the day's weather
    regions = pd.factorize(stores["state"])[0]
    regional_u = np.random.rand(regions.max() + 1, len(dates))[regions]
    local_u = np.random.rand(n_stores, len(dates))
    u = np.where(np.random.rand(n_stores, len(dates)) < 0.6, regional_u, local_u)

    cond_idx = np.zeros((n_stores, len(dates)), dtype=int)
    for s in range(n_stores):
        for d, m in enumerate(month):
            rain, heavy, fog = (hills if hilly[s] else plains)[m]
            snow = snow_base.get(m, 0.0) * snow_factor[s]
            p = np.array([1 - rain - heavy - fog - snow, rain, heavy, fog, snow])
            cond_idx[s, d] = min(np.searchsorted(p.cumsum(), u[s, d]), 4)

    cond = CONDITIONS[cond_idx].ravel()
    n = cond.size
    temp = (np.array([base_temp[m] for m in month])[None, :] + temp_off[:, None]).ravel()
    temp = temp + np.random.normal(0, 2, n)
    temp = temp - np.select([cond == "Heavy_Rain", cond == "Rain", cond == "Fog"], [3, 2, 2], 0)
    temp = np.where(cond == "Snow", np.random.uniform(-4, 1.5, n), temp)

    rain_mm = np.select(
        [cond == "Rain", cond == "Heavy_Rain"],
        [np.random.uniform(2, 20, n), np.random.uniform(25, 90, n)], 0.0)
    visibility = np.select(
        [cond == "Clear", cond == "Rain", cond == "Heavy_Rain", cond == "Fog", cond == "Snow"],
        [np.random.uniform(6, 10, n), np.random.uniform(3, 6, n), np.random.uniform(0.8, 3, n),
         np.random.uniform(0.1, 1.0, n), np.random.uniform(0.3, 2, n)])

    df = pd.DataFrame({
        "log_date": np.tile(fmt_date(dates), n_stores),
        "store_id": np.repeat(stores["store_id"].values, len(dates)),
        "condition": cond,
        "temp_c": temp.round(1),
        "rain_mm": rain_mm.round(1),
        "visibility_km": visibility.round(1),
    })
    return df, cond.reshape(n_stores, len(dates))


def build_shifts(stores, riders, home, last_day, weather):
    """Exactly N_SHIFTS booked shift blocks. Supply is what creates (or avoids) queues."""
    n_stores = len(STORES)
    by_store = [np.where(home == s)[0] for s in range(n_stores)]
    demand = np.array([s[5] for s in STORES])
    hilly = stores["terrain_type"].values == "Hilly"
    attendance = np.where(np.isin(weather, SEVERE), SEVERE_ATTENDANCE, 1.0)
    weight = (demand * np.where(hilly, HILLY_STAFFING, 1.0))[:, None] * attendance

    quota = (weight / weight.sum() * N_SHIFTS).T.ravel()           # day x store
    per_cell = np.floor(quota).astype(int)
    extra = np.argsort(-(quota - per_cell), kind="stable")[: N_SHIFTS - per_cell.sum()]
    per_cell[extra] += 1
    per_cell = per_cell.reshape(N_DAYS, n_stores)

    target = BLOCK_DEMAND ** SUPPLY_ELASTICITY
    target /= target.sum()
    full = riders["employment_type"].values == "Full_Time"
    n_blocks = len(BLOCKS)
    rows = []   # (rider_idx, store_idx, day, login_sec, logout_sec)
    for d in range(N_DAYS):
        for s in range(n_stores):
            pool = by_store[s][last_day[by_store[s]] >= d]
            k = min(per_cell[d, s], len(pool))
            if k < per_cell[d, s]:
                raise ValueError(f"Store {s} has too few riders on day {d}")
            picked = np.random.choice(pool, k, replace=False)
            double = full[picked] & (np.random.rand(k) < DOUBLE_BLOCK_SHARE)
            short = n_blocks - (k + double.sum())     # stretch shifts to cover the day
            if short > 0:
                double[np.where(~double)[0][:short]] = True
            units = k + double.sum()
            floor = min(MIN_RIDERS_PER_BLOCK, units / n_blocks)
            need = floor + (units - n_blocks * floor) * target
            for r, two in sorted(zip(picked, double), key=lambda x: not x[1]):
                if two:
                    pair = need[:-1] + need[1:] + np.random.rand(n_blocks - 1) * 0.01
                    first = int(np.argmax(pair))
                    last = first + 1
                else:
                    first = last = int(np.argmax(need + np.random.rand(n_blocks) * 0.01))
                need[first:last + 1] -= 1
                base = d * DAY
                rows.append((r, s, d,
                             base + int(BLOCKS[first][0] * HOUR) - np.random.randint(60, 900),
                             base + int(BLOCKS[last][1] * HOUR) + np.random.randint(60, 600)))
    return np.array(rows, dtype=np.int64)


def build_orders(stores, riders, shifts, weather):
    n = N_ORDERS - N_DUPLICATES
    n_stores = len(stores)
    hilly_store = stores["terrain_type"].values == "Hilly"
    sla = stores["base_sla_mins"].values.astype(float)

    # --- when and where ---------------------------------------------------
    demand = np.array([s[5] for s in STORES])
    store = np.random.choice(n_stores, n, p=demand / demand.sum())
    dates = pd.date_range(end=END_DATE, periods=N_DAYS)
    day_w = np.where(dates.dayofweek >= 5, 1.25, 1.0)
    day = np.random.choice(N_DAYS, n, p=day_w / day_w.sum())
    hours = np.arange(6, 24)
    #        6  7  8  9 10 11 12 13 14 15 16 17 18  19  20  21 22 23
    hour_w = np.array([2, 6, 8, 7, 4, 3, 4, 4, 3, 3, 3, 5, 9, 11, 11, 8, 4, 2], float)
    hour = np.random.choice(hours, n, p=hour_w / hour_w.sum())
    placed = day * DAY + hour * HOUR + np.random.randint(0, HOUR, n)

    peak = np.isin(hour, PEAK_HOURS)
    cond = weather[store, day]
    severe = np.isin(cond, SEVERE)
    hilly = hilly_store[store]

    # --- basket -----------------------------------------------------------
    items = np.minimum(1 + np.random.negative_binomial(2, 0.29, n), 40)
    value = np.round(items * np.random.lognormal(np.log(72), 0.40, n) + 20, 0).astype(int)

    # --- packing: slower at peak and for large baskets ---------------------
    pack_min = (1.1 + 0.09 * items) * np.random.lognormal(0, 0.20, n)
    pack_min *= np.where(peak, 1.35, 1.0) * np.where(items > 12, 1.40, 1.0)
    packed = placed + np.maximum((pack_min * 60).astype(int), 45)

    # --- transit: hilly + severe weather is 25-60% slower ------------------
    transit_min = sla[store] * 0.50 * np.random.lognormal(0, 0.22, n)
    mult = np.ones(n)
    mult = np.where(hilly & severe, np.random.uniform(1.25, 1.60, n), mult)
    mult = np.where(~hilly & severe, np.random.uniform(1.05, 1.15, n), mult)   # mild on plains
    mult = np.where(cond == "Rain", mult * 1.08, mult)
    transit = (transit_min * mult * 60).astype(int)

    # --- cancellations ----------------------------------------------------
    p_stock = 0.022 + 0.012 * peak + 0.010 * (items > 12)
    # Rider rejections only; shortages are added by the queue below
    p_rider = 0.005 + 0.002 * peak + np.select(
        [hilly & severe, ~hilly & severe], [0.030, 0.006], 0.0)
    roll = np.random.rand(n)
    status = np.full(n, "Delivered", dtype=object)
    status[roll < p_stock] = "Cancelled_Stockout"
    status[(roll >= p_stock) & (roll < p_stock + p_rider)] = "Cancelled_NoRider"

    reason = np.full(n, None, dtype=object)
    stock_idx = np.where(status == "Cancelled_Stockout")[0]
    reason[stock_idx] = np.random.choice(
        ["Item unavailable at picking", "Inventory sync mismatch", "Damaged or expired stock"],
        len(stock_idx), p=[.6, .25, .15])
    weather_reason = {"Heavy_Rain": "Rider rejected - heavy rain",
                      "Snow": "Rider rejected - snow or icy road",
                      "Fog": "Rider rejected - low visibility"}
    for i in np.where(status == "Cancelled_NoRider")[0]:
        reason[i] = (weather_reason[cond[i]] if severe[i] and np.random.rand() < 0.75
                     else "No rider available in zone")

    # --- rider assignment: on shift at the same store, one order at a time -
    cells = {}
    for k, (r, s, d, login, logout) in enumerate(shifts):
        cells.setdefault((s, d), []).append(k)
    login, logout = shifts[:, 3].tolist(), shifts[:, 4].tolist()
    free_at = login.copy()
    busy = np.zeros(len(shifts), dtype=np.int64)

    dispatch = packed + np.random.randint(20, 100, n)     # handover buffer
    delivered = np.zeros(n, dtype=np.int64)
    rider_idx = np.full(n, -1)
    pick = np.random.rand(n)
    for i in np.argsort(dispatch, kind="stable"):
        if status[i] != "Delivered":
            continue
        t = int(dispatch[i])
        cands = cells[(store[i], day[i])]
        free = [k for k in cands if free_at[k] <= t <= logout[k]]
        if free:
            k = free[int(pick[i] * len(free))]
        else:   # everyone is busy: queue for the first rider back
            waits = [(max(free_at[k], t), k) for k in cands
                     if t <= max(free_at[k], t) <= min(logout[k], t + MAX_QUEUE_MIN * 60)]
            if not waits:
                status[i] = "Cancelled_NoRider"
                reason[i] = "No rider available in zone"
                continue
            t, k = min(waits)
        dispatch[i] = t
        delivered[i] = t + transit[i]
        trip = int(transit[i] * 2) + TRIP_OVERHEAD_MIN * 60   # out, handover, back
        free_at[k] = t + trip
        busy[k] += trip
        rider_idx[i] = shifts[k, 0]

    ok = status == "Delivered"
    no_stock = status == "Cancelled_Stockout"
    df = pd.DataFrame({
        "store_id": stores["store_id"].values[store],
        "rider_id": np.where(ok, riders["rider_id"].values[rider_idx], None),
        "order_placed_ts": placed.astype(float),
        "packed_ts": np.where(no_stock, np.nan, packed),
        "dispatched_ts": np.where(ok, dispatch, np.nan),
        "delivered_ts": np.where(ok, delivered, np.nan),
        "order_value_inr": value,
        "item_count": items,
        "order_status": status,
        "cancellation_reason": reason,
    })
    df = df.sort_values("order_placed_ts", kind="stable").reset_index(drop=True)
    df.insert(0, "order_id", [f"ORD{i:06d}" for i in range(1, n + 1)])
    return df, busy


def inject_dirty_data(orders, stores):
    """Each anomaly hits a different row, so the printed counts match SQL exactly."""
    delivered_rows = np.where(orders["order_status"] == "Delivered")[0]
    picked = np.random.choice(delivered_rows, N_NULL_DELIVERED + N_NEGATIVE_TRANSIT, replace=False)
    null_rows, neg_rows = picked[:N_NULL_DELIVERED], picked[N_NULL_DELIVERED:]

    orders.loc[null_rows, "delivered_ts"] = np.nan
    orders.loc[neg_rows, "delivered_ts"] = (
        orders.loc[neg_rows, "dispatched_ts"].values
        - np.random.randint(60, 1800, N_NEGATIVE_TRANSIT))

    remaining = np.setdiff1d(np.arange(len(orders)), picked)
    case_rows = np.random.choice(remaining, N_BAD_STATUS, replace=False)
    variants = [str.upper, str.lower, lambda s: s.lower() + " ",
                lambda s: " " + s, lambda s: s + " "]
    choice = np.random.randint(0, len(variants), N_BAD_STATUS)
    orders.loc[case_rows, "order_status"] = [
        variants[c](s) for c, s in zip(choice, orders.loc[case_rows, "order_status"])]

    clean = np.setdiff1d(remaining, case_rows)
    dup_rows = np.random.choice(clean, N_DUPLICATES, replace=False)
    orders = pd.concat([orders, orders.loc[dup_rows]])
    orders = orders.sort_values("order_id", kind="stable").reset_index(drop=True)

    stores.loc[[0, 1], "city"] = [" jalandhar", "LUDHIANA "]
    return orders, stores


def build_shift_table(shifts, busy, riders, stores, weather, start):
    r, s, d, login, logout = shifts.T
    n = len(shifts)
    hours = (logout - login) / HOUR
    idle = np.maximum((logout - login - busy) // 60, 0).astype(int)

    full = (riders["employment_type"].values == "Full_Time")[r]
    base = np.round(hours * np.where(full, 78, 70)).astype(int)
    severe = np.isin(weather[s, d], SEVERE)
    hilly = (stores["terrain_type"].values == "Hilly")[s]
    start_s, end_s = login - d * DAY, logout - d * DAY
    overlap = sum(np.clip(np.minimum(end_s, hi * HOUR) - np.maximum(start_s, lo * HOUR), 0, None)
                  for lo, hi in ((7, 10), (18, 22)))
    surge = np.where(overlap >= HOUR, np.random.randint(30, 61, n), 0)
    surge += np.where(severe, np.where(hilly, np.random.randint(80, 151, n),
                                       np.random.randint(30, 71, n)), 0)

    df = pd.DataFrame({
        "rider_id": riders["rider_id"].values[r],
        "store_id": stores["store_id"].values[s],
        "shift_date": fmt_date(start + pd.to_timedelta(d, unit="D")),
        "login_ts": start + pd.to_timedelta(login, unit="s"),
        "logout_ts": start + pd.to_timedelta(logout, unit="s"),
        "idle_minutes": idle,
        "base_payout_inr": base,
        "surge_bonus_inr": surge,
    })
    df = df.sort_values(["login_ts", "store_id", "rider_id"]).reset_index(drop=True)
    df.insert(0, "shift_id", [f"SH{i:06d}" for i in range(1, n + 1)])
    return df


def main():
    global END_DATE
    ap = argparse.ArgumentParser(description="Generate the synthetic last-mile dataset.")
    ap.add_argument("--end-date", type=dt.date.fromisoformat,
                    help=f"last day of the {N_DAYS}-day window (default {END_DATE})")
    args = ap.parse_args()
    if args.end_date:
        END_DATE = args.end_date.isoformat()
    t0 = time.time()
    np.random.seed(SEED)
    OUT_DIR.mkdir(exist_ok=True)

    dates = pd.date_range(end=END_DATE, periods=N_DAYS)
    start = dates[0]

    stores = build_stores()
    riders, home, last_day = build_riders(stores, start)
    weather_df, weather = build_weather(stores, dates)
    shifts = build_shifts(stores, riders, home, last_day, weather)
    orders, busy = build_orders(stores, riders, shifts, weather)
    orders, stores = inject_dirty_data(orders, stores)
    shift_df = build_shift_table(shifts, busy, riders, stores, weather, start)

    for col in ["order_placed_ts", "packed_ts", "dispatched_ts", "delivered_ts"]:
        orders[col] = start + pd.to_timedelta(orders[col], unit="s")

    tables = {"dark_stores": stores, "riders": riders, "weather_logs": weather_df,
              "orders": orders, "rider_shifts": shift_df}
    for name, df in tables.items():
        df.to_csv(OUT_DIR / f"{name}.csv", index=False, date_format="%Y-%m-%d %H:%M:%S")

    print(f"\nWindow: {start:%Y-%m-%d} to {END_DATE}  |  seed={SEED}")
    print("\nROW COUNTS")
    for name, df in tables.items():
        print(f"  {name + '.csv':<22}{len(df):>8,}")

    print("\nINJECTED ANOMALIES")
    anomalies = [
        ("orders", "Duplicate order_id rows (exact copies)", N_DUPLICATES),
        ("orders", "Delivered with NULL delivered_ts", N_NULL_DELIVERED),
        ("orders", "Negative transit time", N_NEGATIVE_TRANSIT),
        ("orders", "Dirty order_status casing/spaces", N_BAD_STATUS),
        ("dark_stores", "Dirty city casing/spaces", N_BAD_CITY),
    ]
    for table, label, count in anomalies:
        share = count / len(tables[table])
        print(f"  {table:<13}{label:<42}{count:>5,}  ({share:.1%})")
    total = N_DUPLICATES + N_NULL_DELIVERED + N_NEGATIVE_TRANSIT + N_BAD_STATUS
    print(f"  Total dirty rows in orders: {total:,} ({total / N_ORDERS:.1%})")
    print(f"\nDone in {time.time() - t0:.1f}s -> {OUT_DIR.resolve()}")


if __name__ == "__main__":
    main()

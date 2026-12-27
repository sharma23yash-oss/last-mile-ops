-- =====================================================================
-- 03_sla_and_bottleneck_kpis.sql
-- KPI views built on lm_clean. Runs unchanged on PostgreSQL and DuckDB.
--
-- SLA breach  = order placed -> delivered takes longer than base_sla_mins.
-- Breach %    = breaches / delivered orders with a usable timestamp.
-- =====================================================================

-- 1. P50 / P90 / P95 delivery time by state and terrain --------------------
CREATE VIEW lm_mis.delivery_percentiles AS
WITH agg AS (
    SELECT state,
           terrain_type,
           COUNT(*) AS delivered_orders,
           PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY delivery_mins) AS p50,
           PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY delivery_mins) AS p90,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY delivery_mins) AS p95,
           100.0 * AVG(is_sla_breach) AS breach_pct
    FROM lm_clean.fact_orders
    WHERE is_sla_breach IS NOT NULL
    GROUP BY state, terrain_type
)
SELECT state,
       terrain_type,
       delivered_orders,
       ROUND(CAST(p50 AS DECIMAL(10,4)), 1)        AS p50_mins,
       ROUND(CAST(p90 AS DECIMAL(10,4)), 1)        AS p90_mins,
       ROUND(CAST(p95 AS DECIMAL(10,4)), 1)        AS p95_mins,
       ROUND(CAST(breach_pct AS DECIMAL(10,4)), 1) AS breach_pct,
       RANK() OVER (ORDER BY p90 DESC)             AS p90_rank
FROM agg;

-- 2. Root cause of each breach: packing vs rider wait vs transit -----------
-- Primary cause = the stage that overshoots its budget by the most.
-- Compared in whole seconds so ties resolve the same way on every engine
-- (tie order: transit, then packing, then rider wait).
CREATE VIEW lm_mis.breach_attribution AS
WITH excess AS (
    SELECT order_id, order_date, store_id, state, terrain_type,
           GREATEST(ROUND(pack_mins * 60) - pack_budget * 60, 0)       AS pack_excess_secs,
           GREATEST(ROUND(rider_wait_mins * 60) - wait_budget * 60, 0) AS wait_excess_secs,
           GREATEST(ROUND(transit_mins * 60) - transit_budget * 60, 0) AS transit_excess_secs
    FROM lm_clean.fact_orders
    WHERE is_sla_breach = 1
)
SELECT e.*,
       CASE WHEN transit_excess_secs >= pack_excess_secs
             AND transit_excess_secs >= wait_excess_secs THEN 'Last-mile transit'
            WHEN pack_excess_secs >= wait_excess_secs    THEN 'Dark-store packing'
            ELSE 'Rider wait'
       END AS primary_cause
FROM excess e;

CREATE VIEW lm_mis.root_cause_split AS
WITH counts AS (
    SELECT state, terrain_type, primary_cause,
           COUNT(*) AS breaches,
           AVG(pack_excess_secs) / 60.0 AS pack_excess,
           AVG(wait_excess_secs) / 60.0 AS wait_excess,
           AVG(transit_excess_secs) / 60.0 AS transit_excess
    FROM lm_mis.breach_attribution
    GROUP BY state, terrain_type, primary_cause
)
SELECT state,
       terrain_type,
       primary_cause,
       breaches,
       ROUND(CAST(100.0 * breaches
             / SUM(breaches) OVER (PARTITION BY state, terrain_type)
             AS DECIMAL(10,4)), 1)                      AS share_pct,
       ROUND(CAST(pack_excess AS DECIMAL(10,4)), 2)     AS avg_pack_excess_mins,
       ROUND(CAST(wait_excess AS DECIMAL(10,4)), 2)     AS avg_wait_excess_mins,
       ROUND(CAST(transit_excess AS DECIMAL(10,4)), 2)  AS avg_transit_excess_mins,
       RANK() OVER (PARTITION BY state, terrain_type ORDER BY breaches DESC) AS cause_rank
FROM counts;

-- 3. Weather impact on SLA breach % ----------------------------------------
CREATE VIEW lm_mis.weather_impact AS
WITH agg AS (
    SELECT terrain_type,
           weather,
           COUNT(*)           AS total_orders,
           COUNT(is_sla_breach) AS measured_orders,
           100.0 * AVG(is_sla_breach) AS breach_pct,
           AVG(transit_mins)  AS avg_transit_mins,
           100.0 * SUM(CASE WHEN order_status = 'Cancelled_NoRider' THEN 1 ELSE 0 END)
                 / COUNT(*)   AS norider_cancel_pct
    FROM lm_clean.fact_orders
    GROUP BY terrain_type, weather
),
compared AS (
    SELECT a.*,
           breach_pct - MAX(CASE WHEN weather = 'Clear' THEN breach_pct END)
                        OVER (PARTITION BY terrain_type) AS uplift_pts
    FROM agg a
)
SELECT terrain_type,
       weather,
       total_orders,
       ROUND(CAST(breach_pct AS DECIMAL(10,4)), 1)         AS breach_pct,
       ROUND(CAST(uplift_pts AS DECIMAL(10,4)), 1)         AS uplift_vs_clear_pts,
       ROUND(CAST(avg_transit_mins AS DECIMAL(10,4)), 1)   AS avg_transit_mins,
       ROUND(CAST(norider_cancel_pct AS DECIMAL(10,4)), 1) AS norider_cancel_pct
FROM compared;

-- 4. OPRH and idle time by dark store (period to date) ----------------------
CREATE VIEW lm_mis.store_productivity AS
WITH hours AS (
    SELECT store_id,
           SUM(shift_mins) / 60.0 AS rider_hours,
           SUM(idle_minutes)      AS idle_mins,
           SUM(shift_mins)        AS shift_mins
    FROM lm_clean.rider_shifts
    GROUP BY store_id
),
drops AS (
    SELECT store_id, COUNT(*) AS delivered_orders
    FROM lm_clean.fact_orders
    WHERE order_status = 'Delivered'
    GROUP BY store_id
),
joined AS (
    SELECT d.store_id, d.store_name, d.terrain_type,
           dr.delivered_orders,
           h.rider_hours,
           dr.delivered_orders / h.rider_hours   AS oprh,
           100.0 * h.idle_mins / h.shift_mins    AS idle_pct
    FROM lm_clean.dark_stores d
    JOIN hours h  ON h.store_id = d.store_id
    JOIN drops dr ON dr.store_id = d.store_id
)
SELECT store_id,
       store_name,
       terrain_type,
       delivered_orders,
       ROUND(CAST(rider_hours AS DECIMAL(12,4)), 0) AS rider_hours,
       ROUND(CAST(oprh AS DECIMAL(10,4)), 2)        AS oprh,
       ROUND(CAST(idle_pct AS DECIMAL(10,4)), 1)    AS idle_pct,
       RANK() OVER (ORDER BY oprh DESC)             AS oprh_rank
FROM joined;

-- 5. Store x day scorecard -------------------------------------------------
CREATE VIEW lm_mis.store_daily AS
WITH agg AS (
    SELECT order_date, store_id, store_name, state, terrain_type,
           MAX(weather)         AS weather,
           COUNT(*)             AS total_orders,
           COUNT(is_sla_breach) AS measured_orders,
           SUM(is_sla_breach)   AS breaches,
           100.0 * AVG(is_sla_breach) AS breach_pct,
           PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY delivery_mins) AS p90_mins,
           SUM(CASE WHEN order_status = 'Cancelled_NoRider' THEN 1 ELSE 0 END)  AS norider_cancels,
           SUM(CASE WHEN order_status = 'Cancelled_Stockout' THEN 1 ELSE 0 END) AS stockout_cancels
    FROM lm_clean.fact_orders
    GROUP BY order_date, store_id, store_name, state, terrain_type
)
SELECT a.*,
       LAG(breach_pct) OVER (PARTITION BY store_id ORDER BY order_date) AS prev_day_breach_pct,
       AVG(breach_pct) OVER (PARTITION BY store_id ORDER BY order_date
                             ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS breach_pct_7d_avg,
       RANK() OVER (PARTITION BY order_date
                    ORDER BY breach_pct DESC NULLS LAST, breaches DESC, store_id) AS breach_rank
FROM agg a;

-- 6. Top 3 breaching dark stores on the report date -------------------------
CREATE VIEW lm_mis.top_breaching_stores AS
WITH causes AS (
    SELECT store_id, order_date, primary_cause,
           ROW_NUMBER() OVER (PARTITION BY store_id, order_date
                              ORDER BY COUNT(*) DESC, primary_cause) AS rn
    FROM lm_mis.breach_attribution
    GROUP BY store_id, order_date, primary_cause
)
SELECT s.breach_rank, s.store_id, s.store_name, s.weather,
       s.total_orders, s.breaches,
       ROUND(CAST(s.breach_pct AS DECIMAL(10,4)), 1)          AS breach_pct,
       ROUND(CAST(s.prev_day_breach_pct AS DECIMAL(10,4)), 1) AS prev_day_breach_pct,
       ROUND(CAST(s.breach_pct_7d_avg AS DECIMAL(10,4)), 1)   AS breach_pct_7d_avg,
       ROUND(CAST(s.p90_mins AS DECIMAL(10,4)), 1)            AS p90_mins,
       s.norider_cancels,
       c.primary_cause
FROM lm_mis.store_daily s
LEFT JOIN causes c
       ON c.store_id = s.store_id AND c.order_date = s.order_date AND c.rn = 1
WHERE s.order_date = (SELECT as_of_date FROM lm_clean.as_of)
  AND s.breach_rank <= 3;

-- 7. Chronic breachers: does a bad day get followed by another bad day? -----
-- Bad day = store breach % at least 10 points above the network that day.
CREATE VIEW lm_mis.breach_persistence AS
WITH network AS (
    SELECT order_date, 100.0 * AVG(is_sla_breach) AS network_breach_pct
    FROM lm_clean.fact_orders
    GROUP BY order_date
),
marked AS (
    SELECT s.store_id, s.store_name, s.order_date,
           CASE WHEN s.breach_pct >= n.network_breach_pct + 10 THEN 1 ELSE 0 END AS bad_day
    FROM lm_mis.store_daily s
    JOIN network n ON n.order_date = s.order_date
),
paired AS (
    SELECT m.*,
           LEAD(bad_day) OVER (PARTITION BY store_id ORDER BY order_date) AS next_day_bad
    FROM marked m
)
SELECT store_id,
       store_name,
       SUM(bad_day) AS bad_days,
       ROUND(CAST(100.0 * SUM(CASE WHEN bad_day = 1 THEN next_day_bad ELSE 0 END)
             / NULLIF(SUM(CASE WHEN bad_day = 1 AND next_day_bad IS NOT NULL
                               THEN 1 ELSE 0 END), 0) AS DECIMAL(10,4)), 1) AS repeat_next_day_pct,
       RANK() OVER (ORDER BY SUM(bad_day) DESC) AS chronic_rank
FROM paired
GROUP BY store_id, store_name;

-- 8. Network headline by day with day-on-day and week-on-week change --------
CREATE VIEW lm_mis.network_daily AS
WITH agg AS (
    SELECT order_date,
           COUNT(*) AS total_orders,
           SUM(CASE WHEN order_status = 'Delivered' THEN 1 ELSE 0 END) AS delivered_orders,
           100.0 * AVG(is_sla_breach) AS breach_pct,
           PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY delivery_mins) AS p90_mins,
           100.0 * SUM(CASE WHEN order_status <> 'Delivered' THEN 1 ELSE 0 END)
                 / COUNT(*) AS cancel_pct
    FROM lm_clean.fact_orders
    GROUP BY order_date
)
SELECT a.*,
       LAG(total_orders)  OVER (ORDER BY order_date)    AS prev_day_orders,
       LAG(breach_pct)    OVER (ORDER BY order_date)    AS prev_day_breach_pct,
       LAG(p90_mins)      OVER (ORDER BY order_date)    AS prev_day_p90_mins,
       LAG(cancel_pct)    OVER (ORDER BY order_date)    AS prev_day_cancel_pct,
       LAG(total_orders, 7) OVER (ORDER BY order_date)  AS week_ago_orders,
       LAG(breach_pct, 7)   OVER (ORDER BY order_date)  AS week_ago_breach_pct,
       LAG(p90_mins, 7)     OVER (ORDER BY order_date)  AS week_ago_p90_mins,
       LAG(cancel_pct, 7)   OVER (ORDER BY order_date)  AS week_ago_cancel_pct
FROM agg a;

-- 9. Rider queue and shortage: peak hours and severe weather ------------------
-- Peak = 07:00-09:59 and 18:00-21:59. Severe = Heavy_Rain, Snow or Fog.
CREATE VIEW lm_mis.rider_queue AS
WITH tagged AS (
    SELECT terrain_type,
           CASE WHEN EXTRACT(HOUR FROM order_placed_ts) IN (7, 8, 9, 18, 19, 20, 21)
                THEN 'Peak' ELSE 'Off-peak' END AS hour_band,
           CASE WHEN weather IN ('Heavy_Rain', 'Snow', 'Fog')
                THEN 'Severe' ELSE 'Normal' END AS weather_band,
           rider_wait_mins,
           order_status
    FROM lm_clean.fact_orders
),
agg AS (
    SELECT terrain_type, hour_band, weather_band,
           COUNT(*) AS total_orders,
           AVG(CASE WHEN order_status = 'Delivered' THEN rider_wait_mins END) AS avg_wait,
           PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY
               CASE WHEN order_status = 'Delivered' THEN rider_wait_mins END) AS p90_wait,
           100.0 * SUM(CASE WHEN order_status = 'Cancelled_NoRider' THEN 1 ELSE 0 END)
                 / COUNT(*) AS norider_pct
    FROM tagged
    GROUP BY terrain_type, hour_band, weather_band
)
SELECT terrain_type, hour_band, weather_band, total_orders,
       ROUND(CAST(avg_wait AS DECIMAL(10,4)), 1)    AS avg_wait_mins,
       ROUND(CAST(p90_wait AS DECIMAL(10,4)), 1)    AS p90_wait_mins,
       ROUND(CAST(norider_pct AS DECIMAL(10,4)), 1) AS norider_cancel_pct
FROM agg;

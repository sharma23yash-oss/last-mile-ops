-- =====================================================================
-- 02_data_cleaning.sql
-- Clean views over the raw layer. Raw data is never updated or deleted.
-- Runs unchanged on PostgreSQL and DuckDB.
-- =====================================================================

CREATE VIEW lm_clean.as_of AS
SELECT COALESCE(
           (SELECT MAX(as_of_date) FROM lm_raw.report_params),
           (SELECT CAST(MAX(order_placed_ts) AS DATE) FROM lm_raw.orders)
       ) AS as_of_date;

-- Fix casing and stray spaces in city (all city names here are single words)
CREATE VIEW lm_clean.dark_stores AS
SELECT store_id,
       store_name,
       UPPER(SUBSTR(TRIM(city), 1, 1)) || LOWER(SUBSTR(TRIM(city), 2)) AS city,
       state,
       terrain_type,
       base_sla_mins,
       max_riders_capacity
FROM lm_raw.dark_stores;

-- One row per order_id, standard status, quality flags and stage durations
CREATE VIEW lm_clean.orders AS
WITH ranked AS (
    SELECT o.*,
           ROW_NUMBER() OVER (
               PARTITION BY order_id
               ORDER BY CASE WHEN delivered_ts IS NULL THEN 1 ELSE 0 END,
                        order_placed_ts, delivered_ts
           ) AS rn
    FROM lm_raw.orders o
),
standardised AS (
    SELECT order_id, store_id, rider_id,
           order_placed_ts, packed_ts, dispatched_ts, delivered_ts,
           order_value_inr, item_count, cancellation_reason,
           CAST(order_placed_ts AS DATE) AS order_date,
           CASE LOWER(TRIM(order_status))
                WHEN 'delivered'          THEN 'Delivered'
                WHEN 'cancelled_stockout' THEN 'Cancelled_Stockout'
                WHEN 'cancelled_norider'  THEN 'Cancelled_NoRider'
                ELSE 'Unknown'
           END AS order_status
    FROM ranked
    WHERE rn = 1
),
flagged AS (
    SELECT s.*,
           CASE WHEN order_status = 'Delivered' AND delivered_ts IS NULL
                THEN 1 ELSE 0 END AS is_missing_delivery_ts,
           CASE WHEN delivered_ts < dispatched_ts
                THEN 1 ELSE 0 END AS is_negative_transit
    FROM standardised s
)
SELECT f.*,
       CASE WHEN is_missing_delivery_ts = 1 THEN 'MISSING_DELIVERY_TS'
            WHEN is_negative_transit = 1    THEN 'NEGATIVE_TRANSIT'
            ELSE 'OK'
       END AS dq_flag,
       EXTRACT(EPOCH FROM (packed_ts - order_placed_ts)) / 60.0 AS pack_mins,
       EXTRACT(EPOCH FROM (dispatched_ts - packed_ts)) / 60.0   AS rider_wait_mins,
       -- A clock-sync bug makes delivered_ts untrustworthy, so both durations go NULL
       CASE WHEN is_negative_transit = 0
            THEN EXTRACT(EPOCH FROM (delivered_ts - dispatched_ts)) / 60.0 END   AS transit_mins,
       CASE WHEN is_negative_transit = 0
            THEN EXTRACT(EPOCH FROM (delivered_ts - order_placed_ts)) / 60.0 END AS delivery_mins
FROM flagged f
WHERE order_date <= (SELECT as_of_date FROM lm_clean.as_of);

CREATE VIEW lm_clean.rider_shifts AS
SELECT s.*,
       EXTRACT(EPOCH FROM (logout_ts - login_ts)) / 60.0 AS shift_mins
FROM lm_raw.rider_shifts s
WHERE shift_date <= (SELECT as_of_date FROM lm_clean.as_of);

-- Stage budgets (minutes). The three budgets add up to the store's SLA,
-- so every SLA breach has at least one stage over budget. Tune them here.
CREATE VIEW lm_clean.stage_budget AS
SELECT store_id,
       2.5                 AS pack_budget,
       1.5                 AS wait_budget,
       base_sla_mins - 4.0 AS transit_budget
FROM lm_clean.dark_stores;

-- Order-level fact: the single source for every KPI.
-- is_sla_breach is NULL when the delivery time cannot be measured.
CREATE VIEW lm_clean.fact_orders AS
SELECT o.*,
       d.store_name, d.city, d.state, d.terrain_type, d.base_sla_mins,
       w.condition AS weather,
       b.pack_budget, b.wait_budget, b.transit_budget,
       CASE WHEN o.order_status <> 'Delivered' OR o.delivery_mins IS NULL THEN NULL
            WHEN o.delivery_mins > d.base_sla_mins THEN 1
            ELSE 0
       END AS is_sla_breach
FROM lm_clean.orders o
JOIN lm_clean.dark_stores d  ON d.store_id = o.store_id
JOIN lm_clean.stage_budget b ON b.store_id = o.store_id
LEFT JOIN lm_raw.weather_logs w
       ON w.store_id = o.store_id AND w.log_date = o.order_date;

-- Data-quality scorecard
CREATE VIEW lm_clean.dq_summary AS
SELECT 'Duplicate order rows removed' AS check_name,
       (SELECT COUNT(*) FROM lm_raw.orders
         WHERE CAST(order_placed_ts AS DATE) <= (SELECT as_of_date FROM lm_clean.as_of))
     - (SELECT COUNT(*) FROM lm_clean.orders) AS row_count
UNION ALL
SELECT 'Delivered orders with no delivered_ts',
       (SELECT COUNT(*) FROM lm_clean.orders WHERE is_missing_delivery_ts = 1)
UNION ALL
SELECT 'Negative transit time',
       (SELECT COUNT(*) FROM lm_clean.orders WHERE is_negative_transit = 1)
UNION ALL
SELECT 'order_status casing or spaces fixed',
       (SELECT COUNT(*) FROM lm_raw.orders
         WHERE order_status NOT IN ('Delivered', 'Cancelled_Stockout', 'Cancelled_NoRider')
           AND CAST(order_placed_ts AS DATE) <= (SELECT as_of_date FROM lm_clean.as_of))
UNION ALL
SELECT 'city casing or spaces fixed',
       (SELECT COUNT(*) FROM lm_raw.dark_stores r
          JOIN lm_clean.dark_stores c ON c.store_id = r.store_id
         WHERE r.city <> c.city);

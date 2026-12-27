-- =====================================================================
-- 01_schema_and_indexes.sql
-- Last-mile raw layer. Runs unchanged on PostgreSQL 13+ and DuckDB.
--
-- WARNING: drops and recreates the lm_raw, lm_clean and lm_mis schemas.
--
-- PostgreSQL, from the repo root:
--   psql -d lastmile -f sql/01_schema_and_indexes.sql
--   psql -d lastmile -c "\copy lm_raw.dark_stores  FROM 'data/dark_stores.csv'  CSV HEADER"
--   psql -d lastmile -c "\copy lm_raw.riders       FROM 'data/riders.csv'       CSV HEADER"
--   psql -d lastmile -c "\copy lm_raw.weather_logs FROM 'data/weather_logs.csv' CSV HEADER"
--   psql -d lastmile -c "\copy lm_raw.orders       FROM 'data/orders.csv'       CSV HEADER"
--   psql -d lastmile -c "\copy lm_raw.rider_shifts FROM 'data/rider_shifts.csv' CSV HEADER"
--   psql -d lastmile -f sql/02_data_cleaning.sql
--   psql -d lastmile -f sql/03_sla_and_bottleneck_kpis.sql
-- =====================================================================

DROP SCHEMA IF EXISTS lm_mis CASCADE;
DROP SCHEMA IF EXISTS lm_clean CASCADE;
DROP SCHEMA IF EXISTS lm_raw CASCADE;

CREATE SCHEMA lm_raw;
CREATE SCHEMA lm_clean;
CREATE SCHEMA lm_mis;

CREATE TABLE lm_raw.dark_stores (
    store_id            VARCHAR(10) PRIMARY KEY,
    store_name          VARCHAR(80) NOT NULL,
    city                VARCHAR(40) NOT NULL,          -- dirty casing expected
    state               VARCHAR(40) NOT NULL,
    terrain_type        VARCHAR(10) NOT NULL CHECK (terrain_type IN ('Plains', 'Hilly')),
    base_sla_mins       INTEGER     NOT NULL CHECK (base_sla_mins > 0),
    max_riders_capacity INTEGER     NOT NULL
);

CREATE TABLE lm_raw.riders (
    rider_id        VARCHAR(10) PRIMARY KEY,
    home_store_id   VARCHAR(10) NOT NULL REFERENCES lm_raw.dark_stores (store_id),
    join_date       DATE        NOT NULL,
    vehicle_type    VARCHAR(20) NOT NULL,
    employment_type VARCHAR(20) NOT NULL,
    active_status   VARCHAR(10) NOT NULL
);

CREATE TABLE lm_raw.weather_logs (
    log_date      DATE         NOT NULL,
    store_id      VARCHAR(10)  NOT NULL REFERENCES lm_raw.dark_stores (store_id),
    condition     VARCHAR(12)  NOT NULL
                  CHECK (condition IN ('Clear', 'Rain', 'Heavy_Rain', 'Fog', 'Snow')),
    temp_c        DECIMAL(5,1),
    rain_mm       DECIMAL(6,1),
    visibility_km DECIMAL(5,1),
    PRIMARY KEY (store_id, log_date)
);

-- No primary key on purpose: the raw feed contains duplicate order_id rows.
CREATE TABLE lm_raw.orders (
    order_id            VARCHAR(12) NOT NULL,
    store_id            VARCHAR(10) NOT NULL REFERENCES lm_raw.dark_stores (store_id),
    rider_id            VARCHAR(10),
    order_placed_ts     TIMESTAMP   NOT NULL,
    packed_ts           TIMESTAMP,
    dispatched_ts       TIMESTAMP,
    delivered_ts        TIMESTAMP,
    order_value_inr     INTEGER,
    item_count          INTEGER,
    order_status        VARCHAR(30) NOT NULL,          -- dirty casing expected
    cancellation_reason VARCHAR(80)
);

CREATE TABLE lm_raw.rider_shifts (
    shift_id        VARCHAR(12) PRIMARY KEY,
    rider_id        VARCHAR(10) NOT NULL REFERENCES lm_raw.riders (rider_id),
    store_id        VARCHAR(10) NOT NULL REFERENCES lm_raw.dark_stores (store_id),
    shift_date      DATE        NOT NULL,
    login_ts        TIMESTAMP   NOT NULL,
    logout_ts       TIMESTAMP   NOT NULL,
    idle_minutes    INTEGER     NOT NULL,
    base_payout_inr INTEGER     NOT NULL,
    surge_bonus_inr INTEGER     NOT NULL
);

-- Optional "report as of" date. Empty table = use the latest order date.
CREATE TABLE lm_raw.report_params (as_of_date DATE);

CREATE INDEX idx_orders_order_id     ON lm_raw.orders (order_id);
CREATE INDEX idx_orders_store_placed ON lm_raw.orders (store_id, order_placed_ts);
CREATE INDEX idx_orders_rider_disp   ON lm_raw.orders (rider_id, dispatched_ts);
CREATE INDEX idx_shifts_store_date   ON lm_raw.rider_shifts (store_id, shift_date);
CREATE INDEX idx_shifts_rider_date   ON lm_raw.rider_shifts (rider_id, shift_date);
CREATE INDEX idx_riders_home_store   ON lm_raw.riders (home_store_id);

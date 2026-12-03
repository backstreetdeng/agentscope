-- 数据源卡 / 入库台账 / 新鲜度账（external_data schema）
-- 只存元数据，不含业务明细；业务明细表仍由各条链路自己的表承载。

CREATE TABLE IF NOT EXISTS external_data.data_source_card (
  card_id            TEXT PRIMARY KEY,
  name               TEXT NOT NULL,
  caliber            TEXT NOT NULL,
  -- 口径代码（机器判定用）：retail_insurance=上险/零售、retail=零售、wholesale=批发、
  -- policy=政策、document=文档、qualitative=定性、config=配置、archive=档案。
  -- 判表只认口径与覆盖，不认“谁的时间戳更新”。
  caliber_kind       TEXT,
  fields             JSONB NOT NULL DEFAULT '[]'::jsonb,
  coverage_start     TEXT,
  coverage_end       TEXT,
  provider           TEXT,
  provided_date      DATE,
  target_table       TEXT NOT NULL,
  parser             TEXT,
  cadence            TEXT NOT NULL DEFAULT 'monthly',
  latest_batch       TEXT,
  latest_data_month  TEXT,
  status             TEXT NOT NULL DEFAULT 'registered',
  -- 反向索引：谁在读这张表。元素形如 {"consumer": "...", "module": "...", "kind": "tool|service|pipeline"}。
  consumed_by        JSONB NOT NULL DEFAULT '[]'::jsonb,
  -- 生产侧（2026-12-01 增加）：谁在生产、几点跑、落到哪、谁维护。
  producer           TEXT,
  producer_schedule  TEXT,
  output_target      TEXT,
  owner              TEXT,
  producer_note      TEXT,
  notes              TEXT,
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 既有库补列（CREATE TABLE IF NOT EXISTS 不会给旧表加列）
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS caliber_kind TEXT;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS consumed_by JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS producer TEXT;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS producer_schedule TEXT;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS output_target TEXT;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS owner TEXT;
ALTER TABLE external_data.data_source_card ADD COLUMN IF NOT EXISTS producer_note TEXT;

CREATE TABLE IF NOT EXISTS external_data.data_ingest_ledger (
  ledger_id      BIGSERIAL PRIMARY KEY,
  run_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  card_id        TEXT,
  file_name      TEXT,
  file_sha256    TEXT,
  file_size      BIGINT,
  file_mtime     TIMESTAMPTZ,
  rows_total     INTEGER,
  rows_added     INTEGER NOT NULL DEFAULT 0,
  rows_replaced  INTEGER NOT NULL DEFAULT 0,
  batch          TEXT,
  result         TEXT NOT NULL,
  detail         JSONB
);

CREATE INDEX IF NOT EXISTS idx_ingest_ledger_card ON external_data.data_ingest_ledger(card_id, ledger_id DESC);

-- 车型级上险/零售明细（19 列原始结构，保留属性；派生聚合表由此汇总）
CREATE TABLE IF NOT EXISTS public.new_car_monthly_sales_detail (
  row_hash         TEXT PRIMARY KEY,
  enterprise       TEXT,
  year             SMALLINT NOT NULL,
  month            SMALLINT NOT NULL,
  model            TEXT NOT NULL,
  energy_type      TEXT,
  displacement     TEXT,
  displacement_band TEXT,
  brand            TEXT,
  series           TEXT,
  body_type        TEXT,
  model_level      TEXT,
  price_band       TEXT,
  is_luxury        TEXT,
  origin           TEXT,
  series_new       TEXT,
  ev_range         TEXT,
  price_range      TEXT,
  sales_volume     INTEGER NOT NULL,
  import_batch     TEXT NOT NULL,
  source_file      TEXT,
  source_sha256    TEXT,
  data_tier        TEXT NOT NULL DEFAULT 'full',
  missing_fields   JSONB NOT NULL DEFAULT '[]'::jsonb,
  imported_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sales_detail_month ON public.new_car_monthly_sales_detail(year, month);
CREATE INDEX IF NOT EXISTS idx_sales_detail_model ON public.new_car_monthly_sales_detail(model, year, month);
CREATE INDEX IF NOT EXISTS idx_sales_detail_batch ON public.new_car_monthly_sales_detail(import_batch);

CREATE TABLE IF NOT EXISTS external_data.data_freshness (
  table_name         TEXT PRIMARY KEY,
  card_id            TEXT,
  cadence            TEXT,
  latest_data_month  TEXT,
  expected_month     TEXT,
  lag_months         INTEGER,
  is_stale           BOOLEAN,
  note               TEXT,
  checked_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

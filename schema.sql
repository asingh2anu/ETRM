-- schema.sql
-- Run this after creating the database etrm_db and connecting as a superuser or a role that can create extensions.

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- pipelines table (current snapshot)
CREATE TABLE IF NOT EXISTS pipelines (
  id uuid DEFAULT uuid_generate_v4() PRIMARY KEY,
  source_filename text,
  current_ts timestamptz,
  final_results jsonb NOT NULL,
  created_at timestamptz DEFAULT now(),
  updated_at timestamptz DEFAULT now()
);

-- pipeline_history (time-series)
CREATE TABLE IF NOT EXISTS pipeline_history (
  id uuid DEFAULT uuid_generate_v4() PRIMARY KEY,
  pipeline_id uuid REFERENCES pipelines(id) ON DELETE CASCADE,
  ts timestamptz,
  filename text,
  final_results jsonb NOT NULL,
  inserted_at timestamptz DEFAULT now()
);

-- normalized BOL (optional) for fast queries
CREATE TABLE IF NOT EXISTS bol_records (
  id uuid DEFAULT uuid_generate_v4() PRIMARY KEY,
  pipeline_id uuid REFERENCES pipelines(id) ON DELETE CASCADE,
  source_filename text,
  ts timestamptz,
  bill_of_lading_no text,
  car_number text,
  shipper text,
  consignee text,
  origin_station text,
  destination_station text,
  product text,
  load_date date,
  gross_weight_lbs numeric,
  net_weight_lbs numeric,
  net_gallons numeric,
  seals text[],
  final_results jsonb NOT NULL,
  created_at timestamptz DEFAULT now()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_pipelines_final_results_gin ON pipelines USING gin (final_results);
CREATE INDEX IF NOT EXISTS idx_history_final_results_gin ON pipeline_history USING gin (final_results);
CREATE INDEX IF NOT EXISTS idx_pipelines_bol ON pipelines ((final_results->> 'Bill of Lading #' ));
CREATE INDEX IF NOT EXISTS idx_history_bol ON pipeline_history ((final_results->> 'Bill of Lading #' ));
CREATE INDEX IF NOT EXISTS idx_bol_billno ON bol_records (bill_of_lading_no);
CREATE INDEX IF NOT EXISTS idx_bol_car_number ON bol_records (car_number);
CREATE INDEX IF NOT EXISTS idx_bol_load_date ON bol_records (load_date);

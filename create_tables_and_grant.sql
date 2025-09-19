CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS public.pipelines (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_filename text,
  current_ts timestamptz,
  final_results jsonb,
  created_at timestamptz DEFAULT now(),
  updated_at timestamptz DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.pipeline_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  pipeline_id uuid,
  ts timestamptz,
  filename text,
  final_results jsonb,
  inserted_at timestamptz DEFAULT now()
);

GRANT USAGE ON SCHEMA public TO etrm_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.pipelines TO etrm_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.pipeline_history TO etrm_user;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO etrm_user;

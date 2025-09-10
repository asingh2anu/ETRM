-- etl.sql
-- Inserts normalized rows into bol_records from pipelines final_results
INSERT INTO bol_records (
  pipeline_id, source_filename, ts, bill_of_lading_no, car_number, shipper,
  consignee, origin_station, destination_station, product, load_date,
  gross_weight_lbs, net_weight_lbs, net_gallons, seals, final_results
)
SELECT
  p.id,
  p.source_filename,
  (p.final_results->> 'BOL Issue Timestamp')::timestamptz,
  p.final_results->> 'Bill of Lading #' AS bill_of_lading_no,
  p.final_results->> 'Car Number' AS car_number,
  p.final_results->> 'Shipper' AS shipper,
  p.final_results->> 'Consignee' AS consignee,
  p.final_results->> 'Origin Station' AS origin_station,
  p.final_results->> 'Destination Station' AS destination_station,
  p.final_results->> 'Product' AS product,
  NULLIF(p.final_results->> 'Load Date', '')::date AS load_date,
  NULLIF(regexp_replace(p.final_results->> 'Gross Weight', '[^0-9.]', '', 'g'), '')::numeric AS gross_weight_lbs,
  NULLIF(regexp_replace(p.final_results->> 'Net Weight', '[^0-9.]', '', 'g'), '')::numeric AS net_weight_lbs,
  NULLIF(regexp_replace(p.final_results->> 'Net Gallons', '[^0-9.]', '', 'g'), '')::numeric AS net_gallons,
  CASE
    WHEN p.final_results->> 'Seals' IS NULL THEN ARRAY[]::text[]
    ELSE regexp_split_to_array(regexp_replace(p.final_results->> 'Seals', '\s+', '', 'g'), ',')
  END AS seals,
  p.final_results
FROM pipelines p
WHERE p.final_results IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM bol_records b WHERE b.pipeline_id = p.id
  );

-- Optional view; direct table intake needs only a configurable S3 URI column.
-- Replace example identifiers and grant only read access to the source inventory.
CREATE OR REPLACE VIEW regulatory.v_ingest_source AS
SELECT t.your_id_column::text AS source_id,
       t.your_s3_path_column AS s3_path,
       regexp_replace(t.your_s3_path_column, '^.*/', '') AS file_name
FROM your_schema.your_table t;
-- Keep unsupported and invalid rows visible to the intake audit.

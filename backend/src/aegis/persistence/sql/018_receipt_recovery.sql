-- Older rows keep NULL keys. A retry of a new receipt can commit at most once.
ALTER TABLE dataset_consumption ADD COLUMN IF NOT EXISTS receipt_key text;
CREATE UNIQUE INDEX IF NOT EXISTS dataset_consumption_key ON dataset_consumption(receipt_key);
CREATE INDEX IF NOT EXISTS telemetry_latest ON telemetry_readings(observed_at DESC, ingested_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS telemetry_non_simulator_heads ON telemetry_readings
    (station_id, metric, observed_at DESC, ingested_at DESC, id DESC) WHERE source <> 'simulator';

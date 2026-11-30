CREATE TABLE dataset_job_requests (
    requested_by text NOT NULL,
    request_key uuid NOT NULL,
    job_id uuid NOT NULL REFERENCES dataset_jobs(id),
    PRIMARY KEY (requested_by, request_key)
);

CREATE TABLE dataset_telemetry_rounds (
    id text PRIMARY KEY,
    started_at timestamptz NOT NULL,
    detail jsonb NOT NULL
);
CREATE INDEX dataset_telemetry_rounds_history ON dataset_telemetry_rounds(started_at DESC, id DESC);

CREATE INDEX dataset_records_nearby ON dataset_records USING gist((point::geography));
CREATE INDEX dataset_consumption_warning ON dataset_consumption((evidence->>'warning_id'))
    WHERE evidence->>'warning_id' IS NOT NULL;

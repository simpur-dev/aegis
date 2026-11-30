CREATE TABLE dataset_jobs (
    id uuid PRIMARY KEY,
    dataset_id text NOT NULL,
    input_version text NOT NULL,
    operation text NOT NULL CHECK (operation IN ('validate', 'clean', 'import', 'index', 'replay')),
    requested_by text NOT NULL,
    request_key uuid NOT NULL,
    input jsonb NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    steps jsonb NOT NULL DEFAULT '[]',
    result jsonb,
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    lease_until timestamptz,
    finished_at timestamptz,
    UNIQUE (requested_by, request_key)
);
CREATE UNIQUE INDEX dataset_jobs_pending ON dataset_jobs(dataset_id) WHERE status IN ('queued', 'running');
CREATE INDEX dataset_jobs_history ON dataset_jobs(dataset_id, created_at DESC, id DESC);
CREATE INDEX dataset_jobs_queue ON dataset_jobs(created_at) WHERE status = 'queued';

CREATE TABLE dataset_versions (
    dataset_id text NOT NULL,
    version text NOT NULL,
    source_version text NOT NULL,
    created_by uuid NOT NULL REFERENCES dataset_jobs(id),
    research_only boolean NOT NULL,
    metadata jsonb NOT NULL,
    rows_count integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (dataset_id, version)
);
CREATE TABLE dataset_records (
    dataset_id text NOT NULL,
    version text NOT NULL,
    record_id text NOT NULL,
    record jsonb NOT NULL,
    region_code text,
    occurred_at timestamptz,
    point geometry(Point, 4326),
    PRIMARY KEY (dataset_id, version, record_id),
    FOREIGN KEY (dataset_id, version) REFERENCES dataset_versions(dataset_id, version)
);
CREATE INDEX dataset_records_region_time ON dataset_records(dataset_id, version, region_code, occurred_at);
CREATE INDEX dataset_records_point ON dataset_records USING gist(point);

-- 暂存版本独立于当前指针。导入和索引各自提交，失败时两条指针都保持原值。
CREATE TABLE dataset_active (
    dataset_id text PRIMARY KEY,
    version text NOT NULL,
    imported_by uuid NOT NULL REFERENCES dataset_jobs(id),
    indexed_by uuid REFERENCES dataset_jobs(id),
    model_id text,
    FOREIGN KEY (dataset_id, version) REFERENCES dataset_versions(dataset_id, version)
);
CREATE TABLE dataset_documents (
    dataset_id text NOT NULL,
    version text NOT NULL,
    record_id text NOT NULL,
    model_id text NOT NULL,
    body text NOT NULL,
    embedding vector(1024) NOT NULL,
    PRIMARY KEY (dataset_id, version, record_id, model_id),
    FOREIGN KEY (dataset_id, version, record_id) REFERENCES dataset_records(dataset_id, version, record_id)
);
CREATE INDEX dataset_documents_text ON dataset_documents USING gin(to_tsvector('simple', body));

CREATE TABLE dataset_consumption (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id text NOT NULL,
    version text NOT NULL,
    batch_id text,
    trace_id text NOT NULL,
    stage text NOT NULL,
    agent text,
    outcome text NOT NULL,
    evidence jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX dataset_consumption_history ON dataset_consumption(dataset_id, id DESC);
CREATE INDEX dataset_consumption_trace ON dataset_consumption(trace_id);

-- 025_field_reports：现场信息台账（W3）。每条人工上报一条记录，补充信息单独成表。
-- 核签结论不在这里存第二份：它属于工作流实例（workflow_node_states），读面按实例现查；
-- 台账只记受理那一刻的事实（原文、初判、链路去向、开出的核签单号）。
CREATE TABLE IF NOT EXISTS field_reports (
    report_id          text PRIMARY KEY,
    reporter           text NOT NULL,
    region_code        text NOT NULL,
    note               text NOT NULL,
    hazard_hint        text,
    longitude          double precision,
    latitude           double precision,
    created_at         timestamptz NOT NULL,
    trace_id           text NOT NULL DEFAULT '',
    event_id           text NOT NULL DEFAULT '',
    warning_id         text,
    hazard_type        text NOT NULL,
    risk_level         smallint,
    confidence         double precision NOT NULL,
    decided_by         text NOT NULL,
    needs_review       boolean NOT NULL DEFAULT false,
    review_why         jsonb NOT NULL DEFAULT '[]'::jsonb,
    chain_hazard_type  text,
    chain_risk_level   smallint,
    chain_ok           boolean NOT NULL DEFAULT true,
    task_count         integer NOT NULL DEFAULT 0,
    review_instance_id text,
    review_node_id     text,
    CONSTRAINT field_reports_confidence_range CHECK (confidence >= 0 AND confidence <= 1),
    CONSTRAINT field_reports_risk_level_range CHECK (risk_level IS NULL OR (risk_level >= 1 AND risk_level <= 5)),
    CONSTRAINT field_reports_chain_risk_level_range CHECK (chain_risk_level IS NULL OR (chain_risk_level >= 1 AND chain_risk_level <= 5)),
    CONSTRAINT field_reports_review_why_array CHECK (jsonb_typeof(review_why) = 'array')
);
CREATE INDEX IF NOT EXISTS ix_field_reports_created ON field_reports (created_at DESC, report_id DESC);
CREATE INDEX IF NOT EXISTS ix_field_reports_region_created ON field_reports (region_code, created_at DESC, report_id DESC);

CREATE TABLE IF NOT EXISTS field_report_supplements (
    supplement_id text PRIMARY KEY,
    report_id     text NOT NULL REFERENCES field_reports (report_id) ON DELETE CASCADE,
    author        text NOT NULL,
    note          text NOT NULL,
    created_at    timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_field_report_supplements_report ON field_report_supplements (report_id, created_at, supplement_id);

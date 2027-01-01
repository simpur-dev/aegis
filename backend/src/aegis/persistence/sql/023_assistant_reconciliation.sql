-- Preserve the original reservations until a matching statement is posted.
CREATE TABLE IF NOT EXISTS assistant_choice_accruals (
    call_id uuid PRIMARY KEY REFERENCES assistant_choice_calls(call_id),
    period text NOT NULL CHECK (period IN ('peak','off_peak')),
    expected_nano bigint NOT NULL CHECK (expected_nano > 0),
    balance_delta_nano bigint NOT NULL,
    unit_nano bigint NOT NULL CHECK (unit_nano BETWEEN 1 AND 10000000),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS assistant_choice_statements (
    source_hash text PRIMARY KEY,
    wallet text NOT NULL,
    batch_scope text NOT NULL UNIQUE,
    reviewed_by text NOT NULL,
    total_nano bigint NOT NULL CHECK (total_nano > 0),
    details jsonb NOT NULL,
    posted_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

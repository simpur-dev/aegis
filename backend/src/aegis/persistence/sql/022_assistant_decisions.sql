-- Administrative grants only. No public API issues or widens a grant.
CREATE TABLE IF NOT EXISTS assistant_choice_grants (
    grant_id text PRIMARY KEY,
    policy jsonb NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Limits are immutable within each accounting scope, including across grants.
CREATE TABLE IF NOT EXISTS assistant_choice_wallets (
    credential_hash text PRIMARY KEY,
    wallet text NOT NULL
);

CREATE TABLE IF NOT EXISTS assistant_choice_caps (
    bucket text PRIMARY KEY,
    ceiling bigint NOT NULL CHECK (ceiling > 0)
);

CREATE TABLE IF NOT EXISTS assistant_choice_calls (
    call_id uuid PRIMARY KEY,
    grant_id text NOT NULL REFERENCES assistant_choice_grants(grant_id),
    wallet text NOT NULL,
    buckets text[] NOT NULL,
    turn_key text NOT NULL,
    parent_hash text NOT NULL,
    payload_hash text NOT NULL,
    policy_hash text NOT NULL,
    domain text NOT NULL,
    state text NOT NULL CHECK (state IN ('reserved','sent','pending','settled','cancelled')),
    reserved_nano bigint NOT NULL CHECK (reserved_nano > 0),
    charged_nano bigint CHECK (charged_nano >= 0),
    usage jsonb,
    provider_id text UNIQUE,
    reason text NOT NULL,
    selected text,
    result_hash text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (wallet, turn_key),
    CHECK ((state='settled') = (charged_nano IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS assistant_choice_wallet ON assistant_choice_calls(wallet,state);
CREATE TABLE IF NOT EXISTS assistant_choice_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    grant_id text NOT NULL,
    turn_key text NOT NULL,
    call_id uuid,
    reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A verified account can hold a duty qualification and several project memberships.
-- Existing seats and old runs are deliberately NOT assigned automatically.
CREATE SEQUENCE IF NOT EXISTS access_grant_versions;
CREATE TABLE IF NOT EXISTS access_people (
    operator_id text PRIMARY KEY REFERENCES operators(operator_id),
    person_id text NOT NULL CHECK (person_id ~ '^[A-Za-z0-9_-]{3,64}$'),
    duty_enabled boolean NOT NULL DEFAULT false,
    revision bigint NOT NULL DEFAULT nextval('access_grant_versions')
);
CREATE INDEX IF NOT EXISTS ix_people_person ON access_people(person_id);
CREATE TABLE IF NOT EXISTS research_projects (
    project_id text PRIMARY KEY CHECK (project_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
    active boolean NOT NULL DEFAULT true,
    revision bigint NOT NULL DEFAULT nextval('access_grant_versions')
);
CREATE TABLE IF NOT EXISTS research_memberships (
    project_id text REFERENCES research_projects(project_id),
    person_id text NOT NULL CHECK (person_id ~ '^[A-Za-z0-9_-]{3,64}$'),
    can_start boolean NOT NULL DEFAULT false,
    can_export boolean NOT NULL DEFAULT false,
    expires_at timestamptz,
    active boolean NOT NULL DEFAULT true,
    revision bigint NOT NULL DEFAULT nextval('access_grant_versions'),
    PRIMARY KEY (project_id, person_id)
);
CREATE INDEX IF NOT EXISTS ix_project_member ON research_memberships(person_id,project_id);
CREATE TABLE IF NOT EXISTS access_changes (
    id bigserial PRIMARY KEY,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    changed_by text NOT NULL DEFAULT current_user,
    entity text NOT NULL,
    previous jsonb, updated jsonb
);
CREATE OR REPLACE FUNCTION track_access_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'DELETE' THEN
        NEW.revision := nextval('access_grant_versions');
    END IF;
    INSERT INTO access_changes(entity, previous, updated) VALUES (TG_TABLE_NAME, to_jsonb(OLD), to_jsonb(NEW));
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$;
DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['access_people','research_projects','research_memberships'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS grant_revision ON %I', tbl);
        EXECUTE format('CREATE TRIGGER grant_revision BEFORE INSERT OR UPDATE OR DELETE ON %I
                        FOR EACH ROW EXECUTE FUNCTION track_access_grant()', tbl);
    END LOOP;
END;
$$;
CREATE TABLE IF NOT EXISTS access_decisions (
    id bigserial PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    operator_id text, person_id text, project_id text, revision text,
    method text NOT NULL, resource text NOT NULL, status int NOT NULL, reason text NOT NULL
);

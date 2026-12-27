-- Only legacy rows need reconstruction. New writes persist the domain classification
-- including stage_notes, which were not part of the old chain_runs payload.
ALTER TABLE chain_runs ADD COLUMN IF NOT EXISTS source_version smallint NOT NULL DEFAULT 0;
ALTER TABLE chain_runs ADD COLUMN IF NOT EXISTS source_scope text
  CHECK (source_scope IN ('field', 'drill', 'replay', 'unverified'));

UPDATE chain_runs c SET source_scope = CASE
  WHEN c.stages @> '[{"note":"历史预警草稿，未发布"}]'::jsonb OR EXISTS (
    SELECT 1 FROM jsonb_array_elements_text(
      CASE WHEN jsonb_typeof(c.risk #> '{data_provenance,sources}') = 'array'
           THEN c.risk #> '{data_provenance,sources}' ELSE '[]'::jsonb END
    ) AS provenance(origin) WHERE origin LIKE 'replay:%'
  ) THEN 'replay'
  WHEN c.risk #> '{data_provenance,is_mock}' = 'true'::jsonb
    OR c.risk #>> '{data_provenance,data_kind}' IN ('mock','demo')
    OR c.risk ->> 'assessed_by' LIKE 'assess.mock%' THEN 'drill'
  WHEN c.risk #>> '{data_provenance,data_kind}' IN ('observed','derived','reported') THEN 'field'
  ELSE 'unverified'
END WHERE source_scope IS NULL;
ALTER TABLE chain_runs ALTER COLUMN source_scope SET DEFAULT 'unverified';
ALTER TABLE chain_runs ALTER COLUMN source_scope SET NOT NULL;

CREATE INDEX IF NOT EXISTS active_alerts_recent ON assistant_alerts (created_at DESC, alert_id DESC)
  INCLUDE (warning_id, level, snooze_until) WHERE level <= 2 AND status IN ('raised','delivered','escalated');

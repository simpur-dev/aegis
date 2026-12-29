-- 草稿先于发布版本存在。每条工作流仅保留一份可修改的文档，revision 用于并发检查。
CREATE TABLE IF NOT EXISTS workflow_drafts (
    lineage_id text PRIMARY KEY,
    revision bigint NOT NULL CHECK (revision > 0),
    draft jsonb NOT NULL,
    CHECK (draft ? 'lineage_id' AND draft->>'lineage_id' = lineage_id),
    CHECK (draft ? 'revision' AND (draft->>'revision')::bigint = revision)
);

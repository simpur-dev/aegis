-- 值班总览按当前席位读取未回执任务。已回执与已结案的历史任务不参与轮询。
CREATE INDEX IF NOT EXISTS ix_handling_tasks_due_assignee
    ON handling_tasks (assignee, space_id) INCLUDE (updated_at)
    WHERE assignee IS NOT NULL AND status IN ('pending', 'claimed', 'in_progress');

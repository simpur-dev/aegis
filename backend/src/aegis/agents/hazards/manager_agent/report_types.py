"""管理节点交给研究报告与审核界面的结构化结果。"""

from typing import NotRequired, TypedDict


class ExecutionSummary(TypedDict):
    execution_plan: list[str]
    plan_rationale: str
    dynamic_adjustments: list[dict]
    completed_agents: list[str]
    failed_agents: list[str]
    skipped_agents: list[str]
    retry_counts: dict[str, int]
    total_retries: int
    feedback_loop_count: int
    agent_call_log: list[dict]


class FinalReport(TypedDict):
    event_id: str
    hazard_type: str
    task_type: str
    region: str
    analysis_time: str
    task_status: str
    finished_at: str
    agent_status: dict[str, str]
    results_present: dict[str, bool]
    execution_summary: ExecutionSummary
    error_history: list[dict]
    unresolved_issues: list
    superseded_results: dict
    human_review_required: bool
    feedback_review: dict
    mock_disclosure: dict
    revision_review: dict
    research_intent: dict
    assessment_outcome: dict
    research_evidence: dict
    evidence_summary: dict
    response_advice: dict
    user_report: dict
    image_evidence: dict
    capability_limits: list[str]
    summary_text: str
    report_document: NotRequired[dict]
    study: NotRequired[dict]
    llm_summary: NotRequired[str]
    llm_summary_used_llm: NotRequired[bool]

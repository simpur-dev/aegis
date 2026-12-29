/**
 * 研究 Agent 的静态注册表（纯数据，无 Vue 依赖）。
 *
 * 与 `@/utils/graph` 的 `NODE_SPECS` 同源不同体：那边是通用工作流引擎的 19 类节点，
 * 这边是后端 LangGraph 闭环（`aegis/agents/hazards/manager_agent/*`）里的专业 Agent。
 * 中文名、产出键、字段交接全部逐字来自后端 `manager_agent/state.py`、`planner.py`、`dispatcher.py`
 * 与各 Agent 的 `state.py` / `*_output_node.py`——前端不另立一套字段名。
 *
 * 这些 Agent 由 Manager 固定串行调度，**不可在画布上增删改**：所以这里是静态拓扑，
 * 不是可拖拽节点。运行入口是 `POST /api/v1/hazards/workflow`（见 `@/api/hazards.ts`）。
 */

import type { HazardAgentId, HazardTaskType, HazardWorkflowReport } from '@/api/hazards'

/** 一条输入依赖：来自哪个 Agent、读了它交付物里的哪些字段。 */
export interface AgentInputRef {
  from: HazardAgentId
  /** 读的字段路径（相对该 Agent 的交付物键）；`soft` 表示可选/软依赖。 */
  fields: string[]
  soft?: boolean
}

export type AgentAccent = 'teal' | 'amber' | 'violet' | 'rose' | 'blue'

export interface AgentMeta {
  id: HazardAgentId
  name: string
  role: string
  /** 产出键（交付物顶层键，供变量传递展示）。 */
  outputs: string[]
  inputs: AgentInputRef[]
  accent: AgentAccent
}

/** 顺序即调度顺序（`manager_agent/state.py:AGENT_ORDER`）。 */
export const RESEARCH_AGENTS: readonly AgentMeta[] = [
  {
    id: 'data_agent',
    name: '数据智能体',
    role: '按灾种制定取数计划，检索、清洗并校验数据，产出结构化数据与质量/充分性结论。',
    outputs: [
      'processed_data',
      'data_quality',
      'data_sufficiency',
      'missing_data',
      'historical_evidence',
      'environment',
      'terrain',
      'danger_zones',
      'status',
    ],
    inputs: [],
    accent: 'teal',
  },
  {
    id: 'research_agent',
    name: '研究智能体',
    role: '区分本地证据和跨区对照，按研究目标整理指标、时间线和资料缺口。',
    outputs: ['study', 'evidence_classes', 'criteria', 'gaps'],
    inputs: [{ from: 'data_agent', fields: ['processed_data', 'environment', 'terrain', 'danger_zones'] }],
    accent: 'teal',
  },
  {
    id: 'risk_agent',
    name: '风险智能体',
    role: '因子引擎评估风险，产出风险定级、证据与不确定性声明。',
    outputs: [
      'risk_level',
      'formal_risk_level',
      'assessment',
      'qualitative',
      'professional_assessment',
      'quantitative_gate',
      'evidence',
      'uncertainties',
      'reasoning',
      'validation',
    ],
    inputs: [{ from: 'data_agent', fields: ['processed_data.events'] }, { from: 'research_agent', fields: ['evidence_classes'], soft: true }],
    accent: 'amber',
  },
  {
    id: 'simulation_agent',
    name: '模拟推演智能体',
    role: '情景设计 / 校验 / 路由 / 执行，产出多情景对比与关键发现。',
    outputs: ['scenario_definitions', 'simulation_results', 'comparison', 'key_findings', 'model_info'],
    inputs: [
      { from: 'data_agent', fields: ['processed_data', 'data_quality'] },
      { from: 'risk_agent', fields: ['risk_level', 'evidence', 'uncertainties'] },
    ],
    accent: 'violet',
  },
  {
    id: 'warning_agent',
    name: '预警智能体',
    role: '生成分级预警草稿、解释文本与校验结论（不发布）。',
    outputs: ['alert', 'explanation', 'validation', 'rule_result'],
    inputs: [
      { from: 'risk_agent', fields: ['assessment.R', 'risk_level', 'assessment.rule_hits'] },
      { from: 'simulation_agent', fields: ['simulation_results'], soft: true },
      { from: 'data_agent', fields: ['data_sufficiency.sufficient'] },
    ],
    accent: 'rose',
  },
  {
    id: 'feedback_agent',
    name: '反馈智能体',
    role: '核对研究区、事件编号、资料版本和取数结果，标出不一致的证据。',
    outputs: ['checks', 'feedback_items', 'manager_actions', 'status', 'summary'],
    inputs: [
      { from: 'data_agent', fields: ['data_result'] },
      { from: 'research_agent', fields: ['research_result'] },
      { from: 'risk_agent', fields: ['risk_result'] },
      { from: 'simulation_agent', fields: ['simulation_result'] },
      { from: 'warning_agent', fields: ['warning_result'] },
    ],
    accent: 'blue',
  },
]

const AGENT_INDEX = new Map(RESEARCH_AGENTS.map((agent) => [agent.id, agent]))

export function agentMeta(id: string): AgentMeta | null {
  return AGENT_INDEX.get(id as HazardAgentId) ?? null
}

export function agentName(id: string): string {
  return agentMeta(id)?.name ?? id
}

/** 每个 Agent 交付物在报告里的顶层键（`manager_agent/state.py:AGENT_RESULT_KEY`）。 */
export const AGENT_RESULT_KEY: Record<HazardAgentId, keyof HazardWorkflowReport> = {
  data_agent: 'data_result',
  research_agent: 'research_result',
  risk_agent: 'risk_result',
  simulation_agent: 'simulation_result',
  warning_agent: 'warning_result',
  feedback_agent: 'feedback_result',
}

/** 任务类型 → 中文名 + 会串行调度的 Agent（`manager_agent/planner.py:TASK_TYPE_PLANS`）。 */
export interface TaskTypeMeta {
  value: HazardTaskType
  label: string
  agents: HazardAgentId[]
}

export const TASK_TYPE_META: readonly TaskTypeMeta[] = [
  { value: 'full_analysis', label: '全流程分析', agents: ['data_agent', 'research_agent', 'risk_agent', 'simulation_agent', 'warning_agent', 'feedback_agent'] },
  { value: 'data_only', label: '仅取数', agents: ['data_agent'] },
  { value: 'risk_only', label: '取数 + 研判', agents: ['data_agent', 'research_agent', 'risk_agent', 'feedback_agent'] },
  { value: 'simulation_only', label: '仅仿真', agents: ['simulation_agent'] },
  { value: 'warning_only', label: '仅预警', agents: ['warning_agent'] },
  { value: 'feedback_only', label: '仅审计', agents: ['feedback_agent'] },
]

export function taskTypeMeta(value: string): TaskTypeMeta | null {
  return TASK_TYPE_META.find((entry) => entry.value === value) ?? null
}

/** 任务终态（`manager_agent/state.py:TASK_*`）→ 中文。表外值原样显示。 */
export const TASK_STATUS_LABELS: Record<string, string> = {
  completed: '已完成',
  partially_completed: '部分完成',
  insufficient_data: '数据不足',
  failed: '失败',
  need_clarification: '需澄清',
  unsupported_hazard: '不支持的灾种',
  needs_human_review: '需人工复核',
}

export function taskStatusLabel(value: string): string {
  return TASK_STATUS_LABELS[value] ?? value
}

/** Agent 交付物状态原语（`manager_agent/state.py:SUCCESS_STATUSES` 及 `not_run/provided/skipped/failed`）→ 中文。 */
export const AGENT_STATUS_LABELS: Record<string, string> = {
  success: '成功',
  uncertain: '完成（含不确定性）',
  draft: '草稿',
  no_issues: '无问题',
  issues_found: '发现问题',
  needs_review: '需复核',
  insufficient_evidence: '证据不足',
  partial: '部分',
  provided: '已提供',
  skipped: '跳过',
  failed: '失败',
  not_run: '未运行',
}

export function agentStatusLabel(value: string): string {
  return AGENT_STATUS_LABELS[value] ?? value
}

/** 错误类型（`manager_agent/state.py:ERROR_*`）→ 中文。表外值原样显示。 */
export const ERROR_TYPE_LABELS: Record<string, string> = {
  TASK_VALIDATION_ERROR: '任务校验错误',
  UNSUPPORTED_HAZARD: '不支持的灾种',
  AGENT_EXECUTION_ERROR: 'Agent 执行错误',
  AGENT_TIMEOUT: 'Agent 超时',
  INVALID_AGENT_OUTPUT: 'Agent 输出非法',
  HAZARD_TYPE_MISMATCH: '灾种不一致',
  MISSING_REQUIRED_DATA: '缺少必需数据',
  STALE_DATA: '数据过期',
  SIMULATION_FAILURE: '仿真失败',
  WARNING_VALIDATION_FAILURE: '预警校验失败',
  FEEDBACK_REVIEW_FAILURE: '反馈复核失败',
  MAX_RETRIES_EXCEEDED: '超过最大重试',
  MISSING_DEPENDENCY: '缺少上游依赖',
}

export function errorTypeLabel(value: string): string {
  return ERROR_TYPE_LABELS[value] ?? value
}

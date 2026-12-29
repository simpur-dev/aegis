/** 与后端契约同构的前端类型（contracts/*.schema.json 的 TS 视图）。 */

export type HazardType =
  | 'landslide'
  | 'rockfall'
  | 'debris_flow'
  | 'avalanche'
  | 'lake_outburst'
  | 'quake_triggered'
  | 'unknown'

/** 风险等级：1 最高（红），5 无风险。 */
export type RiskLevel = 1 | 2 | 3 | 4 | 5

export const HAZARD_LABELS: Record<HazardType, string> = {
  landslide: '滑坡',
  rockfall: '崩塌危岩',
  debris_flow: '泥石流',
  avalanche: '冰雪雪崩',
  lake_outburst: '冰湖溃决',
  quake_triggered: '震入灾害链',
  unknown: '未定灾种',
}

export const RISK_LABELS: Record<RiskLevel, string> = {
  1: '红色',
  2: '橙色',
  3: '黄色',
  4: '蓝色',
  5: '无风险',
}

export const RISK_COLORS: Record<RiskLevel, string> = {
  1: '#cf1322',
  2: '#fa8c16',
  3: '#fadb14',
  4: '#1677ff',
  5: '#8c8c8c',
}

export interface TelemetryReading {
  station_id: string
  metric: string
  value: number | null
  unit: string
  region_code: string
  observed_at: string
  ingested_at: string
  source: string
  quality_flag: 'ok' | 'suspect' | 'missing' | 'drift'
}

export type ProcessingStatus = 'ok' | 'partial' | 'failed' | 'empty' | 'skipped' | 'pending'
export type ProcessingValues = Record<string, string | number | boolean | null>

export interface ProcessingIssue {
  code: string
  message: string
  count: number
  samples: ProcessingValues[]
}

export type ProcessingStageKey = 'collect' | 'normalize' | 'store' | 'durability' | 'publish' | 'analytics' | 'live_chain' | 'drill_chain'

export interface ProcessingStage {
  key: ProcessingStageKey
  status: ProcessingStatus
  duration_ms: number | null
  inputs: ProcessingValues
  results: ProcessingValues
  input_samples: ProcessingValues[]
  result_samples: ProcessingValues[]
  issues: ProcessingIssue[]
}

export interface ProcessingSource {
  name: string
  status: ProcessingStatus
  duration_ms: number
  received: number | null
  normalized: number
  inputs: ProcessingValues
  input_samples: ProcessingValues[]
  result_samples: ProcessingValues[]
  issues: ProcessingIssue[]
}

export interface ProcessingRound {
  id: string
  trace_id: string
  started_at: string
  duration_ms: number
  status: ProcessingStatus
  sources: number
  readings: number
  published: number
}

export interface ProcessingDetail extends ProcessingRound {
  stages: ProcessingStage[]
  source_details: ProcessingSource[]
}

export interface ProcessingList {
  capacity: number
  sources: string[]
  items: ProcessingRound[]
}

export interface DeliveryAttempt {
  channel: string
  audience_count: number
  status: 'pending' | 'delivered' | 'failed' | 'retried'
  attempted_at: string
  receipt_at?: string | null
  provider_msg_id?: string | null
}

export interface WarningReachSummary {
  attempts: number
  delivered: number
  failed: number
  pending: number
  audienceCount: number
  deliveredChannels: string[]
  degraded: boolean
}

export interface WarningRecord {
  warning_id: string
  event_id: string
  trace_id: string
  hazard_type: HazardType
  region_codes: string[]
  risk_level: RiskLevel
  title_zh: string
  body_zh: string
  body_bo?: string | null
  audiences: string[]
  channels: string[]
  translation_pending: boolean
  generated_at: string
  released_at?: string | null
  deliveries: DeliveryAttempt[]
  reach_summary?: WarningReachSummary
}

export interface TaskUnit {
  task_unit_id: string
  event_id: string
  hazard_type: string
  region_code: string
  task_type: string
  objective: string
  priority: number
  sla_seconds: number
  required_capabilities: string[]
  owner_role: string
  dependencies: string[]
  created_by: string
  created_at: string
}

export interface StageResult {
  name: string
  mode: 'agent' | 'local' | 'hybrid' | 'skipped'
  ok: boolean
  latency_ms: number
  note: string
}

/** 因子引擎的**异构第二意见**（阶段 19 / P3）：只作交叉参考，永远不是主结论。 */
export interface FactorSecondOpinionDto {
  hazard_type: string
  region_code: string
  risk_level: number
  confidence: number
  rationale: string
  source: string
  assessed_by: string
  human_review_suggested: boolean
  /** 隔离标记：第二意见 / 只作参考 / 是否模拟 / 定量闸门状态。 */
  result_class?: string
  advisory_only?: boolean
  is_mock?: boolean
  quantitative_gate?: { applied?: boolean; blocked?: boolean; reasons?: string[] }
  data_provenance?: Record<string, unknown>
  assessment?: Record<string, unknown>
}

export interface ChainSummary {
  trace_id: string
  event_id: string
  ok: boolean
  acted: boolean
  stages: StageResult[]
  risk?: {
    hazard_type: HazardType
    region_code: string
    risk_level: RiskLevel
    confidence: number
    rationale: string
    /** 溯源一等字段（`RiskVerdict.data_provenance`）：历史行可能没有，缺席不等于 observed。 */
    data_provenance?: {
      data_kind: string
      is_mock: boolean
      disclaimer: string
    }
  } | null
  task_units: string[]
  warning_id?: string | null
  errors: string[]
  degradations: string[]
  /** 各段留在台账里的备注；`assess.factor_risk` 是第二意见（不是结论）。 */
  stage_notes?: Record<string, unknown> & { 'assess.factor_risk'?: FactorSecondOpinionDto }
}

export interface AgentInfo {
  agent_id: string
  agent_type: string
  capabilities: string[]
  hazard_types: string[]
  healthy: boolean
  inflight: number
  max_concurrency: number
  served: number
  failed: number
  version: string
  idle_seconds: number
}

/**
 * 时延账本的一条统计。键名不声称单位：数值是毫秒还是秒，只看 `unit`。
 *
 * 后端曾经对所有指标都发 `p50_ms / budget_ms`，而 `ingest_end_to_end_seconds` 记的是秒，
 * 于是 0.019（秒）配着 `_ms` 的键名出去，按键名读的一方差 1000 倍——Prometheus 的
 * `aegis_latency_ms` 直方图当时也在这么读它。现在单位由账本自己声明。
 */
export interface LatencyStats {
  count: number
  /** 账本声明的单位，只可能是 'ms' 或 's'；其它值一律由 unitOfMetric 抛错，不猜。 */
  unit: string
  p50: number
  p95: number
  p99: number
  max: number
  mean: number
  budget?: number
  breaches?: number
  breach_rate?: number
}

export interface LatencyReport {
  sla_thresholds: Record<string, number>
  metrics: Record<string, LatencyStats>
  collaboration: { transactions: number; success_rate: number | null; target: number; pass: boolean }
  violations: Record<string, number>
  gateway_counters: Record<string, number>
  store: Record<string, number>
}

export interface DrillResponse {
  ingest: {
    readings: number
    sources_ok: string[]
    sources_failed: Record<string, string>
    published: number
    max_ingest_latency_seconds: number
  }
  chains: ChainSummary[]
  regions: number
  note?: string
}

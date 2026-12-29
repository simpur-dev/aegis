/**
 * 灾种闭环契约层（后端 `POST /api/v1/hazards/workflow`，`backend/src/aegis/api/routers/hazards.py`）。
 *
 * 隔离边界同 `@/api/simulation.ts` / `@/api/reports.ts`：自带 axios 实例与错误包装，
 * **不**从 `@/api/client` 导入符号；凭据由 `installServiceToken` 统一携带。
 *
 * 后端事实（决定这里能声明什么）：
 * - 闭环是**同步**请求：一条 `POST` 等完五条腿才交回报告，所以 axios 超时必须放到
 *   覆盖后端 `timeout_ms` 上限（600 000ms）再加余量，否则大闭环会被前端先掐断。
 * - `hazard_type` 显式必填，取值域是五类灾种标准键（`hazard_registry.py:SUPPORTED_HAZARDS`）；
 *   前端用 `@/api/types` 的 `HazardType` 标准键直发（后端可归一化中文，但标准键更稳）。
 * - `task_type` 是受控词表（六类，`manager_agent/state.py:TASK_TYPES`）；`simulation_only` /
 *   `warning_only` / `feedback_only` 需要外部直供上游交付物，而本端点不接收交付物入参，
 *   经 HTTP 发起通常得到 `insufficient_data` / `MISSING_DEPENDENCY`——这是后端真实行为，
 *   前端如实展示，不替它"补一个上游"。
 * - 报告里 `agent_status` / `error_history` / `agent_call_log` 是各 Agent 状态与错误定位的真源；
 *   五份交付物（data_result 等）原样带回，收窄成"一段总结"等于把产物扔了。
 */

import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'
import { researchRequest } from './access'

import { installServiceToken } from '@/api/serviceToken'
import { describeValidationDetail } from '@/utils/validationDetail'

// 闭环 deadline 上限 600s（hazards.py:_MAX_DEADLINE_MS）+ 余量；同步接口，超时必须比后端宽。
const http = axios.create({ baseURL: '/', timeout: 660_000 })
installServiceToken(http)

export const HAZARD_ENDPOINT = '/api/v1/hazards/workflow'
/** 多灾种入口（阶段 18）：每个灾种独立跑完整闭环，不合并成单一结论。 */
export const HAZARD_MULTI_ENDPOINT = '/api/v1/hazards/workflow/multi'
export const HAZARD_IMAGE_ENDPOINT = '/api/v1/hazards/images'

/** 单张图片元数据（后端 `agents/hazards/user_image.py:save_image`）。 */
export interface HazardImageMeta {
  image_id: string
  filename: string
  content_type: string
  size_bytes: number
  sha256: string
  uploaded_at: string
  vision_analysis?: { status?: string; model?: string; note?: string }
}

export const HAZARD_IMAGE_LIMITS = {
  /** 与后端 `MAX_IMAGE_BYTES` 对齐（20MB）。 */
  max_bytes: 20 * 1024 * 1024,
  /** 与 `HazardWorkflowRequest.image_ids` 的 max_length 对齐。 */
  max_count: 6,
  accept: 'image/jpeg,image/png,image/webp',
  accept_ext: '.jpg,.jpeg,.png,.webp',
} as const

/** 上传单张图片：走同一 axios 实例（自动带服务令牌）。 */
export async function uploadHazardImage(file: File): Promise<HazardImageMeta> {
  const form = new FormData()
  form.append('file', file)
  try {
    const response = await researchRequest<HazardImageMeta>(http, {
      url: HAZARD_IMAGE_ENDPOINT,
      method: 'post',
      data: form,
    })
    return response.data
  } catch (error) {
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data
      const reason = describeValidationDetail(detail, { file: '图片文件' })
      throw new HazardApiError(status, reason === '' ? `图片上传失败（HTTP ${status}）` : `图片上传失败：${reason}`, detail)
    }
    throw error
  }
}

/** 删除已上传图片（失败不抛出，前端按"本地移除 + 提示"处理）。 */
export async function deleteHazardImage(imageId: string): Promise<void> {
  await researchRequest(http, { url: `${HAZARD_IMAGE_ENDPOINT}/${encodeURIComponent(imageId)}`, method: 'delete' })
}

export class HazardApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = 'HazardApiError'
    this.status = status
    this.detail = detail
  }
}

export const HAZARD_FIELD_LABELS: Record<string, string> = {
  hazard_type: '灾种',
  task_type: '任务类型',
  region: '区域',
  user_request: '研究请求',
  event_id: '事件编号',
  analysis_time: '研判时间',
  timeout_ms: '超时预算',
}

/** 422 拼成一行中文原因（字段名用页面上的叫法），其余状态直接给 message。 */
export function describeHazardError(error: unknown): string {
  if (!(error instanceof HazardApiError)) return error instanceof Error ? error.message : String(error)
  if (error.status !== 422) return error.message
  const text = describeValidationDetail(error.detail, HAZARD_FIELD_LABELS)
  return text === '' ? error.message : text
}

async function dispatch<T>(instance: AxiosInstance, config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await researchRequest<T>(instance, config)
    return response.data
  } catch (error) {
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data
      const prefix = `研究闭环接口调用失败（HTTP ${status}）`
      if (detail === undefined) throw new HazardApiError(status, `${prefix}：${error.message}`, undefined)
      const reason = describeValidationDetail(detail, HAZARD_FIELD_LABELS)
      throw new HazardApiError(status, reason === '' ? `${prefix}：${error.message}` : `${prefix}：${reason}`, detail)
    }
    throw error
  }
}

// ---------- 请求体（`api/routers/hazards.py` 的 HazardWorkflowRequest 逐格抄来） ----------

export const HAZARD_TASK_TYPES = [
  'full_analysis',
  'data_only',
  'risk_only',
  'simulation_only',
  'warning_only',
  'feedback_only',
] as const
export type HazardTaskType = (typeof HAZARD_TASK_TYPES)[number]

export type HazardAgentId = 'data_agent' | 'research_agent' | 'risk_agent' | 'simulation_agent' | 'warning_agent' | 'feedback_agent'

export type StudyKind = 'auto' | 'history' | 'terrain' | 'susceptibility' | 'reconstruction' | 'live' | 'standard'

export interface HazardWorkflowBody {
  study_kind?: StudyKind
  hazard_type: string
  task_type: HazardTaskType
  region: string
  user_request: string
  event_id: string
  analysis_time: string
  require_simulation: boolean
  preset_scenario_configs: Record<string, unknown>[]
  /** 可选：已上传图片 id（纯文本分析时为空数组）。 */
  image_ids: string[]
  timeout_ms: number
}

/** 取值域：逐格抄自 `HazardWorkflowRequest` 的 Field（min/max/pattern）。 */
export const HAZARD_LIMITS = {
  hazard_type: { min: 2, max: 32 },
  region: { max: 64 },
  user_request: { max: 2000 },
  event_id: { pattern: /^(evt_[0-9a-f]{12})?$/ },
  analysis_time: { max: 40 },
  preset_scenario_configs: { max: 16 },
  timeout_ms: { min: 5_000, max: 600_000 },
} as const

/** 后端默认值（`HazardWorkflowRequest` 各格 Field default）：表单初值取它，前端不自估任何数。 */
export const HAZARD_DEFAULTS: HazardWorkflowBody = {
  hazard_type: 'debris_flow',
  task_type: 'full_analysis',
  region: '',
  user_request: '',
  event_id: '',
  analysis_time: '',
  require_simulation: false,
  preset_scenario_configs: [],
  image_ids: [],
  timeout_ms: 300_000,
}

/** 表单草稿：文本格清空给空串、布尔格给布尔、超时给数字；收敛只在 `toHazardWorkflowBody` 一处。 */
export type HazardDraft = {
  study_kind?: StudyKind
  hazard_type: string
  task_type: string
  region: string
  user_request: string
  event_id: string
  analysis_time: string
  require_simulation: boolean
  timeout_ms: number | null
  /** 已上传图片 id（可选功能；为空时按纯文本流程）。 */
  image_ids: string[]
}

export function emptyHazardDraft(): HazardDraft {
  return {
    hazard_type: HAZARD_DEFAULTS.hazard_type,
    task_type: HAZARD_DEFAULTS.task_type,
    region: '',
    user_request: '',
    event_id: '',
    analysis_time: '',
    require_simulation: false,
    timeout_ms: null,
    image_ids: [],
  }
}

/** 缺格回落到后端默认值（不是前端自估的数）；越界不裁，交给 `preflightHazardWorkflow` 拦。 */
export function toHazardWorkflowBody(draft: HazardDraft): HazardWorkflowBody {
  const text = (value: string | undefined, max: number): string => (value ?? '').trim().slice(0, max)
  const body: HazardWorkflowBody = {
    ...(draft.study_kind ? { study_kind: draft.study_kind } : {}),
    hazard_type: text(draft.hazard_type, HAZARD_LIMITS.hazard_type.max),
    task_type: (HAZARD_TASK_TYPES as readonly string[]).includes(draft.task_type)
      ? (draft.task_type as HazardTaskType)
      : HAZARD_DEFAULTS.task_type,
    region: text(draft.region, HAZARD_LIMITS.region.max),
    user_request: text(draft.user_request, HAZARD_LIMITS.user_request.max),
    event_id: text(draft.event_id, 40),
    analysis_time: text(draft.analysis_time, HAZARD_LIMITS.analysis_time.max),
    require_simulation: draft.require_simulation,
    preset_scenario_configs: [],
    image_ids: [...(draft.image_ids ?? [])].slice(0, HAZARD_IMAGE_LIMITS.max_count),
    timeout_ms:
      typeof draft.timeout_ms === 'number' && Number.isFinite(draft.timeout_ms)
        ? draft.timeout_ms
        : HAZARD_DEFAULTS.timeout_ms,
  }
  return body
}

/**
 * 发出前按后端口径本地挡一次（`api/simulation.ts` 同一手法）。
 * 这一页最先要拦的是 `hazard_type` 留空：后端显式必填（闭环不猜灾种）。
 * 返回空串表示可以发。
 */
export function preflightHazardWorkflow(body: HazardWorkflowBody): string {
  if (body.study_kind && !['standard', 'auto', 'live'].includes(body.study_kind) && !body.region) {
    return '请填写研究区域，以便按位置核对历史事件和环境资料。'
  }
  const hazard = body.hazard_type.trim()
  if (hazard.length < HAZARD_LIMITS.hazard_type.min) {
    return `${HAZARD_FIELD_LABELS.hazard_type}是必填项：闭环不猜灾种。`
  }
  if (hazard.length > HAZARD_LIMITS.hazard_type.max) {
    return `${HAZARD_FIELD_LABELS.hazard_type} ${hazard.length} 字，超过后端的 ${HAZARD_LIMITS.hazard_type.max} 字上限。`
  }
  if (!(HAZARD_TASK_TYPES as readonly string[]).includes(body.task_type)) {
    return `${HAZARD_FIELD_LABELS.task_type}「${body.task_type}」不在后端受控词表里（${HAZARD_TASK_TYPES.join(' / ')}）。`
  }
  if (body.region.length > HAZARD_LIMITS.region.max) {
    return `${HAZARD_FIELD_LABELS.region} ${body.region.length} 字，超过后端的 ${HAZARD_LIMITS.region.max} 字上限。`
  }
  if (body.user_request.length > HAZARD_LIMITS.user_request.max) {
    return `${HAZARD_FIELD_LABELS.user_request} ${body.user_request.length} 字，超过后端的 ${HAZARD_LIMITS.user_request.max} 字上限。`
  }
  if (body.analysis_time.length > HAZARD_LIMITS.analysis_time.max) {
    return `${HAZARD_FIELD_LABELS.analysis_time} ${body.analysis_time.length} 字，超过后端的 ${HAZARD_LIMITS.analysis_time.max} 字上限。`
  }
  if (body.event_id !== '' && !HAZARD_LIMITS.event_id.pattern.test(body.event_id)) {
    return `${HAZARD_FIELD_LABELS.event_id}「${body.event_id}」形状不合法：留空或形如 evt_ 后接 12 位十六进制。`
  }
  if (body.timeout_ms < HAZARD_LIMITS.timeout_ms.min || body.timeout_ms > HAZARD_LIMITS.timeout_ms.max) {
    return `${HAZARD_FIELD_LABELS.timeout_ms} ${body.timeout_ms} 超出后端的 ${HAZARD_LIMITS.timeout_ms.min}..${HAZARD_LIMITS.timeout_ms.max}。`
  }
  return ''
}

// ---------- 响应体 ----------

export interface AgentCallLogEntry {
  agent: string
  attempt: number
  status: string
  error: string | null
  elapsed_s: number
}

export interface ErrorHistoryEntry {
  agent: string
  error_type: string
  message: string
  attempt: number
  fatal: boolean
}

export interface ExecutionSummary {
  execution_plan: string[]
  plan_rationale?: string
  dynamic_adjustments?: { when: string; agent: string; action: string; reason: string }[]
  completed_agents: string[]
  failed_agents: string[]
  skipped_agents: string[]
  retry_counts: Record<string, number>
  total_retries: number
  feedback_loop_count: number
  agent_call_log: AgentCallLogEntry[]
}

export interface MockDisclosure {
  data_is_mock?: boolean | null
  data_source?: string | null
  risk_is_mock?: boolean | null
  risk_rule_version?: string | null
  simulation_is_real_prediction?: boolean | null
  warning_mock_only?: boolean | null
  note?: string
}

export interface FeedbackReview {
  feedback_loop_count: number
  max_feedback_loops: number
  rerun_plan: string[]
  decisions: unknown[]
  note: string
}

export interface QualitativeBasisDto {
  rule?: string
  signal?: string
  detail?: string
  weight?: number
  evidence_refs?: string[]
}

export interface HistoricalCaseDto {
  event_id?: string
  time?: string
  region?: string
  trigger?: string
  size?: string
  fatality_count?: number | null
  source_name?: string
}

export interface HazardConditionDto {
  key?: string
  label?: string
  role?: 'decisive' | 'supporting' | string
  status?: 'supported' | 'not_supported' | 'unknown' | string
  evidence?: string
  criterion_basis?: string
}

/** 在线逐小时降水指标（后端 `live_precipitation.py:summarize`）。 */
export interface PrecipitationMetricsDto {
  provider?: string
  source_name?: string
  source_url?: string
  fetched_at?: string
  variable?: 'rain' | 'precipitation' | string
  unit?: string
  data_kind?: 'recent_model_past' | string
  is_observation?: boolean
  is_forecast?: boolean
  is_mock?: boolean
  temporal_resolution?: string
  spatial_resolution?: string
  point?: {
    matched_name?: string
    adcode?: string
    latitude?: number
    longitude?: number
    point_kind?: string
    representativeness?: string
  }
  window_hours?: number
  coverage_ratio?: number
  complete?: boolean
  missing_hours?: number
  missing_periods?: { start?: string; end?: string; hours?: number; reason?: string }[]
  observation_start?: string | null
  observation_end?: string | null
  latest_observation_time?: string | null
  latest_lag_hours?: number | null
  stale?: boolean
  sum_24h_mm?: number | null
  coverage_24h?: number
  complete_24h?: boolean
  sum_72h_mm?: number | null
  coverage_72h?: number
  complete_72h?: boolean
  sum_window_mm?: number | null
  max_hourly_mm?: number | null
  max_hourly_time?: string | null
  rain_hours?: number
  dry_hours?: number
  continuous_rain?: { start?: string; end?: string; hours?: number; sum_mm?: number } | null
}

/** 证据摘要（后端 `manager_agent/nodes/finalize_node.py:_evidence_summary`）。 */
export interface EvidenceSummaryDto {
  historical_case_count?: number
  historical_time_span?: { earliest_year?: number | null; latest_year?: number | null; latest_age_years?: number | null }
  historical_max_size?: string
  historical_reference_cases?: HistoricalCaseDto[]
  trigger_matched_events?: number
  environment_available?: boolean
  environment_factors?: Record<string, unknown>
  environment_unavailable?: string[]
  environment_precipitation?: PrecipitationMetricsDto
  environment_background?: {
    daily_max_mm?: number
    daily_p99_mm?: number
    sample_days?: number
    years?: string[]
    proxy?: boolean
    note?: string
  }
  assessment_path?: string
  qualitative_basis?: QualitativeBasisDto[]
  qualitative_confidence?: number | null
  /** 证据充分度分级（替代虚假置信度百分比）。 */
  evidence_sufficiency?: 'sufficient' | 'partial' | 'insufficient' | string
  evidence_sufficiency_label?: string
  level_reason?: string
  /** 评价范围：hazard_only=仅危险性（无承灾体数据）。 */
  scope?: string
  scope_note?: string
  conditions?: HazardConditionDto[]
  missing_key_data?: string[]
  decisive_missing?: string[]
  cross_check?: { quantitative_level?: string; qualitative_level?: string; agreement?: string; note?: string } | null
  /** 跨区域相似案例（阶段 2）：与本区统计严格分开，逐条 is_local=false。 */
  cross_region_analog_count?: number
  cross_region_analogs?: {
    case_id?: string
    time?: string | null
    region?: string
    country?: string
    trigger_raw?: string
    magnitude?: string
    similarity_score?: number | null
    features_used?: string[]
    features_missing?: string[]
    source_dataset?: string
    source_file?: string
    source_name?: string
    source_link?: string
    is_local?: boolean
  }[]
  analog_notes?: string[]
  analog_pool_stats?: Record<string, unknown>
  /** 在线气象指标块（阶段 3）：气温/新雪/雪深/风/零度层，模型回算而非实测。 */
  weather?: Record<string, unknown>
  /** Sentinel-2 光学遥感指标块（阶段 8）：卫星反演，非地面实测。 */
  remote_sensing?: RemoteSensingDto
  /** ESA WorldCover 2021 土地覆盖（卫星产品，只给类别占比，不做风险判断）。 */
  land_cover?: LandCoverDto
  /** 河网/冰川矢量可用性与覆盖范围（阶段 10）：只提供空间证据，不构成灾害结论。 */
  vectors?: VectorEvidenceDto
}

/** 土地覆盖指标块（后端 `landcover_probe.py`）。 */
export interface LandCoverDto {
  provider?: string
  license?: string
  doi?: string
  url?: string
  tile?: string
  product_year?: number
  data_kind?: string
  is_station_observation?: boolean
  is_forecast?: boolean
  is_mock?: boolean
  crs_epsg?: number | null
  resolution_m?: number
  window_radius_m?: number
  valid_pixel_ratio?: number
  class_fractions?: Record<string, number>
  class_counts?: Record<string, number>
  unknown_class_codes?: number[]
  limitations?: string[]
}

/** 河网/冰川矢量证据块（后端 `finalize_node.py:_vector_evidence`）。 */
export interface VectorEvidenceDto {
  available?: boolean
  reason?: string
  checked_at?: string
  query?: {
    region?: string
    radius_km?: number
    point?: {
      matched_name?: string
      latitude?: number
      longitude?: number
      point_kind?: string
      representativeness?: string
      source_name?: string
    }
  }
  sources?: Record<string, VectorSourceDto>
  semantics_note?: string
}

export interface VectorSourceDto {
  name?: string
  url?: string
  version?: string
  license?: string
  citation?: string
  crs?: string
  geometry?: string
  available?: boolean
  reason?: string
  feature_count_total?: number | null
  feature_count_in_window?: number | null
  read_status?: string
  coverage?: { radius_km?: number; query_bbox?: number[] }
  validation?: {
    invalid_geometry_count?: number
    invalid_header_bbox_count?: number
    window_truncated?: boolean
  }
}

/** 遥感指标块（后端 `satellite_probe.py`）。 */
export interface RemoteSensingDto {
  provider?: string
  license?: string
  item_id?: string
  acquisition_time?: string
  cloud_cover?: number | null
  processing_baseline?: string
  data_kind?: string
  is_station_observation?: boolean
  is_forecast?: boolean
  is_mock?: boolean
  crs_epsg?: number | null
  resolution_m?: Record<string, number>
  window_radius_m?: number
  valid_pixel_ratio?: number
  scl_class_fractions?: Record<string, number>
  ndvi?: IndexStatsDto
  ndsi?: IndexStatsDto
  ndwi?: IndexStatsDto
  index_validity_note?: string
  requests?: number
  bytes_fetched?: number
  limitations?: string[]
  /** 两期影像统计量差值（多时相）：只给差值，不做变化解释。 */
  change?: RemoteSensingChangeDto
}

/** 多时相变化块（后端 `satellite_probe.py:_change_block`）。 */
export interface RemoteSensingChangeDto {
  available?: boolean
  reason?: string
  span_days?: number | null
  earlier?: RemoteSensingSceneDto
  later?: RemoteSensingSceneDto
  delta?: {
    ndvi?: { mean?: number | null; median?: number | null }
    ndsi?: { mean?: number | null; median?: number | null }
    ndwi?: { mean?: number | null; median?: number | null }
    scl_class_fractions?: Record<string, number>
  }
  note?: string
}

export interface RemoteSensingSceneDto {
  item_id?: string
  acquisition_time?: string
  cloud_cover?: number | null
  valid_pixel_ratio?: number
  scl_class_fractions?: Record<string, number>
  ndvi?: IndexStatsDto
  ndsi?: IndexStatsDto
  ndwi?: IndexStatsDto
}

export interface IndexStatsDto {
  count?: number
  mean?: number | null
  median?: number | null
  p10?: number | null
  p90?: number | null
  excluded_ratio?: number
}

/** 研究意图（后端 `hazards/research_intent.py`）。 */
export interface ResearchIntentDto {
  analyzed?: boolean
  question_summary?: string
  focus?: string
  region?: string
  time_window_days?: number | null
  triggers?: string[]
  data_needs?: string[]
}

export interface AdviceItemDto {
  text?: string
  kb_ref?: string
  basis_label?: string
}

export interface KnowledgeRefDto {
  id?: string
  scenario?: string
  source_type?: string
  source_name?: string
  version?: string
  cited?: boolean
}

/** 个性化防范建议草稿（后端 `manager_agent/nodes/finalize_node.py:_build_response_advice`）。 */
export interface ResponseAdviceDto {
  advice?: AdviceItemDto[]
  knowledge_refs?: KnowledgeRefDto[]
  generated_by?: string
  llm_used?: boolean
  notices?: string[]
  kb_version?: string
  review_id?: string
  review_status?: string
  is_formal?: boolean
  note?: string
}

/** 叙述性报告的一节（后端 `finalize_node.py:_build_narrative`）。 */
export interface NarrativeSectionDto {
  id?: string
  title?: string
  paragraphs?: string[]
  evidence_refs?: string[]
}

/** 结论→证据→来源索引的一条（后端 `finalize_node.py:_build_evidence_index`）。 */
export interface EvidenceIndexEntryDto {
  ref?: string
  kind?: string
  label?: string
  url?: string
  note?: string
}

/** 用户可读研判报告（后端 `finalize_node.py:_build_user_report`）。 */
export interface UserReportDto {
  title?: string
  region?: string
  overall_conclusion?: string
  risk_level?: string
  evidence_sufficiency?: string
  narrative?: NarrativeSectionDto[]
  evidence_index?: EvidenceIndexEntryDto[]
  [key: string]: unknown
}

/** 八段式报告文档（阶段 18）：后端 `manager_agent/report_document.py` 的产物。 */
export interface ReportDocumentSection {
  id: string
  title: string
  [key: string]: unknown
}

export interface ReportDocument {
  schema: string
  generated_at?: string
  sections: ReportDocumentSection[]
  disclaimer?: string
  capability_limits?: string[]
  error?: string
}

/** 结论状态（阶段 19 / P4）：未定级绝不能被读成低风险/无风险。 */
export interface AssessmentOutcomeDto {
  outcome:
    | 'no_significant_risk_evidence'
    | 'insufficient_evidence'
    | 'data_unavailable'
    | 'assessment_failed'
    | 'not_assessed'
    | 'assessed'
  label: string
  reason: string
  is_low_risk: boolean
  has_level: boolean
}

export interface StudyCitation {
  number: number
  topic: string
  application: string
  excerpt: string
  excerpt_sha256: string
  title: string
  publication: string
  section: string
  page: number
  locator: string
  extraction: string
  doi: string
  file: string
  sha256: string
  scope: 'reference_only'
}

export interface LiteraturePage {
  title: string
  page: number
  locator: string
  matches: number
  topics: string[]
}

export function findLiteraturePages(q: string, version: string, signal: AbortSignal) {
  return dispatch<{ hits: LiteraturePage[]; version: string }>(http, {
    url: '/api/v1/hazards/literature/pages', method: 'GET', params: { q, version }, signal, timeout: 8000,
  })
}

export interface StudySummary {
  kind: StudyKind
  title: string
  hazard: string
  region: string
  label: string
  status: string
  summary: string
  date?: string
  radius_km?: number
  event_count?: number
  metrics: { label: string; value: number; unit: string }[]
  findings: string[]
  limitations: string[]
  timeline: { event_id: string; time?: string; latitude?: number; longitude?: number; source_name?: string }[]
  zones?: { area_id: string; area_label: string; historical_event_ids?: string[] }[]
  inventory?: { file: string; title: string; count: number; license: string; nearest: { id: string; km: number }[] }[]
  bibliography?: { file: string; sha256: string }[]
  citations?: StudyCitation[]
  citation_note?: string
  citation_status?: 'ready' | 'unavailable' | 'invalid'
  rain?: { source: string; note: string; series?: { name: string; lat: number; lon: number; values: (number | null)[] }[] }
  audit: { label: string; passed: boolean }[]
  sources: { file: string; sha256: string }[]
  version?: string
}

export interface FinalReport {
  study?: StudySummary
  event_id?: string
  hazard_type?: string
  task_type?: string
  region?: string
  analysis_time?: string
  task_status?: string
  finished_at?: string
  agent_status?: Record<string, string>
  results_present?: Record<string, boolean>
  execution_summary?: ExecutionSummary
  error_history?: ErrorHistoryEntry[]
  unresolved_issues?: { agent: string; type: string; message: string }[]
  human_review_required?: boolean
  feedback_review?: FeedbackReview
  mock_disclosure?: MockDisclosure
  capability_limits?: string[]
  research_intent?: ResearchIntentDto
  evidence_summary?: EvidenceSummaryDto
  response_advice?: ResponseAdviceDto
  user_report?: UserReportDto
  /** 八段式报告文档；老版本出口没有它时，页面按"未产出文档"降级。 */
  report_document?: ReportDocument
  /** 结论状态（阶段 19 / P4）。 */
  assessment_outcome?: AssessmentOutcomeDto
  /** 返工意见与回执（阶段 18）。 */
  revision_review?: { requests?: unknown[]; risk_response?: Record<string, unknown>; note?: string }
  summary_text?: string
  llm_summary?: string
  llm_summary_used_llm?: boolean
  /** Mock 替身出口（`agents/mock.py:_hazard_workflow`）的简化字段：一句说明 + 是否 mock。 */
  summary?: string
  mock_only?: boolean
}

export interface RegionFilterDto {
  region?: string
  applied?: boolean
  tokens?: string[]
  matched?: number
  catalog_candidates?: number
}

export function resolveStudyRegion(regionCode: string): Promise<{ region: string | null; region_code: string }> {
  return dispatch(http, {
    url: '/api/v1/hazards/study-region', method: 'GET', params: { region_code: regionCode }, timeout: 6000,
  })
}

export interface HazardWorkflowReport {
  origin?: string
  review_error?: string
  event_id: string
  hazard_type: string
  region: string
  task_status: string
  agent_status: Record<string, string>
  human_review_required: boolean
  final_report: FinalReport
  error_message: string
  /** 区域过滤事实（后端 `manager_agent/main.py:_build_payload` 提到顶层）：
   *  `applied=true` 表示这次取数按用户填的区域筛过，`matched/catalog_candidates` 是命中数。 */
  region_filter?: RegionFilterDto
  /** 五份交付物为可选增值：老版本出口不随报告带回，渲染层降级为「本轮未产出交付物」。 */
  data_result?: Record<string, unknown>
  research_result?: Record<string, unknown>
  risk_result?: Record<string, unknown>
  simulation_result?: Record<string, unknown>
  warning_result?: Record<string, unknown>
  feedback_result?: Record<string, unknown>
  /** 部分出口（如 mock 替身）把执行计划与错误历史放在顶层，而非 final_report.execution_summary 内。 */
  execution_plan?: string[]
  error_history?: ErrorHistoryEntry[]
  /** 返工替换下来的上一版交付物（阶段 1）：返工失败时靠它找回成果，仅供审计。 */
  superseded_results?: Record<string, unknown>
}

const REQUIRED_TOP_KEYS: (keyof HazardWorkflowReport)[] = ['event_id', 'task_status', 'agent_status', 'final_report']

/**
 * 报告进渲染层前的边界校验（`requireSimulationReport` 同一手法）：
 * 渲染层拿不到这些键会直接抛或把"没跑成"渲染成"空表"；缺键在边界判读失败，
 * 比"显示成空结果"更诚实——空结果会让人以为闭环跑完却什么都没产出。
 *
 * 五份交付物（data_result 等）是可选增值：后端老版本出口不带它们时，渲染层按
 * 「本轮未产出交付物」降级，不整页拒绝——任务状态、各 Agent 状态与错误定位都在
 * `final_report` 里，那才是闭环报告的真源。
 */
export function requireHazardWorkflowReport(raw: unknown): HazardWorkflowReport {
  const data = (raw ?? {}) as Partial<HazardWorkflowReport>
  const missing = REQUIRED_TOP_KEYS.filter((key) => data[key] === undefined)
  if (missing.length > 0) {
    throw new HazardApiError(502, `闭环报告缺键：${missing.join(' / ')}（出口形状与页面契约不一致，这页拒绝猜）`, raw)
  }
  const report = data as HazardWorkflowReport
  if (typeof report.final_report !== 'object' || report.final_report === null) {
    throw new HazardApiError(502, '闭环报告的 final_report 不是对象：无法呈现各 Agent 执行摘要', raw)
  }
  return {
    ...report,
    data_result: report.data_result ?? {},
    risk_result: report.risk_result ?? {},
    simulation_result: report.simulation_result ?? {},
    warning_result: report.warning_result ?? {},
    feedback_result: report.feedback_result ?? {},
  }
}

// ---------- 多灾种（阶段 18） ----------

export interface HazardMultiWorkflowBody {
  study_kind?: StudyKind
  /** 显式指定的灾种；留空表示"由研究内容自动识别"（后端只认五类，识别不到会 422）。 */
  hazard_types: string[]
  hazard_type?: string
  task_type?: string
  region: string
  user_request: string
  event_id?: string
  analysis_time?: string
  require_simulation?: boolean
  timeout_ms?: number | null
  image_ids?: string[]
}

export interface HazardMultiWorkflowResponse {
  region: string
  user_request: string
  hazard_types: string[]
  hazard_resolution: {
    hazards: string[]
    method: string
    invalid?: string[]
    inferred?: Record<string, unknown>
    note?: string
  }
  results: HazardWorkflowReport[]
  aggregate: {
    task_status: string
    completed_hazards: string[]
    produced_hazards?: string[]
    failed_hazards: string[]
    human_review_required: boolean
    note: string
    /** 各灾种结论（阶段 20 结论先行）：前端先看这一屏 */
    conclusions?: {
      hazard_type: string
      task_status: string
      headline: string
      level_code?: string
      level_cn?: string
      level_rank?: number
      level_note?: string
      outcome?: { outcome?: string; label?: string; reason?: string }
      condition_signal?: { level?: string; reason?: string }
      key_gaps?: string[]
      top_requests?: string[]
      banner?: string
    }[]
  }
}

/** 异步任务和多灾种条目都可能只返回失败摘要。保留原始的可选交付物。 */
export function normalizeHazardResult(item: unknown): HazardWorkflowReport {
  const entry = (item ?? {}) as Partial<HazardWorkflowReport>
  return {
    ...entry,
    event_id: entry.event_id ?? '',
    hazard_type: entry.hazard_type ?? '',
    region: entry.region ?? '',
    task_status: entry.task_status ?? 'failed',
    agent_status: entry.agent_status ?? {},
    human_review_required: entry.human_review_required ?? false,
    final_report: entry.final_report ?? {},
    error_message: entry.error_message ?? '',
  }
}

/**
 * 多灾种响应的边界校验：只要求 `results` 是数组；单个灾种失败时后端会回一个
 * `task_status=failed` 的桩（可能没有 event_id），这里**不**用单灾种的严格校验去拒绝它——
 * 把失败的那个灾种如实显示成失败，比整页拒绝更诚实。
 */
export function requireHazardMultiResponse(raw: unknown): HazardMultiWorkflowResponse {
  const data = (raw ?? {}) as Partial<HazardMultiWorkflowResponse>
  if (!Array.isArray(data.results)) {
    throw new HazardApiError(502, '多灾种响应缺 results 数组（出口形状与页面契约不一致，这页拒绝猜）', raw)
  }
  const results = data.results.map(normalizeHazardResult)
  return {
    region: data.region ?? '',
    user_request: data.user_request ?? '',
    hazard_types: data.hazard_types ?? [],
    hazard_resolution: data.hazard_resolution ?? { hazards: [], method: 'unknown' },
    results,
    aggregate: data.aggregate ?? {
      task_status: 'failed',
      completed_hazards: [],
      failed_hazards: [],
      human_review_required: false,
      note: '',
    },
  }
}

/** 工厂：生产用默认实例，测试注入桩适配器（全程离线，同 `api/simulation.ts` 的手法）。 */
export function createHazardApiClient(instance: AxiosInstance) {
  return {
    run(body: HazardWorkflowBody): Promise<HazardWorkflowReport> {
      const config: AxiosRequestConfig = { url: HAZARD_ENDPOINT, method: 'POST', data: body }
      return dispatch<unknown>(instance, config).then(requireHazardWorkflowReport)
    },
  }
}

export const hazardClient = createHazardApiClient(http)

export function runHazardWorkflow(body: HazardWorkflowBody): Promise<HazardWorkflowReport> {
  return hazardClient.run(body)
}

export function createHazardMultiApiClient(instance: AxiosInstance) {
  return {
    run(body: HazardMultiWorkflowBody): Promise<HazardMultiWorkflowResponse> {
      const config: AxiosRequestConfig = { url: HAZARD_MULTI_ENDPOINT, method: 'POST', data: body }
      return dispatch<unknown>(instance, config).then(requireHazardMultiResponse)
    },
  }
}

export const hazardMultiClient = createHazardMultiApiClient(http)

export function runHazardWorkflowMulti(body: HazardMultiWorkflowBody): Promise<HazardMultiWorkflowResponse> {
  return hazardMultiClient.run(body)
}

/**
 * 现场信息台账接口（后端 `api/routers/field_reports.py`）。
 *
 * 隔离边界同 `@/api/reports.ts`：自带 axios 实例与错误包装，不从 `@/api/client` 取符号。
 * 核签动作不在这里再包一层：它走工作流决策接口 `POST /api/v1/workflow/instances/{id}/nodes/{node}/decision`
 * （需 X-Aegis-Operator 席位头），本客户端只读结论、追加补充信息（无需席位）。
 *
 * 后端事实：
 * - 列表 `GET /api/v1/field-reports?limit=&region_code=` → `FieldReportBoard`（`count/total/window/truncated/status_counts/persistent`）；
 * - 详情 `GET /api/v1/field-reports/{report_id}` → `FieldReportView`（含 `review` 与 `supplements`）；
 * - 补充 `POST /api/v1/field-reports/{report_id}/supplements` body `{author 2..64, note 2..500}`，
 *   返回追加后的完整 `FieldReportView`；不存在 404、达上限 409、台账不可用 503。
 * - `status` 四态：filed（已受理）/ needs_review（待核实）/ reviewed（已核实）/ review_unavailable（待核实 · 无核签单）。
 */

import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'

import { installServiceToken } from '@/api/serviceToken'
import type { HazardType, RiskLevel } from '@/api/types'
import { describeValidationDetail, type FieldLabels } from '@/utils/validationDetail'

const http = axios.create({ baseURL: '/', timeout: 20_000 })
installServiceToken(http)

export const FIELD_REPORT_ENDPOINTS = {
  list: '/api/v1/field-reports',
  detail: (reportId: string) => `/api/v1/field-reports/${encodeURIComponent(reportId)}`,
  supplements: (reportId: string) => `/api/v1/field-reports/${encodeURIComponent(reportId)}/supplements`,
} as const

export type FieldReportStatus = 'filed' | 'needs_review' | 'reviewed' | 'review_unavailable'
export type ReviewState = 'not_required' | 'pending' | 'approved' | 'adjusted' | 'rejected' | 'missing' | 'unavailable'
export type ReviewChoice = 'approve' | 'adjust' | 'reject'

export const FIELD_REPORT_STATUS_LABELS: Record<FieldReportStatus, string> = {
  filed: '已受理',
  needs_review: '待核实',
  reviewed: '已核实',
  review_unavailable: '待核实 · 无核签单',
}

/** 汇总条与筛选的固定顺序：需要人动手的排前面。 */
export const FIELD_REPORT_STATUS_ORDER: readonly FieldReportStatus[] = [
  'needs_review',
  'reviewed',
  'filed',
  'review_unavailable',
]

export const REVIEW_CHOICE_LABELS: Record<ReviewChoice, string> = {
  approve: '通过',
  adjust: '更正',
  reject: '驳回',
}

export const SUPPLEMENT_LIMITS = {
  author: { min: 2, max: 64 },
  note: { min: 2, max: 500 },
} as const

export const FIELD_REPORT_FIELD_LABELS: FieldLabels = {
  limit: '条数',
  region_code: '区划代码',
  report_id: '现场信息编号',
  author: '补充人',
  note: '补充内容',
}

export class FieldReportApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = 'FieldReportApiError'
    this.status = status
    this.detail = detail
  }

  get code(): string {
    const record = (this.detail ?? {}) as Record<string, unknown>
    const nested = (record.detail ?? record) as Record<string, unknown>
    return typeof nested?.code === 'string' ? nested.code : ''
  }

  get unavailable(): boolean {
    return this.status === 503 || this.code === 'E_FIELD_REPORTS_UNAVAILABLE'
  }

  get notFound(): boolean {
    return this.status === 404 || this.code === 'E_FIELD_REPORT_NOT_FOUND'
  }

  get limitReached(): boolean {
    return this.status === 409 || this.code === 'E_FIELD_REPORT_SUPPLEMENT_LIMIT'
  }
}

export interface FieldReportSupplementDto {
  supplement_id: string
  author: string
  note: string
  created_at: string
}

export interface ReviewDecisionDto {
  choice: string
  label: string
  by: string
  comment: string
  level: number | null
  operator_id: string | null
}

export interface FieldReviewDto {
  required: boolean
  state: ReviewState
  instance_id: string | null
  node_id: string | null
  pending_node: string | null
  instance_status: string | null
  options: string[]
  prompt: string | null
  why: string[]
  decision: ReviewDecisionDto | null
  reason: string | null
  can_decide: boolean
}

export interface FieldReportDto {
  report_id: string
  reporter: string
  region_code: string
  region_name: string | null
  prefecture: string | null
  code_conflict: boolean
  note: string
  hazard_hint: string | null
  longitude: number | null
  latitude: number | null
  has_location: boolean
  created_at: string
  trace_id: string
  event_id: string
  warning_id: string | null
  hazard_type: HazardType
  risk_level: RiskLevel | null
  confidence: number
  decided_by: string
  needs_review: boolean
  chain_hazard_type: HazardType | null
  chain_risk_level: RiskLevel | null
  chain_ok: boolean
  task_count: number
  status: FieldReportStatus
  status_label: string
  review: FieldReviewDto
  supplements: FieldReportSupplementDto[]
}

export interface FieldReportBoardDto {
  items: FieldReportDto[]
  count: number
  total: number
  window: number
  truncated: boolean
  status_counts: Record<FieldReportStatus, number>
  persistent: boolean
  as_of: string
}

export interface SupplementInputDto {
  author: string
  note: string
}

export interface FieldReportListParams {
  limit?: number
  region_code?: string
}

async function dispatch<T>(instance: AxiosInstance, config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await instance.request<T>(config)
    return response.data
  } catch (error) {
    if (axios.isCancel(error)) throw error
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data
      const reason = detail === undefined ? '' : describeValidationDetail(detail, FIELD_REPORT_FIELD_LABELS)
      const prefix = `现场信息接口调用失败（HTTP ${status}）`
      throw new FieldReportApiError(status, reason === '' ? `${prefix}：${error.message}` : reason, detail)
    }
    throw error
  }
}

function ensureBoard(data: FieldReportBoardDto): FieldReportBoardDto {
  if (!data || !Array.isArray(data.items) || typeof data.status_counts !== 'object' || data.status_counts === null) {
    throw new FieldReportApiError(0, '现场信息接口返回的清单格式不符', data)
  }
  return data
}

function ensureReport(data: FieldReportDto): FieldReportDto {
  if (!data || typeof data.report_id !== 'string' || !data.review) {
    throw new FieldReportApiError(0, '现场信息接口返回的记录格式不符', data)
  }
  return data
}

export function createFieldReportsApiClient(instance: AxiosInstance = http) {
  return {
    list: async (params: FieldReportListParams = {}, signal?: AbortSignal): Promise<FieldReportBoardDto> => {
      const query: Record<string, string | number> = {}
      if (params.limit !== undefined) query.limit = params.limit
      if (params.region_code) query.region_code = params.region_code
      return ensureBoard(await dispatch<FieldReportBoardDto>(instance, { url: FIELD_REPORT_ENDPOINTS.list, method: 'get', params: query, signal }))
    },

    detail: async (reportId: string, signal?: AbortSignal): Promise<FieldReportDto> =>
      ensureReport(await dispatch<FieldReportDto>(instance, { url: FIELD_REPORT_ENDPOINTS.detail(reportId), method: 'get', signal })),

    addSupplement: async (reportId: string, input: SupplementInputDto, signal?: AbortSignal): Promise<FieldReportDto> =>
      ensureReport(
        await dispatch<FieldReportDto>(instance, {
          url: FIELD_REPORT_ENDPOINTS.supplements(reportId),
          method: 'post',
          data: { author: input.author.trim(), note: input.note.trim() },
          signal,
        }),
      ),
  }
}

export type FieldReportsApiClient = ReturnType<typeof createFieldReportsApiClient>

export const fieldReportsApi = createFieldReportsApiClient()

export default fieldReportsApi

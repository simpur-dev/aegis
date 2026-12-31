/**
 * 异步研判任务契约层（阶段 19 / P2）。
 *
 * 后端事实：
 * - `POST /api/v1/hazards/runs` 立即返回 202 与 run_id，闭环在后台执行；
 * - `GET  /api/v1/hazards/runs/{run_id}` 返回**真实**进度：各 Agent 的状态来自
 *   Manager 在真正开始/结束某条腿时上报的事件——前端不做任何定时动画；
 * - 任务未结束时 `GET .../report` 返回 409（不返回半成品冒充结论）；
 * - 失败/中断时已完成的交付物仍在 `.../deliverables` 里。
 */

import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'

import { installServiceToken } from '@/api/serviceToken'
import { researchRequest } from './access'

const http: AxiosInstance = axios.create({ baseURL: '/', timeout: 60_000 })
installServiceToken(http)

export const HAZARD_RUNS_ENDPOINT = '/api/v1/hazards/runs'

export type RunStatus = 'pending' | 'running' | 'completed' | 'partial' | 'failed'
export type AgentRunStatus = 'waiting' | 'running' | 'completed' | 'partial' | 'failed' | 'skipped'

export interface HazardRunAgentState {
  agent: string
  status: AgentRunStatus | string
  attempts?: number
  started_at?: string
  finished_at?: string
  deliverable_status?: string
  error_type?: string
  error?: string
  retry_action?: string
}

export interface HazardRunStatus {
  study_kind?: import('./hazards').StudyKind | null
  origin?: string | null
  run_id: string
  status: RunStatus
  task_status: string
  hazard_type: string
  region: string
  user_request: string
  error: string
  human_review_required: boolean
  created_at: string
  updated_at: string
  finished_at: string
  agents: HazardRunAgentState[]
  events: Record<string, unknown>[]
  report_available: boolean
}

export interface HazardRunCreateResponse {
  runs: { run_id: string; hazard_type: string; status: string; created_at: string }[]
  hazard_types: string[]
  hazard_resolution: Record<string, unknown>
  poll: string
  note: string
}

export interface HazardRunSummary {
  study_kind?: import('./hazards').StudyKind | null
  origin?: string | null
  run_id: string
  status: RunStatus
  task_status: string
  hazard_type: string
  region: string
  created_at: string
  finished_at: string
  human_review_required: boolean
}

export class HazardRunApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = 'HazardRunApiError'
    this.status = status
    this.detail = detail
  }
}

async function request<T>(config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await researchRequest<T>(http, config)
    return response.data
  } catch (error) {
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data
      const message =
        (detail as { detail?: { message?: string } } | undefined)?.detail?.message ??
        `研判任务接口调用失败（HTTP ${status}）：${error.message}`
      throw new HazardRunApiError(status, message, detail)
    }
    throw error
  }
}

export interface CreateRunBody {
  hazard_types?: string[]
  hazard_type?: string
  study_kind?: import('./hazards').StudyKind
  task_type?: string
  region?: string
  user_request?: string
  analysis_time?: string
  require_simulation?: boolean
  image_ids?: string[]
  timeout_ms?: number
}

export function createHazardRun(body: CreateRunBody): Promise<HazardRunCreateResponse> {
  return request<HazardRunCreateResponse>({ url: HAZARD_RUNS_ENDPOINT, method: 'POST', data: body })
}

export function getHazardRun(runId: string): Promise<HazardRunStatus> {
  return request<HazardRunStatus>({ url: `${HAZARD_RUNS_ENDPOINT}/${encodeURIComponent(runId)}`, method: 'GET' })
}

export type RunFormat = 'markdown' | 'html' | 'json'

export function exportHazardRun(runId: string, format: RunFormat) {
  return request<{ format: RunFormat; content: string | Record<string, unknown>; filename: string }>({
    url: `${HAZARD_RUNS_ENDPOINT}/${encodeURIComponent(runId)}/export`, method: 'GET', params: { format },
  })
}

export interface RunEvidence {
  run_id: string
  status: 'verified' | 'partial' | 'unavailable'
  reason?: string
  input_version?: string
  inputs: Array<{
    dataset_id: string; version: string; batch_id: string; file: string; page?: number; sha256: string; excerpt_sha256?: string
    agent: string; step: string; artifact: string; artifact_sha256: string; steps: Array<{name: string; tool: string}>
    terrain?: {
      url: string; tile_cells: number; tile_void: number; duplicate_posts: number
      width: number; height: number; valid: number; void: number; uncovered: number
      radius_km: number; coverage_ratio: number; missing_tiles: string[]
    }
  }>
  outputs: Array<{agent: string; sha256: string}>
}
export function getRunEvidence(runId: string) {
  return request<RunEvidence>({ url: `${HAZARD_RUNS_ENDPOINT}/${encodeURIComponent(runId)}/evidence`, method: 'GET' })
}

export function listHazardRuns(limit = 20): Promise<{ runs: HazardRunSummary[] }> {
  return request<{ runs: HazardRunSummary[] }>({ url: HAZARD_RUNS_ENDPOINT, method: 'GET', params: { limit } })
}

export function getHazardRunReport(runId: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>({
    url: `${HAZARD_RUNS_ENDPOINT}/${encodeURIComponent(runId)}/report`,
    method: 'GET',
  })
}

export function getHazardRunDeliverables(
  runId: string,
): Promise<{ run_id: string; status: string; partial: Record<string, unknown> }> {
  return request({ url: `${HAZARD_RUNS_ENDPOINT}/${encodeURIComponent(runId)}/deliverables`, method: 'GET' })
}

/** 把一份八段式报告文档导出成 Markdown / HTML（建议段的审核状态如实渲染）。 */
export function exportReportDocument(
  document: unknown,
  review?: { status?: string },
): Promise<{ markdown: string; html: string; note?: string }> {
  return request({ url: '/api/v1/hazards/reports/export', method: 'POST', data: { report_document: document, review } })
}

/** 任务状态 → 展示文案（与后端词表一致；不美化失败）。 */
export const RUN_STATUS_LABELS: Record<string, string> = {
  pending: '等待执行',
  running: '正在执行',
  completed: '已完成',
  partial: '部分完成',
  failed: '执行失败',
  waiting: '等待执行',
  skipped: '已跳过',
}

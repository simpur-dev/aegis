/**
 * 人工审核契约层（阶段 19 / P6）。
 *
 * 后端事实（`backend/src/aegis/api/routers/hazards_review.py`）：
 * - `GET  /api/v1/hazards/reviews`            审核队列（可按状态筛）
 * - `GET  /api/v1/hazards/reviews/{id}`       审核单详情（含 AI 研判快照、证据来源、不确定性、待确认问题）
 * - `POST /api/v1/hazards/reviews/{id}/actions` 提交审核动作（approve/modify/reject/regenerate/publish/request_more_evidence）
 *
 * 三态必须分清：`ai_draft`（AI 草稿，不是正式建议）/ `reviewed`（已审核未发布）/ `published`（正式建议）。
 */

import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'

import { operatorHeaders } from '@/api/operatorSeat'
import { installServiceToken } from '@/api/serviceToken'
import { researchRequest } from './access'

const http: AxiosInstance = axios.create({ baseURL: '/', timeout: 60_000 })
installServiceToken(http)

export const HAZARD_REVIEWS_ENDPOINT = '/api/v1/hazards/reviews'

export type ReviewStatus = 'ai_draft' | 'reviewed' | 'published' | 'rejected' | 'pending_more_evidence'
export type ReviewAction = 'approve' | 'modify' | 'reject' | 'regenerate' | 'publish' | 'request_more_evidence' | 'revise'

export interface ReviewAdviceItem {
  text: string
  kb_ref?: string
  basis_label?: string
  hazard_factors?: string[]
}

export interface ReviewAnalysis {
  risk_level?: string
  evidence_sufficiency?: string
  level_reason?: string
  conditions?: Record<string, unknown>[]
  scope?: string
  assessment_outcome?: { outcome?: string; label?: string; reason?: string }
  uncertainties?: string[]
  missing_key_data?: string[]
  decisive_missing?: string[]
  evidence_sources?: Record<string, unknown>
  open_questions?: { category?: string; severity?: string; description?: string }[]
  unresolved_issues?: { agent?: string; type?: string; message?: string }[]
  human_review_required?: boolean
  note?: string
}

export interface ReviewItem {
  archived?: boolean
  revision_of?: string
  review_id: string
  run_id?: string
  kind?: 'advice' | 'warning'
  event_id: string
  hazard_type: string
  region: string
  status: ReviewStatus
  ai_analysis: ReviewAnalysis
  ai_advice: Record<string, unknown>
  knowledge_refs: Record<string, unknown>[]
  advice: ReviewAdviceItem[]
  reviewer: string
  reviewer_note: string
  created_at: string
  reviewed_at: string
  published_at: string
  history: Record<string, unknown>[]
}

export class ReviewApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ReviewApiError'
    this.status = status
  }
}

async function request<T>(config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await researchRequest<T>(http, config)
    return response.data
  } catch (error) {
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data as { detail?: { message?: string } } | undefined
      throw new ReviewApiError(
        status,
        detail?.detail?.message ?? `审核接口调用失败（HTTP ${status}）：${error.message}`,
      )
    }
    throw error
  }
}

export type ReviewSummary = Pick<
  ReviewItem,
  'review_id' | 'region' | 'hazard_type' | 'kind' | 'status' | 'run_id' | 'created_at'
>

export interface ReviewPage {
  count: number
  total: number
  next_after?: string | null
  items: ReviewSummary[]
}

export function listReviews(status?: ReviewStatus, after?: string, signal?: AbortSignal): Promise<ReviewPage> {
  return request({ url: HAZARD_REVIEWS_ENDPOINT, method: 'GET', params: { status, compact: true, limit: 20, after }, signal })
}

export function getReview(reviewId: string): Promise<ReviewItem> {
  return request({ url: `${HAZARD_REVIEWS_ENDPOINT}/${encodeURIComponent(reviewId)}`, method: 'GET' })
}

export function actOnReview(
  reviewId: string,
  body: {
    action: ReviewAction
    reviewer: string
    advice?: ReviewAdviceItem[]
    note?: string
    expected_revision?: number
  },
  key?: string,
): Promise<ReviewItem> {
  return request({
    url: `${HAZARD_REVIEWS_ENDPOINT}/${encodeURIComponent(reviewId)}/actions`,
    method: 'POST',
    data: body,
    headers: { ...operatorHeaders(), ...(key ? { 'X-Aegis-Operator-Key': key } : {}) },
  })
}

export const REVIEW_STATUS_LABELS: Record<string, string> = {
  unavailable: '审核记录不可用',
  ai_draft: 'AI 草稿（不是正式建议）',
  reviewed: '已审核（未发布）',
  published: '已发布（正式建议）',
  rejected: '已驳回',
  pending_more_evidence: '待补充证据',
}

export const REVIEW_ACTION_LABELS: Record<ReviewAction, string> = {
  revise: '新建或打开修订稿',
  approve: '通过',
  modify: '修改后通过',
  reject: '驳回',
  regenerate: '要求重新生成',
  publish: '发布为正式建议',
  request_more_evidence: '要求补充证据',
}

/** 对应 backend/src/aegis/api/assistant_api.py。对话走 POST + SSE，确认和核对以动作编号定位。 */

import axios, { AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'
import { computed, readonly, shallowRef, watch } from 'vue'

import { describeValidationDetail } from '@/utils/validationDetail'
import { installOperatorHeader, operatorHeaders, operatorSeat } from '@/api/operatorSeat'
import { authRejected, installServiceToken, serviceToken, tokenHeaders } from '@/api/serviceToken'
import { drainSseData, splitSseData } from '@/utils/sse'
import { accessHeaders, account, accessRevision, enforced, project, rejectAccess } from './access'

const http = axios.create({ baseURL: '/', timeout: 20_000 })
// 先区分助手个人令牌与服务令牌。个人令牌失效时全站仍能正常访问。
http.interceptors.response.use(undefined, (error: unknown) => {
  if (error instanceof AxiosError && error.response?.status === 401) {
    const failure = credentialError(error.response.data)
    if (failure) throw failure
  }
  throw error
})
installServiceToken(http)
// 席位头与告警/处置空间同源：助手写动作、确认、撤销都靠它把账落到具体席位
installOperatorHeader(http)

// 个人令牌仅在助手请求中使用。界面能读身份变更和是否持有令牌，不暴露原值。
const KEY_HEADER = 'X-Aegis-Operator-Key'
let personalKey = ''
let verification: AbortController | null = null
let requests = new AbortController()
const identity = shallowRef({ seat: account.value, serviceRevision: 0, hasKey: enforced.value && !!account.value })
export const assistantIdentity = readonly(identity)
export const assistantKeyPresent = computed(() => identity.value.hasKey)

function personalHeaders(): Record<string, string> {
  if (enforced.value) return accessHeaders(ASSISTANT_ENDPOINTS.capabilities)
  return personalKey ? { [KEY_HEADER]: personalKey } : {}
}

function changeIdentity(key: string, serviceChanged = false): void {
  verification?.abort()
  verification = null
  requests.abort()
  requests = new AbortController()
  personalKey = key
  identity.value = {
    seat: account.value,
    serviceRevision: identity.value.serviceRevision + Number(serviceChanged),
    hasKey: key !== '' || (enforced.value && !!account.value),
  }
}

export function setAssistantKey(key: string): void {
  const value = key.trim()
  if (value && !operatorSeat.value) throw new Error('请先选择值班席位。')
  if (personalKey === value) {
    verification?.abort()
    verification = null
    return
  }
  changeIdentity(value)
}

watch([operatorSeat, serviceToken], ([, token], [, previous]) => {
  if (enforced.value) return
  changeIdentity('', token !== previous)
}, { flush: 'sync' })
watch(accessRevision, () => changeIdentity('', true), { flush: 'sync' })

/**
 * 对话/确认这两个请求体的字段在界面上的叫法，供 422 的字段名配中文。
 *
 * 后端全是 `extra="forbid"` + 正则/长度约束（assistant_api.py:32-47），撞一次 422 的概率不低
 * （超长文本、会话号写错、区划代码不是 6 位以上大写字母数字），而机器名对值班员没有信息量。
 */
const ASSISTANT_FIELD_LABELS: Record<string, string> = {
  message: '对话内容',
  session_id: '会话号',
  reporter: '上报人名义',
  region_code: '区划代码',
  idempotency_key: '幂等键',
  action_id: '动作号',
  actor: '确认人名义',
}

export const ASSISTANT_ENDPOINTS = {
  capabilities: '/api/v1/assistant/capabilities',
  chat: '/api/v1/assistant/chat',
  actions: '/api/v1/assistant/actions',
  action: (actionId: string) => `/api/v1/assistant/actions/${actionId}`,
  confirm: (actionId: string) => `/api/v1/assistant/actions/${actionId}/confirm`,
  cancel: (actionId: string) => `/api/v1/assistant/actions/${actionId}/cancel`,
  revoke: (actionId: string) => `/api/v1/assistant/actions/${actionId}/revoke`,
} as const

export class AssistantApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.name = 'AssistantApiError'
    this.status = status
    this.detail = detail
  }

  /** 后端把机器可读码放在 `detail.code`（HTTPException 的 detail 是字典时才成立）。 */
  get code(): string {
    return detailCode(this.detail)
  }
}

function detailCode(detail: unknown): string {
  const record = (detail ?? {}) as Record<string, unknown>
  const nested = (record.detail ?? record) as Record<string, unknown>
  return typeof nested?.code === 'string' ? nested.code : ''
}

function credentialError(detail: unknown): AssistantApiError | undefined {
  const code = detailCode(detail)
  if (code === 'E_UNAUTHORIZED') {
    authRejected.value = true
    return new AssistantApiError(401, '请检查平台服务令牌。', { code })
  }
  if (!code.startsWith('E_OPERATOR_KEY_')) return
  const reason = code === 'E_OPERATOR_KEY_LOCKED'
    ? '当前席位的个人令牌验证已锁定，请稍后重试。'
    : code === 'E_OPERATOR_KEY_MISMATCH'
      ? '个人令牌与当前席位不匹配。'
      : '请在值班席位中重新验证个人令牌。'
  return new AssistantApiError(401, reason, { code })
}

/** 语义腿没装配（503 + E_ASSISTANT_UNAVAILABLE）：上层按"这条腿没接上"渲染。 */
export function isAssistantUnavailable(error: unknown): boolean {
  return error instanceof AssistantApiError && error.code === 'E_ASSISTANT_UNAVAILABLE'
}

/** 用户主动停止这一轮：调用方要认出来单独措辞，不能翻成"对话中断"。 */
export function isAbortError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { name?: unknown }).name === 'AbortError'
}

/**
 * 出口整体不存在（配置关掉了助手，路由没挂）：和"未装配"是两件事，不许合并成一个文案。
 * 只用于能力面与对话这两条路由——会话回读端点已退役，不存在"会话 404"这种业务事实了。
 */
export function isAssistantDisabled(error: unknown): boolean {
  return error instanceof AssistantApiError && error.status === 404 && error.code === ''
}

/**
 * detail → 界面上能读的一句原因。认不出形状时返回空串，由调用方回落（这里不编造原因）。
 *
 * 两条出口都要走它：`/chat` 是 fetch（自己读 body），能力面/确认/会话是 axios。
 * 以前只有 fetch 那条翻了原因，axios 那条直接把 `error.message`（"Request failed with status code 422"）
 * 交给界面——同一个错误在同一个页面上分成两种写法，英文那句对值班员等于没说。
 */
function readableReason(detail: unknown): string {
  const record = (detail ?? {}) as Record<string, unknown>
  const nested = (record.detail ?? record) as Record<string, unknown>
  if (typeof nested?.message === 'string') return nested.message
  return describeValidationDetail(detail, ASSISTANT_FIELD_LABELS)
}

function withReason(prefix: string, reason: string): string {
  return reason === '' ? prefix : `${prefix}：${reason}`
}

async function dispatch<T>(instance: AxiosInstance, config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await instance.request<T>(config)
    return response.data
  } catch (error) {
    if (error instanceof AxiosError) {
      const status = error.response?.status ?? 0
      const detail = error.response?.data
      // 没有响应体（超时、连接被拒）时保留 axios 自己的话——那句里带的是"请求没成功"这一事实
      if (detail === undefined) throw new AssistantApiError(status, `助手接口调用失败（HTTP ${status}）：${error.message}`, undefined)
      throw new AssistantApiError(status, withReason(`助手接口调用失败（HTTP ${status}）`, readableReason(detail)), detail)
    }
    throw error
  }
}

// ---------- 能力面（assistant_api.py:70-73 → services/assistant.py:247-264） ----------

export interface ActionSpecDto {
  action: string
  title: string
  domain: string
  required_role: string
  needs_confirm: boolean
  reversible: boolean
  /** 高安全部署开启双人复核后，本动作是否需要两名不同席位各投一票（默认配置为关）。 */
  dual_review?: boolean
  /** 词表自己的示例句：页面上的建议条就预填它。缺字段时是空串，建议条据此不渲染成可点项。 */
  example: string
  /** 当前席位是否够角色。匿名访问时全为 false——界面仍列出动作，只是点不动并说明缺什么。 */
  allowed: boolean
  denied_reason: string | null
}

export interface CapabilitiesDto {
  llm_configured: boolean
  strong_auth?: boolean
  key_verified?: boolean
  actions: ActionSpecDto[]
  session_ttl_seconds: number
  /** 待确认动作的有效期（秒）：超时后确认无效。 */
  confirm_ttl_seconds: number
  /** 动作台账是否持久：内存形态重启即失，界面据此提示"演示形态"。 */
  control_actions_persistent: boolean
  /** 服务端是否打开双人复核配置项；不报角色表，动作清单里每项自带 dual_review 标记。 */
  dual_review_enabled?: boolean
}

/**
 * 能力面缺字段时的兜底：后端少给一个键，页面读的是"读到了但这项没有"，
 * 而不是渲染层崩成白屏（与 `map.ts` 的 normalizeAnchors 同一取向：形状在这里判，语义在上层判）。
 */
export function capabilitiesShape(raw: unknown): CapabilitiesDto {
  const record = (raw ?? {}) as Record<string, unknown>
  const actions = Array.isArray(record.actions) ? record.actions : []
  return {
    llm_configured: record.llm_configured === true,
    strong_auth: record.strong_auth === true,
    key_verified: record.key_verified === true,
    actions: actions.map((item) => actionSpec(item)).filter(spec =>
      !enforced.value || (project.value
        ? spec.action === 'research.query' || spec.action === 'action.status' || (spec.action === 'research.start' && project.value.can_start)
        : !spec.action.startsWith('research.'))),
    session_ttl_seconds: Number(record.session_ttl_seconds ?? 0),
    confirm_ttl_seconds: Number(record.confirm_ttl_seconds ?? 0),
    control_actions_persistent: record.control_actions_persistent === true,
    dual_review_enabled: record.dual_review_enabled === true,
  }
}

/** 未验证的候选令牌只用于本次校验。换席位、退出或另一次校验会使旧结果失效。 */
export async function verifyAssistantKey(key: string): Promise<void> {
  const value = key.trim()
  if (!operatorSeat.value) throw new Error('请先选择值班席位。')
  if (!value) throw new Error('请输入个人令牌。')
  verification?.abort()
  const attempt = new AbortController()
  verification = attempt
  const timer = setTimeout(() => attempt.abort(), 20_000)
  try {
    const response = await fetch(ASSISTANT_ENDPOINTS.capabilities, {
      headers: { ...tokenHeaders(), ...operatorHeaders(), [KEY_HEADER]: value },
      signal: attempt.signal,
      cache: 'no-store',
      redirect: 'error',
    })
    if (response.status === 401 || response.status === 403) {
      const detail = await response.json().catch(() => null)
      attempt.signal.throwIfAborted()
      const failure = credentialError(detail)
      if (failure) throw failure
      throw new AssistantApiError(response.status, '认证失败，请核对当前席位与令牌。')
    }
    if (!response.ok) throw new Error()
    const caps = capabilitiesShape(await response.json())
    if (attempt !== verification || attempt.signal.aborted) throw new Error()
    if (!caps.key_verified) throw new AssistantApiError(401, '助手未确认个人令牌，请检查认证配置。')
  } catch (cause) {
    // 避免将包含个人令牌的请求对象或服务器回显的请求头留在错误信息里。
    if (attempt !== verification) throw new Error('席位或凭据已变化，请重新验证。')
    if (cause instanceof AssistantApiError) throw cause
    throw new Error('暂时无法验证个人令牌，请稍后重试。')
  } finally {
    clearTimeout(timer)
    if (verification === attempt) verification = null
  }
  setAssistantKey(value)
}

function actionSpec(raw: unknown): ActionSpecDto {
  const record = (raw ?? {}) as Record<string, unknown>
  return {
    action: String(record.action ?? ''),
    title: String(record.title ?? record.action ?? ''),
    domain: String(record.domain ?? ''),
    required_role: String(record.required_role ?? ''),
    needs_confirm: record.needs_confirm === true,
    reversible: record.reversible === true,
    dual_review: record.dual_review === true,
    example: typeof record.example === 'string' ? record.example : '',
    allowed: record.allowed === true,
    denied_reason: typeof record.denied_reason === 'string' ? record.denied_reason : null,
  }
}

// ---------- 动作资源 ----------

export interface CreateActionRequestDto {
  action: string
  params: Record<string, unknown>
  space_id?: string
  idempotency_key?: string
  utterance?: string
}

/** 写动作创建后的三种回执：待确认（有 action_id）、直接执行（读动作）、幂等重放。 */
export interface ActionCreatedDto {
  status: 'proposed' | 'executed'
  action_id: string | null
  action: string
  expires_in_seconds?: number
  replayed?: boolean
  preview?: Record<string, unknown> | null
  result?: Record<string, unknown>
  /** 双人复核：0 = 本人一次确认；2 = 两名不同席位各一票。 */
  review_required?: number
  reviews?: ReviewVoteDto[]
}

export interface ReviewVoteDto {
  operator_id: string
  role: string
  at: string
}

export interface ActionRecordDto {
  action_id: string
  operator_id: string
  utterance?: string
  action: string
  status: 'proposed' | 'executing' | 'executed' | 'failed' | 'rejected' | 'expired' | 'revoked'
  resolved_args: Record<string, unknown>
  impact_scope: Record<string, unknown>
  result: Record<string, unknown> | null
  error: Record<string, unknown> | null
  expires_at: string | null
  created_at: string | null
  updated_at: string | null
  review_required?: number
  reviews?: ReviewVoteDto[]
  reviewers?: ReviewVoteDto[]
}

export interface ConfirmActionRequestDto {
  actor?: string
}

/** `status` 的五个取值就是后端 confirm() 的返回分支（services/assistant/service.py）。
 *  `awaiting_review` 只在双人复核开启时出现：第一票已记、动作还没执行，卡片仍可再点一次。 */
export type ConfirmStatus = 'executed' | 'rejected' | 'expired' | 'failed' | 'awaiting_review'

export interface ConfirmResultDto {
  status: ConfirmStatus
  action_id: string
  action?: string
  actor?: string | null
  result?: Record<string, unknown>
  reason?: string
  error?: string
  /** 复核支路：错误码由后端给出（401/403/409 的 HTTP 事实会以异常抛出，不进这个字段）。 */
  code?: string
  review_required?: number
  reviews?: ReviewVoteDto[]
}

// ---------- 对话请求体（assistant_api.py:32-39，extra="forbid"） ----------

export interface ChatRequestDto {
  message: string
  handoff?: { project_id: string | null; revision: string }
  session_id?: string
  reporter?: string
  region_code?: string
  /** 同一句草稿的重复提交键：断线重发命中的是同一行动作台账，不重复生成提案。 */
  idempotency_key?: string
}

/**
 * 只发后端声明的键，多一个键就是 422，空字符串也会被 pydantic 的
 * `min_length` 判死，所以可选键要么有值要么不带。
 */
function toChatBody(request: ChatRequestDto): ChatRequestDto {
  const body: ChatRequestDto = { message: request.message }
  if (request.handoff) body.handoff = request.handoff
  if (request.session_id) body.session_id = request.session_id
  if (request.reporter) body.reporter = request.reporter
  if (request.region_code) body.region_code = request.region_code
  if (request.idempotency_key) body.idempotency_key = request.idempotency_key
  return body
}

/**
 * 对话请求体的口径，逐条抄自后端 `ChatRequest`（assistant_api.py:33-40）。
 *
 * 抄来的东西会被校验：`api/assistant.spec.ts` 里的跨端门禁直接读
 * `assistant_api.py` 源码比对这里的数字与正则——后端改了上限而这里没跟上就是红灯，
 * 免得两份口径各自演化（那是"前端放过去、后端 422"这类来回的源头）。
 */
export const CHAT_LIMITS = {
  message: { min: 1, max: 2_000 },
  reporter: { min: 2, max: 64 },
  region_code: { pattern: /^[0-9A-Z]{6,24}$/ },
  idempotency_key: { min: 8, max: 64 },
} as const

/**
 * 发出前按后端口径本地挡一次：撞 422 要等一个来回，而这一页对的是值班员的手速；
 * 更糟的是"发出去了、时间线上什么都没有"那种观感。
 *
 * 只挡**人填的**三格。`session_id` 刻意不在这里挡：它是后端 `meta` 帧给的，
 * 万一哪天与后端自己的模式不一致，本地拒绝会把整场对话锁死，
 * 而后端的 422 至少把"哪一格、为什么"原样说出来——那种不一致不该由前端掩盖。
 *
 * 返回空串表示"按这份口径这一条能过"，不保证后端一定收（还有一堆语义判据）。
 */
export function preflightChat(request: ChatRequestDto): string {
  const text = request.message
  // 复制粘贴和 maxlength 截断可能留下空字节或孤立代理项。按 Python 的 Unicode 字符口径校验。
  const invalidText = /[\u0000\uD800-\uDFFF]/u
  if (invalidText.test(text)) return '对话内容含有无效字符，请检查粘贴或截断的文字。'
  const length = Array.from(text).length
  if (length < CHAT_LIMITS.message.min) {
    return `对话内容为空：后端要求 ${CHAT_LIMITS.message.min}..${CHAT_LIMITS.message.max} 字，这一条没有发出去。`
  }
  if (length > CHAT_LIMITS.message.max) {
    return `对话内容 ${length} 字，超过后端的 ${CHAT_LIMITS.message.max} 字上限：请缩短后重发。`
  }
  const reporter = request.reporter
  if (reporter !== undefined && reporter !== '') {
    if (invalidText.test(reporter)) return '上报人姓名含有无效字符，请检查粘贴或截断的文字。'
    const reporterLength = Array.from(reporter).length
    if (reporterLength < CHAT_LIMITS.reporter.min || reporterLength > CHAT_LIMITS.reporter.max) {
      return `上报人名义「${reporter}」不合口径：后端要求 ${CHAT_LIMITS.reporter.min}..${CHAT_LIMITS.reporter.max} 字，这一条没有发出去。`
    }
  }
  const region = request.region_code
  if (region !== undefined && region !== '' && !CHAT_LIMITS.region_code.pattern.test(region)) {
    return `区划代码「${region}」不合口径：后端要求 6..24 位大写字母或数字，这一条没有发出去。`
  }
  const key = request.idempotency_key
  if (key !== undefined && key !== '' && (key.length < CHAT_LIMITS.idempotency_key.min || key.length > CHAT_LIMITS.idempotency_key.max)) {
    return `幂等键长度 ${key.length} 不合口径：后端要求 ${CHAT_LIMITS.idempotency_key.min}..${CHAT_LIMITS.idempotency_key.max} 字，这一条没有发出去。`
  }
  return ''
}

// ---------- SSE 帧 ----------

export interface MetaFrame {
  type: 'meta'
  session_id: string
  llm_configured: boolean
  actions: string[]
  /** 当前席位（没带 `X-Aegis-Operator` 时为 null）：读动作允许匿名，写动作会被后端拒绝。 */
  operator_id?: string | null
  stream_version?: number
  context_reset?: boolean
}

/** 同一轮组合查询中的序号。缺参的步骤可能只有意图而没有结果帧。 */
interface QueryStep {
  step_status?: 'completed' | 'incomplete'
  depends_on?: number
  step_index?: number
  step_count?: number
}

export interface IntentFrame extends QueryStep {
  type: 'intent'
  /** Only a normalized research read, after a duty-scoped denial. */
  project_question?: string
  handoff?: { scope: 'project' | 'duty'; question: string; steps: number }
  action: string | null
  args: Record<string, unknown>
  confidence: number
  decided_by: string
  note: string
  /** 是否需要二次确认。后端在意图帧里可能不给（由注册表决定），缺省按"不需要"渲染。 */
  requires_confirmation?: boolean
}

/** 越权指令帧：后端明确"被拒 + 留痕"，前端必须原样摊开，不许降级成一次查询结果。 */
export interface RejectedFrame {
  type: 'rejected'
  instruction: string
  reason: string
  session_id: string
  /** 被拒的目标动作名（如 `warning.revoke`）：界面据此说明"哪个动作还没开放"。 */
  action?: string
}

export interface StatusFrame extends QueryStep {
  type: 'status'
  text: string
}

export interface ProposalFrame {
  type: 'proposal'
  action_id: string
  action: string
  summary: string
  args: Record<string, unknown>
  status: string
  expires_in_seconds: number
  session_id: string
  preview?: {
    targets?: { kind: string; id: string; label: string }[]
    audience_count?: number
    channels?: string[]
    irreversible?: string[]
    warnings?: string[]
  }
  /** 双人复核档：需几票、已收哪几票。缺省 0 = 本人一次确认（默认配置）。 */
  review_required?: number
  reviews?: ReviewVoteDto[]
}

/** `result` 帧是 `{action, ...payload}` 平铺的（services/assistant.py:511），payload 形状随动作而变。 */
export interface ResultFrame extends QueryStep {
  type: 'result'
  action: string
  [key: string]: unknown
}

/** 只有步骤和原文都完整时才折叠长回复，兼容只有纯文本的旧会话。 */
export function hasPlanSteps(result?: ResultFrame): result is ResultFrame & {
  text: string
  steps: Array<Record<string, unknown> & { objective: string }>
} {
  return result?.action === 'plan.ask' && Array.isArray(result.steps) && result.steps.length > 0 &&
    result.steps.every(step => typeof step?.objective === 'string' && step.objective.trim()) &&
    typeof result.text === 'string' && result.text.includes('\n')
}

export interface AnswerFrame {
  type: 'answer'
  text: string
  focus?: { mode: 'fixed' | 'model'; reason: string; check: string; text: string }
  requested_steps?: number
  completed_steps?: number
}

export interface ErrorFrame {
  type: 'error'
  message: string
  code?: string
}

export interface DoneFrame {
  type: 'done'
  session_id: string
  latency_ms: number
  rejected_count: number
}

export type AssistantFrame = { turn_id?: string; seq?: number; step_id?: string } & (
  | MetaFrame
  | IntentFrame
  | RejectedFrame
  | StatusFrame
  | ProposalFrame
  | ResultFrame
  | AnswerFrame
  | ErrorFrame
  | DoneFrame
)

const FRAME_TYPES = new Set([
  'meta',
  'intent',
  'rejected',
  'status',
  'proposal',
  'result',
  'answer',
  'error',
  'done',
])

function malformed(message: string): ErrorFrame {
  return { type: 'error', code: 'E_ASSISTANT_FRAME', message }
}

function validReviews(value: unknown): boolean {
  return value === undefined || (Array.isArray(value) && value.every((vote) =>
    typeof vote?.operator_id === 'string' && vote.operator_id.trim() !== ''))
}

export function isAssistantFrame(value: unknown): value is AssistantFrame {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const frame = value as Record<string, unknown>
  switch (frame.type) {
    case 'meta':
    case 'done':
      return typeof frame.session_id === 'string' && /^[A-Za-z0-9_-]{4,64}$/.test(frame.session_id)
    case 'answer':
    case 'status':
      return typeof frame.text === 'string'
    case 'error':
      return typeof frame.message === 'string'
    case 'proposal': {
      // 提案既会被即时渲染，也能从浏览器恢复。损坏的动作号或预览不能生成可点的确认按钮。
      if (typeof frame.action_id !== 'string' || !/^act_[0-9a-f]{6,24}$/.test(frame.action_id)
        || typeof frame.action !== 'string' || typeof frame.summary !== 'string'
        || (frame.status !== 'proposed' && frame.status !== 'pending') || !validReviews(frame.reviews)
        || typeof frame.session_id !== 'string' || !/^[A-Za-z0-9_-]{4,64}$/.test(frame.session_id)
        || typeof frame.expires_in_seconds !== 'number' || !Number.isFinite(frame.expires_in_seconds)) return false
      const preview = frame.preview as ProposalFrame['preview']
      if (!preview) return true
      return typeof preview === 'object' && !Array.isArray(preview)
        && [preview.channels, preview.warnings, preview.irreversible]
          .every((items) => items === undefined || (Array.isArray(items) && items.every((v) => typeof v === 'string')))
        && (preview.targets === undefined || (Array.isArray(preview.targets)
          && preview.targets.every((target) => target && typeof target.id === 'string')))
    }
    case 'rejected':
      return typeof frame.reason === 'string'
    case 'intent':
      return frame.action === null || typeof frame.action === 'string'
    case 'result':
      return typeof frame.action === 'string'
    default:
      return false
  }
}

/**
 * 一帧 → 可渲染帧。解析失败与"后端加了前端不认识的帧型"都返回 error 帧而不是抛：
 * 对话半途抛错，用户读到的是"一直转圈"，而现场真正要的是那句"第 N 帧读不懂"。
 */
function decodeFrame(payload: string): AssistantFrame {
  let parsed: unknown
  try {
    parsed = JSON.parse(payload)
  } catch {
    return malformed('SSE 帧不是合法 JSON')
  }
  if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return malformed('SSE 帧不是对象')
  }
  const record = parsed as Record<string, unknown>
  const type = typeof record.type === 'string' ? record.type : ''
  if (!type) return malformed('SSE 帧缺少 type 字段')
  if (!FRAME_TYPES.has(type)) return malformed(`未识别的帧类型：${type}`)
  return isAssistantFrame(parsed) ? parsed : malformed(`助手回复中的 ${type} 帧缺少有效字段，请重试。`)
}

/**
 * 按空行切帧并把每段载荷解码成帧。切帧本身在 `utils/sse.ts`（与事件流共用一份实现），
 * 这里只负责"载荷 → AssistantFrame"。
 */
function splitFrames(buffer: string): { frames: AssistantFrame[]; rest: string } {
  const split = splitSseData(buffer)
  return { frames: split.frames.map(decodeFrame), rest: split.rest }
}

/** 流末收摊：后端正常会以空行结尾，但连接被掐时尾巴里可能还压着完整的一帧。 */
function drainTrailing(buffer: string): AssistantFrame[] {
  return drainSseData(buffer).map(decodeFrame)
}

// ---------- 流式对话（POST + SSE，不能用 EventSource） ----------

interface StreamBodyLike {
  getReader(): {
    read(): Promise<{ done: boolean; value?: Uint8Array }>
    cancel?: (reason?: unknown) => Promise<void>
  }
}

export interface ChatResponseLike {
  ok: boolean
  status: number
  headers?: Pick<Headers, 'get'>
  body: StreamBodyLike | null
  json(): Promise<unknown>
  text(): Promise<string>
}

type ChatFetch = (input: string, init?: RequestInit) => Promise<ChatResponseLike>

interface StreamChatOptions {
  /** 测试注入口：桩 fetch 不必是真的 Response。 */
  fetchImpl?: ChatFetch
  signal?: AbortSignal
}

/** 非 2xx 的响应体翻成带码错误：503 的 body 是 `{detail:{code,message}}`，422 的是数组，两种都要能读。 */
async function toApiError(response: ChatResponseLike, signal: AbortSignal): Promise<AssistantApiError> {
  let detail: unknown
  try {
    detail = await response.json()
  } catch {
    detail = await response.text().catch(() => '')
  }
  // 422 的 detail 是 FastAPI 的校验数组：以前这里只落到"HTTP 422"一句话，
  // 把"哪一格、为什么"整段丢了——贴一段长文本进来被拒，用户完全不知道在说什么。
  // 错误正文也会异步到达，换席位后不能把先前的 401 记到新凭据上。
  signal.throwIfAborted()
  const reason = readableReason(detail)
  if (response.status === 401) {
    const failure = credentialError(detail)
    if (failure) return failure
  }
  return new AssistantApiError(response.status, withReason(`对话请求失败（HTTP ${response.status}）`, reason), detail)
}

/**
 * 发一轮对话并按帧产出结果。帧序列是过程事实（`meta → intent → status → result → answer → done`），
 * 后端刻意不做 token 级伪流式（assistant_api.py:1-8），所以这里也不要把 answer 帧拆成"打字机"。
 */
export async function* streamChat(
  request: ChatRequestDto,
  options: StreamChatOptions = {},
): AsyncGenerator<AssistantFrame, void, undefined> {
  const doFetch: ChatFetch = options.fetchImpl ?? (globalThis.fetch as unknown as ChatFetch)
  if (typeof doFetch !== 'function') {
    throw new AssistantApiError(0, '当前环境不支持 fetch，无法读取流式对话')
  }
  const stream = new AbortController()
  const identitySignal = requests.signal
  const cancel = () => stream.abort()
  if (options.signal?.aborted) throw new DOMException('已停止', 'AbortError')
  options.signal?.addEventListener('abort', cancel, { once: true })
  identitySignal.addEventListener('abort', cancel, { once: true })
  let reader: ReturnType<StreamBodyLike['getReader']> | undefined
  let timedOut = false
  // 后端每 10 秒发一次心跳。只在连续丢失三次心跳后断开，耗时长且有进度的请求继续等待。
  let timer: ReturnType<typeof setTimeout> | undefined
  function refreshTimeout(): void {
    clearTimeout(timer)
    timer = setTimeout(() => {
      timedOut = true
      stream.abort()
    }, 35_000)
  }
  refreshTimeout()
  try {
    const response = await doFetch(ASSISTANT_ENDPOINTS.chat, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json', Accept: 'text/event-stream',
        ...tokenHeaders(), ...operatorHeaders(), ...personalHeaders(),
      },
      body: JSON.stringify({ ...toChatBody(request), progressive: true }),
      signal: stream.signal,
      redirect: 'error',
    })
    stream.signal.throwIfAborted()
    if (!response.ok) {
      const error = await toApiError(response, stream.signal)
      rejectAccess(response.status, identitySignal)
      throw error
    }
    if (!response.body) throw new AssistantApiError(response.status, '响应没有可读流（浏览器未提供 response.body）')

    reader = response.body.getReader()
    const contentType = response.headers?.get('content-type')?.split(';')[0].trim().toLowerCase()
    if (contentType && contentType !== 'text/event-stream') {
      throw new AssistantApiError(response.status, '助手未返回对话流，请检查服务连接后重试。')
    }
    const decoder = new TextDecoder()
    let buffer = ''
    for (;;) {
      const { done, value } = await reader.read()
      stream.signal.throwIfAborted()
      if (done) break
      refreshTimeout()
      buffer += decoder.decode(value, { stream: true })
      const split = splitFrames(buffer)
      buffer = split.rest
      for (const frame of split.frames) {
        stream.signal.throwIfAborted()
        yield frame
        if (frame.type === 'done') return
      }
    }
    buffer += decoder.decode()
    for (const frame of drainTrailing(buffer)) yield frame
  } catch (error) {
    if (timedOut) throw new AssistantApiError(0, '助手长时间没有响应，请检查连接后重试。')
    if (isAbortError(error) || error instanceof AssistantApiError) throw error
    throw new AssistantApiError(0, '助手连接中断，请检查网络后重试。')
  } finally {
    clearTimeout(timer)
    options.signal?.removeEventListener('abort', cancel)
    identitySignal.removeEventListener('abort', cancel)
    await reader?.cancel?.().catch(() => undefined)
  }
}

// ---------- 客户端工厂（生产用默认实例，测试注入桩适配器） ----------

export function createAssistantApiClient(instance: AxiosInstance) {
  const request = async <T>(config: AxiosRequestConfig) => {
    const signal = requests.signal
    try {
      const result = await dispatch<T>(instance, { ...config, headers: personalHeaders(), signal })
      signal.throwIfAborted()
      return result
    } catch (error) {
      if (error instanceof AssistantApiError) rejectAccess(error.status, signal)
      throw error
    }
  }

  return {
    /** 装配事实：LLM 是否配了、当前席位能执行哪些动作。页面据此显示"未配置/点不动"，而不是装可用。 */
    capabilities: async () =>
      capabilitiesShape(await request<unknown>({ url: ASSISTANT_ENDPOINTS.capabilities, method: 'get' })),

    /** 不经对话直接创建动作：读动作立即执行，写动作落 `proposed` 等确认。 */
    createAction: (body: CreateActionRequestDto) =>
      request<ActionCreatedDto>({ url: ASSISTANT_ENDPOINTS.actions, method: 'post', data: body }),

    /** 动作状态：确认/撤销之后要能读到"现在是 proposed 还是 executed"。 */
    actionStatus: (actionId: string) => request<ActionRecordDto>({ url: ASSISTANT_ENDPOINTS.action(actionId), method: 'get' }),

    /** 人工确认执行：台账里 `proposed → executing`，并发下只能成功一次。 */
    confirm: async (actionId: string, body: ConfirmActionRequestDto = {}) => {
      const result = await request<ConfirmResultDto>({ url: ASSISTANT_ENDPOINTS.confirm(actionId), method: 'post', data: body })
      // 无法确定复核结果时，交由提案卡只读核对台账，不能直接允许再投一票。
      if (!validReviews(result?.reviews)) throw new AssistantApiError(0, '复核回执不完整，请核对提案状态。')
      return result
    },

    cancelProposal: (actionId: string) =>
      request<{ action_id: string; status: 'revoked' }>({ url: ASSISTANT_ENDPOINTS.cancel(actionId), method: 'post' }),

    /** 撤销：只有 60 秒窗口内的 proposed/executed 能撤，超出如实返回 rejected。 */
    revoke: (actionId: string) => request<{ status: string; reason?: string }>({ url: ASSISTANT_ENDPOINTS.revoke(actionId), method: 'post' }),

    chat: (body: ChatRequestDto, options: StreamChatOptions = {}) => streamChat(body, options),
  }
}

export const assistantApi = createAssistantApiClient(http)

export default assistantApi

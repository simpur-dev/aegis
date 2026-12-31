import { computed, reactive, ref, watch, watchEffect } from 'vue'
import { accessProfile, accessRevision, isDuty, enforced, project, refreshAccess, switchForRead } from '@/api/access'

import type { AssistantFrame, ChatRequestDto, ConfirmResultDto, ProposalFrame } from '@/api/assistant'
import {
  assistantApi, assistantIdentity, isAbortError, isAssistantDisabled, isAssistantFrame, isAssistantUnavailable, preflightChat,
} from '@/api/assistant'

type Decision =
  | { kind: 'busy'; operation: 'confirm' | 'cancel' }
  | { kind: 'checking' }
  | { kind: 'unknown'; message: string }
  | { kind: 'cancelled' }
  /** 兼容旧版浏览器已收起、后端仍未取消的提案。 */
  | { kind: 'dismissed' }
  | { kind: 'error'; message: string }
  | { kind: 'result'; result: ConfirmResultDto }
  /** 双人复核的第一票：动作还没执行，这张提案卡仍要让另一名席位再点一次确认。 */
  | { kind: 'review'; result: ConfirmResultDto }

// 页面和抽屉共用同一轮对话。只在本标签页、本席位恢复，使用个人令牌时仅驻留内存。
const STORAGE_KEY = 'aegis.assistant.session.v1'
/** 只留最近这些帧：一轮对话几帧，留几十轮足够回看，而不必把整段历史堆进浏览器存储。 */
const MAX_PERSISTED_FRAMES = 60

const frames = ref<AssistantFrame[]>([])
// 收到第一帧才把原消息绑定到这一轮，之前由 pendingText 即时显示。
const sentTexts = ref<string[]>([])
const pendingText = ref('')
const sessionId = ref<string | null>(null)
const handlingWarning = ref('')
const decisions = reactive<Record<string, Decision>>(Object.create(null))
const draft = ref('')
const reporter = ref(isDuty.value ? '值班员' : '')
const regionCode = ref('')
const streaming = ref(false)
const streamError = ref('')
let inflight: AbortController | null = null
type PendingSend = Pick<ChatRequestDto, 'message' | 'reporter' | 'region_code'> & { key: string; start?: number }
const pendingSend = ref<PendingSend | null>(null)
// 只允许同席位、同区划、同上报人重试。收到提案后会清空 pendingSend。
const recoverableQuestion = computed(() => {
  const request = pendingSend.value
  if (!request || streaming.value || !streamError.value ||
    request.reporter !== (reporter.value.trim() || undefined) ||
    request.region_code !== (regionCode.value.trim() || undefined)) return ''
  return request.message
})
const expiryTimers = new Map<string, ReturnType<typeof setTimeout>>()
const needsCheck = new Set<string>()
let protectedReviews: ProposalFrame[] = []

function watchExpiry(proposal: ProposalFrame, delay: number): void {
  const id = proposal.action_id
  clearTimeout(expiryTimers.get(id))
  const timer = setTimeout(() => {
    expiryTimers.delete(id)
    const state = decisions[id]?.kind
    if (!state || state === 'review' || state === 'error') void refreshProposal(proposal)
  }, Math.max(0, delay))
  expiryTimers.set(id, timer)
}

/** 本地计时、页面刷新、确认响应丢失均只读后台状态，不自动重发确认。 */
async function refreshProposal(proposal: ProposalFrame): Promise<void> {
  const id = proposal.action_id
  clearTimeout(expiryTimers.get(id))
  expiryTimers.delete(id)
  decisions[id] = { kind: 'checking' }
  const checking = decisions[id]
  try {
    const record = await assistantApi.actionStatus(id)
    if (decisions[id] !== checking) return
    if (record.action_id !== id || record.action !== proposal.action) throw new Error()
    switch (record.status) {
      case 'proposed': {
        const remaining = Date.parse(record.expires_at ?? '') - Date.now()
        if (!Number.isFinite(remaining)) throw new Error()
        if (remaining <= 0) {
          decisions[id] = { kind: 'result', result: { action_id: id, status: 'expired', reason: '已超过后台确认期限' } }
          return
        }
        const reviews = record.reviewers ?? record.reviews ?? []
        const current = frames.value.find((frame) => frame.type === 'proposal' && frame.action_id === id)
        if (current?.type === 'proposal') {
          // 确认前重新展示后台记录的目标、参数和剩余时间，避免拿旧浏览器副本做决定。
          const verified: ProposalFrame = {
            ...current,
            args: record.resolved_args,
            preview: record.impact_scope,
            summary: record.utterance || current.summary,
            review_required: record.review_required,
            expires_in_seconds: Math.ceil(remaining / 1000),
            reviews,
          }
          if (!isAssistantFrame(verified)) throw new Error()
          Object.assign(current, verified)
        }
        if (reviews.length && (record.review_required ?? 0) >= 2) {
          decisions[id] = {
            kind: 'review',
            result: { action_id: id, status: 'awaiting_review', reviews, review_required: record.review_required },
          }
        } else delete decisions[id]
        watchExpiry(proposal, remaining)
        return
      }
      case 'executing':
        decisions[id] = { kind: 'unknown', message: '后台正在执行，稍后可再核对状态。' }
        return
      case 'revoked':
        decisions[id] = { kind: 'cancelled' }
        return
      case 'expired':
      case 'rejected':
      case 'failed':
      case 'executed':
        decisions[id] = {
          kind: 'result',
          result: {
            action_id: id, action: record.action, status: record.status, result: record.result ?? undefined,
            reason: typeof record.error?.message === 'string' ? record.error.message : undefined,
          },
        }
        return
      default:
        throw new Error()
    }
  } catch {
    if (decisions[id] === checking) {
      decisions[id] = { kind: 'unknown', message: '暂时无法核对提案，请恢复连接后再查，避免重复操作。' }
    }
  }
}

function newIdempotencyKey(): string {
  const uuid = globalThis.crypto?.randomUUID?.()
  return uuid ? `chat_${uuid.replace(/-/g, '').slice(0, 24)}`
    : `chat_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`
}

function restorePendingText(): void {
  if (!draft.value && pendingSend.value) draft.value = pendingSend.value.message
}

function belongsToSeat(frame: AssistantFrame): boolean {
  return frame.type !== 'meta' || frame.operator_id == null || frame.operator_id === assistantIdentity.value.seat
}

function stopStream(): void {
  if (!inflight) return
  inflight.abort()
  inflight = null
  streaming.value = false
  pendingText.value = ''
  restorePendingText()
  streamError.value = '已停止接收这一轮。已提交的操作请以动作台账为准。'
}

async function send(handoff?: ChatRequestDto['handoff']): Promise<void> {
  if (streaming.value) return
  const text = draft.value.trim()
  const request = {
    message: text,
    ...(handoff ? { handoff } : {}),
    session_id: sessionId.value ?? undefined,
    reporter: handoff ? undefined : reporter.value.trim() || undefined,
    region_code: regionCode.value.trim() || undefined,
  }
  const blocked = preflightChat(request)
  if (blocked) {
    streamError.value = blocked
    return
  }
  if (!pendingSend.value || pendingSend.value.message !== text
    || pendingSend.value.reporter !== request.reporter || pendingSend.value.region_code !== request.region_code) {
    pendingSend.value = { message: text, reporter: request.reporter, region_code: request.region_code, key: newIdempotencyKey() }
  }
  const attempt = pendingSend.value
  pendingText.value = attempt.start === undefined ? text : ''
  draft.value = ''
  streaming.value = true
  streamError.value = ''
  const controller = new AbortController()
  inflight = controller
  const proposalIds = new Set<string>()
  function complete(): void {
    streamError.value = ''
    pendingSend.value = null
  }
  try {
    let recorded = false
    let versioned = false
    let ended = false
    let failed = false
    let replied = false
    let turn: string | undefined
    let sequence = 0
    for await (const frame of assistantApi.chat({ ...request, idempotency_key: attempt.key }, { signal: controller.signal })) {
      if (inflight !== controller) return
      if (ended) break
      if (turn || frame.turn_id !== undefined || frame.seq !== undefined) {
        if (!turn && frame.type === 'meta' && !recorded) turn = frame.turn_id
        if (turn && frame.turn_id && frame.turn_id !== turn) continue
        const seq = frame.seq
        if (typeof seq === 'number' && seq > 0 && seq <= sequence) continue
        if (!turn || frame.turn_id !== turn || seq !== sequence + 1 ||
          (frame.step_id && frame.step_id !== turn + ':' + ('step_index' in frame ? frame.step_index ?? 1 : 1))) {
          streamError.value = '回复步骤不完整，请重新查询。'
          return
        }
        sequence = seq
      }
      // 核对回复归属后再替换待重试的记录。一次 POST 只对应一个问题。
      if (frame.type === 'meta') {
        if (!belongsToSeat(frame)) {
          streamError.value = '回复与当前值班席位不匹配，请核对席位后重试。'
          return
        }
        if (recorded && frame.session_id === sessionId.value) continue
        if (recorded || (request.session_id && frame.session_id !== request.session_id && !frame.context_reset)) {
          streamError.value = '回复与当前会话不匹配，请重试。'
          return
        }
      }
      if (!recorded) {
        // 无轮次标识的帧不能拼到上次回复，也不能抹掉待重试的部分结果。
        if (frame.type !== 'meta' && frames.value.length) {
          streamError.value = frame.type === 'error' ? frame.message : '回复缺少会话信息，请重试。'
          return
        }
        if (attempt.start !== undefined) {
          frames.value.splice(attempt.start)
          sentTexts.value.pop()
        }
        attempt.start = frames.value.length
        pendingText.value = ''
        sentTexts.value.push(text)
        recorded = true
      }
      if (frame.type === 'meta') {
        sessionId.value = frame.session_id
        versioned = (frame.stream_version ?? 0) >= 1
      }
      if (frame.type === 'proposal') {
        if (frame.session_id !== sessionId.value) {
          streamError.value = '提案与当前会话不匹配，请重试。'
          return
        }
        if (proposalIds.has(frame.action_id)) continue
        proposalIds.add(frame.action_id)
      }
      if (frame.type === 'done') {
        if (versioned && frame.session_id !== sessionId.value) break
        ended = true
      }
      if (frame.type === 'error') failed = true
      if (frame.type === 'answer' && !frame.text.trim()) continue
      if (frame.type === 'result' || frame.type === 'answer' || frame.type === 'rejected') replied = true
      frames.value.push(frame)
      if (frame.type === 'proposal') {
        // 提案已经落账，即使其后的说明文字断流，也应保留唯一的确认卡。
        watchExpiry(frame, frame.expires_in_seconds * 1000)
        complete()
      }
    }
    if (inflight !== controller) return
    if (!recorded || (versioned && !ended)) {
      if (enforced.value) void refreshAccess()
      if (proposalIds.size) streamError.value = '回复中断，提案已收到，请核对提案。'
      else if (draft.value) streamError.value = '回复中断，已保留正在编辑的内容。'
      else streamError.value = '回复中断，草稿已保留。可直接重新发送。'
      return
    }
    if (failed || proposalIds.size) return
    if (versioned && !replied) {
      streamError.value = '助手没有返回结果，请重试。'
      return
    }
    complete()
  } catch (error) {
    if (inflight !== controller) return
    if (isAbortError(error)) streamError.value = '已停止接收这一轮。已提交的操作请以动作台账为准。'
    else if (isAssistantUnavailable(error)) streamError.value = `语义交互服务未装配：${error instanceof Error ? error.message : String(error)}`
    else if (isAssistantDisabled(error)) streamError.value = '助手出口未启用，这一轮没有发出。'
    else streamError.value = error instanceof Error ? `对话中断：${error.message}` : '对话中断'
  } finally {
    if (inflight === controller) {
      if (handoff) pendingSend.value = null
      else restorePendingText()
      streaming.value = false
      pendingText.value = ''
      inflight = null
    }
  }
}

function forgetSaved(): void {
  try {
    globalThis.sessionStorage?.removeItem(STORAGE_KEY)
  } catch { /* 浏览器可禁用存储，保留本页内存会话即可。 */ }
}

/** 恢复同席位的对话。上次尚未终结的提案只能在核对台账后重新启用。 */
function rehydrate(): void {
  if (enforced.value) return
  try {
    const raw = globalThis.sessionStorage?.getItem(STORAGE_KEY)
    if (!raw) return
    const saved = JSON.parse(raw) as {
      seat?: string
      frames?: AssistantFrame[]
      session_id?: string | null
      handling_warning?: unknown
      decisions?: Record<string, Decision>
      sent_texts?: unknown
      retry?: PendingSend
    }
    if (assistantIdentity.value.hasKey || saved.seat !== assistantIdentity.value.seat
      || !Array.isArray(saved.frames) || !saved.frames.every((frame) => isAssistantFrame(frame) && belongsToSeat(frame))
      || !Array.isArray(saved.sent_texts) || !saved.sent_texts.every((v) => typeof v === 'string')) throw new Error()
    frames.value = saved.frames.slice(-MAX_PERSISTED_FRAMES)
    if (frames.value.length && typeof saved.handling_warning === 'string') handlingWarning.value = saved.handling_warning
    sessionId.value = typeof saved.session_id === 'string' && /^[A-Za-z0-9_-]{4,64}$/.test(saved.session_id) ? saved.session_id : null
    sentTexts.value = saved.sent_texts.slice(-MAX_PERSISTED_FRAMES)
    for (const frame of frames.value) {
      if (frame.type !== 'proposal') continue
      const id = frame.action_id
      const savedDecision = saved.decisions?.[id]
      if (savedDecision?.kind === 'cancelled' || savedDecision?.kind === 'dismissed'
        || (savedDecision?.kind === 'result' && savedDecision.result?.action_id === id)) {
        decisions[id] = savedDecision
      } else {
        decisions[id] = { kind: 'checking' }
        needsCheck.add(id)
      }
    }
    const retry = saved.retry
    if (retry && /^chat_[a-z0-9]{4,59}$/.test(retry.key)) {
      if (typeof retry.message !== 'string' || (retry.reporter != null && typeof retry.reporter !== 'string')
        || (retry.region_code != null && typeof retry.region_code !== 'string') || preflightChat(retry)) throw new Error()
      if (retry.start !== undefined && (!Number.isInteger(retry.start) || retry.start < 0
        || retry.start >= frames.value.length || sentTexts.value.at(-1) !== retry.message
        || frames.value.slice(retry.start).some((frame) => frame.type === 'proposal'))) throw new Error()
      pendingSend.value = retry
      draft.value = retry.message
      reporter.value = retry.reporter ?? ''
      regionCode.value = retry.region_code ?? ''
      streamError.value = '上一轮未完成，原消息已恢复。可直接重新发送。'
    }
  } catch {
    resetAssistantSession()
  }
}

function persist(): void {
  if (enforced.value || assistantIdentity.value.hasKey || (!frames.value.length && !sessionId.value && !pendingSend.value)) {
    forgetSaved()
    return
  }
  const recent = frames.value.slice(-MAX_PERSISTED_FRAMES)
  if (frames.value.length > MAX_PERSISTED_FRAMES) {
    // 截断时从完整轮次恢复，避免把旧问题单独配给残留的 done。若仍有提案则保留卡片和回执。
    const firstTurn = recent.findIndex((frame) => frame.type === 'meta')
    if (firstTurn > 0 && !recent.slice(0, firstTurn).some((frame) => frame.type === 'proposal')) {
      recent.splice(0, firstTurn)
    }
  }
  const turnCount = recent.filter((frame, i) => !i || frame.type === 'meta').length
  const retry = pendingSend.value
  try {
    globalThis.sessionStorage?.setItem(
      STORAGE_KEY,
      JSON.stringify({
        seat: assistantIdentity.value.seat, frames: recent, session_id: sessionId.value,
        handling_warning: recent.length && handlingWarning.value ? handlingWarning.value : undefined,
        decisions: Object.fromEntries(recent.flatMap((frame) => frame.type === 'proposal' && decisions[frame.action_id]
          ? [[frame.action_id, decisions[frame.action_id]]] : [])),
        sent_texts: turnCount ? sentTexts.value.slice(-turnCount) : [],
        retry: retry && {
          ...retry,
          start: retry.start === undefined ? undefined : Math.max(0, retry.start - (frames.value.length - recent.length)),
        },
      }),
    )
  } catch {
    // 写入失败时移除旧副本，避免下次刷新恢复过期记录。
    forgetSaved()
  }
}

rehydrate()
// 只跟踪真正归档的最近 60 帧，避免每次回复递归遍历一整班的历史结果。
watchEffect(persist)

// Only the initiating read-only turn can be revisited. Keep its frames out of
// reactive state, storage and the destination chat. Every other switch drops it.
const transferring = ref(false)
const returnLabel = ref('')
const transferError = ref('')
// A local completion mark, never the other scope's answer, object IDs or totals.
const completedReads = new WeakSet<AssistantFrame>()
export const continuedRead = (frame: AssistantFrame) => completedReads.has(frame)
let restoreRead: (() => Promise<void>) | undefined
let expires: ReturnType<typeof setTimeout> | undefined

function forgetReturn() {
  restoreRead = undefined
  returnLabel.value = ''
  transferError.value = ''
  clearTimeout(expires)
}

function canMove() {
  return !streaming.value && !draft.value.trim() && !pendingSend.value &&
    !Object.values(decisions).some(d => ['busy', 'checking', 'unknown'].includes(d.kind))
}

async function continueRead(target: string, question: string, origin: { userText: string | null; frames: AssistantFrame[] }, step: number) {
  const actor = accessProfile.value
  const source = project.value
  const sourceRevision = source?.revision ?? actor?.revision
  const targetRevision = target ? actor?.projects.find(p => p.project_id === target)?.revision : actor?.revision
  const from = source?.project_id ?? ''
  if (!enforced.value || !sourceRevision || !targetRevision || transferring.value || !canMove() || !!from === !!target) return
  const intent = origin.frames.find(frame => frame.type === 'intent' && frame.step_index === step)
  if (!intent || intent.type !== 'intent' || intent.handoff?.scope !== (target ? 'project' : 'duty') ||
      intent.handoff.question !== question || continuedRead(intent)) return
  const count = intent.handoff.steps
  const isCurrent = () => canMove() && frames.value.includes(intent)
  if (!isCurrent() || origin.frames.some(frame => frame.type === 'proposal')) return
  const revision = accessRevision.value
  const previous = { frames: origin.frames.slice(), text: origin.userText, session: origin.frames.find(f => f.type === 'meta')?.session_id ?? null,
    reporter: reporter.value, region: regionCode.value }
  transferring.value = true
  transferError.value = ''
  try {
    if (!await switchForRead(target, targetRevision, isCurrent) || accessRevision.value !== revision + 1) {
      if (accessRevision.value === revision) transferError.value = '未能核实目标权限或当前对话已变化，未发送查询。'
      return
    }
    const active = accessRevision.value
    const cutoff = Date.now() + 10 * 60_000
    let completed = false
    returnLabel.value = source ? '返回原科研结果' : '返回值班结果'
    restoreRead = async () => {
      const ready = () => canMove() && active === accessRevision.value && Date.now() < cutoff && !!restoreRead
      if (!ready()) return
      if (!await switchForRead(from, sourceRevision, ready) || accessRevision.value !== active + 1) {
        if (accessRevision.value === active) {
          forgetReturn()
          transferError.value = '原身份已变化，未恢复旧结果。'
        }
        return
      }
      if (completed) completedReads.add(intent)
      frames.value = previous.frames
      sentTexts.value = previous.text ? [previous.text] : []
      sessionId.value = previous.session
      reporter.value = previous.reporter
      regionCode.value = previous.region
    }
    expires = setTimeout(forgetReturn, 10 * 60_000)
    draft.value = question
    await send({ project_id: target || null, revision: targetRevision })
    if (accessRevision.value === active && !streamError.value && frames.value.at(-1)?.type === 'done') {
      const answer = frames.value.find(f => f.type === 'answer')
      completed = answer?.requested_steps === count && answer.completed_steps === count
    }
  } finally {
    transferring.value = false
  }
}

async function returnToSource() {
  if (transferring.value || !restoreRead) return
  transferring.value = true
  try { await restoreRead() } finally { transferring.value = false }
}

function clearLocalTimeline(): void {
  forgetReturn()
  for (const timer of expiryTimers.values()) clearTimeout(timer)
  expiryTimers.clear()
  needsCheck.clear()
  protectedReviews = []
  frames.value = []
  handlingWarning.value = ''
  sentTexts.value = []
  pendingText.value = ''
  pendingSend.value = null
  streamError.value = ''
  for (const key of Object.keys(decisions)) delete decisions[key]
}

/** 清的是这一屏的记录；会话号留着，后端那段会话还在时限内就仍接得上。 */
export function clearTimeline(): void {
  if (streaming.value) return
  clearLocalTimeline()
  forgetSaved()
}

/** 新对话不再沿用上文中的区域、预警或指代关系。输入中的文字仍留在编辑框里。 */
export function newConversation(): void {
  if (streaming.value) return
  clearTimeline()
  sessionId.value = null
}

function clearSessionMemory(): void {
  stopStream()
  clearLocalTimeline()
  sessionId.value = null
  draft.value = ''
  reporter.value = isDuty.value ? '值班员' : ''
  regionCode.value = ''
}

export function resetAssistantSession(): void {
  clearSessionMemory()
  forgetSaved()
}

function handOver(proposals: ProposalFrame[]): void {
  if (!proposals.length) return
  frames.value.unshift(...proposals)
  // 验证前可能已有一轮断线的查询。前插复核卡时同步移动重试起点，以免重试移除新卡。
  if (pendingSend.value?.start !== undefined) pendingSend.value.start += proposals.length
  for (const proposal of proposals) void refreshProposal(proposal)
}

watch(assistantIdentity, (current, previous) => {
  stopStream()
  const sameService = current.serviceRevision === previous.serviceRevision
  if (sameService && current.seat && !previous.seat) {
    // 匿名填写后首次设置席位，不丢掉正在编辑的上报内容。
    newConversation()
    return
  }
  if (sameService && current.hasKey && current.seat === previous.seat) {
    // 本席位完成认证，后端身份变了，已收到的待确认卡仍属于当前操作员。
    sessionId.value = null
    streamError.value = ''
    forgetSaved()
    handOver(protectedReviews)
    protectedReviews = []
    return
  }
  // 两名已选席位直接交接时，只有已投第一票的复核提案需要继续显示。
  const review = sameService && current.seat && previous.seat && current.seat !== previous.seat
    ? frames.value.filter((f): f is ProposalFrame => f.type === 'proposal' && decisions[f.action_id]?.kind === 'review')
    : []
  resetAssistantSession()
  if (previous.hasKey) protectedReviews = review
  else handOver(review)
}, { flush: 'sync' })

/** 只给测试用：模拟整页刷新——内存清空、浏览器存储不动，再走一遍装载时接回来的路。 */
export function reloadAssistantSession(): void {
  clearSessionMemory()
  rehydrate()
}

export function useAssistantSession() {
  if (needsCheck.size) {
    for (const frame of frames.value) {
      if (frame.type === 'proposal' && needsCheck.delete(frame.action_id)) void refreshProposal(frame)
    }
  }
  return {
    frames, sentTexts, sessionId, handlingWarning, decisions, draft, reporter, regionCode, streaming, streamError, pendingText, recoverableQuestion,
    clearTimeline, newConversation, refreshProposal, send, stopStream,
    transferring, returnLabel, continueRead, returnToSource, transferError,
  }
}

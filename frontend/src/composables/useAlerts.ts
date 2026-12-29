/**
 * 告警卡片状态（模块级单例，与 `useAssistantSession` 同一取向）。
 *
 * 数据有两条来源，谁是真源要分清：
 * - **台账（GET /alerts）是真源**：状态、确认人、稍后时间都以它为准；
 * - SSE `platform.alert.*` 只负责"快"：卡片先出现（标题来自广播 payload），
 *   随后一次去抖同步把 alert_id 与台账状态补齐——广播先于落账到达是常态，
 *   所以卡片允许短暂没有 alert_id，处置动作在此之前禁用。
 *
 * 分级（需求 D3）：Ⅰ/Ⅱ 自动展开抽屉 + 顶部条；Ⅲ 展开、不抢输入焦点；Ⅳ 只进角标。
 * 演练卡（drill=true）走同一分级呈现，但绝不触发升级——升级在后端就排除了演练。
 */

import { computed, ref, triggerRef, watch, type Ref } from 'vue'

import { AlertApiError, alertApi, type AlertDto } from '@/api/alerts'
import type { OverviewSource } from '@/api/overview'
import { notificationApi, type NotificationDto } from '@/api/notifications'
import { operatorSeat } from '@/api/operatorSeat'
import { accessRevision } from '@/api/access'
import type { StreamEvent } from '@/composables/useEventStream'

const MAX_CARDS = 200
const MAX_NOTICES = 20
const SYNC_DEBOUNCE_MS = 400

const cards = ref<AlertDto[]>([])
const syncing = ref(false)
const syncError = ref('')
const lastSyncAt = ref(0)
const notices = ref<NotificationDto[]>([])
const noticeError = ref('')

/** 见过的 warning_id：同一预警的重复广播与重连补发都不再出第二张卡。 */
const seen = new Set<string>()
let syncTimer: number | undefined
let attached: Ref<StreamEvent[]> | null = null

const ALERT_SUBJECT = 'platform.alert.'

function isTerminal(status: string): boolean {
  return status === 'merged' || status === 'closed'
}

function isOpen(card: AlertDto): boolean {
  return !isTerminal(card.status)
}

function snoozeActive(card: AlertDto): boolean {
  return card.snooze_until !== null && Date.parse(card.snooze_until) > Date.now()
}

// 到点即恢复角标和紧急列表，不依赖下次事件推送。只保留距离最近的一个计时器。
watch(() => cards.value.map(card => card.snooze_until), (times, _, onCleanup) => {
  const now = Date.now()
  const deadlines = times.flatMap(time => time ? [Date.parse(time)] : []).filter(time => time > now)
  if (!deadlines.length) return
  const timer = window.setTimeout(() => triggerRef(cards), Math.min(Math.min(...deadlines) - now, 2_147_483_647))
  onCleanup(() => window.clearTimeout(timer))
})

const urgentCards = computed(() => cards.value.filter(
  urgent,
))
export function alertSource(card: AlertDto): OverviewSource {
  return card.source ?? (card.drill ? 'drill' : 'unverified')
}
type Counts = Partial<Record<OverviewSource, number>>
const remainder = ref<{ open: Counts; urgent: Counts }>({ open: {}, urgent: {} })
const cursor = ref<string | null>(null)
const paging = ref(false)
const openCards = computed(() => cards.value.filter(isOpen))
function addCounts(base: Counts, rows: AlertDto[], delta = 1): Counts {
  const counts = { ...base }
  for (const card of rows) {
    const key = alertSource(card)
    counts[key] = Math.max(0, (counts[key] ?? 0) + delta)
  }
  return counts
}
function urgent(card: AlertDto) {
  return isOpen(card) && card.status !== 'acked' && card.level <= 2 && !snoozeActive(card)
}
const openCounts = computed(() => addCounts(remainder.value.open, openCards.value))
const urgentCounts = computed(() => addCounts(remainder.value.urgent, urgentCards.value))
const total = (counts: Counts) => Object.values(counts).reduce((n, count) => n + (count ?? 0), 0)
const urgentCount = computed(() => total(urgentCounts.value))
const badgeCount = computed(() => total(openCounts.value))
const urgentDrillCount = computed(() => urgentCounts.value.drill ?? 0)
let revision = 0
let resync = false

async function extend(warningId?: string): Promise<void> {
  if (warningId && cards.value.some(card => card.warning_id === warningId && card.alert_id)) return
  if (!warningId && (paging.value || !cursor.value || syncing.value)) return
  const current = revision
  if (!warningId) paging.value = true
  try {
    const params = warningId ? { warning_id: warningId } : { after: cursor.value ?? undefined }
    const page = await alertApi.list({ open_only: true, limit: MAX_CARDS, ...params })
    if (current !== revision) return
    const existing = new Set(cards.value.filter(card => card.alert_id).map(card => card.warning_id))
    const extra = page.items.filter(card => !existing.has(card.warning_id))
    const ids = new Set(extra.map(card => card.warning_id))
    remainder.value = {
      open: addCounts(remainder.value.open, extra, -1),
      urgent: addCounts(remainder.value.urgent, extra.filter(urgent), -1),
    }
    cards.value = [...cards.value.filter(card => !ids.has(card.warning_id)), ...extra]
    sortByUrgency(cards.value)
    if (!warningId) cursor.value = page.next_after ?? null
    syncError.value = ''
  } catch {
    if (current === revision) syncError.value = warningId ? '读取指定告警失败，请重试' : '读取下一页失败，请重试'
  } finally {
    if (!warningId) paging.value = false
  }
}

function sortByUrgency(rows: AlertDto[]): void {
  rows.sort((a, b) => a.level - b.level || Date.parse(b.created_at) - Date.parse(a.created_at))
}

/** 保留本地卡上比台账更丰富的展示字段（广播先到、台账 title 缺失时用本地的）。 */
function mergeAlert(row: AlertDto, local?: AlertDto): AlertDto {
  return {
    ...row,
    source: row.source ?? (row.drill === local?.drill ? local.source : undefined),
    title: row.title || local?.title || '',
    hazard_type: row.hazard_type || local?.hazard_type || '',
  }
}

async function sync(): Promise<void> {
  const scope = accessRevision.value
  if (syncing.value) { resync = true; return }
  syncing.value = true
  syncError.value = ''
  try {
    const beforeSync = new Map(cards.value.map((card) => [card.warning_id, card]))
    const body = await alertApi.list({ open_only: true, limit: MAX_CARDS })
    if (scope !== accessRevision.value) return
    // Preserve pages the operator has already opened, never use the page length as a ledger total.
    const wanted = cards.value.filter(card => card.alert_id).length
    let after = body.next_after
    while (after && body.items.length < wanted) {
      const page = await alertApi.list({ open_only: true, limit: MAX_CARDS, after })
      if (scope !== accessRevision.value) return
      body.items = body.items.concat(page.items)
      if (!page.items.length || page.next_after === after) { after = null; break }
      after = page.next_after
    }
    revision++
    cursor.value = after ?? null
    remainder.value = {
      open: addCounts(body.open_counts ?? {}, body.items, -1),
      urgent: addCounts(body.urgent_counts ?? {}, body.items.filter(urgent), -1),
    }
    const byWarning = new Map(cards.value.map((card) => [card.warning_id, card]))
    const onLedger = new Set(body.items.map((row) => row.warning_id))
    const merged = body.items.map((row) => {
      const local = byWarning.get(row.warning_id)
      // 对账发出后收到的处置回执，比这次列表快照更新。
      if (local?.alert_id && local !== beforeSync.get(row.warning_id)) return local
      return mergeAlert(row, local)
    })
    // 大页可能截断历史。完整列表则只保留尚未落账的广播，清掉已经结案的卡。
    for (const card of cards.value) {
      if (!onLedger.has(card.warning_id) && !card.alert_id) merged.push(card)
    }
    sortByUrgency(merged)
    cards.value = merged
    lastSyncAt.value = Date.now()
  } catch (error) {
    if (scope === accessRevision.value) syncError.value = error instanceof AlertApiError ? error.message : '告警对账失败'
  } finally {
    if (scope === accessRevision.value) {
      syncing.value = false
      if (resync) { resync = false; scheduleSync() }
    }
  }
}

let noticeRequest = 0
const dismissing = new Set<number>()
// Stream notifications can arrive just before commit. After a short grace
// period the unread list is authoritative, including reads on other devices.
const provisional = new Map<number, number>()
watch(accessRevision, () => {
  revision++
  noticeRequest++
  if (syncTimer !== undefined) window.clearTimeout(syncTimer)
  syncTimer = undefined
  cards.value = []
  notices.value = []
  remainder.value = { open: {}, urgent: {} }
  cursor.value = null
  lastSyncAt.value = 0
  paging.value = syncing.value = resync = false
  syncError.value = noticeError.value = ''
  seen.clear()
  provisional.clear()
  dismissing.clear()
}, { flush: 'sync' })
async function syncNotices(): Promise<void> {
  const request = ++noticeRequest
  const seat = operatorSeat.value
  notices.value = notices.value.filter((item) => item.recipient === seat)
  noticeError.value = ''
  if (!seat) return
  try {
    const body = await notificationApi.list({ unread_only: true, limit: MAX_NOTICES })
    if (operatorSeat.value !== seat || request !== noticeRequest) return
    const persisted = body.items.filter(row => !row.read_at && !dismissing.has(row.id))
    for (const item of body.items) provisional.delete(item.id)
    const fresh = notices.value.filter(row => (provisional.get(row.id) ?? 0) > Date.now())
    notices.value = [...persisted, ...fresh].sort((a, b) => b.id - a.id).slice(0, MAX_NOTICES)
  } catch (error) {
    if (operatorSeat.value !== seat || request !== noticeRequest) return
    noticeError.value = error instanceof Error ? error.message : '通知对账失败'
  }
}

function dismissNotice(id: number): void {
  const seat = operatorSeat.value
  const item = notices.value.find(row => row.id === id)
  noticeRequest++
  dismissing.add(id)
  notices.value = notices.value.filter(row => row.id !== id)
  void notificationApi.read(id).then(() => {
    noticeRequest++
  }).catch(() => {
    if (seat !== operatorSeat.value) return
    if (item && !notices.value.some(row => row.id === id)) notices.value.unshift(item)
    noticeError.value = '标记已读失败，请重试'
  }).finally(() => dismissing.delete(id))
}

function scheduleSync(): void {
  if (syncTimer !== undefined) return
  syncTimer = window.setTimeout(() => {
    syncTimer = undefined
    void sync()
  }, SYNC_DEBOUNCE_MS)
}

function onEvents(events: StreamEvent[]): void {
  let fresh = 0
  for (const event of events) {
    if (event.subject === 'notify.sent') {
      const payload = event.payload ?? {}
      const recipient = String(payload.recipient ?? '')
      if (operatorSeat.value === '' || recipient !== operatorSeat.value) continue
      const id = Number(payload.id ?? 0)
      if (id && (dismissing.has(id) || notices.value.some(item => item.id === id))) continue
      noticeRequest++
      provisional.set(id, Date.now() + 5000)
      if (provisional.size > MAX_NOTICES) provisional.delete(provisional.keys().next().value ?? -1)
      notices.value.unshift({
        id,
        recipient,
        message: String(payload.message ?? ''),
        kind: String(payload.kind ?? 'lead'),
        sender: String(payload.sender ?? ''),
        space_id: typeof payload.space_id === 'string' ? payload.space_id : null,
        created_at: typeof payload.created_at === 'string' ? payload.created_at : event.ts,
        read_at: null,
      })
      notices.value = notices.value.slice(0, MAX_NOTICES)
      continue
    }
    if (!event.subject.startsWith(ALERT_SUBJECT)) continue
    const warningId = String(event.payload?.warning_id ?? '')
    if (!warningId || seen.has(warningId)) continue
    seen.add(warningId)
    if (seen.size > MAX_CARDS * 5) seen.delete(seen.values().next().value ?? '')
    if (cards.value.some(card => card.warning_id === warningId)) continue
    fresh += 1
    cards.value.unshift({
      alert_id: '',
      warning_id: warningId,
      level: Number(event.payload?.risk_level ?? 4),
      region_code: Array.isArray(event.payload?.regions) ? String(event.payload.regions[0] ?? '') : '',
      status: 'raised',
      ack_by: null,
      ack_at: null,
      assigned_to: null,
      snooze_until: null,
      escalated_at: null,
      drill: event.payload?.drill === true,
      created_at: event.ts,
      title: typeof event.payload?.title === 'string' ? event.payload.title : '',
      hazard_type: '',
    })
  }
  if (fresh > 0) scheduleSync()
}

/** 处置动作的统一出口：失败返回一句可读原因，成功返回空串并就地更新卡片。 */
async function runAction(card: AlertDto, run: (alertId: string) => Promise<AlertDto>): Promise<string> {
  const seat = operatorSeat.value
  let alertId = card.alert_id
  if (!alertId) {
    await sync()
    if (operatorSeat.value !== seat) return '值班席位已切换，请重新核对告警。'
    alertId = cards.value.find((row) => row.warning_id === card.warning_id)?.alert_id ?? ''
  }
  if (!alertId) return '告警尚未落账，稍后再试'
  try {
    const updated = await run(alertId)
    const index = cards.value.findIndex((row) => row.alert_id === alertId)
    if (index >= 0) cards.value.splice(index, 1, mergeAlert(updated, card))
    return ''
  } catch (error) {
    if (error instanceof AlertApiError) {
      if (error.code === 'E_OPERATOR_REQUIRED') return '请先在告警面板确认值班席位。'
      if (error.status === 403) return error.message || '当前席位没有这个处置权限'
      if (error.status === 409) return '这条告警已被处置，刷新后以台账为准'
      if (error.status === 404) return '告警不存在或台账形态不可用'
    }
    return error instanceof Error ? error.message : '处置失败'
  }
}

export function useAlerts() {
  /**
   * 挂到共享事件流上（App.vue 调用一次；幂等）。恢复连接时自动对账一次：
   * 断流期间的告警不靠本地缓存脑补，以台账为准。
   */
  function attachStream(handle: { events: Ref<StreamEvent[]>; connected: Ref<boolean>; active?: Ref<boolean> }): void {
    if (attached === handle.events) return
    attached = handle.events
    // immediate：挂上时流里已有的历史告警也要出卡（seen 集合保证重复广播不出第二张）
    watch(handle.events, (events) => {
      if (handle.active?.value !== false) onEvents(events)
    }, { immediate: true })
    watch(handle.connected, (now, prev) => {
      if (now && !prev && handle.active?.value !== false) {
        scheduleSync()
        void syncNotices()
      }
    })
  }

  /** 主动对账（页面进入 / 手动刷新时）。 */
  function refresh(): void {
    void sync()
    void syncNotices()
  }

  function ack(card: AlertDto): Promise<string> {
    return runAction(card, (id) => alertApi.ack(id).then((body) => body.alert))
  }

  function transfer(card: AlertDto, assignee: string): Promise<string> {
    return runAction(card, (id) => alertApi.transfer(id, assignee).then((body) => body.alert))
  }

  function snooze(card: AlertDto, minutes: number): Promise<string> {
    return runAction(card, (id) => alertApi.snooze(id, minutes).then((body) => body.alert))
  }

  return {
    cards,
    syncing,
    syncError,
    lastSyncAt,
    notices,
    noticeError,
    dismissNotice,
    /** 还在桌上的（未合并、未关闭），已按严重度排序。 */
    openCards,
    openCounts,
    urgentCounts,
    urgentCount,
    paging,
    loadMore: () => extend(),
    ensureWarning: (id: string) => extend(id),
    /** Ⅰ/Ⅱ 级待确认且未稍后提醒，与顶部入口共用同一口径。 */
    urgentCards,
    urgentDrillCount,
    atListLimit: computed(() => Boolean(cursor.value)),
    badgeCount,
    attachStream,
    refresh,
    ack,
    transfer,
    snooze,
    snoozeActive,
  }
}

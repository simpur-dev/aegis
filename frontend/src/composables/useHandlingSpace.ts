/**
 * 处置空间状态（每个工作区独立持有选区，复用同一事件流）。
 *
 * 数据真源是 `/spaces` 台账；SSE `handling.task.changed` 只负责"快"：
 * - 事件带 `version`，只接受比本地新的那版——乱序到达或重连补发的旧帧不会把界面改回去；
 * - 断线重连后拉一次列表 + 详情对账，断流期间发生的状态变化不靠本地脑补；
 * - 写动作把本地看到的 `version` 作为 `expected_version` 交给后端，409 就是"被别人抢先改过"，
 *   界面明说并重新对账（FR-4.3）。
 */

import { computed, ref, watch, type Ref } from 'vue'

import {
  SpaceApiError,
  spaceApi,
  type HandlingTaskDto,
  type SpaceApiClient,
  type SpaceDetailDto,
  type SpaceSummaryDto,
} from '@/api/spaces'
import type { StreamEvent } from '@/composables/useEventStream'

const SYNC_DEBOUNCE_MS = 400
const LIST_LIMIT = 20
const TASK_SUBJECT = 'handling.task.changed'

/** 助手沿用共享实例。值班页拥有独立的选区和请求版本，打开抽屉不会切走当前任务。 */
export function createHandlingSpace() {
  const recentSpaces = ref<SpaceSummaryDto[]>([])
  const currentSpaceId = ref('')
  const detail = ref<SpaceDetailDto | null>(null)
  const syncing = ref(false)
  const detailLoading = ref(false)
  const missing = ref(false)
  const listError = ref('')
  const detailError = ref('')
  const error = computed(() => detailError.value || listError.value)
  const versionConflict = ref('')
  const persistent = ref(false)
  const lastSyncAt = ref(0)

  const tasks = computed<HandlingTaskDto[]>(() => detail.value?.tasks ?? [])
  const participants = computed<string[]>(() => detail.value?.participants ?? [])
  const statusCounts = computed<Record<string, number>>(() => detail.value?.status_counts ?? {})
  const spaces = computed<SpaceSummaryDto[]>(() => {
    const current = detail.value
    const recent = recentSpaces.value
    if (!current || recent.some(row => row.space_id === current.space.space_id)) return recent
    const closed = current.status_counts.closed ?? 0
    return [{
      ...current.space,
      tasks_total: current.tasks_total,
      tasks_open: current.tasks_total - closed,
      tasks_closed: closed,
    }, ...recent]
  })

  let attached: Ref<StreamEvent[]> | null = null
  let stops: Array<() => void> = []
  let syncTimer: number | undefined
  let client: SpaceApiClient = spaceApi
  let detailRevision = 0
  let listRevision = 0
  let selectionPinned = false
  let pinnedWarning = ''
  let loadingSpaceId = ''

  function withTasks(body: SpaceDetailDto, rows: HandlingTaskDto[]): SpaceDetailDto {
    const counts: Record<string, number> = {}
    for (const row of rows) counts[row.status] = (counts[row.status] ?? 0) + 1
    return {
      ...body, tasks: rows, tasks_total: rows.length, status_counts: counts,
      participants: [...new Set(rows.map(row => row.assignee).filter((id): id is string => id !== null))].sort(),
    }
  }

  /** 只接受版本更新的帧；同时重算状态计数，避免界面上"总数"与列表对不上。 */
  function applyTask(incoming: HandlingTaskDto): void {
    if (detail.value === null || incoming.space_id !== currentSpaceId.value || detail.value.space.space_id !== incoming.space_id) return
    const rows = [...detail.value.tasks]
    const index = rows.findIndex((row) => row.task_id === incoming.task_id)
    if (index >= 0 && rows[index]!.version >= incoming.version) return
    if (index >= 0) rows.splice(index, 1, { ...rows[index], ...incoming })
    else rows.unshift(incoming)
    detail.value = withTasks(detail.value, rows)
    const open = rows.filter(row => row.status !== 'closed').length
    recentSpaces.value = recentSpaces.value.map(row => row.space_id === incoming.space_id
      ? { ...row, tasks_total: rows.length, tasks_open: open, tasks_closed: rows.length - open }
      : row)
  }

  function readableFailure(err: unknown): string {
    if (!(err instanceof SpaceApiError)) return err instanceof Error ? err.message : '处置空间对账失败'
    if (err.code === 'E_OPERATOR_REQUIRED') return '请先在告警面板确认值班席位。'
    if (err.status === 403) return err.message || '当前席位没有这个处置权限'
    if (err.status === 404) return '空间或任务不存在（可能已被关闭）'
    return err.message
  }

  async function syncDetail(): Promise<void> {
    const spaceId = currentSpaceId.value
    if (spaceId && loadingSpaceId === spaceId) return
    const revision = ++detailRevision
    loadingSpaceId = spaceId
    if (!detail.value || detail.value.space.space_id !== spaceId) detailError.value = ''
    missing.value = false
    if (detail.value?.space.space_id !== spaceId) detail.value = null
    detailLoading.value = !!spaceId
    if (!spaceId) return
    try {
      const body = await client.detail(spaceId)
      if (revision !== detailRevision) return
      if (body.space.space_id !== spaceId || (pinnedWarning && body.space.warning_id !== pinnedWarning)
        || body.tasks.some(task => task.space_id !== spaceId)) {
        detail.value = null
        detailError.value = '任务与所选预警不匹配，已暂停办理，请刷新核对。'
        return
      }
      detailError.value = ''
      // 迟到的 GET 不能把 SSE 刚更新的已认领任务退回待认领。
      const visible = new Map(tasks.value.map(row => [row.task_id, row]))
      const merged = body.tasks.map(row => {
        const live = visible.get(row.task_id)
        return live && live.version > row.version ? { ...row, ...live } : row
      })
      detail.value = withTasks(body, merged)
      persistent.value = body.persistent
    } catch (cause) {
      if (revision !== detailRevision) return
      if (cause instanceof SpaceApiError && cause.status === 404 && cause.code === 'E_TARGET_NOT_FOUND') {
        detail.value = null
        missing.value = true
      } else {
        detailError.value = readableFailure(cause)
      }
    } finally {
      if (revision === detailRevision) {
        loadingSpaceId = ''
        detailLoading.value = false
      }
    }
  }

  async function syncAll(): Promise<void> {
    if (syncing.value) return
    const revision = ++listRevision
    syncing.value = true
    listError.value = ''
    try {
      const body = await client.list({ open_only: true, limit: LIST_LIMIT })
      if (revision !== listRevision) return
      recentSpaces.value = body.items
      persistent.value = body.persistent
      if (pinnedWarning) {
        const match = body.items.find(row => row.warning_id === pinnedWarning)
        if (match) currentSpaceId.value = match.space_id
      } else if (!selectionPinned && !body.items.some((row) => row.space_id === currentSpaceId.value)) {
        currentSpaceId.value = body.items[0]?.space_id ?? ''
      }
      await syncDetail()
      if (revision === listRevision) lastSyncAt.value = Date.now()
    } catch (err) {
      if (revision !== listRevision) return
      listError.value = readableFailure(err)
      if (currentSpaceId.value) await syncDetail()
    } finally {
      if (revision === listRevision) syncing.value = false
    }
  }

  function scheduleSync(): void {
    if (syncTimer !== undefined) window.clearTimeout(syncTimer)
    syncTimer = window.setTimeout(() => void syncAll(), SYNC_DEBOUNCE_MS)
  }

  function onEvents(events: StreamEvent[]): void {
    let hitOtherSpace = false
    for (const event of events) {
      if (event.subject !== TASK_SUBJECT) continue
      const payload = event.payload ?? {}
      const spaceId = typeof payload.space_id === 'string' ? payload.space_id : ''
      const version = Number(payload.version ?? 0)
      if (spaceId === '' || !Number.isFinite(version) || version < 1) continue
      if (spaceId === currentSpaceId.value) {
        applyTask({
          task_id: String(payload.task_id ?? ''),
          space_id: spaceId,
          stu_id: String(payload.stu_id ?? ''),
          status: String(payload.status ?? ''),
          assignee: typeof payload.assignee === 'string' ? payload.assignee : null,
          version,
          updated_at: typeof payload.updated_at === 'string' ? payload.updated_at : event.ts,
        })
      } else {
        hitOtherSpace = true
      }
    }
    if (hitOtherSpace) scheduleSync()
  }

  async function runAction(task: HandlingTaskDto, run: () => Promise<{ task: HandlingTaskDto }>): Promise<string> {
    if (task.space_id !== currentSpaceId.value) return '预警已切换，请重新选择任务。'
    if (detail.value?.space.status !== 'open') return '处置空间当前无法办理，请刷新后核对。'
    if (detailError.value) return '详情更新失败，请刷新后再办理。'
    try {
      const body = await run()
      if (task.space_id !== currentSpaceId.value) return ''
      if (body.task.space_id !== task.space_id || body.task.task_id !== task.task_id) {
        detailError.value = '任务回执与提交的任务不匹配，请刷新核对。'
        return detailError.value
      }
      applyTask(body.task)
      versionConflict.value = ''
      return ''
    } catch (err) {
      if (task.space_id !== currentSpaceId.value) return ''
      if (err instanceof SpaceApiError && err.status === 409) {
        versionConflict.value = '这条任务已被他人处置，已按台账重新对账'
        void syncAll()
        return versionConflict.value
      }
      return readableFailure(err)
    }
  }

  /** 测试之间要能拿到干净状态：清掉 watch 句柄与去抖计时器，避免跨用例串状态。 */
  function resetHandlingSpace(nextClient: SpaceApiClient = spaceApi): void {
    for (const stop of stops) stop()
    stops = []
    attached = null
    client = nextClient
    clearHandlingSpace()
  }

  function clearHandlingSpace(): void {
    pinnedWarning = ''
    ++detailRevision
    ++listRevision
    selectionPinned = false
    loadingSpaceId = ''
    if (syncTimer !== undefined) window.clearTimeout(syncTimer)
    syncTimer = undefined
    recentSpaces.value = []
    currentSpaceId.value = ''
    detail.value = null
    syncing.value = false
    detailLoading.value = missing.value = false
    listError.value = detailError.value = ''
    versionConflict.value = ''
    persistent.value = false
    lastSyncAt.value = 0
  }

  function attachStream(handle: { events: Ref<StreamEvent[]>; connected: Ref<boolean>; active?: Ref<boolean> }): void {
    if (attached === handle.events) return
    for (const stop of stops) stop()
    attached = handle.events
    // immediate：挂上时流里已有的历史事件也要能补上（版本闸保证旧帧不覆盖新态）
    stops = [
      watch(handle.events, (events) => {
        if (handle.active?.value !== false) onEvents(events)
      }, { immediate: true }),
      watch(handle.connected, (now, prev) => {
        if (now && !prev && handle.active?.value !== false) void syncAll()
      }),
    ]
  }

  function select(spaceId: string): void {
    pinnedWarning = ''
    selectionPinned = !!spaceId
    currentSpaceId.value = spaceId
    versionConflict.value = ''
    void syncDetail()
  }

  function selectWarning(warningId: string): void {
    // 创建处置空间时直接采用预警编号。列表明细优先兼容已有的业务编号。
    const space = spaces.value.find(row => row.warning_id === warningId)
    pinnedWarning = warningId
    selectionPinned = true
    currentSpaceId.value = space?.space_id ?? warningId
    versionConflict.value = ''
    void syncDetail()
  }

  function showRecent(): void {
    pinnedWarning = ''
    selectionPinned = false
    currentSpaceId.value = recentSpaces.value[0]?.space_id ?? ''
    versionConflict.value = ''
    void syncAll()
    void syncDetail()
  }

  function claim(task: HandlingTaskDto): Promise<string> {
    return runAction(task, () => client.claim(task.space_id, task.task_id, task.version))
  }

  function ack(task: HandlingTaskDto): Promise<string> {
    return runAction(task, () => client.ack(task.space_id, task.task_id, task.version))
  }

  function transfer(task: HandlingTaskDto, assignee: string): Promise<string> {
    return runAction(task, () => client.transfer(task.space_id, task.task_id, assignee, task.version))
  }

  return {
    reset: resetHandlingSpace,
    clear: clearHandlingSpace,
    spaces,
    currentSpaceId,
    detail,
    tasks,
    participants,
    statusCounts,
    syncing,
    detailLoading,
    missing,
    detailError,
    error,
    versionConflict,
    persistent,
    lastSyncAt,
    attachStream,
    refresh: () => void syncAll(),
    select,
    selectWarning,
    showRecent,
    claim,
    ack,
    transfer,
  }
}

const shared = createHandlingSpace()
export const resetHandlingSpace = shared.reset
export const clearHandlingSpace = shared.clear
export function useHandlingSpace() { return shared }

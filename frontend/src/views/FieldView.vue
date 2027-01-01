<script setup lang="ts">
import {
  ArrowLeftOutlined, EnvironmentOutlined, FormOutlined, ReloadOutlined, SearchOutlined, SendOutlined, UserOutlined,
} from '@ant-design/icons-vue'
import { Modal as AModal } from 'ant-design-vue'
import { useMediaQuery } from '@vueuse/core'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { accessProfile, accessRevision, account } from '@/api/access'
import {
  FIELD_REPORT_STATUS_LABELS, FIELD_REPORT_STATUS_ORDER, FieldReportApiError, fieldReportsApi, REVIEW_CHOICE_LABELS,
  SUPPLEMENT_LIMITS,
  type FieldReportBoardDto, type FieldReportDto, type FieldReportStatus, type ReviewChoice,
} from '@/api/fieldReports'
import { clearOperatorSeat, lookupOperatorSeat, operatorSeat, setOperatorSeat, type OperatorProfile } from '@/api/operatorSeat'
import { fetchRegions, type RegionDirectory } from '@/api/overview'
import { legSourceLabel } from '@/api/reports'
import { HAZARD_LABELS, RISK_LABELS, type HazardType, type RiskLevel } from '@/api/types'
import { WorkflowError, workflowApi, type DecisionInput } from '@/api/workflow'
import PageHero from '@/components/PageHero.vue'
import ReportForm from '@/components/reports/ReportForm.vue'
import { formatOperatingTime } from '@/utils/clock'

const REFRESH_MS = 15_000
const BOARD_LIMIT = 100
const SEAT_ROLES: Record<string, string> = { duty: '值班员', lead: '值班长', admin: '管理员' }

const route = useRoute()
const router = useRouter()
const narrow = useMediaQuery('(max-width: 899px)')

const board = ref<FieldReportBoardDto | null>(null)
const loading = ref(false)
const refreshError = ref('')
const offline = ref(typeof navigator !== 'undefined' && navigator.onLine === false)
const detail = ref<FieldReportDto | null>(null)
const detailError = ref('')
const detailLoading = ref(false)
const selectedId = ref(typeof route.query.report === 'string' ? route.query.report.trim() : '')
const search = ref('')
const statusFilter = ref<FieldReportStatus | ''>('')
const regionFilter = ref(typeof route.query.region === 'string' ? route.query.region.trim().toUpperCase() : '')
const directory = ref<RegionDirectory | null>(null)
const reportOpen = ref(false)
const reportRegion = ref('')
const detailPanel = ref<HTMLElement | null>(null)
const listPanel = ref<HTMLElement | null>(null)

let boardRequest: AbortController | undefined
let detailRequest: AbortController | undefined
let directoryRequest: AbortController | undefined
let poll: ReturnType<typeof setInterval> | undefined

const items = computed(() => board.value?.items ?? [])
const counties = computed(() => directory.value?.counties ?? [])

const current = computed<FieldReportDto | null>(() => {
  const id = selectedId.value
  if (!id) return null
  if (detailError.value && detail.value?.report_id !== id) return null
  if (detail.value?.report_id === id) return detail.value
  return items.value.find(item => item.report_id === id) ?? null
})

const regionOptions = computed(() => {
  const map = new Map<string, string>()
  for (const county of counties.value) map.set(county.code, county.name)
  for (const item of items.value) if (!map.has(item.region_code)) map.set(item.region_code, item.region_name || item.region_code)
  if (regionFilter.value && !map.has(regionFilter.value)) map.set(regionFilter.value, regionFilter.value)
  return [...map.entries()].map(([code, name]) => ({ code, name })).sort((a, b) => a.code.localeCompare(b.code))
})

const filteredItems = computed(() => {
  const term = search.value.trim().toLowerCase()
  return items.value.filter((item) => {
    if (statusFilter.value && item.status !== statusFilter.value) return false
    if (regionFilter.value && item.region_code !== regionFilter.value) return false
    if (!term) return true
    return [
      item.report_id, item.reporter, item.note, item.region_code, item.region_name ?? '', item.prefecture ?? '',
      hazardLabel(item.hazard_type), item.hazard_hint ?? '',
    ].some(text => text.toLowerCase().includes(term))
  })
})

const hasActiveFilter = computed(() => search.value.trim() !== '' || statusFilter.value !== '' || regionFilter.value !== '')

const summaryTiles = computed(() => {
  const counts = board.value?.status_counts
  return [
    { key: '' as const, label: '全部', count: board.value ? board.value.total : null },
    ...FIELD_REPORT_STATUS_ORDER.map(status => ({
      key: status,
      label: FIELD_REPORT_STATUS_LABELS[status],
      count: counts ? counts[status] ?? 0 : null,
    })),
  ]
})

const headingStatus = computed(() => {
  if (offline.value) return { tone: 'idle' as const, text: '离线，暂停更新' }
  if (!board.value && loading.value) return { tone: 'idle' as const, text: '正在读取现场信息' }
  if (refreshError.value) return { tone: 'warn' as const, text: board.value ? '刷新失败，显示上次读取结果' : '现场信息暂不可用' }
  if (!board.value) return { tone: 'idle' as const, text: '尚未读取' }
  const counts = board.value.status_counts
  const broken = counts.review_unavailable ?? 0
  const pending = counts.needs_review ?? 0
  if (broken > 0) return { tone: 'warn' as const, text: `${broken} 条待核实信息缺少可用核签单` }
  if (pending > 0) return { tone: 'warn' as const, text: `${pending} 条待人工核实` }
  if (board.value.total === 0) return { tone: 'idle' as const, text: '暂无现场上报' }
  return { tone: 'ok' as const, text: '现场信息已核对' }
})

const caption = '一线人员提交、补充和核实现场信息；每条记录都标明初判去向与核验状态。'

const freshness = computed(() => {
  if (!board.value) return ''
  const parts = [`更新于 ${formatOperatingTime(board.value.as_of)}（UTC+8）`, '每 15 秒自刷']
  if (board.value.truncated) parts.push(`仅统计最近 ${board.value.window} 条，更早记录未计入`)
  return parts.join(' ｜ ')
})

const freshnessText = computed(() => {
  if (freshness.value) return freshness.value
  if (loading.value) return '正在读取现场信息…'
  if (refreshError.value) return '尚未读取到现场信息，暂无更新时间'
  return '尚未读取现场信息'
})

function hazardLabel(value: string | null | undefined): string {
  if (!value) return '未定灾种'
  return HAZARD_LABELS[value as HazardType] ?? value
}

function hazardHintLabel(value: string | null | undefined): string {
  if (!value) return '未填'
  return HAZARD_LABELS[value as HazardType] ?? value
}

function regionLabel(item: FieldReportDto): string {
  if (item.region_name) return item.prefecture ? `${item.region_name} · ${item.prefecture}` : item.region_name
  return item.region_code
}

function levelLabel(level: number | null | undefined): string {
  if (level === null || level === undefined) return '未定级'
  return `${RISK_LABELS[level as RiskLevel] ?? level}（${level} 级）`
}

function levelStyle(level: number | null | undefined): Record<string, string> | undefined {
  if (level === null || level === undefined || level < 1 || level > 5) return undefined
  return { color: `var(--aeg-risk-text-${level})` }
}

function pct(value: number): string {
  return `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`
}

function roleLabel(role: string | null | undefined): string {
  return role ? SEAT_ROLES[role] ?? role : '未授权'
}

function isAbort(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  return error.name === 'CanceledError' || error.name === 'AbortError' || (error as { code?: string }).code === 'ERR_CANCELED'
}

function describeLoadError(error: unknown): string {
  if (error instanceof FieldReportApiError) {
    return error.unavailable ? '现场信息台账暂不可用，请稍后重试。' : error.message
  }
  return '现场信息读取失败，请检查后端连接后重试。'
}

function applyBoard(next: FieldReportBoardDto): void {
  board.value = next
  const id = selectedId.value
  if (!id) return
  const item = next.items.find(row => row.report_id === id)
  if (item) {
    detail.value = item
    return
  }
  if (!offline.value && detail.value?.report_id !== id) void loadDetail(id)
}

async function loadBoard(silent = false): Promise<void> {
  boardRequest?.abort()
  const controller = new AbortController()
  boardRequest = controller
  if (!silent) loading.value = true
  refreshError.value = ''
  try {
    const next = await fieldReportsApi.list({ limit: BOARD_LIMIT, region_code: regionFilter.value || undefined }, controller.signal)
    if (controller.signal.aborted) return
    applyBoard(next)
  } catch (error) {
    if (controller.signal.aborted || isAbort(error)) return
    refreshError.value = describeLoadError(error)
  } finally {
    if (boardRequest === controller) {
      boardRequest = undefined
      loading.value = false
    }
  }
}

async function loadDetail(reportId: string): Promise<void> {
  if (!reportId) return
  detailRequest?.abort()
  const controller = new AbortController()
  detailRequest = controller
  detailLoading.value = true
  detailError.value = ''
  try {
    const view = await fieldReportsApi.detail(reportId, controller.signal)
    if (controller.signal.aborted || selectedId.value !== reportId) return
    detail.value = view
  } catch (error) {
    if (controller.signal.aborted || isAbort(error) || selectedId.value !== reportId) return
    if (error instanceof FieldReportApiError && error.notFound) {
      detail.value = null
      detailError.value = '未找到这条现场信息（可能已不存在或已被清理）。'
    } else if (error instanceof FieldReportApiError && error.unavailable) {
      detailError.value = '现场信息台账暂不可用，请稍后重试。'
    } else {
      detailError.value = error instanceof Error ? error.message : '现场信息读取失败。'
    }
  } finally {
    if (detailRequest === controller) {
      detailRequest = undefined
      detailLoading.value = false
    }
  }
}

function syncQuery(): void {
  const queryReport = typeof route.query.report === 'string' ? route.query.report : ''
  const queryRegion = typeof route.query.region === 'string' ? route.query.region : ''
  if (queryReport === selectedId.value && queryRegion === regionFilter.value) return
  const next = { ...route.query }
  if (selectedId.value) next.report = selectedId.value
  else delete next.report
  if (regionFilter.value) next.region = regionFilter.value
  else delete next.region
  void router.replace({ path: route.path, query: next, hash: route.hash })
}

function selectReport(reportId: string): void {
  if (!reportId) return
  selectedId.value = reportId
  detailError.value = ''
  reviewError.value = ''
  reviewNotice.value = ''
  supplementError.value = ''
  supplementNotice.value = ''
  reviewComment.value = ''
  adjustLevel.value = null
  const item = items.value.find(row => row.report_id === reportId)
  detail.value = item ?? null
  if (!item) void loadDetail(reportId)
  syncQuery()
}

function closeDetail(): void {
  selectedId.value = ''
  detailError.value = ''
  detail.value = null
  syncQuery()
}

function clearFilters(): void {
  search.value = ''
  statusFilter.value = ''
  regionFilter.value = ''
}

function toggleStatus(status: FieldReportStatus | ''): void {
  if (status === '') statusFilter.value = ''
  else statusFilter.value = statusFilter.value === status ? '' : status
}

async function refreshAll(showLoading = false): Promise<void> {
  await loadBoard(!showLoading)
  if (selectedId.value) await loadDetail(selectedId.value)
}

async function refreshAfterChange(reportId?: string): Promise<void> {
  const tasks: Array<Promise<void>> = [loadBoard(true)]
  if (reportId) tasks.push(loadDetail(reportId))
  await Promise.all(tasks)
}

function openReport(): void {
  const code = regionFilter.value.trim().toUpperCase()
  const county = counties.value.find(item => item.code === code)
  reportRegion.value = code && (!county || !county.code_conflict) ? code : ''
  reportOpen.value = true
}

function onSubmitted(): void {
  void refreshAll()
}

// ---------- 值班席位（签批前确认，值班员及以上） ----------

const seat = ref<OperatorProfile | null>(null)
const seatInput = ref(operatorSeat.value)
const seatError = ref('')
const seatChecking = ref(false)
let seatCheck = 0

const seatReady = computed(() => {
  const profile = seat.value
  return !!profile && profile.active === true && profile.operator_id === operatorSeat.value &&
    !!profile.role && profile.role in SEAT_ROLES
})
const seatName = computed(() => seat.value?.display_name || operatorSeat.value)
const defaultReporter = computed(() => accessProfile.value?.operator_id || operatorSeat.value || account.value || '')

async function verifySeat(value: string): Promise<void> {
  const check = ++seatCheck
  seatError.value = ''
  seatChecking.value = true
  try {
    const profile = await lookupOperatorSeat(value)
    if (check !== seatCheck) return
    if (profile.operator_id && profile.active && profile.role && profile.role in SEAT_ROLES) {
      seat.value = profile
    } else {
      seat.value = null
      seatError.value = profile.operator_id ? '该席位不存在或已停用，请更换席位。' : '未找到该席位编号，请核对后重试。'
    }
  } catch (error) {
    if (check !== seatCheck) return
    seat.value = null
    seatError.value = error instanceof Error ? error.message : '暂时无法验证值班席位。'
  } finally {
    if (check === seatCheck) seatChecking.value = false
  }
}

async function confirmSeat(): Promise<void> {
  const value = seatInput.value.trim()
  if (!value) {
    seatError.value = '请输入席位编号（例如 duty01）。'
    return
  }
  if (seatChecking.value) return
  const check = ++seatCheck
  seatChecking.value = true
  seatError.value = ''
  try {
    const profile = await lookupOperatorSeat(value)
    if (check !== seatCheck) return
    if (!profile.operator_id || !profile.active) {
      seat.value = null
      seatError.value = profile.operator_id ? `席位不存在或已停用：${value}` : `未找到席位：${value}`
      return
    }
    if (!profile.role || !(profile.role in SEAT_ROLES)) {
      seat.value = null
      seatError.value = '该席位没有值班签批权限（需要值班员及以上）。'
      return
    }
    setOperatorSeat(profile.operator_id)
    seat.value = profile
    seatInput.value = profile.operator_id
  } catch (error) {
    if (check !== seatCheck) return
    seat.value = null
    seatError.value = error instanceof Error ? error.message : '暂时无法验证值班席位，请检查后端连接后重试。'
  } finally {
    if (check === seatCheck) seatChecking.value = false
  }
}

function changeSeat(): void {
  seat.value = null
  seatError.value = ''
  seatInput.value = ''
  clearOperatorSeat()
}

watch([operatorSeat, accessRevision], () => {
  const value = operatorSeat.value
  seatInput.value = value
  if (value && seat.value?.operator_id === value && seat.value?.active) return
  if (value) void verifySeat(value)
  else {
    seatCheck += 1
    seat.value = null
    seatChecking.value = false
    seatError.value = ''
  }
}, { immediate: true })

// ---------- 人工核实（签批走工作流决策接口） ----------

const reviewComment = ref('')
const adjustLevel = ref<number | null>(null)
const reviewError = ref('')
const reviewNotice = ref('')
const reviewing = ref<ReviewChoice | ''>('')

watch([selectedId, () => current.value?.review.state ?? ''], () => {
  reviewComment.value = ''
  adjustLevel.value = null
  reviewError.value = ''
})

function describeDecisionError(error: unknown): string {
  if (error instanceof WorkflowError) {
    if (error.status === 401) return '核签需要先确认值班席位（值班员及以上）。'
    if (error.status === 403) return error.message || '当前席位无权签批，需要值班员及以上角色。'
    return error.message || '核签提交失败，请稍后重试。'
  }
  return error instanceof Error && error.message ? error.message : '核签提交失败，请稍后重试。'
}

async function decide(choice: ReviewChoice): Promise<void> {
  const report = current.value
  const review = report?.review
  if (!report || !review || reviewing.value) return
  reviewError.value = ''
  reviewNotice.value = ''
  if (!review.can_decide || !review.instance_id || !review.node_id) {
    reviewError.value = review.reason || '当前无法签批这条核验。'
    return
  }
  if (!seatReady.value) {
    reviewError.value = '请先确认值班席位（值班员及以上）后再签批。'
    return
  }
  if (choice === 'adjust' && (adjustLevel.value === null || adjustLevel.value < 1 || adjustLevel.value > 5)) {
    reviewError.value = '选择「更正」时请先选定更正后的风险等级。'
    return
  }
  const payload: DecisionInput = {
    choice,
    by: seatName.value.slice(0, 64),
    comment: reviewComment.value.trim().slice(0, 512),
    ...(choice === 'adjust' ? { level: adjustLevel.value as number } : {}),
  }
  reviewing.value = choice
  const reportId = report.report_id
  try {
    await workflowApi.submitDecision(review.instance_id, review.node_id, payload)
    if (selectedId.value === reportId) {
      reviewNotice.value = `核签已提交：${REVIEW_CHOICE_LABELS[choice]}。`
      reviewComment.value = ''
      adjustLevel.value = null
    }
    await refreshAfterChange(reportId)
  } catch (error) {
    if (selectedId.value === reportId) reviewError.value = describeDecisionError(error)
    if (error instanceof WorkflowError && error.status === 400) await refreshAfterChange(reportId)
  } finally {
    reviewing.value = ''
  }
}

// ---------- 补充信息 ----------

const supplementAuthor = ref(operatorSeat.value)
const supplementNote = ref('')
const supplementError = ref('')
const supplementNotice = ref('')
const supplementSubmitting = ref(false)

watch(defaultReporter, (value) => {
  if (!supplementAuthor.value.trim()) supplementAuthor.value = value
}, { immediate: true })

watch(selectedId, () => {
  supplementError.value = ''
  supplementNotice.value = ''
  supplementNote.value = ''
  if (!supplementAuthor.value.trim()) supplementAuthor.value = defaultReporter.value
})

async function submitSupplement(): Promise<void> {
  const report = current.value
  if (!report || supplementSubmitting.value) return
  supplementError.value = ''
  supplementNotice.value = ''
  if (offline.value) {
    supplementError.value = '当前处于离线状态，恢复联网后再提交补充。'
    return
  }
  const author = supplementAuthor.value.trim()
  const note = supplementNote.value.trim()
  if (author.length < SUPPLEMENT_LIMITS.author.min || author.length > SUPPLEMENT_LIMITS.author.max) {
    supplementError.value = `补充人需为 ${SUPPLEMENT_LIMITS.author.min} 至 ${SUPPLEMENT_LIMITS.author.max} 个字符。`
    return
  }
  if (note.length < SUPPLEMENT_LIMITS.note.min || note.length > SUPPLEMENT_LIMITS.note.max) {
    supplementError.value = `补充内容需为 ${SUPPLEMENT_LIMITS.note.min} 至 ${SUPPLEMENT_LIMITS.note.max} 个字符。`
    return
  }
  supplementSubmitting.value = true
  const reportId = report.report_id
  try {
    const updated = await fieldReportsApi.addSupplement(reportId, { author, note })
    if (selectedId.value === reportId) {
      detail.value = updated
      supplementNote.value = ''
      supplementNotice.value = '补充信息已追加。'
    }
    if (board.value) {
      board.value = {
        ...board.value,
        items: board.value.items.map(row => (row.report_id === reportId ? updated : row)),
      }
    }
  } catch (error) {
    if (selectedId.value !== reportId) return
    if (error instanceof FieldReportApiError) {
      if (error.notFound) {
        supplementError.value = '这条现场信息已不存在，可能已被清理。'
        void loadBoard(true)
      } else if (error.limitReached) supplementError.value = '该上报的补充已达到上限（200 条）。'
      else if (error.unavailable) supplementError.value = '现场信息台账暂不可用，补充未提交，请稍后重试。'
      else supplementError.value = error.message
    } else {
      supplementError.value = '补充信息提交失败，请检查网络后重试。'
    }
  } finally {
    supplementSubmitting.value = false
  }
}

// ---------- 区划目录、轮询与在线状态 ----------

async function loadDirectory(): Promise<void> {
  directoryRequest?.abort()
  const controller = new AbortController()
  directoryRequest = controller
  try {
    const result = await fetchRegions(controller.signal)
    if (!controller.signal.aborted) directory.value = result
  } catch {
    // 区划目录只用于县区名与选择；读不到就按区划代码显示，不拦页面。
  }
}

function handleOffline(): void {
  offline.value = true
}

function handleOnline(): void {
  offline.value = false
  void refreshAll()
}

function handleVisibility(): void {
  if (document.visibilityState === 'visible' && !offline.value && !boardRequest) void refreshAll()
}

watch(regionFilter, () => {
  syncQuery()
  if (!offline.value) void loadBoard(true)
})

watch(() => route.query.report, (value) => {
  const next = typeof value === 'string' ? value.trim() : ''
  if (next === selectedId.value) return
  // 从本页上报回执点「查看现场信息」是同路由换 query：不收起弹窗，详情会被盖在下面。
  if (next && reportOpen.value) reportOpen.value = false
  selectedId.value = next
  detailError.value = ''
  if (!next) {
    detail.value = null
    return
  }
  const item = items.value.find(row => row.report_id === next)
  detail.value = item ?? null
  if (!item && !offline.value) void loadDetail(next)
})

// 窄屏是单栏切换：列表滚到一半点进详情、或从详情深处返回时，把新的那一栏对齐到顶部。
watch(selectedId, async (id) => {
  if (!narrow.value) return
  await nextTick()
  if (id) detailPanel.value?.scrollIntoView?.({ block: 'start' })
  else listPanel.value?.scrollIntoView?.({ block: 'start' })
})

onMounted(() => {
  void loadDirectory()
  if (offline.value) refreshError.value = '当前处于离线状态，恢复联网后自动刷新。'
  else void loadBoard()
  window.addEventListener('online', handleOnline)
  window.addEventListener('offline', handleOffline)
  document.addEventListener('visibilitychange', handleVisibility)
  poll = setInterval(() => {
    if (document.visibilityState === 'hidden' || offline.value || boardRequest || detailRequest || reviewing.value || supplementSubmitting.value) return
    if (reportOpen.value) return
    void refreshAll()
  }, REFRESH_MS)
})

onBeforeUnmount(() => {
  boardRequest?.abort()
  detailRequest?.abort()
  directoryRequest?.abort()
  if (poll !== undefined) clearInterval(poll)
  window.removeEventListener('online', handleOnline)
  window.removeEventListener('offline', handleOffline)
  document.removeEventListener('visibilitychange', handleVisibility)
})
</script>

<template>
  <div class="field-page" data-testid="field-view">
    <PageHero class="field-heading" title="现场信息" :caption="caption" :status="headingStatus" hide-ridge>
      <template #actions>
        <button type="button" class="field-action primary" data-testid="field-report-open" @click="openReport">
          <FormOutlined aria-hidden="true" /> 人工上报
        </button>
        <button type="button" class="field-action" :disabled="loading || offline" :aria-busy="loading" data-testid="field-refresh" @click="refreshAll(true)">
          <ReloadOutlined aria-hidden="true" /> {{ loading ? '刷新中' : '刷新' }}
        </button>
      </template>
    </PageHero>

    <p v-if="offline" class="field-banner" role="status" data-testid="field-offline">
      当前处于离线状态，现场信息暂停更新；恢复联网后会自动刷新。
    </p>
    <p v-else-if="refreshError && board" class="field-banner" role="status" data-testid="field-stale">
      {{ refreshError }} 当前显示的是上次读取结果。
      <button type="button" class="text-btn" data-testid="field-stale-retry" @click="refreshAll()">重试</button>
    </p>
    <p v-if="board && !board.persistent" class="field-banner subtle" role="status" data-testid="field-persistent-note">
      当前为内存台账：现场信息与补充仅保存在本次后端进程，重启后清空。
    </p>

    <section class="field-summary" aria-label="核实状态汇总">
      <div class="field-tiles" role="group" aria-label="按核实状态筛选">
        <button
          v-for="tile in summaryTiles"
          :key="tile.key || 'all'"
          type="button"
          class="field-tile"
          :class="['tone-' + (tile.key || 'all'), { active: statusFilter === tile.key }]"
          :aria-pressed="statusFilter === tile.key"
          :data-testid="`status-tile-${tile.key || 'all'}`"
          @click="toggleStatus(tile.key)"
        >
          <span class="tile-label">{{ tile.label }}</span>
          <strong>{{ tile.count ?? '—' }}</strong>
          <small>{{ tile.key ? '条' : '按当前区划最近 ' + (board?.window ?? 500) + ' 条' }}</small>
        </button>
      </div>
      <p class="field-fresh" data-testid="field-freshness">{{ freshnessText }}</p>
    </section>

    <section class="field-workspace" :class="{ 'is-detail': narrow && selectedId }">
      <aside v-if="!narrow || !selectedId" ref="listPanel" class="field-list-pane" aria-label="现场信息清单">
        <div class="field-filters">
          <label class="search-box">
            <SearchOutlined aria-hidden="true" />
            <input v-model="search" type="search" placeholder="搜索上报人、描述、区划或编号" aria-label="搜索现场信息" data-testid="field-search" />
          </label>
          <select v-model="regionFilter" class="region-select" aria-label="按区划筛选" data-testid="field-region-filter">
            <option value="">全部区划</option>
            <option v-for="option in regionOptions" :key="option.code" :value="option.code">{{ option.name }}（{{ option.code }}）</option>
          </select>
        </div>
        <p v-if="hasActiveFilter" class="filter-summary" data-testid="field-filter-summary">
          筛选后 {{ filteredItems.length }} 条
          <button type="button" class="text-btn" data-testid="field-clear-filters" @click="clearFilters">清除筛选</button>
        </p>

        <div v-if="refreshError && !board" class="field-error" role="alert" data-testid="field-load-error">
          <p>{{ refreshError }}</p>
          <button type="button" class="field-action" :disabled="offline" @click="loadBoard()">重试</button>
        </div>
        <div v-else-if="loading && !board" class="field-empty" role="status" data-testid="field-loading">正在读取现场信息…</div>
        <ul v-else-if="filteredItems.length" class="field-list" data-testid="field-list">
          <li v-for="item in filteredItems" :key="item.report_id">
            <button
              type="button"
              class="field-row"
              :class="{ active: item.report_id === selectedId }"
              :aria-current="item.report_id === selectedId ? 'true' : undefined"
              data-testid="field-row"
              :data-report-id="item.report_id"
              @click="selectReport(item.report_id)"
            >
              <span class="row-top">
                <span class="status-pill" :class="'is-' + item.status" data-testid="row-status">{{ item.status_label }}</span>
                <time :datetime="item.created_at">{{ formatOperatingTime(item.created_at) }}</time>
              </span>
              <strong class="row-title">{{ item.reporter }} · {{ regionLabel(item) }}</strong>
              <span class="row-note">{{ item.note }}</span>
              <span class="row-meta">
                <span>{{ hazardLabel(item.hazard_type) }}</span>
                <span v-if="item.risk_level" :style="levelStyle(item.risk_level)">初判 {{ levelLabel(item.risk_level) }}</span>
                <span v-else>初判未定级</span>
                <span v-if="item.warning_id" class="meta-warning">已生成预警</span>
                <span v-if="item.supplements.length">补充 {{ item.supplements.length }} 条</span>
              </span>
            </button>
          </li>
        </ul>
        <div v-else class="field-empty" data-testid="field-empty">
          <template v-if="hasActiveFilter">
            没有符合筛选条件的现场信息。
            <button type="button" class="text-btn" @click="clearFilters">清除筛选</button>
          </template>
          <template v-else-if="board">
            还没有现场上报。一线人员提交的险情会出现在这里，可点右上角「人工上报」提交第一条。
          </template>
          <template v-else>正在读取现场信息…</template>
        </div>
      </aside>

      <article v-if="current" ref="detailPanel" class="field-detail" data-testid="field-detail" aria-labelledby="field-detail-title">
        <header class="detail-head">
          <button v-if="narrow" type="button" class="field-back" data-testid="field-back" @click="closeDetail">
            <ArrowLeftOutlined aria-hidden="true" /> 返回列表
          </button>
          <div class="detail-title">
            <span class="status-pill" :class="'is-' + current.status" data-testid="detail-status">{{ current.status_label }}</span>
            <h2 id="field-detail-title">{{ current.reporter }} 上报的现场信息</h2>
          </div>
          <dl class="detail-meta">
            <div><dt>上报时刻</dt><dd>{{ formatOperatingTime(current.created_at) }}（UTC+8）</dd></div>
            <div><dt>区划</dt><dd>{{ regionLabel(current) }} <code v-if="current.region_name">{{ current.region_code }}</code></dd></div>
            <div><dt>灾种提示</dt><dd>{{ hazardHintLabel(current.hazard_hint) }}</dd></div>
            <div>
              <dt>位置</dt>
              <dd data-testid="detail-location">
                <template v-if="current.has_location">
                  <EnvironmentOutlined aria-hidden="true" /> {{ current.longitude }}°E · {{ current.latitude }}°N
                </template>
                <template v-else>未定位</template>
              </dd>
            </div>
            <div><dt>编号</dt><dd><code data-testid="detail-report-id">{{ current.report_id }}</code></dd></div>
          </dl>
        </header>

        <section class="detail-block" aria-labelledby="detail-note-title">
          <h3 id="detail-note-title">现场描述</h3>
          <p class="detail-note" data-testid="detail-note">{{ current.note }}</p>
        </section>

        <section class="detail-block" aria-labelledby="detail-disposition-title">
          <h3 id="detail-disposition-title">初判与去向</h3>
          <div class="verdict-grid" data-testid="detail-disposition">
            <div class="verdict-card">
              <small>文本初判</small>
              <strong>{{ hazardLabel(current.hazard_type) }}</strong>
              <span class="verdict-level" :style="levelStyle(current.risk_level)">{{ levelLabel(current.risk_level) }}</span>
              <span>置信度 {{ pct(current.confidence) }}</span>
              <em>{{ legSourceLabel(current.decided_by) }}</em>
            </div>
            <div class="verdict-card">
              <small>处置链研判</small>
              <template v-if="current.chain_risk_level !== null || current.chain_hazard_type">
                <strong>{{ hazardLabel(current.chain_hazard_type ?? current.hazard_type) }}</strong>
                <span class="verdict-level" :style="levelStyle(current.chain_risk_level)">{{ levelLabel(current.chain_risk_level) }}</span>
              </template>
              <template v-else>
                <strong>未产出研判等级</strong>
                <span>链路未给出定级结论</span>
              </template>
              <em>链路 {{ current.trace_id || '—' }}</em>
            </div>
            <div class="verdict-card">
              <small>处置去向</small>
              <RouterLink
                v-if="current.warning_id"
                :to="{ path: '/warnings', query: { warning: current.warning_id }, hash: '#handling' }"
                class="warning-link"
                data-testid="detail-warning-link"
              >已生成预警 {{ current.warning_id }} →</RouterLink>
              <strong v-else>{{ current.needs_review ? '未生成预警 · 待人工核实' : '未生成预警' }}</strong>
              <span>{{ current.task_count }} 个任务单元</span>
              <em v-if="current.chain_ok">处置链已走完</em>
              <em v-else class="caution" data-testid="detail-chain-warning">处置链未完整走完，请到告警与任务查看降级原因</em>
            </div>
          </div>
          <p
            v-if="current.chain_hazard_type && (current.chain_hazard_type !== current.hazard_type || (current.chain_risk_level !== null && current.risk_level !== null && current.chain_risk_level !== current.risk_level))"
            class="detail-mismatch"
            data-testid="detail-mismatch"
          >初判与处置链研判不一致，请分别核对两项依据后再核实。</p>
        </section>

        <section class="detail-block review-block" aria-labelledby="detail-review-title">
          <h3 id="detail-review-title">人工核实</h3>
          <p v-if="current.review.state === 'not_required'" class="review-ok" data-testid="review-not-required">
            初判置信度足够，无需人工核签，上报已按初判进入处置。
          </p>
          <template v-else-if="current.review.state === 'missing' || current.review.state === 'unavailable'">
            <p class="review-warn" data-testid="review-problem">
              {{ current.review.reason || '核签工单不可用，请稍后重试。' }}
              <code v-if="current.review.instance_id">{{ current.review.instance_id }}</code>
            </p>
            <ul v-if="current.review.why.length" class="review-why" data-testid="review-why">
              <li v-for="line in current.review.why" :key="line">{{ line }}</li>
            </ul>
          </template>
          <template v-else-if="current.review.state === 'pending'">
            <div class="review-context">
              <p v-if="current.review.prompt" class="review-prompt" data-testid="review-prompt">{{ current.review.prompt }}</p>
              <ul v-if="current.review.why.length" class="review-why" data-testid="review-why">
                <li v-for="line in current.review.why" :key="line">{{ line }}</li>
              </ul>
              <p class="review-ticket">
                核签单 <code>{{ current.review.instance_id }}</code>
                <span v-if="current.review.pending_node"> · 待签节点 {{ current.review.pending_node }}</span>
              </p>
            </div>
            <p v-if="!current.review.can_decide" class="review-warn" data-testid="review-blocked">
              {{ current.review.reason || '当前无法签批这条核验，请稍后重试。' }}
            </p>
            <template v-else>
              <div class="seat-box" data-testid="review-seat">
                <template v-if="!seatReady">
                  <p class="seat-hint">
                    <UserOutlined aria-hidden="true" /> 签批需先确认值班席位（值班员及以上）。
                  </p>
                  <form class="seat-form" @submit.prevent="confirmSeat">
                    <input
                      v-model="seatInput"
                      :disabled="seatChecking"
                      maxlength="64"
                      placeholder="席位编号，例如 duty01"
                      aria-label="席位编号"
                      data-testid="seat-input"
                    />
                    <button type="submit" class="field-action" :disabled="seatChecking" data-testid="seat-confirm">
                      {{ seatChecking ? '核验中…' : '确认席位' }}
                    </button>
                  </form>
                  <p v-if="seatError" class="review-warn" role="alert" data-testid="seat-error">{{ seatError }}</p>
                </template>
                <p v-else class="seat-current" data-testid="seat-current">
                  当前席位：{{ seatName }}（{{ roleLabel(seat?.role) }}）
                  <button type="button" class="text-btn" data-testid="seat-change" @click="changeSeat">更换</button>
                </p>
              </div>
              <div class="decision-form" data-testid="review-actions">
                <label :for="`review-comment-${current.report_id}`">
                  核实说明 <span>选填；更正或驳回时请写明依据</span>
                </label>
                <textarea
                  :id="`review-comment-${current.report_id}`"
                  v-model="reviewComment"
                  :disabled="reviewing !== ''"
                  rows="2"
                  maxlength="512"
                  placeholder="例如：现场复核泥位 1.2 米，维持红色。"
                  data-testid="review-comment"
                />
                <div class="adjust-row">
                  <label :for="`review-level-${current.report_id}`">更正后的等级</label>
                  <select
                    :id="`review-level-${current.report_id}`"
                    v-model="adjustLevel"
                    :disabled="reviewing !== ''"
                    data-testid="review-level"
                  >
                    <option :value="null">选择「更正」时必填</option>
                    <option v-for="level in [1, 2, 3, 4, 5]" :key="level" :value="level">{{ levelLabel(level) }}</option>
                  </select>
                </div>
                <p v-if="reviewError" class="review-warn" role="alert" data-testid="review-error">{{ reviewError }}</p>
                <div class="decision-buttons">
                  <button
                    type="button"
                    class="decide approve"
                    :disabled="reviewing !== ''"
                    data-testid="review-approve"
                    @click="decide('approve')"
                  >{{ reviewing === 'approve' ? '提交中…' : '通过' }}</button>
                  <button
                    type="button"
                    class="decide adjust"
                    :disabled="reviewing !== ''"
                    data-testid="review-adjust"
                    @click="decide('adjust')"
                  >{{ reviewing === 'adjust' ? '提交中…' : '更正等级' }}</button>
                  <button
                    type="button"
                    class="decide reject"
                    :disabled="reviewing !== ''"
                    data-testid="review-reject"
                    @click="decide('reject')"
                  >{{ reviewing === 'reject' ? '提交中…' : '驳回' }}</button>
                </div>
              </div>
            </template>
          </template>
          <div v-else class="review-done" data-testid="review-done">
            <p>
              <strong class="decision-label" :class="'decision-' + current.review.state">{{ current.review.decision?.label || '已核签' }}</strong>
              <span>签字 {{ current.review.decision?.by || '未署名' }}</span>
              <span v-if="current.review.decision?.operator_id">（席位 {{ current.review.decision.operator_id }}）</span>
            </p>
            <p v-if="current.review.decision?.level != null">
              更正后的等级：<b :style="levelStyle(current.review.decision?.level)">{{ levelLabel(current.review.decision?.level) }}</b>
            </p>
            <p v-if="current.review.decision?.comment" class="decision-comment">说明：{{ current.review.decision.comment }}</p>
            <p class="review-ticket">核签单 <code>{{ current.review.instance_id }}</code></p>
          </div>
          <p v-if="reviewNotice" class="review-ok" role="status" data-testid="review-notice">{{ reviewNotice }}</p>
        </section>

        <section class="detail-block supplements-block" aria-labelledby="detail-supplements-title">
          <h3 id="detail-supplements-title">补充信息 <small>{{ current.supplements.length }} 条</small></h3>
          <ol v-if="current.supplements.length" class="supplement-list" data-testid="supplement-list">
            <li v-for="item in current.supplements" :key="item.supplement_id" data-testid="supplement-item">
              <header>
                <strong>{{ item.author }}</strong>
                <time :datetime="item.created_at">{{ formatOperatingTime(item.created_at) }}</time>
              </header>
              <p>{{ item.note }}</p>
            </li>
          </ol>
          <p v-else class="supplement-empty" data-testid="supplement-empty">
            还没有补充信息。后续到的现场情况可以追加在这里，不会覆盖原上报。
          </p>
          <form class="supplement-form" data-testid="supplement-form" @submit.prevent="submitSupplement">
            <div class="supplement-fields">
              <label>
                <span>补充人</span>
                <input
                  v-model="supplementAuthor"
                  :disabled="supplementSubmitting"
                  :maxlength="SUPPLEMENT_LIMITS.author.max"
                  placeholder="姓名或值班名义"
                  data-testid="supplement-author"
                />
              </label>
              <label class="note-field">
                <span>补充内容 <small>{{ supplementNote.length }} / {{ SUPPLEMENT_LIMITS.note.max }}</small></span>
                <textarea
                  v-model="supplementNote"
                  :disabled="supplementSubmitting"
                  :maxlength="SUPPLEMENT_LIMITS.note.max"
                  rows="2"
                  placeholder="例如：已到现场复核，新增一处坡面渗水。"
                  data-testid="supplement-note"
                />
              </label>
            </div>
            <p v-if="supplementError" class="review-warn" role="alert" data-testid="supplement-error">{{ supplementError }}</p>
            <p v-if="supplementNotice" class="review-ok" role="status" data-testid="supplement-notice">{{ supplementNotice }}</p>
            <div class="supplement-actions">
              <span>补充只追加，不改写原上报与初判。</span>
              <button type="submit" class="decide approve" :disabled="supplementSubmitting || offline" data-testid="supplement-submit">
                <SendOutlined aria-hidden="true" /> {{ supplementSubmitting ? '提交中…' : '追加补充' }}
              </button>
            </div>
          </form>
        </section>

        <footer class="detail-links">
          <RouterLink
            v-if="current.region_name && !current.code_conflict"
            :to="{ path: '/dashboard', query: { region: current.region_code } }"
            data-testid="detail-region-link"
          >查看区域研判 →</RouterLink>
          <RouterLink
            v-if="current.region_name && !current.code_conflict"
            :to="{ path: '/assistant', query: { region: current.region_code } }"
            data-testid="detail-assistant-link"
          >查区域历史与问答 →</RouterLink>
        </footer>
      </article>

      <div v-else-if="selectedId" ref="detailPanel" class="field-detail field-detail--empty" data-testid="field-detail-error">
        <button v-if="narrow" type="button" class="field-back" data-testid="field-back" @click="closeDetail">
          <ArrowLeftOutlined aria-hidden="true" /> 返回列表
        </button>
        <p v-if="detailLoading || (loading && !board)" role="status">正在读取现场信息…</p>
        <template v-else>
          <p role="alert">{{ detailError || '未找到这条现场信息。' }}</p>
          <div class="detail-error-actions">
            <button type="button" class="field-action" @click="loadDetail(selectedId)">重试</button>
            <button type="button" class="field-action" data-testid="detail-clear" @click="closeDetail">关闭</button>
          </div>
        </template>
      </div>
      <div v-else-if="!narrow" class="field-detail field-detail--empty" data-testid="field-detail-empty">
        <p>从左侧选择一条现场信息，查看它的处置去向、核实结论与补充记录。</p>
      </div>
    </section>

    <AModal v-model:open="reportOpen" title="人工上报" :footer="null" width="720px" destroy-on-close>
      <ReportForm
        v-if="reportOpen"
        :initial-region-code="reportRegion"
        :initial-reporter="defaultReporter"
        :region-directory="counties"
        @submitted="onSubmitted"
      />
    </AModal>
  </div>
</template>

<style scoped>
.field-page {
  --field-radius: 15px;
  --field-accent: var(--aeg-color-overview-accent);
  --field-face: var(--aeg-color-overview-panel);
  --field-tile: var(--aeg-color-overview-tile);
  --field-border: var(--aeg-color-border-surface);
  --field-muted: var(--aeg-color-text-secondary);
  --field-subtle: var(--aeg-color-sunken);
  --field-glow: var(--aeg-color-command-glow);
  --field-glass: var(--aeg-color-glass-border);
  --field-sheen:
    radial-gradient(ellipse 70% 130px at 16% -30px, color-mix(in srgb, var(--field-accent) 10%, transparent), transparent),
    linear-gradient(135deg, var(--aeg-color-overview-tile), var(--field-face) 62%, var(--aeg-color-command-raised));
  --field-shadow: inset 0 1px 0 var(--field-glass), inset 0 0 16px var(--aeg-color-brand-soft), 0 4px 18px var(--field-glow);
  display: grid;
  gap: 12px;
  width: min(100%, 1800px);
  margin-inline: auto;
  min-width: 0;
  color: var(--aeg-color-text);
}
html[data-theme='dark'] .field-page {
  --field-face: color-mix(in srgb, var(--aeg-color-overview-tile) 57%, var(--aeg-color-overview-panel));
  --field-subtle: color-mix(in srgb, var(--aeg-color-command-deep) 52%, var(--field-face));
  --field-muted: color-mix(in srgb, var(--aeg-color-text-secondary) 72%, var(--aeg-color-text));
  --field-accent: color-mix(in srgb, var(--aeg-color-overview-accent) 76%, var(--aeg-color-text));
  --field-sheen:
    radial-gradient(ellipse 64% 140px at 18% -44px, color-mix(in srgb, var(--aeg-color-overview-accent) 22%, transparent), transparent),
    linear-gradient(132deg, var(--aeg-color-command-raised), var(--field-face) 46%, var(--aeg-color-command-panel));
  --field-shadow: inset 0 1px var(--field-glass), inset 0 0 18px var(--aeg-color-brand-soft),
    0 0 17px color-mix(in srgb, var(--aeg-color-brand) 18%, transparent), 0 6px 18px var(--aeg-color-command-deep);
}
.field-heading { margin-bottom: 0; padding: 0 2px; }
.field-heading :deep(.page-head__title) { text-shadow: 0 0 18px var(--aeg-color-command-glow); }
.field-heading :deep(.page-head__actions) { flex: none; margin-inline-start: auto; }
.field-heading :deep(.page-head__status) { color: var(--field-muted); font-variant-numeric: tabular-nums; }

.field-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 40px;
  padding: 5px 14px;
  border: 1px solid var(--field-border);
  border-radius: 10px;
  background: var(--field-face);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--aeg-motion-fast) ease, border-color var(--aeg-motion-fast) ease, color var(--aeg-motion-fast) ease;
}
.field-action:hover:not(:disabled) { background: var(--field-tile); border-color: var(--field-accent); color: var(--aeg-color-brand-hover); }
.field-action:disabled { opacity: .55; cursor: not-allowed; }
.field-action.primary {
  border-color: transparent;
  background: linear-gradient(105deg, var(--aeg-color-overview-accent), var(--aeg-color-brand-hover));
  color: var(--aeg-color-text-inverse);
  font-weight: 600;
  box-shadow: inset 0 1px 0 var(--field-glass), 0 0 16px color-mix(in srgb, var(--aeg-color-overview-accent) 30%, transparent);
}
.field-action.primary:hover:not(:disabled) { color: var(--aeg-color-text-inverse); filter: brightness(1.06); }
.field-page :is(button, a, input, select, textarea):focus-visible {
  outline: 2px solid var(--aeg-color-overview-accent);
  outline-offset: 1px;
}
.text-btn {
  min-height: 32px;
  padding: 2px 6px;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--aeg-color-brand-hover);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.text-btn:hover { text-decoration: underline; }

.field-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  border: 1px solid var(--aeg-tag-orange-line);
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
  font-size: 13px;
  line-height: 1.5;
}
.field-banner.subtle { border-color: var(--field-border); background: var(--field-subtle); color: var(--field-muted); }
.field-banner .text-btn { color: inherit; text-decoration: underline; }

.field-summary {
  display: grid;
  gap: 8px;
  padding: 12px;
  border-radius: var(--field-radius);
  border: 1px solid var(--field-border);
  background: var(--field-sheen);
  box-shadow: var(--field-shadow);
}
.field-tiles {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}
.field-tile {
  display: grid;
  gap: 2px;
  align-content: start;
  min-height: 74px;
  padding: 9px 12px;
  border: 1px solid var(--field-border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--field-tile) 78%, transparent);
  color: var(--aeg-color-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--aeg-motion-fast) ease, background-color var(--aeg-motion-fast) ease, box-shadow var(--aeg-motion-fast) ease;
}
.field-tile:hover { border-color: color-mix(in srgb, var(--field-accent) 55%, var(--field-border)); }
.field-tile.active,
.field-tile[aria-pressed='true'] {
  border-color: var(--field-accent);
  background: color-mix(in srgb, var(--field-accent) 12%, var(--field-face));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--field-accent) 45%, transparent), 0 0 14px color-mix(in srgb, var(--field-accent) 22%, transparent);
}
.tile-label { font-size: 12px; color: var(--field-muted); font-weight: 600; letter-spacing: .02em; }
.field-tile strong { font-size: 24px; line-height: 1.1; font-variant-numeric: tabular-nums; font-family: var(--aeg-font-display); }
.field-tile small { font-size: 11px; color: var(--field-muted); }
.field-tile.tone-needs_review strong { color: var(--aeg-tag-orange-text); }
.field-tile.tone-review_unavailable strong { color: var(--aeg-tag-red-text); }
.field-tile.tone-reviewed strong { color: var(--aeg-tag-green-text); }
.field-tile.tone-filed strong { color: var(--aeg-tag-blue-text); }
.field-fresh { margin: 0; font-size: 12px; color: var(--field-muted); font-variant-numeric: tabular-nums; }

.field-workspace {
  display: grid;
  grid-template-columns: minmax(300px, 390px) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  min-width: 0;
}
.field-list-pane,
.field-detail {
  min-width: 0;
  border-radius: var(--field-radius);
  border: 1px solid var(--field-border);
  background: var(--field-sheen);
  box-shadow: var(--field-shadow);
}
.field-list-pane { display: grid; gap: 10px; padding: 12px; align-content: start; }
.field-filters { display: grid; grid-template-columns: minmax(0, 1fr) minmax(120px, 0.62fr); gap: 8px; }
.search-box {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 40px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--field-tile);
  color: var(--field-muted);
}
.search-box input {
  flex: 1;
  min-width: 0;
  min-height: 38px;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
}
.region-select {
  min-height: 40px;
  min-width: 0;
  padding: 0 8px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
}
.filter-summary { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 12px; color: var(--field-muted); }

.field-list { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.field-row {
  display: grid;
  gap: 5px;
  width: 100%;
  padding: 11px 12px;
  border: 1px solid var(--field-border);
  border-radius: 12px;
  background: color-mix(in srgb, var(--field-tile) 72%, transparent);
  color: var(--aeg-color-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--aeg-motion-fast) ease, background-color var(--aeg-motion-fast) ease, box-shadow var(--aeg-motion-fast) ease;
}
.field-row:hover { border-color: color-mix(in srgb, var(--field-accent) 50%, var(--field-border)); background: var(--field-tile); }
.field-row.active {
  border-color: var(--field-accent);
  background: color-mix(in srgb, var(--field-accent) 11%, var(--field-face));
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--field-accent) 42%, transparent), 0 0 14px color-mix(in srgb, var(--field-accent) 20%, transparent);
}
.row-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.row-top time { font-size: 11px; color: var(--field-muted); font-variant-numeric: tabular-nums; }
.row-title { font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
.row-note {
  font-size: 13px;
  color: var(--field-muted);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.row-meta { display: flex; flex-wrap: wrap; gap: 4px 8px; font-size: 12px; color: var(--field-muted); }
.row-meta .meta-warning { color: var(--aeg-tag-orange-text); font-weight: 600; }

.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 24px;
  padding: 2px 10px;
  border-radius: 999px;
  border: 1px solid var(--field-border);
  background: var(--field-subtle);
  color: var(--field-muted);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}
.status-pill::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
}
.status-pill.is-filed { background: var(--aeg-tag-blue-bg); border-color: var(--aeg-tag-blue-line); color: var(--aeg-tag-blue-text); }
.status-pill.is-needs_review { background: var(--aeg-tag-orange-bg); border-color: var(--aeg-tag-orange-line); color: var(--aeg-tag-orange-text); }
.status-pill.is-reviewed { background: var(--aeg-tag-green-bg); border-color: var(--aeg-tag-green-line); color: var(--aeg-tag-green-text); }
.status-pill.is-review_unavailable { background: var(--aeg-tag-red-bg); border-color: var(--aeg-tag-red-line); color: var(--aeg-tag-red-text); }

.field-empty,
.field-error {
  display: grid;
  gap: 10px;
  justify-items: start;
  padding: 18px 14px;
  border-radius: 12px;
  border: 1px dashed var(--field-border);
  color: var(--field-muted);
  font-size: 13px;
  line-height: 1.6;
}
.field-error { border-style: solid; border-color: var(--aeg-tag-red-line); background: var(--aeg-tag-red-bg); color: var(--aeg-tag-red-text); justify-items: start; }
.field-error p { margin: 0; }

.field-detail { display: grid; gap: 0; padding: 16px 18px; }
.field-detail--empty { min-height: 220px; place-content: center; justify-items: center; gap: 10px; color: var(--field-muted); text-align: center; font-size: 13px; }
.field-detail--empty p { margin: 0; }
.detail-error-actions { display: flex; gap: 8px; }
.detail-head { display: grid; gap: 10px; padding-bottom: 12px; border-bottom: 1px solid var(--field-border); }
.field-back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  justify-self: start;
  min-height: 40px;
  padding: 4px 10px;
  border: 1px solid var(--field-border);
  border-radius: 10px;
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.detail-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
.detail-title h2 { margin: 0; font-family: var(--aeg-font-display); font-size: 19px; line-height: 1.3; font-weight: 700; overflow-wrap: anywhere; }
.detail-meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px 14px; margin: 0; }
.detail-meta div { display: grid; gap: 1px; min-width: 0; }
.detail-meta dt { font-size: 11px; color: var(--field-muted); font-weight: 600; letter-spacing: .02em; }
.detail-meta dd { margin: 0; font-size: 13px; overflow-wrap: anywhere; }
.detail-meta code,
.review-ticket code { font-family: var(--aeg-font-mono); font-size: 12px; }

.detail-block { display: grid; gap: 10px; padding: 14px 0; border-bottom: 1px solid var(--field-border); }
.detail-block h3 {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: .03em;
  color: var(--field-muted);
}
.detail-block h3 small { font-weight: 500; font-size: 12px; }
.detail-note { margin: 0; font-size: 15px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }

.verdict-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px; }
.verdict-card {
  display: grid;
  gap: 4px;
  align-content: start;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--field-border);
  background: color-mix(in srgb, var(--field-tile) 76%, transparent);
  font-size: 13px;
  min-width: 0;
}
.verdict-card small { font-size: 11px; color: var(--field-muted); font-weight: 600; }
.verdict-card strong { font-size: 15px; overflow-wrap: anywhere; }
.verdict-card em { font-style: normal; font-size: 12px; color: var(--field-muted); overflow-wrap: anywhere; }
.verdict-level { font-weight: 700; }
.warning-link { color: var(--aeg-color-brand-hover); font-weight: 600; text-decoration: none; overflow-wrap: anywhere; }
.warning-link:hover { text-decoration: underline; }
.caution { color: var(--aeg-tag-orange-text); }
.detail-mismatch {
  margin: 0;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
  font-size: 13px;
}

.review-ok { margin: 0; padding: 9px 12px; border-radius: 10px; background: var(--aeg-tag-green-bg); color: var(--aeg-tag-green-text); font-size: 13px; }
.review-warn { margin: 0; padding: 9px 12px; border-radius: 10px; background: var(--aeg-tag-red-bg); color: var(--aeg-tag-red-text); font-size: 13px; overflow-wrap: anywhere; }
.review-context { display: grid; gap: 8px; }
.review-prompt { margin: 0; font-size: 14px; line-height: 1.6; }
.review-why { margin: 0; padding: 8px 12px 8px 26px; border-radius: 10px; background: var(--field-subtle); color: var(--field-muted); font-size: 13px; line-height: 1.65; }
.review-ticket { margin: 0; font-size: 12px; color: var(--field-muted); overflow-wrap: anywhere; }

.seat-box { display: grid; gap: 8px; padding: 10px 12px; border-radius: 12px; border: 1px solid var(--field-border); background: color-mix(in srgb, var(--field-tile) 72%, transparent); }
.seat-hint, .seat-current { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 0; font-size: 13px; }
.seat-form { display: flex; flex-wrap: wrap; gap: 8px; }
.seat-form input {
  flex: 1 1 180px;
  min-width: 0;
  min-height: 40px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 14px;
}
.decision-form { display: grid; gap: 8px; }
.decision-form label { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; font-size: 13px; font-weight: 600; }
.decision-form label span { font-weight: 400; font-size: 12px; color: var(--field-muted); }
.decision-form textarea,
.supplement-form textarea,
.supplement-form input {
  width: 100%;
  min-height: 40px;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 14px;
  line-height: 1.5;
  resize: vertical;
}
.adjust-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.adjust-row select {
  min-height: 40px;
  padding: 0 10px;
  border-radius: 10px;
  border: 1px solid var(--aeg-color-border-strong);
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
}
.decision-buttons { display: flex; flex-wrap: wrap; gap: 8px; }
.decide {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 42px;
  padding: 6px 16px;
  border-radius: 10px;
  border: 1px solid var(--field-border);
  background: var(--field-tile);
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: filter var(--aeg-motion-fast) ease, border-color var(--aeg-motion-fast) ease, background-color var(--aeg-motion-fast) ease;
}
.decide:hover:not(:disabled) { filter: brightness(1.05); }
.decide:disabled { opacity: .55; cursor: not-allowed; }
.decide.approve { background: var(--aeg-tag-green-bg); border-color: var(--aeg-tag-green-line); color: var(--aeg-tag-green-text); }
.decide.adjust { background: var(--aeg-tag-orange-bg); border-color: var(--aeg-tag-orange-line); color: var(--aeg-tag-orange-text); }
.decide.reject { background: var(--aeg-tag-red-bg); border-color: var(--aeg-tag-red-line); color: var(--aeg-tag-red-text); }
.review-done { display: grid; gap: 6px; padding: 12px; border-radius: 12px; border: 1px solid var(--field-border); background: color-mix(in srgb, var(--field-tile) 76%, transparent); font-size: 13px; }
.review-done p { margin: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.decision-label { display: inline-flex; align-items: center; min-height: 26px; padding: 2px 10px; border-radius: 999px; font-size: 13px; }
.decision-label.decision-approved { background: var(--aeg-tag-green-bg); color: var(--aeg-tag-green-text); }
.decision-label.decision-adjusted { background: var(--aeg-tag-orange-bg); color: var(--aeg-tag-orange-text); }
.decision-label.decision-rejected { background: var(--aeg-tag-red-bg); color: var(--aeg-tag-red-text); }
.decision-comment { color: var(--field-muted); }

.supplement-list { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.supplement-list li { padding: 10px 12px; border-radius: 12px; border: 1px solid var(--field-border); background: color-mix(in srgb, var(--field-tile) 72%, transparent); }
.supplement-list header { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 10px; }
.supplement-list strong { font-size: 13px; }
.supplement-list time { font-size: 11px; color: var(--field-muted); font-variant-numeric: tabular-nums; }
.supplement-list p { margin: 4px 0 0; font-size: 14px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.supplement-empty { margin: 0; font-size: 13px; color: var(--field-muted); }
.supplement-form { display: grid; gap: 8px; padding-top: 4px; }
.supplement-fields { display: grid; grid-template-columns: minmax(140px, 0.5fr) minmax(0, 1.5fr); gap: 10px; align-items: start; }
.supplement-fields label { display: grid; gap: 5px; font-size: 13px; font-weight: 600; }
.supplement-fields label small { font-weight: 400; color: var(--field-muted); float: right; }
.supplement-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.supplement-actions > span { font-size: 12px; color: var(--field-muted); }
.detail-links { display: flex; flex-wrap: wrap; gap: 8px 18px; padding-top: 14px; font-size: 13px; }
.detail-links a { color: var(--aeg-color-brand-hover); font-weight: 600; text-decoration: none; min-height: 36px; display: inline-flex; align-items: center; }
.detail-links a:hover { text-decoration: underline; }

@media (min-width: 900px) {
  .field-list-pane {
    position: sticky;
    top: 74px;
    max-height: calc(100svh - 96px);
    overflow: auto;
  }
}
@media (max-width: 1100px) {
  .field-tiles { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 899px) {
  .field-workspace { grid-template-columns: minmax(0, 1fr); }
  /* 窄屏把五格汇总收成横向滑条：只剩一格高度，清单不用先滚过五张卡片才露头。 */
  .field-tiles {
    display: flex;
    gap: 8px;
    overflow-x: auto;
    padding-bottom: 2px;
    scroll-snap-type: x proximity;
    overscroll-behavior-x: contain;
  }
  .field-tile {
    flex: 1 0 128px;
    min-height: 56px;
    grid-template-columns: minmax(0, 1fr) auto;
    align-content: center;
    align-items: center;
    gap: 0 6px;
    scroll-snap-align: start;
  }
  .field-tile:first-child { flex-basis: 150px; }
  .field-tile strong { font-size: 21px; }
  .field-tile small { grid-column: 1 / -1; }
  .field-filters { grid-template-columns: minmax(0, 1fr); }
  .field-detail { padding: 14px 14px; }
  .field-action, .field-back { min-height: 44px; }
  .search-box, .region-select, .seat-form input, .adjust-row select { min-height: 44px; font-size: 16px; }
  .search-box input { min-height: 42px; font-size: 16px; }
  .decision-form textarea, .supplement-form textarea, .supplement-form input { min-height: 44px; font-size: 16px; }
  .decide { min-height: 44px; flex: 1 1 120px; }
  .supplement-fields { grid-template-columns: minmax(0, 1fr); }
  .detail-meta { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .text-btn { min-height: 44px; }
  .detail-links a { min-height: 44px; }
}
@media (max-width: 420px) {
  .detail-meta { grid-template-columns: minmax(0, 1fr); }
  .verdict-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>

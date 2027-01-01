<script lang="ts">
import type { OverviewInboxSelection, OverviewSnapshot } from '@/api/overview'

let lastOverviewNavigation: {
  identity: string; path: string; scrollTop: number; mapOpen: boolean; monitorOpen: boolean; focusedHref: string | null
  inboxOpen: OverviewInboxSelection | null
  objectsOpen: boolean
  globalSnapshot: OverviewSnapshot | null
  panel: 'region' | 'station' | 'warning'
} | undefined
</script>

<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
import {
  AimOutlined, FormOutlined, AreaChartOutlined, ArrowRightOutlined, ClockCircleOutlined, DownOutlined,
  EnvironmentOutlined, ExpandOutlined, ReloadOutlined, UnorderedListOutlined,
} from '@ant-design/icons-vue'
import { Modal as AModal } from 'ant-design-vue'
import { useIntersectionObserver, useMediaQuery } from '@vueuse/core'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import { account, accessProfile, accessRevision } from '@/api/access'
import { fetchRegionBrief, fetchRegions, overviewSelection, selectionQuery, type RegionBrief, type RegionDirectory, type OverviewScopeQuery, type OverviewSelection } from '@/api/overview'
import { HAZARD_LABELS, RISK_LABELS } from '@/api/types'
import { observationLabel, readingText, regionRisk } from '@/components/dashboard/dutyAssessment'
import RegionWatch from '@/components/dashboard/RegionWatch.vue'
import RegionBriefPanel from '@/components/dashboard/RegionBrief.vue'
import RegionEvidence from '@/components/dashboard/RegionEvidence.vue'
import { metricLabels } from '@/utils/telemetryLabels'
import AgentBoard from '@/components/dashboard/AgentBoard.vue'
import OverviewInbox from '@/components/dashboard/OverviewInbox.vue'
import OverviewObjectDetail from '@/components/dashboard/OverviewObjectDetail.vue'
import TerrainOverview from '@/components/dashboard/TerrainOverview.vue'
import type { RiskCell } from '@/components/dashboard/RiskWall.vue'
import PageHero from '@/components/PageHero.vue'
import { useOverview } from '@/composables/useOverview'
import { formatOperatingTime, operatingClock } from '@/utils/clock'

const ReportForm = defineAsyncComponent(() => import('@/components/reports/ReportForm.vue'))
const MonitorView = defineAsyncComponent(() => import('@/views/MonitorView.vue').then((module) => module.default))
const MapView = defineAsyncComponent(() => import('@/views/MapView.vue').then((module) => module.default))
const PANELS = [{ id: 'region', label: '风险' }, { id: 'station', label: '站点' }, { id: 'warning', label: '预警' }] as const

const route = useRoute()
const router = useRouter()
const identity = computed(() => accessRevision.value + '/' + account.value)
const rememberedNavigation = lastOverviewNavigation?.path === route.fullPath && lastOverviewNavigation.identity === identity.value ? lastOverviewNavigation : undefined
const selection = computed(() => overviewSelection(route.query))
const scope = computed<OverviewScopeQuery>(() => {
  const region = selection.value?.regionCode
  return {
    region_code: region && /^[0-9A-Z]{6,24}$/.test(region) ? region : undefined,
    station_id: selection.value?.kind === 'station' ? selection.value.stationId : undefined,
    ...(selection.value?.kind === 'warning' ? { warning_id: selection.value.warningId } : {}),
    metric: typeof route.query.metric === 'string' && route.query.metric.length <= 64 ? route.query.metric || undefined : undefined,
  }
})
const { snapshot, globalSnapshot, refreshing, requestFailed, online, refresh } = useOverview(scope, rememberedNavigation?.globalSnapshot)
const directory = ref<RegionDirectory>()
const directoryFailed = ref(false)
let catalogRequest: AbortController | undefined
async function loadDirectory() {
  catalogRequest?.abort()
  const request = new AbortController()
  catalogRequest = request
  directoryFailed.value = false
  try {
    const result = await fetchRegions(request.signal)
    if (!request.signal.aborted) directory.value = result
  } catch {
    if (!request.signal.aborted) directoryFailed.value = true
  }
}
const panel = ref<NonNullable<OverviewSelection>['kind']>(rememberedNavigation?.panel ?? 'region')
const desktop = useMediaQuery('(min-width: 900px)')
const dashboard = ref<HTMLElement | null>(null)
const brief = ref<RegionBrief>()
const briefFailed = ref(false)
const briefPending = ref(false)
let briefRequest: AbortController | undefined
// 窄屏选区后已滚动到详情顶部；简报异步增高时浏览器滚动锚定会把视口推到下方区块，到达后需重新对齐。
let alignDetailOnBrief = false
let stopAlignCancel: (() => void) | undefined
function cancelDetailAlign() {
  alignDetailOnBrief = false
  stopAlignCancel?.()
  stopAlignCancel = undefined
}
function armDetailAlign() {
  cancelDetailAlign()
  const main = dashboard.value?.closest('.main-content')
  if (!main) return
  alignDetailOnBrief = true
  const gestures = new AbortController()
  for (const event of ['wheel', 'touchstart', 'pointerdown', 'keydown']) {
    main.addEventListener(event, () => cancelDetailAlign(), { once: true, passive: true, signal: gestures.signal })
  }
  stopAlignCancel = () => gestures.abort()
}
async function loadBrief(regionCode: string) {
  briefRequest?.abort()
  const request = new AbortController()
  briefRequest = request
  briefPending.value = true
  briefFailed.value = false
  try {
    const result = await fetchRegionBrief(regionCode, request.signal)
    if (request.signal.aborted) return
    if (selection.value?.kind === 'region' && selection.value.regionCode === regionCode) {
      brief.value = result
      if (alignDetailOnBrief && !desktop.value) {
        cancelDetailAlign()
        await nextTick()
        if (selection.value?.kind === 'region' && selection.value.regionCode === regionCode) {
          dashboard.value?.querySelector<HTMLElement>('[data-testid="overview-selection"]')?.scrollIntoView?.({ block: 'start' })
        }
      }
    }
  } catch {
    if (!request.signal.aborted) briefFailed.value = true
  } finally {
    if (briefRequest === request) briefPending.value = false
  }
}
const selectedBrief = computed(() =>
  selection.value?.kind === 'region' && brief.value?.region_code === selection.value.regionCode ? brief.value : undefined)
watch(() => selection.value?.kind === 'region' ? selection.value.regionCode : '', (code) => {
  briefFailed.value = false
  if (!code) {
    briefRequest?.abort()
    briefPending.value = false
    cancelDetailAlign()
    return
  }
  if (brief.value?.region_code === code) {
    briefPending.value = false
    return
  }
  if (!desktop.value) armDetailAlign()
  void loadBrief(code)
}, { immediate: true })
const reportOpen = ref(false)
const reportCode = ref('')
function dismissOpeningReport(event: KeyboardEvent) {
  // During modal entry the trigger can still hold focus. Escape should only close the report.
  if (!reportOpen.value || event.isComposing) return
  event.stopPropagation()
  event.preventDefault()
  reportOpen.value = false
}
function openReport() {
  const current = selection.value
  const verified = current?.kind === 'region'
    || (current?.kind === 'station' && selectedStatus.value === 'selected' && selectedStation.value?.region_code === current.regionCode)
    || (current?.kind === 'warning' && selectedWarning.value?.source_scope === 'field'
      && selectedWarning.value.region_codes.includes(current.regionCode))
  reportCode.value = verified && county.value && !county.value.code_conflict ? county.value.code : ''
  reportOpen.value = true
}
const mapPanel = ref<HTMLElement | null>(null)
const mapViewport = ref<HTMLElement | null>(null)
const monitorPanel = ref<HTMLElement | null>(null)
const mapOpened = ref(rememberedNavigation?.mapOpen ?? false)
const mapVisible = ref(false)
const mapWarmed = ref(false)
const mapReady = ref(false)
const monitorOpened = ref(rememberedNavigation?.monitorOpen ?? false)
const inboxOpened = ref<OverviewInboxSelection | null>(rememberedNavigation?.inboxOpen ?? null)
const objectsOpen = ref(rememberedNavigation?.objectsOpen ?? false)
const incompatibleMap = ref(false)
const locationMissing = ref(false)
const manualRefresh = ref(0)
const mapMounted = computed(() => !incompatibleMap.value && (mapOpened.value || (desktop.value && mapWarmed.value)))
const mapLink = computed(() => ({ name: 'map', query: { view: 'tibet', basemap: 'amap', style: 'satellite', ...route.query } }))
const monitorRegion = ref('')
let viewportFrame: number | undefined
let savedScrollFrame: number | undefined
let stopScrollRestore: (() => void) | undefined
let stopFocusRestore: (() => void) | undefined
let mapTimeout: ReturnType<typeof setTimeout> | undefined

const { isSupported: observesMap } = useIntersectionObserver(mapViewport, ([entry]) => {
  mapVisible.value = !!entry?.isIntersecting && entry.intersectionRatio >= 0.12
}, { threshold: 0.12 })

watch([desktop, mapVisible], ([wide, visible]) => {
  if (viewportFrame !== undefined) window.cancelAnimationFrame(viewportFrame)
  if (!wide || !visible || mapWarmed.value) return
  viewportFrame = window.requestAnimationFrame(() => {
    viewportFrame = window.requestAnimationFrame(() => { mapWarmed.value = true })
  })
}, { flush: 'post' })
watch(mapMounted, (mounted) => { if (!mounted) mapReady.value = false })
watch(online, available => {
  if (available && incompatibleMap.value) incompatibleMap.value = false
})
watch([mapMounted, mapReady], ([mounted, ready]) => {
  if (mapTimeout !== undefined) clearTimeout(mapTimeout)
  mapTimeout = mounted && !ready ? setTimeout(() => { incompatibleMap.value = true }, 18_000) : undefined
})

async function openInteractiveMap(): Promise<void> {
  incompatibleMap.value = false
  mapOpened.value = true
  await nextTick()
  mapPanel.value?.focus({ preventScroll: true })
  mapPanel.value?.scrollIntoView?.({ block: 'nearest' })
}

const alerts = computed(() => (snapshot.value ?? globalSnapshot.value)?.alerts)
const assigned = computed(() => {
  const group = (snapshot.value ?? globalSnapshot.value)?.assignments
  return account.value && (!group?.data || group.data.operator_id === account.value) ? group : undefined
})
watch(identity, () => {
  inboxOpened.value = null
  reportOpen.value = false
  reportCode.value = ''
  lastOverviewNavigation = undefined
})
const workflows = computed(() => (snapshot.value ?? globalSnapshot.value)?.workflows)
const navigation = computed(() => globalSnapshot.value ?? snapshot.value)
const risk = computed(() => mapSnapshot.value?.risk)
const monitor = computed(() => mapSnapshot.value?.monitor)
const warnings = computed(() => mapSnapshot.value?.warnings)

function mergeRows<T>(base: T[], updates: T[], key: (record: T) => string): T[] {
  const records = new Map(base.map((record) => [key(record), record]))
  for (const record of updates) records.set(key(record), record)
  return [...records.values()]
}

const mapSnapshot = computed(() => {
  const base = navigation.value
  const detail = snapshot.value
  if (!base || !detail || base === detail) return base
  // A successful county read replaces rows for that county, including any that have disappeared.
  const code = detail.scope.region_code
  const updated = new Set(detail.map?.data?.features.map(point => [point.kind, point.id, point.region_code].join(':')))
  const remaining = base.map?.data?.features.filter(point => {
    if (updated.has([point.kind, point.id, point.region_code].join(':'))) return false
    if (!code || point.region_code !== code) return true
    if (point.kind === 'station') return !detail.monitor.data
    if (point.kind === 'warning') return !detail.warnings.data
    return !detail.risk.data
  }) ?? []
  const map = base.map?.data && detail.map?.data
    ? { ...detail.map, data: {
      ...detail.map.data,
      features: [...detail.map.data.features, ...remaining].slice(0, detail.map.data.feature_limit),
      truncated: detail.map.data.truncated || base.map.data.truncated ||
        detail.map.data.features.length + remaining.length > detail.map.data.feature_limit,
    } }
    : detail.map?.data ? detail.map : base.map
  return {
    ...base,
    map,
    monitor: base.monitor.data && detail.monitor.data ? { ...detail.monitor, data: {
      ...base.monitor.data,
      stations: mergeRows(base.monitor.data.stations.filter(row => !code || row.region_code !== code), detail.monitor.data.stations, (station) => station.station_id),
      readings: mergeRows(base.monitor.data.readings.filter(row => {
        if (detail.scope.station_id) return row.station_id !== detail.scope.station_id
        return !code || row.region_code !== code
      }), detail.monitor.data.readings, (reading) => reading.station_id),
    } } : detail.monitor.data ? detail.monitor : { ...base.monitor, status: detail.monitor.status },
    warnings: base.warnings.data && detail.warnings.data ? { ...detail.warnings, data: {
      ...detail.warnings.data,
      items: mergeRows(base.warnings.data.items.filter(row => !code || !row.region_codes.includes(code)),
        detail.warnings.data.items, (warning) => warning.warning_id),
      truncated: detail.warnings.data.truncated || base.warnings.data.truncated,
    } } : detail.warnings.data ? detail.warnings : { ...base.warnings, status: detail.warnings.status },
    risk: base.risk.data && detail.risk.data ? { ...detail.risk, data: {
      ...base.risk.data,
      items: mergeRows(base.risk.data.items.filter(row => row.region_code !== detail.scope.region_code),
        detail.risk.data.items, (area) => area.region_code),
    } } : detail.risk.data ? detail.risk : { ...base.risk, status: detail.risk.status },
  }
})
const regions = computed(() =>
  (risk.value?.data?.items ?? []).filter((row) => !row.is_mock && row.risk_level < 5)
    .slice().sort((left, right) => left.risk_level - right.risk_level || right.confidence - left.confidence),
)
const county = computed(() => directory.value?.counties.find(row => row.code === selection.value?.regionCode))
const names = computed(() => {
  const result = new Map((directory.value?.counties ?? []).map(row => [row.code, row.name]))
  for (const row of regions.value) result.set(row.region_code, row.region_name || result.get(row.region_code) || row.region_code)
  return result
})
const terrainRegions = computed<RiskCell[]>(() => regions.value.map((row) => ({
  region: row.region_code,
  hazard: HAZARD_LABELS[row.hazard_type],
  level: row.risk_level,
  confidence: row.confidence,
  isMock: row.is_mock,
  degraded: row.degraded,
  disclaimer: row.disclaimer ?? '',
})))
const stations = computed(() => monitor.value?.data?.stations ?? [])
const latest = computed(() => new Map((monitor.value?.data?.readings ?? []).map((row) => [row.station_id, row])))
const latestReadings = computed(() => {
  const stationNames = new Map(stations.value.map((station) => [station.station_id, station.name_zh]))
  return [...latest.value.values()]
    .sort((left, right) => Date.parse(right.observed_at) - Date.parse(left.observed_at))
    .slice(0, 4)
    .map((reading) => ({ reading, name: stationNames.get(reading.station_id) || reading.station_id }))
})
const warningRows = computed(() => (warnings.value?.data?.items ?? [])
  .filter(warning => warning.source_scope === 'field' && warning.released_at && !warning.revoked_at).flatMap((warning) =>
  (warning.region_codes.length ? warning.region_codes : ['']).map((regionCode) => ({ warning, regionCode })),
))
const selectionTitle = computed(() => {
  const current = selection.value
  if (current?.kind === 'station') return selectedStation.value?.name_zh || current.stationId
  if (current?.kind === 'warning') return selectedWarning.value?.title_zh || current.warningId
  return current ? names.value.get(current.regionCode) || current.regionCode : ''
})
const selectedReading = computed(() => {
  const current = selection.value
  if (current?.kind !== 'station') return undefined
  const rows = snapshot.value?.monitor.data?.readings ?? monitor.value?.data?.readings
  return rows?.find((reading) => reading.station_id === current.stationId)
})
const selectedStation = computed(() => {
  const current = selection.value
  return current?.kind === 'station'
    ? mapSnapshot.value?.monitor.data?.stations.find((station) => station.station_id === current.stationId) : undefined
})
const selectedStationUnlocated = computed(() => {
  const station = selectedStation.value
  if (!station) return false
  const { lon, lat, geom } = station
  return !geom && (typeof lon !== 'number' || typeof lat !== 'number' || (lon === 0 && lat === 0))
})
const selectedRisk = computed(() => {
  const current = selection.value
  if (current?.kind !== 'region') return
  return regionRisk(snapshot.value ?? globalSnapshot.value, current.regionCode)
})
const selectedWarning = computed(() => {
  const current = selection.value
  if (current?.kind !== 'warning') return
  const list = snapshot.value?.warnings.data ?? mapSnapshot.value?.warnings.data
  if (list?.selected_status === 'not_found' || list?.selected_status === 'outside_scope') return
  return list?.items.find(row => row.warning_id === current.warningId)
})
const selectedSection = computed(() => selection.value?.kind === 'station' ? snapshot.value?.monitor
  : selection.value?.kind === 'warning' ? snapshot.value?.warnings : snapshot.value?.risk)
const selectedStatus = computed(() => selection.value?.kind === 'station' ? snapshot.value?.monitor.data?.selected_station_status
  : selection.value?.kind === 'warning' ? snapshot.value?.warnings.data?.selected_status : undefined)
const unlocated = computed(() => {
  const current = selection.value
  if (current?.kind === 'station') return selectedStationUnlocated.value || !!selectedReading.value && !selectedStation.value
  if (current?.kind === 'warning') return !!selectedWarning.value && (!selectedWarning.value.region_codes.length ||
    selectedStatus.value === 'outside_scope' || locationMissing.value)
  return locationMissing.value
})
const riskUnavailable = computed(() => !online.value || requestFailed.value || risk.value?.status === 'unavailable')
const riskMessage = computed(() => {
  if (riskUnavailable.value) return risk.value?.data ? '研判更新暂停，显示上次读取结果。' : '现场研判暂不可用'
  if (!risk.value?.data) return '正在读取现场研判'
  if (regions.value.length) return '现场风险区划'
  return risk.value.data.field_regions_assessed ? '近期研判未标出风险' : '近期暂无现场研判'
})
const stationCount = computed(() => monitor.value?.data
  ? `${stations.value.length}${monitor.value.data.stations_truncated ? '+' : ''}` : '—')
const headingStatus = computed(() => {
  if (!online.value) return { tone: 'warn' as const, text: '网络已断开' }
  if (requestFailed.value) return { tone: 'warn' as const, text: snapshot.value ? '更新暂停' : '暂不可用' }
  if ([alerts.value, workflows.value, assigned.value, risk.value, monitor.value, warnings.value].some(item => item?.status === 'unavailable')) {
    return { tone: 'warn' as const, text: '部分更新暂停' }
  }
  return snapshot.value
    ? { tone: 'ok' as const, text: `${operatingClock(snapshot.value.generated_at)} 更新${desktop.value ? ' · 北京时间' : ''}` }
    : { tone: 'idle' as const, text: '读取态势中' }
})
const headingCaption = computed(() => {
  if (online.value && !requestFailed.value) return undefined
  const previous = snapshot.value ?? globalSnapshot.value
  if (!previous) return online.value ? '暂时无法读取值班数据，请重试。' : '网络恢复后将自动读取值班数据。'
  return `更新暂停，保留 ${operatingClock(previous.generated_at)}（北京时间）的数据。${online.value ? '' : '联网后将自动更新。'}`
})

function statusText(section: { status: string; as_of: string | null } | undefined): string {
  if (!section) return requestFailed.value || !online.value ? '暂不可用' : '等待数据'
  if (section.status === 'unavailable' || requestFailed.value || !online.value) {
    return section.as_of ? `更新暂停 · ${operatingClock(section.as_of)}` : '暂不可用'
  }
  return section.as_of ? formatOperatingTime(section.as_of).slice(0, 16) : '暂无记录'
}

let returnFocus: HTMLElement | null = null
function setSelection(next: OverviewSelection): void {
  if (next && !selection.value && document.activeElement instanceof HTMLElement) returnFocus = document.activeElement
  void router.push({ name: 'dashboard', hash: route.hash === '#monitor' && next ? '' : route.hash, query: { ...route.query, ...selectionQuery(next) } }).then(async failure => {
    if (failure && (!next || JSON.stringify(selection.value) !== JSON.stringify(next))) return
    await nextTick()
    if (!next) {
      const target = returnFocus?.isConnected && returnFocus !== document.body ? returnFocus :
        dashboard.value?.querySelector<HTMLElement>('.watch') ?? monitorPanel.value
      returnFocus = null
      target?.focus({ preventScroll: true })
      if (!desktop.value) target?.scrollIntoView?.({ block: 'nearest' })
      return
    }
    const detail = dashboard.value?.querySelector<HTMLElement>('[data-testid="overview-selection"]')
    detail?.focus({ preventScroll: true })
    if (!desktop.value) detail?.scrollIntoView?.({ block: 'start' })
    else if (detail && detail.getBoundingClientRect().top > window.innerHeight - 230) {
      mapPanel.value?.scrollIntoView?.({ block: 'start' })
    }
  })
}

function selectMapObject(next: NonNullable<OverviewSelection>): void {
  setSelection(next)
}

function selectMonitorRegion(regionCode: string): void {
  if (regionCode === monitorRegion.value) return
  void router.push({ name: 'dashboard', hash: '#monitor', query: { ...route.query, ...selectionQuery(regionCode ? { kind: 'region', regionCode } : null) } })
}

function refreshDashboard(): void {
  manualRefresh.value++
  if (directoryFailed.value) void loadDirectory()
  const currentRegion = selection.value?.kind === 'region' ? selection.value.regionCode : ''
  if (currentRegion) void loadBrief(currentRegion)
  if (online.value) incompatibleMap.value = false
  void refresh()
}

function rememberScroll(): void {
  const main = dashboard.value?.closest('.main-content')
  if (!main) return
  const focused = document.activeElement
  lastOverviewNavigation = {
    identity: identity.value,
    path: route.fullPath,
    scrollTop: main.scrollTop,
    mapOpen: mapOpened.value,
    monitorOpen: monitorOpened.value,
    inboxOpen: inboxOpened.value,
    objectsOpen: objectsOpen.value,
    globalSnapshot: globalSnapshot.value,
    panel: panel.value,
    focusedHref: focused && dashboard.value?.contains(focused) ? focused.getAttribute('href') : null,
  }
}

function restoreScroll(): void {
  const page = dashboard.value
  const main = page?.closest<HTMLElement>('.main-content')
  if (!page || !main || !rememberedNavigation) return
  const { scrollTop } = rememberedNavigation
  main.scrollTop = scrollTop
  if (main.scrollTop + 1 < scrollTop && typeof ResizeObserver !== 'undefined') {
    const gestures = new AbortController()
    const resize = new ResizeObserver(() => {
      main.scrollTop = scrollTop
      if (main.scrollTop + 1 >= scrollTop) stopScrollRestore?.()
    })
    stopScrollRestore = () => { resize.disconnect(); gestures.abort() }
    for (const event of ['pointerdown', 'wheel', 'keydown']) {
      main.addEventListener(event, stopScrollRestore, { once: true, signal: gestures.signal })
    }
    resize.observe(page)
  }
  if (rememberedNavigation.focusedHref) {
    const previousLink = () => Array.from(page.querySelectorAll<HTMLAnchorElement>('a[href]'))
      .find(link => link.getAttribute('href') === rememberedNavigation.focusedHref)
    const link = previousLink()
    if (link) link.focus({ preventScroll: true })
    else if (rememberedNavigation.inboxOpen) {
      // 预览是异步加载的，用户开始其它操作后不再抢回焦点。
      const observer = new MutationObserver(() => {
        const target = previousLink()
        if (!target) return
        target.focus({ preventScroll: true })
        stopFocusRestore?.()
      })
      const timeout = window.setTimeout(() => stopFocusRestore?.(), 12000)
      const gestures = new AbortController()
      stopFocusRestore = () => { observer.disconnect(); gestures.abort(); clearTimeout(timeout) }
      observer.observe(page, { childList: true, subtree: true })
      for (const event of ['pointerdown', 'keydown']) {
        document.addEventListener(event, stopFocusRestore, { once: true, signal: gestures.signal })
      }
    }
  }
}

onBeforeRouteLeave(rememberScroll)

watch(selection, (current) => {
  locationMissing.value = false
  if (current) {
    panel.value = current.kind
  }
  monitorRegion.value = current?.regionCode ?? ''
}, { immediate: true })

function focusMonitorToggle() {
  monitorPanel.value?.querySelector<HTMLButtonElement>('[aria-controls="overview-monitor-details"]')?.focus({ preventScroll: true })
}

async function monitorReady() {
  await nextTick()
  if (document.activeElement === monitorPanel.value) focusMonitorToggle()
}

async function toggleMonitor() {
  monitorOpened.value = !monitorOpened.value
  await nextTick()
  if (monitorOpened.value) monitorPanel.value?.focus({ preventScroll: true })
  else focusMonitorToggle()
}

async function followAnchor(hash: string): Promise<void> {
  if (hash !== '#monitor' && hash !== '#risk-map') return
  if (hash === '#risk-map') mapOpened.value = true
  else monitorOpened.value = true
  await nextTick()
  const target = hash === '#risk-map' ? mapPanel.value : monitorPanel.value
  target?.scrollIntoView?.({ block: 'start' })
  target?.focus({ preventScroll: true })
}

watch(() => route.hash, (hash) => { void followAnchor(hash) }, { flush: 'post' })
onMounted(() => {
  void loadDirectory()
  if (!observesMap.value) mapVisible.value = true
  if (rememberedNavigation) {
    if (route.hash === '#risk-map') mapOpened.value = true
    lastOverviewNavigation = undefined
    savedScrollFrame = window.requestAnimationFrame(restoreScroll)
  } else if (route.hash) void followAnchor(route.hash)
})
onBeforeUnmount(() => {
  catalogRequest?.abort()
  briefRequest?.abort()
  stopAlignCancel?.()
  if (mapTimeout !== undefined) clearTimeout(mapTimeout)
  if (viewportFrame !== undefined) window.cancelAnimationFrame(viewportFrame)
  if (savedScrollFrame !== undefined) window.cancelAnimationFrame(savedScrollFrame)
  stopScrollRestore?.()
  stopFocusRestore?.()
})
</script>

<template>
  <div ref="dashboard" class="overview" @keydown.esc.capture="dismissOpeningReport">
    <PageHero class="overview-heading" title="态势总览" :status="headingStatus" :caption="headingCaption" hide-ridge>
      <template #actions>
        <button type="button" class="overview-action report" data-testid="duty-report" aria-label="人工上报" @click="openReport">
          <FormOutlined aria-hidden="true" /><span>人工</span>上报
        </button>
        <button type="button" class="overview-action" :aria-busy="refreshing" data-testid="dashboard-refresh" @click="refreshDashboard">
          <ReloadOutlined aria-hidden="true" /> {{ requestFailed ? '重试' : '刷新' }}
        </button>
      </template>
    </PageHero>

    <OverviewInbox v-model="inboxOpened" :alerts="alerts" :workflows="workflows" :assignments="assigned" :drill-risks="navigation?.risk.data?.drill_items" @refresh="refreshDashboard"
      :online="online" :request-failed="requestFailed" :refresh-key="manualRefresh" />

    <div class="overview-summary">
      <section id="risk-map" ref="mapPanel" class="overview-card overview-map" aria-labelledby="risk-map-title" tabindex="-1">
        <header class="overview-card__head">
          <div class="overview-map__title">
            <h2 id="risk-map-title"><AimOutlined aria-hidden="true" /> 区域风险地图</h2>
            <p v-if="riskUnavailable" role="status" data-testid="dashboard-error">{{ riskMessage }}</p>
            <p v-else>{{ riskMessage }}<template v-if="regions.length"> {{ regions.length }} 个</template></p>
          </div>
          <button v-if="!desktop && !mapMounted" type="button" class="overview-action overview-map__open" @click="openInteractiveMap">
            <EnvironmentOutlined aria-hidden="true" /> {{ incompatibleMap ? '重试交互地图' : '打开交互地图' }}
          </button>
          <RouterLink v-else class="overview-action" :to="mapLink"><ExpandOutlined aria-hidden="true" /> 全屏查看</RouterLink>
        </header>
        <div ref="mapViewport" class="overview-map__viewport" :class="{ 'is-active': mapMounted, 'has-debug-tools': 'mapDebug' in route.query }">
          <Suspense v-if="mapMounted">
            <MapView embedded :snapshot="mapSnapshot" :selection="selection" :county="county"
              @select="setSelection" @unlocated="locationMissing = $event" @ready="mapReady = true" @unavailable="incompatibleMap = true" @refresh="refreshDashboard" />
          </Suspense>
          <div v-if="!mapReady" class="overview-map__preview">
            <TerrainOverview :cells="terrainRegions" :has-snapshot="!!risk?.data"
              :status-label="riskMessage" :selected-id="selection?.regionCode || null"
              @select="selectMapObject({ kind: 'region', regionCode: $event })">
              <template #action>
                <button v-if="desktop && !mapMounted" type="button" class="overview-action overview-map__open" @click="openInteractiveMap">
                  <EnvironmentOutlined aria-hidden="true" /> {{ incompatibleMap ? '重试交互地图' : '打开交互地图' }}
                </button>
                <span v-else-if="mapMounted" class="overview-map__loading" role="status">正在加载底图</span>
              </template>
            </TerrainOverview>
          </div>
        </div>
        <p v-if="incompatibleMap" class="overview-inline-status" role="status">{{ online ? '交互底图暂不可用，当前显示本地地形预览。' : '当前为本地地形预览，联网后将恢复交互地图。' }}</p>

        <details class="overview-objects" :open="objectsOpen" aria-labelledby="overview-objects-title" @toggle="objectsOpen = ($event.currentTarget as HTMLDetailsElement).open">
          <summary id="overview-objects-title">
            <UnorderedListOutlined aria-hidden="true" /><strong>地图名单</strong>
            <span>风险区划、站点与预警</span>
            <DownOutlined class="overview-objects__toggle" aria-hidden="true" />
          </summary>
          <div class="overview-objects__bar">
            <div v-glide class="overview-tabs" role="group" aria-label="地图对象类型">
              <button v-for="item in PANELS" :key="item.id" type="button" :aria-pressed="panel === item.id" @click="panel = item.id">
                {{ item.label }}
              </button>
            </div>
            <small v-if="panel === 'region' && risk?.as_of && risk.data?.field_regions_assessed !== 0" data-testid="dashboard-updated">
              研判 {{ statusText(risk) }}（北京时间）
            </small>
          </div>

          <ul v-if="panel === 'region' && regions.length" class="overview-list" aria-label="区域风险">
            <li v-for="row in regions" :key="row.region_code">
              <button type="button" :aria-pressed="selection?.kind === 'region' && selection.regionCode === row.region_code"
                @click="selectMapObject({ kind: 'region', regionCode: row.region_code })">
                <span><strong>{{ names.get(row.region_code) || row.region_code }}</strong><small>{{ HAZARD_LABELS[row.hazard_type] }}</small></span>
                <b :style="{ color: 'var(--aeg-risk-text-' + row.risk_level + ')' }">{{ RISK_LABELS[row.risk_level] }}</b>
              </button>
            </li>
          </ul>
          <ul v-else-if="panel === 'station' && stations.length" class="overview-list" aria-label="地图站点">
            <li v-for="station in stations" :key="station.station_id">
              <button type="button" :aria-pressed="selection?.kind === 'station' && selection.stationId === station.station_id"
                @click="selectMapObject({ kind: 'station', stationId: station.station_id, regionCode: station.region_code ?? '' })">
                <span><strong>{{ station.name_zh || station.station_id }}</strong><small>{{ station.region_code || '未分区' }}</small></span>
                <b>{{ latest.has(station.station_id) ? readingText(latest.get(station.station_id)) : '暂无读数' }}</b>
              </button>
            </li>
          </ul>
          <ul v-else-if="panel === 'warning' && warningRows.length" class="overview-list" aria-label="地图预警">
            <li v-for="{ warning, regionCode } in warningRows" :key="warning.warning_id + '@' + regionCode">
              <button type="button"
                :aria-pressed="selection?.kind === 'warning' && selection.warningId === warning.warning_id && selection.regionCode === regionCode"
                @click="selectMapObject({ kind: 'warning', warningId: warning.warning_id, regionCode })">
                <span><strong>{{ warning.title_zh }}</strong><small>{{ regionCode || '未定位' }} · 现场</small></span>
                <b :style="{ color: 'var(--aeg-risk-text-' + warning.risk_level + ')' }">{{ RISK_LABELS[warning.risk_level] }}</b>
              </button>
            </li>
          </ul>
          <p v-else class="overview-inline-status">
            {{ panel === 'region' ? riskMessage : panel === 'station'
              ? (monitor?.data ? '暂无可查看的站点' : statusText(monitor))
              : (warnings?.status === 'unavailable' ? statusText(warnings) : '暂无可上图的现场预警') }}
          </p>
          <p v-if="panel === 'region' && risk?.data?.unverified_regions" class="overview-inline-status">
            {{ risk.data.unverified_regions }} 个区划的历史研判来源待核实。
          </p>
          <p v-if="panel === 'station' && monitor?.data?.stations_truncated" class="overview-inline-status">仅显示前 20 个站点，可展开监测查看更多。</p>
          <p v-if="panel === 'warning' && warnings?.data?.truncated" class="overview-inline-status">当前只展示部分预警，<RouterLink to="/warnings">查看预警台账</RouterLink></p>
        </details>
      </section>

      <RegionWatch class="overview-card" :snapshot="mapSnapshot" :current="selection" :names="names" :directory="directory"
        :failed="directoryFailed" :paused="riskUnavailable || warnings?.status === 'unavailable'" @select="setSelection" @retry="loadDirectory" />

      <section v-show="!desktop || !selection || route.hash === '#monitor'" id="monitor" ref="monitorPanel"
        class="overview-card overview-monitor" aria-labelledby="overview-monitor-title" tabindex="-1">
        <header v-if="!monitorOpened" class="overview-card__head">
          <div>
            <h2 id="overview-monitor-title"><AreaChartOutlined aria-hidden="true" /> 现场监测</h2>
            <p v-if="latestReadings.length">{{ stationCount }} 个站点 · 最新观测 {{ statusText(monitor) }}</p>
            <p v-else-if="monitor?.data && monitor.status !== 'unavailable' && !requestFailed && online" class="overview-monitor__compact">暂无现场监测数据</p>
            <p v-else>{{ statusText(monitor) }}</p>
          </div>
          <button type="button" class="overview-action" aria-expanded="false" aria-controls="overview-monitor-details"
            @click="toggleMonitor">展开监测 <DownOutlined aria-hidden="true" /></button>
        </header>
        <div v-if="monitorOpened" id="overview-monitor-details">
          <Suspense @resolve="monitorReady">
            <MonitorView :region-code="monitorRegion" embedded :refresh-key="manualRefresh" @update:region-code="selectMonitorRegion">
              <template #monitor-actions>
                <button type="button" class="overview-action" aria-label="收起监测" aria-expanded="true"
                  aria-controls="overview-monitor-details" @click="toggleMonitor">收起 <DownOutlined aria-hidden="true" /></button>
              </template>
            </MonitorView>
            <template #fallback><p id="overview-monitor-title" class="overview-inline-status" role="status">正在加载现场监测明细</p></template>
          </Suspense>
        </div>
        <ul v-else-if="latestReadings.length" class="overview-list" aria-label="站点最新读数">
          <li v-for="{ reading, name } in latestReadings" :key="reading.station_id">
            <button type="button" :aria-pressed="selection?.kind === 'station' && selection.stationId === reading.station_id"
              @click="setSelection({ kind: 'station', stationId: reading.station_id, regionCode: reading.region_code })">
              <span><strong>{{ name }}</strong><small>{{ metricLabels[reading.metric] || reading.metric }} · {{ observationLabel(reading, snapshot?.generated_at) }}</small></span>
              <b>{{ readingText(reading) }}</b>
            </button>
          </li>
        </ul>
        <div v-else-if="monitor?.data" class="overview-empty">
          <svg viewBox="0 0 240 86" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <g opacity=".38">
              <path d="M5 65 32 54 46 55 71 38 91 52 102 48 118 60M142 58 173 34 185 43 192 41 215 56 234 60"/>
              <path d="m53 51 15-3 5 4 5-5 8 2m69-1 13-4 3 4 8-5 12 5M17 73h32m144 1h28M42 33h21m-5-6h14m107-6h17"/>
            </g>
            <path opacity=".7" d="m13 68 35-5 15 3 27-6 18 7 13-2 14 4 17-3 14-7 28 6 16-3 18 5M70 76h101"/>
            <circle cx="120" cy="24" r="3.4" fill="currentColor"/>
            <path stroke-width="2" d="m109 73 11-44 11 44m-18-14 14 1-11-12h8l-11 12 17 13h-20l17-13M111 15a13 13 0 0 0 0 18m18 0a13 13 0 0 0 0-18"/>
            <path opacity=".55" d="M105 9a21 21 0 0 0 0 30m30 0a21 21 0 0 0 0-30"/>
          </svg>
          <strong>{{ requestFailed || !online || monitor.status === 'unavailable' ? '上次更新时暂无现场监测数据' : '暂无现场监测数据' }}</strong>
          <span v-if="online && !requestFailed && monitor.status !== 'unavailable'">{{ stations.length ? '已登记 ' + stationCount + ' 个站点，暂未收到观测值' : '现场站点接入后，将显示最新读数' }}</span>
        </div>
      </section>

      <OverviewObjectDetail v-if="selection && (!desktop || route.hash !== '#monitor')" class="overview-selection"
        :selection="selection" :title="selectionTitle || selection.regionCode" :reading="selectedReading"
        :county="county" :risk="selectedRisk" :warning="selectedWarning" :status="selectedStatus" :unlocated="unlocated"
        :pending="refreshing" :unavailable="!online || requestFailed || selectedSection?.status === 'unavailable'"
        @clear="setSelection(null)">
        <template v-if="selection.kind === 'region'">
          <nav class="region-actions" aria-label="区域操作">
            <button type="button" class="overview-action" @click="openReport"><FormOutlined aria-hidden="true" /> 人工上报</button>
            <RouterLink v-if="/^\d{6}$/.test(selection.regionCode) && !county?.code_conflict" class="overview-action"
              :to="{ path: '/assistant', query: { region: selection.regionCode } }">查历史灾情 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
          </nav>
          <RegionBriefPanel :code="selection.regionCode" :brief="selectedBrief" :snapshot="snapshot" :pending="briefPending"
            :failed="briefFailed" :paused="!online || requestFailed" @retry="loadBrief(selection.regionCode)" />
          <RegionEvidence :code="selection.regionCode" :county="county" :snapshot="snapshot" :pending="refreshing"
            :paused="!online || requestFailed" :archive-available="directory?.archive_available" @select="setSelection" />
        </template>
        <button v-else-if="selection.regionCode && selectedStatus !== 'outside_scope' && selectedStatus !== 'not_found'"
          class="overview-action" type="button" @click="setSelection({ kind: 'region', regionCode: selection.regionCode })">
          查看区域研判 <ArrowRightOutlined aria-hidden="true" />
        </button>
      </OverviewObjectDetail>
      <AgentBoard class="overview-card overview-agents" :online="online" :expanded-by-default="false" :refresh-key="manualRefresh" />
      <nav class="overview-card overview-cases" aria-label="历史灾害案例">
        <h2><ClockCircleOutlined aria-hidden="true" /> 历史案例</h2>
        <RouterLink :to="{ name: 'map', query: { view: 'gyirong' } }">
          <svg viewBox="0 0 72 46" aria-hidden="true">
            <path d="m1 37 15-14 7 6 14-16 19 21 6-7 9 9M26 26l7-3 4 4 4-5 6 2M15 40l13-7 16 4 9 5"/>
            <path d="M8 16h16a5 5 0 0 0-4-8 6 6 0 0 0-11 1 3.6 3.6 0 0 0-1 7ZM12 19l-2 4m8-4-1 2M53 10h10m-4 6h10"/>
          </svg>
          <span>吉隆口岸<small>河谷地形与同期降水</small></span><ArrowRightOutlined aria-hidden="true" />
        </RouterLink>
        <RouterLink to="/map/cases/atami-izusan">
          <svg viewBox="0 0 72 46" aria-hidden="true">
            <path d="m4 27 30 13 34-14M4 33l30 13 34-14M4 21l16-8 8 2L42 3l13 6 13 11-34 14z"/>
            <path d="m14 25 11-6 8 1L44 9l9 3 9 10M22 29l11-6 5 1 9-10 5 3 4 7M29 31l8-4 5 1 6-9 4 6"/>
          </svg>
          <span>热海伊豆山<small>灾前灾后三维地形对比</small></span><ArrowRightOutlined aria-hidden="true" />
        </RouterLink>
      </nav>
    </div>
    <AModal v-model:open="reportOpen" title="人工上报" wrap-class-name="overview-report" :footer="null" width="720px" destroy-on-close>
      <ReportForm v-if="reportOpen" :initial-region-code="reportCode" :initial-reporter="accessProfile?.operator_id || account" :region-directory="directory?.counties ?? []" @submitted="refreshDashboard" />
    </AModal>
  </div>
</template>

<style scoped>
.overview {
  --overview-radius: 15px;
  --overview-accent: var(--aeg-color-brand-hover);
  --overview-muted: var(--aeg-color-text-secondary);
  --overview-face: var(--aeg-color-overview-panel);
  --overview-border: var(--aeg-color-border-surface);
  --overview-subtle: var(--aeg-color-sunken);
  --overview-hover: var(--aeg-color-overview-tile);
  --overview-gleam: color-mix(in srgb, var(--aeg-color-overview-accent) 28%, transparent);
  --overview-wash: color-mix(in srgb, var(--aeg-color-overview-accent) 9%, transparent);
  --overview-surface:
    radial-gradient(ellipse 75% 115px at 18% -24px, var(--overview-wash), transparent),
    linear-gradient(127deg, var(--aeg-color-overview-tile), var(--aeg-color-command-raised) 65%, var(--overview-face));
  --overview-shadow: inset 0 1px 0 var(--aeg-color-glass-border), inset 0 0 16px var(--aeg-color-brand-soft),
    0 4px 18px var(--aeg-color-command-glow);
  --overview-highlight: linear-gradient(105deg, var(--aeg-color-overview-accent), var(--aeg-color-brand-hover));
  display: grid;
  gap: 14px;
  width: min(100%, 1800px);
  margin-inline: auto;
  min-width: 0;
  color: var(--aeg-color-text);
}
html[data-theme='dark'] .overview {
  --overview-face: color-mix(in srgb, var(--aeg-color-overview-tile) 57%, var(--aeg-color-overview-panel));
  --overview-border: var(--aeg-color-border-surface);
  --overview-subtle: color-mix(in srgb, var(--aeg-color-command-deep) 52%, var(--overview-face));
  --overview-muted: color-mix(in srgb, var(--aeg-color-text-secondary) 72%, var(--aeg-color-text));
  --overview-accent: color-mix(in srgb, var(--aeg-color-overview-accent) 76%, var(--aeg-color-text));
  --overview-hover: color-mix(in srgb, var(--overview-face) 89%, var(--aeg-color-text));
  --overview-gleam: color-mix(in srgb, var(--aeg-color-terrain-accent) 54%, transparent);
  --overview-wash: color-mix(in srgb, var(--aeg-color-overview-accent) 23%, transparent);
  --overview-surface:
    radial-gradient(ellipse 64% 132px at 20% -45px, var(--overview-wash), transparent),
    linear-gradient(132deg, var(--aeg-color-command-raised), var(--overview-face) 46%, var(--aeg-color-command-panel));
  --overview-shadow: inset 0 1px var(--aeg-color-glass-border), inset 0 0 18px var(--aeg-color-brand-soft),
    0 0 17px color-mix(in srgb, var(--aeg-color-brand) 18%, transparent), 0 6px 18px var(--aeg-color-command-deep);
}
.overview-heading { margin-bottom: 0; padding: 0 2px; }
.overview-heading :deep(.page-head__row) { gap: 8px 16px; flex-wrap: nowrap; }
.overview-heading :deep(.page-head__title) { font-size: clamp(22px, 2vw, 28px); white-space: nowrap; text-shadow: 0 0 18px var(--aeg-color-command-glow); }
.overview-heading :deep(.page-head__actions) { flex: none; margin-inline-start: auto; }
.overview-heading :deep(.page-head__status) { flex: 0 1 auto; font-size: 13px; font-variant-numeric: tabular-nums; color: var(--overview-muted); }
.overview-heading .overview-action {
  border-color: var(--overview-gleam);
  background: var(--overview-surface);
  box-shadow: inset 0 1px var(--aeg-color-glass-border), 0 0 12px var(--aeg-color-command-glow);
}
.overview-heading .overview-action:hover { border-color: var(--overview-accent); }

.overview-summary {
  display: grid; align-items: start; gap: 12px 14px;
  grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr);
  grid-template-rows: auto auto auto 1fr;
  grid-template-areas: 'map watch' 'map summary' 'map agents' 'map cases';
}
.overview-card {
  background-color: var(--overview-face); background-image: var(--overview-surface);
  border: 1px solid var(--overview-border); border-top-color: var(--overview-gleam);
  box-shadow: var(--overview-shadow);
  border-radius: var(--overview-radius); min-width: 0;
}
.overview-map { grid-area: map; border-color: var(--overview-gleam); box-shadow: var(--overview-shadow), 0 0 18px var(--aeg-color-command-glow); }
.overview-monitor, .overview-selection { grid-area: summary; }
.overview-agents { grid-area: agents; }
.overview-map, .overview-monitor { scroll-margin-block-start: 8px; }
.overview-card__head {
  display: flex; align-items: center; justify-content: space-between; gap: 8px 14px;
  min-height: 64px; padding: 10px 14px;
}
.overview-card__head h2, .overview-cases h2 { display: flex; align-items: center; gap: 9px; margin: 0; font-size: 17px; font-weight: 650; }
.overview-card__head h2 .anticon, .overview-cases h2 .anticon { color: var(--overview-accent); font-size: 17px; }
.overview-card h2 .anticon, .overview-agents :deep(h2 .anticon), .overview-objects summary .anticon { filter: drop-shadow(0 0 5px var(--overview-gleam)); }
.overview-agents :deep(.agent-panel__summary i) { box-shadow: 0 0 9px var(--aeg-color-status-success); }
.overview-card__head p { margin: 3px 0 0; font-size: 13px; color: var(--overview-muted); overflow-wrap: anywhere; }
.overview-map__title { display: flex; flex-wrap: wrap; align-items: center; gap: 0 16px; }
.overview-map__title p { margin: 0; padding-left: 16px; border-left: 1px solid var(--overview-border); }
.overview-monitor__compact { display: none; }
.overview-empty {
  border-top: 1px solid var(--overview-border); text-align: center; padding: 18px 10px 25px;
  display: grid; justify-items: center; gap: 6px;
  background: radial-gradient(ellipse 47% 57% at 50% 35%, var(--overview-wash), transparent);
}
.overview-empty svg { color: var(--overview-accent); width: 215px; max-width: 90%; margin-bottom: 6px; filter: drop-shadow(0 0 5px var(--overview-gleam)); }
.overview-empty strong { font-size: 16px; font-weight: 600; }
.overview-empty span { font-size: 13px; color: var(--overview-muted); }
.overview-action {
  display: inline-flex; flex: none; align-items: center; justify-content: center; gap: 6px;
  min-height: 40px; padding: 5px 10px;
  border: 1px solid var(--overview-border); border-radius: 8px; background: var(--overview-face);
  color: var(--aeg-color-text); font: inherit; font-size: 13px; text-decoration: none; cursor: pointer; white-space: nowrap;
}
.overview-card__head .overview-action, .overview-monitor .overview-action { color: var(--overview-accent); border-color: transparent; background: transparent; padding-inline: 6px; }
.overview-action[aria-expanded=true] .anticon { transform: rotate(180deg); }
.overview-action:hover { border-color: var(--overview-border); color: var(--aeg-color-text); background: var(--overview-hover); }
.overview :is(a, button, summary):focus-visible { outline: 2px solid var(--aeg-color-overview-accent); outline-offset: 1px; }

.overview-map__viewport {
  position: relative; overflow: hidden;
  height: clamp(340px, calc(100svh - 425px), 640px);
  border-block: 1px solid var(--overview-border); background: var(--overview-subtle);
}
.overview-map__viewport :deep(.map-shell) { min-height: 0; }
.overview-map__preview { position: absolute; inset: 0; z-index: 1; background: var(--aeg-color-terrain-bg); }
.overview-map__preview :deep(.terrain-preview) { height: 100%; min-height: 0; }
.overview-map__loading, .overview-map__preview .overview-map__open {
  position: absolute; bottom: 12px; left: 50%; transform: translateX(-50%);
  border-color: var(--overview-accent); white-space: nowrap;
}
.overview-map .overview-map__open, .overview-map .overview-map__open:hover {
  color: var(--aeg-color-command-deep); background: var(--overview-highlight); font-weight: 650;
  box-shadow: inset 0 1px var(--aeg-color-glass-border), 0 0 19px var(--overview-gleam);
}
.overview-map__loading { border-radius: 6px; padding: 5px 8px; background: var(--aeg-color-terrain-bg); color: var(--aeg-color-terrain-ink); font-size: 12px; }

.overview-objects { padding: 0 16px; }
.overview-objects summary { display: flex; align-items: center; gap: 9px; cursor: pointer; padding: 8px 0; min-height: 48px; font-size: 14px; }
.overview-objects summary::-webkit-details-marker { display: none; }
.overview-objects summary span { color: var(--overview-muted); font-size: 13px; }
.overview-objects summary .anticon { color: var(--overview-accent); font-size: 16px; }
.overview-objects summary .overview-objects__toggle { margin-left: auto; font-size: 13px; }
.overview-objects[open] .overview-objects__toggle { transform: rotate(180deg); }
.overview-objects[open] { padding-bottom: 8px; }
.overview-objects__bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 4px 10px; padding-bottom: 4px; }
.overview-objects__bar small, .overview-inline-status { font-size: 12px; color: var(--aeg-color-text-secondary); }
.overview-inline-status { margin: 5px 12px 8px; }
.overview-tabs { display: flex; gap: 4px; }
.overview-tabs button { border: 0; border-radius: 8px; padding: 5px 12px; min-height: 40px; background: transparent; color: var(--aeg-color-text-secondary); cursor: pointer; font: inherit; font-size: 13px; }
.overview-tabs button:is(:hover, [aria-pressed='true']) { background: var(--overview-hover); color: var(--aeg-color-text); }
.overview-list { margin: 0; padding: 0 8px 7px; list-style: none; }
.overview-list li { border-top: 1px solid var(--overview-border); }
.overview-list button {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  width: 100%; min-height: 44px; padding: 6px 8px; color: var(--aeg-color-text);
  border: 0; background: transparent; font: inherit; text-align: start; cursor: pointer; line-height: 1.45;
}
.overview-list button:is(:hover, [aria-pressed='true']) { background: var(--overview-hover); }
.overview-list strong, .overview-list b { font-size: 13px; }
.overview-list small { display: block; color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-list button span { min-width: 0; overflow-wrap: anywhere; }
.overview-list button b { text-align: end; font-variant-numeric: tabular-nums; white-space: nowrap; }

.overview-cases { grid-area: cases; padding: 0 16px 5px; }
@media (min-width: 900px) {
  .overview-summary:has(#overview-monitor-details) .overview-map { position: sticky; top: 0; }

}
.overview-cases h2 { min-height: 55px; }
.overview-cases a {
  display: flex; align-items: center; gap: 14px; min-height: 80px;
  border-top: 1px solid var(--overview-border); text-decoration: none; color: var(--aeg-color-text); font-weight: 600; font-size: 15px;
}
.overview-cases a > svg {
  width: 72px; flex-shrink: 0; padding: 4px 0; border-radius: 8px; color: var(--overview-accent);
  stroke: currentColor; fill: none; stroke-width: 1.35; stroke-linejoin: round; stroke-linecap: round;
  background: linear-gradient(145deg, color-mix(in srgb, currentColor 22%, transparent), var(--aeg-color-brand-soft) 72%, transparent);
  box-shadow: inset 0 1px color-mix(in srgb, currentColor 45%, transparent), 0 3px 13px var(--aeg-color-brand-soft);
}
.overview-cases a > svg path { filter: drop-shadow(0 0 4px var(--overview-gleam)); }
.overview-cases a:last-child > svg { color: var(--aeg-color-brand-hover); }
.overview-cases a:hover { color: var(--overview-accent); }
.overview-cases small { display: block; margin-top: 3px; color: var(--overview-muted); font-size: 13px; font-weight: 400; }
.overview-cases a .anticon { margin-inline-start: auto; color: var(--overview-muted); }
@media (prefers-reduced-motion: no-preference) {
  .overview-objects__toggle, .overview-action .anticon { transition: transform var(--aeg-motion-fast); }
  .overview-selection { animation: detail-enter var(--aeg-motion-fast) ease-out; }
  @keyframes detail-enter { from { opacity: .65; transform: translateY(4px); } }
}
@media (max-width: 899px) {
  .overview { gap: 10px; --overview-radius: 12px; }
  .overview-summary { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto; grid-template-areas: 'summary' 'watch' 'detail' 'map' 'agents' 'cases'; gap: 10px; }
  .overview-map { position: static; }
  .overview-selection { grid-area: detail; }
  .overview-summary:not(:has(.overview-selection)) { grid-template-areas: 'summary' 'watch' 'map' 'agents' 'cases'; }
  .overview-map__title { display: block; }
  .overview-map__title p { border: 0; padding: 0; margin-top: 3px; }
  .overview-monitor__compact { display: block; }
  .overview-empty, .overview-cases a > svg, .overview-cases small, .overview-cases h2 .anticon { display: none; }
  .overview-cases { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; padding: 0 1px; justify-content: space-between; border: 0; background: none; box-shadow: none; }
  .overview-cases a, .overview-cases h2 { min-height: 44px; font-size: 13px; border: 0; gap: 4px; }
  .overview-cases a { color: var(--overview-accent); }
  .overview-card__head h2 { font-size: 16px; }
  .overview-card__head { min-height: 56px; padding: 9px 11px; }
  .overview-card__head p { font-size: 12px; }
  .overview-objects { padding-inline: 11px; }
  .overview-objects summary { min-height: 44px; }
  .overview-objects summary span { font-size: 12px; }
  .overview-map__viewport { height: clamp(186px, 26svh, 288px); }
  .overview-map__viewport.is-active { height: clamp(300px, 44svh, 425px); }
  .overview-map__viewport.is-active.has-debug-tools { height: clamp(535px, 75svh, 660px); }
}
@media (max-width: 470px) {
  .overview-heading :deep(.page-head__row) { gap: 3px 8px; }
  .overview-heading :deep(.page-head__status) { flex: 1; font-size: 12px; }
  .overview-heading :deep(.page-head__actions) { margin-inline-start: 0; }
  .overview-action { min-height: 44px; padding-inline: 7px; font-size: 13px; }
  .overview-map__open { padding-inline: 15px; }
}
@media (max-width: 470px) and (max-height: 700px) {
  .overview, .overview-summary { gap: 7px; }
  .overview-card__head { min-height: 52px; padding-block: 5px; }
  .overview-map__viewport:not(.is-active) { height: 155px; }

}
.region-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.region-actions .overview-action:first-child { color: var(--overview-accent); background: var(--overview-wash); border-color: var(--overview-gleam); }
.overview-heading .report { color: var(--overview-accent); gap: 0; padding-inline: 14px; }
.overview-heading .report .anticon { margin-right: 6px; }
.overview-selection { scroll-margin-block: 12px 98px; }
.overview-selection > .overview-action { margin-top: 10px; }
.overview-summary .watch:has(.picker input[aria-expanded=true]) { z-index: 3; }
@media (min-width: 900px) {
  .overview-card__head { min-height: 54px; padding-block: 7px; }
  .overview-empty { padding-block: 8px 14px; }
  .overview-empty svg { width: 145px; margin-bottom: 0; }
  .overview-cases h2 { min-height: 42px; }
  .overview-summary .overview-cases {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: auto 1fr;
    align-self: stretch; align-content: start; padding: 0 14px 6px;
  }
  .overview-cases h2 { grid-column: 1/-1; }
  .overview-cases a { font-size: 14px; }
  .overview-cases a .anticon, .overview-cases a small { display: none; }
  .overview-cases a + a { padding-left: 10px; }
  .overview-summary:has(.overview-selection) .overview-map { position: sticky; top: 4px; }
  .overview-summary:has(:is(.overview-selection, .overview-objects[open], #overview-monitor-details, .agent-board)) .overview-cases { align-self: start; }
  .overview-cases a { min-height: 58px; gap: 10px; }
  .overview-cases a > svg { max-width: 51px; }
  .overview-map__viewport { height: clamp(401px, calc(100svh - 450px), 640px); }
}
@media (min-width: 900px) and (max-width: 1120px) {
  .overview-cases a > svg { display: none; }
  .overview-cases a { color: var(--overview-accent); }
}
@media (max-width: 520px) {
  .overview-heading .report { padding-inline: 8px; }
  .overview-map__viewport:not(.is-active) { height: clamp(163px, calc(100svh - 632px), 220px); }
  .overview-map__preview :deep(.terrain-preview__image) { height: 100%; }
  .overview-map__open { padding-inline: 9px; }
  .overview-map__title p { font-size: 12px; }
  .overview-heading .report span:not(.anticon) { display: none; }
  .overview-heading :deep(.page-head__actions) { gap: 4px; }
}
@media (max-width: 370px) {
  .overview-heading :deep(.page-head__title) { font-size: 18px; }
  .overview-heading .overview-action .anticon { display: none; }
  .overview-map .overview-map__open { padding-inline: 6px; gap: 3px; }
  .overview-card__head { gap: 3px; padding-inline: 8px; }
  .overview-card__head h2 { font-size: 14px; gap: 5px; }
  .overview-summary { gap: 6px; }
  .overview-summary .overview-card__head { padding-block: 3px; }
  .overview .overview-heading :deep(.page-head__row) { min-height: 44px; }
}
@media (max-width: 370px) and (max-height: 700px) {
  :global(.overview-report .ant-modal) { top: 10px; padding-bottom: 12px; }
  :global(.overview-report .ant-modal-content) { padding: 14px 12px; }
  :global(.overview-report .report-form .report-grid), :global(.overview-report .report-form .extras) {
    grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px;
  }
  :global(.overview-report .report-form label) { font-size: 13px; }
  :global(.overview-report .report-form .report-actions) { gap: 6px; }
}
</style>

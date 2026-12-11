<script lang="ts">
import type { OverviewSnapshot } from '@/api/overview'

type InboxSection = 'alerts' | 'workflows'

let lastOverviewNavigation: {
  path: string; scrollTop: number; mapOpen: boolean; monitorOpen: boolean; focusedHref: string | null
  inboxOpen: InboxSection | null
  globalSnapshot: OverviewSnapshot | null
  panel: 'region' | 'station' | 'warning'
} | undefined
</script>

<script setup lang="ts">
import {
  AimOutlined, AreaChartOutlined, ArrowRightOutlined, BellOutlined, CloseOutlined, DownOutlined, EnvironmentOutlined, ExpandOutlined,
  FileDoneOutlined, PlayCircleOutlined, ReloadOutlined,
} from '@ant-design/icons-vue'
import { useIntersectionObserver, useMediaQuery } from '@vueuse/core'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'

import { overviewSelection, selectionQuery, type OverviewReading, type OverviewScopeQuery, type OverviewSelection } from '@/api/overview'
import { HAZARD_LABELS, RISK_LABELS } from '@/api/types'
import type { InstanceDetail } from '@/api/workflow/contract'
import AgentBoard from '@/components/dashboard/AgentBoard.vue'
import TerrainOverview from '@/components/dashboard/TerrainOverview.vue'
import type { RiskCell } from '@/components/dashboard/RiskWall.vue'
import PageHero from '@/components/PageHero.vue'
import { useAlerts } from '@/composables/useAlerts'
import { useOverview } from '@/composables/useOverview'
import { formatOperatingTime, operatingClock } from '@/utils/clock'

const MonitorView = defineAsyncComponent(() => import('@/views/MonitorView.vue').then((module) => module.default))
const MapView = defineAsyncComponent(() => import('@/views/MapView.vue').then((module) => module.default))
const PANELS = [{ id: 'region', label: '风险' }, { id: 'station', label: '站点' }, { id: 'warning', label: '预警' }] as const
const INBOX_PREVIEW_LIMIT = 5

const route = useRoute()
const router = useRouter()
const rememberedNavigation = lastOverviewNavigation?.path === route.fullPath ? lastOverviewNavigation : undefined
const selection = computed(() => overviewSelection(route.query))
const scope = computed<OverviewScopeQuery>(() => {
  const region = selection.value?.regionCode
  return {
    region_code: region && /^[0-9A-Z]{6,24}$/.test(region) ? region : undefined,
    station_id: selection.value?.kind === 'station' ? selection.value.stationId : undefined,
    metric: typeof route.query.metric === 'string' && route.query.metric.length <= 64 ? route.query.metric || undefined : undefined,
  }
})
const { snapshot, globalSnapshot, refreshing, requestFailed, online, refresh } = useOverview(scope, rememberedNavigation?.globalSnapshot)
const panel = ref<NonNullable<OverviewSelection>['kind']>(rememberedNavigation?.panel ?? 'region')
const desktop = useMediaQuery('(min-width: 900px)')
const dashboard = ref<HTMLElement | null>(null)
const mapPanel = ref<HTMLElement | null>(null)
const mapViewport = ref<HTMLElement | null>(null)
const monitorPanel = ref<HTMLElement | null>(null)
const mapOpened = ref(rememberedNavigation?.mapOpen ?? false)
const mapVisible = ref(false)
const mapWarmed = ref(false)
const mapReady = ref(false)
const monitorOpened = ref(rememberedNavigation?.monitorOpen ?? false)
const inboxOpened = ref<InboxSection | null>(rememberedNavigation?.inboxOpen ?? null)
const inboxRefresh = ref(0)
const manualRefresh = ref(0)
const mapMounted = computed(() => mapOpened.value || (desktop.value && mapWarmed.value))
const mapLink = computed(() => ({ name: 'map', query: { view: 'tibet', basemap: 'amap', style: 'satellite', ...route.query } }))
const monitorRegion = ref('')
let viewportFrame: number | undefined
let savedScrollFrame: number | undefined
let stopScrollRestore: (() => void) | undefined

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

const alerts = computed(() => (snapshot.value ?? globalSnapshot.value)?.alerts)
const workflows = computed(() => (snapshot.value ?? globalSnapshot.value)?.workflows)
const navigation = computed(() => globalSnapshot.value ?? snapshot.value)
const risk = computed(() => navigation.value?.risk)
const monitor = computed(() => navigation.value?.monitor)
const warnings = computed(() => navigation.value?.warnings)
const { urgentCards, syncing: alertLoading, syncError: alertError, refresh: refreshAlertRows } = useAlerts()
const waitingCount = computed(() => workflows.value?.data?.waiting_count)
const alertRows = computed(() => urgentCards.value.filter((alert) => alert.alert_id).slice(0, INBOX_PREVIEW_LIMIT))
const warningTitles = computed(() => new Map((warnings.value?.data?.items ?? []).map((warning) => [warning.warning_id, warning.title_zh])))
const waitingRows = shallowRef<InstanceDetail[]>([])
const waitingLoading = ref(false)
const waitingError = ref(false)
const inboxLoading = computed(() => inboxOpened.value === 'alerts' ? alertLoading.value : waitingLoading.value)
const inboxUnavailable = computed(() => !online.value || (inboxOpened.value === 'alerts' ? !!alertError.value : waitingError.value))
const inboxShown = computed(() => inboxOpened.value === 'alerts' ? alertRows.value.length : waitingRows.value.length)
const inboxTotal = computed(() => inboxOpened.value === 'alerts' ? alerts.value?.data?.urgent_count : waitingCount.value)

function mergeRows<T>(base: T[], updates: T[], key: (record: T) => string): T[] {
  const records = new Map(base.map((record) => [key(record), record]))
  for (const record of updates) records.set(key(record), record)
  return [...records.values()]
}

const mapSnapshot = computed(() => {
  const base = navigation.value
  const detail = snapshot.value
  if (!base || !detail || base === detail) return base
  const map = base.map?.data && detail.map?.data
    ? { ...detail.map, data: {
      ...detail.map.data,
      features: mergeRows(detail.map.data.features, base.map.data.features,
        (point) => `${point.kind}:${point.id}@${point.region_code ?? ''}`).slice(0, detail.map.data.feature_limit),
      truncated: detail.map.data.truncated || base.map.data.truncated,
    } }
    : detail.map?.data ? detail.map : base.map
  return {
    ...base,
    map,
    monitor: base.monitor.data && detail.monitor.data ? { ...base.monitor, data: {
      ...base.monitor.data,
      stations: mergeRows(base.monitor.data.stations, detail.monitor.data.stations, (station) => station.station_id),
      readings: mergeRows(base.monitor.data.readings, detail.monitor.data.readings, (reading) => reading.station_id),
    } } : detail.monitor.data ? detail.monitor : base.monitor,
    warnings: base.warnings.data && detail.warnings.data ? { ...base.warnings, data: {
      items: mergeRows(base.warnings.data.items, detail.warnings.data.items, (warning) => warning.warning_id),
    } } : detail.warnings.data ? detail.warnings : base.warnings,
    risk: base.risk.data && detail.risk.data ? { ...base.risk, data: {
      items: mergeRows(base.risk.data.items, detail.risk.data.items, (area) => area.region_code),
    } } : detail.risk.data ? detail.risk : base.risk,
  }
})
const regions = computed(() =>
  (risk.value?.data?.items ?? []).filter((row) => row.risk_level < 5)
    .slice().sort((left, right) => left.risk_level - right.risk_level || right.confidence - left.confidence),
)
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
const warningRows = computed(() => (warnings.value?.data?.items ?? []).flatMap((warning) =>
  (warning.region_codes.length ? warning.region_codes : ['']).map((regionCode) => ({ warning, regionCode })),
))
const selectionTitle = computed(() => {
  const current = selection.value
  if (current?.kind === 'station') return selectedStation.value?.name_zh || current.stationId
  if (current?.kind === 'warning') return mapSnapshot.value?.warnings.data?.items.find((warning) => warning.warning_id === current.warningId)?.title_zh || current.warningId
  return regions.value.find((region) => region.region_code === current?.regionCode)?.region_name || current?.regionCode
})
const selectedReading = computed(() => {
  const current = selection.value
  return current?.kind === 'station' ? snapshot.value?.monitor.data?.readings.find((reading) => reading.station_id === current.stationId) : undefined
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
const selectedRisk = computed(() => snapshot.value?.risk.data?.items.find((region) => region.region_code === selection.value?.regionCode))
const alertCount = computed(() => alerts.value?.data?.urgent_count ?? '—')
const stationCount = computed(() => monitor.value?.data
  ? `${stations.value.length}${monitor.value.data.stations_truncated ? '+' : ''}` : '—')
const headingStatus = computed(() => {
  if (!online.value) return { tone: 'warn' as const, text: '网络已断开' }
  if (requestFailed.value) return { tone: 'warn' as const, text: '更新暂停' }
  return snapshot.value
    ? { tone: 'ok' as const, text: `更新于 ${operatingClock(snapshot.value.generated_at)} · UTC+8` }
    : { tone: 'idle' as const, text: '读取态势中' }
})

function toggleInbox(section: InboxSection): void {
  inboxOpened.value = inboxOpened.value === section ? null : section
}

function reviewTitle(order: InstanceDetail): string {
  const note = typeof order.payload.note === 'string' ? order.payload.note.trim() : ''
  const title = order.payload.is_drill === true ? note.replace(/^【演练】\s*/, '') : note
  if (title) return title
  const review = order.nodes.find((node) => node.state === 'awaiting_human')
  return order.graph.nodes.find((node) => node.node_id === review?.node_id)?.name || '人工核签'
}

watch([inboxOpened, manualRefresh, inboxRefresh, online], ([section, , , connected]) => {
  if (section === 'alerts' && connected) refreshAlertRows()
}, { immediate: true })

watch([inboxOpened, waitingCount, manualRefresh, inboxRefresh, online], async ([section, , , , connected], _, onCleanup) => {
  waitingLoading.value = section === 'workflows' && connected
  if (!waitingLoading.value) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  waitingError.value = false
  try {
    const { createDefaultWorkflowClient } = await import('@/api/workflow/client')
    if (request.signal.aborted) return
    const { items } = await createDefaultWorkflowClient().instances(request.signal)
    if (request.signal.aborted) return
    waitingRows.value = items.filter((order) => order.status === 'waiting')
      .sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at))
      .slice(0, INBOX_PREVIEW_LIMIT)
  } catch {
    if (!request.signal.aborted) waitingError.value = true
  } finally {
    if (!request.signal.aborted) waitingLoading.value = false
  }
}, { immediate: true })

function readingText(reading: OverviewReading | undefined): string {
  if (!reading || reading.quality_flag === 'missing' || reading.value === null || !Number.isFinite(reading.value)) return '缺测'
  return [Number(reading.value.toFixed(2)), reading.unit].filter((part) => part !== '').join(' ')
}

function statusText(section: { status: string; as_of: string | null } | undefined): string {
  if (!section) return requestFailed.value || !online.value ? '暂不可用' : '等待数据'
  if (section.status === 'unavailable' || requestFailed.value || !online.value) {
    return section.as_of ? `更新暂停 · ${operatingClock(section.as_of)}` : '暂不可用'
  }
  return section.as_of ? operatingClock(section.as_of) : '暂无记录'
}

function setSelection(next: OverviewSelection): void {
  void router.push({ name: 'dashboard', hash: route.hash, query: { ...route.query, ...selectionQuery(next) } })
}

function selectMapObject(next: NonNullable<OverviewSelection>): void {
  if (!mapMounted.value) mapOpened.value = true
  setSelection(next)
}

function selectMonitorRegion(regionCode: string): void {
  if (regionCode === monitorRegion.value) return
  setSelection(regionCode ? { kind: 'region', regionCode } : null)
}

function refreshDashboard(): void {
  manualRefresh.value++
  void refresh()
}

function rememberScroll(): void {
  const main = dashboard.value?.closest('.main-content')
  if (!main) return
  const focused = document.activeElement
  lastOverviewNavigation = {
    path: route.fullPath,
    scrollTop: main.scrollTop,
    mapOpen: mapOpened.value,
    monitorOpen: monitorOpened.value,
    inboxOpen: inboxOpened.value,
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
    const links = dashboard.value?.querySelectorAll<HTMLAnchorElement>('a[href]')
    Array.from(links ?? []).find((link) => link.getAttribute('href') === rememberedNavigation.focusedHref)?.focus({ preventScroll: true })
  }
}

onBeforeRouteLeave(rememberScroll)

watch(selection, (current) => {
  if (current) panel.value = current.kind
  monitorRegion.value = current?.regionCode ?? ''
}, { immediate: true })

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
  if (!observesMap.value) mapVisible.value = true
  if (rememberedNavigation) {
    if (route.hash === '#risk-map') mapOpened.value = true
    lastOverviewNavigation = undefined
    savedScrollFrame = window.requestAnimationFrame(restoreScroll)
  } else if (route.hash) void followAnchor(route.hash)
})
onBeforeUnmount(() => {
  if (viewportFrame !== undefined) window.cancelAnimationFrame(viewportFrame)
  if (savedScrollFrame !== undefined) window.cancelAnimationFrame(savedScrollFrame)
  stopScrollRestore?.()
})
</script>

<template>
  <div ref="dashboard" class="dashboard">
    <PageHero class="overview-heading" hide-ridge title="态势总览" :status="headingStatus"
      caption="选择区划、站点或预警，在地图上定位并查看明细。">
      <template #actions>
        <a-button class="overview-action" :loading="refreshing" data-testid="dashboard-refresh" @click="refreshDashboard">
          <template #icon><ReloadOutlined aria-hidden="true" /></template>刷新
        </a-button>
        <RouterLink class="overview-action overview-action--primary" to="/monitor#drill" data-testid="dashboard-drill">
          <PlayCircleOutlined aria-hidden="true" /> 处置演练
        </RouterLink>
      </template>
    </PageHero>

    <div class="overview-inbox" role="group" aria-label="值班待办">
      <button type="button" class="overview-counter overview-counter--alerts" :class="{ 'has-alerts': typeof alertCount === 'number' && alertCount > 0 }"
        :aria-expanded="inboxOpened === 'alerts'" aria-controls="overview-inbox-details" @click="toggleInbox('alerts')"
        :data-testid="alertCount && alertCount !== '—' ? 'alert-banner' : undefined">
        <span class="overview-counter__icon" aria-hidden="true"><BellOutlined /></span>
        <strong class="overview-counter__label" data-testid="alert-banner-text">红橙告警待确认</strong>
        <b class="overview-counter__value">{{ alertCount }}</b>
        <small v-if="alerts?.status === 'unavailable' || requestFailed || !online">{{ statusText(alerts) }}</small>
        <small v-else-if="alerts?.data?.urgent_drill_count">含 {{ alerts.data.urgent_drill_count }} 条演练</small>
        <span class="overview-counter__link">{{ inboxOpened === 'alerts' ? '收起' : '展开告警' }}<DownOutlined aria-hidden="true" /></span>
      </button>
      <button type="button" class="overview-counter" data-testid="dashboard-todos"
        :aria-expanded="inboxOpened === 'workflows'" aria-controls="overview-inbox-details" @click="toggleInbox('workflows')">
        <span class="overview-counter__icon" aria-hidden="true"><FileDoneOutlined /></span>
        <strong class="overview-counter__label">待核签工单</strong>
        <b class="overview-counter__value">{{ workflows?.data?.waiting_count ?? '—' }}</b>
        <small v-if="workflows?.status === 'unavailable' || requestFailed || !online">{{ statusText(workflows) }}</small>
        <span class="overview-counter__link">{{ inboxOpened === 'workflows' ? '收起' : '展开工单' }}<DownOutlined aria-hidden="true" /></span>
      </button>

      <section v-show="inboxOpened" id="overview-inbox-details" class="overview-card overview-inbox-detail"
        aria-labelledby="overview-inbox-title" :aria-busy="inboxLoading">
        <header class="overview-card__head">
          <h2 id="overview-inbox-title">{{ inboxOpened === 'alerts' ? '待确认告警' : '待核签工单明细' }}</h2>
          <RouterLink class="overview-follow" :to="inboxOpened === 'alerts' ? '/warnings#handling' : '/workflow'">
            {{ inboxOpened === 'alerts' ? '前往告警处置' : '前往流程编排' }} <ArrowRightOutlined aria-hidden="true" />
          </RouterLink>
        </header>
        <div v-if="inboxUnavailable" class="overview-inbox-message" role="status">
          <span>{{ !online ? '网络已断开' : inboxShown ? '更新暂停，显示上次读取结果。' : '明细暂不可用。' }}</span>
          <button v-if="online" type="button" class="overview-action" @click="inboxRefresh++">重试</button>
        </div>
        <p v-else-if="inboxLoading && !inboxShown" class="overview-empty" role="status">正在读取明细…</p>
        <p v-else-if="!inboxShown" class="overview-empty" role="status">
          {{ inboxTotal ? '当前明细尚未同步，可前往处理页查看。' : inboxOpened === 'alerts' ? '暂无待确认的红橙告警。' : '暂无待核签工单。' }}
        </p>
        <ul v-if="inboxOpened === 'alerts' && alertRows.length" class="overview-inbox-rows" aria-label="待确认告警列表">
          <li v-for="alert in alertRows" :key="alert.alert_id">
            <RouterLink class="overview-inbox-row overview-inbox-row--link"
              :to="{ path: '/warnings', hash: '#handling', query: { warning: alert.warning_id } }">
              <div>
                <strong>{{ alert.title || warningTitles.get(alert.warning_id) || '区划 ' + alert.region_code + ' 告警' }}</strong>
                <small>{{ alert.region_code }}<template v-if="alert.drill"> · 演练</template> · <time :datetime="alert.created_at" title="北京时间（UTC+8）">{{ formatOperatingTime(alert.created_at) }}</time></small>
              </div>
              <span class="overview-inbox-severity" :style="{ color: 'var(--aeg-risk-text-' + alert.level + ')' }">
                {{ alert.level === 1 ? '红色' : '橙色' }}
              </span>
            </RouterLink>
          </li>
        </ul>
        <ul v-if="inboxOpened === 'workflows' && waitingRows.length" class="overview-inbox-rows" aria-label="待核签工单列表">
          <li v-for="order in waitingRows" :key="order.instance_id">
            <RouterLink class="overview-inbox-row overview-inbox-row--link"
              :to="{ path: '/workflow', query: { instance: order.instance_id, workflow: order.workflow_id } }">
              <div>
                <strong>{{ reviewTitle(order) }}</strong>
                <small><template v-if="typeof order.payload.region_code === 'string'">{{ order.payload.region_code }} · </template>
                  <template v-if="order.payload.is_drill === true">演练 · </template><time :datetime="order.created_at" title="北京时间（UTC+8）">{{ formatOperatingTime(order.created_at) }}</time>
                </small>
              </div>
              <ArrowRightOutlined aria-hidden="true" />
            </RouterLink>
          </li>
        </ul>
        <p v-if="inboxShown && inboxTotal != null && inboxTotal > inboxShown" class="overview-empty">显示 {{ inboxShown }} 条，共 {{ inboxTotal }} 条。</p>
      </section>
    </div>

    <div class="overview-summary">
      <section id="risk-map" ref="mapPanel" class="overview-card overview-map" aria-labelledby="risk-map-title" tabindex="-1">
        <header class="overview-card__head">
          <div>
            <h2 id="risk-map-title"><AimOutlined aria-hidden="true" /> 区域风险地图</h2>
            <p>现场研判 · 最近 {{ navigation?.scope.risk_window ?? 20 }} 条链路</p>
          </div>
          <RouterLink class="overview-action" :to="mapLink"><ExpandOutlined aria-hidden="true" /> 全屏查看</RouterLink>
        </header>
        <div ref="mapViewport" class="overview-map__viewport" :class="{ 'is-active': mapMounted, 'has-debug-tools': 'mapDebug' in route.query }">
          <Suspense v-if="mapMounted">
            <MapView embedded :snapshot="mapSnapshot" :selection="selection"
              @select="setSelection" @ready="mapReady = true" @refresh="refreshDashboard" />
          </Suspense>
          <div v-if="!mapReady" class="overview-map__preview">
            <TerrainOverview :cells="terrainRegions" :has-snapshot="!!risk?.data"
              :selected-id="selection?.regionCode || null"
              @select="selectMapObject({ kind: 'region', regionCode: $event })">
              <template #action>
                <button v-if="!mapMounted" type="button" class="overview-action overview-map__open" @click="mapOpened = true">
                  <EnvironmentOutlined aria-hidden="true" /> 打开交互地图
                </button>
                <span v-else class="overview-map__loading" role="status">正在加载底图</span>
              </template>
            </TerrainOverview>
          </div>
        </div>

        <section class="overview-objects" aria-labelledby="overview-objects-title">
          <header class="overview-objects__bar">
            <h3 id="overview-objects-title">地图对象</h3>
            <div class="overview-tabs" role="group" aria-label="地图对象类型">
              <button v-for="item in PANELS" :key="item.id" type="button" :aria-pressed="panel === item.id" @click="panel = item.id">
                {{ item.label }}<span v-if="item.id === 'region' && risk?.data" class="overview-tab-count"> {{ regions.length }}</span>
              </button>
            </div>
            <span v-if="risk?.as_of && risk.data?.field_regions_assessed !== 0" class="overview-muted" data-testid="dashboard-updated">研判 {{ statusText(risk) }} · UTC+8</span>
          </header>

          <ul v-if="panel === 'region' && regions.length" class="overview-list" aria-label="区域风险">
            <li v-for="row in regions" :key="row.region_code">
              <button type="button" :aria-pressed="selection?.kind === 'region' && selection.regionCode === row.region_code"
                @click="selectMapObject({ kind: 'region', regionCode: row.region_code })">
                <span><strong>{{ row.region_name || row.region_code }}</strong>
                  <small>{{ HAZARD_LABELS[row.hazard_type] }}<template v-if="row.is_mock"> · 演练</template></small></span>
                <b class="overview-severity" :style="{ color: 'var(--aeg-risk-text-' + row.risk_level + ')' }">{{ RISK_LABELS[row.risk_level] }}</b>
              </button>
            </li>
          </ul>
          <ul v-else-if="panel === 'station' && stations.length" class="overview-list" aria-label="已登记站点">
            <li v-for="station in stations" :key="station.station_id">
              <button type="button" :aria-pressed="selection?.kind === 'station' && selection.stationId === station.station_id"
                @click="selectMapObject({ kind: 'station', stationId: station.station_id, regionCode: station.region_code ?? '' })">
                <span><strong>{{ station.name_zh || station.station_id }}</strong><small>{{ station.region_code || '区划未登记' }}</small></span>
                <b>{{ readingText(latest.get(station.station_id)) }}</b>
              </button>
            </li>
          </ul>
          <ul v-else-if="panel === 'warning' && warningRows.length" class="overview-list" aria-label="预警">
            <li v-for="{ warning, regionCode } in warningRows" :key="warning.warning_id + '@' + regionCode">
              <button type="button"
                :aria-pressed="selection?.kind === 'warning' && selection.warningId === warning.warning_id && selection.regionCode === regionCode"
                @click="selectMapObject({ kind: 'warning', warningId: warning.warning_id, regionCode })">
                <span><strong>{{ warning.title_zh }}</strong><small>{{ regionCode || '区划未登记' }}</small></span>
                <b class="overview-severity" :style="{ color: 'var(--aeg-risk-text-' + warning.risk_level + ')' }">{{ RISK_LABELS[warning.risk_level] }}</b>
              </button>
            </li>
          </ul>
          <p v-else class="overview-empty"
            :class="{ 'overview-empty--region-count': panel === 'region' && risk?.data && risk.status !== 'unavailable' && !requestFailed }"
            :data-testid="panel === 'region' && (risk?.status === 'unavailable' || requestFailed) ? 'dashboard-error' : undefined">
            {{ panel === 'region'
              ? (risk?.data ? (risk.data.field_regions_assessed ? '近期现场研判未标记风险区划' : '近期没有现场研判记录') : statusText(risk))
              : panel === 'station'
                ? (monitor?.data ? '当前没有监测站点' : statusText(monitor))
                : (warnings?.data ? '当前没有预警记录' : statusText(warnings)) }}
          </p>
          <p v-if="panel === 'region' && regions.length && (risk?.status === 'unavailable' || requestFailed)" class="overview-empty" role="status" data-testid="dashboard-error">研判更新暂停，显示上次读取结果。</p>
          <p v-if="panel === 'region' && risk?.data?.unverified_regions" class="overview-empty">
            {{ risk.data.unverified_regions }} 个区划的历史研判缺少来源凭证。
          </p>
          <details v-if="panel === 'region' && risk?.data?.drill_items?.length" class="overview-drill-risks">
            <summary>演练研判 · {{ risk.data.drill_items.length }} 个区划</summary>
            <ul class="overview-list" aria-label="演练风险">
              <li v-for="row in risk.data.drill_items" :key="row.region_code" class="overview-drill-risk">
                <span>{{ row.region_name || row.region_code }} · {{ HAZARD_LABELS[row.hazard_type] }}</span>
                <b class="overview-severity" :style="{ color: 'var(--aeg-risk-text-' + row.risk_level + ')' }">{{ RISK_LABELS[row.risk_level] }}</b>
              </li>
            </ul>
          </details>
          <p v-if="panel === 'station' && monitor?.data?.unlocated_count" class="overview-empty">有 {{ monitor.data.unlocated_count }} 个站点缺少地图坐标。</p>
          <p v-if="panel === 'station' && monitor?.data?.stations_truncated" class="overview-empty">此处显示站点摘要，完整读数见现场监测。</p>
          <p v-if="panel === 'warning' && warnings?.data?.truncated" class="overview-empty">此处显示近期预警摘要。</p>

          <div v-if="selection" class="overview-selection" role="region" aria-label="选中对象">
            <header><strong>{{ selectionTitle }}</strong>
              <button type="button" class="overview-icon" aria-label="清除选择" @click="setSelection(null)"><CloseOutlined aria-hidden="true" /></button>
            </header>
            <p v-if="selection.kind === 'station' && snapshot?.monitor.data?.selected_station_status === 'outside_scope'">此站不属于链接中的区划。</p>
            <p v-else-if="selection.kind === 'station' && snapshot?.monitor.data?.selected_station_status === 'not_found'">当前站点未登记。</p>
            <template v-else-if="selection.kind === 'station'">
              <p>{{ selectedReading || snapshot && snapshot.monitor.status !== 'unavailable' ? readingText(selectedReading) : statusText(snapshot?.monitor) }}<template v-if="selectedReading"> · {{ formatOperatingTime(selectedReading.observed_at) }}（UTC+8）<template v-if="selectedReading.quality_flag !== 'ok' && selectedReading.quality_flag !== 'missing'"> · 待核验</template><template v-if="snapshot?.monitor.status === 'unavailable' || requestFailed || !online"> · 更新暂停</template></template></p>
              <p v-if="selectedStationUnlocated">此站坐标未登记。</p>
            </template>
            <p v-else-if="selectedRisk">{{ HAZARD_LABELS[selectedRisk.hazard_type] }} · {{ RISK_LABELS[selectedRisk.risk_level] }}<template v-if="selectedRisk.is_mock"> · 演练</template></p>
            <p v-else-if="selection.regionCode">{{ selection.regionCode }}</p>
            <RouterLink v-if="selection.kind === 'warning'" class="overview-follow"
              :to="{ path: '/data-processing', query: { warning: selection.warningId } }">查看关联数据 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
            <RouterLink v-else class="overview-follow"
              :to="{ name: 'dashboard', hash: '#monitor', query: route.query }">查看现场监测 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
          </div>
        </section>
      </section>

      <section id="monitor" ref="monitorPanel" class="overview-card overview-monitor" aria-labelledby="overview-monitor-title" tabindex="-1">
        <header class="overview-card__head">
          <div>
            <h2 id="overview-monitor-title"><AreaChartOutlined aria-hidden="true" /> 现场监测</h2>
            <p>{{ stationCount }} 个站点 · {{ statusText(monitor) }}<template v-if="monitor?.as_of"> · UTC+8</template></p>
          </div>
          <button type="button" class="overview-action" :aria-expanded="monitorOpened" aria-controls="overview-monitor-details"
            @click="monitorOpened = !monitorOpened">{{ monitorOpened ? '收起监测' : '展开监测' }}</button>
        </header>
        <div v-if="monitorOpened" id="overview-monitor-details">
          <Suspense>
            <MonitorView :region-code="monitorRegion" embedded :refresh-key="manualRefresh" @update:region-code="selectMonitorRegion" />
            <template #fallback><p class="overview-empty" role="status">正在加载监测明细</p></template>
          </Suspense>
        </div>
        <template v-else>
          <ul v-if="latestReadings.length" class="overview-readings" aria-label="站点最新读数">
            <li v-for="{ reading, name } in latestReadings" :key="reading.station_id">
              <button type="button" :aria-pressed="selection?.kind === 'station' && selection.stationId === reading.station_id"
                @click="setSelection({ kind: 'station', stationId: reading.station_id, regionCode: reading.region_code })">
                <span class="overview-readings__station">
                  <span class="overview-readings__name" :title="name">{{ name }}</span>
                  <small>{{ operatingClock(reading.observed_at) }}<template v-if="reading.source === 'simulator'"> · 模拟</template></small>
                </span>
                <strong>{{ readingText(reading) }}</strong>
                <ArrowRightOutlined aria-hidden="true" />
              </button>
            </li>
          </ul>
          <p v-else class="overview-empty">{{ monitor?.status === 'empty' || monitor?.data ? '当前没有监测读数。' : statusText(monitor) }}</p>
        </template>
      </section>
      <AgentBoard class="overview-card overview-agents" :online="online" :expanded-by-default="desktop" :refresh-key="manualRefresh" />
    </div>

    <section class="overview-card overview-secondary" aria-labelledby="overview-cases-title">
      <header class="overview-card__head">
        <div><h2 id="overview-cases-title">历史灾害案例</h2><p>档案时间与现场监测分开显示。</p></div>
      </header>
      <div class="overview-case-links">
        <RouterLink to="/map/cases/atami-izusan"><span><strong>热海伊豆山</strong><small>2021 · 泥石流三维复盘</small></span><ArrowRightOutlined aria-hidden="true" /></RouterLink>
        <RouterLink :to="{ name: 'map', query: { view: 'gyirong' } }"><span><strong>吉隆口岸</strong><small>2026 · 地形与降水档案</small></span><ArrowRightOutlined aria-hidden="true" /></RouterLink>
      </div>
    </section>
  </div>
</template>

<style scoped>
.overview-drill-risks { margin: 0 12px 12px; color: var(--aeg-color-text-secondary); }
.overview-drill-risks summary { cursor: pointer; padding: 8px 0; }
.overview-drill-risk { display: flex; justify-content: space-between; gap: 8px; padding: 8px 0; }
.dashboard {
  display: grid;
  min-width: 0;
  gap: 16px;
  container: dashboard / inline-size;
  --overview-face: var(--aeg-color-card);
  --overview-border: color-mix(in srgb, var(--aeg-color-border-surface) 82%, transparent);
  --overview-subtle: var(--aeg-color-sunken);
  --overview-rule: color-mix(in srgb, var(--aeg-color-border-surface) 55%, transparent);
  --overview-hover: color-mix(in srgb, var(--aeg-color-brand) 7%, var(--overview-face));
}
html[data-theme='dark'] .dashboard {
  --overview-face: color-mix(in srgb, var(--aeg-color-command-deep) 69%, var(--aeg-color-command-panel));
  --overview-border: color-mix(in srgb, var(--dash-sky-light) 31%, var(--aeg-color-border-surface));
  --dash-detail-face: var(--overview-face);
  --dash-detail-rim: var(--overview-border);
  --dash-sky-light: var(--aeg-color-overview-accent);
  --overview-blue: var(--aeg-color-brand-alt);
}
.overview-heading { margin: 0; padding: 8px 2px 3px 13px; position: relative; }
.overview-heading::before {
  position: absolute;
  inset: 11px auto auto 0;
  inline-size: 4px;
  block-size: clamp(22px, 2.3cqi, 32px);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-brand);
  content: '';
}
html[data-theme='dark'] .overview-heading::before {
  background: linear-gradient(var(--dash-sky-light), var(--aeg-color-brand));
  box-shadow: 0 0 14px color-mix(in srgb, var(--dash-sky-light) 55%, transparent);
}
.overview-heading :deep(.page-head__title) { font-size: clamp(24px, 3cqi, 34px); }
.overview-heading :deep(.page-head__caption) { margin-block-start: 4px; color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-summary {
  display: grid;
  grid-template: 'risk monitor' auto 'risk agents' 1fr / minmax(0, 1.25fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
.overview-map { grid-area: risk; }
.overview-monitor { grid-area: monitor; scroll-margin-top: 8px; }
.overview-agents { grid-area: agents; }
.overview-objects, #overview-monitor-details { border-top: 1px solid var(--overview-rule); }
.overview-readings {
  display: grid;
  margin: 0;
  padding: 0 18px 6px;
  list-style: none;
}
.overview-readings li { border-top: 1px solid var(--overview-rule); }
.overview-readings button {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto 14px;
  gap: 12px;
  align-items: center;
  width: 100%;
  min-width: 0;
  padding: 8px 2px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--aeg-color-text);
  font: inherit;
  text-align: start;
  cursor: pointer;
}
.overview-readings button:is(:hover, [aria-pressed='true']) { background: var(--overview-hover); }
.overview-readings__station { display: grid; gap: 1px; min-width: 0; }
.overview-readings__name { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 13px; font-weight: 650; }
.overview-readings strong { font-size: 17px; font-variant-numeric: tabular-nums; font-weight: 650; }
.overview-readings small { color: var(--aeg-color-text-secondary); font-size: 11px; }
.overview-readings button > :deep(.anticon) { color: var(--aeg-color-text-secondary); font-size: 11px; }
.overview-card, .overview-counter {
  min-width: 0;
  border: 1px solid var(--overview-border);
  border-radius: 14px;
  background: var(--overview-face);
}
.overview-card { overflow: hidden; }
html[data-theme='dark'] .overview-card,
html[data-theme='dark'] .overview-counter {
  --overview-wash: var(--dash-sky-light);
  --overview-reflection: var(--overview-blue);
  border-color: transparent;
  background:
    radial-gradient(ellipse 49% 88px at 1% -5%, color-mix(in srgb, var(--overview-wash) 36%, transparent), transparent) padding-box,
    radial-gradient(ellipse 32% 49px at 67% -4%, color-mix(in srgb, var(--dash-sky-light) 27%, transparent), transparent) padding-box,
    radial-gradient(ellipse 59% 43px at 74% 108%, color-mix(in srgb, var(--overview-reflection) 56%, transparent), transparent) padding-box,
    linear-gradient(153deg, color-mix(in srgb, var(--overview-blue) 16%, var(--overview-face)), var(--overview-face) 68%) padding-box,
    linear-gradient(126deg, color-mix(in srgb, var(--overview-wash) 72%, var(--overview-border)), var(--overview-border) 32% 78%,
      color-mix(in srgb, var(--overview-blue) 41%, var(--overview-border))) border-box;
  box-shadow: 0 8px 24px -12px color-mix(in srgb, var(--overview-blue) 29%, var(--aeg-color-command-deep));
}
.overview-card__head > div { min-width: 0; }
.overview-card__head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px 14px; padding: 14px 18px; }
.overview-card__head h2 { display: flex; align-items: center; gap: 8px; margin: 0; color: var(--aeg-color-text); font-size: 17px; font-weight: 650; }
.overview-card__head h3 { margin: 0; color: var(--aeg-color-text); font-size: 14px; }
.overview-card__head h2 :deep(.anticon) { color: var(--aeg-color-brand); }
html[data-theme='dark'] .overview-map > .overview-card__head h2 :deep(.anticon),
html[data-theme='dark'] .overview-monitor > .overview-card__head h2 :deep(.anticon),
html[data-theme='dark'] .overview-agents :deep(.agent-panel__title h2 .anticon) {
  color: color-mix(in srgb, var(--dash-sky-light) 48%, var(--aeg-color-text));
  filter: drop-shadow(0 0 1px var(--dash-sky-light))
    drop-shadow(0 0 4px color-mix(in srgb, var(--dash-sky-light) 76%, transparent));
}
.overview-card__head p { margin: 3px 0 0; font-size: 12px; }
.overview-card__head p, .overview-muted { color: var(--aeg-color-text-secondary); }
.overview-muted { font-size: 11px; }
.overview-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 38px;
  padding: 0 10px;
  border: 1px solid var(--overview-border);
  border-radius: 8px;
  background: transparent;
  color: var(--aeg-color-text);
  font: inherit;
  font-size: 13px;
  text-decoration: none;
  white-space: nowrap;
  cursor: pointer;
}
.overview-action:hover { border-color: var(--aeg-color-brand); background: var(--overview-hover); }
html[data-theme='light'] .overview-heading .overview-action:not(.overview-action--primary) {
  background: color-mix(in srgb, var(--overview-face) 78%, transparent);
}
html[data-theme='light'] .overview-heading .overview-action:not(.overview-action--primary):hover {
  background: var(--overview-hover);
}
.overview-action--primary {
  border-color: var(--aeg-color-brand);
  background: var(--aeg-color-brand);
  color: var(--aeg-color-masthead-tab-ink);
  font-weight: 650;
}
.overview-action--primary:hover { background: var(--aeg-color-brand); color: var(--aeg-color-masthead-tab-ink); }
html[data-theme='dark'] .overview-action--primary {
  border-color: var(--dash-sky-light);
  background: linear-gradient(165deg, color-mix(in srgb, var(--dash-sky-light) 72%, white), var(--dash-sky-light) 42%, var(--aeg-color-brand));
  color: var(--aeg-color-command-deep);
  box-shadow: 0 3px 15px color-mix(in srgb, var(--dash-sky-light) 30%, transparent);
}
html[data-theme='dark'] .overview-action--primary:hover { filter: brightness(1.1); }
.overview-counter:focus-visible, .overview-readings button:focus-visible, .overview-action:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}
.overview-map, .overview-secondary { scroll-margin-top: 8px; }
.overview-secondary > .overview-card__head { padding-inline-end: 66px; }
.overview-map__viewport {
  position: relative;
  height: clamp(330px, 41svh, 515px);
  margin-inline: 5px;
  overflow: hidden;
  border: 1px solid var(--overview-rule);
  border-radius: 9px;
  background: var(--overview-subtle);
}
.overview-map__viewport :deep(.map-shell) { min-height: 0; }
html[data-theme='dark'] .overview-map__viewport {
  --aeg-color-map-floatbar-bg: color-mix(in srgb, var(--overview-face) 87%, transparent);
  --aeg-color-map-panel-border: var(--overview-border);
}
html[data-theme='dark'] .overview-readings {
  padding: 0;
  border-radius: 10px;
  background: linear-gradient(160deg, color-mix(in srgb, var(--dash-sky-light) 11%, var(--aeg-color-command-panel)), var(--overview-face));
}
html[data-theme='dark'] .overview-readings li:first-child { border-top-color: transparent; }
.overview-objects__bar {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr) max-content;
  align-items: center;
  gap: 12px;
  min-height: 51px;
  padding-inline: 24px 18px;
}
.overview-objects__bar h3 { margin: 0; color: var(--aeg-color-text); font-size: 15px; }
.overview-objects__bar > .overview-muted { justify-self: end; white-space: nowrap; }
.overview-map__preview {
  position: absolute;
  inset: 0;
  z-index: 1;
  background: var(--aeg-color-terrain-bg);
}
.overview-map__preview :deep(.terrain-preview) {
  height: 100%;
  min-height: 0;
}
.overview-map__open, .overview-map__loading { margin-inline-start: auto; }
.overview-map__loading {
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--aeg-color-terrain-bg);
  color: var(--aeg-color-terrain-ink);
  font-size: 12px;
}
.overview-inbox { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; min-width: 0; }
.overview-counter {
  --counter-accent: var(--aeg-color-brand);
  display: grid;
  grid-template: 'value icon label action' auto 'value icon note action' auto / minmax(48px, max-content) auto minmax(0, 1fr) auto;
  align-content: center;
  align-items: center;
  column-gap: clamp(7px, 1cqi, 14px);
  min-height: 77px;
  padding: 11px 15px;
  color: var(--aeg-color-text);
  font: inherit;
  text-align: start;
  cursor: pointer;
}
.overview-counter:hover { background: var(--overview-hover); }
.overview-counter[aria-expanded='true'] {
  border-color: color-mix(in srgb, var(--aeg-color-brand) 58%, var(--overview-border));
  background: var(--overview-hover);
}
.overview-counter--alerts { --counter-accent: var(--aeg-color-status-warning); }
.overview-counter.has-alerts { --counter-accent: var(--aeg-color-status-danger); }
html[data-theme='dark'] .overview-counter {
  --counter-glow: var(--dash-sky-light);
  --counter-core: color-mix(in srgb, var(--counter-glow) 28%, var(--aeg-color-text));
}
html[data-theme='dark'] .overview-counter--alerts {
  --counter-glow: var(--counter-accent);
  --overview-wash: var(--counter-accent);
  --overview-reflection: color-mix(in srgb, var(--counter-accent) 65%, var(--overview-blue));
}
html[data-theme='dark'] .overview-counter.has-alerts {
  --counter-core: color-mix(in srgb, var(--aeg-color-status-warning) 32%, var(--aeg-color-text));
}
html[data-theme='dark'] .overview-counter:is(:hover, [aria-expanded='true']) {
  border-color: color-mix(in srgb, var(--counter-glow) 50%, transparent);
}
.overview-counter__icon {
  grid-area: icon;
  display: grid;
  place-items: center;
  inline-size: 37px;
  block-size: 37px;
  border: 1px solid color-mix(in srgb, var(--counter-accent) 44%, transparent);
  border-radius: 10px;
  background: radial-gradient(ellipse at 25% 0%, color-mix(in srgb, var(--counter-accent) 21%, transparent), transparent 85%);
  color: var(--counter-accent);
  font-size: 18px;
}
html[data-theme='dark'] .overview-counter__icon {
  border-color: color-mix(in srgb, var(--aeg-color-text) 8%, transparent);
  background: color-mix(in srgb, var(--aeg-color-command-deep) 18%, transparent);
  color: var(--counter-core);
}
html[data-theme='dark'] .overview-counter__icon :deep(svg) {
  stroke: currentColor;
  stroke-width: 14px;
  stroke-linejoin: round;
  paint-order: stroke fill;
  filter: drop-shadow(0 0 1px var(--counter-glow))
    drop-shadow(0 0 3px var(--counter-glow))
    drop-shadow(0 0 7px color-mix(in srgb, var(--counter-glow) 68%, transparent));
}
.overview-counter__label { grid-area: label; min-width: 0; font-size: 14px; font-weight: 650; }
.overview-counter small { grid-area: note; color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-counter__value {
  grid-area: value;
  padding-inline-end: 16px;
  border-inline-end: 1px solid var(--overview-rule);
  color: var(--aeg-color-text);
  font-size: clamp(32px, 3cqi, 40px);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.overview-counter.has-alerts .overview-counter__value { color: var(--counter-accent); }
.overview-counter__link {
  grid-area: action;
  display: flex;
  align-items: center;
  gap: 7px;
  justify-self: end;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
  white-space: nowrap;
}
.overview-counter:is(:hover, :focus-visible) .overview-counter__link { color: var(--aeg-color-text); }
.overview-counter[aria-expanded='true'] .overview-counter__link :deep(.anticon) { transform: rotate(180deg); }
.overview-inbox-detail { grid-column: 1 / -1; }
.overview-inbox-detail .overview-card__head { padding-block: 8px; }
.overview-inbox-detail :deep(.overview-follow .anticon) { font-size: 12px; }
.overview-inbox-message {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
  padding: 0 18px 12px;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.overview-inbox-rows { margin: 0; padding: 0 18px 8px; list-style: none; }
.overview-inbox-rows > li { border-top: 1px solid var(--overview-rule); }
.overview-inbox-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 10px;
  align-items: center;
  min-height: 52px;
  padding: 7px 4px;
  color: var(--aeg-color-text);
  text-decoration: none;
}
.overview-inbox-row div { min-width: 0; display: grid; gap: 2px; }
.overview-inbox-row strong { font-size: 13px; font-weight: 650; overflow-wrap: anywhere; }
.overview-inbox-row small { color: var(--aeg-color-text-secondary); font-size: 11px; }
.overview-inbox-row--link { border-radius: 5px; }
.overview-inbox-row--link:hover { background: var(--overview-hover); }
.overview-inbox-row--link:focus-visible { outline: 2px solid var(--aeg-color-brand); outline-offset: -2px; }
.overview-inbox-row--link :deep(.anticon) { color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-inbox-severity { font-size: 12px; font-weight: 650; }
.overview-tabs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin: 0;
}
.overview-tabs button, .overview-list button, .overview-icon, button.overview-follow {
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.overview-tabs button {
  position: relative;
  min-height: 36px;
  color: var(--aeg-color-text-secondary);
  font-size: 13px;
}
.overview-tabs button + button::before {
  position: absolute;
  inset: 25% auto 25% 0;
  border-inline-start: 1px solid var(--overview-rule);
  content: '';
}
.overview-tabs button[aria-pressed='true'] {
  color: var(--aeg-color-text);
  font-weight: 650;
}
.overview-tabs button:is(:hover, :focus-visible) { color: var(--aeg-color-text); background: var(--overview-hover); }
.overview-tabs button:focus-visible { outline: 2px solid var(--aeg-color-brand); outline-offset: -2px; }
.overview-tab-count { margin-inline-start: 4px; color: var(--aeg-color-text-secondary); font-variant-numeric: tabular-nums; }
.overview-list { display: grid; max-height: 250px; margin: 0; padding: 0 18px 10px; overflow: auto; list-style: none; }
.overview-list li + li { border-top: 1px solid var(--overview-rule); }
.overview-list button {
  display: flex;
  width: 100%;
  min-height: 42px;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 4px;
  border-radius: 5px;
  text-align: left;
}
.overview-list button:is(:hover, [aria-pressed='true']) {
  background: var(--overview-hover);
}
.overview-list button > span { display: grid; min-width: 0; }
.overview-list strong, .overview-selection strong { overflow-wrap: anywhere; }
.overview-list strong { font-size: 13px; font-weight: 650; }
.overview-list small { color: var(--aeg-color-text-secondary); font-size: 11px; }
.overview-list b { font-size: 12px; white-space: nowrap; font-variant-numeric: tabular-nums; }
.overview-empty { margin: 0; padding: 8px 18px 13px; color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-selection { padding: 8px 12px; border-top: 1px solid var(--overview-border); background: var(--overview-subtle); }
.overview-selection header { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.overview-selection p { margin: 1px 0 6px; color: var(--aeg-color-text-secondary); font-size: 12px; }
.overview-icon { width: 38px; height: 38px; }
.overview-icon:hover, .overview-follow:hover { color: var(--aeg-color-brand); }
.overview-follow, button.overview-follow {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 36px;
  padding: 0;
  color: var(--aeg-color-brand);
  font-size: 13px;
  text-decoration: none;
}
.overview-case-links { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; padding: 0 18px 10px; }
.overview-case-links a {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 5px;
  min-height: 54px;
  padding: 6px 4px;
  border-top: 1px solid var(--overview-rule);
  color: var(--aeg-color-text);
  text-decoration: none;
}
.overview-case-links a:hover { background: var(--overview-hover); }
.overview-case-links span { display: grid; }
.overview-case-links small { color: var(--aeg-color-text-secondary); font-size: 11px; }
.overview-case-links :deep(.anticon) { color: var(--aeg-color-brand); }
html[data-theme='dark'] .overview-agents :deep(.agent-board__labels) {
  background: var(--aeg-color-command-panel);
}
html[data-theme='dark'] .overview-agents :deep(.agent:not(:hover):nth-of-type(even)) {
  background: color-mix(in srgb, var(--dash-sky-light) 4%, transparent);
}
html[data-theme='dark'] .overview-case-links a {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  padding-inline: 12px;
  border: 1px solid var(--overview-rule);
  border-radius: 9px;
  background: linear-gradient(135deg, var(--overview-hover), var(--overview-face));
}
html[data-theme='dark'] .overview-case-links a:hover { border-color: var(--overview-border); }
html[data-theme='dark'] .overview-case-links a::before {
  position: absolute;
  z-index: -1;
  inset: 0 6% 0 auto;
  width: 48%;
  background: url('/backgrounds/aegis-glacier-ridge.png') right bottom / auto 100% no-repeat;
  mask-image: linear-gradient(90deg, transparent, black 70%);
  opacity: .28;
  content: '';
  pointer-events: none;
}
@container dashboard (min-width: 1100px) {
  .overview-heading { padding: 8px 7px 0 26px; }
  .overview-heading::before { inset: 12px auto auto 2px; inline-size: 6px; block-size: 36px; }
  html[data-theme='dark'] .overview-heading { isolation: isolate; }
  html[data-theme='dark'] .overview-heading::after {
    position: absolute;
    z-index: -1;
    inset: -10px 12% -20px auto;
    width: 37%;
    background: color-mix(in srgb, var(--dash-sky-light) 22%, transparent);
    mask: url('/backgrounds/aegis-overview-contours.svg') center / 100% 100% no-repeat;
    content: '';
    pointer-events: none;
  }
  .overview-heading :deep(.page-head__row) { gap: 24px; }
  .overview-heading :deep(.page-head__title) { font-size: clamp(32px, 2.4cqi, 39px); line-height: 1.18; }
  .overview-heading :deep(.page-head__status), .overview-heading :deep(.page-head__caption) { font-size: 16px; }
  .overview-heading :deep(.page-head__caption) { line-height: 1.38; }
  .overview-heading :deep(.page-head__status-dot) { width: 9px; height: 9px; }
  .overview-heading :deep(.page-head__actions) { gap: 16px; }
  .overview-heading .overview-action { min-width: 104px; transform: translateY(6px); }
  .overview-heading .overview-action.ant-btn { min-height: 44px; }
  .overview-heading .overview-action--primary { min-width: 122px; }
  .overview-action { min-height: 44px; padding-inline: 13px; border-radius: 12px; font-size: 16px; }
  .overview-inbox { gap: 20px; }
  .overview-counter {
    grid-template-columns: clamp(56px, 4.8cqi, 79px) auto minmax(0, 1fr) auto;
    min-height: 83px;
    column-gap: clamp(11px, 1.35cqi, 24px);
    padding: 8px 22px 8px 26px;
  }
  .overview-counter__value { font-size: clamp(38px, 3.1cqi, 51px); }
  .overview-counter__icon { inline-size: 62px; block-size: 62px; border-radius: 12px; font-size: 30px; }
  .overview-counter__label { font-size: 20px; }
  .overview-counter:not(.overview-counter--alerts) { grid-template-columns: clamp(48px, 3.8cqi, 64px) auto minmax(0, 1fr) auto; }
  .overview-counter:not(:has(small)) .overview-counter__label { grid-row: 1 / -1; }
  .overview-counter small, .overview-counter__link { font-size: 16px; }
  .overview-summary {
    grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
    gap: 13px 19px;
    margin-top: 4px;
  }
  .overview-map > .overview-card__head, .overview-monitor > .overview-card__head {
    min-height: 75px;
    padding: 12px 18px 13px 27px;
  }
  .overview-map > .overview-card__head { min-height: 83px; }
  .overview-card__head h2, .overview-agents :deep(.agent-panel__head h2) { gap: 13px; font-size: 22px; font-weight: 700; }
  .overview-agents :deep(.agent-panel__title h2 .anticon) { font-size: 20px; }
  .overview-card__head p, .overview-agents :deep(.agent-panel__head p) { font-size: 16px; }
  .overview-map__viewport { height: clamp(310px, 40.4svh, 510px); margin-inline: 15px 11px; border-radius: 12px; }
  .overview-map__viewport :deep(.map-camera-controls button) { width: 46px; height: 43px; }
  .overview-map__viewport :deep(.map-floatbar .map-settings-toggle.ant-btn-default) { width: 44px; height: 44px; }
  .overview-objects__bar { min-height: 52px; padding-inline: 25px 18px; gap: 20px; }
  .overview-objects__bar h3 { font-size: 17px; }
  .overview-objects__bar .overview-muted, .overview-tabs button { font-size: 16px; }
  .overview-empty--region-count { display: none; }
  .overview-readings, html[data-theme='dark'] .overview-readings { margin: 0 16px 13px; }
  .overview-readings { padding: 0; }
  .overview-readings button { min-height: 52px; padding: 3px 15px 3px 17px; }
  .overview-readings__name { font-size: 16px; }
  .overview-readings strong { font-size: 20px; }
  .overview-readings small, .overview-readings button > :deep(.anticon) { font-size: 14px; }
  .overview-agents :deep(.agent-panel__head) { min-height: 72px; padding: 10px 17px 9px 26px; }
  .overview-agents :deep(.agent-panel__summary) { font-size: 15px; }
  .overview-agents :deep(.agent-panel__toggle) { width: 41px; height: 40px; border-radius: 11px; }
  .overview-agents :deep(.agent-board) {
    --agent-grid: minmax(0, 1.15fr) minmax(52px, .85fr) 58px 100px 14px;
    max-height: 180px;
    margin: 0 15px 28px;
    padding: 0;
    border-top: 0;
  }
  .overview-agents :deep(.agent-board__labels) { min-height: 34px; }
  .overview-agents :deep(.agent) { min-height: 36px; }
  .overview-agents :deep(.agent-board__labels), .overview-agents :deep(.agent) { padding-inline: 13px; font-size: 14px; }
  .overview-agents :deep(.agent__id), .overview-agents :deep(.agent__type),
  .overview-agents :deep(.agent__load), .overview-agents :deep(.agent__served) { font-size: 14px; }
  .overview-secondary { margin-block-start: clamp(32px, 6.4svh, 63px); }
}
@container dashboard (max-width: 790px) {
  .overview-summary { grid-template: 'monitor' 'risk' 'agents' / minmax(0, 1fr); gap: 10px; }
  .overview-map__viewport { height: clamp(200px, 29svh, 260px); }
  .overview-map__viewport.is-active { height: clamp(304px, 37svh, 410px); }
  .overview-map__viewport.is-active.has-debug-tools { height: clamp(535px, 75svh, 660px); }
  .overview-map__preview :deep(.terrain-preview__regions) { display: none; }
}
@media (max-width: 640px) {
  .overview-secondary > .overview-card__head { padding-inline-end: 14px; }
}
@container dashboard (max-width: 470px) {
  .overview-heading { padding: 4px 0 4px 11px; }
  .overview-heading::before { inset-block-start: 10px; }
  .overview-heading :deep(.page-head__row) { display: grid; grid-template: 'title actions' auto 'status status' auto / minmax(0, 1fr) auto; }
  .overview-heading :deep(.page-head__title) { grid-area: title; }
  .overview-heading :deep(.page-head__actions) { grid-area: actions; gap: 6px; }
  .overview-heading :deep(.page-head__status) { grid-area: status; }
  .overview-card__head { padding: 11px 12px; }
  .overview-inbox { gap: 10px; }
  .overview-counter {
    grid-template: 'icon label label' minmax(27px, auto) 'value value action' 32px 'note note note' auto / auto minmax(0, 1fr) auto;
    align-content: start;
    gap: 5px 4px;
    min-height: 104px;
    padding: 10px 11px;
  }
  .overview-counter__icon { inline-size: 27px; block-size: 27px; border-radius: 7px; font-size: 14px; }
  .overview-counter__label, .overview-counter small { font-size: 12px; }
  .overview-counter__value { align-self: end; padding: 0; border: 0; font-size: 32px; }
  .overview-counter__link { align-self: end; gap: 4px; font-size: 11px; }
  .overview-inbox-message, .overview-inbox-rows { padding-inline: 12px; }
  .overview-readings, .overview-list, .overview-empty { padding-inline: 12px; }
  .overview-objects__bar { grid-template-columns: 1fr auto; gap: 0 6px; padding: 8px 12px 4px; }
  .overview-objects__bar .overview-muted { grid-area: 1 / 2; }
  .overview-tabs { grid-column: 1 / -1; }
  .overview-case-links { padding-inline: 12px; }
  .overview-map__open { padding-inline: 7px; font-size: 12px; }
}
@media (forced-colors: active) {
  .overview-card, .overview-counter, .overview-counter__icon { border-color: ButtonText; }
}
</style>

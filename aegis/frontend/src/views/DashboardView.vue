<script setup lang="ts">
import { AimOutlined, BellOutlined, ExpandOutlined, FileDoneOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons-vue'
import { useIntersectionObserver } from '@vueuse/core'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import api from '@/api/client'
import { HAZARD_LABELS, RISK_LABELS, type ChainSummary } from '@/api/types'
import { workflowApi } from '@/api/workflow'
import TerrainOverview from '@/components/dashboard/TerrainOverview.vue'
import type { RiskCell } from '@/components/dashboard/RiskWall.vue'
import PageHero from '@/components/PageHero.vue'
import { useAlerts } from '@/composables/useAlerts'
import { useEventStream } from '@/composables/useEventStream'
import { formatOperatingTime } from '@/utils/clock'

const MonitorView = defineAsyncComponent(() => import('@/views/MonitorView.vue').then((module) => module.default))
const MapView = defineAsyncComponent(() => import('@/views/MapView.vue').then((module) => module.default))
const REFRESH_MS = 15_000
const CHAIN_WINDOW = 20

const route = useRoute()
const chains = ref<ChainSummary[]>([])
const lastRiskSync = ref<string | null>(null)
const riskError = ref(false)
const reviewError = ref(false)
const pendingSign = ref<number | null>(null)
const refreshing = ref(false)
const monitorRefreshKey = ref(0)
const selectedRegion = ref('')
const monitorPanel = ref<HTMLElement | null>(null)
const mapPanel = ref<HTMLElement | null>(null)
const monitorReady = ref(false)
const mapRequested = ref(false)
const mapViewport = ref<HTMLElement | null>(null)
const mapAnchor = computed(() => ({ name: 'dashboard', hash: '#risk-map', query: route.query }))
const { isSupported: observesMap, stop: stopObservingMap } = useIntersectionObserver(
  mapViewport,
  ([entry]) => {
    if (!entry?.isIntersecting || entry.intersectionRatio < 0.12) return
    mapRequested.value = true
    stopObservingMap()
  },
  { threshold: 0.12 },
)
const { events } = useEventStream()
const { urgentCards, urgentDrillCount, lastSyncAt, syncError } = useAlerts()

let poll: ReturnType<typeof setInterval> | undefined
let eventTimer: ReturnType<typeof setTimeout> | undefined
let riskSequence = 0
let disposed = false

const regions = computed<RiskCell[]>(() => {
  const latest = new Map<string, { risk: NonNullable<ChainSummary['risk']>; degraded: boolean }>()
  for (const { risk, degradations } of chains.value) {
    if (risk?.region_code && risk.region_code !== '未标注区域') {
      latest.set(risk.region_code, { risk, degraded: degradations.length > 0 })
    }
  }
  return [...latest.values()]
    .filter(({ risk }) => risk.risk_level < 5)
    .map(({ risk, degraded }) => ({
      region: risk.region_code,
      hazard: HAZARD_LABELS[risk.hazard_type],
      level: risk.risk_level,
      confidence: risk.confidence,
      degraded,
      isMock: risk.data_provenance?.is_mock ?? false,
      disclaimer: risk.data_provenance?.disclaimer ?? '',
    }))
    .sort((a, b) => a.level - b.level || b.confidence - a.confidence || a.region.localeCompare(b.region))
})

const alertCount = computed(() => lastSyncAt.value || urgentCards.value.length ? urgentCards.value.length : '—')

async function refreshRisk(): Promise<void> {
  const sequence = ++riskSequence
  try {
    const result = await api.events(CHAIN_WINDOW)
    if (sequence !== riskSequence || disposed) return
    chains.value = result.items
    lastRiskSync.value = new Date().toISOString()
    riskError.value = false
  } catch {
    if (sequence === riskSequence && !disposed) riskError.value = true
  }
}

async function refreshReview(): Promise<void> {
  try {
    const result = await workflowApi.instances()
    if (disposed) return
    pendingSign.value = result.items.filter((item) => item.status === 'waiting').length
    reviewError.value = false
  } catch {
    if (!disposed) reviewError.value = true
  }
}

async function refresh(): Promise<void> {
  if (refreshing.value) return
  refreshing.value = true
  try {
    await Promise.all([refreshRisk(), refreshReview()])
  } finally {
    refreshing.value = false
  }
}

function refreshDashboard(): void {
  monitorRefreshKey.value++
  void refresh()
}

function showMonitor(): void {
  monitorPanel.value?.scrollIntoView?.({ block: 'nearest' })
}

function selectRegion(region: string): void {
  selectedRegion.value = region
  showMonitor()
}

watch(() => events.value[0]?.trace_id, (trace) => {
  if (!trace || eventTimer || chains.value.some((item) => item.trace_id === trace)) return
  eventTimer = setTimeout(() => {
    eventTimer = undefined
    if (document.visibilityState === 'visible') void refreshRisk()
  }, 1_200)
})

watch([() => route?.hash, monitorReady], async ([hash, ready]) => {
  if (hash !== '#monitor' && hash !== '#risk-map') return
  if (hash === '#risk-map') mapRequested.value = true
  if (!ready && hash === '#risk-map') return
  await nextTick()
  const panel = hash === '#risk-map' ? mapPanel.value : monitorPanel.value
  panel?.scrollIntoView?.({ block: 'start' })
  if (hash === '#risk-map') panel?.focus({ preventScroll: true })
}, { immediate: true, flush: 'post' })

onMounted(() => {
  if (!observesMap.value) mapRequested.value = true
  void refresh()
  poll = setInterval(() => {
    if (document.visibilityState === 'visible') void refresh()
  }, REFRESH_MS)
})

onBeforeUnmount(() => {
  disposed = true
  if (poll) clearInterval(poll)
  if (eventTimer) clearTimeout(eventTimer)
})
</script>

<template>
  <div class="dashboard">
    <PageHero
      class="duty-heading"
      surface
      hide-ridge
      title="态势总览"
      caption="风险来自近期研判，监测读数随站点上报更新。"
    >
      <template #actions>
        <a-button class="duty-refresh" :loading="refreshing" data-testid="dashboard-refresh" @click="refreshDashboard">
          <template #icon><ReloadOutlined aria-hidden="true" /></template>刷新
        </a-button>
        <RouterLink class="duty-drill" to="/monitor#drill" data-testid="dashboard-drill">
          <PlayCircleOutlined aria-hidden="true" /> 处置演练
        </RouterLink>
      </template>
    </PageHero>

    <div class="duty-inbox" aria-label="值班待办">
      <RouterLink class="duty-counter" :class="{ 'has-alerts': urgentCards.length }" to="/assistant"
        :data-testid="urgentCards.length ? 'alert-banner' : undefined">
        <span class="duty-counter__icon"><BellOutlined aria-hidden="true" /></span>
        <span class="duty-counter__label">
          <strong data-testid="alert-banner-text">红橙告警待确认</strong>
          <small v-if="syncError">告警台账同步失败</small>
          <small v-else-if="urgentDrillCount">含 {{ urgentDrillCount }} 条演练</small>
        </span>
        <span class="duty-counter__number">{{ alertCount }}</span>
      </RouterLink>
      <RouterLink class="duty-counter" to="/workflow" :data-testid="pendingSign ? 'dashboard-todos' : undefined">
        <span class="duty-counter__icon"><FileDoneOutlined aria-hidden="true" /></span>
        <span class="duty-counter__label">
          <strong>待核签工单</strong>
          <small v-if="reviewError">暂时无法读取工单</small>
        </span>
        <span class="duty-counter__number">{{ pendingSign ?? '—' }}</span>
      </RouterLink>
    </div>

    <div class="duty-grid">
      <section class="duty-panel duty-map" aria-labelledby="overview-risk-title">
        <header class="duty-panel__head">
          <div>
            <h2 id="overview-risk-title"><AimOutlined aria-hidden="true" /> 区域风险</h2>
            <p>按最近 {{ CHAIN_WINDOW }} 条处置链的最新研判汇总</p>
          </div>
          <span v-if="lastRiskSync" class="duty-panel__time" data-testid="dashboard-updated">
            更新于 {{ formatOperatingTime(lastRiskSync) }}（UTC+8）
          </span>
        </header>
        <p v-if="riskError" class="duty-risk-note is-warning" role="status" data-testid="dashboard-error">
          研判记录暂不可读。{{ lastRiskSync ? '当前显示上次读取的结果。' : '风险数量暂未核实。' }}
        </p>
        <TerrainOverview :cells="regions" :has-snapshot="lastRiskSync !== null" :selected-id="selectedRegion || null"
          :map-to="mapAnchor" @select="selectRegion" />
        <details v-if="regions.length" class="duty-regions">
          <summary>区域研判明细 <span>{{ regions.length }} 个区域</span></summary>
          <ul>
            <li v-for="row in regions" :key="row.region">
              <button type="button" :aria-pressed="selectedRegion === row.region" @click="selectRegion(row.region)">
                <strong>{{ row.region }}</strong>
                <span>{{ row.hazard }}</span>
                <small v-if="row.isMock" :title="row.disclaimer">模拟</small>
                <span class="duty-regions__level" :style="{ color: 'var(--aeg-risk-text-' + row.level + ')' }">{{ RISK_LABELS[row.level] }}</span>
              </button>
            </li>
          </ul>
        </details>
        <p v-else-if="lastRiskSync && !riskError" class="duty-risk-note">当前研判窗口暂无风险落点。</p>
      </section>

      <section id="monitor" ref="monitorPanel" class="duty-panel duty-monitor" aria-label="现场监测">
        <Suspense @resolve="monitorReady = true">
          <MonitorView v-model:region-code="selectedRegion" embedded :refresh-key="monitorRefreshKey" />
        </Suspense>
      </section>
    </div>

    <section id="risk-map" ref="mapPanel" class="duty-panel duty-risk-map" aria-labelledby="risk-map-title" tabindex="-1">
      <header class="duty-panel__head">
        <h2 id="risk-map-title"><AimOutlined aria-hidden="true" /> 区域风险地图</h2>
        <RouterLink class="duty-map-expand" :to="{ name: 'map', query: route.query }">
          <ExpandOutlined aria-hidden="true" /> 全屏查看
        </RouterLink>
      </header>
      <div ref="mapViewport" class="duty-risk-map__body">
        <Suspense v-if="mapRequested">
          <MapView embedded />
          <template #fallback><p class="duty-map-loading" role="status">正在加载地图…</p></template>
        </Suspense>
      </div>
    </section>
  </div>
</template>

<style scoped>
.dashboard {
  display: grid;
  gap: 14px;
  min-width: 0;
  container: dashboard / inline-size;
  --duty-border: var(--aeg-color-border);
  --duty-outline: var(--aeg-color-border-surface);
  --duty-card: var(--aeg-color-card);
  --duty-inset: var(--aeg-color-sunken);
}
html[data-theme='dark'] .dashboard {
  --duty-card: var(--aeg-color-overview-panel);
  --dash-sky-light: var(--aeg-color-overview-accent);
  --dash-detail-face: var(--duty-inset);
  --dash-detail-rim: var(--duty-border);
}
.duty-heading {
  margin: 0;
  padding: clamp(14px, 2cqi, 23px);
  background: var(--duty-card);
  border-color: var(--duty-outline);
}
.duty-heading :deep(.page-head__title) { font-size: clamp(25px, 3cqi, 34px); }
.duty-heading :deep(.page-head__caption) { color: var(--aeg-color-text-secondary); font-size: 12px; }
.duty-heading :deep(.page-head__actions) { flex: 0 1 auto; margin-inline-start: auto; }
.duty-refresh, .duty-drill {
  display: inline-flex;
  min-height: 38px;
  align-items: center;
  justify-content: center;
  gap: 6px;
  white-space: nowrap;
}
.duty-drill {
  padding: 0 11px;
  color: var(--aeg-color-text-secondary);
  border: 1px solid var(--duty-border);
  border-radius: var(--aeg-radius-md);
  text-decoration: none;
}
.duty-drill:hover { color: var(--aeg-color-text); border-color: var(--aeg-color-brand); }
.duty-inbox, .duty-grid { display: grid; gap: 12px; }
.duty-inbox { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.duty-grid { grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); align-items: start; }
.duty-counter, .duty-panel {
  min-width: 0;
  border: 1px solid var(--duty-outline);
  background: var(--duty-card);
  border-radius: 14px;
}
.duty-counter {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 14px;
  background: var(--aeg-color-overview-tile);
  color: var(--aeg-color-text);
  text-decoration: none;
}
.duty-counter:hover { border-color: var(--aeg-color-brand); }
.duty-counter.has-alerts {
  border-color: color-mix(in srgb, var(--aeg-color-status-warning) 48%, var(--duty-outline));
}
.duty-counter.has-alerts .duty-counter__number { color: var(--aeg-color-status-warning); }
.duty-counter__icon {
  display: grid;
  place-items: center;
  flex: 0 0 34px;
  height: 34px;
  border-radius: 9px;
  background: var(--duty-inset);
  color: var(--aeg-color-brand);
}
.duty-counter.has-alerts .duty-counter__icon, .is-warning { color: var(--aeg-color-status-warning); }
.duty-counter__label { display: grid; min-width: 0; flex: 1; }
.duty-counter__label small, .duty-panel__head p, .duty-panel__time, .duty-regions summary span { color: var(--aeg-color-text-secondary); }
.duty-counter__number { font-size: clamp(19px, 3cqi, 24px); font-weight: 700; font-variant-numeric: tabular-nums; }
.duty-panel { overflow: hidden; }
.duty-panel__head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 5px; padding: 13px 15px; }
.duty-panel__head h2 { display: flex; align-items: center; gap: 7px; margin: 0; color: var(--aeg-color-text); font-size: 17px; }
.duty-panel__head h2 :deep(.anticon) { color: var(--aeg-color-brand); }
.duty-panel__head p { margin: 3px 0 0; font-size: 12px; }
.duty-panel__time { font-size: 11px; }
.duty-risk-note { margin: 0; padding: 10px 15px; font-size: 13px; }
.duty-map :deep(.terrain-preview) { min-height: clamp(235px, 29cqi, 430px); }
.duty-regions { border-top: 1px solid var(--duty-border); padding: 0 14px 4px; }
.duty-regions summary { padding: 10px 0; cursor: pointer; font-weight: 600; color: var(--aeg-color-text); }
.duty-regions summary span { margin-inline-start: 8px; font-size: 12px; font-weight: 400; }
.duty-regions ul { padding: 0; margin: 0 0 8px; list-style: none; display: grid; gap: 4px; }
.duty-regions button {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; padding: 7px 8px;
  width: 100%; min-height: 39px; border: 1px solid transparent; border-radius: 7px;
  background: var(--duty-inset); color: var(--aeg-color-text); text-align: left; cursor: pointer;
}
.duty-regions button:is(:hover, [aria-pressed='true']) { border-color: var(--aeg-color-brand); }
.duty-regions__level { margin-inline-start: auto; font-weight: 650; }
.duty-monitor { scroll-margin-top: 12px; }
.duty-risk-map { scroll-margin-top: 8px; }
.duty-panel { animation: aegis-rise-in var(--aeg-motion-slow) ease-out backwards; }
@media (prefers-reduced-motion: reduce) {
  .duty-panel { animation: none; }
}
.duty-risk-map__body {
  height: clamp(580px, 78svh, 820px);
  border-top: 1px solid var(--duty-border);
  background: var(--duty-inset);
}
.duty-map-expand {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding-inline: 9px;
  border: 1px solid var(--duty-border);
  border-radius: var(--aeg-radius-md);
  color: var(--aeg-color-text-secondary);
  text-decoration: none;
}
.duty-map-expand:hover { color: var(--aeg-color-text); border-color: var(--aeg-color-brand); }
.duty-map-loading { margin: 0; padding: 16px; color: var(--aeg-color-text-secondary); }
@container dashboard (max-width: 880px) {
  .duty-grid { grid-template-columns: minmax(0, 1fr); }
  .duty-map :deep(.terrain-preview) { min-height: clamp(210px, 46cqi, 360px); }
}
@container dashboard (max-width: 490px) {
  .dashboard { gap: 10px; }
  .duty-counter { padding: 8px; gap: 6px; }
  .duty-counter__icon { flex-basis: 26px; height: 26px; }
  .duty-counter__label { font-size: 12px; }
  .duty-heading :deep(.page-head__actions) { gap: 6px; }
  .duty-risk-map__body { height: clamp(535px, 75svh, 660px); }
}
</style>

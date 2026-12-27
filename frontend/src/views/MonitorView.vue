<script setup lang="ts">
import {
  Alert as AAlert,
  Button as AButton,
  Card as ACard,
  Modal as AModal,
  Pagination as APagination,
  Select as ASelect,
  SelectOption as ASelectOption,
  Table as ATable,
  Tag as ATag,
} from 'ant-design-vue'
import { vGlide } from '@/utils/tabGlide'
import {
  AreaChartOutlined, ArrowRightOutlined, BarChartOutlined, CheckCircleOutlined, ClockCircleOutlined,
  DatabaseOutlined, ExperimentOutlined, InfoCircleOutlined, LineChartOutlined, PlayCircleOutlined,
  ReloadOutlined, SettingOutlined, SlidersOutlined, ThunderboltOutlined,
} from '@ant-design/icons-vue'
import { useMediaQuery } from '@vueuse/core'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import api, { ApiError, type TelemetryQuery } from '@/api/client'
import { fetchIntegrations, IntegrationsApiError } from '@/api/integrations'
import { serviceToken } from '@/api/serviceToken'
import type { DrillResponse, TelemetryReading } from '@/api/types'
import mapApi, { normalizeAnchors } from '@/api/map'
import EChart from '@/components/EChart.vue'
import PageHero from '@/components/PageHero.vue'
import DataWorkspaceHeader from '@/components/DataWorkspaceHeader.vue'
import FreshnessBar from '@/components/FreshnessBar.vue'
import ReportForm from '@/components/reports/ReportForm.vue'
import ServiceTokenBar from '@/components/ServiceTokenBar.vue'
import SystemTerminal from '@/components/SystemTerminal.vue'
import type { ChartOption } from '@/components/echarts'
import { echarts } from '@/components/echarts'
import { colorSlots } from '@/theme/tokens'
import { useTheme } from '@/theme/useTheme'
import { formatOperatingTime, operatingClock } from '@/utils/clock'
import { ingestLatencyLabel } from '@/utils/ingestLatency'

const REFRESH_MS = 15_000
const WINDOW_LIMIT = 2_000
const PAGE_SIZE = 10
const props = defineProps<{ embedded?: boolean; regionCode?: string; refreshKey?: number }>()
const emit = defineEmits<{ 'update:regionCode': [value: string] }>()
const narrow = useMediaQuery('(max-width: 720px)')
const compact = computed(() => props.embedded || narrow.value)
const route = useRoute()
const drillView = computed(() => !props.embedded && route?.hash === '#drill')

const readings = ref<TelemetryReading[]>([])
const ownRegion = ref('')
const region = computed({
  get: () => props.embedded ? props.regionCode ?? '' : ownRegion.value,
  set: (value: string) => {
    if (props.embedded) emit('update:regionCode', value)
    else ownRegion.value = value
  },
})
const metric = ref<string>('rain_10min')
const loading = ref(false)
const loadError = ref('')
/** 最近一次**成功**取遥测的时刻（UTC ISO）；null = 还没取到过。 */
const fetchedAt = ref<string | null>(null)
const drillScenarios = {
  surge: { title: '雨强激增', description: '降雨快速增强，观察规则触发后的研判与预警。', icon: ThunderboltOutlined, bars: [14, 21, 18, 36, 58, 73, 91, 100] },
  normal: { title: '正常背景', description: '降雨维持在常规水平，观察日常雨情的研判结果。', icon: LineChartOutlined, bars: [29, 38, 32, 41, 34, 40, 31, 35] },
} as const
type DrillScenario = keyof typeof drillScenarios
type SimulatorStatus = 'checking' | 'ready' | 'disabled' | 'unknown' | 'auth'
const scenario = ref<DrillScenario>('surge')
const simulatorStatus = ref<SimulatorStatus>('checking')
const drilling = ref(false)
const drillResult = ref<{ scenario: DrillScenario; response: DrillResponse; finishedAt: string } | null>(null)
const drillError = ref('')
const drillReceipt = ref<HTMLElement | null>(null)
const drillAccess = ref<HTMLDetailsElement | null>(null)
let simulatorRequest = 0
const simulatorLabel = computed(() => ({
  checking: '正在检查模拟器', ready: '模拟器已就绪', disabled: '模拟器未启用', unknown: '模拟器状态待确认', auth: '需要服务令牌',
})[simulatorStatus.value])
const drillBlocked = computed(() => drilling.value || (simulatorStatus.value !== 'ready' && simulatorStatus.value !== 'unknown'))
const drillCounts = computed(() => {
  const result = drilling.value ? null : drillResult.value?.response
  return [
    { label: '模拟读数', value: result?.ingest.readings, unit: '条' },
    { label: '覆盖区域', value: result ? (result.regions ?? result.chains.length) : undefined, unit: '个' },
    { label: '形成研判', value: result?.chains.filter((chain) => chain.acted).length, unit: '条' },
    { label: '生成预警', value: result?.chains.filter((chain) => Boolean(chain.warning_id)).length, unit: '条' },
  ]
})
const drillFailures = computed(() => drillResult.value?.response.chains.filter((chain) => chain.ok === false).length ?? 0)
/** 因子引擎的异构第二意见（阶段 19 / P3）：只作交叉参考，显示时必须标明"不是结论"。 */
function secondOpinionOf(chain: { stage_notes?: Record<string, unknown> }) {
  const note = chain.stage_notes?.['assess.factor_risk'] as
    | {
        risk_level?: number
        confidence?: number
        is_mock?: boolean
        quantitative_gate?: { reasons?: string[] }
      }
    | undefined
  return note ?? null
}
const drillDegradations = computed(() => drillResult.value?.response.chains.filter((chain) => chain.degradations?.length).length ?? 0)
const drillResultTitle = computed(() => {
  if (!drillResult.value) return ''
  const name = drillScenarios[drillResult.value.scenario].title
  if (drillError.value) return `上次结果 · ${name}`
  return drillFailures.value ? `${name} · 有链路异常` : `${name}演练完成`
})
let timer: ReturnType<typeof setInterval> | null = null
/**
 * 下拉可选项的底仓：区域来自烘焙好的区域锚点清单（那是全量区域），指标来自一次不带筛选的取样。
 *
 * 为什么不能从"当前这批读数"里推：见 `load()` 的注释——窗口只有最新 2000 条，
 * 用它当清单等于"只列出窗口里恰好出现过的区域"，其余区域在页面上直接不存在。
 */
const catalog = ref<{ regions: string[]; metrics: string[] }>({ regions: [], metrics: [] })

const regions = computed(() => sortedUnion(catalog.value.regions, readings.value.map((r) => r.region_code), [region.value]))
const metrics = computed(() => sortedUnion(catalog.value.metrics, readings.value.map((r) => r.metric), [metric.value]))

function sortedUnion(...groups: string[][]): string[] {
  return [...new Set(groups.flat().filter((item) => item !== ''))].sort()
}
/**
 * 人工上报（批次 B5）：这条腿是"接入 ≤5min"的第四个真实入口，
 * 表单与回执都在 `components/reports/ReportForm.vue` 一处，监测页只负责开门。
 */
const reportOpen = ref(false)

/** 图卡配色跟着主题换：canvas 读不到 CSS 变量，取色必须从 theme/chart.ts 派生（见那边的说明）。 */
const { resolved: themeMode } = useTheme()
const chartSource = ref('')
function compareReading(a: TelemetryReading, b: TelemetryReading) {
  return Date.parse(a.observed_at) - Date.parse(b.observed_at) || Date.parse(a.ingested_at) - Date.parse(b.ingested_at)
}
function readingText(record: Pick<TelemetryReading, 'value' | 'unit' | 'quality_flag'>) {
  return record.quality_flag === 'missing' || record.value == null ? '—' : `${record.value} ${record.unit}`
}
const chartSources = computed(() => {
  const sources = new Map<string, { id: string; label: string; source: string; readings: TelemetryReading[] }>()
  for (const reading of readings.value) {
    const id = JSON.stringify([reading.region_code, reading.station_id, reading.unit, reading.source])
    let source = sources.get(id)
    if (!source) {
      source = {
        id, label: `${reading.station_id} · ${reading.region_code} · ${reading.unit}`,
        source: reading.source, readings: [],
      }
      sources.set(id, source)
    }
    source.readings.push(reading)
  }
  const list = [...sources.values()]
  for (const item of list) item.readings.sort(compareReading)
  return props.embedded
    ? list.sort((a, b) => compareReading(b.readings[b.readings.length - 1], a.readings[a.readings.length - 1]))
    : list
})
const activeSource = computed(() => chartSources.value.find((source) => source.id === chartSource.value) ?? chartSources.value[0])
const chartReadings = computed(() => activeSource.value?.readings ?? [])
const qualityLabels: Record<TelemetryReading['quality_flag'], string> = {
  ok: '有效', suspect: '可疑', missing: '缺测', drift: '漂移',
}
const metricLabels: Record<string, string> = {
  rain_10min: '10 分钟降雨', debris_level: '沟道泥位',
  precip_mm_h: '小时降水', rain_cumulative_24h: '24 小时降水',
}
const readingSources: Record<string, string> = {
  simulator: '模拟数据', mqtt: 'MQTT 遥测', weather_api: '气象接口',
  'mqtt:time-missing': '缺少时刻 · 暂用接收时间', 'mqtt:timezone-unknown': '观测时区待核实',
  precip_daily: '降水归档', precip_hourly: '降水归档',
}
const rowKey = (row: TelemetryReading) => JSON.stringify([row.station_id, row.metric, row.observed_at, row.ingested_at, row.source])

/**
 * 最新一条**有效**读数：画布上劣化读数本来就是断点，右上角这块只报能用的数；
 * 没有就写 `—`，不拿 0 或上一条 suspect 冒充。
 */
const latestOk = computed<TelemetryReading | null>(() => {
  let best: TelemetryReading | null = null
  for (const reading of chartReadings.value) {
    if (reading.quality_flag !== 'ok' || reading.value == null) continue
    if (!best || compareReading(reading, best) > 0) best = reading
  }
  return best
})

/** 只连接同一站点、区域及计量单位的读数。时间轴保留真实观测间隔。 */
const chartOption = computed<ChartOption>(() => {
  const dark = themeMode.value === 'dark'
  const colors = colorSlots[themeMode.value]
  const line = dark ? colors['chart-hero-line'] : colors.brand
  const axisText = colors['text-secondary']
  const samples = chartReadings.value
  const latest = latestOk.value
  const latestTime = latest ? Date.parse(latest.observed_at) : null
  return {
    // 标题由卡片头承担，画布里不再重复一行
    tooltip: {
      trigger: 'axis',
      axisPointer: {
        type: 'line',
        lineStyle: { color: line, type: 'dashed', width: 1 },
        label: { formatter: ({ value }: { value: number }) => formatOperatingTime(new Date(value).toISOString()) },
      },
    },
    grid: { left: 47, right: 16, top: 12, bottom: 35 },
    xAxis: {
      type: 'time',
      axisLine: { lineStyle: { color: colors['border-strong'] } },
      axisTick: { show: false },
      axisLabel: {
        color: axisText,
        fontSize: compact.value ? 10 : 12,
        hideOverlap: true,
        formatter: (value: number) => operatingClock(new Date(value).toISOString()),
      },
    },
    yAxis: {
      type: 'value',
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: axisText, fontSize: 12 },
      splitLine: { lineStyle: { color: dark ? colors['chart-hero-grid'] : colors['border-subtle'], type: 'dashed' } },
    },
    series: [
      {
        name: metricLabels[metric.value] ?? metric.value,
        type: 'line',
        smooth: true,
        showSymbol: samples.length < 60,
        // 窗口 2000 条压进 400px 宽会糊成一条白带：按像素做 LTTB 抽样，形状还在、线看得清
        sampling: 'lttb',
        symbolSize: 4,
        itemStyle: { color: line },
        lineStyle: { color: line, width: 1.55, shadowBlur: dark ? 5 : 0, shadowColor: colors['overview-accent'] },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: dark ? echarts.color.modifyAlpha(colors['overview-accent'], .56) : colors['brand-soft'] },
            { offset: 1, color: dark ? echarts.color.modifyAlpha(colors['overview-accent'], .1) : 'transparent' },
          ]),
        },
        data: samples.map((r) => [Date.parse(r.observed_at), r.quality_flag === 'ok' ? r.value : null] as const),
        connectNulls: false,
        markLine: latestTime === null ? undefined : {
          silent: true, symbol: 'none', label: { show: false },
          lineStyle: { type: 'dashed', color: line, width: 1.25, opacity: .72 },
          data: [{ xAxis: latestTime }],
        },
        markPoint: latestTime === null || !latest ? undefined : {
          silent: true, symbol: 'circle', symbolSize: 9, label: { show: false },
          itemStyle: { color: line, borderColor: colors['overview-accent'], borderWidth: 1 },
          data: [{ coord: [latestTime, latest.value] }],
        },
      },
    ],
  }
})

const columns = [
  { title: '站点', dataIndex: 'station_id', key: 'station_id', width: '14%' },
  { title: '区域', dataIndex: 'region_code', key: 'region_code', width: '9%' },
  { title: '指标', dataIndex: 'metric', key: 'metric', width: '12%' },
  { title: '数值', key: 'value', width: '12%' },
  { title: '质量', dataIndex: 'quality_flag', key: 'quality_flag', width: '8%' },
  { title: '观测时间（UTC+8，最新在上）', dataIndex: 'observed_at', key: 'observed_at', width: '25%' },
  { title: '接入时延', key: 'latency', width: '20%' },
]

/**
 * 表格单独排一份最新在上：接口给的是旧→新（500 条窗口），照原样摆进每页 10 条的台账，
 * 第一页就是最旧的 10 条，刚进来的那条要翻到第 49 页——这张页的标题是"实时监测"。
 * 时序图反过来读会错（左到右就该是旧到新），所以图表仍用 `readings` 原序。
 */
const ledgerReadings = computed<TelemetryReading[]>(() =>
  [...readings.value].sort((a, b) => compareReading(b, a)),
)

/**
 * 取数。区域与指标**都作为查询参数发给后端**（`/api/v1/telemetry` 收 `region_code`/`metric`，
 * 一张图页一直是这么用的），不再"取最新 2000 条再本地挑"。
 *
 * 本地过滤的真机后果：台账里 50,000 条读数，窗口只装得下最新 2,000 条，
 * 而窗口里只出现过 3 个区域（`540121/540221/540321`）——其余区域的下拉项根本不存在，
 * 选不到也就看不到，页面表现成"这个区域没有遥测"。同一时刻后端按区域查能填满 2,000 条。
 */
let requestToken = 0

function telemetryWindow(): TelemetryQuery {
  return props.embedded ? { limit: WINDOW_LIMIT, field_only: true } : { limit: WINDOW_LIMIT }
}

async function load(): Promise<void> {
  const token = ++requestToken
  loading.value = true
  try {
    const query = telemetryWindow()
    if (region.value !== '') query.region_code = region.value
    if (metric.value !== '') query.metric = metric.value
    const data = await api.telemetry(query)
    // 迟到的旧响应不许盖掉新筛选的结果：连点两个区域时，前一个更慢回来是常态而不是意外
    if (token !== requestToken) return
    readings.value = data.items
    // 只有真取到数那一刻才算"更新于"；失败路径不动它，让"多旧"继续长大
    fetchedAt.value = new Date().toISOString()
    loadError.value = ''
  } catch (error) {
    if (token !== requestToken) return
    loadError.value = error instanceof Error ? error.message : '网络请求未完成'
  } finally {
    if (token === requestToken) loading.value = false
  }
}

/** 下拉底仓：锚点清单给全量区域，一次不筛的取样给指标名。任一失败都退回"至少还能用读数推"。 */
async function loadCatalog(): Promise<void> {
  const [anchors, sample] = await Promise.allSettled([mapApi.regionAnchors(), api.telemetry(telemetryWindow())])
  const anchorList = anchors.status === 'fulfilled' ? normalizeAnchors(anchors.value) : []
  const sampleList = sample.status === 'fulfilled' ? sample.value.items : []
  catalog.value = {
    regions: sortedUnion(anchorList.map((item) => item.code), sampleList.map((r) => r.region_code)),
    metrics: sortedUnion(sampleList.map((r) => r.metric)),
  }
  if (props.embedded && metric.value === 'rain_10min' && catalog.value.metrics.length
      && !catalog.value.metrics.includes('rain_10min')) {
    const latest = sampleList.reduce((best, reading) => compareReading(reading, best) > 0 ? reading : best)
    metric.value = latest.metric
  }
}

async function checkSimulator(): Promise<void> {
  const request = ++simulatorRequest
  simulatorStatus.value = 'checking'
  try {
    const { items } = await fetchIntegrations()
    if (request !== simulatorRequest) return
    const simulator = items.find((item) => item.name === 'simulator')
    simulatorStatus.value = simulator ? (simulator.enabled ? 'ready' : 'disabled') : 'unknown'
  } catch (error) {
    if (request === simulatorRequest) simulatorStatus.value = error instanceof IntegrationsApiError && error.status === 401 ? 'auth' : 'unknown'
  }
}

function openDrillAccess(): void {
  if (!drillAccess.value) return
  drillAccess.value.open = true
  drillAccess.value.querySelector('input')?.focus()
}

async function revealDrillReceipt(): Promise<void> {
  await nextTick()
  if (drillView.value) drillReceipt.value?.scrollIntoView?.({ block: 'nearest' })
}

async function drill(): Promise<void> {
  if (drillBlocked.value) return
  const selected = scenario.value
  drilling.value = true
  drillError.value = ''
  if (compact.value) void revealDrillReceipt()
  try {
    const response = await api.drill({ scenario: selected, ticks: 1 })
    if (simulatorStatus.value === 'unknown') simulatorStatus.value = 'ready'
    drillResult.value = { scenario: selected, response, finishedAt: new Date().toISOString() }
    if (!drillView.value) void load()
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.status === 401) simulatorStatus.value = 'auth'
      if (error.status === 503 && error.message.includes('模拟器未启用')) simulatorStatus.value = 'disabled'
    }
    if (error instanceof ApiError && error.status === 0) {
      drillError.value = '未收到演练回执。平台可能仍在处理，可先到监测数据或告警台账查看。'
    } else {
      drillError.value = error instanceof ApiError ? error.message : '演练请求未完成，请检查连接。'
    }
  } finally {
    drilling.value = false
    await revealDrillReceipt()
  }
}

function latencyOf(row: TelemetryReading): string {
  return ingestLatencyLabel(row)
}

/**
 * 页码归自己管：换筛选条件就回第 1 页。
 *
 * antd 的表格在数据换一批时**不会**把 `current` 拉回来：先翻到第 200 页
 * （每个区域都有 2,000 条读数，今天真的存在第 200 页），再把指标换成一个只有
 * 几十条的，`current` 仍是 200 而新数据只有 4 页——表格里一行都没有，
 * 页面上也没有任何一句"你现在在第 200 页，这个筛选下只有 4 页"。
 * 值班员看到的就是"这个区域这个指标没数据"，而事实是筛完的页码还留在原地。
 */
const tablePage = ref(1)
const tablePagination = computed(() => ({
  current: tablePage.value, pageSize: PAGE_SIZE, showSizeChanger: false, showLessItems: true,
}))
const mobileReadings = computed(() => ledgerReadings.value.slice((tablePage.value - 1) * PAGE_SIZE, tablePage.value * PAGE_SIZE))

function onTableChange(pagination: { current?: number }): void {
  tablePage.value = pagination.current ?? 1
}

/** 筛选条件是查询参数而不是本地过滤器：改了就得重取，否则界面显示的仍是上一个区域的数。 */
watch([region, metric], () => {
  tablePage.value = 1
  readings.value = []
  chartSource.value = ''
  fetchedAt.value = null
  loadError.value = ''
  void load()
})
watch(ledgerReadings, (rows) => {
  tablePage.value = Math.min(tablePage.value, Math.max(1, Math.ceil(rows.length / PAGE_SIZE)))
})

function loadTelemetry(): void {
  void loadCatalog()
  void load()
}
watch(drillView, (active) => {
  if (active) void checkSimulator()
  else loadTelemetry()
})
watch(serviceToken, () => { if (drillView.value) void checkSimulator() })
watch(() => props.refreshKey, () => { if (!drillView.value) void load() })

onMounted(() => {
  if (drillView.value) void checkSimulator()
  else loadTelemetry()
  // 这是盯实时遥测的页面，只取一次数就等于把"最新读数"冻在打开那一刻：
  // 演练发完，表里还是旧数据，而页面标题写着"最新"。与态势总览同一口径——
  // 15 秒一轮，页签切到后台就不打接口，卸载停表。
  timer = setInterval(() => {
    if (document.visibilityState !== 'visible' || loading.value || drillView.value) return
    void load()
  }, REFRESH_MS)
})

onBeforeUnmount(() => {
  requestToken++
  simulatorRequest++
  if (timer !== null) clearInterval(timer)
  timer = null
})
</script>

<template>
  <div class="monitor-page" :class="{ 'data-workspace-content': !drillView, 'is-monitor-embedded': embedded }">
    <PageHero
      v-if="drillView"
      class="drill-hero"
      surface
      hide-ridge
      title="处置演练"
      badge="模拟数据"
      caption="用雨情场景检验处置链，查看这一轮的研判与预警。"
    >
      <template #heading-icon>
        <span class="drill-hero__icon"><ExperimentOutlined aria-hidden="true" /></span>
      </template>
      <template #actions>
        <span class="drill-status" :data-status="simulatorStatus" role="status" data-testid="drill-simulator-status">
          {{ simulatorLabel }}
        </span>
        <button
          type="button"
          class="drill-icon-button"
          aria-label="刷新模拟器状态"
          title="刷新模拟器状态"
          :disabled="simulatorStatus === 'checking' || drilling"
          @click="checkSimulator"
        ><ReloadOutlined aria-hidden="true" /></button>
      </template>
    </PageHero>
    <DataWorkspaceHeader
      v-else-if="!embedded"
      class="monitor-heading"
      title="监测数据"
      badge="实时监测"
      caption="查看站点读数与接入质量，或提交现场险情。"
    >
      <template #icon><AreaChartOutlined /></template>
      <template #actions>
        <a-button class="monitor-report" type="primary" data-testid="open-report" @click="reportOpen = true">人工上报</a-button>
      </template>
    </DataWorkspaceHeader>

    <a-card v-if="!drillView" class="monitor-card data-workspace-panel monitor-filter" size="small">
      <template #title>
        <h2 :id="embedded ? 'overview-monitor-title' : undefined" class="monitor-card__title">
          <AreaChartOutlined v-if="embedded" aria-hidden="true" />
          <SlidersOutlined v-else aria-hidden="true" />
          {{ embedded ? '现场监测' : '数据筛选' }}
        </h2>
      </template>
      <template v-if="embedded" #extra>
        <a-button size="small" data-testid="open-report" @click="reportOpen = true">人工上报</a-button>
        <slot name="monitor-actions" />
      </template>
      <div class="ops-filters">
        <div class="ops-filters__field">
          <span>监测区域</span>
          <a-select v-model:value="region" show-search aria-label="监测区域">
            <a-select-option value="">全部区域</a-select-option>
            <a-select-option v-for="code in regions" :key="code" :value="code">{{ code }}</a-select-option>
          </a-select>
        </div>
        <div class="ops-filters__field">
          <span>监测指标</span>
          <a-select v-model:value="metric" aria-label="监测指标">
            <a-select-option v-for="name in metrics" :key="name" :value="name">{{ metricLabels[name] ?? name }}</a-select-option>
          </a-select>
        </div>
        <a-button v-if="!embedded" class="monitor-refresh" :loading="loading" @click="load">
          <template #icon><ReloadOutlined aria-hidden="true" /></template>
          刷新
        </a-button>
      </div>
      <FreshnessBar
        :fetched-at="fetchedAt"
        :stacked="compact"
        :label="`${fetchedAt ? '已读取 ' + readings.length + ' 条 · ' : ''}每 ${REFRESH_MS / 1000} 秒刷新`"
        :interval-ms="REFRESH_MS"
        class="monitor-freshness"
      />
      <a-alert
        v-if="loadError"
        type="error"
        show-icon
        data-testid="monitor-load-error"
        :message="`读取遥测失败：${loadError}${readings.length ? '。当前显示上次成功读取的数据' : ''}`"
      />
    </a-card>

    <div v-if="!drillView" class="monitor-grid">
        <a-card
          class="monitor-card data-workspace-panel monitor-trend"
          size="small"
        >
          <template #title>
            <h2 class="monitor-card__title"><BarChartOutlined aria-hidden="true" />站点读数趋势</h2>
          </template>
          <template #extra>
            <div v-if="activeSource" class="chart-latest">
              <span v-if="embedded" class="chart-latest__label">最新有效读数</span>
              <span class="chart-latest__value">
                {{ latestOk?.value?.toFixed(2) ?? '—'
                }}<span class="chart-latest__unit">{{ latestOk?.unit ?? '' }}</span>
              </span>
              <time v-if="latestOk" class="chart-latest__time" :datetime="latestOk.observed_at">
                {{ embedded ? formatOperatingTime(latestOk.observed_at) : operatingClock(latestOk.observed_at) }}
              </time>
              <span v-else class="chart-latest__time">尚无有效读数</span>
            </div>
          </template>
          <div v-if="activeSource" class="chart-source">
            <a-select :value="activeSource.id" aria-label="曲线站点" @update:value="chartSource = String($event)">
              <a-select-option v-for="source in chartSources" :key="source.id" :value="source.id">
                {{ source.label }}<template v-if="source.source"> · {{ readingSources[source.source] ?? source.source }}</template>
              </a-select-option>
            </a-select>
            <span v-if="activeSource.source" class="monitor-origin"
              :class="{ 'is-simulated': activeSource.source === 'simulator' }">
              {{ readingSources[activeSource.source] ?? activeSource.source }}
            </span>
            <p>无效读数在曲线上留空。时间为 UTC+8。</p>
          </div>
          <EChart
            v-if="activeSource"
            :option="chartOption"
            :height="embedded ? '180px' : compact ? '225px' : '247px'"
            role="img"
            aria-label="所选站点读数趋势，详细观测值见遥测记录"
          />
          <div v-else class="empty-hero">
            <span class="empty-hero__icon"><AreaChartOutlined aria-hidden="true" /></span>
            <div>
              <p class="empty-hero__title">{{ loading ? '正在读取监测数据' : loadError ? '暂时无法读取趋势' : '当前筛选没有站点读数' }}</p>
              <p v-if="!loading && !loadError" class="empty-hero__desc">可更换监测区域或指标。</p>
              <RouterLink v-if="embedded && !loading" class="empty-hero__action" :to="{ path: '/data-processing', query: { view: 'live' } }">
                查看数据摄取批次 <ArrowRightOutlined aria-hidden="true" />
              </RouterLink>
            </div>
          </div>
        </a-card>
        <component :is="embedded ? 'details' : 'div'" class="monitor-ledger-wrap">
        <summary v-if="embedded">遥测明细 <span>{{ readings.length }} 条</span></summary>
        <a-card class="monitor-card data-workspace-panel monitor-ledger" size="small">
          <template v-if="!embedded" #title>
            <h2 class="monitor-card__title"><DatabaseOutlined aria-hidden="true" />遥测记录</h2>
          </template>
          <div v-if="compact" :aria-busy="loading">
            <ul v-if="mobileReadings.length" class="ops-list">
              <li v-for="record in mobileReadings" :key="rowKey(record)" class="ops-record">
                <div class="ops-record__head">
                  <span>{{ readingText(record) }}</span>
                  <a-tag :color="record.quality_flag === 'ok' ? 'green' : 'orange'">{{ qualityLabels[record.quality_flag] }}</a-tag>
                </div>
                <div class="ops-record__meta">
                  <span>{{ record.station_id }} · {{ record.region_code }}</span>
                  <time :datetime="record.observed_at">{{ formatOperatingTime(record.observed_at) }}（UTC+8）</time>
                  <span>接入 {{ latencyOf(record) }}</span>
                </div>
              </li>
            </ul>
            <a-pagination
              v-if="ledgerReadings.length > PAGE_SIZE"
              class="mobile-pagination"
              v-model:current="tablePage"
              :total="ledgerReadings.length"
              :page-size="PAGE_SIZE"
              :show-size-changer="false"
              simple
            />
            <p v-if="!mobileReadings.length" class="ops-record">
              {{ loading ? '正在读取记录…' : loadError ? '读取失败，可在上方重试。' : '当前筛选无遥测记录。' }}
            </p>
          </div>
          <div v-else class="monitor-table" :aria-busy="loading">
            <a-table
              :columns="columns"
              :data-source="ledgerReadings"
              :pagination="tablePagination"
              :row-key="rowKey"
              size="small"
              @change="onTableChange"
            >
            <template #emptyText>
              <!-- 空态不能只说"暂无数据"：这一页的读数要么来自演练、要么来自真实上报，
                   值班员站在这儿想知道的是"那我做什么才会有数"。 -->
              <div class="empty-hero">
                <span class="empty-hero__icon"><DatabaseOutlined aria-hidden="true" /></span>
                <div>
                  <p class="empty-hero__title">{{ loading ? '正在读取记录' : loadError ? '暂时无法读取记录' : '这个筛选下没有遥测读数' }}</p>
                  <p v-if="!loading && !loadError" class="empty-hero__desc">可更换区域或指标。</p>
                </div>
              </div>
            </template>
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'value'">
                {{ readingText(record as TelemetryReading) }}
              </template>
              <template v-else-if="column.key === 'quality_flag'">
                <a-tag :color="record.quality_flag === 'ok' ? 'green' : 'orange'">{{ qualityLabels[record.quality_flag as TelemetryReading['quality_flag']] }}</a-tag>
              </template>
              <template v-else-if="column.key === 'metric'">{{ metricLabels[record.metric] ?? record.metric }}</template>
              <template v-else-if="column.key === 'latency'">
                {{ latencyOf(record as TelemetryReading) }}
              </template>
              <template v-else-if="column.key === 'observed_at'">
                {{ formatOperatingTime(record.observed_at) }}
              </template>
            </template>
            </a-table>
          </div>
        </a-card>
        </component>
    </div>

    <div v-else class="drill-workspace" data-testid="drill-workspace">
      <section class="drill-panel drill-setup" aria-labelledby="drill-setup-title">
        <h2 id="drill-setup-title">选择雨情</h2>
        <fieldset v-glide class="drill-scenarios" aria-labelledby="drill-setup-title" :disabled="drilling">
          <label v-for="(item, key) in drillScenarios" :key="key" class="drill-scenario" :class="[`is-${key}`, { 'is-selected': scenario === key }]">
            <input v-model="scenario" class="drill-scenario__radio" type="radio" name="drill-scenario" :value="key" :data-testid="`drill-${key}`" :aria-labelledby="`drill-${key}-title`" :aria-describedby="`drill-${key}-description`" />
            <span class="drill-scenario__top" aria-hidden="true">
              <span class="drill-scenario__icon"><component :is="item.icon" /></span>
              <span class="drill-scenario__indicator"><CheckCircleOutlined v-if="scenario === key" /></span>
            </span>
            <span :id="`drill-${key}-title`" class="drill-scenario__title">{{ item.title }}</span>
            <span :id="`drill-${key}-description`" class="drill-scenario__description">{{ item.description }}</span>
            <span class="drill-profile" aria-hidden="true">
              <i v-for="(height, index) in item.bars" :key="index" :style="{ '--bar-height': `${height}%` }" />
            </span>
            <span class="drill-scenario__hint">雨强变化示意</span>
          </label>
        </fieldset>

        <div class="drill-start">
          <div class="drill-start__copy">
            <p class="drill-start__note">
              <InfoCircleOutlined aria-hidden="true" />
              <span>每次演练使用独立生成的模拟读数，结果保留演练标记。</span>
            </p>
            <p v-if="simulatorStatus === 'auth'" id="drill-start-blocker" class="drill-notice" role="status">
              校验服务令牌后即可启动。
              <button class="drill-inline-button" type="button" @click="openDrillAccess">配置令牌</button>
            </p>
            <p v-else-if="simulatorStatus === 'disabled'" id="drill-start-blocker" class="drill-notice" data-testid="drill-unavailable" role="status">
              当前部署关闭了模拟器。可以前往<RouterLink :to="{ name: 'data-processing', query: { dataset: 'precip-daily', panel: 'runs' } }">数据处理</RouterLink>回放历史降水。
            </p>
          </div>
          <a-button
            type="primary"
            class="drill-start__button"
            :loading="drilling"
            :disabled="drillBlocked"
            :aria-describedby="simulatorStatus === 'auth' || simulatorStatus === 'disabled' ? 'drill-start-blocker' : undefined"
            data-testid="drill-start"
            @click="drill"
          >
            <template #icon><PlayCircleOutlined aria-hidden="true" /></template>
            {{ drilling ? '演练进行中' : '开始演练' }}
          </a-button>
        </div>
      </section>

      <section ref="drillReceipt" class="drill-panel drill-receipt" aria-labelledby="drill-receipt-title">
        <div class="drill-receipt__heading">
          <h2 id="drill-receipt-title">演练回执</h2>
          <time v-if="drillResult && !drilling" class="drill-receipt__time" :datetime="drillResult.finishedAt" :title="`${formatOperatingTime(drillResult.finishedAt)}（UTC+8）`">{{ operatingClock(drillResult.finishedAt) }}</time>
        </div>
        <div v-if="drilling" class="drill-receipt__state" role="status">
          <ClockCircleOutlined aria-hidden="true" /><div><strong>正在运行「{{ drillScenarios[scenario].title }}」</strong><p>正在等待平台返回本轮结果。</p></div>
        </div>
        <div v-else-if="drillError" class="drill-receipt__state is-error" role="alert" data-testid="drill-error">
          <InfoCircleOutlined aria-hidden="true" /><div><strong>本轮未拿到结果</strong><p>{{ drillError }}</p></div>
        </div>
        <div :data-testid="drillResult && !drilling ? 'drill-result' : undefined">
          <div v-if="drillResult && !drilling" class="drill-receipt__state" :class="{ 'has-issue': drillFailures || drillDegradations }" role="status">
            <component :is="drillFailures || drillDegradations ? InfoCircleOutlined : CheckCircleOutlined" aria-hidden="true" />
            <div>
              <strong>{{ drillResultTitle }}</strong>
              <p v-if="drillFailures || drillDegradations">{{ drillFailures }} 条链路异常 · {{ drillDegradations }} 条链路降级</p>
              <p v-else-if="drillResult.response.note">{{ drillResult.response.note }}</p>
            </div>
          </div>
          <div v-else-if="!drilling && !drillError" class="drill-receipt__state is-empty">
            <BarChartOutlined aria-hidden="true" /><div><strong>尚无演练结果</strong><p>启动演练后，平台回执会显示在这里。</p></div>
          </div>

          <dl class="drill-stats" :aria-busy="drilling">
            <div v-for="stat in drillCounts" :key="stat.label">
              <dt>{{ stat.label }}</dt>
              <dd v-if="stat.value !== undefined">{{ stat.value }} <span>{{ stat.unit }}</span></dd>
              <dd v-else aria-label="尚无结果">—</dd>
            </div>
          </dl>
        </div>
        <details v-if="drillResult?.response.chains.length && !drilling" class="drill-details">
          <summary>查看链路明细</summary>
          <ul>
            <li v-for="(chain, index) in drillResult.response.chains" :key="chain.trace_id ?? index">
              <div><strong>{{ chain.risk?.region_code ? `区域 ${chain.risk.region_code}` : `链路 ${index + 1}` }}</strong><span>{{ chain.ok === false ? '链路异常' : chain.warning_id ? '已生成预警' : chain.acted ? '已研判' : '未触发预警' }}</span></div>
              <p v-for="(text, noteIndex) in [...(chain.errors ?? []), ...(chain.degradations ?? [])]" :key="noteIndex">{{ text }}</p>
              <p v-if="secondOpinionOf(chain)" class="drill-details__second" data-testid="second-opinion">
                第二意见（{{ secondOpinionOf(chain)?.is_mock === false ? '非模拟' : '模拟/未标定' }}，<strong>不是结论</strong>）：
                等级 {{ secondOpinionOf(chain)?.risk_level }}，置信 {{ ((secondOpinionOf(chain)?.confidence ?? 0) * 100).toFixed(0) }}%
                <template v-if="secondOpinionOf(chain)?.quantitative_gate?.reasons?.length">
                  ｜定量闸门：{{ secondOpinionOf(chain)?.quantitative_gate?.reasons?.join('；') }}
                </template>
              </p>
              <p v-if="chain.trace_id" class="drill-details__id">{{ chain.trace_id }}</p>
              <RouterLink
                v-if="chain.risk?.region_code && /^[0-9]{6}$/.test(chain.risk.region_code)"
                :to="{ name: 'workflow', query: { mode: 'research', from: 'drill', region_code: chain.risk.region_code, hazard: chain.risk.hazard_type } }"
                data-testid="research-from-drill"
              >带入多智能体研究 →</RouterLink>
            </li>
          </ul>
        </details>
        <div v-if="(drillResult || drillError) && !drilling" class="drill-receipt__links">
          <RouterLink to="/dashboard#monitor">查看监测数据 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
          <RouterLink v-if="drillCounts[3]?.value || drillError" to="/warnings">查看告警台账 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
        </div>
      </section>

      <details ref="drillAccess" class="drill-access" :open="simulatorStatus === 'auth' || undefined">
        <summary><SettingOutlined aria-hidden="true" /> 服务访问设置</summary>
        <ServiceTokenBar />
      </details>
    </div>

    <div v-if="!drillView && !embedded" class="monitor-tools">
      <ServiceTokenBar />
      <SystemTerminal />
    </div>

    <a-modal v-model:open="reportOpen" title="人工上报（群防群治 / 巡查）" :footer="null" width="720px" data-testid="report-modal">
      <ReportForm :initial-region-code="region" />
    </a-modal>

  </div>
</template>

<style scoped>
.monitor-page {
  container: monitor / inline-size;
}
.monitor-ledger-wrap { min-width: 0; }
.is-monitor-embedded .monitor-grid { grid-template-columns: minmax(0, 1fr); gap: 0; margin: 0; }
.is-monitor-embedded .monitor-card.data-workspace-panel {
  border: 0; border-radius: 0; background: transparent; box-shadow: none;
}
.is-monitor-embedded .monitor-card.data-workspace-panel::before { display: none; }
.is-monitor-embedded .monitor-card :deep(.ant-card-head) { min-height: 42px; border-bottom: 0; padding-inline: 14px; }
.is-monitor-embedded .monitor-card :deep(.ant-card-body) { padding: 6px 14px 12px; }
.is-monitor-embedded .monitor-card__title { gap: 7px; font-size: 16px; }
.is-monitor-embedded .monitor-filter :deep(.ant-card-extra) { display: flex; align-items: center; gap: 6px; }
.is-monitor-embedded .monitor-filter :deep(.ant-card-head) { padding-top: 6px; }
.is-monitor-embedded .monitor-filter.data-workspace-panel { border-bottom: 1px solid var(--duty-border, var(--aeg-color-border)); }
.is-monitor-embedded .monitor-filter .ops-filters {
  width: 100%; min-width: 0; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px;
}
.is-monitor-embedded .chart-latest { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: flex-end; gap: 3px 5px; }
.chart-latest__label { font-size: 10px; color: var(--aeg-color-text-secondary); }
.is-monitor-embedded .chart-latest__time { flex-basis: 100%; font-size: 10px; text-align: right; }
.is-monitor-embedded .chart-source { margin-block: 4px 6px; }
.monitor-origin {
  justify-self: start;
  border-radius: 6px;
  padding: 2px 6px;
  color: var(--aeg-color-text-secondary);
  background: var(--duty-inset, var(--aeg-color-sunken));
  font-size: 11px;
}
.monitor-origin.is-simulated { color: var(--aeg-color-status-warning); }
.is-monitor-embedded .monitor-trend .empty-hero { min-height: 145px; }
.is-monitor-embedded .monitor-ledger-wrap { border-top: 1px solid var(--duty-border, var(--aeg-color-border)); }
.monitor-ledger-wrap summary { padding: 11px 14px; color: var(--aeg-color-text); font-weight: 600; cursor: pointer; }
.monitor-ledger-wrap summary > span { color: var(--aeg-color-text-secondary); font-size: 12px; font-weight: 400; margin-inline-start: 7px; }
.monitor-heading { margin-bottom: var(--data-gap); }
.monitor-heading .monitor-report { min-width: 113px; font-weight: var(--aeg-weight-bold); }
.monitor-grid {
  display: grid;
  grid-template-columns: minmax(0, 42fr) minmax(0, 57fr);
  gap: var(--data-column-gap);
  margin-block: var(--data-gap);
}
.monitor-refresh {
  justify-self: start;
}
.monitor-page .ops-filters {
  width: min(100%, 66%);
  min-width: min(780px, 100%);
  grid-template-columns: repeat(2, minmax(0, 1fr)) auto;
  gap: 10px 20px;
}
.monitor-page .ops-filters__field { gap: 3px; }
.monitor-freshness { margin-block: 11px 0; }
.monitor-tools {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  gap: 8px 16px;
}
.monitor-tools > :deep(section) { margin: 0; }
.monitor-tools > :deep(.tok) { padding-top: 3px; }
.monitor-tools :deep(.sys-term__chip) { min-height: 34px; }
.monitor-tools :deep(.sys-term__body) { width: min(460px, 50cqw); }
.monitor-card__title {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0;
  color: var(--aeg-color-text);
  font-size: clamp(18px, 1.4vw, 24px);
  font-weight: var(--aeg-weight-bold);
  line-height: 1.3;
}
.monitor-card__title :deep(.anticon) {
  color: var(--aeg-color-brand);
  font-size: 1.04em;
}
.drill-hero,
.drill-workspace {
  --drill-edge: var(--aeg-color-border);
  --drill-copy: var(--aeg-color-text-secondary);
  --drill-card: var(--aeg-color-overview-panel);
  --drill-inset: var(--aeg-color-sunken);
  --drill-panel: var(--aeg-color-card);
}
html[data-theme='dark'] .drill-hero,
html[data-theme='dark'] .drill-workspace {
  --drill-edge: color-mix(in srgb, var(--aeg-color-command-line) 86%, var(--aeg-color-text));
  --drill-copy: color-mix(in srgb, var(--aeg-color-text-secondary) 62%, var(--aeg-color-text));
  --drill-card: color-mix(in srgb, var(--aeg-color-command-raised) 90%, var(--aeg-color-text));
  --drill-inset: color-mix(in srgb, var(--aeg-color-overview-panel) 92%, var(--aeg-color-text));
  --drill-panel: color-mix(in srgb, var(--aeg-color-card) 60%, var(--aeg-color-command-panel));
}
.drill-hero {
  padding: clamp(14px, 2cqi, 24px);
  margin-bottom: var(--aeg-space-s3);
  border-color: var(--drill-edge);
  background: radial-gradient(ellipse at 0 0, var(--aeg-color-brand-soft), transparent 58%), var(--drill-panel);
}
.drill-hero__icon, .drill-scenario__icon {
  display: grid;
  flex: none;
  width: 40px;
  height: 40px;
  place-items: center;
  border: 1px solid var(--drill-edge);
  border-radius: 13px;
  background: var(--drill-inset);
  color: var(--aeg-color-overview-accent);
  font-size: 20px;
}
.drill-hero :deep(.page-head__caption) { color: var(--drill-copy); }
.drill-hero :deep(.page-head__actions) { flex: 0 1 auto; margin-inline-start: auto; }
.drill-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-pill);
  background: var(--drill-inset);
  color: var(--drill-copy);
  font-size: var(--aeg-font-sm);
}
.drill-status::before {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aeg-color-status-info);
  content: '';
}
.drill-status[data-status='ready']::before { background: var(--aeg-color-status-success); }
.drill-status:is([data-status='disabled'], [data-status='auth'])::before { background: var(--aeg-color-status-warning); }
.drill-icon-button {
  display: grid;
  width: 36px;
  height: 36px;
  place-items: center;
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--drill-inset);
  color: var(--aeg-color-text);
  cursor: pointer;
}
.drill-icon-button:disabled { opacity: .6; cursor: default; }
.drill-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1.85fr) minmax(290px, 1fr);
  align-items: start;
  gap: var(--aeg-space-s3);
}
.drill-panel {
  min-width: 0;
  padding: clamp(14px, 2cqi, 24px);
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-xl);
  background: var(--drill-panel);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), var(--aeg-shadow-sm);
}
.drill-panel h2 {
  margin: 0;
  color: var(--aeg-color-text);
  font-size: clamp(18px, 1.55cqi, 22px);
  line-height: 1.4;
}
.drill-scenarios {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s3);
  min-inline-size: 0;
  margin: var(--aeg-space-s3) 0 0;
  padding: 0;
  border: 0;
}
.drill-scenario {
  --profile-accent: var(--aeg-color-overview-accent);
  position: relative;
  display: grid;
  grid-template-rows: auto auto 1fr auto auto;
  gap: var(--aeg-space-s2);
  padding: clamp(12px, 1.35cqi, 18px);
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-lg);
  background: linear-gradient(145deg, var(--drill-card), var(--drill-inset));
  color: var(--aeg-color-text);
  cursor: pointer;
  transition: border-color var(--aeg-motion-base), box-shadow var(--aeg-motion-base);
}
.drill-scenario.is-surge { --profile-accent: var(--aeg-color-status-warning); }
.drill-scenario:is(:hover, .is-selected) { border-color: var(--aeg-color-overview-accent); }
.drill-scenario.is-selected { box-shadow: inset 0 0 0 1px var(--aeg-color-overview-accent); }
.drill-scenario:has(:focus-visible) { outline: 2px solid var(--aeg-color-overview-accent); outline-offset: 3px; }
.drill-scenarios:disabled .drill-scenario { cursor: wait; }
.drill-scenario__radio {
  position: absolute;
  inline-size: 1px;
  block-size: 1px;
  opacity: 0;
}
.drill-scenario__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.drill-scenario__icon {
  border-color: color-mix(in srgb, var(--profile-accent) 45%, var(--drill-edge));
  background: color-mix(in srgb, var(--profile-accent) 12%, var(--drill-inset));
  color: var(--profile-accent);
}
.drill-scenario__indicator {
  display: grid;
  width: 20px;
  height: 20px;
  place-items: center;
  border: 1px solid var(--drill-edge);
  border-radius: 50%;
  color: var(--aeg-color-overview-accent);
  font-size: 19px;
}
.drill-scenario.is-selected .drill-scenario__indicator { border-color: transparent; }
.drill-scenario__title { font-size: clamp(17px, 1.4cqi, 21px); font-weight: var(--aeg-weight-bold); }
.drill-scenario__description, .drill-start__note { color: var(--drill-copy); font-size: var(--aeg-font-base); line-height: 1.5; }
.drill-profile {
  display: grid;
  grid-template-columns: repeat(8, minmax(0, 1fr));
  align-items: end;
  gap: 5px;
  height: 64px;
  padding: 7px 8px 0;
  border-bottom: 1px solid var(--drill-edge);
  background: repeating-linear-gradient(0deg, transparent 0 14px, var(--drill-edge) 15px, transparent 16px);
}
.drill-profile i {
  height: var(--bar-height);
  border-radius: 4px 4px 0 0;
  background: linear-gradient(180deg, var(--profile-accent), color-mix(in srgb, var(--profile-accent) 30%, var(--drill-card)));
}
.drill-scenario__hint, .drill-receipt__time { color: var(--drill-copy); font-size: var(--aeg-font-sm); }
.drill-start {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aeg-space-s3);
  margin-top: var(--aeg-space-s4);
  padding-top: var(--aeg-space-s3);
  border-top: 1px solid var(--drill-edge);
}
.drill-start__note { display: flex; align-items: baseline; gap: 7px; margin: 0; }
.drill-start__note :deep(.anticon) { flex: none; color: var(--aeg-color-overview-accent); }
.drill-start__button {
  flex: none;
  min-height: 42px;
  padding-inline: 18px;
  border-radius: var(--aeg-radius-md);
  font-weight: var(--aeg-weight-semibold);
}
.drill-start__button:not(:disabled) {
  border-color: var(--aeg-color-masthead-tab);
  background: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
}
.drill-start__button:not(:disabled):hover { filter: brightness(1.1); }
.drill-notice {
  margin: var(--aeg-space-s2) 0 0;
  color: var(--aeg-tag-orange-text);
  font-size: var(--aeg-font-sm);
}
.drill-inline-button {
  padding: 4px;
  border: 0;
  background: transparent;
  color: var(--aeg-color-overview-accent);
  text-decoration: underline;
  cursor: pointer;
}
.drill-receipt__heading, .drill-details li > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aeg-space-s2);
}
.drill-receipt__time { font-variant-numeric: tabular-nums; }
.drill-receipt__state {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-top: var(--aeg-space-s3);
  padding: 12px;
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--drill-inset);
  color: var(--aeg-color-text);
}
.drill-receipt__state :deep(.anticon) { margin-top: 2px; color: var(--aeg-color-overview-accent); font-size: 16px; }
.drill-receipt__state.is-error :deep(.anticon) { color: var(--aeg-color-status-danger); }
.drill-receipt__state.has-issue :deep(.anticon) { color: var(--aeg-color-status-warning); }
.drill-receipt__state p { margin: 3px 0 0; color: var(--drill-copy); overflow-wrap: anywhere; }
.drill-stats {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s2);
  margin: var(--aeg-space-s3) 0 0;
}
.drill-stats > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px;
  border: 1px solid var(--drill-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--drill-card);
}
.drill-stats dt { color: var(--drill-copy); font-size: var(--aeg-font-sm); }
.drill-stats dd { margin: 0; color: var(--aeg-color-text); font-size: 24px; font-variant-numeric: tabular-nums; line-height: 1.2; }
.drill-stats dd span { color: var(--drill-copy); font-size: var(--aeg-font-sm); }
.drill-details, .drill-receipt__links { margin-top: var(--aeg-space-s3); }
.drill-details summary, .drill-access summary { color: var(--drill-copy); cursor: pointer; }
.drill-details ul { display: grid; gap: 6px; margin: 8px 0 0; padding: 0; list-style: none; }
.drill-details li { padding: 8px; border-radius: var(--aeg-radius-sm); background: var(--drill-inset); }
.drill-details li p { margin: 3px 0 0; color: var(--drill-copy); overflow-wrap: anywhere; }
.drill-details__id { font-family: var(--aeg-font-mono); font-size: var(--aeg-font-xs); }
.drill-details__second { font-size: var(--aeg-font-xs); opacity: 0.9; }
.drill-receipt__links { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.drill-receipt__links a { color: var(--aeg-color-overview-accent); font-weight: var(--aeg-weight-semibold); }
.drill-access { grid-column: 1 / -1; width: fit-content; max-width: 100%; padding: 4px 2px; }
.drill-access :deep(.tok) { flex-wrap: wrap; gap: 6px 10px; margin: 8px 0 0; }
.chart-source {
  display: grid;
  justify-items: start;
  gap: var(--aeg-space-s1);
  min-width: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
}
.chart-source :deep(.ant-select) {
  max-width: 100%;
}
.chart-source p {
  margin: 0;
}
.mobile-pagination {
  margin-block-start: var(--aeg-space-s3);
  text-align: right;
}
@container monitor (max-width: 1080px) {
  .monitor-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@container monitor (max-width: 760px) {
  .drill-workspace { grid-template-columns: minmax(0, 1fr); }
}
@container monitor (max-width: 580px) {
  .monitor-page .ops-filters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .monitor-tools { grid-template-columns: minmax(0, 1fr); }
  .monitor-tools :deep(.sys-term__body) { width: 100%; }
  .monitor-card :deep(.ant-card-head),
  .monitor-card :deep(.ant-card-body) {
    padding-inline: var(--aeg-space-s3);
  }
  .drill-profile { height: 48px; }
  .drill-start { align-items: stretch; flex-direction: column; }
  .drill-start__button { width: 100%; }
}
@container monitor (max-width: 350px) {
  .drill-hero { padding: 12px; }
  .drill-hero__icon { width: 32px; height: 32px; }
  .drill-hero :deep(.page-head__actions) { flex-basis: 100%; margin-inline-start: 0; }
  .drill-scenario { gap: 6px; padding: 10px; }
  .drill-scenario__description { font-size: var(--aeg-font-sm); }
  .drill-profile { height: 40px; }
}
@media (prefers-reduced-motion: reduce) {
  .drill-scenario { transition: none; }
}
.monitor-card :deep(.ant-card-head) {
  min-height: 0;
  padding: var(--aeg-space-s4) var(--aeg-space-s4) 0;
  border-bottom: none;
  background: transparent;
}
.monitor-card :deep(.ant-card-head-title) {
  padding: 0;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-md);
  font-weight: var(--aeg-weight-bold);
  letter-spacing: 0.01em;
  white-space: normal;
}
.monitor-card :deep(.ant-card-body) {
  padding: var(--aeg-space-s4);
  background: transparent;
}
.monitor-filter :deep(.ant-card-head),
.monitor-trend :deep(.ant-card-head),
.monitor-ledger :deep(.ant-card-head) {
  padding-block: 7px 0;
}
.monitor-filter :deep(.ant-card-body),
.monitor-trend :deep(.ant-card-body),
.monitor-ledger :deep(.ant-card-body) {
  padding-block: 5px 12px;
}
.monitor-trend :deep(.ant-card-head-wrapper) { align-items: start; }
.monitor-trend :deep(.ant-card-extra) { padding: 0; }
.monitor-trend .chart-source :deep(.ant-select) { min-width: min(255px, 100%); }
.monitor-ledger :deep(.ant-card-body) { padding-top: 11px; }
.monitor-filter :deep(.ant-btn), .monitor-filter :deep(.ant-select-selector) { min-height: 36px; }
.monitor-filter :deep(.ant-select-single .ant-select-selector .ant-select-selection-item) { line-height: 34px; }
.monitor-filter :deep(.ant-select-single) { height: 36px; }
.monitor-filter :deep(.ant-select) { min-width: 0; }
.monitor-filter :deep(.ant-alert) { margin-top: 9px; }

html[data-theme='dark'] .monitor-filter { --data-highlight-position: 68%; }
html[data-theme='dark'] .monitor-ledger { --data-highlight-position: 57%; }
html[data-theme='dark'] .monitor-card__title :deep(.anticon) {
  color: var(--aeg-color-terrain-accent);
  filter: drop-shadow(0 2px 7px var(--aeg-color-command-glow));
}
html[data-theme='dark'] .monitor-heading .monitor-report {
  border-color: var(--aeg-color-terrain-accent);
  background: linear-gradient(180deg, var(--aeg-color-terrain-accent), var(--data-ice) 48%, var(--aeg-color-command-selected) 140%);
  color: var(--aeg-color-command-deep);
  box-shadow: inset 0 0 6px color-mix(in srgb, white 36%, transparent), 0 5px 15px var(--aeg-color-command-glow);
}
html[data-theme='dark'] .monitor-heading .monitor-report:hover {
  background: linear-gradient(180deg, var(--aeg-color-text), var(--data-ice));
}
html[data-theme='dark'] .monitor-filter :deep(.ant-select-selector),
html[data-theme='dark'] .monitor-trend :deep(.ant-select-selector),
html[data-theme='dark'] .monitor-filter .monitor-refresh {
  border-color: color-mix(in srgb, var(--data-ice) 45%, var(--aeg-color-border));
  background: var(--data-inset);
}

/* 右上角：最新有效读数 + 观测时刻 */
.chart-latest {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}
.chart-latest__value {
  font-family: var(--aeg-font-display);
  font-variant-numeric: tabular-nums;
  font-size: clamp(23px, 1.85vw, 32px);
  font-weight: var(--aeg-weight-bold);
  line-height: var(--aeg-lh-tight);
  color: var(--aeg-color-text);
}
.chart-latest__unit {
  margin-left: var(--aeg-space-s1);
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
  opacity: 0.85;
}
.chart-latest__time {
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
}
html[data-theme='dark'] .chart-latest__value {
  text-shadow: 0 1px 10px var(--aeg-color-command-glow);
}

/* 明细表收紧档：字号 12px + 单元格 8px，表头允许换行；
   七列在版块里换行排完，不再出现横向滚动条 */
.monitor-table :deep(.ant-table) {
  font-size: var(--aeg-font-sm);
}
.monitor-table :deep(.ant-table-content) {
  max-height: 283px;
  overflow: auto;
  scrollbar-gutter: stable;
  border: 1px solid var(--data-edge, var(--aeg-color-border));
  border-radius: 9px;
}
.monitor-table :deep(.ant-table-pagination.ant-pagination) { margin-block: 9px 0; margin-inline-end: 50px; }
/* 列宽按列配置走，不再被内容撑开 */
.monitor-table :deep(table) {
  table-layout: fixed;
}
.monitor-table :deep(.ant-table.ant-table-small .ant-table-thead > tr > th) {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 8px 10px;
  font-size: var(--aeg-font-sm);
  line-height: var(--aeg-lh-snug);
  white-space: normal;
}
.monitor-table :deep(.ant-table.ant-table-small .ant-table-tbody > tr > td) {
  height: 47px;
  padding: 6px 10px;
  font-size: var(--aeg-font-sm);
  line-height: 1.24;
  overflow-wrap: anywhere;
}
/* 表格不再自带白底白框：透出玻璃卡本身的底，只留发丝分隔线（令牌色，不是纯白） */
.monitor-table :deep(.ant-table),
.monitor-table :deep(.ant-table-container),
.monitor-table :deep(.ant-table-content),
.monitor-table :deep(.ant-table-thead > tr > th),
.monitor-table :deep(.ant-table-tbody > tr > td) {
  background: transparent;
}
.monitor-table :deep(.ant-table-thead > tr > th) {
  /* 表头压一层比卡片略深的底色，和明细行分开；仍是令牌色，不是纯白 */
  background: var(--aeg-color-sunken);
  border-bottom-color: var(--aeg-color-border);
}
html[data-theme='dark'] .monitor-table :deep(.ant-table-thead > tr > th) {
  background: linear-gradient(var(--aeg-color-command-panel), var(--data-inset));
}
.monitor-table :deep(.ant-table-tbody > tr > td) {
  border-bottom-color: var(--aeg-color-border-subtle);
}
.monitor-table :deep(.ant-table-tbody > tr.ant-table-row:hover > td) {
  background: var(--aeg-color-brand-soft);
}
@container monitor (min-width: 1300px) {
  .monitor-filter .ops-filters__field,
  .monitor-filter :deep(.fresh),
  .monitor-table :deep(.ant-table.ant-table-small .ant-table-thead > tr > th),
  .monitor-table :deep(.ant-table.ant-table-small .ant-table-tbody > tr > td) { font-size: 14px; }
}
</style>

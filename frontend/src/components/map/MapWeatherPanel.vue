<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
import { AimOutlined, BarChartOutlined, CloseOutlined, CloudOutlined, LeftOutlined, PauseOutlined, PlayCircleOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute } from 'vue-router'
import mapApi from '@/api/map'
import { weatherColors } from '@/theme/tokens'
import type { BBox } from './entities'
import { GYIRONG_CASE } from './gyirongCase'
import { createNativeRainTexture, createRainTexture } from './rainTexture'
import {
  DAILY_RAIN_BANDS, EMPTY_WEATHER_LAYER, HOUR_RAIN_BANDS,
  currentRainReading, gridBounds, isLiveWeather, plotRainCells, rainCellCenter, rainColor, rainText,
  type CaseRainArchive, type CurrentMapWeather, type RainArchive, type RainCatalog, type WeatherMapLayer, type WeatherMode,
} from './weather'

const props = defineProps<{ mode: WeatherMode | null; picked: string | null; compact: boolean; warningsVisible: boolean; splitComparison: boolean; split: number }>()
const emit = defineEmits<{
  close: []
  layer: [WeatherMapLayer]
  mode: [WeatherMode]
  fit: [BBox]
  'toggle-risk': []
  profile: []
  position: [position: { at?: string; compare?: string }]
}>()

const route = useRoute()
const live = shallowRef<CurrentMapWeather | null>(null)
const liveBusy = ref(false)
const catalog = shallowRef<RainCatalog | null>(null)
const archive = shallowRef<RainArchive | null>(null)
const caseArchive = shallowRef<CaseRainArchive | null>(null)
const caseProduct = computed(() => caseArchive.value?.imerg.product ?? caseArchive.value?.era5.product)
const referenceIndex = ref<number>()
const showReference = ref(false)
const detailsOpen = ref(false)
const year = ref(0)
const frameIndex = ref(0)
const archiveBusy = ref(false)
const archiveError = ref('')
const pointId = ref(GYIRONG_CASE.sites[0].id)
const playing = ref(false)
let archiveRequest = 0
let refreshTimer: number | undefined
let playbackTimer: number | undefined
let disposed = false

const tz = 'Asia/Shanghai'
const clockText = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const timeText = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const archiveTimeText = new Intl.DateTimeFormat('zh-CN', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const peakIndex = computed(() => (archive.value?.frames ?? []).reduce((best, item, index, frames) =>
  (item.peak ?? -1) > (frames[best]?.peak ?? -1) ? index : best, 0))
const frame = computed(() => archive.value?.frames[frameIndex.value])
const frameCount = computed(() => archive.value?.frames.length ?? 0)
const referenceFrame = computed(() => referenceIndex.value === undefined ? undefined : archive.value?.frames[referenceIndex.value])
const referenceOnMap = computed(() => !props.splitComparison && showReference.value && !!referenceFrame.value)
const visibleFrame = computed(() => referenceOnMap.value ? referenceFrame.value : frame.value)
const gridMode = computed(() => props.mode === 'daily' || props.mode === 'case' && !!caseProduct.value?.grid)
const canCompareArchive = computed(() => gridMode.value && frameCount.value > 1)
const eventIndex = computed(() => {
  if (!caseArchive.value || !archive.value) return -1
  const time = Date.parse(caseArchive.value.event_at)
  return archive.value.frames.findIndex((item) => item.start && Date.parse(item.start) <= time && time < Date.parse(item.end))
})
const eventLabel = computed(() => caseArchive.value ? timeText.format(new Date(caseArchive.value.event_at)).replace('/', '-') : '')
const dataLink = computed(() => ({ path: '/data-processing', query: { panel: 'source',
  dataset: props.mode === 'case' ? caseProduct.value?.dataset_id : props.mode === 'daily' ? 'precip-grid' : 'precip-hourly' } }))
const bands = computed(() => props.mode === 'daily' ? DAILY_RAIN_BANDS : HOUR_RAIN_BANDS)
const sourceUrl = computed(() => props.mode === 'daily'
  ? 'https://essd.copernicus.org/articles/17/3987/2025/essd-17-3987-2025.html'
  : props.mode === 'case' ? caseProduct.value?.source_url
  : props.mode === 'hourly' ? 'https://open-meteo.com/en/docs/historical-weather-api' : 'https://open-meteo.com/en/docs')
const liveMode = computed(() => isLiveWeather(props.mode))
const liveSites = computed(() => GYIRONG_CASE.sites.map((site, index) => {
  const point = live.value?.status === 'available' ? live.value.points.find((item) => item.id === site.id) : undefined
  return { site, point, name: index === 0 ? '吉隆口岸' : '上游参考点', reading: currentRainReading(point) }
}))
const selectedWeather = computed(() => liveSites.value.find(({ site }) => site.id === pointId.value)?.point)
const weatherStatus = computed(() => liveBusy.value ? '读取中'
  : ({ available: '模式天气', stale: '缓存已过期', unavailable: '暂不可用', disabled: '数据源已停用' })[live.value?.status ?? 'unavailable'])
const forecast = computed(() => selectedWeather.value?.forecast ?? [])
const forecastMax = computed(() => Math.max(1, ...forecast.value.map((hour) => hour.rain_mm ?? 0)))
const availableValues = computed(() => visibleFrame.value?.values.filter((value) => value !== null).length ?? 0)
const hourlyRows = computed(() => (archive.value?.points ?? []).map((point, index) => ({
  ...point, value: frame.value?.values[index] ?? null,
})))
const highlightedCell = computed(() => layer.value.cells.find((cell) => cell.id === props.picked))
const highlightedCenter = computed(() => highlightedCell.value ? rainCellCenter(highlightedCell.value) : null)
const counterpartValue = computed(() => {
  const cell = highlightedCell.value
  const counterpart = referenceOnMap.value ? frame.value : referenceFrame.value
  if (!cell || !counterpart || !archive.value?.grid) return undefined
  const index = layer.value.cells.findIndex((item) => item.id === cell.id)
  return counterpart.values[index] ?? null
})
const casePoint = computed(() => props.mode === 'case' && !gridMode.value
  ? caseProduct.value?.points.find((item) => item.id === pointId.value) : undefined)
const activeReading = computed(() => {
  if (highlightedCell.value) return { label: '选中格点', value: highlightedCell.value.value }
  if (casePoint.value) {
    return { label: casePoint.value.name, value: hourlyRows.value.find((item) => item.id === pointId.value)?.value ?? null }
  }
  return { label: '当帧最大值', value: visibleFrame.value?.peak ?? null }
})
const caseCurve = computed(() => {
  const point = casePoint.value
  const data = archive.value
  if (!point || !data) return null
  const column = data.points.findIndex((item) => item.id === point.id)
  const values = data.frames.map((item) => item.values[column] ?? null)
  const maximum = Math.max(1, ...values.map((value) => value ?? 0))
  const scale = 300 / Math.max(1, values.length - 1)
  const path = values.map((value, index) => value === null ? '' :
    `${index === 0 || values[index - 1] === null ? 'M' : 'L'}${index * scale} ${38 - 36 * value / maximum}`).join(' ')
  return { path, x: frameIndex.value * scale, maximum }
})
function formatTimestamp(item?: RainArchive['frames'][number]): string {
  if (!item) return ''
  return props.mode === 'daily' ? `${item.end} 20:00` : archiveTimeText.format(new Date(item.end))
}
const timestamp = computed(() => formatTimestamp(frame.value))
const visibleTimestamp = computed(() => formatTimestamp(visibleFrame.value))
const intervalText = computed(() => {
  const current = visibleFrame.value
  if (props.mode === 'daily') return '24 小时累计'
  if (props.mode === 'case' && current?.start) {
    return `${timeText.format(new Date(current.start))} – ${clockText.format(new Date(current.end))} 累计`
  }
  return '此前 1 小时'
})
const formatFrame = (item: RainArchive['frames'][number]) => props.mode === 'daily' ? item.end : timeText.format(new Date(item.end))
const periodOptions = computed(() => archive.value?.frames.map((item, index) => ({ index, label: formatFrame(item) })) ?? [])
const chart = computed(() => {
  const frames = archive.value?.frames ?? []
  const pointIndex = casePoint.value && archive.value ? archive.value.points.findIndex((item) => item.id === casePoint.value?.id) : -1
  const count = props.compact ? 5 : 7
  const start = Math.max(0, Math.min(frames.length - count, frameIndex.value - Math.floor(count / 2)))
  const visibleFrames = frames.slice(start, start + count)
  const chartValue = (item: RainArchive['frames'][number]) => pointIndex >= 0 ? item.values[pointIndex] ?? null : item.peak
  const highest = Math.max(1, ...visibleFrames.map((item) => chartValue(item) ?? 0))
  return visibleFrames.map((item, index) => {
    const value = chartValue(item)
    return {
    index: start + index,
    date: props.mode === 'daily' ? item.end.slice(5) : clockText.format(new Date(item.end)),
    peak: value,
    height: value === null || value === 0 ? '0%' : `${Math.max(4, 100 * value / highest)}%`,
    color: value === null ? weatherColors['weather-missing'] : rainColor(value, props.mode === 'daily' ? 'daily' : 'hourly'),
  }})
})

function paintRain(item?: RainArchive['frames'][number]) {
  const grid = archive.value?.grid
  if (!grid || !item || !gridMode.value) return null
  return props.mode === 'case' ? createNativeRainTexture(grid, item) : createRainTexture(grid, item)
}
const rain = computed(() => paintRain(frame.value))
const referenceRain = computed(() => paintRain(referenceFrame.value))

const baseLayer = computed<WeatherMapLayer>(() => {
  if (!props.mode) return EMPTY_WEATHER_LAYER
  if (liveMode.value) {
    if (!live.value) return EMPTY_WEATHER_LAYER
    return { cells: [], points: liveSites.value.map(({ site, name, reading }, index) => ({
      id: `weather-${site.id}`, title: name, label: reading.label,
      labelPlacement: props.compact && index === 1 ? 'below' : 'above',
      detail: props.mode === 'rain' && reading.label !== '暂无数据'
        ? [reading.amountText, reading.period].filter(Boolean).join(' · ')
        : undefined,
      lonlat: site.lonlat, mainlandChina: site.mainlandChina, color: reading.color,
    })) }
  }
  if (!frame.value || !archive.value) return EMPTY_WEATHER_LAYER
  if (gridMode.value) {
    const port = GYIRONG_CASE.sites[0]
    return { points: [{ id: 'weather-gyirong-grid-reference', title: port.label, label: '', lonlat: port.lonlat,
      mainlandChina: port.mainlandChina, color: weatherColors['weather-reference'] }],
      cells: archive.value.grid ? plotRainCells(archive.value.grid, frame.value, props.mode === 'case' ? 'case' : 'daily') : [], rain: rain.value }
  }
  return { cells: [], points: hourlyRows.value.map(({ id, name, lon, lat, value }) => ({
    id: `weather-${id}`, title: name, lonlat: { lon, lat },
    labelPlacement: props.compact && id === GYIRONG_CASE.sites[1].id ? 'below' : 'above',
    mainlandChina: GYIRONG_CASE.sites.find((item) => item.id === id)?.mainlandChina ?? true,
    label: value === null ? '缺测' : `${rainText(value)} mm`, color: value === null ? weatherColors['weather-missing'] : rainColor(value, 'hourly'),
  })) }
})
const layer = computed<WeatherMapLayer>(() => {
  const base = baseLayer.value
  const reference = referenceFrame.value
  const grid = archive.value?.grid
  if (!canCompareArchive.value || !reference || !grid) return base
  if (props.splitComparison) return { ...base, comparison: { reference: referenceRain.value, split: props.split } }
  if (!referenceOnMap.value) return base
  return {
    ...base,
    rain: referenceRain.value,
    cells: plotRainCells(grid, reference, props.mode === 'case' ? 'case' : 'daily'),
  }
})

async function refreshLive(): Promise<void> {
  if (liveBusy.value) return
  liveBusy.value = true
  try {
    live.value = await mapApi.currentWeather()
    if (!navigator.onLine) onOffline()
  } catch {
    live.value = live.value?.points.length ? { ...live.value, status: 'stale' } : { status: 'unavailable', fetched_at: null, points: [] }
  } finally {
    liveBusy.value = false
  }
}

function fitArchive(): void {
  if (archive.value?.grid) emit('fit', gridBounds(archive.value.grid))
}

async function loadArchive(chosenYear?: number): Promise<void> {
  const mode = props.mode
  if (!mode || isLiveWeather(mode)) return
  const sequence = ++archiveRequest
  stopPlayback()
  archive.value = null
  referenceIndex.value = undefined
  archiveError.value = ''
  archiveBusy.value = true
  try {
    if (mode === 'case') {
      const data = await mapApi.caseRain()
      if (sequence !== archiveRequest) return
      caseArchive.value = data
      const product = caseProduct.value
      if (!product) {
        archiveError.value = [data.imerg.reason, data.era5.reason].filter(Boolean).join(' ')
        return
      }
      archive.value = { ...product, file: product.receipt.version }
      restoreTimeline(Math.max(0, eventIndex.value), chosenYear)
      return
    }
    catalog.value ??= await mapApi.rainCatalog()
    if (sequence !== archiveRequest) return
    if (mode === 'daily') {
      const linkedYear = Number(String(route.query.at ?? '').slice(0, 4))
      year.value = chosenYear ?? (catalog.value.daily_years.includes(linkedYear) ? linkedYear : catalog.value.daily_years[0]) ?? 0
      if (!year.value) { archiveError.value = '当前没有可用的吉隆日雨量网格。'; return }
    } else if (!catalog.value.hourly_available) {
      archiveError.value = '当前没有可用的县域小时数据。'
      return
    }
    const data = mode === 'daily' ? await mapApi.rainDaily(year.value) : await mapApi.rainHourly()
    if (sequence !== archiveRequest) return
    if (!data.frames.length) { archiveError.value = '这份数据没有可回放的时刻。'; return }
    archive.value = data
    const defaultDay = data.frames.findIndex((item) => item.end === '2024-09-30')
    restoreTimeline(defaultDay < 0 ? peakIndex.value : defaultDay, chosenYear)
  } catch {
    if (sequence === archiveRequest) archiveError.value = '降水数据读取失败，请重试。'
  } finally {
    if (sequence === archiveRequest) archiveBusy.value = false
  }
}

function restoreTimeline(fallback: number, chosenYear?: number): void {
  const frames = archive.value?.frames ?? []
  const index = chosenYear === undefined ? frames.findIndex((item) => item.end === route.query.at) : -1
  seek(index >= 0 ? index : fallback)
  const reference = chosenYear === undefined ? frames.findIndex((item) => item.end === route.query.compare) : -1
  referenceIndex.value = canCompareArchive.value && reference >= 0 ? reference : undefined
}

function compareFrames(): void {
  if (referenceIndex.value !== undefined) {
    referenceIndex.value = undefined
    return
  }
  const sample = props.mode === 'daily' ? archive.value?.frames.findIndex((item) => item.end === '2024-09-28') ?? -1 : -1
  referenceIndex.value = sample >= 0 && sample !== frameIndex.value ? sample
    : frameIndex.value > 0 ? frameIndex.value - 1 : 1
}

function stopPlayback(): void {
  window.clearInterval(playbackTimer)
  playing.value = false
}

function seek(index: number): void {
  frameIndex.value = Math.max(0, Math.min(index, frameCount.value - 1))
}

function togglePlayback(): void {
  if (playing.value) { stopPlayback(); return }
  if (frameCount.value < 2) return
  if (frameIndex.value === frameCount.value - 1) seek(0)
  playing.value = true
  playbackTimer = window.setInterval(() => {
    seek(frameIndex.value + 1)
    if (frameIndex.value >= frameCount.value - 1) stopPlayback()
  }, 620)
}

watch(layer, (value) => emit('layer', value), { immediate: true })
watch([frame, referenceFrame], ([main, reference]) => emit('position', { at: main?.end, compare: reference?.end }))
watch(canCompareArchive, (available) => { if (!available) referenceIndex.value = undefined })
watch(referenceIndex, (index) => { if (index === undefined) showReference.value = false })
watch(frameIndex, () => { showReference.value = false })
watch(() => props.mode, (mode, previous) => {
  archiveRequest++
  detailsOpen.value = false
  archive.value = null
  stopPlayback()
  if (!mode || isLiveWeather(mode)) {
    archiveBusy.value = false
    if (mode && !isLiveWeather(previous ?? null) && live.value?.status !== 'available') onRefresh()
    return
  }
  void loadArchive()
}, { flush: 'sync', immediate: true })
watch(() => props.picked, (picked) => {
  const site = GYIRONG_CASE.sites.find((item) => `weather-${item.id}` === picked)
  if (site) pointId.value = site.id
  if (picked && !liveMode.value && props.compact) detailsOpen.value = true
})

function onRefresh(): void {
  if (document.visibilityState === 'hidden') stopPlayback()
  if (disposed || document.visibilityState === 'hidden' || !navigator.onLine || !isLiveWeather(props.mode)) return
  void refreshLive()
}

function onOffline(): void {
  if (live.value?.status === 'available') live.value = { ...live.value, status: 'stale' }
}

onMounted(() => {
  if (isLiveWeather(props.mode)) void refreshLive()
  refreshTimer = window.setInterval(onRefresh, 120_000)
  window.addEventListener('online', onRefresh)
  window.addEventListener('offline', onOffline)
  document.addEventListener('visibilitychange', onRefresh)
})
onBeforeUnmount(() => {
  disposed = true
  archiveRequest++
  stopPlayback()
  window.clearInterval(refreshTimer)
  window.removeEventListener('online', onRefresh)
  window.removeEventListener('offline', onOffline)
  document.removeEventListener('visibilitychange', onRefresh)
})
</script>

<template>
  <aside v-show="mode !== null" id="map-weather" class="weather-panel"
    :class="{ 'is-summary': compact && !detailsOpen && !liveMode && frame }" aria-labelledby="map-weather-title">
    <header class="weather-panel__header">
      <span class="weather-panel__emblem"><CloudOutlined v-if="liveMode" aria-hidden="true" /><BarChartOutlined v-else aria-hidden="true" /></span>
      <div><h2 id="map-weather-title">{{ mode === 'case' ? '案例同期降水' : mode === 'daily' ? '吉隆日雨量回放' : mode === 'hourly' ? '县域小时雨量' : '当前天气' }}</h2><p>{{ mode === 'case' ? '2026-08-24 至 28 · 气象背景' : mode === 'hourly' ? '西藏县域代表点' : mode === 'daily' ? '历史回放' : '吉隆口岸与上游' }}</p></div>
      <div class="weather-header-actions">
        <button v-if="compact && !liveMode && frame" type="button" class="weather-chip" :aria-expanded="detailsOpen" @click="detailsOpen = !detailsOpen">{{ detailsOpen ? '收起' : '详情' }}</button>
        <button type="button" class="weather-icon-button" aria-label="关闭天气图层" @click="emit('close')"><CloseOutlined /></button>
      </div>
    </header>
    <dl v-if="compact && !detailsOpen && !liveMode && visibleFrame" class="rain-summary">
      <div><dt>{{ referenceOnMap ? '对照时刻' : '北京时间' }}</dt><dd>{{ visibleTimestamp }}</dd></div>
      <div><dt>{{ activeReading.label }}</dt><dd>{{ activeReading.value === null ? '缺测' : `${rainText(activeReading.value)} mm` }}</dd></div>
    </dl>

    <template v-if="liveMode">
      <ul v-glide class="weather-live" aria-label="参考点雨况" :aria-busy="liveBusy">
        <li v-for="{ site, name, point, reading } in liveSites" :key="site.id">
          <button type="button" class="weather-live__point" :style="{ '--point-weather': reading.color }" :aria-pressed="pointId === site.id" @click="pointId = site.id">
            <span class="weather-live__place">
              <strong>{{ name }}</strong>
              <small v-if="point">
                <span v-if="point.temperature_c !== null">{{ reading.condition.label }} {{ Math.round(point.temperature_c) }} °C · </span>
                <time :datetime="point.valid_at">{{ timeText.format(new Date(point.valid_at)) }}</time>
              </small>
            </span>
            <span class="weather-live__values">
              <strong><i aria-hidden="true" />{{ liveBusy && !live ? '读取中' : reading.label }}</strong>
              <small v-if="mode === 'rain' && point">{{ reading.period }} <b>{{ reading.amountText }}</b></small>
            </span>
          </button>
        </li>
      </ul>
      <details v-if="mode === 'rain' && forecast.length" class="weather-forecast">
        <summary>所选参考点未来 {{ forecast.length }} 小时 <span>mm</span></summary>
        <div class="weather-forecast__hours" :style="{ '--weather-hours': forecast.length }">
          <div v-for="hour in forecast" :key="hour.end" :title="`${timeText.format(new Date(hour.end))} 前一小时 · ${hour.rain_mm === null ? '缺测' : `${rainText(hour.rain_mm)} mm`}`">
            <strong>{{ hour.rain_mm === null ? '缺测' : rainText(hour.rain_mm) }}</strong>
            <span class="weather-forecast__track"><i :style="{ height: `${hour.rain_mm ? Math.max(8, 100 * hour.rain_mm / forecastMax) : 0}%` }" /></span>
            <time :datetime="hour.end">{{ clockText.format(new Date(hour.end)) }}</time>
          </div>
        </div>
      </details>
      <div v-if="mode === 'rain'" class="weather-replay-choices" role="group" aria-label="历史雨量回放">
        <span>历史回放</span>
        <button type="button" class="weather-chip" @click="emit('mode', 'daily')">吉隆日雨量</button>
        <button type="button" class="weather-chip" @click="emit('mode', 'hourly')">西藏县域小时</button>
      </div>
      <footer class="weather-footer">
        <div><a :href="sourceUrl" target="_blank" rel="noopener noreferrer">Open-Meteo ↗</a><span> · {{ weatherStatus }}</span>
          <div v-if="live?.fetched_at">更新 {{ timeText.format(new Date(live.fetched_at)) }}（北京时间）</div></div>
        <button type="button" class="weather-icon-button" aria-label="刷新天气" :disabled="liveBusy" @click="refreshLive"><ReloadOutlined /></button>
      </footer>
    </template>

    <template v-else-if="mode">
      <div class="rain-toolbar">
        <label v-if="mode === 'daily' && catalog?.daily_years.length">年份<select :value="year" @change="loadArchive(Number(($event.target as HTMLSelectElement).value))"><option v-for="item in catalog.daily_years" :key="item" :value="item">{{ item }}</option></select></label>
        <button type="button" class="weather-chip" :aria-pressed="warningsVisible" @click="emit('toggle-risk')">风险点</button>
        <button v-if="gridMode && archive" type="button" class="weather-chip" @click="fitArchive"><AimOutlined /> 定位雨区</button>
        <button v-if="mode !== 'hourly'" type="button" class="weather-chip" @click="detailsOpen = false; emit('profile')">高程剖面</button>
      </div>
      <p v-if="archiveBusy" class="weather-empty" role="status">正在读取历史雨量…</p>
      <div v-else-if="archiveError" class="weather-empty" role="status">
        <p>{{ archiveError }}</p><button type="button" class="weather-chip" @click="catalog = null; loadArchive(mode === 'daily' && year ? year : undefined)">重新读取</button>
      </div>
      <template v-else-if="frame && visibleFrame && archive">
        <details v-if="mode === 'case' && !gridMode" class="rain-availability">
          <summary>ERA5 点位回放</summary>
          <p>{{ caseArchive?.imerg.reason || '同期 IMERG 格网暂无可用数据。' }}</p>
        </details>
        <div v-if="mode !== 'hourly'" class="rain-toolbar rain-compare">
          <button type="button" class="weather-chip" :disabled="!canCompareArchive" :aria-pressed="referenceIndex !== undefined" @click="compareFrames">
            {{ referenceIndex === undefined ? '双时刻对照' : '退出对照' }}
          </button>
          <small v-if="!canCompareArchive">{{ !gridMode ? '仅点位数据' : '需要至少两个时刻' }}</small>
          <label v-if="referenceFrame">{{ splitComparison ? '左侧' : '对照' }}<select v-model.number="referenceIndex" :aria-label="splitComparison ? '左侧对照时刻' : '对照时刻'">
            <option v-for="item in periodOptions" :key="item.index" :value="item.index">{{ item.label }}</option>
          </select></label>
          <small v-if="referenceFrame && splitComparison">右侧 {{ formatFrame(frame) }} · 共用色标</small>
        </div>
        <div v-if="referenceFrame && !splitComparison" v-glide class="rain-toolbar rain-compare" role="group" aria-label="当前地图雨量">
          <button type="button" class="weather-chip" :aria-pressed="!referenceOnMap" @click="showReference = false">主时刻 {{ formatFrame(frame) }}</button>
          <button type="button" class="weather-chip" :aria-pressed="referenceOnMap" @click="showReference = true">对照 {{ formatFrame(referenceFrame) }}</button>
        </div>
        <div class="rain-reading" aria-live="off" data-testid="rain-visible-reading">
          <div><time :datetime="mode === 'daily' ? `${visibleFrame.end}T20:00:00+08:00` : visibleFrame.end">{{ visibleTimestamp }}</time><span>{{ referenceOnMap ? '对照 · ' : '' }}{{ intervalText }} · 北京时间</span></div>
          <div><strong>{{ activeReading.value === null ? '缺测' : rainText(activeReading.value) }}</strong><small v-if="activeReading.value !== null">mm</small><span>{{ activeReading.label }}</span></div>
        </div>
        <p v-if="highlightedCenter" class="rain-location" data-testid="rain-cell-detail">
          {{ highlightedCenter.lat.toFixed(2) }}°N · {{ highlightedCenter.lon.toFixed(2) }}°E · {{ archive.grid?.step_lat }}° 格网
          <span v-if="counterpartValue !== undefined"> · {{ splitComparison ? '左侧' : referenceOnMap ? '主时刻' : '对照' }} {{ counterpartValue === null ? '缺测' : `${rainText(counterpartValue)} mm` }}</span>
          <span v-if="highlightedCell?.value === null"> · 原格网缺测</span>
        </p>
        <p v-if="casePoint" class="rain-location">ERA5 格点 {{ casePoint.grid_lat.toFixed(2) }}°N · {{ casePoint.grid_lon.toFixed(2) }}°E</p>
        <RouterLink class="rain-processing-link" :to="dataLink" data-testid="rain-processing-link">{{ mode === 'case' ? '查看 Python 处理回执' : '查看数据来源与处理步骤' }} →</RouterLink>
        <details v-if="visibleFrame.source_record" class="rain-location"><summary>原始记录标识</summary><code>{{ visibleFrame.source_record }}</code></details>
        <Teleport to="#map-rain-replay">
          <section class="rain-timeline is-docked" :class="{ 'is-docked-compact': compact }" aria-label="雨量回放" data-testid="rain-replay">
            <div class="rain-timeline__actions">
              <button type="button" class="weather-icon-button" aria-label="前一帧" :disabled="frameIndex === 0" @click="stopPlayback(); seek(frameIndex - 1)"><LeftOutlined /></button>
              <button type="button" class="weather-chip weather-chip--play" :aria-label="playing ? '暂停回放' : '播放回放'" :disabled="frameCount < 2" @click="togglePlayback"><PauseOutlined v-if="playing" /><PlayCircleOutlined v-else />{{ playing ? '暂停' : '播放' }}</button>
              <button type="button" class="weather-icon-button" aria-label="后一帧" :disabled="frameIndex === frameCount - 1" @click="stopPlayback(); seek(frameIndex + 1)"><RightOutlined /></button>
              <button v-if="mode === 'case' && eventIndex >= 0" type="button" class="weather-chip" @click="stopPlayback(); seek(eventIndex)">事件 {{ eventLabel }}</button>
              <button v-else-if="mode !== 'case'" type="button" class="weather-chip rain-timeline__peak" @click="stopPlayback(); seek(peakIndex)">跳到峰值</button>
            </div>
            <div class="rain-timeline__series">
              <span class="rain-timeline__caption"><template v-if="referenceFrame">主时刻 · </template>{{ casePoint?.name ?? (gridMode ? '全区格点峰值' : '代表点峰值') }} · mm · 北京时间</span>
              <div v-if="!compact" class="rain-timeline__chart">
                <button v-for="bar in chart" :key="bar.index" type="button" :aria-pressed="bar.index === frameIndex"
                  :aria-label="`${bar.date} · ${bar.peak === null ? '缺测' : `${rainText(bar.peak)} mm`}`" @click="stopPlayback(); seek(bar.index)">
                  <span v-if="!compact" class="rain-timeline__peak-value">{{ bar.peak === null ? '缺测' : rainText(bar.peak) }}</span>
                  <span class="rain-timeline__track"><i :style="{ height: bar.height, background: bar.color }" /></span>
                  <span>{{ bar.date }}</span>
                </button>
              </div>
              <input type="range" min="0" :max="frameCount - 1" :value="frameIndex" aria-label="历史雨量时间轴" :aria-valuetext="timestamp" @input="stopPlayback(); seek(Number(($event.target as HTMLInputElement).value))" />
            </div>
          </section>
        </Teleport>
        <div class="rain-legend" aria-label="降水色标，单位毫米">
          <span v-for="band in bands" :key="band.from"><i :style="{ background: band.color }" />{{ band.label }}</span><span>mm</span>
        </div>
        <ul v-if="!gridMode" class="rain-points">
          <li v-for="point in hourlyRows" :key="point.id" :class="{ 'is-picked': picked === `weather-${point.id}` || casePoint?.id === point.id }">
            <button v-if="mode === 'case'" type="button" class="weather-chip" :aria-pressed="casePoint?.id === point.id" @click="pointId = point.id">{{ point.name }}</button>
            <span v-else>{{ point.name }}</span><strong>{{ point.value === null ? '缺测' : `${rainText(point.value)} mm` }}</strong>
          </li>
        </ul>
        <figure v-if="caseCurve && casePoint" class="case-rain-curve">
          <figcaption>{{ casePoint.name }} · 五日曲线 · 0–{{ rainText(caseCurve.maximum) }} mm</figcaption>
          <svg viewBox="0 0 300 40" preserveAspectRatio="none" role="img" :aria-label="`${casePoint.name}同期降水，断线表示缺测`">
            <path :d="caseCurve.path" fill="none" stroke="currentColor" vector-effect="non-scaling-stroke" stroke-width="1.5" />
            <line :x1="caseCurve.x" :x2="caseCurve.x" y1="0" y2="39" stroke="currentColor" stroke-dasharray="2 2" />
          </svg>
        </figure>
        <footer class="weather-footer weather-footer--archive">
          <div><a :href="sourceUrl" target="_blank" rel="noopener noreferrer">{{ archive.source }} ↗</a><span> · {{ gridMode ? `${archive.grid?.step_lat}° 网格` : mode === 'case' ? `${caseProduct?.resolution_deg}° 再分析参考点` : '县域代表点' }}</span></div>
          <span>{{ availableValues }}/{{ visibleFrame.values.length }} {{ gridMode ? '格' : '点' }}有值</span>
        </footer>
      </template>
    </template>
  </aside>
</template>

<style scoped>
:is(.weather-panel, .rain-timeline) {
  --rain-accent: var(--aeg-color-status-info);
}
.weather-panel {
  box-sizing: border-box;
  padding: 16px;
  overflow: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  color: var(--aeg-color-map-panel-text);
  background: var(--aeg-color-map-panel-bg);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: 23px;
  box-shadow: var(--aeg-shadow-lg);
  animation: weather-enter 180ms ease-out;
}
@keyframes weather-enter { from { opacity: 0; transform: translateY(-5px); } }
@media (prefers-reduced-motion: reduce) { .weather-panel { animation: none; } }
.weather-panel__header { display: grid; grid-template-columns: 40px 1fr auto; gap: 10px; align-items: center; margin-bottom: 13px; }
.weather-header-actions { display: flex; align-items: center; gap: 5px; }
.weather-panel.is-summary > :not(.weather-panel__header):not(.rain-summary) { display: none; }
.weather-panel .rain-summary {
  display: flex;
  justify-content: space-between;
  align-items: end;
  gap: var(--aeg-space-s2);
  padding-top: var(--aeg-space-s2);
  border-top: 1px solid var(--aeg-color-map-panel-border);
  font-size: var(--aeg-font-sm);
  font-variant-numeric: tabular-nums;
}
.rain-summary dt { color: var(--aeg-color-map-panel-text-muted); font-size: 11px; }
.rain-summary dd { margin: 0; font-weight: var(--aeg-weight-semibold); }
.rain-summary > div:last-child { text-align: end; }
.weather-panel__emblem { display: grid; place-items: center; width: 40px; height: 40px; border-radius: 13px; background: color-mix(in srgb, var(--rain-accent) 17%, transparent); color: var(--rain-accent); font-size: 20px; }
.weather-panel h2, .weather-panel h3, .weather-panel p, .weather-panel dl, .weather-panel dd { margin: 0; }
.weather-panel h2 { font-size: 17px; letter-spacing: 0.02em; }
.weather-panel__header p, .weather-footer, .weather-live small, .rain-reading span, .weather-forecast time { color: var(--aeg-color-map-panel-text-muted); font-size: 11px; }
.weather-panel button, .weather-panel select, .rain-timeline button { font: inherit; cursor: pointer; }
.weather-panel button:disabled, .rain-timeline button:disabled { opacity: .4; cursor: default; }
:is(.weather-panel, .rain-timeline) :is(button, select, input, a):focus-visible { outline: 2px solid var(--rain-accent); outline-offset: 2px; }
.weather-icon-button, .weather-chip { display: inline-flex; align-items: center; justify-content: center; gap: 5px; min-height: 32px; color: inherit; background: color-mix(in srgb, var(--rain-accent) 7%, transparent); border: 1px solid var(--aeg-color-map-panel-border); border-radius: 10px; }
.weather-icon-button { width: 32px; padding: 0; flex: 0 0 32px; }
.weather-chip { padding: 0 9px; white-space: nowrap; }
.weather-panel button:hover:not(:disabled) { border-color: var(--rain-accent); }
.weather-live { display: grid; gap: var(--aeg-space-s2); margin: 0; padding: 0; list-style: none; }
.weather-live__point {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--aeg-space-s2);
  width: 100%;
  min-height: 45px;
  padding: var(--aeg-space-s2);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-md);
  background: color-mix(in srgb, var(--rain-accent) 6%, transparent);
  color: inherit;
  text-align: start;
}
.weather-live__point[aria-pressed='true'], .weather-chip[aria-pressed='true'] {
  background: color-mix(in srgb, var(--rain-accent) 16%, transparent);
  border-color: color-mix(in srgb, var(--rain-accent) 50%, var(--aeg-color-map-panel-border));
}
.weather-live__place, .weather-live__values { display: grid; gap: 2px; }
.weather-live__values { text-align: end; white-space: nowrap; }
.weather-live__point strong { font-size: var(--aeg-font-base); }
.weather-live__values strong { display: inline-flex; align-items: center; justify-content: end; gap: var(--aeg-space-s1); }
.weather-live__values i { width: 7px; height: 7px; border-radius: 50%; background: var(--point-weather); }
.weather-live__values b { color: var(--aeg-color-map-panel-text); font-size: var(--aeg-font-sm); font-variant-numeric: tabular-nums; }
.rain-reading small { color: var(--aeg-color-map-panel-text-muted); font-size: 11px; font-weight: 500; }
.weather-forecast { margin-top: var(--aeg-space-s2); font-size: var(--aeg-font-sm); }
.weather-forecast summary { cursor: pointer; }
.weather-forecast summary span { float: inline-end; color: var(--aeg-color-map-panel-text-muted); }
.weather-replay-choices { display: flex; flex-wrap: wrap; align-items: center; gap: var(--aeg-space-s1) var(--aeg-space-s2); margin-top: var(--aeg-space-s2); font-size: var(--aeg-font-sm); }
.weather-replay-choices > span { color: var(--aeg-color-map-panel-text-muted); }
.weather-forecast__hours { display: grid; grid-template-columns: repeat(var(--weather-hours), minmax(0, 1fr)); gap: 4px; margin-top: 7px; }
.weather-forecast__hours > div { display: grid; justify-items: center; gap: 3px; min-width: 0; font-size: 11px; }
.weather-forecast__track { display: flex; align-items: end; height: 25px; width: 11px; border-radius: 5px; background: color-mix(in srgb, var(--rain-accent) 10%, transparent); }
.weather-forecast__track i { width: 100%; border-radius: inherit; background: var(--rain-accent); }
.weather-footer { display: flex; align-items: center; justify-content: space-between; gap: 7px; margin-top: 11px; padding-top: 9px; border-top: 1px solid var(--aeg-color-map-panel-border); }
.weather-footer a { color: var(--rain-accent); text-decoration: underline; text-underline-offset: 3px; }
.weather-footer--archive { display: grid; gap: 3px; }
.weather-panel .weather-empty { margin-top: 10px; min-height: 61px; display: grid; align-content: center; justify-items: start; gap: 6px; font-size: 12px; color: var(--aeg-color-map-panel-text-muted); }
.rain-toolbar { margin-top: 10px; display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 12px; }
.rain-toolbar label { display: inline-flex; align-items: center; gap: 6px; color: var(--aeg-color-map-panel-text-muted); white-space: nowrap; }
.rain-compare small { color: var(--aeg-color-map-panel-text-muted); }
.rain-compare select { max-width: 165px; }
.rain-toolbar select { padding: 5px 7px; color: var(--aeg-color-map-panel-text); background: var(--aeg-color-map-floatbar-bg); border: 1px solid var(--aeg-color-map-panel-border); border-radius: 8px; }
.rain-reading {
  display: flex;
  justify-content: space-between;
  gap: 7px;
  align-items: center;
  margin-top: 9px;
  padding: var(--aeg-space-s2);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-md);
  background: color-mix(in srgb, var(--rain-accent) 6%, transparent);
}
.rain-reading > div { display: block; min-width: 0; }
.rain-reading > div:last-child { text-align: right; }
.rain-reading time { font-size: 17px; font-weight: 650; font-variant-numeric: tabular-nums; }
.rain-reading strong { margin-inline-end: 4px; color: var(--rain-accent); font-size: 29px; letter-spacing: -0.05em; font-variant-numeric: tabular-nums; }
.rain-reading span { display: block; }
.weather-panel .rain-location { margin-top: var(--aeg-space-s1); color: var(--aeg-color-map-panel-text-muted); font-size: var(--aeg-font-sm); }
.rain-availability {
  margin-top: var(--aeg-space-s2);
  padding: 5px 8px;
  border-inline-start: 2px solid var(--rain-accent);
  color: var(--aeg-color-map-panel-text-muted);
  font-size: var(--aeg-font-sm);
}
.rain-availability summary { cursor: pointer; }
.rain-availability p { margin-top: var(--aeg-space-s1); }
.rain-processing-link { display: inline-block; margin-top: 5px; color: var(--rain-accent); font-size: var(--aeg-font-sm); }
.rain-timeline { margin-top: 10px; }
.rain-timeline.is-docked {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--aeg-space-s4);
  align-items: center;
  margin: 0;
  padding: var(--aeg-space-s2) var(--aeg-space-s3);
  border-radius: var(--aeg-radius-lg);
  border: 1px solid var(--aeg-color-map-panel-border);
  background: var(--aeg-color-map-panel-bg);
  color: var(--aeg-color-map-panel-text);
  box-shadow: var(--aeg-shadow-md);
}
.rain-timeline.is-docked-compact { grid-template-columns: minmax(0, 1fr); gap: 3px; }
.is-docked-compact .rain-timeline__actions { justify-content: space-between; }
.is-docked-compact .rain-timeline__actions button { min-height: 34px; }
.rain-timeline__caption { color: var(--aeg-color-map-panel-text-muted); font-size: var(--aeg-font-xs); }
.rain-timeline__chart { display: flex; gap: var(--aeg-space-s1); margin-top: 2px; }
.rain-timeline__chart button {
  flex: 1 1 0;
  min-width: 0;
  display: grid;
  justify-items: center;
  padding: 2px;
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-sm);
  background: transparent;
  color: var(--aeg-color-map-panel-text-muted);
  font-size: var(--aeg-font-xs);
}
.rain-timeline__chart button[aria-pressed='true'] {
  border-color: var(--aeg-color-map-panel-border);
  background: color-mix(in srgb, var(--rain-accent) 13%, transparent);
  color: var(--aeg-color-map-panel-text);
}
.rain-timeline__track { display: flex; align-items: end; justify-content: center; width: 100%; height: 26px; }
.rain-timeline__track i { width: min(54%, 46px); border-radius: 3px 3px 0 0; opacity: 0.66; }
.rain-timeline__chart button[aria-pressed='true'] i { opacity: 1; }
.rain-timeline__peak-value { font-variant-numeric: tabular-nums; }
.rain-timeline input { display: block; width: 100%; height: 23px; margin: 0; accent-color: var(--rain-accent); cursor: ew-resize; }
.rain-timeline__actions { display: flex; gap: 5px; font-size: 12px; }
.rain-timeline__peak { margin-inline-start: auto; }
.weather-chip--play { background: color-mix(in srgb, var(--rain-accent) 19%, transparent); }
.rain-legend { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px; margin-top: 11px; font-size: 10px; color: var(--aeg-color-map-panel-text-muted); }
.rain-legend span { display: inline-flex; align-items: center; gap: 4px; }
.rain-legend i { width: 9px; height: 9px; border-radius: 3px; }
.rain-points { margin: 8px 0 0; padding: 0; list-style: none; }
.rain-points li { display: flex; justify-content: space-between; gap: 8px; padding: 3px 5px; font-size: 12px; border-radius: 6px; }
.rain-points li.is-picked { background: color-mix(in srgb, var(--rain-accent) 17%, transparent); }
.case-rain-curve { margin: 8px 0 0; color: var(--rain-accent); }
.case-rain-curve figcaption { color: var(--aeg-color-map-panel-text-muted); font-size: var(--aeg-font-xs); }
.case-rain-curve svg { width: 100%; height: 42px; margin-top: 3px; display: block; }
@media (max-width: 819px) {
  .weather-panel { padding: 12px 14px; }
  .weather-panel__header { margin-bottom: 8px; }
  .weather-forecast { margin-top: 9px; }
  .weather-footer { margin-top: 7px; padding-top: 6px; }
  .rain-toolbar, .rain-timeline { margin-top: 7px; }
  .rain-timeline__track { height: 17px; }
  .rain-legend { margin-top: 8px; }
}
</style>

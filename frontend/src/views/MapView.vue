<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
/**
 * 区域风险地图（MapView）—— 自托管离线三维底图上的山地灾害态势。
 *
 * 本页刻意只做三件事：**取数、装配纯逻辑产物、把产物交给 viewer.ts 渲染**。
 * 判断（坐标、配色、聚合、视野过滤、离线状态）全部在 `components/map/entities.ts` 与
 * `offline.ts`（无框架、已单测）；渲染全部在 `viewer.ts`（唯一接触 WebGL 的文件，
 * 且 cesium 由 `await import()` 取，不进首屏包）。
 *
 * 离线口径：底图 = 同源烘焙的 PMTiles（退化到 XYZ 模板，再退化到"无影像、只画地形+矢量"）；
 * 地形 = 同源 quantized-mesh（探不到 `layer.json` 时用椭球面兜底）。全程只连同源资产，无任何第三方底图/地形/地理编码服务。
 */

import { message, Alert as AAlert, Button as AButton, RadioButton as ARadioButton, RadioGroup as ARadioGroup, Select as ASelect, SelectOption as ASelectOption, Switch as ASwitch } from 'ant-design-vue'
import { AimOutlined, AppstoreOutlined, BarChartOutlined, CloseOutlined, CloudOutlined, CompassOutlined, DownOutlined, EnvironmentOutlined, InfoCircleOutlined, LinkOutlined, MinusOutlined, PauseOutlined, PlayCircleOutlined, PlusOutlined, ReloadOutlined, RightOutlined, SettingOutlined } from '@ant-design/icons-vue'
import { useDocumentVisibility, useElementSize, useIntersectionObserver, usePreferredReducedMotion } from '@vueuse/core'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router'

import mapApi, { isMissingResource, MAP_ASSET_PATHS, normalizeAnchors } from '@/api/map'
import type { RegionAnchorDto, StationDto } from '@/api/map'
import { overviewSelection, selectionQuery, type OverviewSelection, type OverviewSnapshot } from '@/api/overview'
import type { ChainSummary, RiskLevel, TelemetryReading, WarningRecord } from '@/api/types'
import type { BBox, LayerVisibility, MapLayers, PlanLayer, RegionRisk } from '@/components/map/entities'
import PageHero from '@/components/PageHero.vue'
import {
  bboxOfPoints,
  buildLayers,
  buildHazardZoneLayer,
  buildRenderPlan,
  DEFAULT_LAYER_VISIBILITY,
  detailOf,
  expandBBox,
  filterLayersByRisk,
  filterLayersByViewport,
  focusAllNote,
  layerCounts,
  plottedCount,
  riskLevelCounts,
  TIBET_RECTANGLE,
  toLngLat,
  toUnlocatedItems,
} from '@/components/map/entities'
import {
  collectFacts,
  initialMachine,
  NOT_PROBED_YET,
  reduceOffline,
  tileUrlForTemplate,
} from '@/components/map/offline'
import type { OfflineMachine } from '@/components/map/offline'
import MapStatusPanel from '@/components/map/MapStatusPanel.vue'
import MapLayersPanel from '@/components/map/MapLayersPanel.vue'
import MapWeatherPanel from '@/components/map/MapWeatherPanel.vue'
import AmapMap from '@/components/map/AmapMap.vue'
import { GYIRONG_CASE, type HistoricalSite } from '@/components/map/gyirongCase'
import gyirongRelief from '@/components/map/gyirong-relief.json'
import gyirongGeography from '@/components/map/gyirong-geography.json'
import { terrainProbeUrl, type MapScale } from '@/components/map/terrain'
import type { HistoricalReliefStatus, LayerName, MapCameraView, MapScene, MapSceneInfo, TerrainProfilePoint } from '@/components/map/viewer'
import { TIBET_DISPLAY_VIEW, TIBET_PLACES } from '@/components/map/tibetDisplay'
import type { MapDragMode } from '@/components/map/tibetDisplayScene'
import { useTheme } from '@/theme/useTheme'
import { preferredBasemapMode, type AmapStyle, type BasemapMode, type MapPreset } from '@/components/map/external'
import { amapConfigured } from '@/components/map/amap'
import { EMPTY_WEATHER_LAYER, isLiveWeather, type WeatherMapLayer, type WeatherMode } from '@/components/map/weather'

/** 数据轮询与源探针周期：野外弱网下"少而稳"胜过"快而抖"。 */
const DATA_REFRESH_MS = 30_000
const PROBE_REFRESH_MS = 20_000

/** host 必须是空容器：Cesium 往里塞 canvas，占位文案做它的兄弟节点（避免被清空/遮挡）。 */
const host = ref<HTMLElement | null>(null)
const scene = shallowRef<MapScene | null>(null)
const sceneInfo = ref<MapSceneInfo | null>(null)
const sceneError = ref<string | null>(null)
const sceneLoading = ref(false)
const tilesLoading = ref(false)
const scale = ref<MapScale | null>(null)
const scaleText = computed(() => {
  const meters = scale.value?.meters ?? 0
  return meters >= 1000 ? `${meters / 1000} km` : `${meters} m`
})
const terrainRamp = `linear-gradient(90deg, ${gyirongRelief.stops.map(([, color]) => color).join(', ')})`
const reliefStatus = ref<HistoricalReliefStatus | null>(null)
const globalTerrainVisible = ref(false)
const amapPanel = ref<InstanceType<typeof AmapMap> | null>(null)
let sceneSeq = 0
/** 画布内部读不到 CSS 变量，所以主题要显式喂给场景（见 `@/theme/map`）。 */
const { resolved: themeMode } = useTheme()
const props = defineProps<{ embedded?: boolean; snapshot?: OverviewSnapshot | null; selection?: OverviewSelection }>()
const emit = defineEmits<{ select: [selection: OverviewSelection]; ready: []; unavailable: []; refresh: []; unlocated: [value: boolean] }>()
const route = useRoute()
const router = useRouter()
const overviewEmbedded = computed(() => !!props.embedded && props.snapshot !== undefined)
const summaryTools = computed(() => overviewEmbedded.value && !('mapDebug' in route.query))
const standaloneMap = computed(() => !props.embedded && !('mapDebug' in route.query))
const routePreset = (view: unknown): MapPreset =>
  view === 'gyirong' || (view !== 'tibet' && !summaryTools.value && !standaloneMap.value) ? 'gyirong' : 'tibet'
const preset = ref<MapPreset>(routePreset(route.query.view))
const wideWorkspace = computed(() => standaloneMap.value && preset.value === 'tibet')
const businessSelection = computed(() => overviewEmbedded.value ? props.selection ?? null : overviewSelection(route.query))
const hasAmap = amapConfigured()
const resolveBasemap = () => preferredBasemapMode(
  hasAmap && globalThis.navigator?.onLine !== false,
  route.query.basemap ?? (route.query.style === 'satellite' ? 'offline' : undefined),
)
const basemapMode = ref<BasemapMode>(resolveBasemap())
const amapStyle = ref<AmapStyle>(route.query.style === 'road' ? 'road' : 'satellite')
const basemapWarning = ref('')
const globeView: MapCameraView = { target: { lon: 88, lat: 31 }, heading: 0, pitch: -90, rangeM: 21_000_000 }
let pendingGlobe = false
let returningFromAmapGlobe = false
const canReconnect = () => hasAmap && route.query.basemap !== 'offline' && (route.query.style !== 'satellite' || route.query.basemap === 'amap')
let reconnectBasemap = canReconnect() && navigator.onLine === false

const readings = ref<TelemetryReading[]>([])
const warnings = ref<WarningRecord[]>([])
const chains = ref<ChainSummary[]>([])
const stations = ref<StationDto[]>([])
const anchors = ref<RegionAnchorDto[]>([])
const hazardDocument = ref<unknown>(null)

const loading = ref(false)
const autoRefresh = ref(true)
interface MapChapter {
  title: string
  caption: string
  view?: MapCameraView
  site?: HistoricalSite
}

const [port, upstream] = GYIRONG_CASE.sites
const caseChapters: readonly MapChapter[] = [
  { title: '河谷全景', caption: '从河谷上方查看口岸与上游的地形关系。', view: { target: { lon: 85.439, lat: 28.275 }, heading: 64, pitch: -52, rangeM: 42_000 } },
  { title: '上游定位', caption: upstream.note, site: upstream, view: { target: upstream.lonlat, heading: 294, pitch: -45, rangeM: 17_000 } },
  { title: '口岸近景', caption: port.note, site: port, view: { target: port.lonlat, targetElevationM: 1_800, heading: 42, pitch: -49, rangeM: 8_600 } },
]
const tibetChapters: readonly MapChapter[] = [
  { title: '高原全景', caption: '查看西藏全域地形和已定位的业务要素。' },
  { title: '珠峰山系', caption: '沿喜马拉雅山脊观察两侧的高差与坡面。', view: { target: { lon: 86.9256, lat: 27.9888 }, heading: 350, pitch: -46, rangeM: 77_000 } },
  { title: '藏东南河谷', caption: '俯瞰藏东南山地和雅鲁藏布江两岸的河谷。', view: { target: { lon: 94.64, lat: 29.62 }, heading: 107, pitch: -48, rangeM: 132_000 } },
]
const isCase = computed(() => preset.value === 'gyirong')
const chapters = computed(() => isCase.value ? caseChapters : tibetChapters)
const chapterIndex = ref(0)
const chapter = computed(() => chapters.value[chapterIndex.value])
const cameraShot = shallowRef<MapCameraView | null>(chapter.value.view ?? null)
const chapterZoomLocked = ref(false)
const overhead = ref(!cameraShot.value)
const reducedMotion = usePreferredReducedMotion()
const flightDuration = computed(() => reducedMotion.value === 'reduce' ? 0 : 1.8)
const touring = ref(false)
let tourTimer: number | undefined
const profileOpen = ref(false)
const EMPTY_PROFILE: readonly TerrainProfilePoint[] = []
const profile = shallowRef<TerrainProfilePoint[]>([])
const profileStatus = ref<'idle' | 'loading' | 'ready' | 'unavailable'>('idle')
const profileIndex = ref(0)
let profileRequest = 0
const profileLimits = computed(() => {
  const heights = profile.value.map(({ elevationM }) => elevationM)
  return heights.length ? { min: Math.min(...heights), max: Math.max(...heights) } : { min: 0, max: 0 }
})
const profilePoint = computed(() => profile.value[profileIndex.value])
const detailedTerrainVisible = computed(() => basemapMode.value === 'offline' && isCase.value && reliefStatus.value === 'visible')
const closeupSource = computed(() => {
  if (basemapMode.value !== 'offline' || !isCase.value) return null
  if (reliefStatus.value === 'street') return gyirongRelief.street
  return reliefStatus.value === 'closeup' ? gyirongRelief.closeup : null
})
const outsideDetailedTerrain = computed(() =>
  basemapMode.value === 'offline' && isCase.value && (reliefStatus.value === 'outside' || reliefStatus.value === 'surroundings'),
)
const basemapSummary = computed(() => {
  if (basemapMode.value === 'amap') return amapStyle.value === 'road' ? '高德路网' : '高德卫星'
  if (closeupSource.value) return reliefStatus.value === 'street' ? '口岸高清' : '口岸近景'
  if (globalTerrainVisible.value) return '全球地形'
  if (detailedTerrainVisible.value) return '精细地形'
  if (isCase.value && reliefStatus.value === 'surroundings') return '周边地形'
  return outsideDetailedTerrain.value || !isCase.value ? '全域地形' : '离线地形'
})
const panelsCollapsed = ref(!wideWorkspace.value)
const statusCollapsed = ref(false)
const layersCollapsed = ref(false)
const explorerOpen = ref(basemapMode.value === 'offline' && !wideWorkspace.value)
const caseExpanded = ref(false)
const activeCaseSite = shallowRef<HistoricalSite | null>(null)
const shellRef = ref<HTMLElement | null>(null)
const inView = ref(true)
useIntersectionObserver(shellRef, ([entry]) => {
  if (entry) inView.value = entry.isIntersecting
})
const documentVisibility = useDocumentVisibility()
const mapActive = computed(() => inView.value && documentVisibility.value === 'visible')
const toolbarRef = ref<HTMLElement | null>(null)
const { width: mapWidth, height: mapHeight } = useElementSize(shellRef)
const { height: toolbarHeight } = useElementSize(toolbarRef, undefined, { box: 'border-box' })
const compact = computed(() => mapWidth.value > 0 && mapWidth.value < 900)
const settingsOpen = ref(false)
const mobilePane = ref<'status' | 'layers' | null>(null)
function linkedWeather(): WeatherMode | null {
  const mode = route.query.mode
  if (route.query.view === 'tibet') return mode === 'hourly' ? mode : null
  return mode === 'case' || mode === 'daily' || mode === 'current' || mode === 'rain' ? mode : null
}
const weatherMode = ref<WeatherMode | null>(linkedWeather())
const weatherOpen = computed(() => weatherMode.value !== null)
const exploringGlobe = ref(false)
const localSatellite = computed(() => wideWorkspace.value && basemapMode.value === 'offline' && route.query.style === 'satellite'
  && !weatherOpen.value && !exploringGlobe.value)
const tibetDisplay = computed(() => wideWorkspace.value && basemapMode.value === 'offline'
  && !localSatellite.value && !weatherOpen.value && !exploringGlobe.value)
const selectedPlace = shallowRef<(typeof TIBET_PLACES)[number] | null>(TIBET_PLACES[0])
const dragMode = ref<MapDragMode>('pan')
const compassHeading = ref(0)
const weatherPicked = ref<string | null>(null)
const weatherLayer = shallowRef<WeatherMapLayer>(EMPTY_WEATHER_LAYER)
const weatherPosition = ref<{ at?: string; compare?: string }>({})
let fittedMobileWeather: WeatherMode | null = null
const rainSplit = ref(50)
const shareHref = computed(() => new URL(router.resolve({
  name: overviewEmbedded.value ? 'dashboard' : 'map',
  hash: overviewEmbedded.value ? '#risk-map' : undefined,
  query: {
    view: preset.value,
    basemap: basemapMode.value,
    style: localSatellite.value ? 'satellite' : amapStyle.value === 'road' && basemapMode.value === 'amap' ? 'road' : undefined,
    mode: weatherMode.value ?? undefined,
    ...selectionQuery(businessSelection.value),
    ...weatherPosition.value,
  },
}).href, window.location.href).href)
const shareOpen = ref(false)
async function copyMapLink(): Promise<void> {
  try {
    await navigator.clipboard.writeText(shareHref.value)
    message.success('已复制地图链接')
  } catch {
    shareOpen.value = !shareOpen.value
  }
}
const weatherViewport = shallowRef<BBox | null>(null)
const subduedRain = computed(() => {
  const bounds = weatherViewport.value
  return (weatherMode.value === 'daily' || weatherMode.value === 'case') && !!bounds && Math.min(bounds.east - bounds.west, bounds.north - bounds.south) <= 0.10
})
const visibleWeather = computed(() => {
  const mode = weatherMode.value
  if (!mode || (mode === 'hourly' ? isCase.value : !isCase.value)) return EMPTY_WEATHER_LAYER
  const layer = weatherLayer.value
  const selected = layer.cells.find((cell) => cell.id === weatherPicked.value)
  return selected || subduedRain.value ? { ...layer, selected, subdued: subduedRain.value } : layer
})
const rainReplay = computed(() => weatherMode.value !== null && !isLiveWeather(weatherMode.value))
const showExplorer = computed(() =>
  !summaryTools.value && !tibetDisplay.value && !settingsOpen.value && (profileOpen.value || (explorerOpen.value && (!weatherOpen.value || !compact.value)))
    && (compact.value ? mobilePane.value === null : panelsCollapsed.value),
)
const profileOnly = computed(() => weatherOpen.value && (compact.value || !explorerOpen.value))
const cameraBounds = shallowRef<BBox>(isCase.value ? GYIRONG_CASE.bounds : TIBET_RECTANGLE)
const cameraInMainland = ref(!isCase.value)
const fitCurrentViewport = ref(!isCase.value)
const amapCamera = computed(() => {
  const { west, east, south, north } = cameraBounds.value
  // 高德相机按当前容器宽度取整档，窄屏仍要能同时容纳两个案例点。
  let zoom = isCase.value ? (east - west < 0.1 ? 13.5 : compact.value ? 10.7 : 12) : 5
  if (fitCurrentViewport.value && mapWidth.value && mapHeight.value) {
    const mercatorY = (lat: number) => {
      const radians = Math.max(-85, Math.min(85, lat)) * Math.PI / 180
      return Math.asinh(Math.tan(radians)) / (2 * Math.PI)
    }
    const xZoom = Math.log2((360 * mapWidth.value * 0.86) / (256 * (east - west)))
    const yZoom = Math.log2((mapHeight.value * 0.84) / (256 * (mercatorY(north) - mercatorY(south))))
    zoom = Math.max(3, Math.min(18, xZoom, yZoom))
  }
  return {
    center: { lon: (west + east) / 2, lat: (south + north) / 2 },
    zoom,
    pitch: overhead.value ? 0 : (compact.value ? 27 : 34),
    heading: overhead.value ? 0 : cameraShot.value?.heading ?? 24,
    mainlandChina: cameraInMainland.value,
    immediately: reducedMotion.value === 'reduce',
    bounds: cameraBounds.value,
  }
})
function toggleMobilePane(pane: 'status' | 'layers'): void {
  stopTour()
  closeWeather()
  if (route.query.mode) saveMapQuery({ mode: undefined, at: undefined, compare: undefined })
  closeSettings()
  mobilePane.value = mobilePane.value === pane ? null : pane
}

function toggleExplorer(): void {
  if (showExplorer.value && explorerOpen.value && !profileOnly.value) {
    stopTour()
    explorerOpen.value = false
    profileOpen.value = false
    return
  }
  if (compact.value && weatherOpen.value) closeWeatherPanel()
  closeSettings()
  mobilePane.value = null
  panelsCollapsed.value = true
  explorerOpen.value = true
}

function saveMapQuery(query: LocationQueryRaw): void {
  if (!props.embedded && route.name === 'map') void router.replace({ query: { ...route.query, ...query } })
}

function closeSettings(restoreFocus = false): void {
  settingsOpen.value = false
  shareOpen.value = false
  if (restoreFocus) toolbarRef.value?.querySelector<HTMLButtonElement>('.map-settings-toggle')?.focus()
}

function toggleSettings(): void {
  stopTour()
  if (settingsOpen.value) closeSettings()
  else settingsOpen.value = true
}

function onMapPointer(): void {
  interruptTour()
  if (tibetDisplay.value) scene.value?.cancelFlight()
  if (isCase.value && !props.embedded && settingsOpen.value) closeSettings()
}

function onEscape(event: KeyboardEvent): void {
  if (event.defaultPrevented) return
  if (settingsOpen.value) closeSettings(true)
  else if (weatherOpen.value) closeWeatherPanel()
  else if (compact.value && mobilePane.value) mobilePane.value = null
  else if (showExplorer.value) {
    toggleExplorer()
    toolbarRef.value?.querySelector<HTMLButtonElement>('.map-explorer-toggle')?.focus()
  }
}

function closeWeather(): void {
  fittedMobileWeather = null
  weatherMode.value = null
  weatherPosition.value = {}
  weatherPicked.value = null
  weatherLayer.value = EMPTY_WEATHER_LAYER
}

function closeWeatherPanel(): void {
  toolbarRef.value?.querySelector<HTMLButtonElement>('[aria-controls="map-weather"][aria-pressed="true"]')?.focus({ preventScroll: true })
  closeWeather()
  saveMapQuery({ mode: undefined, at: undefined, compare: undefined })
}

function toggleWeather(mode: WeatherMode): void {
  if (weatherMode.value === mode || (isLiveWeather(mode) && isLiveWeather(weatherMode.value))) closeWeatherPanel()
  else chooseWeatherMode(mode)
}

function chooseWeatherMode(mode: WeatherMode): void {
  changeWeatherMode(mode)
  saveMapQuery({ view: preset.value, mode, at: undefined, compare: undefined })
}

function changeWeatherMode(mode: WeatherMode): void {
  if (mode === weatherMode.value) return
  stopTour()
  explorerOpen.value = false
  const sameLiveView = isLiveWeather(mode) && isLiveWeather(weatherMode.value)
  if (mode === 'hourly' ? isCase.value : !isCase.value) selectPreset(mode === 'hourly' ? 'tibet' : 'gyirong')
  if (!sameLiveView) weatherPicked.value = null
  weatherPosition.value = {}
  weatherLayer.value = EMPTY_WEATHER_LAYER
  weatherMode.value = mode
  panelsCollapsed.value = true
  mobilePane.value = null
  closeSettings()
}

async function fitWeather(bounds: BBox, automatic = false): Promise<void> {
  if (!isCase.value) selectPreset('gyirong')
  const box = expandBBox(bounds, compact.value ? 0.29 : 0.15)
  if (compact.value && weatherOpen.value) {
    const mode = weatherMode.value
    const map = shellRef.value
    if (map && basemapMode.value === 'amap') {
      const wasOverhead = overhead.value
      overhead.value = true
      await nextTick()
      if (weatherMode.value !== mode || settingsOpen.value) return
      const frame = map.getBoundingClientRect()
      const panel = map.querySelector<HTMLElement>('#map-weather')?.getBoundingClientRect()
      const bar = toolbarRef.value?.getBoundingClientRect()
      if (panel && bar && panel.top - bar.bottom >= 76) {
        const top = Math.ceil(bar.bottom - frame.top) + 22
        const bottom = Math.ceil(frame.bottom - panel.top) + 36
        // Fit the labels as well as their point coordinates, leaving room for zoom controls on the right.
        if (amapPanel.value?.fitArea(box, [top, bottom, 116, 76])) return
      }
      if (automatic) {
        overhead.value = wasOverhead
        fittedMobileWeather = null
        return
      }
    }
    // Leave the data in the exposed map area above the weather sheet.
    const shift = (bounds.north - bounds.south) * (isLiveWeather(weatherMode.value) ? 0.64 : 0.41)
    box.south -= shift
    box.north -= shift
  }
  moveCamera(box, true, true)
}

function fitMobileWeatherOnce(): void {
  const mode = weatherMode.value
  const hasPoints = visibleWeather.value.points.length > 0 || visibleWeather.value.cells.length > 0
  if (!mode || fittedMobileWeather === mode || !isCase.value || !compact.value || !hasPoints
    || settingsOpen.value || basemapMode.value !== 'amap') return
  const bounds = bboxOfPoints(GYIRONG_CASE.sites.map((site) => site.lonlat))
  if (!bounds) return
  fittedMobileWeather = mode
  void fitWeather(bounds, true)
}

watch([weatherMode, compact, () => visibleWeather.value.points.length > 0 || visibleWeather.value.cells.length > 0],
  fitMobileWeatherOnce, { flush: 'post' })
const regionCode = ref<string>('')
const observedRegionCodes = ref<string[]>([])
/** 第几趟 `load()`：换筛选、点刷新、30 秒自动刷新都算一次，只有最新那趟的结果才落页面。 */
let loadSeq = 0
const notes = ref<string[]>([])
// 开局还没探过测：状态按保守的"降级"显示，但说明必须写"尚未探测"，
// 不能一上来就替现场断言"至少一路缺位"——那是一句没有证据的结论。
const machine = ref<OfflineMachine>(initialMachine('degraded', NOT_PROBED_YET))
const bbox = ref<BBox | null>(null)
const zoom = ref(0)
const visibility = ref<LayerVisibility>({ ...DEFAULT_LAYER_VISIBILITY })
const selectedId = ref<string | null>(null)
/** 「定位到有点的区域」按完之后的下落；空串表示没什么要说。 */
const focusNote = ref('')
let mapReadySent = false
const overviewMonitor = computed(() => props.snapshot?.monitor.data)
const overviewRiskRows = computed(() => props.snapshot?.risk.data?.items)
const overviewWarningRows = computed(() => {
  return props.snapshot?.warnings.data?.items.filter(row => row.source_scope === 'field' && row.released_at && !row.revoked_at)
})
const overviewFeatures = computed(() => props.snapshot?.map?.data?.features)

const overviewRisks = computed<Record<string, RegionRisk>>(() =>
  Object.fromEntries((overviewRiskRows.value ?? []).map((risk) => [risk.region_code, {
    regionCode: risk.region_code,
    riskLevel: risk.risk_level,
    hazardType: risk.hazard_type,
    confidence: risk.confidence,
    rationale: risk.disclaimer ?? '',
    source: 'chain',
    at: risk.assessed_at ?? null,
  }])),
)

/** 纯逻辑装配：一处产出全部图层数据，页面其余部分只读它。 */
const layers = computed<MapLayers>(() =>
  buildLayers({
    readings: overviewEmbedded.value
      ? overviewMonitor.value?.readings ?? []
      : readings.value,
    stations: overviewEmbedded.value ? overviewMonitor.value?.stations ?? [] : stations.value,
    warnings: overviewEmbedded.value ? overviewWarningRows.value ?? [] : warnings.value,
    chains: chains.value,
    anchors: anchors.value,
    hazardZones: hazardDocument.value,
    regionRisks: overviewEmbedded.value ? overviewRisks.value : undefined,
    verifiedStationLocations: overviewEmbedded.value,
  }),
)

/**
 * 风险等级筛选（面板那排芯片）。空数组＝不过滤。
 * 只在这一个地方落地：`viewLayers` 是唯一被送去渲染与计数的图层集，`layers` 保持全量给图例读数用。
 */
const riskFilter = ref<RiskLevel[]>([])
const viewLayers = computed(() => {
  const visible = filterLayersByRisk(layers.value, riskFilter.value)
  if (!overviewEmbedded.value || !overviewFeatures.value) return visible
  const stations = new Set(overviewFeatures.value.filter((feature) => feature.kind === 'station').map((feature) => feature.id))
  const warnings = new Set(overviewFeatures.value.filter((feature) => feature.kind === 'warning')
    .map((feature) => `${feature.id}@${feature.region_code ?? ''}`))
  return {
    ...visible,
    stations: visible.stations.filter((station) => stations.has(station.stationId)),
    warnings: visible.warnings.filter((warning) => warnings.has(`${warning.warningId}@${warning.regionCode}`)),
    reach: visible.reach.filter((item) => warnings.has(`${item.warningId}@${item.regionCode}`)),
  }
})

/** 面板里的图层计数是**筛后**的，全量另给一份用于"2 / 6"这种写法。 */
const plan = computed(() => {
  const source = viewLayers.value
  return buildRenderPlan({
    layers: {
      ...source,
      stations: visibility.value.stations ? source.stations : [],
      warnings: visibility.value.warnings ? source.warnings : [],
    },
    bbox: bbox.value,
    zoom: zoom.value,
    aggregate: visibility.value.clusters,
  })
})
const counts = computed(() => layerCounts(viewLayers.value))
const countsTotal = computed(() => layerCounts(layers.value))
/** 芯片上的数字始终按未筛的全量数——筛选不该让图例自己变小。 */
const riskCounts = computed(() => riskLevelCounts(layers.value))
const unlocated = computed(() => toUnlocatedItems(layers.value.unplaced))
const detail = computed(() => detailOf(layers.value, selectedId.value))
const plottedTotal = computed(() =>
  plottedCount(filterLayersByViewport({ bbox: bbox.value, layers: viewLayers.value }), visibility.value),
)
const regionOptions = computed(() =>
  [...new Set([
    ...anchors.value.map((anchor) => anchor.code), ...observedRegionCodes.value,
    ...Object.keys(overviewRisks.value), regionCode.value,
  ])]
    .filter(Boolean)
    .sort(),
)
const regionNames = computed(() => new Map(anchors.value.map(({ code, name_zh }) => [code, name_zh])))
function regionLabel(code: string): string {
  const name = regionNames.value.get(code)
  return name ? `${name} · ${code}` : code
}

/** fetch 只在这一处取全局引用，便于探针与建场共用同一注入点。 */
function probeFetch(
  url: string,
  init?: { method?: string; signal?: AbortSignal },
): Promise<{ ok: boolean; status: number }> {
  if (typeof fetch === 'undefined') return Promise.resolve({ ok: false, status: 0 })
  return fetch(url, init)
}

let networkProbe: Promise<void> | null = null
function probeNetwork(): Promise<void> {
  if (networkProbe) return networkProbe
  networkProbe = collectFacts({
    fetch: probeFetch,
    browserOnline: globalThis.navigator?.onLine !== false,
    targets: {
      api: '/healthz',
      basemapTemplate: tileUrlForTemplate(MAP_ASSET_PATHS.basemapTemplate),
      terrain: terrainProbeUrl(MAP_ASSET_PATHS.terrainReal),
      localBasemap: MAP_ASSET_PATHS.reliefPmtiles,
    },
  }).then((facts) => {
    machine.value = reduceOffline(machine.value, { type: 'probe', facts, at: Date.now() })
  }).finally(() => {
    networkProbe = null
  })
  return networkProbe
}

const lastLoaded = new Map<string, string>()
const refreshErrors = ref<string[]>([])
let loadedRegion: string | undefined
let cachedAnchors: ReturnType<typeof mapApi.regionAnchors> | undefined
let cachedZones: ReturnType<typeof mapApi.hazardZones> | undefined
function geography() {
  cachedAnchors ??= mapApi.regionAnchors().then(data => {
    if (typeof data !== 'object' || !data) throw new Error('区域定位点未配置')
    return data
  }).catch(error => { cachedAnchors = undefined; throw error })
  cachedZones ??= mapApi.hazardZones().then(data => {
    if (typeof data !== 'object' || !data) throw new Error('灾害分区面未配置')
    return data
  }).catch(error => { cachedZones = undefined; throw error })
  return [cachedAnchors, cachedZones] as const
}

const geoState = ref({ anchors: '读取中', zones: '读取中' })
const geoHint = computed(() => {
  const { anchors: points, zones } = geoState.value
  if (points === '未配置' && zones === '未配置') return '定位点与分区未配置'
  if (points === '未配置' || zones === '未配置') return points === '未配置' ? '定位点未配置' : '分区未配置'
  return [points, zones].some(value => value.includes('异常')) ? '图层读取异常' : ''
})

function updateGeography(anchor: PromiseSettledResult<unknown>, zone: PromiseSettledResult<unknown>) {
  function missing(result: PromiseSettledResult<unknown>): boolean {
    if (result.status === 'rejected') return isMissingResource(result.reason)
    return (result.value as { status?: string } | null)?.status === 'unconfigured'
  }
  const messages: string[] = []
  const state = { anchors: '', zones: '' }
  if (missing(anchor)) {
    state.anchors = '未配置'
    anchors.value = []
  } else if (anchor.status === 'fulfilled') {
    const raw = Array.isArray(anchor.value) ? anchor.value : (anchor.value as { items?: unknown[] })?.items
    const points = normalizeAnchors(anchor.value).filter(point => toLngLat(point.lon, point.lat))
    if (!Array.isArray(raw) || raw.length !== points.length || new Set(points.map(point => point.code)).size !== points.length) {
      state.anchors = '格式异常'
      cachedAnchors = undefined
    } else {
      anchors.value = points
      state.anchors = points.length + ' 个'
    }
  } else state.anchors = '读取异常'
  if (missing(zone)) {
    state.zones = '未配置'
    hazardDocument.value = { type: 'FeatureCollection', features: [] }
  } else if (zone.status === 'fulfilled') {
    const { polygons, rejected } = buildHazardZoneLayer(zone.value)
    hazardDocument.value = zone.value
    state.zones = polygons.length + ' 个' + (rejected.length ? '，' + rejected.length + ' 个异常' : '')
    if (rejected.length) cachedZones = undefined
  } else state.zones = '读取异常'
  geoState.value = state
  if (state.anchors === '未配置' || state.anchors.includes('异常')) messages.push('区域定位点' + state.anchors + '，已有站点坐标仍可使用。')
  if (state.zones === '未配置' || state.zones.includes('异常')) messages.push('灾害分区' + state.zones + '，请以研判记录为准。')
  return messages
}

/** 区域过滤走后端真实查询参数（`api/routers/` 的 telemetry/warnings 都收 region_code），不在前端假过滤。 */
async function load(): Promise<void> {
  loading.value = true
  const seq = ++loadSeq
  const filter = regionCode.value ? { region_code: regionCode.value } : {}
  const [telemetry, warningList, eventList, stationList, anchorFile, zoneFile] = await Promise.allSettled([
    mapApi.telemetry({ ...filter, limit: 2_000 }),
    mapApi.warnings({ ...filter, limit: 100 }),
    mapApi.events(100),
    mapApi.stations({ ...filter, limit: 500 }),
    ...geography(),
  ])
  /**
   * 这一趟在路上时，人可能已经换了区域（或 30 秒自动刷新与手动刷新撞在一起）。
   * 真机量到：切到 540121 之后清单是 18 条，3 秒后那一趟**无过滤**的旧快照迟到落地，
   * 数字跳回全区域的 64 条并停在那里，而选框上仍写着 540121——筛的是 A、图上画的是全部。
   */
  if (seq !== loadSeq) return

  const sameRegion = loadedRegion === regionCode.value
  if (!sameRegion) lastLoaded.clear()
  loadedRegion = regionCode.value
  const errors: string[] = []
  const now = new Date().toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
  function apply<T>(name: string, result: PromiseSettledResult<{ items: T[] }>, previous: T[]): T[] {
    if (result.status === 'fulfilled' && Array.isArray(result.value?.items)) {
      lastLoaded.set(name, now)
      return result.value.items
    }
    const at = lastLoaded.get(name)
    const reason = result.status === 'rejected' && isMissingResource(result.reason) ? '未配置' : '暂不可用'
    errors.push(at ? `${name}更新暂停，保留 ${at}（北京时间）的数据。` : `${name}${reason}。`)
    return at && sameRegion ? previous : []
  }
  readings.value = apply('监测读数', telemetry, readings.value)
  warnings.value = apply('预警', warningList, warnings.value)
  chains.value = apply('处置链', eventList, chains.value)
  stations.value = apply('站点坐标', stationList, stations.value)
  refreshErrors.value = errors
  observedRegionCodes.value = [...new Set([
    ...observedRegionCodes.value,
    ...readings.value.map((item) => item.region_code),
    ...warnings.value.flatMap((item) => item.region_codes),
    ...stations.value.map((item) => item.region_code).filter((code): code is string => Boolean(code)),
  ])]
  notes.value = [...errors, ...updateGeography(anchorFile, zoneFile)]
  loading.value = false
}

async function loadOverviewGeography(): Promise<void> {
  const seq = ++loadSeq
  const [anchorFile, zoneFile] = await Promise.allSettled(geography())
  if (seq !== loadSeq) return
  notes.value = updateGeography(anchorFile, zoneFile)
}

function refreshMap(): void {
  cachedAnchors = undefined
  cachedZones = undefined
  if (overviewEmbedded.value) {
    emit('refresh')
    void loadOverviewGeography()
  } else void load()
  void probeNetwork()
}

function changeRegion(): void {
  if (overviewEmbedded.value) {
    emit('select', regionCode.value ? { kind: 'region', regionCode: regionCode.value } : null)
    return
  }
  readings.value = []
  warnings.value = []
  stations.value = []
  chains.value = []
  selectedId.value = null
  focusNote.value = ''
  void load()
}

/** 地图是本页最重的一块：cesium 只在真正建场时动态取；建场失败也不影响右侧文字清单。 */
async function initScene(): Promise<void> {
  const target = host.value
  if (!target || sceneLoading.value) return
  const seq = ++sceneSeq
  sceneLoading.value = true
  sceneError.value = null
  try {
    const { createMapScene } = await import('@/components/map/viewer')
    if (seq !== sceneSeq || target !== host.value) return
    const initialRectangle = cameraBounds.value
    const created = await createMapScene(target, {
      terrainUrl: MAP_ASSET_PATHS.terrainReal,
      worldReliefUrl: MAP_ASSET_PATHS.worldRelief,
      embedded: props.embedded,
      initialRectangle,
      historicalSites: GYIRONG_CASE.sites,
      regionalLandmarks: [
        { id: 'atlas-gyirong', label: '吉隆口岸', lonlat: port.lonlat },
        ...tibetChapters.flatMap((item, index) => item.view ? [{ id: `atlas-${index}`, label: item.title, lonlat: item.view.target }] : []),
      ],
      historicalRelief: {
        ...gyirongRelief,
        closeups: [
          { ...gyirongRelief.closeup, status: 'closeup', maxHeightM: 13_000 },
          { ...gyirongRelief.street, status: 'street', maxHeightM: 4_200 },
        ],
      },
      historicalGeography: gyirongGeography,
      onHistoricalRelief: (status) => {
        if (seq === sceneSeq) reliefStatus.value = status
      },
      onScaleChanged: (nextScale) => {
        if (seq === sceneSeq) scale.value = nextScale
      },
      onGlobalViewChanged: (visible) => {
        if (seq === sceneSeq) globalTerrainVisible.value = visible
      },
      onTilesLoading: (loading) => {
        if (seq === sceneSeq) tilesLoading.value = loading
      },
      // 离线档优先用真实高程阴影，缺失时仍可使用本地 OSM 道路瓦片。
      basemap: {
        template: MAP_ASSET_PATHS.basemapTemplate,
        pmtilesUrl: MAP_ASSET_PATHS.reliefPmtiles,
        prefer: 'pmtiles',
        maximumLevel: 10,
      },
      fetchLike: probeFetch,
      onViewChanged: (next, nextZoom) => {
        if (seq === sceneSeq) updateMapView(next, nextZoom)
      },
      onSelect: (featureId) => {
        if (seq === sceneSeq) selectFeature(featureId)
      },
      onDisplayHeading: standaloneMap.value ? (heading) => { compassHeading.value = heading } : undefined,
      themeMode: themeMode.value,
    })
    if (seq !== sceneSeq || target !== host.value) {
      created.destroy()
      return
    }
    scene.value = created
    sceneInfo.value = created.info
    created.setHistoryVisible(isCase.value)
    created.setTibetDisplay(tibetDisplay.value)
    created.setDisplaySatellite(localSatellite.value)
    created.setDragMode(dragMode.value)
    created.setDisplayPlace(selectedPlace.value)
    if (pendingGlobe) {
      pendingGlobe = false
      created.flyView(globeView, 0)
    } else if (tibetDisplay.value && !businessSelection.value) resetDisplayView(0)
    else if (localSatellite.value && !businessSelection.value) created.fitBBox(TIBET_RECTANGLE, 0)
    else if (cameraShot.value && !overhead.value) created.flyView(cameraShot.value, 0)
    else if (cameraBounds.value !== initialRectangle) created.fitBBox(cameraBounds.value, 0)
    for (const layer of Object.keys(visibility.value) as PlanLayer[]) created.setLayerVisible(layer, visibility.value[layer])
    created.render(plan.value)
    created.setWeather(visibleWeather.value)
    created.setActive(mapActive.value)
  } catch (error) {
    if (seq !== sceneSeq) return
    sceneError.value = error instanceof Error ? error.message : String(error)
    if (overviewEmbedded.value) emit('unavailable')
    else message.error('三维地图加载失败，可继续查看图层面板')
  } finally {
    if (seq === sceneSeq) sceneLoading.value = false
  }
}

function updateMapView(next: BBox | null, nextZoom: number, nextScale?: MapScale | null): void {
  weatherViewport.value = next
  bbox.value = next ? expandBBox(next) : null
  zoom.value = nextZoom
  if (nextScale !== undefined) scale.value = nextScale
  if (nextScale !== undefined) fitMobileWeatherOnce()
  if (next && !mapReadySent) {
    mapReadySent = true
    emit('ready')
  }
}

function onToggle(layer: PlanLayer, visible: boolean): void {
  visibility.value = { ...visibility.value, [layer]: visible }
  scene.value?.setLayerVisible(layer as LayerName, visible)
}

/** 芯片是"多选并集"：再点一次取消该级；顺序按等级排，避免点法不同导致 title 里数字跳动。 */
function onToggleRisk(level: RiskLevel): void {
  const next = riskFilter.value.includes(level)
    ? riskFilter.value.filter((item) => item !== level)
    : [...riskFilter.value, level]
  riskFilter.value = next.sort((a, b) => a - b)
}

function showFeature(id: string | null): void {
  if (tibetDisplay.value) {
    const place = TIBET_PLACES.find((entry) => id === entry.id)
    if (place) {
      const reveal = place === selectedPlace.value
      selectedId.value = null
      selectedPlace.value = place
      layersCollapsed.value = false
      panelsCollapsed.value = false
      if (compact.value && reveal) mobilePane.value = 'layers'
      return
    }
    if (id) selectedPlace.value = null
  }
  if (id === 'atlas-gyirong' && !isCase.value) {
    choosePreset('gyirong')
    return
  }
  if (id?.startsWith('atlas-') && !isCase.value) {
    chooseChapter(Number(id.slice('atlas-'.length)))
    return
  }
  if (id?.startsWith('weather-')) {
    if (weatherOpen.value) weatherPicked.value = id
    return
  }
  weatherPicked.value = null
  const cluster = id && plan.value.clusters.find((item) => item.id === id)
  if (cluster) {
    selectedId.value = null
    focusBusinessPoint(cluster.lonlat)
    return
  }
  const site = isCase.value && GYIRONG_CASE.sites.find((item) => item.id === id)
  if (site) {
    if (compact.value && weatherOpen.value) closeWeatherPanel()
    selectedId.value = null
    activeCaseSite.value = site
    explorerOpen.value = true
    caseExpanded.value = true
    panelsCollapsed.value = true
    mobilePane.value = null
    closeSettings()
    return
  }
  selectedId.value = id
  if (!id) return
  if (weatherOpen.value) closeWeatherPanel()
  if (compact.value) mobilePane.value = 'layers'
  else {
    panelsCollapsed.value = false
    layersCollapsed.value = false
  }
}

function selectFeature(id: string | null): void {
  const feature = detailOf(layers.value, id)
  if (overviewEmbedded.value && !id) return
  if (overviewEmbedded.value && feature) {
    if (feature.kind === 'station') emit('select', { kind: 'station', stationId: feature.stationId, regionCode: feature.regionCode })
    else if (feature.kind === 'warning' || feature.kind === 'reach') {
      emit('select', { kind: 'warning', warningId: feature.warningId, regionCode: feature.regionCode })
    } else if (feature.regionCode) emit('select', { kind: 'region', regionCode: feature.regionCode })
    return
  }
  showFeature(id)
  if (feature && 'lonlat' in feature && feature.lonlat) focusBusinessPoint(feature.lonlat)
}

function focusBusinessPoint(point: { lon: number; lat: number }): void {
  if (tibetDisplay.value) scene.value?.flyView({ target: point, heading: compassHeading.value, pitch: -60, rangeM: 85_000 }, flightDuration.value)
  else if (scene.value) scene.value.focusAt(point)
  else amapPanel.value?.focusAt(point)
}

function moveCamera(bounds: BBox, mainlandChina = !isCase.value, fit = false): void {
  chapterZoomLocked.value = false
  cameraShot.value = null
  overhead.value = true
  fitCurrentViewport.value = fit
  cameraBounds.value = { ...bounds }
  cameraInMainland.value = mainlandChina
  if (basemapMode.value === 'offline') scene.value?.fitBBox(bounds, flightDuration.value)
}

const selectionTarget = computed(() => {
  const selection = businessSelection.value
  if (!selection) return null
  let featureId: string | null = null
  let selectionRegion = selection.regionCode
  if (selection.kind === 'station') featureId = `station:${selection.stationId}`
  if (selection.kind === 'warning') {
    if (overviewEmbedded.value && !overviewWarningRows.value?.some(row => row.warning_id === selection.warningId)) return null
    if (!selectionRegion) {
      const warningList = overviewEmbedded.value ? overviewWarningRows.value : warnings.value
      selectionRegion = warningList?.find((warning) => warning.warning_id === selection.warningId)?.region_codes[0] ?? ''
    }
    featureId = `warning:${selection.warningId}@${selectionRegion}`
  }
  const feature = detailOf(layers.value, featureId)
  const regionAnchor = selectionRegion ? anchors.value.find((anchor) => anchor.code === selectionRegion) : undefined
  const matchingRegion = !selectionRegion || feature?.regionCode === selectionRegion
  const exactPoint = feature && matchingRegion && 'lonlat' in feature ? feature.lonlat : null
  const regionPoints = !exactPoint && selectionRegion
    ? layers.value.stations.filter((station) => station.regionCode === selectionRegion).map((station) => station.lonlat)
    : []
  const point = exactPoint ?? (selection.kind === 'region' ? regionAnchor : null)
  const extent = point ? bboxOfPoints([point]) : bboxOfPoints(regionPoints)
  return {
    featureId,
    selectionRegion,
    extent,
    note: !extent ? '当前对象暂无可核验的地图坐标。'
      : !point && selection.kind !== 'region' ? '当前对象暂无精确坐标，地图定位到该区划已登记的站点。' : '',
  }
})

// Compare the target, rather than the snapshot identity, so refreshes never steal the user's camera.
watch(() => JSON.stringify(selectionTarget.value), () => {
  const target = selectionTarget.value
  selectedId.value = target?.featureId ?? null
  if (overviewEmbedded.value) regionCode.value = target?.selectionRegion ?? ''
  if (overviewEmbedded.value) emit('unlocated', !!target && !target.extent)
  focusNote.value = target?.note ?? ''
  if (!target?.extent) return
  const { west, south, east, north } = target.extent
  const margin = overviewEmbedded.value ? 0.10 : 0.045
  stopTour()
  moveCamera({ west: west - margin, south: south - margin, east: east + margin, north: north + margin }, true, true)
}, { immediate: true, flush: 'post' })

function selectPreset(next: MapPreset): void {
  stopTour()
  const mode = weatherMode.value
  if (mode && next !== (mode === 'hourly' ? 'tibet' : 'gyirong')) closeWeather()
  if (preset.value !== next) {
    reconnectBasemap = canReconnect() && navigator.onLine === false
    preset.value = next
    if (returningFromAmapGlobe) basemapMode.value = resolveBasemap()
    returningFromAmapGlobe = false
    explorerOpen.value = basemapMode.value === 'offline' && !wideWorkspace.value
  }
  selectedId.value = null
  weatherPicked.value = null
  activeCaseSite.value = null
  focusNote.value = ''
  panelsCollapsed.value = !wideWorkspace.value
  statusCollapsed.value = false
  layersCollapsed.value = false
  mobilePane.value = null
  settingsOpen.value = false
  caseExpanded.value = false
  profileOpen.value = false
  if (basemapMode.value === 'offline') scene.value?.setHistoryVisible(isCase.value)
  visitChapter(0)
}

function choosePreset(next: MapPreset): void {
  selectPreset(next)
  saveMapQuery({
    view: next,
    mode: weatherMode.value ?? undefined,
    ...(!weatherOpen.value ? { at: undefined, compare: undefined } : {}),
  })
}

function visitChapter(index: number): void {
  const next = chapters.value[index]
  if (!next) return
  pendingGlobe = false
  if (returningFromAmapGlobe) {
    returningFromAmapGlobe = false
    basemapMode.value = resolveBasemap()
  }
  chapterIndex.value = index
  exploringGlobe.value = false
  activeCaseSite.value = next.site ?? null
  focusNote.value = ''
  selectedId.value = null
  if (!next.view) {
    if (tibetDisplay.value) {
      resetDisplayView(flightDuration.value)
      return
    }
    moveCamera(isCase.value ? GYIRONG_CASE.bounds : TIBET_RECTANGLE, !isCase.value, !isCase.value)
    return
  }
  const { target: { lon, lat }, rangeM } = next.view
  const halfSpan = rangeM / 165_000
  const caseOverview = isCase.value && index === 0
  cameraBounds.value = caseOverview
    ? { ...GYIRONG_CASE.bounds }
    : { west: lon - halfSpan, east: lon + halfSpan, south: lat - halfSpan * 0.64, north: lat + halfSpan * 0.64 }
  cameraInMainland.value = next.site?.mainlandChina ?? !isCase.value
  fitCurrentViewport.value = !caseOverview
  cameraShot.value = next.view
  chapterZoomLocked.value = !!next.site
  overhead.value = false
  if (basemapMode.value === 'offline') scene.value?.flyView(next.view, flightDuration.value)
}

function stopTour(): void {
  if (tourTimer !== undefined) window.clearTimeout(tourTimer)
  tourTimer = undefined
  touring.value = false
}

function interruptTour(): void {
  chapterZoomLocked.value = false
  if (touring.value) scene.value?.cancelFlight()
  stopTour()
}

function chooseChapter(index: number): void {
  stopTour()
  visitChapter(index)
}

function toggleTour(): void {
  if (touring.value) {
    stopTour()
    scene.value?.cancelFlight()
    return
  }
  profileOpen.value = false
  touring.value = true
  let index = 0
  const step = () => {
    visitChapter(index++)
    tourTimer = window.setTimeout(index < chapters.value.length ? step : stopTour, 5_200)
  }
  step()
}

function changePerspective(): void {
  stopTour()
  chapterZoomLocked.value = false
  overhead.value = !overhead.value
  scene.value?.orientView(overhead.value, flightDuration.value)
}

function resetDisplayView(duration = flightDuration.value): void {
  stopTour()
  chapterZoomLocked.value = false
  overhead.value = false
  cameraBounds.value = { ...TIBET_RECTANGLE }
  const aspect = (mapWidth.value || 1500) / (mapHeight.value || 820)
  const rangeM = TIBET_DISPLAY_VIEW.rangeM * (aspect < 1 ? 1.52 : aspect > 1.65 ? 1 : 1.13)
  const pitch = aspect < 1 ? -66 : TIBET_DISPLAY_VIEW.pitch
  scene.value?.flyView({ ...TIBET_DISPLAY_VIEW, rangeM, pitch }, duration)
}

function focusDisplayPlace(): void {
  if (selectedPlace.value) focusBusinessPoint(selectedPlace.value.lonlat)
}

function focusGlobe(): void {
  stopTour()
  chapterZoomLocked.value = false
  overhead.value = true
  exploringGlobe.value = true
  if (basemapMode.value === 'offline' && scene.value) {
    scene.value.flyView(globeView, flightDuration.value)
    return
  }
  if (basemapMode.value === 'amap') returningFromAmapGlobe = true
  pendingGlobe = true
  basemapWarning.value = ''
  basemapMode.value = 'offline'
}

function toggleProfile(): void {
  stopTour()
  profileOpen.value = !profileOpen.value
  if (!profileOpen.value || profileStatus.value === 'ready' || profileStatus.value === 'loading') return
  if (basemapMode.value === 'amap') {
    void loadProfile()
    return
  }
  const map = scene.value
  if (!map) {
    profileStatus.value = sceneError.value ? 'unavailable' : 'loading'
    return
  }
  void loadProfile(map)
}

async function loadProfile(map?: MapScene): Promise<void> {
  const request = ++profileRequest
  profileStatus.value = 'loading'
  try {
    const points = map
      ? await map.sampleProfile(upstream.lonlat, port.lonlat)
      : await (await import('@/components/map/viewer')).sampleLocalTerrainProfile(MAP_ASSET_PATHS.terrainReal, upstream.lonlat, port.lonlat)
    if (request !== profileRequest) return
    profile.value = points
    profileIndex.value = 0
    profileStatus.value = points.length > 0 ? 'ready' : 'unavailable'
  } catch {
    if (request === profileRequest) profileStatus.value = 'unavailable'
  }
}

function profileHeight(elevationM: number): string {
  const { min, max } = profileLimits.value
  return `${10 + 88 * (elevationM - min) / Math.max(1, max - min)}%`
}

function zoomMap(direction: 1 | -1): void {
  stopTour()
  if (scene.value) scene.value.zoomBy(direction, chapterZoomLocked.value ? cameraShot.value ?? undefined : undefined)
  else amapPanel.value?.zoomBy(direction)
}

function focusPortCloseup(): void {
  stopTour()
  const { lon, lat } = port.lonlat
  showFeature(port.id)
  moveCamera({ west: lon - 0.008, east: lon + 0.008, south: lat - 0.006, north: lat + 0.006 }, true, true)
  if (compact.value) caseExpanded.value = false
}

function focusAll(): void {
  stopTour()
  selectedId.value = null
  // 外接框由 entities.bboxOfPoints 算（纯函数、已单测），这里只决定相机去哪
  const points = layers.value.stations.map((feature) => feature.lonlat)
  const located = points.filter((point): point is NonNullable<typeof point> => point !== null).length
  // 总数要算上没有坐标的那批：它们只在「未定位清单」里，不在 stations 图层里。
  // 先前的文案对着 `points.length` 说"还没有在册站点"，而同一页的未定位清单写着
  // "站点无经纬度 × 6"——两处隔着几十像素互相打脸。
  const missingStations = unlocated.value.filter((item) => item.kind === 'station').length
  const box = bboxOfPoints(points)
  if (isCase.value) selectPreset('tibet')
  if (box) moveCamera(expandBBox(box))
  else moveCamera(TIBET_RECTANGLE)
  focusNote.value = focusAllNote(located, located + missingStations)
}

function onBrowserOffline(): void {
  machine.value = reduceOffline(machine.value, { type: 'browser_offline', at: Date.now() })
  if (basemapMode.value === 'amap') {
    reconnectBasemap = true
    onAmapFailure()
  }
}

function onBrowserOnline(): void {
  machine.value = reduceOffline(machine.value, { type: 'browser_online', at: Date.now() })
  if (reconnectBasemap && canReconnect()) {
    basemapWarning.value = ''
    basemapMode.value = resolveBasemap()
  }
  reconnectBasemap = false
  if (overviewEmbedded.value) void loadOverviewGeography()
  else if (mapActive.value) void load()
  void probeNetwork()
}

let dataTimer: number | undefined
let probeTimer: number | undefined

onMounted(() => {
  if (overviewEmbedded.value) {
    void loadOverviewGeography()
    void probeNetwork()
  } else refreshMap()
  void initScene()
  if (!overviewEmbedded.value) {
    dataTimer = window.setInterval(() => {
      if (autoRefresh.value && !loading.value && mapActive.value) void load()
    }, DATA_REFRESH_MS)
  }
  probeTimer = window.setInterval(() => {
    if (mapActive.value) void probeNetwork()
  }, PROBE_REFRESH_MS)
  window.addEventListener('offline', onBrowserOffline)
  window.addEventListener('online', onBrowserOnline)
})

onBeforeUnmount(() => {
  stopTour()
  profileRequest++
  loadSeq++
  sceneSeq++
  if (dataTimer) window.clearInterval(dataTimer)
  if (probeTimer) window.clearInterval(probeTimer)
  window.removeEventListener('offline', onBrowserOffline)
  window.removeEventListener('online', onBrowserOnline)
  scene.value?.destroy()
  scene.value = null
})

/** 主题翻转 → 场景换调色板并重画图元（图元色是 add 那一刻烤进去的，不重画就是半翻画面）。 */
watch(themeMode, (mode) => {
  scene.value?.setTheme(mode)
})
watch(mapActive, (active) => {
  if (!active) stopTour()
  scene.value?.setActive(active)
})
watch(visibleWeather, (layer) => scene.value?.setWeather(layer))
watch(scene, (map) => {
  if (map && profileOpen.value && profileStatus.value !== 'ready') void loadProfile(map)
})
watch(sceneError, (error) => {
  if (error && profileOpen.value && !scene.value) profileStatus.value = 'unavailable'
})
watch([scene, profileOpen, profile, profileIndex], ([map, open, samples, index]) => {
  map?.showProfile(open ? samples : EMPTY_PROFILE, index)
})
watch(() => route.query.view, (view) => {
  const next = routePreset(view)
  if (next !== preset.value) selectPreset(next)
})
watch(selectedPlace, (place) => scene.value?.setDisplayPlace(place))
watch(dragMode, (mode) => scene.value?.setDragMode(mode))
watch([tibetDisplay, localSatellite], ([terrain, satellite]) => {
  scene.value?.setTibetDisplay(terrain)
  scene.value?.setDisplaySatellite(satellite)
  if (businessSelection.value) return
  if (terrain) resetDisplayView()
  if (satellite) moveCamera(TIBET_RECTANGLE, true, true)
})
watch(() => route.query.mode, () => {
  const mode = linkedWeather()
  if (mode) changeWeatherMode(mode)
  else closeWeather()
})
watch(() => route.query.basemap, () => {
  basemapWarning.value = ''
  basemapMode.value = resolveBasemap()
})
watch(() => route.query.style, (style) => { amapStyle.value = style === 'road' ? 'road' : 'satellite' })

function chooseBasemap(mode: BasemapMode, query?: LocationQueryRaw): void {
  if (mode === basemapMode.value) {
    if (query) saveMapQuery({ basemap: mode, ...query })
    return
  }
  stopTour()
  reconnectBasemap = false
  pendingGlobe = false
  returningFromAmapGlobe = false
  exploringGlobe.value = false
  profileOpen.value = false
  if (profileStatus.value === 'loading') {
    profileRequest++
    profileStatus.value = 'idle'
  }
  basemapWarning.value = ''
  if (mode === 'amap' && !hasAmap) {
    basemapWarning.value = '当前部署未配置高德地图 Key，正在使用本地地形。'
    return
  }
  if (mode === 'amap' && basemapMode.value === 'offline') {
    const view = scene.value?.basemapSwitchBounds()
    if (view && view.east > view.west && view.east - view.west < 45 && view.north > view.south) {
      cameraBounds.value = view
      fitCurrentViewport.value = true
    }
  }
  basemapMode.value = mode
  saveMapQuery({ basemap: mode, ...query })
}

function chooseAmapStyle(style: AmapStyle): void {
  amapStyle.value = style
  saveMapQuery({ style: style === 'road' ? 'road' : undefined })
}

function chooseSatelliteDisplay(): void {
  closeWeather()
  const query = { mode: undefined, at: undefined, compare: undefined }
  if (hasAmap && navigator.onLine) {
    amapStyle.value = 'satellite'
    chooseBasemap('amap', { ...query, style: 'satellite' })
    return
  }
  exploringGlobe.value = false
  overhead.value = true
  chooseBasemap('offline', { ...query, style: 'satellite' })
}

function chooseTerrainDisplay(): void {
  if (tibetDisplay.value) return
  closeWeather()
  exploringGlobe.value = false
  chooseBasemap('offline', { style: undefined, mode: undefined, at: undefined, compare: undefined })
}

function onAmapFailure(): void {
  const useLocalSatellite = wideWorkspace.value && route.query.style === 'satellite'
  basemapWarning.value = useLocalSatellite ? '高德地图暂不可用，已切换到本地卫星影像。' : '高德地图暂不可用，已切换到离线地形。'
  basemapMode.value = 'offline'
  if (useLocalSatellite) saveMapQuery({ basemap: 'offline', style: 'satellite' })
}

watch(
  basemapMode,
  (mode) => {
    /**
     * 切到高德：`v-if` 会把 Cesium 的宿主 div 整个卸载掉，**连带把 canvas 一起带走**；
     * 而场景对象还活着（`scene.value !== null`），于是切回离线时既不重建、也没有画布可画——
     * 真机实测：宿主 692×490、`.cesium-widget` 不存在、画面只剩 `.map-host` 的深蓝背景。
     * 所以切走时必须销毁场景，切回时重建。
     */
    if (mode === 'amap') {
      sceneSeq++
      bbox.value = null
      weatherViewport.value = null
      zoom.value = 0
      scale.value = null
      reliefStatus.value = null
      globalTerrainVisible.value = false
      tilesLoading.value = false
      sceneLoading.value = false
      scene.value?.destroy()
      scene.value = null
      sceneInfo.value = null
      sceneError.value = null
      return
    }
    /**
     * 页面直接落在 'amap' 档（localStorage 记忆）时，挂载那刻 Cesium 宿主不存在，
     * initScene 在 `!host` 上早退、场景为 null；切回离线时宿主才出现——不在这里补建场，
     * 离线档就是永远转圈的"正在加载三维场景"（交付形态反而死了）。
     * 必须用 post：watch 默认先于渲染跑，那一刻宿主 div 还没挂上，`!host` 又会早退一次。
     */
    if (scene.value === null && sceneError.value === null) void initScene()
  },
  { flush: 'post' },
)

// 数据/视野变化 → 重算渲染计划并推给场景：plan 是 computed（纯函数产物），页面不手改图元。
watch(plan, (data) => {
  scene.value?.render(data)
})

// 显隐变化直接施加到 DataSource 上（viewer 内部按图层名持有 CustomDataSource）。
watch(visibility, (value) => {
  for (const layer of Object.keys(value) as PlanLayer[]) scene.value?.setLayerVisible(layer as LayerName, value[layer])
})
</script>

<template>
  <div
    ref="shellRef"
    class="map-shell"
    :class="{ 'is-embedded': embedded, 'is-overview-map': summaryTools, 'is-gyirong': isCase,
      'is-panels-collapsed': panelsCollapsed, 'is-compact': compact, 'is-amap': basemapMode === 'amap',
      'is-atlas-workspace': wideWorkspace, 'is-terrain-display': tibetDisplay,
      'is-status-collapsed': statusCollapsed, 'is-layers-collapsed': layersCollapsed,
      'is-rotating': dragMode === 'rotate',
      'is-exploring': showExplorer, 'is-weather-open': weatherOpen, 'is-rain-replay': rainReplay,
      'is-settings-open': settingsOpen, 'is-pane-open': compact && mobilePane !== null }"
    :style="{ '--map-bar-end': toolbarHeight > 0 ? `${toolbarHeight + 24}px` : '78px' }"
    @keydown.esc="onEscape"
  >
    <!-- 顶部悬浮工具条：标题 + 底图/区域/刷新/定位/自动刷新，半透明压在图上 -->
    <div ref="toolbarRef" class="map-floatbar">
      <PageHero
        v-if="!embedded && !wideWorkspace"
        class="map-floatbar__hero"
        hide-ridge
        :title="isCase ? '吉隆口岸地图' : '区域风险地图'"
        :badge="basemapSummary"
        caption="查看吉隆案例地形、卫星影像和全域监测图层。"
      />
      <h1 v-else-if="wideWorkspace" class="map-atlas-title">区域风险地图</h1>
      <span v-else class="map-basemap-badge">
        <span aria-hidden="true" />{{ basemapSummary }}
        <small v-if="geoHint" data-testid="map-geo-hint">{{ geoHint }}</small>
      </span>
      <a-button
        class="map-settings-toggle"
        :aria-expanded="settingsOpen"
        aria-controls="map-tools"
        data-testid="map-settings"
        @click="toggleSettings"
      >
        <template #icon><SettingOutlined aria-hidden="true" /></template>
        <span class="map-settings-label">地图设置</span>
      </a-button>
      <div v-if="!summaryTools" v-glide class="map-weather-controls" role="group" aria-label="天气图层">
        <template v-if="isCase">
          <button type="button" aria-controls="map-weather" :aria-pressed="weatherMode === 'case'" @click="toggleWeather('case')">案例同期</button>
          <button type="button" aria-controls="map-weather" :aria-pressed="weatherMode === 'daily'" @click="toggleWeather('daily')">历史对照</button>
          <button type="button" aria-controls="map-weather" :aria-pressed="weatherMode === 'current' || weatherMode === 'rain'" @click="toggleWeather('rain')">
            <CloudOutlined aria-hidden="true" /> 当前天气
          </button>
        </template>
        <button v-else type="button" aria-controls="map-weather" :aria-pressed="weatherMode === 'hourly'" @click="toggleWeather('hourly')">
          <BarChartOutlined aria-hidden="true" /> 县域小时降水
        </button>
      </div>
      <div v-if="!summaryTools" v-glide class="map-preset" role="group" aria-label="地图视野">
        <button type="button" :aria-pressed="isCase" @click="choosePreset('gyirong')">吉隆案例</button>
        <button type="button" :aria-pressed="!isCase" @click="choosePreset('tibet')">西藏全域</button>
      </div>
      <div v-if="wideWorkspace" v-glide class="map-preset map-basemap-toggle" role="group" aria-label="地图显示方式">
        <button type="button" :aria-pressed="basemapMode === 'amap' || localSatellite" @click="chooseSatelliteDisplay">卫星地图</button>
        <button type="button" :aria-pressed="tibetDisplay" @click="chooseTerrainDisplay">
          <AppstoreOutlined aria-hidden="true" /> 3D 地形
        </button>
      </div>
      <button v-if="wideWorkspace" type="button" class="map-explorer-toggle" @click="selectPreset('tibet')">
        <AimOutlined aria-hidden="true" /> 全域视角
      </button>
      <button v-else-if="!summaryTools" type="button" class="map-explorer-toggle" aria-controls="map-explorer" :aria-expanded="showExplorer" @click="toggleExplorer">
        <CompassOutlined aria-hidden="true" /> {{ isCase ? '案例视角' : '全域视角' }}
      </button>
      <a-button
        v-if="!summaryTools && panelsCollapsed && !compact && !weatherOpen"
        class="map-expand-btn"
        aria-controls="map-layers"
        data-testid="toggle-panels-expand"
        @click="stopTour(); closeSettings(); panelsCollapsed = false"
      >
        <template #icon><AppstoreOutlined aria-hidden="true" /></template>
        图层与状态
      </a-button>
      <div v-if="wideWorkspace && !compact && !panelsCollapsed && (statusCollapsed || layersCollapsed)" class="map-panel-reopen" role="group" aria-label="展开地图面板">
        <button v-if="statusCollapsed" type="button" aria-controls="map-status" @click="statusCollapsed = false">数据状态</button>
        <button v-if="layersCollapsed" type="button" aria-controls="map-layers" @click="layersCollapsed = false">要素详情</button>
      </div>
      <div v-show="settingsOpen" id="map-tools" class="map-floatbar__tools" role="region" aria-label="地图设置">
        <header v-if="isCase && !embedded" class="map-tools-head">
          <strong>地图设置</strong>
          <button type="button" aria-label="关闭地图设置" @click="closeSettings(true)"><CloseOutlined /></button>
        </header>
        <div role="status" class="map-overlay-status" data-testid="map-overlay-status">
          <span>区域定位点 {{ geoState.anchors }}</span>
          <span>灾害分区 {{ geoState.zones }}</span>
        </div>
        <a-radio-group :value="basemapMode" v-glide class="map-engine-choice" size="small" button-style="solid" aria-label="底图来源" data-testid="basemap-mode" @update:value="chooseBasemap">
          <a-radio-button value="amap">高德地图</a-radio-button>
          <a-radio-button value="offline">本地地形</a-radio-button>
        </a-radio-group>
        <a-radio-group v-if="basemapMode === 'amap'" :value="amapStyle" v-glide class="map-engine-choice" size="small" button-style="solid" aria-label="高德底图样式" @update:value="chooseAmapStyle">
          <a-radio-button value="satellite">卫星影像</a-radio-button>
          <a-radio-button value="road">道路地图</a-radio-button>
        </a-radio-group>
        <a-select v-if="!isCase || embedded" v-model:value="regionCode" class="map-region" show-search option-filter-prop="label" placeholder="全部区域" aria-label="区域" @change="changeRegion">
          <a-select-option value="" label="全部区域">全部区域</a-select-option>
          <a-select-option v-for="code in regionOptions" :key="code" :value="code" :label="regionLabel(code)">{{ regionLabel(code) }}</a-select-option>
        </a-select>
        <a-select v-if="!isCase" :value="detail?.kind === 'station' ? detail.id : undefined" class="map-region"
          show-search option-filter-prop="label" placeholder="查找站点" aria-label="查找站点" @change="(value: unknown) => selectFeature(String(value))">
          <a-select-option v-for="station in layers.stations" :key="station.id" :value="station.id" :label="`${station.title} ${station.stationId}`">
            {{ station.title }} · {{ station.stationId }}
          </a-select-option>
        </a-select>
        <a-button :loading="loading" @click="refreshMap">
          <template #icon><ReloadOutlined aria-hidden="true" /></template>
          刷新
        </a-button>
        <a-button v-if="basemapMode === 'offline' && (!isCase || embedded)" @click="focusAll">
          <template #icon><AimOutlined aria-hidden="true" /></template>
          定位站点
        </a-button>
        <div v-if="!overviewEmbedded" class="map-auto-refresh">
          <a-switch v-model:checked="autoRefresh" aria-label="自动刷新" />
          <span class="muted">30 秒自动刷新</span>
        </div>
        <a-button size="small" @click="copyMapLink"><template #icon><LinkOutlined aria-hidden="true" /></template>分享视图</a-button>
        <input v-if="shareOpen" class="map-share-link" readonly :value="shareHref" aria-label="地图分享链接" @focus="($event.target as HTMLInputElement).select()" />
      </div>
    </div>

    <!-- 提示：加载告警与"定位退不回全局"的原因，压在工具条下方 -->
    <div v-if="focusNote || basemapWarning || refreshErrors.length" class="map-floatnotes">
      <a-alert v-if="refreshErrors.length" type="warning" show-icon :message="refreshErrors.join(' ')" data-testid="map-stale" />
      <a-alert v-if="basemapWarning" type="warning" show-icon :message="basemapWarning" />
      <!-- 定位这颗按钮先前点了没反应也不解释；现在把"退不回全局视野的原因"说一句 -->
      <p v-if="focusNote" class="muted" data-testid="focus-note">{{ focusNote }}</p>
    </div>

    <!-- 地图铺满整块，左右列与顶部条都是悬浮层 -->
    <div class="map-frame" @pointerdown.capture="onMapPointer" @wheel.capture="interruptTour">
      <div v-if="tibetDisplay" class="map-terrain-backdrop" aria-hidden="true" />
      <!-- 高德 JS API 是另一套渲染引擎，与 Cesium 不叠在同一块画布上：整块换表面 -->
      <AmapMap
        v-if="basemapMode === 'amap'"
        :key="preset"
        ref="amapPanel"
        :plan="plan"
        :selected-id="selectedId"
        :visibility="visibility"
        :camera="amapCamera"
        :basemap-style="amapStyle"
        :compact="compact"
        :historical-sites="isCase ? GYIRONG_CASE.sites : undefined"
        :weather="visibleWeather"
        :profile="isCase && profileOpen ? profile : EMPTY_PROFILE"
        :profile-index="profileIndex"
        @view="updateMapView"
        @select="selectFeature"
        @failure="onAmapFailure"
      />
      <template v-else>
        <div ref="host" class="map-host" />
        <div v-if="!sceneInfo && !sceneError" class="map-placeholder" role="status">
          <div class="map-placeholder__card">
            <p class="map-placeholder__title">正在准备离线地图</p>
            <p class="map-placeholder__desc">加载期间仍可查看图层和数据状态。</p>
          </div>
        </div>
        <div v-if="sceneError" class="map-placeholder">
          <div class="map-placeholder__card">
            <p class="map-placeholder__title">三维地图加载失败</p>
            <p class="map-placeholder__desc">图层和数据状态仍可查看。</p>
            <a-button size="small" @click="initScene">重试地图</a-button>
            <details class="map-technical-error">
              <summary>查看原因</summary>
              <p class="hint">{{ sceneError }}</p>
            </details>
          </div>
        </div>
      </template>
    </div>

    <div v-if="tibetDisplay && (!compact || mobilePane === null)" v-glide class="map-atlas-navigation" role="group" aria-label="三维地图操作">
      <button type="button" :aria-pressed="dragMode === 'rotate'" title="拖动旋转视角" @click="dragMode = 'rotate'"><CompassOutlined /> 旋转</button>
      <button type="button" :aria-pressed="dragMode === 'pan'" title="拖动平移地图" @click="dragMode = 'pan'"><AimOutlined /> 平移</button>
      <button type="button" :aria-pressed="overhead" @click="changePerspective"><DownOutlined /> {{ overhead ? '倾斜' : '俯视' }}</button>
      <button type="button" @click="resetDisplayView()"><ReloadOutlined /> 重置视角</button>
    </div>
    <div v-if="tibetDisplay && (!compact || mobilePane === null)" class="map-atlas-zoom" role="group" aria-label="指北针与缩放">
      <button type="button" class="map-atlas-compass" aria-label="恢复正北" title="恢复正北"
        @click="scene?.orientView(overhead, flightDuration, 0)">
        <span :style="{ transform: `rotate(${-compassHeading}deg)` }" aria-hidden="true"><b>N</b><i /></span>
      </button>
      <div class="map-atlas-zoom__stepper">
        <button type="button" aria-label="放大地图" @click="zoomMap(1)"><PlusOutlined /></button>
        <button type="button" aria-label="缩小地图" @click="zoomMap(-1)"><MinusOutlined /></button>
      </div>
    </div>
    <div v-else-if="!tibetDisplay && (summaryTools || (!settingsOpen || (isCase && !compact)) && (weatherOpen || (compact ? mobilePane === null : panelsCollapsed || localSatellite)))" class="map-camera-controls" role="group" aria-label="地图视角">
      <button v-if="!localSatellite" type="button" :aria-label="overhead ? '切换倾斜视角' : '切换俯视视角'" :title="overhead ? '切换倾斜视角' : '切换俯视视角'" @click="changePerspective">
        <CompassOutlined aria-hidden="true" />
      </button>
      <button type="button" aria-label="放大地图" title="放大地图" @click="zoomMap(1)"><PlusOutlined aria-hidden="true" /></button>
      <button type="button" aria-label="缩小地图" title="缩小地图" @click="zoomMap(-1)"><MinusOutlined aria-hidden="true" /></button>
      <button type="button" :aria-label="isCase ? '重置吉隆视野' : '重置西藏全域视野'" :title="isCase ? '重置吉隆视野' : '重置西藏全域视野'" @click="selectPreset(preset)"><AimOutlined aria-hidden="true" /></button>
    </div>

    <template v-if="visibleWeather.comparison && basemapMode === 'offline'">
      <div class="map-split-line" :style="{ left: rainSplit + '%' }" aria-hidden="true" />
      <label class="map-split-slider">对照分界<input v-model.number="rainSplit" type="range" min="10" max="90" aria-label="左右对照分界" /></label>
    </template>
    <div v-show="rainReplay" id="map-rain-replay" class="map-rain-dock" />
    <MapWeatherPanel
      class="map-weather-position" :mode="weatherMode" :picked="weatherPicked" :compact="compact" :warnings-visible="visibility.warnings"
      :split-comparison="basemapMode === 'offline'" :split="rainSplit / 100"
      @close="closeWeatherPanel" @layer="weatherLayer = $event" @mode="chooseWeatherMode"
      @profile="toggleProfile" @position="weatherPosition = $event"
      @fit="fitWeather" @toggle-risk="onToggle('warnings', !visibility.warnings)"
    />

    <aside v-if="showExplorer" id="map-explorer" class="map-case" :class="{ 'is-profile-only': profileOnly }" aria-labelledby="map-case-title" data-testid="map-explorer">
      <header class="map-case__heading">
        <div>
          <div class="map-case__meta">
            <template v-if="isCase">历史案例 <time :datetime="GYIRONG_CASE.date">{{ GYIRONG_CASE.date }}</time></template>
            <template v-else>全域地形</template>
          </div>
          <h2 :id="profileOnly ? undefined : 'map-case-title'">{{ isCase ? '吉隆口岸冰岩崩–泥石流' : '西藏全域探索' }}</h2>
        </div>
        <button type="button" class="map-case__play" :aria-pressed="touring" @click="toggleTour">
          <PauseOutlined v-if="touring" aria-hidden="true" /><PlayCircleOutlined v-else aria-hidden="true" />
          {{ touring ? '停止巡览' : '飞行巡览' }}
        </button>
      </header>
      <div v-glide class="map-chapters" role="group" aria-label="巡览镜头">
        <button v-for="(item, index) in chapters" :key="item.title" type="button"
          :aria-label="item.site?.action ?? item.title" :aria-pressed="index === chapterIndex" @click="chooseChapter(index)">
          {{ item.title }}
        </button>
      </div>
      <p class="map-case__note" aria-live="polite">{{ activeCaseSite?.note ?? chapter.caption }}</p>
      <div class="map-case__actions">
        <button v-if="isCase" type="button" :aria-pressed="profileOpen" aria-controls="map-profile" @click="toggleProfile">
          <BarChartOutlined aria-hidden="true" /> 高程剖面
        </button>
        <button v-if="isCase" type="button" :aria-expanded="caseExpanded" aria-controls="map-case-details" @click="caseExpanded = !caseExpanded">
          <DownOutlined aria-hidden="true" /> 案例资料
        </button>
        <button v-else type="button" @click="chooseWeatherMode('hourly')"><CloudOutlined aria-hidden="true" /> 小时雨量回放</button>
        <button v-if="!isCase" type="button" @click="focusAll"><AimOutlined aria-hidden="true" /> 定位站点</button>
        <button v-if="!isCase" type="button" @click="focusGlobe"><CompassOutlined aria-hidden="true" /> 地球视图</button>
      </div>
      <section v-if="profileOpen" id="map-profile" class="map-profile" aria-label="上游至口岸高程剖面" data-testid="map-profile">
        <div class="map-profile__head"><strong :id="profileOnly ? 'map-case-title' : undefined">上游至口岸直线测线</strong>
          <button v-if="profileOnly" type="button" class="map-case__play" @click="toggleProfile">收起</button>
        </div>
        <template v-if="profilePoint">
          <div class="map-profile__bars" aria-hidden="true">
            <i v-for="(point, index) in profile" :key="point.distanceM" :style="{ height: profileHeight(point.elevationM) }"
              :class="{ 'is-selected': index === profileIndex }" />
          </div>
          <input v-model.number="profileIndex" type="range" min="0" :max="profile.length - 1" aria-label="高程剖面采样点"
            :aria-valuetext="`${(profilePoint.distanceM / 1000).toFixed(1)} 公里，${Math.round(profilePoint.elevationM)} 米`" />
          <div class="map-profile__readout" data-testid="map-profile-reading">
            <span>距上游 {{ (profilePoint.distanceM / 1000).toFixed(1) }} km</span><strong>{{ Math.round(profilePoint.elevationM).toLocaleString('zh-CN') }} m</strong>
          </div>
          <p>高程来自本地 DEM。</p>
        </template>
        <p v-else role="status">{{ profileStatus === 'loading' ? '正在从地形瓦片采样…' : '高程暂不可用。可收起后重新采样。' }}</p>
      </section>
      <div v-if="isCase && caseExpanded" id="map-case-details" class="map-case__details">
        <p>尼泊尔蓝塘里壤峰北坡冰岩崩，碎屑沿沟道下泄，经普热普强藏布、东林藏布，冲击吉隆口岸。</p>
        <dl class="map-case__metrics">
          <div><dt>沿沟道传播</dt><dd>约 22 km</dd></div>
          <div><dt>启动区海拔</dt><dd>约 5,200 m</dd></div>
        </dl>
        <div class="map-case__sources" aria-label="案例资料">
          <a v-for="source in GYIRONG_CASE.sources" :key="source.url" :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.label }} ↗</a>
          <a :href="gyirongGeography.source" target="_blank" rel="noopener noreferrer">路网和水系 ↗</a>
        </div>
      </div>
    </aside>

    <div v-if="isCase && (!compact || (!settingsOpen && mobilePane === null && !weatherOpen)) && (scale || outsideDetailedTerrain || (basemapMode === 'amap' && zoom >= 13 && chapterIndex !== 2))" class="map-reference">
      <div v-if="scale" class="map-reference__scale" :aria-label="`地图中心比例尺 ${scaleText}`" title="以地图中心的横向距离计算">
        <span>{{ scaleText }}</span>
        <i :style="{ width: `${scale.width}px` }" />
      </div>
      <div v-if="detailedTerrainVisible" class="map-reference__contours">
        <span class="map-reference__ramp" :style="{ backgroundImage: terrainRamp }" role="img" aria-label="海拔低到高的颜色" />
        <span>{{ gyirongRelief.contourIntervalM }} m 等高距</span>
      </div>
      <a v-if="closeupSource" class="map-reference__return" :href="closeupSource.catalog" target="_blank" rel="noopener noreferrer" :title="`成像 ${closeupSource.capturedAt}`">
        {{ closeupSource.provider }} · {{ closeupSource.resolutionM }} m · {{ closeupSource.capturedAt }} ↗
      </a>
      <button v-else-if="basemapMode === 'amap' && zoom >= 13" type="button" class="map-reference__return" @click="focusPortCloseup">
        <AimOutlined aria-hidden="true" /> 口岸近景
      </button>
      <button
        v-if="(detailedTerrainVisible || closeupSource) && (activeCaseSite || (scale && scale.meters <= 200))"
        type="button"
        class="map-reference__return"
        @click="chooseBasemap('amap')"
      >
        看高德卫星
      </button>
      <button v-if="outsideDetailedTerrain" type="button" class="map-reference__return" @click="selectPreset('gyirong')">
        <AimOutlined aria-hidden="true" />
        返回吉隆地形
      </button>
    </div>

    <!-- 左列：离线状态 + 未定位清单 + 未渲染的几何 -->
    <div
      id="map-status"
      v-show="compact ? mobilePane === 'status' : !wideWorkspace || !statusCollapsed"
      class="map-float-col map-float-col--left"
      :inert="!compact && panelsCollapsed"
    >
      <a-alert v-if="basemapWarning" type="warning" show-icon :message="basemapWarning" />
      <details v-if="notes.length && !wideWorkspace" class="map-data-issues">
        <summary>区域资料与数据状态</summary>
        <ul class="map-diagnostic"><li v-for="note in notes" :key="note">{{ note }}</li></ul>
      </details>
      <MapStatusPanel
        :display="wideWorkspace"
        :collapsible="!compact"
        :plotted="plottedTotal"
        :status="machine.status"
        :status-reason="machine.reason"
        :basemap-message="basemapMode === 'amap' ? basemapSummary : localSatellite ? '本地卫星影像' : wideWorkspace && sceneInfo ? '本地地形影像' : sceneInfo?.basemapMessage ?? '等待地图加载'"
        :terrain-message="basemapMode === 'amap' ? (amapStyle === 'satellite' ? '高德在线地形' : '路网视图 · 地形未开启') : wideWorkspace && sceneInfo?.terrainMode === 'quantized-mesh' ? 'Mapzen 高程瓦片' : sceneInfo?.terrainMessage ?? '等待地图加载'"
        :unlocated="unlocated"
        :rejected="layers.rejected"
        :zoom="zoom"
        :loading="loading"
        :scene-error="sceneError"
        @refresh="refreshMap"
        @select="selectFeature"
        @collapse="statusCollapsed = true"
      >
        <template v-if="notes.length" #diagnostics>
          <ul class="map-diagnostic"><li v-for="note in notes" :key="note">{{ note }}</li></ul>
        </template>
      </MapStatusPanel>
    </div>

    <!-- 右列：图层 + 风险筛选 + 要素详情；收起/展开按钮挂在「要素详情」卡右下角 -->
    <div
      id="map-layers"
      v-show="compact ? mobilePane === 'layers' : !wideWorkspace || !layersCollapsed"
      class="map-float-col map-float-col--right"
      :inert="!compact && panelsCollapsed"
    >
      <MapLayersPanel
        :display="wideWorkspace"
        :counts="counts"
        :visibility="visibility"
        :clustered="plan.clustered"
        :risk-filter="riskFilter"
        :risk-counts="riskCounts"
        :counts-total="countsTotal"
        :detail="detail"
        @toggle="onToggle"
        @toggle-risk="onToggleRisk"
      >
        <template v-if="wideWorkspace" #heading-action>
          <button type="button" class="map-atlas-close" :aria-label="compact ? '关闭图层与详情' : '收起图层与详情'"
            @click="compact ? mobilePane = null : layersCollapsed = true"><RightOutlined aria-hidden="true" /></button>
        </template>
        <template v-if="tibetDisplay" #display-detail>
          <div v-if="selectedPlace" class="map-place-summary">
            <div class="map-place-title"><EnvironmentOutlined aria-hidden="true" /> {{ selectedPlace.label }} · 行政区划</div>
            <p>{{ selectedPlace.lonlat.lon.toFixed(3) }}°E · {{ selectedPlace.lonlat.lat.toFixed(3) }}°N</p>
            <button type="button" @click="focusDisplayPlace"><AimOutlined aria-hidden="true" /> 定位到此处</button>
          </div>
          <select :value="selectedPlace?.id ?? ''" class="map-place-picker" aria-label="选择行政区划"
            @change="showFeature(($event.target as HTMLSelectElement).value)">
            <option value="" disabled>选择行政区划</option>
            <option v-for="place in TIBET_PLACES" :key="place.id" :value="place.id">{{ place.label }}</option>
          </select>
        </template>
        <template #detail-action>
          <RouterLink v-if="detail && 'warningId' in detail" class="map-evidence-link"
            :to="{ path: '/data-processing', query: { warning: detail.warningId } }">数据使用回执 →</RouterLink>
          <a-button
            v-if="!compact && !wideWorkspace"
            class="map-panel-toggle"
            size="small"
            :aria-pressed="panelsCollapsed"
            title="收起两侧面板，只看地图"
            data-testid="toggle-panels"
            @click="panelsCollapsed = true"
          >
            收起 »
          </a-button>
        </template>
      </MapLayersPanel>
    </div>

    <div v-if="!summaryTools && compact && !weatherOpen" v-glide class="map-pane-switch" role="group" aria-label="地图面板">
      <a-button :aria-pressed="mobilePane === 'layers'" aria-controls="map-layers" @click="toggleMobilePane('layers')">
        <template #icon><AppstoreOutlined aria-hidden="true" /></template>
        图层与详情
      </a-button>
      <a-button :aria-pressed="mobilePane === 'status'" aria-controls="map-status" @click="toggleMobilePane('status')">
        <template #icon><InfoCircleOutlined aria-hidden="true" /></template>
        数据状态
      </a-button>
    </div>

    <div v-if="summaryTools ? plottedTotal || unlocated.length || tilesLoading : !isCase || embedded || tilesLoading"
      class="scene-bar" :class="{ 'is-compact': compact }" v-show="!compact || (mobilePane === null && !weatherOpen)">
      <!-- 视野与缩放是 Cesium 相机的量，高德档下没有这两个数，别摆一个假"未就绪" -->
      <span v-if="!wideWorkspace && !compact && !isCase && basemapMode === 'offline'">
        视野：{{
          bbox
            ? `${bbox.west.toFixed(2)}, ${bbox.south.toFixed(2)} → ${bbox.east.toFixed(2)}, ${bbox.north.toFixed(2)}`
            : '未就绪'
        }}
      </span>
      <span v-if="summaryTools && (plottedTotal || unlocated.length)">已定位 {{ plottedTotal }}<template v-if="unlocated.length"> · 未定位 {{ unlocated.length }}</template></span>
      <span v-else-if="!summaryTools && (!isCase || embedded)">业务上图 {{ plottedTotal }} · 未定位 {{ unlocated.length }}</span>
      <span v-if="!wideWorkspace && !compact && !isCase && basemapMode === 'offline'">· 缩放 {{ zoom }}</span>
      <span v-if="!compact && plan.clustered" class="hint">· 已按网格聚合（圆点上的数字=该格要素数）</span>
      <!-- 底图来源与坐标系要说在画面上：只写在代码注释里，看图的人无从知道落点被纠过偏 -->
      <span v-if="compact && !summaryTools" class="hint">· {{ basemapSummary }}</span>
      <span v-if="basemapMode === 'offline' && tilesLoading" class="scene-bar__loading">地形瓦片加载中</span>
    </div>
  </div>
</template>

<style scoped>
/* —— 全屏地图壳：铺满顶栏以下，所有信息都是浮层 —— */
.map-shell {
  --map-toolbar-face: var(--aeg-color-map-floatbar-bg);
  --map-accent: var(--aeg-color-overview-accent);
  --map-panel-line: var(--aeg-color-map-panel-border);
  position: relative;
  height: 100%;
  min-height: 400px;
  overflow: hidden;
}
.map-shell.is-embedded { isolation: isolate; }
.is-overview-map .map-floatbar { justify-content: space-between; }
.is-overview-map.is-compact .map-basemap-badge { display: inline-flex; }
.map-shell.is-overview-map.is-compact .map-camera-controls { bottom: 56px; }
.is-overview-map .map-camera-controls { inset-inline-end: var(--aeg-space-s3); }
.is-overview-map .map-floatnotes { left: var(--aeg-space-s3); right: var(--aeg-space-s3); }
.is-overview-map .scene-bar.is-compact { bottom: 30px; }

/* 顶部悬浮条（对应参考图地图内的「运维区域」横条） */
.map-floatbar {
  position: absolute;
  top: var(--aeg-space-s3);
  left: var(--aeg-space-s3);
  right: var(--aeg-space-s3);
  z-index: 6;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  pointer-events: none;
}
.map-floatbar > * { pointer-events: auto; }
.map-floatbar__hero {
  flex: 0 1 auto;
  min-width: 0;
  min-height: 38px;
  align-content: center;
  padding: 5px 10px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-lg);
  background: var(--map-toolbar-face);
}
.map-basemap-badge {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 8px 10px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-lg);
  background: var(--map-toolbar-face);
  color: var(--aeg-color-map-floatbar-text-muted);
  font-size: var(--aeg-font-sm);
  white-space: nowrap;
}
.map-basemap-badge small {
  font-size: 12px;
  padding-inline-start: 7px;
  border-inline-start: 1px solid var(--map-panel-line);
}
.map-overlay-status {
  display: flex;
  gap: 6px 14px;
  flex-wrap: wrap;
  font-size: 13px;
  line-height: 1.5;
}
@container (max-width: 370px) {
  .map-basemap-badge { flex-wrap: wrap; max-width: 160px; }
  .map-basemap-badge small { width: 100%; padding-inline-start: 0; border: 0; }
}
.map-basemap-badge > span {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--map-accent);
}
.map-floatbar :is(.map-settings-toggle, .map-expand-btn).ant-btn-default {
  order: 5;
  min-height: 38px;
  color: var(--aeg-color-map-floatbar-text);
  border-color: var(--map-panel-line);
  background: var(--map-toolbar-face);
}
.map-floatbar :is(.map-settings-toggle, .map-expand-btn).ant-btn-default:is(:hover, [aria-expanded='true']) {
  color: var(--aeg-color-map-floatbar-text);
  border-color: color-mix(in srgb, var(--map-accent) 55%, var(--map-panel-line));
  background: color-mix(in srgb, var(--map-accent) 13%, var(--map-toolbar-face));
}
/* 页头收进悬浮条：只留标题与徽标，说明句已在 title 提示里 */
.map-floatbar :deep(.page-head) {
  margin: 0;
}
.map-floatbar :deep(.page-head__row) {
  gap: var(--aeg-space-s2);
}
.map-floatbar :deep(.page-head__title) {
  font-size: var(--aeg-font-md);
}
.map-floatbar :deep(.page-head__caption) {
  display: none;
}
.map-floatbar__tools {
  display: flex;
  order: 6;
  flex: 1 1 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aeg-space-s2);
  min-width: 0;
  max-width: 100%;
  padding: 9px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-lg);
  background: var(--map-toolbar-face);
}
.map-tools-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  color: var(--aeg-color-map-floatbar-text);
  font-size: var(--aeg-font-md);
}
.map-tools-head button {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.map-tools-head button:hover { background: var(--aeg-color-sunken); }
.map-shell.is-gyirong:not(.is-embedded, .is-compact) .map-floatbar {
  gap: var(--aeg-space-s2);
  flex-wrap: wrap;
  min-height: 50px;
  padding: 5px 7px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-xl);
  background: var(--map-toolbar-face);
  box-shadow: var(--aeg-shadow-md);
}
.map-shell.is-gyirong:not(.is-embedded, .is-compact) .map-floatbar__hero {
  flex: 0 0 auto;
  padding-inline-end: var(--aeg-space-s3);
  border: 0;
  border-inline-end: 1px solid var(--map-panel-line);
  border-radius: 0;
  background: transparent;
}
.map-shell.is-gyirong:not(.is-embedded, .is-compact) .map-floatbar__tools {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  width: min(340px, 100%);
  gap: 8px;
  padding: 12px;
  box-shadow: var(--aeg-shadow-lg);
}
.map-shell.is-gyirong:not(.is-embedded, .is-compact) .map-engine-choice { width: 100%; }
.map-shell.is-gyirong:not(.is-embedded, .is-compact) .map-engine-choice :deep(.ant-radio-button-wrapper) {
  min-width: 50%;
  min-height: 34px;
  line-height: 32px;
  text-align: center;
}
.map-shell.is-gyirong.is-settings-open:not(.is-embedded) :is(.map-weather-position, .map-float-col) { visibility: hidden; }
.map-shell.is-gyirong.is-rain-replay:not(.is-compact) .map-case {
  max-height: calc(100% - var(--map-bar-end) - 208px);
}
.map-weather-controls {
  order: 3;
  margin-inline-start: auto;
  display: inline-flex;
  gap: var(--aeg-space-s1);
  padding: 3px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-map-floatbar-bg);
}
.map-weather-controls button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--aeg-space-s1);
  min-height: 30px;
  padding-inline: var(--aeg-space-s2);
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-map-panel-text);
  font: inherit;
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
}
.map-weather-controls button:is(:hover, [aria-pressed='true']) {
  border-color: color-mix(in srgb, var(--aeg-color-overview-accent) 57%, var(--aeg-color-map-panel-border));
  background: color-mix(in srgb, var(--aeg-color-overview-accent) 18%, var(--aeg-color-map-panel-bg));
}
.map-weather-controls button:focus-visible { outline: 2px solid var(--aeg-color-overview-accent); }
.is-compact .map-weather-controls button { min-height: 36px; }
.map-rain-dock {
  position: absolute;
  z-index: 6;
  inset-inline: var(--aeg-space-s3) calc(var(--aeg-space-s3) + 68px);
  bottom: 64px;
  pointer-events: none;
}
.map-rain-dock > :deep(*) { pointer-events: auto; }
.map-share-link {
  flex-basis: min(600px, 100%);
  min-height: 32px;
  padding-inline: 8px;
  background: var(--map-toolbar-face);
  color: var(--aeg-color-map-floatbar-text);
  border: 1px solid var(--map-panel-line);
  border-radius: 6px;
}
.map-split-line {
  position: absolute;
  z-index: 4;
  inset-block: 0;
  width: 2px;
  background: var(--aeg-color-action-bg-hover);
  box-shadow: 0 0 0 1px var(--aeg-color-deep-space);
  pointer-events: none;
}
.map-split-slider {
  position: absolute;
  z-index: 6;
  inset-inline-start: 50%;
  bottom: 206px;
  transform: translateX(-50%);
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 9px;
  color: var(--aeg-color-map-floatbar-text);
  background: var(--map-toolbar-face);
  border: 1px solid var(--map-panel-line);
  border-radius: 8px;
  white-space: nowrap;
  font-size: var(--aeg-font-sm);
}
.map-split-slider input { width: clamp(85px, 14vw, 204px); }
.map-evidence-link { color: var(--aeg-color-brand-hover); font-size: var(--aeg-font-sm); }
.is-rain-replay:not(.is-compact) :is(.map-reference, .map-camera-controls) { bottom: 208px; }
.map-weather-position {
  position: absolute;
  z-index: 7;
  top: var(--map-bar-end);
  right: var(--aeg-space-s3);
  width: min(326px, calc(100% - 24px));
  max-height: calc(100% - var(--map-bar-end) - 145px);
}
.is-rain-replay:not(.is-compact) .map-weather-position {
  max-height: calc(100% - var(--map-bar-end) - 208px);
}
.is-compact .map-weather-position {
  top: auto;
  bottom: 29px;
  inset-inline: var(--aeg-space-s3);
  width: auto;
  max-height: min(54%, calc(100% - var(--map-bar-end) - 75px));
}
.is-compact.is-rain-replay .map-rain-dock { bottom: 24px; inset-inline: var(--aeg-space-s3); }
.is-compact.is-rain-replay .map-weather-position {
  bottom: 124px;
  max-height: min(43%, calc(100% - var(--map-bar-end) - 166px));
}
.is-compact.is-weather-open .map-camera-controls {
  top: var(--map-bar-end);
  bottom: auto;
}
.map-shell.is-weather-open:not(.is-compact) .map-camera-controls { right: calc(326px + 2 * var(--aeg-space-s3)); }
:global(.app-shell:has(.map-shell.is-compact.is-weather-open) .assistant-dock:not(.is-open)) {
  visibility: hidden;
}
.map-preset {
  order: 1;
  display: inline-flex;
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--map-toolbar-face);
}
.map-preset button {
  min-height: 30px;
  padding: 0 var(--aeg-space-s3);
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-map-floatbar-text-muted);
  font: inherit;
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
}
.map-preset button[aria-pressed='true'] {
  border-color: color-mix(in srgb, var(--aeg-color-overview-accent), transparent 68%);
  background: color-mix(in srgb, var(--aeg-color-overview-accent), var(--aeg-color-map-floatbar-bg) 86%);
  color: var(--aeg-color-map-floatbar-text);
}
.map-explorer-toggle {
  order: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 38px;
  padding-inline: 10px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-lg);
  background: var(--map-toolbar-face);
  color: var(--aeg-color-map-floatbar-text);
  font: inherit;
  font-size: var(--aeg-font-sm);
  white-space: nowrap;
  cursor: pointer;
}
.map-explorer-toggle:is(:hover, [aria-expanded='true']) {
  border-color: var(--map-accent);
}
.map-preset button:hover {
  color: var(--aeg-color-map-floatbar-text);
}
.map-region {
  width: 150px;
  max-width: 100%;
}
.map-auto-refresh {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s1);
  white-space: nowrap;
}
/* 自动刷新开关抬到 24px 点击面（small 档 16px 高在值班台上点不准）。 */
.map-floatbar__tools :deep(.ant-switch) {
  min-height: 24px;
}

/* 告警与定位提示：条下方浮一小块，不挡地图拖拽 */
.map-floatnotes {
  position: absolute;
  top: var(--map-bar-end);
  left: max(var(--aeg-space-s3), 25%);
  right: max(var(--aeg-space-s3), 26%);
  z-index: 8;
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s1);
  pointer-events: none;
}
.map-floatnotes .muted {
  align-self: flex-start;
  margin: 0;
  padding: 4px 12px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-map-floatbar-bg);
}
.is-exploring:not(.is-compact) .map-floatnotes {
  left: max(calc(var(--aeg-space-s3) + 390px), 31%);
}

.map-camera-controls,
.map-reference {
  position: absolute;
  z-index: 5;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-map-floatbar-bg);
  color: var(--aeg-color-map-floatbar-text);
  box-shadow: var(--aeg-shadow-md);
}
.map-camera-controls {
  right: calc(var(--aeg-space-s3) + 64px);
  bottom: 108px;
  display: grid;
  padding: 3px;
}
.map-camera-controls button {
  display: grid;
  width: 38px;
  height: 38px;
  place-items: center;
  border: 0;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: inherit;
  font-size: 16px;
  cursor: pointer;
}
.map-camera-controls button:is(:hover, :focus-visible) {
  color: var(--aeg-color-overview-accent);
  background: var(--aeg-color-sunken);
}
.map-reference {
  left: var(--aeg-space-s3);
  bottom: 66px;
  display: flex;
  align-items: stretch;
  gap: 10px;
  padding: 7px 10px;
  font-size: var(--aeg-font-xs);
  font-variant-numeric: tabular-nums;
}
.map-reference__scale,
.map-reference__contours {
  display: grid;
  align-content: center;
  justify-items: start;
  gap: 3px;
  line-height: 1.2;
}
.map-reference__scale i {
  display: block;
  height: 5px;
  border: solid currentColor;
  border-width: 0 1px 1px;
}
.map-reference__contours {
  padding-left: 10px;
  border-left: 1px solid var(--aeg-color-map-panel-border);
  color: var(--aeg-color-map-floatbar-text-muted);
}
.map-reference__ramp {
  width: 100%;
  height: 4px;
  border-radius: var(--aeg-radius-pill);
}
.map-reference__return {
  display: inline-flex;
  min-height: 26px;
  align-items: center;
  gap: 6px;
  padding: 1px 6px;
  border: 0;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-overview-accent);
  font: inherit;
  cursor: pointer;
}
.map-reference__return:hover {
  background: var(--aeg-color-sunken);
}

.map-case {
  position: absolute;
  top: var(--map-bar-end);
  left: var(--aeg-space-s3);
  z-index: 5;
  width: min(372px, 48%);
  max-height: calc(100% - var(--map-bar-end) - 122px);
  padding: 14px;
  overflow: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-xl);
  background: var(--map-toolbar-face);
  box-shadow: var(--aeg-shadow-lg);
  color: var(--aeg-color-map-floatbar-text);
}
.map-case__heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.map-case__heading h2 {
  margin: 3px 0 0;
  font-size: 16px;
  line-height: 1.35;
}
.map-case__meta {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--aeg-color-overview-accent);
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
}
.map-case__meta time {
  margin-inline-start: auto;
  color: var(--aeg-color-map-floatbar-text-muted);
  font-variant-numeric: tabular-nums;
}
.map-case__play,
.map-chapters button {
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.map-case__play {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 34px;
  padding: 0 8px;
  color: var(--map-accent);
  white-space: nowrap;
}
.map-chapters {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
  margin-top: 12px;
}
.map-chapters button {
  display: grid;
  place-items: center;
  min-height: 38px;
  padding: 4px;
  font-size: 12px;
  line-height: 1.2;
}
.map-case__play:is(:hover, [aria-pressed='true']),
.map-chapters button:is(:hover, [aria-pressed='true']) {
  background: color-mix(in srgb, var(--map-accent) 13%, var(--aeg-color-map-floatbar-bg));
  border-color: color-mix(in srgb, var(--map-accent) 64%, var(--map-panel-line));
}
.map-profile {
  display: grid;
  gap: 7px;
  margin-top: 11px;
  padding: 9px;
  border: 1px solid var(--map-panel-line);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-color-map-floatbar-bg);
}
.map-profile__head,
.map-profile__readout {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}
.map-profile__head span,
.map-profile p { color: var(--aeg-color-map-floatbar-text-muted); }
.map-profile p { margin: 0; font-size: 11px; }
.map-profile__bars {
  display: flex;
  align-items: end;
  height: 55px;
  gap: 1px;
}
.map-profile__bars i {
  flex: 1;
  min-width: 0;
  background: color-mix(in srgb, var(--map-accent) 43%, var(--map-panel-line));
}
.map-profile__bars i.is-selected { background: var(--map-accent); }
.map-profile input { width: 100%; height: 22px; margin: 0; accent-color: var(--map-accent); }
.map-profile__readout strong { color: var(--map-accent); font-variant-numeric: tabular-nums; }
.map-case__note {
  margin: 8px 0;
  color: var(--aeg-color-map-floatbar-text-muted);
  font-size: 12px;
  line-height: 1.45;
}
.map-case__details {
  display: grid;
  gap: var(--aeg-space-s2);
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--map-panel-line);
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-map-floatbar-text-muted);
}
.map-case__details p,
.map-case__metrics,
.map-case__metrics dd {
  margin: 0;
}
.map-case__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s2);
}
.map-case__metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s2);
}
.map-case__metrics > div {
  padding: 6px 9px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-md);
  background: color-mix(in srgb, var(--aeg-color-sunken), transparent 24%);
}
.map-case__metrics dt {
  font-size: var(--aeg-font-xs);
}
.map-case__metrics dd {
  color: var(--aeg-color-map-floatbar-text);
  font-size: var(--aeg-font-md);
  font-weight: var(--aeg-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.map-case__actions button {
  display: inline-flex;
  min-height: 36px;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 0 8px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-overview-accent);
  font-size: 12px;
  cursor: pointer;
}
.map-case__actions button:is(:hover, [aria-pressed='true']) {
  border-color: var(--aeg-color-overview-accent);
  background: color-mix(in srgb, var(--aeg-color-overview-accent), transparent 90%);
}
.map-case__sources {
  display: flex;
  flex-wrap: wrap;
  gap: 4px var(--aeg-space-s2);
  padding-top: 4px;
  border-top: 1px solid var(--aeg-color-map-panel-border);
}
.map-case__sources a {
  display: inline-flex;
  align-items: center;
  min-height: 24px;
  color: var(--aeg-color-overview-accent);
  font-size: var(--aeg-font-xs);
}
.map-case__sources a:hover {
  text-decoration: underline;
}

/* 地图铺满整块 */
.map-frame {
  position: absolute;
  inset: 0;
}
.map-host {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  background: var(--aeg-color-sunken);
}
/* Cesium 版权行默认 10px、展开链接 14px 高：抬到 12px 字与 24px 点击面（真机探针量到 10px / 81×14）。
   颜色留给 Cesium 自带的深底白字，不动它以免改出对比度回归。 */
.map-host :deep(.cesium-credit-wrapper),
.map-host :deep(.cesium-credit-expand-link) {
  font-size: 12px;
}
.map-host :deep(.cesium-credit-expand-link) {
  display: inline-block;
  padding: 5px 0;
}
.map-placeholder {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 24px;
  pointer-events: none;
}
/* 黑洞里放一张体面的卡：未就绪/不可用都说清楚下一步，不摆一句永远转圈的"正在加载" */
.map-placeholder__card {
  pointer-events: auto;
  max-width: 520px;
  padding: var(--aeg-space-s5) var(--aeg-space-s6);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-map-panel-bg);
  box-shadow: var(--aeg-shadow-md);
  color: var(--aeg-color-map-panel-text);
  text-align: left;
}
.map-placeholder__title {
  margin: 0 0 var(--aeg-space-s2);
  font-size: var(--aeg-font-md);
  font-weight: var(--aeg-weight-bold);
}
.map-placeholder__desc {
  margin: 0 0 var(--aeg-space-s2);
  font-size: var(--aeg-font-sm);
  line-height: var(--aeg-lh-normal);
  color: var(--aeg-color-map-panel-text-muted);
}
.map-placeholder .hint {
  margin: 0;
  color: var(--aeg-color-map-panel-text-muted);
  font-size: 12px;
  line-height: 1.7;
}
.map-technical-error {
  margin-top: var(--aeg-space-s2);
  font-size: var(--aeg-font-sm);
}
.map-technical-error summary {
  cursor: pointer;
}

/* 面板透出少量底图，文字对比度由地图专用令牌保证。 */
.map-float-col {
  --aeg-color-text: var(--aeg-color-map-panel-text);
  --aeg-color-text-secondary: var(--aeg-color-map-panel-text-muted);
  --aeg-color-text-muted: var(--aeg-color-map-panel-text-muted);
  position: absolute;
  top: var(--map-bar-end);
  bottom: var(--aeg-space-s3);
  z-index: 5;
  width: 300px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
  pointer-events: none;
  scrollbar-width: thin;
  color: var(--aeg-color-map-panel-text);
  transition:
    transform var(--aeg-motion-base) ease,
    opacity var(--aeg-motion-base) ease;
}
.map-float-col--left {
  left: var(--aeg-space-s3);
}
.map-float-col--right {
  right: var(--aeg-space-s3);
  width: 340px;
}
/* 收起态：两列滑出视口，底部状态条顺势铺满；收起的卡片也不再吃鼠标事件 */
.map-shell.is-panels-collapsed:not(.is-compact) .map-float-col--left {
  opacity: 0;
  transform: translateX(calc(-100% - var(--aeg-space-s3)));
}
.map-shell.is-panels-collapsed:not(.is-compact) .map-float-col--right {
  opacity: 0;
  transform: translateX(calc(100% + var(--aeg-space-s3)));
}
.map-shell.is-panels-collapsed:not(.is-compact) .map-float-col :deep(.ant-card) {
  pointer-events: none;
}
.map-shell.is-panels-collapsed .scene-bar {
  left: var(--aeg-space-s3);
  right: var(--aeg-space-s3);
}
.map-shell.is-exploring .scene-bar {
  right: auto;
  width: max-content;
  max-width: calc(100% - 24px);
}
/* 收起按钮：定位在「要素详情」卡的右下角（锚点由 MapLayersPanel 的 .detail-card 提供） */
.map-panel-toggle {
  position: absolute;
  right: var(--aeg-space-s3);
  bottom: var(--aeg-space-s3);
  z-index: 2;
}
.map-floatbar .map-expand-btn.ant-btn-default { order: 4; }
.is-amap.is-panels-collapsed .scene-bar:not(.is-compact) {
  right: auto;
  width: max-content;
  max-width: calc(100% - 24px);
}
/* 面板本体：半透明玻璃，卡内白底一律去掉 */
.map-float-col :deep(.ant-card) {
  pointer-events: auto;
  background: var(--aeg-color-map-panel-bg);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  box-shadow: var(--aeg-shadow-md);
  color: var(--aeg-color-map-panel-text);
}
/* antd 组件自己带文字色，不跟随上面的变量，逐个扳到面板自己的那档 */
.map-float-col :deep(.ant-card-head-title),
.map-float-col :deep(.ant-descriptions-title) {
  color: var(--aeg-color-map-panel-text);
}
.map-float-col :deep(.ant-descriptions-item-label),
.map-float-col :deep(.ant-descriptions-item-content),
.map-float-col :deep(.ant-empty-description) {
  color: var(--aeg-color-map-panel-text-muted);
}
.map-float-col :deep(.ant-card-head) {
  border-bottom: none;
  background: transparent;
}
.map-float-col :deep(.ant-card-body) {
  background: transparent;
}

/* 底部状态条：夹在两列之间的悬浮胶囊 */
.scene-bar {
  position: absolute;
  left: 324px;
  right: 352px;
  bottom: 30px;
  z-index: 6;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 4px 12px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-map-floatbar-bg);
  font-size: 12px;
  color: var(--aeg-color-map-floatbar-text-muted);
}
.scene-bar .hint {
  /* 这条 hint 坐在**浅色**悬浮胶囊上（合成底实测 rgb(222,237,254)）：
     `--aeg-color-status-warning` 的浅主题档 #B45309 实算只有 4.23:1，12px 小字差一点点。
     改用同为主题里的"琥珀文字"那一档 #8A4005（同一支也被台账/工单用在亮底上），实算 6.27:1；
     深主题里它翻成 #FBBF24，压在深胶囊上 6.78:1，两档都过。 */
  color: var(--aeg-tag-orange-text);
}
.muted {
  font-size: 12px;
  color: var(--aeg-color-map-floatbar-text-muted);
}
.map-diagnostic {
  margin: 4px 0 10px;
  padding-inline-start: var(--aeg-space-s3);
}
.map-data-issues {
  padding: 0 var(--aeg-space-s3);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-map-panel-bg);
  color: var(--aeg-color-map-panel-text-muted);
  font-size: var(--aeg-font-sm);
  pointer-events: auto;
}
.map-data-issues summary {
  padding: 9px 0;
  color: var(--aeg-color-map-panel-text);
  cursor: pointer;
}
.is-compact .map-floatbar {
  gap: 6px;
}
.is-compact .map-floatbar__hero {
  position: absolute;
  width: 1px;
  height: 1px;
  min-height: 0;
  overflow: hidden;
  clip-path: inset(50%);
  padding: 0;
}
.is-compact .map-basemap-badge { display: none; }
.is-compact .map-floatbar__tools {
  flex-basis: 100%;
}
.is-compact .map-preset {
  flex: 1 1 auto;
}
.is-compact .map-floatbar .map-settings-toggle.ant-btn-default {
  order: 3;
  width: 38px;
  padding-inline: 0;
}
.is-compact .map-settings-label {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
}
.is-compact .map-weather-controls { order: 4; flex: 1 1 100%; }
.is-compact .map-weather-controls button { flex: 1 1 0; }
.is-compact .map-preset button {
  flex: 1 1 0;
  min-height: 30px;
  padding-inline: 8px;
}
.is-compact .map-case {
  inset-inline: var(--aeg-space-s3);
  width: auto;
  max-height: calc(100% - var(--map-bar-end) - 155px);
  padding: 11px;
}
.is-compact .map-case.is-profile-only {
  z-index: 8;
  max-height: 30%;
  padding: 0;
}
.map-case.is-profile-only > :not(.map-profile) { display: none; }
.map-case.is-profile-only .map-profile { margin: 0; }
.map-shell:not(.is-compact) .map-case.is-profile-only { padding: 0; }
.is-compact .map-split-slider { bottom: calc(54% + 39px); }
.is-compact .map-case__heading h2 { font-size: 14px; }
.is-compact .map-case__meta { flex-wrap: wrap; gap: 4px; }
.is-compact .map-chapters { margin-top: 8px; }
.is-compact .map-camera-controls {
  right: var(--aeg-space-s3);
  bottom: 96px;
  grid-template-columns: 1fr;
}
.is-compact.is-amap .map-camera-controls {
  bottom: 160px;
  grid-template-columns: repeat(2, auto);
}
.is-compact.is-weather-open .map-camera-controls {
  bottom: auto;
  grid-template-columns: 1fr;
}
.is-compact .map-camera-controls button {
  width: 40px;
  height: 40px;
}
.is-compact .map-reference {
  bottom: 143px;
  max-width: calc(100% - 2 * var(--aeg-space-s3));
  flex-wrap: wrap;
}
.is-compact .map-floatbar__tools :deep(.ant-radio-button-wrapper),
.is-compact .map-floatbar__tools :deep(.ant-btn),
.is-compact .map-settings-toggle,
.map-pane-switch :deep(.ant-btn) {
  min-height: 38px;
}
.is-compact .map-floatbar__tools :deep(.ant-radio-button-wrapper) {
  line-height: 36px;
}
.is-compact .map-floatnotes {
  inset-inline: var(--aeg-space-s3);
}
.is-compact .map-float-col {
  inset-inline: var(--aeg-space-s3);
  top: auto;
  bottom: 102px;
  width: auto;
  max-height: min(55%, calc(100% - var(--map-bar-end) - 110px));
  padding: var(--aeg-space-s2);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-xl);
  background: var(--aeg-color-map-panel-bg);
  box-shadow: var(--aeg-shadow-lg);
  pointer-events: auto;
}
.map-pane-switch {
  position: absolute;
  bottom: 40px;
  inset-inline: var(--aeg-space-s3);
  z-index: 7;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s1);
  padding: var(--aeg-space-s1);
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-map-floatbar-bg);
  box-shadow: var(--aeg-shadow-md);
}
.map-pane-switch :deep(.ant-btn[aria-pressed='true']) {
  background: var(--aeg-color-masthead-tab);
  border-color: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
}
.is-compact:not(.is-embedded) .map-pane-switch { inset-inline-end: 76px; }
.scene-bar.is-compact {
  inset-inline: var(--aeg-space-s3);
  bottom: 103px;
  width: max-content;
  max-width: calc(100% - 24px);
}

@media (max-width: 370px) {
  .is-compact .map-settings-toggle {
    padding-inline: 8px;
  }
}

/* 1024 档：两列收窄，把中间的地图让出来 */
@media (max-width: 1200px) {
  .map-float-col {
    width: 250px;
  }
  .map-float-col--right {
    width: 280px;
  }
  .scene-bar {
    left: 274px;
    right: 292px;
  }
}

/* 吉隆手机端的工具与底部浮层各留出独立的地图操作区。 */
.map-shell.is-compact.is-gyirong:not(.is-embedded) {
  --gyirong-map-inset: 12px;
  --gyirong-weather-bottom: 26px;
  --gyirong-timeline-slot: 118px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-floatbar {
  inset-inline: var(--gyirong-map-inset);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-preset,
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-controls {
  padding: 2px;
  border-radius: var(--aeg-radius-lg);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-preset button {
  min-height: 38px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-explorer-toggle,
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-controls button {
  min-height: 42px;
  padding-inline: 7px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-settings-toggle.ant-btn-default {
  width: 44px;
  min-width: 44px;
  min-height: 44px;
  padding-inline: 0;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-floatbar__tools {
  max-height: min(410px, 54dvh);
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-tools-head button {
  width: 44px;
  min-height: 44px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-floatbar__tools :deep(.ant-btn),
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-floatbar__tools :deep(.ant-radio-button-wrapper) {
  min-height: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-floatbar__tools :deep(.ant-radio-button-wrapper) {
  line-height: 40px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-reference {
  bottom: 100px;
  max-width: calc(100% - 80px);
  padding: 6px 8px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded).is-exploring .map-reference {
  display: none;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-camera-controls {
  right: var(--gyirong-map-inset);
  bottom: 156px;
  grid-template-columns: 1fr;
  padding: 2px;
  border-radius: var(--aeg-radius-lg);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-camera-controls button {
  width: 44px;
  height: 44px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded):is(.is-exploring, .is-weather-open) .map-camera-controls {
  top: var(--map-bar-end);
  bottom: auto;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case:not(.is-profile-only),
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-float-col {
  top: auto;
  bottom: 104px;
  max-height: min(43%, calc(100% - var(--map-bar-end) - 112px));
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case {
  border-radius: var(--aeg-radius-lg);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case.is-profile-only {
  inset-inline-end: calc(var(--gyirong-map-inset) + 56px);
  max-height: 166px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-chapters button,
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case__play,
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case__actions button {
  min-height: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-float-col :deep(.ant-card) {
  border: 0;
  background: transparent;
  box-shadow: none;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-float-col :deep(.ant-card + .ant-card) {
  border-top: 1px solid var(--map-panel-line);
  border-radius: 0;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-pane-switch :deep(.ant-btn) {
  min-height: 44px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position {
  bottom: var(--gyirong-weather-bottom);
  max-height: min(39%, calc(100% - var(--map-bar-end) - 88px));
  border-radius: var(--aeg-radius-lg);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded).is-rain-replay:has(.map-rain-dock > .rain-timeline) .map-weather-position {
  bottom: calc(var(--gyirong-weather-bottom) + var(--gyirong-timeline-slot));
  max-height: min(36%, calc(100% - var(--map-bar-end) - var(--gyirong-timeline-slot) - 54px));
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position :deep(.weather-header-actions button) {
  min-height: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position :deep(.weather-header-actions .weather-icon-button) {
  width: 42px;
  flex-basis: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position.is-summary {
  padding: 9px 11px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position.is-summary :deep(.weather-panel__header) {
  grid-template-columns: 34px minmax(0, 1fr) auto;
  gap: 6px;
  margin-bottom: 5px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position.is-summary :deep(.weather-panel__emblem) {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  font-size: 17px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded).is-rain-replay .map-rain-dock {
  bottom: var(--gyirong-weather-bottom);
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-rain-dock :deep(.rain-timeline__actions button) {
  min-height: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-rain-dock :deep(.rain-timeline__actions .weather-icon-button) {
  width: 42px;
  flex-basis: 42px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-rain-dock :deep(.rain-timeline__caption) {
  display: block;
  overflow: hidden;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-rain-dock :deep(.rain-timeline input[type='range']) {
  height: 28px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded):has(.map-split-slider) {
  --gyirong-timeline-slot: 154px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded):has(.map-split-slider) .map-rain-dock :deep(.rain-timeline) {
  padding-bottom: 44px;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-split-slider {
  z-index: 7;
  inset-inline: calc(var(--gyirong-map-inset) + 10px);
  bottom: calc(var(--gyirong-weather-bottom) + 7px);
  padding: 2px 0 0;
  border: 0;
  border-top: 1px solid var(--map-panel-line);
  border-radius: 0;
  background: transparent;
  transform: none;
}
.map-shell.is-compact.is-gyirong:not(.is-embedded) .map-split-slider input {
  flex: 1;
  width: auto;
  min-width: 0;
  height: 28px;
  margin: 0;
  accent-color: var(--map-accent);
}
:global(.app-shell:has(.map-shell.is-compact.is-gyirong:not(.is-embedded):is(.is-pane-open, .is-exploring, .is-settings-open)) .assistant-dock:not(.is-open)) {
  visibility: hidden;
}
@media (max-width: 360px) {
  .map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position.is-summary :deep(.weather-panel__header) {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .map-shell.is-compact.is-gyirong:not(.is-embedded) .map-weather-position.is-summary :deep(.weather-panel__emblem) {
    display: none;
  }
}
@media (max-height: 720px) {
  .map-shell.is-compact.is-gyirong:not(.is-embedded):is(.is-exploring, .is-weather-open) .map-camera-controls {
    grid-template-columns: repeat(2, 44px);
  }
  .map-shell.is-compact.is-gyirong:not(.is-embedded) .map-case.is-profile-only {
    inset-inline-end: calc(var(--gyirong-map-inset) + 100px);
  }
}
</style>

<style scoped src="./MapDisplay.css"></style>

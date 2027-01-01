<script setup lang="ts">
/**
 * 高德 JS API 地图面（`/map` 的"真地图"档）。
 *
 * 与 Cesium 那张的关系：**两套引擎不叠在同一块画布上**。高德是它自己的渲染器，
 * 挂上它就没有 Cesium 的地形与图元；所以这里按"档"整块换表面，而不是在一个 canvas 上混着画。
 * 离线自托管那档（Cesium + 自烘瓦 + quantized-mesh）保持原样，一键切回。
 *
 * 平台的国内业务点使用 GCJ-02；案例中的境外点沿用 WGS84。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { BBox, LayerVisibility, LngLat, RenderPlan } from './entities'
import type { HistoricalSite } from './gyirongCase'
import { loadAmap, type AMapCircleMarker, type AMapImageLayer, type AMapMapInstance, type AMapNamespace, type AMapOverlay } from './amap'
import type { AmapStyle } from './external'
import { gcj02ToWgs84, wgs84ToGcj02 } from './gcj02'
import { mapPalette } from '@/theme/map'
import { useTheme } from '@/theme/useTheme'
import { rainCellAt, rainSelectionPoint, weatherMarkerText, type WeatherMapLayer } from './weather'
import { mapScaleForSpan, type MapScale } from './terrain'
import type { TerrainProfilePoint } from './viewer'

const props = defineProps<{
  countyReference?: { label: string; lonlat: LngLat } | null
  plan: RenderPlan
  selectedId?: string | null
  visibility: LayerVisibility
  camera: { center: LngLat; zoom: number; pitch: number; heading: number; mainlandChina: boolean; immediately: boolean; bounds: BBox }
  historicalSites?: readonly HistoricalSite[]
  weather?: WeatherMapLayer
  basemapStyle: AmapStyle
  compact: boolean
  profile: readonly TerrainProfilePoint[]
  profileIndex: number
}>()
const emit = defineEmits<{
  (event: 'select', featureId: string | null): void
  (event: 'failure'): void
  (event: 'view', bounds: BBox | null, zoom: number, scale: MapScale | null): void
}>()

const { resolved } = useTheme()
const host = ref<HTMLElement | null>(null)
const loading = ref(false)
const painted = ref(false)

let amap: AMapNamespace | null = null
let map: AMapMapInstance | null = null
let overlays: AMapOverlay[] = []
let weatherOverlays: AMapOverlay[] = []
let rainLayer: AMapImageLayer | null = null
let profileLine: AMapOverlay | null = null
let profileMarker: AMapCircleMarker | null = null
let renderedRain: WeatherMapLayer['rain']
let unmounted = false
let paintTimer = 0
let satelliteTimer = 0
let paintFrame = 0
let wheelFrame = 0
let wheelDelta = 0

function zoomBy(direction: 1 | -1): void {
  if (direction === 1) map?.zoomIn()
  else map?.zoomOut()
}

function zoomWithWheel(event: WheelEvent): void {
  if (!map || !event.deltaY) return
  event.preventDefault()
  const units = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16
    : event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? 180 : 1
  wheelDelta += event.deltaY * units
  if (wheelFrame) return
  wheelFrame = window.requestAnimationFrame(() => {
    const distance = Math.max(-1, Math.min(1, wheelDelta / 100))
    wheelFrame = 0
    wheelDelta = 0
    if (!map || !distance) return
    const [min, max] = map.getZooms()
    map.setZoom(Math.max(min, Math.min(max, map.getZoom() - distance)), true)
  })
}

function focusAt(point: LngLat): void {
  const { lon, lat } = wgs84ToGcj02(point)
  map?.setZoomAndCenter(Math.max(13, map.getZoom()), [lon, lat])
}

function fitArea(box: BBox, padding: number[]): boolean {
  if (!map?.setBounds || !amap?.Bounds) return false
  const sw = wgs84ToGcj02({ lon: box.west, lat: box.south })
  const ne = wgs84ToGcj02({ lon: box.east, lat: box.north })
  map.setBounds(new amap.Bounds([sw.lon, sw.lat], [ne.lon, ne.lat]), true, padding)
  return true
}

defineExpose({ zoomBy, focusAt, fitArea })

function scaleAtViewCenter(): MapScale | null {
  const Pixel = amap?.Pixel
  const target = host.value
  if (!Pixel || !target || !map?.containerToLngLat || target.clientWidth < 100) return null
  const x = target.clientWidth / 2
  const y = target.clientHeight / 2
  const left = map.containerToLngLat(new Pixel(x - 50, y))
  const right = map.containerToLngLat(new Pixel(x + 50, y))
  if (!left || !right) return null
  const radians = Math.PI / 180
  const north = Math.sin((right.getLat() - left.getLat()) * radians / 2)
  const east = Math.sin((right.getLng() - left.getLng()) * radians / 2)
  const arc = north ** 2 + Math.cos(left.getLat() * radians) * Math.cos(right.getLat() * radians) * east ** 2
  return mapScaleForSpan(12_742_000 * Math.asin(Math.min(1, Math.sqrt(arc))), 100)
}

function reportView(): void {
  // 总览收到第一个有效视野就会撤下地形预览。初始化的 resize / moveend 可能比底图先到。
  if (!map || unmounted || !painted.value) return
  const bounds = map.getBounds()
  const sw = bounds?.getSouthWest?.()
  const ne = bounds?.getNorthEast?.()
  // 业务坐标为 WGS84。视野裁剪留出 GCJ-02 偏移余量，具体落点照常转换。
  const margin = 0.01
  const box = sw && ne ? {
    west: sw.getLng() - margin, south: sw.getLat() - margin,
    east: ne.getLng() + margin, north: ne.getLat() + margin,
  } : null
  emit('view', box, Math.round(map.getZoom()), scaleAtViewCenter())
}

function cameraCenter(): [number, number] {
  const { center, mainlandChina } = props.camera
  const { lon, lat } = mainlandChina ? wgs84ToGcj02(center) : center
  return [lon, lat]
}

interface CameraPose {
  center: [number, number]
  zoom: number
  pitch: number
  rotation: number
}

async function ensureMap(pose?: CameraPose): Promise<boolean> {
  if (map) return true
  const target = host.value
  if (!target || loading.value) return false
  loading.value = true
  try {
    amap = await loadAmap()
    if (unmounted) return false
    const satellite = props.basemapStyle === 'satellite'
    const { Satellite, RoadNet } = amap.TileLayer ?? {}
    if (satellite && !Satellite) throw new Error('高德卫星图层不可用')
    const imagery = satellite && Satellite ? new Satellite() : null
    map = new amap.Map(target, {
      ...(pose ?? { zoom: props.camera.zoom, center: cameraCenter(), pitch: props.camera.pitch, rotation: props.camera.heading }),
      viewMode: '3D',
      terrain: satellite,
      rotateEnable: true,
      pitchEnable: true,
      scrollWheel: false,
      ...(imagery ? { layers: RoadNet ? [imagery, new RoadNet()] : [imagery] } : {}),
      resizeEnable: true,
    })
    const current = map
    paintTimer = window.setTimeout(() => emit('failure'), 15_000)
    let mapComplete = false
    let imageryComplete = !imagery
    function reveal() {
      if (unmounted || map !== current || painted.value || paintFrame) return
      window.clearTimeout(paintTimer)
      window.clearTimeout(satelliteTimer)
      // 先让高德提交首帧，再交给总览显示。切换底图时取消旧实例的回调。
      paintFrame = window.requestAnimationFrame(() => {
        paintFrame = window.requestAnimationFrame(() => {
          paintFrame = 0
          if (unmounted || map !== current) return
          painted.value = true
          reportView()
        })
      })
    }
    imagery?.on?.('complete', () => {
      imageryComplete = true
      if (mapComplete) reveal()
    })
    map.on('complete', () => {
      if (map !== current || unmounted || mapComplete) return
      mapComplete = true
      // 路网可能早于卫星影像就绪。部分 SDK 不单独通知图层完成，给首帧留出有界等待。
      if (imageryComplete) reveal()
      else satelliteTimer = window.setTimeout(reveal, 1200)
    })
    map.on('moveend', reportView)
    map.on('zoomend', reportView)
    map.on('rotateend', reportView)
    map.on('resize', reportView)
    map.on('zoomend', () => { draw(); drawWeather() })
    map.on('click', ({ lnglat }) => {
      const cells = props.weather?.cells
      if (!lnglat || !cells?.length) return
      const location = gcj02ToWgs84({ lon: lnglat.getLng(), lat: lnglat.getLat() })
      emit('select', rainCellAt(cells, location)?.id ?? null)
    })
    return true
  } catch {
    if (!unmounted) emit('failure')
    return false
  } finally {
    loading.value = false
  }
}

function draw(): void {
  if (!amap || !map) return
  if (overlays.length) map.remove(overlays)
  overlays = []
  const plan = props.plan
  const palette = mapPalette(resolved.value)
  const historyColor = palette.historicalMarker
  for (const zone of props.visibility.hazards ? plan.hazards : []) {
    overlays.push(
      new amap.Polygon({
        path: zone.outer.map((point) => {
          const shifted = wgs84ToGcj02(point)
          return [shifted.lon, shifted.lat]
        }),
        strokeColor: zone.colorCss,
        fillColor: zone.colorCss,
        fillOpacity: 0.28,
        bubble: true,
      }),
    )
  }
  const points = [
    ...(props.visibility.stations ? plan.stations : []),
    ...(props.visibility.warnings ? plan.warnings : []),
    ...(props.visibility.reach ? plan.reach : []),
  ]
  for (const point of points) {
    const shifted = wgs84ToGcj02(point.lonlat)
    const selected = point.id === props.selectedId
    const marker = new amap.CircleMarker({
      center: [shifted.lon, shifted.lat],
      radius: selected ? 10 : 6,
      strokeColor: selected ? palette.labelText : point.colorCss,
      strokeWeight: selected ? 3 : 2,
      fillColor: point.colorCss,
      fillOpacity: selected ? 0.9 : 0.55,
      cursor: 'pointer',
      zIndex: selected ? 32 : 30,
      // 标题挂在 label 上：高德没有 Cesium 那套 disableDepthTest，靠 label 保证"点是谁"可读
      bubble: false,
    })
    marker.on('click', () => emit('select', point.id))
    overlays.push(marker)
  }
  for (const cluster of props.visibility.clusters ? plan.clusters : []) {
    const { lon, lat } = wgs84ToGcj02(cluster.lonlat)
    const button = document.createElement('button')
    button.type = 'button'
    button.className = 'amap-cluster-marker'
    button.textContent = String(cluster.count)
    button.setAttribute('aria-label', `放大查看 ${cluster.count} 个地图点`)
    button.style.setProperty('--cluster-fill', mapPalette(resolved.value).fillFor(cluster.colorCss))
    button.addEventListener('click', () => emit('select', cluster.id))
    overlays.push(new amap.Marker({ position: [lon, lat], content: button, anchor: 'center' }))
  }
  const gridVisible = !!props.weather?.cells.length
  const siteMinZoom = gridVisible ? 9 : 10
  const labelsBelow = gridVisible && props.compact
  for (const site of map.getZoom() >= siteMinZoom ? props.historicalSites ?? [] : []) {
    if (props.weather?.points.some((point) => point.id === `weather-${site.id}` || (site.id === 'history-gyirong-port' && point.id === 'weather-gyirong-grid-reference'))) continue
    const { lon, lat } = site.mainlandChina ? wgs84ToGcj02(site.lonlat) : site.lonlat
    const label = document.createElement('button')
    label.type = 'button'
    label.className = labelsBelow ? 'amap-history-marker is-below' : 'amap-history-marker'
    label.textContent = site.label
    label.style.setProperty('--marker-accent', historyColor)
    label.addEventListener('click', () => emit('select', site.id))
    const marker = new amap.Marker({ position: [lon, lat], content: label, anchor: labelsBelow ? 'top-center' : 'bottom-center' })
    overlays.push(marker)
  }
  if (props.countyReference) {
    const { lon, lat } = wgs84ToGcj02(props.countyReference.lonlat)
    const label = document.createElement('span')
    label.className = 'amap-history-marker'
    label.style.setProperty('--marker-accent', historyColor)
    label.style.pointerEvents = 'none'
    label.textContent = props.countyReference.label
    overlays.push(new amap.Marker({ position: [lon, lat], content: label, anchor: 'bottom-center' }))
  }
  if (overlays.length) map.add(overlays)
}

function drawWeather(): void {
  if (!amap || !map) return
  const { rain, selected, points = [], subdued } = props.weather ?? {}
  if (renderedRain !== rain) {
    if (rainLayer) map.remove(rainLayer)
    rainLayer = null
    renderedRain = rain
    if (rain && amap.ImageLayer && amap.Bounds) {
      const { west, south, east, north } = rain.bounds
      const sw = wgs84ToGcj02({ lon: west, lat: south })
      const ne = wgs84ToGcj02({ lon: east, lat: north })
      rainLayer = new amap.ImageLayer({ url: rain.url, bounds: new amap.Bounds([sw.lon, sw.lat], [ne.lon, ne.lat]), zIndex: 11 })
      map.add(rainLayer)
    }
  }
  rainLayer?.setOpacity(subdued ? 0.32 : 1)
  if (weatherOverlays.length) map.remove(weatherOverlays)
  weatherOverlays = []
  if (selected) {
    const { west, east, south, north } = selected.bounds
    const path = [[west, south], [east, south], [east, north], [west, north]].map(([lon, lat]) => {
      const point = wgs84ToGcj02({ lon, lat })
      return [point.lon, point.lat]
    })
    const overlay = new amap.Polygon({ path, strokeColor: mapPalette(resolved.value).labelText,
      fillOpacity: 0, strokeStyle: 'dashed', strokeWeight: 1.5, zIndex: 22, bubble: false })
    overlay.on('click', () => emit('select', selected.id))
    weatherOverlays.push(overlay)
  }
  for (const point of selected ? [...points, rainSelectionPoint(selected)] : points) {
    const { lon, lat } = point.mainlandChina ? wgs84ToGcj02(point.lonlat) : point.lonlat
    const label = document.createElement('button')
    label.type = 'button'
    label.className = 'amap-weather-marker'
    if (point.detail) label.classList.add('is-two-line')
    label.style.setProperty('--weather-color', point.color)
    label.textContent = weatherMarkerText(point)
    label.addEventListener('click', (event) => { event.stopPropagation(); emit('select', point.id) })
    const anchor = point.labelPlacement === 'below' ? 'top-center' : 'bottom-center'
    weatherOverlays.push(new amap.Marker({ position: [lon, lat], content: label, anchor, zIndex: 25, bubble: false }))
  }
  if (weatherOverlays.length) map.add(weatherOverlays)
}

// Project the endpoints with the same coordinate rules as their markers. The
// cursor follows the displayed straight line across the border.
function profilePosition(distanceM: number): [number, number] | null {
  const [from] = props.profile
  const to = props.profile.at(-1)
  if (!from || !to?.distanceM) return null
  const portPosition = wgs84ToGcj02(to.lonlat)
  const fraction = distanceM / to.distanceM
  return [
    from.lonlat.lon + fraction * (portPosition.lon - from.lonlat.lon),
    from.lonlat.lat + fraction * (portPosition.lat - from.lonlat.lat),
  ]
}

function drawProfile(): void {
  if (!amap || !map) return
  if (profileLine && profileMarker) map.remove([profileLine, profileMarker])
  profileLine = null
  profileMarker = null
  const end = props.profile.at(-1)
  const startPosition = profilePosition(0)
  const endPosition = end && profilePosition(end.distanceM)
  if (!endPosition || !startPosition) return
  const palette = mapPalette(resolved.value)
  const accent = palette.historicalMarker
  profileLine = new amap.Polyline({
    path: [startPosition, endPosition], strokeColor: accent, strokeWeight: 3,
    strokeStyle: 'dashed', zIndex: 26, bubble: true,
  })
  profileMarker = new amap.CircleMarker({
    center: startPosition, radius: 6, fillColor: accent, fillOpacity: 1,
    strokeColor: palette.labelText, strokeWeight: 2, zIndex: 27, bubble: true,
  })
  map.add([profileLine, profileMarker])
  moveProfileMarker()
}

function moveProfileMarker(): void {
  const sample = props.profile[props.profileIndex]
  const position = sample && profilePosition(sample.distanceM)
  if (position) profileMarker?.setCenter(position)
}

async function render(pose?: CameraPose): Promise<void> {
  if (await ensureMap(pose)) { draw(); drawWeather(); drawProfile() }
}

watch([() => props.plan, () => props.historicalSites, () => props.visibility, () => props.selectedId, () => props.compact, () => props.countyReference], () => {
  if (map) draw()
})
watch(() => props.weather?.points.map(({ id }) => id).join(), draw)
watch(() => props.weather, drawWeather)
watch(() => props.camera, ({ bounds, zoom, pitch, heading, immediately }, previous) => {
  const moving = bounds !== previous.bounds || zoom !== previous.zoom
  if (moving) map?.setZoomAndCenter(zoom, cameraCenter(), immediately)
  if (moving || pitch !== previous.pitch) map?.setPitch(pitch, immediately)
  if (moving || heading !== previous.heading) map?.setRotation(heading, immediately)
})

watch([() => props.profile, resolved], drawProfile)
watch(() => props.profileIndex, moveProfileMarker)
watch(resolved, draw)

function destroyMap(): void {
  window.clearTimeout(paintTimer)
  window.clearTimeout(satelliteTimer)
  if (paintFrame) window.cancelAnimationFrame(paintFrame)
  paintFrame = 0
  painted.value = false
  if (wheelFrame) window.cancelAnimationFrame(wheelFrame)
  wheelFrame = 0
  wheelDelta = 0
  map?.destroy()
  map = null
  overlays = []
  weatherOverlays = []
  rainLayer = null
  renderedRain = undefined
  profileLine = null
  profileMarker = null
}

watch(() => props.basemapStyle, () => {
  if (!map) return
  const center = map.getCenter()
  const pose: CameraPose = { center: [center.getLng(), center.getLat()], zoom: map.getZoom(), pitch: map.getPitch(), rotation: map.getRotation() }
  destroyMap()
  void render(pose)
})

onBeforeUnmount(() => {
  unmounted = true
  destroyMap()
})

onMounted(() => { void render() })
</script>

<template>
  <div class="amap-frame">
    <div ref="host" class="amap-host" :class="{ 'is-satellite': basemapStyle === 'satellite' }" data-testid="amap-host" @wheel.capture="zoomWithWheel" />
    <div v-if="!painted" class="amap-note" role="status">正在加载高德地图…</div>
  </div>
</template>

<style scoped>
:global(.amap-weather-marker) {
  padding: 5px 9px;
  color: var(--aeg-color-map-panel-text);
  background: var(--aeg-color-map-panel-bg);
  border: 1px solid var(--weather-color);
  border-radius: 999px;
  box-shadow: var(--aeg-shadow-sm);
  font: 600 12px system-ui, sans-serif;
  white-space: nowrap;
  cursor: pointer;
}
:global(.amap-weather-marker.is-two-line) {
  border-radius: var(--aeg-radius-md);
  line-height: var(--aeg-lh-snug);
  white-space: pre;
}
/* 高度跟父级走：MapView 的 .map-frame 现在是绝对定位铺满（inset: 0），有确定高度，
   所以这里用 100% 不会塌缩——原来那档 68vh 会把高德地图只画到上半屏，下面露出页面底色。
   JS API 在建图那一刻量容器高，容器必须是满的（真机曾量到 amap-layer 1714×0）。 */
.amap-frame {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
}
.amap-host {
  width: 100%;
  height: 100%;
  isolation: isolate;
}
.amap-host.is-satellite {
  /* The SDK applies a light inline background beneath transparent satellite tiles. */
  background-color: var(--aeg-color-map-satellite-backdrop) !important;
}
.amap-host :deep(.amap-cluster-marker) {
  min-width: 30px;
  height: 30px;
  padding: 0 6px;
  border: 2px solid var(--cluster-fill);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-map-floatbar-bg);
  color: var(--aeg-color-map-floatbar-text);
  font-weight: var(--aeg-weight-semibold);
  cursor: pointer;
}
.amap-host :deep(.amap-history-marker) {
  position: relative;
  display: block;
  margin-bottom: 9px;
  padding: 5px 9px;
  border: 1px solid var(--aeg-color-map-panel-border);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-color-map-floatbar-bg);
  color: var(--aeg-color-map-floatbar-text);
  box-shadow: var(--aeg-shadow-md);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
}
.amap-host :deep(.amap-history-marker::after) {
  position: absolute;
  top: calc(100% + 2px);
  left: calc(50% - 5px);
  width: 10px;
  height: 10px;
  border: 2px solid var(--aeg-color-map-floatbar-bg);
  border-radius: 50%;
  background: var(--marker-accent);
  content: '';
}
.amap-host :deep(.amap-history-marker.is-below) {
  margin: 9px 0 0;
}
.amap-host :deep(.amap-history-marker.is-below::after) {
  top: auto;
  bottom: calc(100% + 2px);
}
.amap-note {
  position: absolute;
  inset: 0;
  z-index: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s4);
  text-align: center;
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
  background: var(--aeg-color-sunken);
}
.amap-host.is-satellite + .amap-note {
  color: var(--aeg-color-map-satellite-loading-text);
  background: var(--aeg-color-map-satellite-backdrop);
}
</style>

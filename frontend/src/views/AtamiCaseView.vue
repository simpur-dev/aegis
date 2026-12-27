<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  AimOutlined, ArrowDownOutlined, ArrowLeftOutlined, ArrowRightOutlined, CloudOutlined, CompassOutlined,
  FileTextOutlined, LoadingOutlined, MinusOutlined, PlusOutlined, RollbackOutlined, ShareAltOutlined,
} from '@ant-design/icons-vue'

import { caseApi, type CaseCamera, type CaseEpoch, type CaseManifest } from '@/api/cases'
import { createCaseScene, type CaseScene, type TerrainPick } from '@/components/map/caseScene'

const route = useRoute()
const router = useRouter()
const previousLocation = router.options.history.state.back
const overviewBack = typeof previousLocation === 'string' && previousLocation.startsWith('/dashboard')
  && router.resolve(previousLocation).name === 'dashboard'
  ? previousLocation
  : { name: 'dashboard' }
const manifest = ref<CaseManifest>()
const host = ref<HTMLElement>()
const availability = ref('')
const renderer = ref<'loading' | 'ready' | 'failed'>('loading')
const referenceVisible = ref(false)
const heading = ref(0)
const reading = ref<TerrainPick>()
const profileIndex = ref(0)
const rainIndex = ref(0)
const copied = ref(false)
const photo = ref(false)
let scene: CaseScene | undefined
let request: AbortController | undefined
let viewObserver: IntersectionObserver | undefined
let intersecting = true
let epochRevision = 0

const epochs = [
  { id: 'before', label: '灾前' },
  { id: 'after', label: '灾后' },
  { id: 'difference', label: '高程变化' },
] as const
const version = computed(() => typeof route.query.version === 'string' ? route.query.version : undefined)
const epoch = computed<CaseEpoch>(() => epochs.find(({ id }) => id === route.query.epoch)?.id ?? 'after')
const preset = computed(() => manifest.value?.presets.find(({ id }) => id === route.query.camera) ?? manifest.value?.presets[0])
const profile = computed(() => manifest.value?.profile.points ?? [])
const selectedProfile = computed(() => profile.value[profileIndex.value])
const rain = computed(() => manifest.value?.rain)
const rainSamples = computed(() => rain.value?.samples ?? [])
const selectedRain = computed(() => rainSamples.value[rainIndex.value])
const rainMax = computed(() => Math.max(1, ...rainSamples.value.map(({ amount_mm }) => amount_mm ?? 0)))
const profileAxis = computed(() => {
  const values = profile.value.flatMap(({ before_m, after_m }) => [before_m, after_m]).filter((value): value is number => value !== null)
  const low = Math.min(...values)
  return { low, span: Math.max(1, Math.max(...values) - low), length: profile.value.at(-1)?.distance_m || 1 }
})
const receiptLink = computed(() => ({ name: 'data-processing', query: { dataset: manifest.value?.receipt.dataset_id, panel: 'source', version: manifest.value?.receipt.version } }))
const eventRainIndex = computed(() => {
  const event = Date.parse(manifest.value?.event_at ?? '')
  return rainSamples.value.findIndex((sample) => Date.parse(sample.start) < event && event <= Date.parse(sample.at))
})
const formatter = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Tokyo', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
})
const time = (value: string) => formatter.format(new Date(value))
const metres = (value: number | null | undefined) => value == null ? '无覆盖' : value.toFixed(2) + ' m'
const differenceText = computed(() => {
  if (!reading.value || typeof reading.value === 'string') return ''
  const { difference_m: difference, threshold_m: threshold } = reading.value
  if (difference === null) return '超出核验范围或双期缺测'
  return (difference > 0 ? '+' : '') + metres(difference) + (Math.abs(difference) <= threshold ? ' · 检出阈值内' : '')
})

function chooseEpoch(id: CaseEpoch) {
  void router.replace({ query: { ...route.query, epoch: id } })
}
function setCamera(id: CaseCamera) {
  if (route.query.camera === id) moveCamera()
  else void router.replace({ query: { ...route.query, camera: id } })
}
function moveCamera(overhead = false, animate = true) {
  if (!preset.value) return
  scene?.flyTo(preset.value, animate && !matchMedia('(prefers-reduced-motion: reduce)').matches, overhead)
}
function positionStyle(distance: number, elevation: number | null) {
  if (elevation == null) return { display: 'none' }
  const { low, span, length } = profileAxis.value
  return { left: distance / length * 100 + '%', bottom: (elevation - low) / span * 85 + 7 + '%' }
}
function showProfileMarker() {
  const value = selectedProfile.value
  if (!value || value.after_m === null || (epoch.value === 'before' && value.before_m === null)) {
    scene?.profileMarker(null)
    return
  }
  const offset = epoch.value === 'before' && value.before_m !== null ? value.before_m - value.after_m : 0
  scene?.profileMarker({ ...value, height_m: value.height_m + offset })
}
function setVisibility() {
  scene?.setActive(intersecting && !document.hidden && !photo.value)
}
function failRenderer() {
  renderer.value = 'failed'
  photo.value = true
  setVisibility()
}
function releaseScene() {
  viewObserver?.disconnect()
  viewObserver = undefined
  scene?.destroy()
  scene = undefined
  epochRevision++
}
async function loadEpoch() {
  const revision = ++epochRevision
  const current = manifest.value?.epochs[epoch.value]
  if (!scene || !current || renderer.value === 'failed') return
  renderer.value = 'loading'
  referenceVisible.value = false
  try {
    await scene.showEpoch(current.model, {
      referenceUrl: current.context_model,
      onDraw: () => { if (revision === epochRevision) renderer.value = 'ready' },
      onReferenceDraw: () => { if (revision === epochRevision) referenceVisible.value = true },
    })
  } catch {
    if (revision === epochRevision) failRenderer()
  }
}
async function initScene() {
  releaseScene()
  const current = manifest.value
  const operation = request
  photo.value = false
  renderer.value = 'loading'
  await nextTick()
  if (!current || !host.value || operation?.signal.aborted) return
  try {
    const next = await createCaseScene(
      host.value, current.anchor, current.sample_grid.url,
      (sample) => { reading.value = sample }, failRenderer, (angle) => { heading.value = angle },
    )
    if (operation?.signal.aborted || request !== operation || current !== manifest.value) { next.destroy(); return }
    scene = next
    moveCamera(false, false)
    if ('IntersectionObserver' in window) {
      viewObserver = new IntersectionObserver(([entry]) => {
        intersecting = entry?.isIntersecting ?? true
        setVisibility()
      }, { rootMargin: '100px' })
      viewObserver.observe(host.value)
    }
    setVisibility()
    await loadEpoch()
  } catch {
    if (!operation?.signal.aborted && request === operation) failRenderer()
  }
}
async function loadManifest() {
  request?.abort()
  releaseScene()
  reading.value = undefined
  manifest.value = undefined
  availability.value = ''
  const operation = new AbortController()
  request = operation
  try {
    const result = await caseApi.atami(version.value, operation.signal)
    if (operation.signal.aborted) return
    if (result.status !== 'ready') { availability.value = result.reason; return }
    manifest.value = result
    profileIndex.value = 0
    const requestedRain = rainSamples.value.findIndex((sample) => sample.at === route.query.rain)
    rainIndex.value = requestedRain >= 0 ? requestedRain : Math.max(0, eventRainIndex.value)
    await initScene()
  } catch {
    if (!operation.signal.aborted) availability.value = '案例暂时无法读取，请稍后重试。'
  }
}
async function share() {
  const current = manifest.value
  if (!current) return
  const link = router.resolve({
    name: 'atami-case',
    query: { version: current.version, epoch: epoch.value, camera: preset.value?.id, rain: selectedRain.value?.at },
  })
  const address = new URL(link.href, window.location.href).href
  try {
    await navigator.clipboard.writeText(address)
    copied.value = true
  } catch {
    void router.replace(link.fullPath)
  }
}

watch(version, () => { void loadManifest() })
watch(epoch, () => { copied.value = false; showProfileMarker(); void loadEpoch() })
watch(preset, (next, last) => { if (next && last) { copied.value = false; moveCamera() } })
watch(profileIndex, showProfileMarker)
watch(rainIndex, () => { copied.value = false })
watch(photo, setVisibility)
onMounted(() => {
  document.addEventListener('visibilitychange', setVisibility)
  void loadManifest()
})
onBeforeUnmount(() => {
  request?.abort()
  releaseScene()
  document.removeEventListener('visibilitychange', setVisibility)
})
</script>

<template>
  <main class="case-page" data-testid="atami-case">
    <header class="case-header">
      <div>
        <nav aria-label="当前位置"><RouterLink :to="overviewBack"><ArrowLeftOutlined /> 态势总览</RouterLink><span aria-hidden="true">/</span><span>历史灾害案例</span></nav>
        <h1>热海伊豆山泥石流</h1>
        <p>日本静冈县热海市 · 2021 年 7 月 3 日 · 双期航空激光测量地形</p>
      </div>
      <button v-if="manifest" type="button" @click="share" class="case-control"><ShareAltOutlined /> {{ copied ? '链接已复制' : '复制案例链接' }}</button>
    </header>

    <div v-if="!manifest" class="case-wait" role="status">
      <template v-if="availability">
        <h2>三维案例暂不可用</h2>
        <p>{{ availability }}</p>
        <div class="actions">
          <button type="button" class="case-control" @click="loadManifest">重新读取</button>
          <RouterLink v-if="version" :to="{ name: 'atami-case', query: { epoch, camera: route.query.camera, rain: route.query.rain } }">打开当前发布版 <ArrowRightOutlined /></RouterLink>
        </div>
      </template>
      <p v-else><LoadingOutlined /> 正在读取已发布场景</p>
    </div>

    <template v-else>
      <div class="case-workspace">
        <section class="scene" aria-labelledby="scene-title">
          <header class="scene-bar">
            <div><h2 id="scene-title">源头与沟道</h2><p>{{ manifest.epochs[epoch].captured_at ?? '灾后地表减去灾前地表' }}</p></div>
            <div v-glide class="epoch-switch" role="group" aria-label="地形时期" data-testid="atami-epoch-picker">
              <button v-for="item in epochs" :key="item.id" type="button" :aria-pressed="epoch === item.id" @click="chooseEpoch(item.id)">{{ item.label }}</button>
            </div>
          </header>
          <div class="scene-stage">
            <div ref="host" class="scene-canvas" :class="{ obscured: photo }" data-testid="atami-canvas" aria-label="交互式三维地形" />
            <img v-if="photo" :src="manifest.preview" alt="灾后地形静态概览" class="scene-preview">
            <div v-if="!photo" class="camera-dock">
              <div class="scene-compass" aria-label="地理北向" role="img" :style="{ '--north': `-${heading}deg` }">
                <span aria-hidden="true">北</span>
              </div>
              <div class="camera-controls" role="group" aria-label="地图操作">
                <button type="button" title="俯视" aria-label="俯视" @click="moveCamera(true)"><ArrowDownOutlined /></button>
                <button type="button" title="放大" aria-label="放大" @click="scene?.zoom(1)"><PlusOutlined /></button>
                <button type="button" title="缩小" aria-label="缩小" @click="scene?.zoom(-1)"><MinusOutlined /></button>
                <button type="button" title="恢复视角" aria-label="恢复视角" @click="moveCamera()"><RollbackOutlined /></button>
              </div>
            </div>
            <div v-if="photo || renderer === 'loading'" class="scene-notice" data-testid="atami-scene-status" role="status">
              <template v-if="renderer === 'failed'"><span>三维暂不可用，正在展示灾后静态概览</span><button type="button" @click="initScene">重试三维</button></template>
              <template v-else><LoadingOutlined /><span>正在载入{{ manifest.epochs[epoch].label }}</span></template>
            </div>
            <span v-else class="screen-reader-only" data-testid="atami-scene-status">三维已就绪</span>
            <div v-if="renderer === 'ready' && !photo" class="scene-key" aria-label="地形图例">
              <template v-if="epoch === 'difference'">
                <span class="loss">降低</span><span>阈值内</span><span class="gain">升高</span>
              </template>
              <span v-else class="surface">实测地形</span>
              <span v-if="epoch === 'difference'" class="outside" title="此处无已发布的差分读数">差分区外</span>
              <span v-if="referenceVisible && manifest.context" class="terrain-context" title="国土地理院参考地形，仅供定位">参考地形</span>
            </div>
            <div v-if="renderer === 'ready' && !photo" class="attribution">
              静冈县 · G 空间信息中心
              <template v-if="referenceVisible && manifest.context">
                <span aria-hidden="true"> · </span><a :href="manifest.context.source_url" target="_blank" rel="noopener" :title="manifest.context.attribution">国土地理院（加工）</a>
              </template>
            </div>
          </div>
          <div class="scene-footer">
            <div v-glide class="camera-tabs" role="group" aria-label="预设视角">
              <button v-for="item in manifest.presets" :key="item.id" type="button" :aria-pressed="preset?.id === item.id" @click="setCamera(item.id)"><CompassOutlined v-if="preset?.id === item.id" />{{ item.label }}</button>
            </div>
            <span class="scene-hint">拖动旋转 · 滚轮缩放 · 点击取样</span>
          </div>
        </section>

        <aside class="evidence" aria-label="地形和数据证据">
          <section class="panel" data-testid="atami-reading">
            <h2><AimOutlined /> 地形取样</h2>
            <template v-if="reading && typeof reading !== 'string'">
              <p class="coordinate">{{ reading.lat.toFixed(5) }}° N，{{ reading.lon.toFixed(5) }}° E · 1 m 格网</p>
              <dl class="reading">
                <div><dt>灾前高程</dt><dd>{{ metres(reading.before_m) }}</dd></div>
                <div><dt>灾后高程</dt><dd>{{ metres(reading.after_m) }}</dd></div>
                <div><dt>高程变化</dt><dd>{{ differenceText }}</dd></div>
              </dl>
            </template>
            <p v-else-if="reading === 'error'">此处的取样文件暂时无法读取。</p>
            <p v-else-if="reading === 'reference'">此处仅有参考地形，本期实测缺测。请在实测区域取样。</p>
            <p v-else-if="reading === null">此位置没有可取样的地形。请点击地形表面。</p>
            <p v-else>点选实测地形，查看同一位置的灾前、灾后高程与变化量。</p>
          </section>
          <section v-if="manifest.quality" class="panel quality">
            <h2>高程变化核验</h2>
            <dl class="reading">
              <div><dt>影响范围内双期覆盖</dt><dd>{{ manifest.quality.impact_coverage_pct.toFixed(2) }}%</dd></div>
              <div><dt>独立留出稳定区误差 P95</dt><dd>{{ metres(manifest.quality.held_out_p95_absolute_m) }}</dd></div>
              <div><dt>变化检出阈值</dt><dd>{{ metres(manifest.quality.threshold_m) }}</dd></div>
            </dl>
            <p v-if="referenceVisible">蓝灰色为参考地形，仅供空间定位。差分按受灾范围计算，测量缺口保留缺测。</p>
            <p v-else>差分按受灾范围计算，双期缺测的格点留空。</p>
          </section>
          <RouterLink class="receipt-link" :to="receiptLink" data-testid="atami-receipt-link"><FileTextOutlined /><span><strong>查看数据处理回执</strong><small>测绘原件、Python 函数、校验与产物</small></span><ArrowRightOutlined /></RouterLink>
        </aside>
      </div>

      <div class="case-observations">
        <section v-if="selectedProfile" class="panel profile" aria-labelledby="profile-title">
          <h2 id="profile-title">沿线高程剖面</h2>
          <p>{{ manifest.profile.label }} · 水平距离 {{ Math.round(profileAxis.length) }} m</p>
          <div class="profile-chart" aria-hidden="true">
            <i class="profile-cursor" :style="{ left: selectedProfile.distance_m / profileAxis.length * 100 + '%' }" />
            <template v-for="point in profile" :key="point.distance_m"><i class="profile-before" :style="positionStyle(point.distance_m, point.before_m)" /><i class="profile-after" :style="positionStyle(point.distance_m, point.after_m)" /></template>
          </div>
          <input v-model.number="profileIndex" type="range" min="0" :max="profile.length - 1" aria-label="剖面采样位置" :aria-valuetext="Math.round(selectedProfile.distance_m) + ' 米'" data-testid="atami-profile-range">
          <dl class="chart-values">
            <div><dt>沿线距离</dt><dd>{{ Math.round(selectedProfile.distance_m) }} m</dd></div>
            <div><dt class="before-label">灾前</dt><dd>{{ metres(selectedProfile.before_m) }}</dd></div>
            <div><dt class="after-label">灾后</dt><dd>{{ metres(selectedProfile.after_m) }}</dd></div>
          </dl>
        </section>
        <section v-if="rain && selectedRain" class="panel precipitation" aria-labelledby="rain-title">
          <h2 id="rain-title"><CloudOutlined /> 同期逐小时降雨</h2>
          <p>{{ rain.station }} · 日本标准时间 · 每小时累积</p>
          <div class="rain-chart" aria-hidden="true">
            <span v-for="(sample, index) in rainSamples" :key="sample.at" :class="{ selected: index === rainIndex, event: index === eventRainIndex }" :style="{ '--amount': (sample.amount_mm === null ? 0 : Math.max(2, sample.amount_mm / rainMax * 100)) + '%' }" />
          </div>
          <input v-model.number="rainIndex" type="range" min="0" :max="rainSamples.length - 1" aria-label="降雨观测时段" :aria-valuetext="time(selectedRain.at)" data-testid="atami-rain-range">
          <dl class="chart-values">
            <div><dt>{{ time(selectedRain.start) }} 至 {{ time(selectedRain.at) }}</dt><dd>{{ selectedRain.amount_mm === null ? '缺测' : selectedRain.amount_mm + ' mm' }}</dd></div>
          </dl>
          <div class="rain-links">
            <button v-if="eventRainIndex >= 0" type="button" @click="rainIndex = eventRainIndex">跳到事件所在小时</button>
            <a :href="selectedRain.source_url" target="_blank" rel="noopener">日本气象厅记录 <ArrowRightOutlined /></a>
          </div>
          <p>此站降雨提供同期气象背景。事件约发生于 {{ time(manifest.event_at) }}。</p>
          <details class="station-details"><summary>观测站与原始值</summary><p>{{ rain.lat.toFixed(4) }}° N，{{ rain.lon.toFixed(4) }}° E · 原表记录 {{ selectedRain.raw || '空' }}</p></details>
        </section>
      </div>
    </template>
  </main>
</template>

<style scoped>
.case-page { --case-panel: var(--aeg-color-overview-panel); --case-edge: color-mix(in srgb, var(--aeg-color-text) 15%, transparent); --case-muted: var(--aeg-color-text-secondary); --case-accent: var(--aeg-color-brand); width: min(100%, 1540px); max-width: 100%; margin: 0 auto; padding: clamp(15px, 2.6vw, 38px); display: grid; gap: 20px; }
.case-page h1, .case-page h2, .case-page p, .case-page dl, .case-page dd { margin: 0; }
.case-page h1 { font-size: clamp(27px, 3vw, 43px); line-height: 1.16; font-weight: 700; }
.case-page h2 { font-size: 17px; line-height: 1.3; font-weight: 650; }
.case-page p { color: var(--case-muted); font-size: 13px; line-height: 1.6; }
.case-page button, .case-page a { touch-action: manipulation; }
.case-page button { cursor: pointer; font: inherit; color: inherit; }
.case-page :is(button, a, input):focus-visible { outline: 2px solid var(--case-accent); outline-offset: 3px; }
.case-header { display: flex; justify-content: space-between; align-items: end; gap: 16px; }
.case-header > div { display: grid; gap: 8px; }
.case-header nav, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; font-size: 13px; color: var(--case-muted); }
.case-header a, .actions a { color: var(--case-accent); }
.case-header a, .receipt-link { text-decoration: none; }
.case-header a:hover, .receipt-link:hover { text-decoration: underline; text-underline-offset: 3px; }
.case-control { display: inline-flex; align-items: center; justify-content: center; gap: 7px; padding: 8px 12px; min-height: 40px; border: 1px solid var(--case-edge); background: var(--case-panel); border-radius: 8px; white-space: nowrap; }
.case-wait, .panel, .scene, .receipt-link { border: 1px solid var(--case-edge); background: var(--case-panel); border-radius: 12px; min-width: 0; }
.case-wait { padding: 28px; display: grid; gap: 12px; }
.case-workspace { display: grid; grid-template-columns: minmax(0, 1fr) minmax(270px, 310px); align-items: start; gap: 15px; }
.scene { overflow: hidden; }
.scene-bar, .scene-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 12px 14px; }
.epoch-switch, .camera-tabs { display: flex; align-items: center; flex-wrap: wrap; gap: 2px; }
.epoch-switch { padding: 3px; border: 1px solid var(--case-edge); border-radius: 8px; }
.epoch-switch button, .camera-tabs button { display: inline-flex; justify-content: center; align-items: center; gap: 5px; border: 1px solid transparent; border-radius: 6px; min-height: 34px; padding: 4px 10px; background: transparent; color: var(--case-muted); font-size: 13px; white-space: nowrap; }
.epoch-switch button[aria-pressed='true'], .camera-tabs button[aria-pressed='true'] { color: var(--aeg-color-text); border-color: color-mix(in srgb, var(--case-accent) 40%, transparent); background: color-mix(in srgb, var(--case-accent) 14%, transparent); }
.scene-stage {
  position: relative;
  min-height: clamp(420px, 49vh, 640px);
  isolation: isolate;
  color: var(--aeg-color-case-terrain-ink);
  --scene-grid: color-mix(in srgb, var(--aeg-color-case-terrain-line) 16%, transparent);
  background:
    radial-gradient(ellipse at 49% 44%, transparent 20%, var(--aeg-color-case-terrain-backdrop) 88%),
    repeating-linear-gradient(0deg, var(--scene-grid) 0 1px, transparent 1px 40px),
    repeating-linear-gradient(90deg, var(--scene-grid) 0 1px, transparent 1px 40px),
    var(--aeg-color-case-terrain-horizon);
}
.scene-canvas, .scene-preview { position: absolute; inset: 0; width: 100%; height: 100%; }
.scene-preview { object-fit: contain; }
.obscured { visibility: hidden; }
.attribution, .scene-key, .scene-notice, .camera-controls, .scene-compass {
  background: color-mix(in srgb, var(--aeg-color-case-terrain-paper) 94%, transparent);
  border: 1px solid var(--aeg-color-case-terrain-line);
  color: var(--aeg-color-case-terrain-ink);
  border-radius: 8px;
}
.attribution, .scene-key, .scene-notice { position: absolute; font-size: 12px; padding: 5px 8px; }
.attribution { bottom: 8px; right: 12px; font-size: 11px; color: var(--aeg-color-case-terrain-muted); }
.attribution a { color: inherit; text-underline-offset: 2px; }
.scene-canvas :deep(.cesium-viewer-bottom) { padding-left: 10px; padding-bottom: 5px; }
.scene-canvas :deep(.cesium-credit-logoContainer img) { max-width: 87px; opacity: 0.78; }
.scene-key { bottom: 38px; left: 12px; display: flex; gap: 5px 11px; flex-wrap: wrap; }
.scene-key span { display: inline-flex; align-items: center; white-space: nowrap; gap: 4px; }
.scene-key span::before { content: ''; width: 8px; height: 8px; border-radius: 2px; background: var(--aeg-color-case-terrain-neutral); }
.scene-key .loss::before { background: var(--aeg-color-case-terrain-loss); }
.scene-key .gain::before { background: var(--aeg-color-case-terrain-gain); }
.scene-key .surface::before { background: var(--aeg-color-case-terrain-marker); }
.scene-key .outside::before { background: transparent; border: 1px solid var(--aeg-color-case-terrain-muted); }
.scene-key .terrain-context::before { background: var(--aeg-color-case-terrain-context); }
.scene-notice { top: 12px; left: 12px; padding: 7px 9px; display: flex; align-items: center; gap: 7px; }
.scene-notice button { background: transparent; border: 0; color: var(--aeg-color-case-terrain-gain); text-decoration: underline; padding: 2px; }
.camera-dock { position: absolute; top: 12px; right: 12px; display: grid; gap: 8px; justify-items: center; }
.scene-compass { position: relative; width: 39px; height: 39px; border-radius: 50%; display: grid; place-items: center; }
.scene-compass span { font-size: 10px; line-height: 1; }
.scene-compass::before {
  content: ''; position: absolute; top: 3px; left: calc(50% - 5px); width: 10px; height: 9px;
  transform-origin: 50% 15.5px;
  transform: rotate(var(--north));
  clip-path: polygon(50% 0, 100% 100%, 50% 72%, 0 100%);
  background: var(--aeg-color-case-terrain-gain);
}
.camera-controls { display: grid; overflow: hidden; }
.camera-controls button { display: grid; place-items: center; width: 37px; height: 37px; background: transparent; border: 0; color: inherit; }
.camera-controls button + button { border-top: 1px solid var(--aeg-color-case-terrain-line); }
.camera-controls button:hover { background: var(--aeg-color-case-terrain-horizon); }
.camera-controls button:focus-visible { outline-offset: -3px; }
.scene-hint { color: var(--case-muted); font-size: 12px; }
.evidence { display: grid; gap: 11px; }
.panel { padding: 15px; display: grid; gap: 10px; align-content: start; }
.panel h2 .anticon { color: var(--case-accent); margin-right: 3px; }
.quality h2 { font-size: 14px; }
.reading { display: grid; gap: 7px; font-size: 13px; font-variant-numeric: tabular-nums; }
.reading div { display: flex; justify-content: space-between; gap: 9px; border-top: 1px solid var(--case-edge); padding-top: 7px; }
.reading dt, .chart-values dt { color: var(--case-muted); }
.reading dd { text-align: right; }
.receipt-link { display: flex; align-items: center; gap: 10px; padding: 12px; color: var(--aeg-color-text); }
.receipt-link > span:nth-child(2) { flex: 1; display: grid; gap: 2px; }
.receipt-link small { color: var(--case-muted); }
.receipt-link .anticon { color: var(--case-accent); }
.case-observations { display: grid; grid-template-columns: 1fr 1fr; gap: 15px; }
.profile-chart, .rain-chart { position: relative; min-height: 91px; border-bottom: 1px solid var(--case-edge); background-image: repeating-linear-gradient(to top, transparent 0 calc(25% - 1px), var(--case-edge) calc(25% - 1px) 25%); }
.profile-chart i { position: absolute; }
.profile-before, .profile-after { width: 4px; height: 4px; border-radius: 50%; transform: translate(-50%, 50%); background: var(--aeg-color-overview-accent); }
.profile-after { background: var(--aeg-color-editor-accent-amber); }
.profile-cursor { height: 100%; left: 0; border-left: 1px dashed var(--case-muted); }
.rain-chart { display: flex; gap: 1px; align-items: stretch; }
.rain-chart span { flex: 1; position: relative; }
.rain-chart span::after { content: ''; position: absolute; inset: auto 0 0; height: var(--amount); background: var(--aeg-color-overview-accent); border-radius: 2px 2px 0 0; }
.rain-chart .event { background: color-mix(in srgb, var(--aeg-color-editor-accent-amber) 23%, transparent); }
.rain-chart .selected { background: color-mix(in srgb, var(--aeg-color-editor-accent-amber) 45%, transparent); }
.rain-chart .selected::after { background: var(--aeg-color-editor-accent-amber); }
.chart-values { display: flex; flex-wrap: wrap; column-gap: clamp(10px, 4vw, 34px); row-gap: 6px; font-size: 13px; font-variant-numeric: tabular-nums; }
.chart-values dt { font-size: 12px; }
.chart-values dd { font-size: 15px; font-weight: 600; }
.chart-values .before-label { color: var(--aeg-color-overview-accent); }
.chart-values .after-label { color: var(--aeg-color-editor-accent-amber); }
.case-observations input { width: 100%; min-height: 23px; margin: 0; accent-color: var(--case-accent); }
.rain-links { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }
.rain-links a, .rain-links button { color: var(--case-accent); }
.rain-links button { padding: 0; border: 0; background: transparent; }
.station-details { color: var(--case-muted); font-size: 12px; }
.station-details summary { cursor: pointer; }
.screen-reader-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
@media (max-width: 940px) {
  .case-workspace { grid-template-columns: minmax(0, 1fr); }
  .evidence { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .case-page, .case-workspace, .case-observations { gap: 12px; }
  .case-header { flex-wrap: wrap; }
  .case-header .case-control { min-height: 35px; }
  .case-workspace, .case-observations { display: block; }
  .case-observations > * + *, .evidence { margin-top: 10px; }
  .evidence { grid-template-columns: 1fr; }
  .scene-stage { min-height: 350px; }
  .scene-bar { display: block; }
  .epoch-switch { display: grid; grid-template-columns: repeat(3, 1fr); margin-top: 8px; }
  .epoch-switch button { min-height: 40px; }
  .camera-controls button { width: 43px; height: 43px; }
  .camera-tabs button { min-height: 38px; padding: 4px 7px; }
  .attribution { inset: 10px 66px auto 8px; width: fit-content; font-size: 10px; }
  .scene-key { bottom: 33px; left: 8px; max-width: calc(100% - 50px); font-size: 11px; }
}
</style>

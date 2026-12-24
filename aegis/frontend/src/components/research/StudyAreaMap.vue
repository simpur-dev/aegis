<script setup lang="ts">
/**
 * 研究区地图（阶段 22）。
 *
 * 底图来源（按优先级）：
 *  1. 后端给了高德**官方静态图**地址（配置了 AEGIS_AMAP_KEY 时）→ 直接用；
 *  2. 否则用高德公开网页瓦片拼一张真实底图（无需 key；地图数据 © 高德地图）；
 *  3. 瓦片加载失败（离线/被拦）→ 退回示意图，不留空白。
 *
 * 圆圈是"研究区范围（中心点 + 半径）"，不是行政区边界；只作位置示意，不含任何研判含义。
 */
import { computed, ref } from 'vue'

interface Zone {
  area_id?: string
  area_label?: string
  category?: string
  center?: { latitude?: number; longitude?: number }
}

const props = defineProps<{
  latitude: number
  longitude: number
  radiusKm: number
  zones?: Zone[]
  staticImageUrl?: string
  width?: number
  height?: number
}>()

const W = computed(() => props.width ?? 640)
const H = computed(() => props.height ?? 360)
const TILE = 256
const tileFailed = ref(false)

/** 按半径选缩放级别：让研究区圆大致占画面高度的 70%。 */
const zoom = computed(() => {
  const radiusMeters = Math.max(500, (props.radiusKm || 10) * 1000)
  const targetPx = Math.min(W.value, H.value) * 0.35
  const metersPerPixelNeeded = radiusMeters / targetPx
  const cos = Math.cos((props.latitude * Math.PI) / 180)
  const z = Math.log2((156543.03392 * cos) / metersPerPixelNeeded)
  return Math.max(4, Math.min(15, Math.round(z)))
})

function lonToTile(lon: number, z: number): number {
  return ((lon + 180) / 360) * 2 ** z
}

function latToTile(lat: number, z: number): number {
  const rad = (lat * Math.PI) / 180
  return ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * 2 ** z
}

const center = computed(() => ({
  x: lonToTile(props.longitude, zoom.value),
  y: latToTile(props.latitude, zoom.value),
}))

/** 需要铺的瓦片（含各自位置）。 */
const tiles = computed(() => {
  const z = zoom.value
  const cx = center.value.x
  const cy = center.value.y
  const halfW = W.value / 2 / TILE
  const halfH = H.value / 2 / TILE
  const list: { key: string; url: string; left: number; top: number }[] = []
  for (let tx = Math.floor(cx - halfW); tx <= Math.floor(cx + halfW); tx += 1) {
    for (let ty = Math.floor(cy - halfH); ty <= Math.floor(cy + halfH); ty += 1) {
      if (ty < 0 || ty >= 2 ** z) continue
      const wrappedX = ((tx % 2 ** z) + 2 ** z) % 2 ** z
      list.push({
        key: `${z}-${tx}-${ty}`,
        url: `https://webrd0${(wrappedX % 4) + 1}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x=${wrappedX}&y=${ty}&z=${z}`,
        left: Math.round((tx - cx) * TILE + W.value / 2),
        top: Math.round((ty - cy) * TILE + H.value / 2),
      })
    }
  }
  return list
})

/** 研究区半径在画面上的像素。 */
const radiusPx = computed(() => {
  const metersPerPixel = (156543.03392 * Math.cos((props.latitude * Math.PI) / 180)) / 2 ** zoom.value
  return Math.max(8, Math.round(((props.radiusKm || 10) * 1000) / metersPerPixel))
})

const zoneDots = computed(() =>
  (props.zones ?? [])
    .map((zone) => {
      const lat = Number(zone.center?.latitude ?? NaN)
      const lon = Number(zone.center?.longitude ?? NaN)
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null
      const dx = (lonToTile(lon, zoom.value) - center.value.x) * TILE
      const dy = (latToTile(lat, zoom.value) - center.value.y) * TILE
      return { key: zone.area_id ?? `${lat}-${lon}`, left: Math.round(W.value / 2 + dx), top: Math.round(H.value / 2 + dy) }
    })
    .filter((item): item is { key: string; left: number; top: number } => item !== null),
)

function onTileError(): void {
  tileFailed.value = true
}
</script>

<template>
  <figure class="area-map">
    <!-- 1. 官方静态图（配置了 key） -->
    <img v-if="staticImageUrl" :src="staticImageUrl" alt="研究区地图" class="area-map__img" />

    <!-- 2. 高德公开瓦片拼图 -->
    <div v-else-if="!tileFailed" class="area-map__canvas" :style="{ width: `${W}px`, height: `${H}px` }">
      <img
        v-for="tile in tiles"
        :key="tile.key"
        :src="tile.url"
        alt=""
        class="area-map__tile"
        :style="{ left: `${tile.left}px`, top: `${tile.top}px` }"
        @error="onTileError"
      />
      <svg class="area-map__overlay" :width="W" :height="H" :viewBox="`0 0 ${W} ${H}`">
        <circle class="area-map__range" :cx="W / 2" :cy="H / 2" :r="radiusPx" fill="none" stroke-dasharray="6 4" />
        <circle class="area-map__center" :cx="W / 2" :cy="H / 2" r="5" />
        <circle
          v-for="dot in zoneDots"
          :key="dot.key"
          class="area-map__zone"
          :cx="dot.left"
          :cy="dot.top"
          r="4"
        />
      </svg>
      <div class="area-map__attribution">地图数据 © 高德地图</div>
    </div>

    <!-- 3. 兜底示意图 -->
    <svg v-else viewBox="0 0 320 180" class="area-map__schematic" role="img" aria-label="研究区范围示意">
      <circle cx="160" cy="80" r="60" fill="none" stroke="currentColor" stroke-dasharray="4 4" />
      <circle cx="160" cy="80" r="4" fill="currentColor" />
      <text x="160" y="165" text-anchor="middle" font-size="11">地图加载失败，仅示意研究区范围</text>
    </svg>

    <figcaption class="area-map__caption">
      中心 {{ latitude.toFixed(3) }}, {{ longitude.toFixed(3) }}｜半径 {{ radiusKm }} km
      <template v-if="zones?.length">｜候选关注片区 {{ zones.length }} 个（黄点）</template>
      <template v-if="!staticImageUrl && !tileFailed">｜底图：高德地图</template>
    </figcaption>
  </figure>
</template>

<style scoped>
.area-map {
  margin: 10px 0;
}

.area-map__canvas {
  position: relative;
  overflow: hidden;
  border-radius: 8px;
  border: 1px solid var(--aeg-color-border-surface);
  max-width: 100%;
}

.area-map__tile {
  position: absolute;
  width: 256px;
  height: 256px;
  user-select: none;
  pointer-events: none;
}

.area-map__overlay {
  position: absolute;
  left: 0;
  top: 0;
  pointer-events: none;
}

.area-map__range {
  stroke: var(--aeg-color-status-warning);
  stroke-width: 2;
}

.area-map__center {
  fill: var(--aeg-color-status-danger);
  stroke: var(--aeg-color-text-inverse);
  stroke-width: 2;
}

.area-map__zone {
  fill: var(--aeg-color-status-warning);
  stroke: var(--aeg-color-border-strong);
  stroke-width: 1;
}

.area-map__attribution {
  position: absolute;
  right: 6px;
  bottom: 4px;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--aeg-color-card) 80%, transparent);
}

.area-map__img,
.area-map__schematic {
  width: 100%;
  max-width: 640px;
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 8px;
}

.area-map__caption {
  font-size: 12px;
  opacity: 0.75;
  margin-top: 6px;
}
</style>

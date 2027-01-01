<script setup lang="ts">
import { DownOutlined, FileTextOutlined } from '@ant-design/icons-vue'
import { computed } from 'vue'

import type { OverviewSnapshot, RegionBrief } from '@/api/overview'
import { briefGaps, briefLive, briefNarrative, gapListText } from './dutyAssessment'

const props = defineProps<{
  code: string
  brief?: RegionBrief
  snapshot?: OverviewSnapshot | null
  pending: boolean
  failed: boolean
  paused: boolean
}>()
const emit = defineEmits<{ retry: [] }>()

const live = computed(() => briefLive(props.snapshot, props.code, { pending: props.pending, paused: props.paused }))
const history = computed(() => (props.brief?.history.status === 'ready' ? props.brief.history.data : undefined))
const terrain = computed(() => (props.brief?.terrain.status === 'ready' ? props.brief.terrain.data : undefined))
const literature = computed(() => (props.brief?.literature.status === 'ready' ? props.brief.literature.data ?? [] : []))
const gaps = computed(() => briefGaps(props.brief, live.value))
const narrative = computed(() => briefNarrative(props.brief))
const maxCount = computed(() => Math.max(1, ...(history.value?.events.map(row => row.count) ?? [0])))
const steepRatio = computed(() => terrain.value ? terrain.value.slope_bands.b30_45 + terrain.value.slope_bands.ge45 : 0)
const slopeLabel = computed(() => {
  const bands = terrain.value?.slope_bands
  if (!bands) return ''
  return `坡度分布：<15° 占 ${pct(bands.lt15)}，15–30° 占 ${pct(bands.b15_30)}，30–45° 占 ${pct(bands.b30_45)}，≥45° 占 ${pct(bands.ge45)}`
})

function pct(value: number): string { return Math.round(value * 100) + '%' }
function width(value: number): string { return Math.max(0, Math.min(100, value * 100)) + '%' }
function barWidth(count: number): string { return Math.max(4, Math.round(count / maxCount.value * 100)) + '%' }
function levelStyle(level?: number) { return level ? { color: `var(--aeg-risk-text-${level})` } : undefined }
</script>

<template>
  <section class="brief" aria-label="区域风险简报" data-testid="region-brief">
    <header class="brief__head">
      <h3><FileTextOutlined aria-hidden="true" />区域风险简报</h3>
      <small v-if="paused" role="status">更新暂停</small>
      <small v-else-if="pending && !brief" role="status">正在读取</small>
    </header>
    <p v-if="failed && !brief" class="brief__notice" role="status">
      区域简报暂不可用
      <button type="button" @click="emit('retry')">重试</button>
    </p>
    <template v-else-if="brief">
      <p v-if="failed" class="brief__notice" role="status">
        区域简报更新失败，显示上次读取结果。
        <button type="button" @click="emit('retry')">重试</button>
      </p>
      <div class="brief__live" role="group" aria-label="现场态势摘要">
        <span class="brief__chip" :class="'is-' + live.risk.tone" data-testid="brief-live-risk">
          <small>现场研判</small><b :style="levelStyle(live.risk.level)">{{ live.risk.text }}</b>
        </span>
        <span class="brief__chip" :class="'is-' + live.warnings.tone" data-testid="brief-live-warnings">
          <small>有效预警</small><b :style="levelStyle(live.warnings.level)">{{ live.warnings.text }}</b>
        </span>
        <span class="brief__chip" :class="'is-' + live.monitor.tone" data-testid="brief-live-monitor">
          <small>现场监测</small><b>{{ live.monitor.text }}</b>
        </span>
      </div>
      <p class="brief__facts" data-testid="brief-facts">{{ narrative }}</p>
      <p v-if="gaps.length" class="brief__gap-line" data-testid="brief-gap-line">
        数据缺口 {{ gaps.length }} 项：{{ gapListText(gaps) }}
      </p>

      <section class="brief__block" aria-label="历史灾害画像" data-testid="brief-history">
        <header><h4>历史灾害画像</h4><small>近十年 · 公路沿线台账</small></header>
        <template v-if="history">
          <template v-if="history.zero_classified">
            <p class="brief__gap">{{ history.note || '已识别事件 0 起，不能据此断定没有发生灾害。' }}</p>
          </template>
          <template v-else>
            <ul v-if="history.events.length" class="hazard-bars" aria-label="灾种构成">
              <li v-for="row in history.events" :key="row.hazard">
                <span>{{ row.label }}</span>
                <span class="hazard-bars__track"><i :style="{ width: barWidth(row.count) }"></i></span>
                <b>{{ row.count }} 起</b>
              </li>
            </ul>
            <p v-else class="brief__gap">未识别到具体灾种构成。</p>
            <p class="brief__chips">
              <span v-if="history.dominant_hazard">主导<b>{{ history.dominant_hazard }}</b></span>
              <span v-if="history.peak_month">高发<b>{{ history.peak_month }}</b></span>
              <span v-if="history.peak_year">峰值年<b>{{ history.peak_year }}</b></span>
              <span v-if="history.potential_sites !== null && history.potential_sites !== undefined">隐患点<b>{{ history.potential_sites }} 处</b></span>
            </p>
            <p v-if="history.note" class="brief__note">{{ history.note }}</p>
          </template>
          <p class="brief__note">{{ history.disclaimer }}</p>
        </template>
        <p v-else class="brief__gap">{{ brief.history.reason || '暂无历史灾害画像' }}</p>
      </section>

      <section class="brief__block" aria-label="驻地周边地形" data-testid="brief-terrain">
        <header>
          <h4>驻地周边地形</h4>
          <small v-if="terrain">行政中心 {{ terrain.radius_km }} km 窗口 · 非全县</small>
        </header>
        <template v-if="terrain">
          <dl class="terrain-figures">
            <div>
              <dt>海拔</dt>
              <dd>{{ Math.round(terrain.elevation_m.min) }}–{{ Math.round(terrain.elevation_m.max) }} m
                <small>中位 {{ Math.round(terrain.elevation_m.median) }} m</small></dd>
            </div>
            <div>
              <dt>平均坡度</dt>
              <dd>{{ terrain.slope_deg.mean_deg.toFixed(1) }}°
                <small>90 分位 {{ terrain.slope_deg.p90_deg.toFixed(1) }}°</small></dd>
            </div>
          </dl>
          <div class="slope-band" role="img" :aria-label="slopeLabel">
            <i class="band-1" :style="{ width: width(terrain.slope_bands.lt15) }"></i>
            <i class="band-2" :style="{ width: width(terrain.slope_bands.b15_30) }"></i>
            <i class="band-3" :style="{ width: width(terrain.slope_bands.b30_45) }"></i>
            <i class="band-4" :style="{ width: width(terrain.slope_bands.ge45) }"></i>
          </div>
          <p class="slope-legend">
            <span>&lt;15° {{ pct(terrain.slope_bands.lt15) }}</span>
            <span>15–30° {{ pct(terrain.slope_bands.b15_30) }}</span>
            <span>≥30° {{ pct(steepRatio) }}</span>
          </p>
          <details class="brief__source">
            <summary>取样依据</summary>
            <small>{{ terrain.window_note }}{{ terrain.method }}</small>
            <small>{{ terrain.source }} · {{ terrain.tiles.length }} 张瓦片 · 有效格 {{ terrain.valid_cells }}（缺测 {{ terrain.missing_cells }}）</small>
          </details>
        </template>
        <p v-else class="brief__gap">{{ brief.terrain.reason || '暂无驻地周边地形摘要' }}</p>
      </section>

      <details class="brief__block brief__details" data-testid="brief-literature">
        <summary>
          <h4>方法参考</h4>
          <small>{{ literature.length ? literature.length + ' 条 · 仅用于方法对照' : '仅用于方法对照' }}</small>
          <DownOutlined aria-hidden="true" />
        </summary>
        <ul v-if="literature.length" class="literature">
          <li v-for="ref in literature" :key="ref.document + ref.locator + ref.topic">
            <b>{{ ref.topic }}</b>
            <span>{{ ref.application }}</span>
            <small>{{ ref.title }} · {{ ref.locator }} · {{ ref.section }}</small>
          </li>
        </ul>
        <p v-else class="brief__gap">{{ brief.literature.reason || '暂无适用方法参考' }}</p>
        <p class="brief__note">文献仅用于方法对照，不代表本县实测结论。</p>
      </details>

      <details class="brief__block brief__details" data-testid="brief-gaps">
        <summary>
          <h4>数据缺口与来源</h4>
          <small>{{ gaps.length ? gaps.length + ' 项缺口' : '无已知缺口' }}</small>
          <DownOutlined aria-hidden="true" />
        </summary>
        <ul v-if="gaps.length" class="gaps" aria-label="数据缺口">
          <li v-for="gap in gaps" :key="gap">{{ gap }}</li>
        </ul>
        <p v-else class="brief__note">当前已知的数据项均有来源。</p>
        <ul class="sources" aria-label="数据来源">
          <li v-for="source in brief.sources" :key="source.name"><b>{{ source.name }}</b><small>{{ source.note }}</small></li>
        </ul>
      </details>
      <p class="brief__note">未收到现场告警不等于无风险；历史统计为先验，不据此抬升等级。</p>
    </template>
  </section>
</template>

<style scoped>
.brief { margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--overview-border); font-size: 14px; font-variant-numeric: tabular-nums; min-width: 0; }
.brief__head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.brief__head h3 { display: flex; align-items: center; gap: 7px; margin: 0; font-size: 15px; font-weight: 650; }
.brief__head h3 .anticon { color: var(--overview-accent); filter: drop-shadow(0 0 5px var(--overview-gleam)); }
.brief small, .brief__note { color: var(--overview-muted); font-size: 12px; line-height: 1.55; }
.brief__note { margin: 4px 0 0; }
.brief__notice { display: flex; align-items: center; gap: 8px; margin: 0 0 8px; padding: 6px 8px; border-radius: 7px;
  background: var(--overview-wash); color: var(--overview-muted); font-size: 13px; }
.brief__notice button { min-height: 36px; padding: 0 10px; border: 1px solid var(--overview-border); border-radius: 7px;
  background: transparent; color: var(--overview-accent); font: inherit; font-size: 13px; cursor: pointer; }
.brief__notice button:hover { background: var(--overview-hover); }
.brief__notice button:focus-visible, .brief__source summary:focus-visible, .brief__details summary:focus-visible { outline: 2px solid var(--overview-accent); outline-offset: 1px; }
.brief__live { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 6px; container-type: inline-size; }
@container (max-width: 323px) {
  .brief__chip:last-child { grid-column: 1 / -1; }
}
.brief__chip { display: grid; gap: 2px; min-width: 0; padding: 6px 8px; border: 1px solid var(--overview-border); border-radius: 8px;
  background: var(--overview-subtle); }
.brief__chip small { font-size: 11px; }
.brief__chip b { font-size: 13px; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; text-wrap: balance; }
.brief__chip.is-wait b { color: var(--overview-muted); font-weight: 500; }
.brief__facts { margin: 8px 0 0; font-size: 13px; line-height: 1.6; }
.brief__gap-line { margin: 6px 0 0; padding: 6px 8px; border-left: 2px solid var(--overview-accent); border-radius: 0 7px 7px 0;
  background: var(--overview-wash); color: var(--overview-muted); font-size: 13px; line-height: 1.55; }
.brief__block { border-top: 1px solid var(--overview-border); margin-top: 8px; padding-top: 8px; }
.brief__block > header { display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 2px 8px; }
.brief h4 { margin: 0; font-size: 14px; font-weight: 650; }
.brief__gap { margin: 6px 0; color: var(--overview-muted); font-size: 13px; line-height: 1.55; }
.hazard-bars { display: grid; gap: 5px; margin: 6px 0 4px; padding: 0; list-style: none; }
.hazard-bars li { display: grid; grid-template-columns: 42px minmax(0, 1fr) auto; align-items: center; gap: 8px; font-size: 13px; }
.hazard-bars__track { display: block; height: 8px; border-radius: 4px; background: var(--overview-subtle); overflow: hidden; }
.hazard-bars__track i { display: block; height: 100%; border-radius: 4px; background: var(--overview-gleam); }
.hazard-bars li b { font-size: 13px; font-weight: 600; }
.brief__chips { display: flex; flex-wrap: wrap; gap: 5px; margin: 6px 0 2px; font-size: 12px; color: var(--overview-muted); }
.brief__chips span { padding: 2px 8px; border: 1px solid var(--overview-border); border-radius: 999px; background: var(--overview-subtle); }
.brief__chips b { margin-left: 4px; color: var(--aeg-color-text); font-weight: 600; }
.terrain-figures { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; margin: 6px 0; }
.terrain-figures div { min-width: 0; padding: 6px 8px; border: 1px solid var(--overview-border); border-radius: 8px; background: var(--overview-subtle); }
.terrain-figures dt { font-size: 12px; color: var(--overview-muted); }
.terrain-figures dd { margin: 2px 0 0; font-size: 15px; font-weight: 650; }
.terrain-figures dd small { display: block; font-size: 12px; font-weight: 400; }
.slope-band { display: flex; gap: 1px; height: 10px; margin: 6px 0 4px; border-radius: 5px; overflow: hidden; background: var(--overview-subtle); }
.slope-band i { display: block; height: 100%; }
.slope-band .band-1 { background: color-mix(in srgb, var(--overview-muted) 38%, transparent); }
.slope-band .band-2 { background: color-mix(in srgb, var(--overview-accent) 38%, transparent); }
.slope-band .band-3 { background: color-mix(in srgb, var(--overview-accent) 68%, transparent); }
.slope-band .band-4 { background: var(--overview-accent); }
.slope-legend { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 2px 10px; margin: 0; color: var(--overview-muted); font-size: 12px; }
.literature, .gaps, .sources { margin: 6px 0; padding: 0; list-style: none; display: grid; gap: 6px; }
.literature li { display: grid; gap: 2px; padding: 6px 8px; border: 1px solid var(--overview-border); border-radius: 8px; background: var(--overview-subtle); }
.literature b { font-size: 13px; font-weight: 600; color: var(--overview-accent); }
.literature span { font-size: 13px; line-height: 1.55; }
.gaps li { padding: 4px 8px; border-left: 2px solid var(--overview-accent); background: var(--overview-wash); border-radius: 0 6px 6px 0; font-size: 13px; }
.sources li { display: grid; gap: 1px; }
.sources b { font-size: 12px; font-weight: 600; }
.brief__details summary { display: flex; align-items: center; gap: 8px; min-height: 44px; cursor: pointer; list-style: none; }
.brief__details summary::-webkit-details-marker { display: none; }
.brief__details summary small { margin-left: auto; }
.brief__details summary .anticon { color: var(--overview-muted); font-size: 11px; }
.brief__details[open] summary .anticon { transform: rotate(180deg); }
.brief__source { margin-top: 4px; }
.brief__source summary { min-height: 36px; padding-top: 4px; color: var(--overview-accent); font-size: 12px; cursor: pointer; }
.brief__source small { display: block; }
@media (max-width: 899px) {
  .brief__chip b { font-size: 12px; }
  .brief__block { padding-top: 7px; margin-top: 7px; }
  .brief__notice button { min-height: 44px; }
  .brief__source summary { min-height: 44px; padding-top: 8px; }
}
</style>

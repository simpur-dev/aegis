<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { StudySummary } from '@/api/hazards'
import StudyLiterature from './StudyLiterature.vue'

const props = defineProps<{ study: StudySummary }>()
const hour = ref(0)
const series = computed(() => props.study.rain?.series ?? [])
const maxRain = computed(() => Math.max(0.1, ...series.value.flatMap(p => p.values.map(v => v ?? 0))))
const passed = computed(() => props.study.audit.filter(check => check.passed).length)
watch(() => props.study, () => { hour.value = 0 })
function hourText(index: number) {
  return [index, index + 1].map(h => String(h).padStart(2, '0') + ':00').join(' – ')
}
function rainText(value: number | null | undefined) {
  return value == null ? '缺测' : value + ' mm'
}
</script>

<template>
  <section class="study" data-testid="study-findings">
    <header>
      <span>{{ study.region || '区域未明确' }} · {{ study.hazard }}<template v-if="study.radius_km"> · 中心半径 {{ study.radius_km }} km</template></span>
      <strong :class="{ caution: study.status !== 'ready' }">{{ study.label }}</strong>
    </header>
    <h3>{{ study.title }} <small v-if="study.date">{{ study.date }}</small></h3>
    <p class="lead">{{ study.summary }}</p>
    <dl v-if="study.metrics.length" class="metrics">
      <div v-for="item in study.metrics" :key="item.label">
        <dt>{{ item.label }}</dt>
        <dd>{{ item.value.toLocaleString('zh-CN') }} <small>{{ item.unit }}</small></dd>
      </div>
    </dl>
    <section v-if="series.length" class="rain">
      <header><b>{{ study.rain?.source }} · 小时累计</b><span>北京时间 {{ hourText(hour) }}</span></header>
      <div v-for="point in series" :key="point.name">
        <header><span>{{ point.name }} · {{ point.lon }}°E {{ point.lat }}°N</span><b>{{ rainText(point.values[hour]) }}</b></header>
        <div class="bars" aria-hidden="true">
          <div v-for="(value, i) in point.values" :key="i" :class="{ active: i === hour, missing: value == null }"
            :title="hourText(i) + ' · ' + rainText(value)" @click="hour = i">
            <i :style="{ height: ((value ?? 0) / maxRain * 100) + '%' }"></i>
          </div>
        </div>
      </div>
      <input v-model.number="hour" type="range" min="0" max="23" step="1" aria-label="查看同期降水时段" :aria-valuetext="hourText(hour)" />
      <header><span>00 时</span><span>12 时</span><span>24 时</span></header>
    </section>
    <aside v-if="study.limitations.length">
      <b>证据边界</b>
      <p v-for="note in study.limitations" :key="note">{{ note }}</p>
    </aside>
    <ul v-if="study.findings.length">
      <li v-for="note in study.findings" :key="note">{{ note }}</li>
    </ul>
    <details v-if="study.timeline.length" :open="study.timeline.length <= 4">
      <summary>事件记录 · {{ study.timeline.length }} / {{ study.event_count }}</summary>
      <div v-for="(event, index) in study.timeline" :key="index" class="row">
        <b>{{ event.time?.slice(0, 10) || '日期未知' }} · #{{ event.event_id }}</b>
        <span v-if="event.longitude != null && event.latitude != null">{{ event.longitude }}°, {{ event.latitude }}°</span>
        <span>{{ event.source_name || '历史目录' }}</span>
      </div>
    </details>
    <details v-if="study.zones?.length">
      <summary>候选区与事件关联 · {{ study.zones.length }}</summary>
      <div v-for="z in study.zones" :key="z.area_id" class="row">
        <b>{{ z.area_id }} · {{ z.area_label }}</b>
        <span v-if="z.historical_event_ids?.length">事件 {{ z.historical_event_ids.join('、') }}</span>
      </div>
    </details>
    <details v-if="study.inventory?.length">
      <summary>区域辅助清单 · {{ study.inventory.length }} 份</summary>
      <p>按相同半径和灾种核对。调查点、冰湖和其他目录记录不计入主目录事件数。</p>
      <div v-for="item in study.inventory" :key="item.file" class="inventory">
        <header><b>{{ item.title }} · {{ item.count }} 条</b><small>{{ item.license.toUpperCase() }}{{ item.license.includes('-nc') ? ' · 限非商业研究' : '' }}</small></header>
        <code v-for="point in item.nearest" :key="point.id">{{ point.id }} · 距中心 {{ point.km }} km</code>
      </div>
    </details>
    <StudyLiterature v-if="study.citation_note || study.citations?.length" :study="study" />
    <details v-if="study.bibliography?.length">
      <summary>延伸阅读 · {{ study.bibliography.length }} 份</summary>
      <p>以下为导入清单登记的文件，本报告未引用其正文。</p>
      <p v-for="ref in study.bibliography" :key="ref.file">{{ ref.file.split('/').pop() }}<code>SHA-256 {{ ref.sha256 }}</code></p>
    </details>
    <details v-if="study.sources.length || study.audit.length">
      <summary>来源 {{ study.sources.length }} 份 · 复核通过 {{ passed }}/{{ study.audit.length }}</summary>
      <div v-for="check in study.audit" :key="check.label" class="row">
        <span>{{ check.label }}</span><strong :class="{ caution: !check.passed }">{{ check.passed ? '通过' : '待核实' }}</strong>
      </div>
      <p v-if="study.version">导入清单 SHA-256 <code>{{ study.version }}</code></p>
      <p v-for="file in study.sources" :key="file.file">{{ file.file }}<code>SHA-256 {{ file.sha256 }}</code></p>
    </details>
    <footer>仅用于科研复核 · 跳过现场实时研判 · 未发布预警</footer>
  </section>
</template>

<style scoped>
.study {
  min-width: 0; padding: clamp(14px, 2vw, 24px); border-radius: 18px; line-height: 1.65;
  color: var(--aeg-color-text); background: linear-gradient(135deg, #20c6ea12, transparent 42%), var(--aeg-color-sunken);
  border: 1px solid var(--aeg-color-border-surface); overflow-wrap: anywhere; font-variant-numeric: tabular-nums;
}
header, .row { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 12px; align-items: center; }
span, small, dt, footer, code { font-size: 13px; color: var(--aeg-color-text-muted); font-weight: 400; }
strong { color: var(--aeg-color-status-success); font-size: 14px; }
.caution, aside b { color: var(--aeg-color-status-warning); }
h3 { margin: 8px 0 0; font-size: 22px; font-weight: 650; color: inherit; }
p { margin: 4px 0 8px; }
.lead { font-size: 15px; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(118px, 100%), 1fr)); gap: 8px; margin: 16px 0; }
.metrics div { padding: 12px; border: 1px solid var(--aeg-color-border-surface); border-radius: 12px;
  background: linear-gradient(140deg, #42bfff1c, #447cdd0d); }
dd { margin: 4px 0 0; line-height: 1.2; font-weight: 650; font-size: 22px; }
ul { padding-left: 1.2em; }
li { margin: 6px 0; }
li::marker { color: var(--aeg-color-status-info); }
aside { padding: 10px 14px; margin: 14px 0; border-left: 3px solid var(--aeg-color-status-warning); background: #e9ad3010; }
aside p { margin-bottom: 0; }
details, .row { border-top: 1px solid var(--aeg-color-border-surface); }
summary { cursor: pointer; padding: 12px 0; font-weight: 600; }
.row { padding: 8px 0; }
code { display: block; white-space: normal; font-size: 12px; }
footer { margin-top: 12px; }
.inventory { margin: 12px 0; }
.rain { margin: 14px 0; }
.rain > div { margin: 12px 0 4px; }
.bars { display: grid; grid-template-columns: repeat(24, 1fr); gap: 2px; height: 50px; margin-top: 6px; }
.bars div { display: flex; align-items: flex-end; background: #569bd515; border-radius: 3px; cursor: pointer; }
.bars i { width: 100%; border-radius: 3px; min-height: 2px; background: linear-gradient(#49cced, #3772cb); }
.bars .active { box-shadow: 0 0 0 1px var(--aeg-color-status-info); background: #569bd542; }
.bars .missing i { background: transparent; }
input { width: 100%; margin: 0; cursor: pointer; accent-color: var(--aeg-color-status-info); }
@media (max-width: 520px) {
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .metrics div { padding: 9px; }
  dd { font-size: 18px; }
  h3 { font-size: 19px; }
}
</style>

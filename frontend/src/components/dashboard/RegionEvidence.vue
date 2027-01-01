<script setup lang="ts">
import { CloudOutlined, RightOutlined } from '@ant-design/icons-vue'
import { computed, ref, watch } from 'vue'
import type { OverviewCounty, OverviewSelection, OverviewSnapshot } from '@/api/overview'
import { RISK_LABELS } from '@/api/types'
import { metricLabels } from '@/utils/telemetryLabels'
import { formatOperatingTime } from '@/utils/clock'
import { observationLabel, readingText } from './dutyAssessment'

const props = defineProps<{
  code: string
  snapshot: OverviewSnapshot | null
  county?: OverviewCounty
  archiveAvailable?: boolean
  pending: boolean
  paused: boolean
}>()
defineEmits<{ select: [NonNullable<OverviewSelection>] }>()
const data = computed(() => props.snapshot?.scope.region_code === props.code ? props.snapshot : undefined)
const readings = computed(() => data.value?.monitor.data?.readings.filter(r => r.region_code === props.code) || [])
const warnings = computed(() => data.value?.warnings.data?.items.filter(w =>
  w.source_scope === 'field' && w.released_at && !w.revoked_at && w.region_codes.includes(props.code)) ?? [])
const warningState = computed(() => {
  if (!data.value?.warnings.data) return props.pending ? '查询中' : '暂不可用'
  if (props.paused || data.value.warnings.status === 'unavailable') return '更新暂停'
  const visible = warnings.value.length
  if (!visible) return data.value.warnings.data.truncated ? '预览内无匹配预警' : '未查到现场预警'
  return (data.value.warnings.data.truncated ? '已列出 ' : '') + visible + ' 条现场预警'
})
const monitorState = computed(() => {
  if (!data.value?.monitor.data) return props.pending ? '查询中' : '暂不可用'
  if (props.paused || data.value.monitor.status === 'unavailable') return '更新暂停'
  if (!readings.value.length) return '暂无现场监测数据'
  if (readings.value.every(row => readingText(row) === '缺测')) return '所列站点均缺测'
  return '最新 ' + readings.value.length + ' 个站点'
})
const archive = computed(() => props.county?.archive)
const years = computed(() => [...new Set(archive.value?.months.map(row => row.month.slice(0, 4)))])
const selectedYear = ref('')
const month = ref(0)
const series = computed(() => archive.value?.months.filter(row => row.month.startsWith(selectedYear.value)) ?? [])
const selected = computed(() => series.value[month.value])
const peak = computed(() => Math.max(0, ...series.value.map(row => row.mm ?? 0)))
watch(archive, () => { selectedYear.value = years.value.at(-1) || '' }, { immediate: true })
watch(series, rows => { month.value = Math.max(0, rows.findIndex(m => m.mm === peak.value)) }, { immediate: true })
function shortValue(value: number | null) {
  return value === null ? '缺测' : value.toFixed(2) + ' mm'
}
</script>
<template>
  <div class="region-evidence">
    <div class="signals">
      <div>
        <strong>有效预警</strong>
        <span>{{ warningState }}</span>
      </div>
      <button v-for="warning in warnings" :key="warning.warning_id" type="button"
        @click="$emit('select', { kind: 'warning', regionCode: code, warningId: warning.warning_id })">
        <span><b>{{ warning.title_zh }}</b><small>{{ RISK_LABELS[warning.risk_level] }} · {{ formatOperatingTime(warning.released_at) }}</small></span>
        <RightOutlined aria-hidden="true" />
      </button>
      <div>
        <strong>现场监测</strong>
        <span>{{ monitorState }}</span>
      </div>
      <button v-for="r in readings" :key="r.station_id" type="button"
        @click="$emit('select', { kind: 'station', regionCode: code, stationId: r.station_id })">
        <span><b>{{ data?.monitor.data?.stations.find(s => s.station_id === r.station_id)?.name_zh || r.station_id }}</b>
          <small>{{ metricLabels[r.metric] || r.metric }} · {{ observationLabel(r, data?.generated_at) }}</small></span>
        <strong>{{ readingText(r) }}</strong><RightOutlined aria-hidden="true" />
      </button>
    </div>
    <div v-if="archive && selected" class="history" data-testid="rain-history">
      <header>
        <strong><CloudOutlined aria-hidden="true" /> 历史降水</strong>
        <select v-model="selectedYear" aria-label="降水档案年份">
          <option v-for="year in years" :key="year" :value="year">{{ year }} 年</option>
        </select>
      </header>
      <p aria-live="polite"><b>{{ month + 1 }} 月 · {{ shortValue(selected.mm) }}<small v-if="selected.mm === peak && peak > 0">年内最高</small></b>
        <span>{{ selected.days }}/{{ selected.expected }} 天有效</span></p>
      <div class="rain-bars" role="group" aria-label="逐月累计降水">
        <button v-for="(m, i) in series" :key="m.month" type="button" :aria-pressed="month === i"
          :aria-label="(i + 1) + '月，' + shortValue(m.mm)" @click="month = i" @focus="month = i">
          <i :class="{ missing: m.mm === null }" :style="{height: m.mm === null ? '18px' : Math.max(2, 58 * m.mm / (peak || 1)) + 'px'}"></i>
          {{ i + 1 }}
        </button>
      </div>
      <small>代表点按月累计，缺日不合计。仅供历史对照。</small>
      <details>
        <summary>{{ archive.source }} · 查看取样依据</summary>
        <small>{{ archive.station_id }} · {{ archive.latitude }}°N，{{ archive.longitude }}°E</small>
        <small>最近格点取样，日累计截至北京时间 20 时。PR 编号沿用原档案，按县名与坐标核对。</small>
        <RouterLink :to="{ path: '/data-processing', query: { dataset: archive.dataset, panel: 'source' } }">查看数据处理 <RightOutlined aria-hidden="true" /></RouterLink>
      </details>
    </div>
    <small v-else-if="county && archiveAvailable === false">历史降水档案暂不可用。</small>
    <small v-else-if="county">当前历史降水档案未覆盖该县区。</small>
  </div>
</template>
<style scoped>
.region-evidence { font-size: 14px; font-variant-numeric: tabular-nums; }
.signals, .history { border-top: 1px solid var(--overview-border); padding: 8px 0; margin-top: 8px; }
.signals { max-height: 270px; overflow: auto; }
.signals > div, .signals button, header, p, a { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.signals > div { min-height: 32px; }
.signals > div span, small, p span { font-size: 13px; color: var(--overview-muted); }
small { display: block; line-height: 1.55; }
button, select { border: 0; background: none; color: inherit; cursor: pointer; font: inherit; }
.signals button { background: var(--overview-wash); width: 100%; min-height: 44px; border-radius: 7px; padding: 6px 8px; margin-block: 4px; text-align: left; }
.signals button > span:first-child { margin-right: auto; }
.signals button:hover { background: var(--overview-hover); }
.signals button strong, .anticon, a, summary { color: var(--overview-accent); }
select { border: 1px solid var(--overview-border); border-radius: 7px; padding: 5px 8px; background: var(--overview-face); min-height: 36px; }
p { margin: 6px 0 0; }
p b { font-size: 16px; }
p b small { color: var(--overview-accent); display: inline-block; margin-left: 7px; font-size: 12px; font-weight: 500; }
.rain-bars button:focus-visible { outline: 2px solid var(--overview-accent); }
@media (max-width: 349px), (min-width: 900px) and (max-width: 1050px) { p b small { display: none; } }
.rain-bars { display: grid; grid-template-columns: repeat(12, minmax(0,1fr)); gap: 2px; margin: 4px 0 8px; }
.rain-bars button { display: flex; flex-direction: column; gap: 6px; justify-content: flex-end; align-items: center; height: 86px; padding: 3px 0; font-size: 12px; color: var(--overview-muted); border-radius: 5px; }
.rain-bars i { width: 60%; max-width: 21px; background: var(--overview-gleam); border-radius: 4px 4px 1px 1px; }
.rain-bars button:is(:hover,[aria-pressed=true]) { color: var(--overview-accent); background: var(--overview-wash); }
.rain-bars button:is(:hover,[aria-pressed=true]) i { background: var(--overview-accent); box-shadow: 0 0 9px var(--overview-gleam); }
.rain-bars button i.missing { border: 1px dashed var(--overview-muted); background: none; }
summary, a { padding: 10px 0 0; cursor: pointer; font-size: 13px; min-height: 36px; }
</style>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { DatabaseOutlined, ReloadOutlined } from '@ant-design/icons-vue'
import { api } from '@/api/client'
import type { TelemetryReading } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'
import { metricLabels, qualityLabels, readingSources } from '@/utils/telemetryLabels'

const props = defineProps<{ region: unknown; metric: unknown }>()
const emit = defineEmits<{ pick: [region: string, metric: string] }>()
const opened = ref(false)
const pending = ref(false)
const failed = ref(false)
const rows = ref<TelemetryReading[]>([])
const filter = ref('')
const toggle = ref<HTMLButtonElement>()
let request: AbortController | undefined

const choices = computed(() => {
  const q = filter.value.trim().toLowerCase()
  const latest = new Map<string, TelemetryReading>()
  for (const row of rows.value) {
    if (!row.region_code || !row.metric) continue
    const label = metricLabels[row.metric] ?? row.metric
    if (q && ![row.region_code, row.metric, label, row.station_id, row.source, origin(row)].join(' ').toLowerCase().includes(q)) continue
    const key = JSON.stringify([row.region_code, row.metric, row.source])
    const prev = latest.get(key)
    if (!prev || Date.parse(row.observed_at) > Date.parse(prev.observed_at) ||
        (row.observed_at === prev.observed_at && Date.parse(row.ingested_at) > Date.parse(prev.ingested_at))) {
      latest.set(key, row)
    }
  }
  return [...latest.values()].sort((a, b) => Date.parse(b.observed_at) - Date.parse(a.observed_at))
})

function origin(row: TelemetryReading) {
  if (row.source === 'simulator') return '模拟演练'
  if (row.source.startsWith('replay:')) return '历史回放'
  return readingSources[row.source] ?? row.source
}

async function load() {
  request?.abort()
  const controller = new AbortController()
  request = controller
  pending.value = true
  failed.value = false
  try {
    const data = await api.telemetry({ limit: 120 }, controller.signal)
    if (!controller.signal.aborted) rows.value = data.items
  } catch {
    if (!controller.signal.aborted) failed.value = true
  } finally {
    if (!controller.signal.aborted) pending.value = false
  }
}

function close() {
  request?.abort()
  opened.value = false
  filter.value = ''
  toggle.value?.focus({ preventScroll: true })
}

function pick(row: TelemetryReading) {
  if (row.metric !== props.metric || row.region_code !== props.region) emit('pick', row.region_code, row.metric)
  close()
}

function onEscape(event: KeyboardEvent) {
  if (!opened.value) return
  event.stopPropagation()
  close()
}

function toggleList() {
  if (opened.value) return close()
  opened.value = true
  void load()
}
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <div class="pick" @keydown.esc="onEscape">
    <button ref="toggle" type="button" class="pick-toggle" :aria-expanded="opened" @click="toggleList">
      <DatabaseOutlined aria-hidden="true" />
      {{ opened ? '收起近期读数' : '从近期读数填入' }}
      <small v-if="region === 'RG-CHUAN-01'">当前为示例区划</small>
    </button>
    <div v-if="opened" class="pick-body">
      <div class="pick-tools">
        <input v-model="filter" type="search" aria-label="筛选近期读数" placeholder="区划、站点或指标" />
        <button type="button" aria-label="刷新近期读数" :disabled="pending" @click="load">
          <ReloadOutlined aria-hidden="true" />
        </button>
      </div>
      <p v-if="pending" role="status">正在获取近期读数…</p>
      <p v-else-if="failed" role="alert">暂时无法读取，可刷新重试或在下方手动填写。</p>
      <p v-else-if="!choices.length" role="status">{{ filter.trim() ? '没有匹配的读数' : '暂无读数，可手动填写' }}</p>
      <template v-else>
        <p>选一条填入区划和指标。运行时会查询该区划下的所有匹配来源。</p>
        <div class="pick-list" role="group" aria-label="近期读数">
          <button v-for="row in choices" :key="JSON.stringify([row.region_code, row.metric, row.source])"
            type="button" class="pick-row" @click="pick(row)">
            <strong>{{ row.region_code }} · {{ metricLabels[row.metric] ?? row.metric }}</strong>
            <span>{{ row.value === null || row.quality_flag === 'missing' ? '缺测' : row.value + ' ' + row.unit }}</span>
            <small>{{ row.station_id }} · {{ origin(row) }} · {{ qualityLabels[row.quality_flag] }} · {{ formatOperatingTime(row.observed_at).slice(5,16) }}</small>
          </button>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.pick {
  border: 1px solid var(--aeg-color-brand-line);
  border-radius: 11px;
  margin-bottom: 12px;
  background: linear-gradient(115deg, var(--aeg-color-brand-soft), var(--aeg-color-editor-panel));
}
.pick button, .pick input {
  font: inherit;
  background: transparent;
  border: 0;
  border-radius: 9px;
  font-size: 13px;
  color: var(--aeg-color-text);
}
.pick button { cursor: pointer; min-height: 36px; }
.pick button:hover { background: var(--aeg-color-brand-soft); }
.pick .pick-toggle, .pick-tools { display: flex; align-items: center; gap: 8px; }
.pick .pick-toggle { padding: 8px 10px; width: 100%; font-weight: 600; color: var(--aeg-color-brand-hover); flex-wrap: wrap; }
.pick small, .pick p { font-size: 12px; font-weight: 400; line-height: 1.5; color: var(--aeg-color-text-secondary); }
.pick p { margin: 6px 0; }
.pick-toggle small { margin-inline-start: auto; }
.pick-body { padding: 4px 10px 10px; }
.pick-tools input { min-width: 0; flex: 1; padding: 8px 10px; background: var(--aeg-color-sunken); }
.pick-tools button { min-width: 36px; }
.pick-list { max-height: 196px; overflow: auto; overscroll-behavior: contain; }
.pick .pick-row {
  width: 100%;
  display: grid;
  gap: 4px;
  grid-template-columns: minmax(0, 1fr) auto;
  margin: 3px 0;
  padding: 9px;
  text-align: left;
  overflow-wrap: anywhere;
  background: var(--aeg-color-sunken);
}
.pick-row small { grid-column: 1/-1; }
.pick-row span { font-variant-numeric: tabular-nums; }
</style>

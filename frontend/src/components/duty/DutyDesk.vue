<script setup lang="ts">
import {
  ArrowLeftOutlined, ArrowRightOutlined, BellOutlined, DatabaseOutlined, EnvironmentOutlined,
  FileSearchOutlined, PlayCircleOutlined, ReloadOutlined, RightOutlined, SearchOutlined, RadarChartOutlined,
} from '@ant-design/icons-vue'
import { useMediaQuery } from '@vueuse/core'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { accessRevision } from '@/api/access'
import type { AlertDto } from '@/api/alerts'
import { OVERVIEW_SOURCE_LABELS, type OverviewSource } from '@/api/overview'
import { RISK_LABELS, type RiskLevel } from '@/api/types'
import AlertStack from '@/components/assistant/AlertStack.vue'
import HandlingBar from '@/components/assistant/HandlingBar.vue'
import { compactWarningTitle } from '@/components/assistant/assistantContext'
import { alertSource, useAlerts } from '@/composables/useAlerts'
import { formatOperatingTime, operatingClock } from '@/utils/clock'
import { vGlide } from '@/utils/tabGlide'

const route = useRoute()
const router = useRouter()
const narrow = useMediaQuery('(max-width: 899px)')
const {
  openCards, openCounts, urgentCards, urgentCounts, syncError, syncing, refresh,
  paging, loadMore, atListLimit, lastSyncAt, snoozeActive,
} = useAlerts()
const stack = ref<InstanceType<typeof AlertStack>>()
const tasks = ref<InstanceType<typeof HandlingBar>>()
const queue = ref<HTMLElement>()
const detailPanel = ref<HTMLElement>()
const search = ref('')
const pinned = ref('')
const offline = ref(!navigator.onLine)
const failed = ref(false)
watch(syncError, error => { if (error) failed.value = true })
watch(lastSyncAt, when => { failed.value = !when })
const locked = computed(() => offline.value || failed.value || !!syncError.value || !lastSyncAt.value)
const updated = computed(() => lastSyncAt.value ? operatingClock(new Date(lastSyncAt.value).toISOString()) : '')
const focusId = computed(() => typeof route.query.warning === 'string' ? route.query.warning.trim() : '')
const byId = computed(() => new Map(openCards.value.map(row => [row.warning_id, row])))
const sources = Object.keys(OVERVIEW_SOURCE_LABELS) as OverviewSource[]
const explicit = computed(() => sources.find(s => s === route.query.source))
const source = computed<OverviewSource>(() => {
  const selected = byId.value.get(focusId.value)
  if (selected) return alertSource(selected)
  if (explicit.value) return explicit.value
  return focusId.value ? 'unverified' : 'field'
})
const urgent = computed(() => route.query.queue === 'urgent')
const sourceCounts = computed(() => urgent.value ? urgentCounts.value : openCounts.value)
const tabs = computed(() => sources.filter(key => key === 'field' || key === 'drill' || key === source.value || openCounts.value[key]))
const total = computed(() => sourceCounts.value[source.value] ?? 0)
const urgentIds = computed(() => new Set(urgentCards.value.map(card => card.warning_id)))
const rows = computed(() => (urgent.value ? urgentCards.value : openCards.value)
  .filter(card => alertSource(card) === source.value)
  .sort((a, b) => Number(urgentIds.value.has(b.warning_id)) - Number(urgentIds.value.has(a.warning_id))))
const visible = computed(() => {
  const term = search.value.trim().toLowerCase()
  return term ? rows.value.filter(card => [card.title, card.warning_id, card.region_code, card.assigned_to, card.ack_by]
    .some(value => value?.toLowerCase().includes(term))) : rows.value
})
const nextSource = computed(() => tabs.value.find(key => key !== source.value && (sourceCounts.value[key] ?? 0) > 0))
const more = computed(() => atListLimit.value && rows.value.length < total.value)
const currentId = computed(() => {
  const target = focusId.value || (!narrow.value ? pinned.value : '')
  // During a search do not offer actions on a different, hidden record.
  if (!narrow.value && search.value.trim() && !visible.value.some(card => card.warning_id === target)) return ''
  return target
})
const current = computed(() => byId.value.get(currentId.value))
const activeSource = computed(() => current.value && alertSource(current.value))
const level = (card: AlertDto) => RISK_LABELS[card.level as RiskLevel] || '等级待核实'
const title = (card: AlertDto) => {
  const text = compactWarningTitle(card.title?.trim() || '', card.region_code)
  const duplicateGrade = '（' + level(card) + '）'
  return (text.endsWith(duplicateGrade) ? text.slice(0, -duplicateGrade.length) : text) || '区域预警'
}

function state(card: AlertDto) {
  if (!card.alert_id) return '同步中'
  if (card.status === 'acked') return '已接手'
  if (snoozeActive(card)) return '已暂缓'
  if (card.status === 'escalated') return '已升级'
  return urgentIds.value.has(card.warning_id) ? '待确认' : '在案'
}

// Pin the first visible record once. Background sorting must not move the action target.
watch([source, urgent, focusId, accessRevision], ([key, pending], [oldKey, oldPending]) => {
  pinned.value = ''
  if (key !== oldKey || pending !== oldPending) search.value = ''
})
watch([visible, narrow, focusId, lastSyncAt, source, urgent], () => {
  if (!narrow.value && !focusId.value && !pinned.value && lastSyncAt.value) {
    pinned.value = visible.value[0]?.warning_id ?? ''
  }
}, { immediate: true })
const where = (key: OverviewSource, pending: boolean, warning?: string) => ({
  path: '/warnings', hash: '#handling',
  query: { source: key, queue: pending ? 'urgent' : undefined, warning: warning || undefined },
})
function switchGroup(key: OverviewSource, pending = urgent.value) {
  if (key === source.value && pending === urgent.value && !focusId.value && !search.value) return
  search.value = ''
  if (!focusId.value && !visible.value.some(row => row.warning_id === pinned.value)) pinned.value = visible.value[0]?.warning_id ?? ''
  void router.replace(where(key, pending))
}

let returnId = ''
let oldScroll = 0
async function choose(card: AlertDto) {
  returnId = card.warning_id
  oldScroll = queue.value?.closest('.main-content')?.scrollTop || 0
  const target = where(source.value, urgent.value, card.warning_id)
  if (focusId.value) await router.replace(target)
  else await router.push(target)
  await nextTick()
  if (narrow.value) {
    const main = detailPanel.value?.closest('.main-content')
    if (main) main.scrollTop = 0
    detailPanel.value?.focus({ preventScroll: true })
  }
}
function backToList() {
  if (returnId === focusId.value) router.back()
  else void router.replace(where(source.value, urgent.value))
}
let restoreFrame: number | undefined
watch(focusId, async (now, previous) => {
  if (restoreFrame !== undefined) cancelAnimationFrame(restoreFrame)
  if (now || !previous) return
  await nextTick()
  restoreFrame = requestAnimationFrame(() => {
    const parent = queue.value?.closest('.main-content')
    if (parent && narrow.value) parent.scrollTop = oldScroll
    const row = Array.from(queue.value?.querySelectorAll<HTMLButtonElement>('[data-warning]') ?? [])
      .find(item => item.dataset.warning === previous)
    const target = row ?? queue.value
    target?.focus({ preventScroll: true })
    row?.scrollIntoView?.({ block: 'nearest' })
  })
  returnId = ''
})

function checkSeat() { return stack.value?.canAct() ?? false }
function syncAll() {
  if (document.hidden || offline.value) return
  if (!syncing.value) refresh()
  tasks.value?.refresh()
}
function networkChanged() {
  offline.value = !navigator.onLine
  failed.value = true
  if (!offline.value) syncAll()
}
let timer: number | undefined
onMounted(() => {
  if (!lastSyncAt.value && !syncing.value) refresh()
  timer = window.setInterval(syncAll, 15_000)
  document.addEventListener('visibilitychange', syncAll)
  window.addEventListener('online', networkChanged)
  window.addEventListener('offline', networkChanged)
})
onBeforeUnmount(() => {
  if (restoreFrame !== undefined) cancelAnimationFrame(restoreFrame)
  window.clearInterval(timer)
  document.removeEventListener('visibilitychange', syncAll)
  window.removeEventListener('online', networkChanged)
  window.removeEventListener('offline', networkChanged)
})
</script>

<template>
  <section id="handling" class="desk" aria-labelledby="handling-title" :class="{ 'has-detail': !!focusId }">
    <header class="desk-head">
      <div class="desk-title">
        <h1 id="handling-title">告警与任务</h1>
        <span class="sync" :class="{ paused: locked }" role="status">
          {{ offline ? '网络已断开' : syncError ? '更新暂停' : updated && !locked ? '同步于 ' + updated : '正在同步' }}
        </span>
      </div>
      <nav aria-label="值班工具">
        <RouterLink to="/warnings"><DatabaseOutlined aria-hidden="true" />预警台账</RouterLink>
        <RouterLink to="/monitor#drill"><PlayCircleOutlined aria-hidden="true" />处置演练</RouterLink>
        <button type="button" :disabled="syncing || offline" aria-label="刷新告警与任务" @click="syncAll">
          <ReloadOutlined aria-hidden="true" :spin="syncing" /><span class="refresh-copy">刷新</span>
        </button>
      </nav>
    </header>
    <p v-if="offline || syncError" class="sync-error" role="alert">
      {{ offline ? '网络中断' : syncError }} · {{ updated ? '保留 ' + updated + ' 的告警记录' : '暂无可用记录' }}，同步恢复前暂停办理。
    </p>

    <div class="workspace" :class="{ 'no-target': !currentId }">
      <section ref="queue" class="queue surface" aria-label="在案告警" tabindex="-1">
        <div class="queue-tabs" v-glide role="group" aria-label="按来源查看告警">
          <button v-for="key in tabs" :key="key" :aria-pressed="source === key" :data-testid="'source-' + key"
            type="button" @click="switchGroup(key)">
            {{ OVERVIEW_SOURCE_LABELS[key] }} <b>{{ lastSyncAt ? openCounts[key] ?? 0 : '—' }}</b>
          </button>
        </div>
        <div v-if="rows.length || search || more || urgent" class="tools">
          <label><SearchOutlined /><input v-model="search" type="search" aria-label="搜索已加载告警" placeholder="搜标题、区划、编号或席位" /></label>
          <button type="button" class="only" :aria-pressed="urgent" @click="switchGroup(source, !urgent)">
            <BellOutlined aria-hidden="true" />待确认 {{ lastSyncAt ? urgentCounts[source] ?? 0 : '—' }}
          </button>
        </div>
        <p v-if="urgent" class="subset">仅看待确认的红橙告警<button type="button" @click="switchGroup(source, false)">显示全部</button></p>
        <ul v-if="visible.length" aria-label="告警列表" class="records">
          <li v-for="card in visible" :key="card.warning_id">
            <button type="button" class="record" :data-warning="card.warning_id" :aria-current="currentId === card.warning_id || undefined"
              :class="{ urgent: source === 'field' && urgentIds.has(card.warning_id) }" @click="choose(card)">
              <span class="record-top">
                <span class="grade" :style="{ '--grade': source === 'field' ? 'var(--aeg-risk-text-' + card.level + ')' : undefined }">{{ level(card) }}</span>
                <strong>{{ title(card) }}</strong>
                <span class="status">{{ state(card) }}</span>
              </span>
              <span class="record-bottom">
                <span>{{ card.region_code || '区划待核实' }}</span>
                <time :datetime="card.created_at">{{ formatOperatingTime(card.created_at).slice(5) }}</time>
                <span class="short-id">#{{ card.warning_id.slice(-6) }}</span>
              </span>
              <RightOutlined class="chevron" aria-hidden="true" />
            </button>
          </li>
        </ul>
        <div v-else-if="!more || search" class="empty" role="status">
          <RadarChartOutlined class="empty-icon" aria-hidden="true" />
          <strong>{{ search ? '已加载的告警中没有匹配项' : !lastSyncAt ? (locked && !syncing ? '告警暂不可用' : '正在读取告警…')
            : '暂无' + OVERVIEW_SOURCE_LABELS[source] + (urgent ? '待确认告警' : '在案告警') }}</strong>
          <div class="empty-links">
            <button v-if="search" type="button" @click="search = ''">清除搜索</button>
            <template v-else-if="lastSyncAt">
              <RouterLink v-if="source === 'field' && !urgent" to="/dashboard#monitor">查看现场监测 <ArrowRightOutlined aria-hidden="true" /></RouterLink>
              <button v-if="urgent && openCounts[source]" type="button" @click="switchGroup(source, false)">查看全部在案</button>
              <button v-else-if="nextSource" type="button" @click="switchGroup(nextSource)">
                查看 {{ sourceCounts[nextSource] }} 条{{ OVERVIEW_SOURCE_LABELS[nextSource] }}告警 <ArrowRightOutlined aria-hidden="true" />
              </button>
            </template>
          </div>
        </div>
        <button v-if="more" class="load-more" type="button" :disabled="paging || syncing" @click="loadMore">
          {{ paging ? '加载中…' : '加载更多' }} · {{ rows.length }} / {{ total }}
        </button>
      </section>
      <section v-if="currentId" ref="detailPanel" class="case-desk surface" tabindex="-1" aria-label="当前预警处置" data-testid="duty-detail">
        <div class="context">
          <button v-if="narrow" type="button" class="back" @click="backToList"><ArrowLeftOutlined aria-hidden="true" />告警列表</button>
          <span class="number" :title="currentId">预警编号 <code>{{ currentId }}</code></span>
          <RouterLink v-if="activeSource === 'field'" :to="{ path: '/dashboard', hash: '#risk-map', query: {warning: currentId, region: current?.region_code || undefined} }">
            <EnvironmentOutlined />地图定位
          </RouterLink>
          <RouterLink :to="{ path: '/data-processing', query: {warning: currentId} }"><FileSearchOutlined />数据依据</RouterLink>
        </div>
        <AlertStack ref="stack" desk :warning-id="currentId" :readonly="locked" />
        <p v-if="current && !visible.includes(current)" class="subset" role="status">
          当前告警不在筛选结果中
          <button type="button" @click="switchGroup(source, false)">查看全部在案</button>
        </p>
        <HandlingBar ref="tasks" :key="accessRevision" desk :warning-id="currentId" :check-seat="checkSeat"
          :can-transfer="!!stack?.canTransfer" :readonly="locked || !current?.alert_id" @request-seat="checkSeat" />
      </section>
    </div>
  </section>
</template>

<style scoped>
.desk {
  --ink: var(--aeg-color-text);
  --muted: var(--aeg-color-text-secondary);
  --accent: var(--warning-accent);
  --edge: var(--warning-card-edge);
  --faint: color-mix(in srgb, var(--warning-line) 65%, transparent);
  --wash: color-mix(in srgb, var(--accent) 9%, transparent);
  --tile: color-mix(in srgb, var(--warning-raised) 70%, var(--warning-panel));
  color: var(--ink);
  padding-bottom: 24px;
}
h1, p, ul { margin: 0; }
.desk-head, .desk-title, .context, nav, .tools, .record-top, .record-bottom, .subset {
  display: flex;
  align-items: center;
  gap: 12px;
}
.desk-head { justify-content: space-between; flex-wrap: wrap; margin: 2px 0 18px; }
h1 { font-size: clamp(21px, 2vw, 27px); font-weight: 700; letter-spacing: .01em; }
.sync { color: var(--muted); font-size: 13px; }
.sync::before {
  content: ''; display: inline-block; width: 7px; height: 7px; margin: 0 7px 1px 0;
  border-radius: 50%; background: var(--aeg-color-status-success, #32cfac); box-shadow: 0 0 10px #36ddb885;
}
.sync.paused::before { background: var(--muted); box-shadow: none; }
.sync-error {
  border-radius: 12px; color: var(--aeg-tag-orange-text); background: var(--aeg-tag-orange-bg);
  padding: 10px 15px; margin-bottom: 12px; overflow-wrap: anywhere;
}
button, a {
  color: inherit; cursor: pointer; text-decoration: none; border: 0; background: transparent;
  padding: 0; font: inherit; font-weight: 550;
  transition: color var(--aeg-motion-fast), background-color var(--aeg-motion-fast), border-color var(--aeg-motion-fast);
}
button:disabled { cursor: default; opacity: .7; }
.desk :deep(:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
nav { gap: 8px; font-size: 14px; }
nav a, nav button, .only, .context a, .back, .empty button, .load-more {
  display: inline-flex; justify-content: center; align-items: center; gap: 7px; min-height: 38px;
  border-radius: 11px; padding: 0 13px; white-space: nowrap;
  background: var(--tile); border: 1px solid var(--edge);
}
nav a:nth-child(2) { color: var(--muted); background: transparent; border-color: transparent; }
nav a:hover, nav button:hover, .context a:hover, .empty button:hover, .load-more:hover, .back:hover {
  color: var(--accent); border-color: var(--accent); background: var(--wash);
}
.workspace { display: grid; grid-template-columns: minmax(340px, 36fr) minmax(0, 64fr); gap: 18px; align-items: start; }
.workspace.no-target { grid-template-columns: minmax(0,1fr); }
.surface {
  min-width: 0; border-radius: 20px; background:
    radial-gradient(ellipse at 20% -12%, var(--warning-glow), transparent 52%),
    var(--warning-panel);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), 0 8px 24px #02142d15;
  border: 1px solid var(--edge);
}
.queue { padding: 16px; display: grid; gap: 14px; grid-template-columns: minmax(0,1fr); }
.queue-tabs {
  display: flex; flex-wrap: wrap; gap: 4px; align-items: center;
  border-bottom: 1px solid var(--faint); padding-bottom: 10px;
}
.queue-tabs button {
  padding: 0 14px; display: inline-flex; align-items: center; gap: 9px; min-height: 38px;
  color: var(--muted); font-size: 15px; border-radius: 12px; border: 1px solid transparent;
}
.queue-tabs button b { font-size: 14px; color: inherit; }
.queue-tabs button[aria-pressed=true], .only[aria-pressed=true] {
  background: linear-gradient(145deg, color-mix(in srgb, var(--accent) 20%, transparent), var(--wash));
  border-color: color-mix(in srgb, var(--accent) 56%, var(--warning-line)); color: var(--accent);
  box-shadow: inset 0 0 12px var(--wash), 0 0 16px var(--wash);
}
.tools { gap: 9px; font-size: 13px; }
.tools label {
  display: flex; flex: 1; align-items: center; gap: 8px; min-width: 0;
  border: 1px solid var(--warning-line); background: var(--warning-deep); color: var(--muted);
  border-radius: 11px; padding: 0 12px;
}
.tools input { background: transparent; border: 0; height: 38px; width: 100%; min-width: 0; color: var(--ink); font: inherit; }
.tools input::placeholder { color: var(--muted); }
.tools label:focus-within { border-color: var(--accent); }
.tools label input:focus-visible { outline: none; }
.only { padding: 0 11px; min-height: 40px; }
.subset { justify-content: space-between; font-size: 13px; color: var(--muted); }
.subset button, .queue-tabs button:hover, .only:hover { color: var(--accent); }
.records { padding: 0; list-style: none; display: grid; gap: 10px; }
.record {
  display: grid; width: 100%; gap: 12px; position: relative; padding: 16px 28px 16px 15px;
  background: var(--tile); border-radius: 14px; border: 1px solid var(--faint); text-align: start;
}
.record:hover { background-color: color-mix(in srgb, var(--tile) 89%, var(--accent)); border-color: var(--edge); }
.record[aria-current=true] {
  border-color: color-mix(in srgb, var(--accent) 80%, transparent);
  box-shadow: inset 3px 0 var(--accent), 0 0 14px var(--wash);
  background: linear-gradient(100deg, color-mix(in srgb, var(--accent) 15%, var(--tile)), var(--tile));
}
.record-top { gap: 8px; font-size: 16px; }
.record-top strong { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.grade, .status { font-size: 13px; white-space: nowrap; }
.grade {
  border-radius: 7px; padding: 2px 7px; color: var(--grade, var(--muted));
  background: color-mix(in srgb, var(--grade, var(--muted)) 11%, transparent);
}
.status, .record-bottom { color: var(--muted); }
.record.urgent .status { color: var(--aeg-tag-red-text); }
.record-bottom { font-size: 13px; font-weight: 400; flex-wrap: wrap; gap: 6px 12px; overflow-wrap: anywhere; }
.short-id { margin-left: auto; font-family: ui-monospace, monospace; }
.chevron { position: absolute; right: 10px; top: calc(50% - 6px); font-size: 12px; color: var(--muted); }
.record[aria-current=true] .chevron { color: var(--accent); }
.empty {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 18px;
  padding: 36px 8px 54px; text-align: center; color: var(--muted);
}
.empty-icon { font-size: 38px; color: var(--accent); filter: drop-shadow(0 0 14px var(--warning-glow)); }
.empty strong { font-size: 17px; color: var(--ink); }
.empty-links { display:flex; gap: 14px; flex-wrap:wrap; justify-content:center; align-items:center; font-size:14px; }
.empty-links a { color: var(--accent); }
.empty button { background: var(--wash); color: var(--ink); }
.case-desk { padding: 18px 20px; display: grid; gap: 14px; }
.context { gap: 8px; flex-wrap: wrap; color: var(--muted); font-size: 13px; }
.number { margin-right: auto; overflow-wrap: anywhere; }
.number code { font-size: inherit; font-family: ui-monospace, monospace; }
.context a, .back { color: var(--accent); padding: 0 9px; min-height: 34px; font-size: 13px; }
.case-desk :deep(.alerts), .case-desk :deep(.handling) {
  border: none; background: transparent; padding: 0; min-width: 0; color: var(--muted); gap: 10px;
  --assistant-copy: var(--muted); --assistant-edge: var(--warning-line);
  --assistant-card-base: var(--tile); --assistant-card-fill: var(--tile);
}
.case-desk :deep(.alert) {
  padding: 17px; background: linear-gradient(112deg, var(--wash), transparent), var(--tile);
  border: 1px solid var(--edge); border-radius: 15px;
}
.case-desk :deep(.alert__level) { font-size: 14px; border-radius: 7px; padding: 3px 8px; }
.case-desk :deep(.alert__headline) { font-size: 19px; line-height: 1.45; color: var(--ink); gap: 10px; }
.case-desk :deep(.alert__flag) { font-size: 13px; }
.case-desk :deep(.alert__meta) { font-size: 14px; margin-top: 5px; }
.case-desk :deep(.alert__actions) { gap: 8px; margin-top: 14px; }
.case-desk :deep(.alert__btn), .case-desk :deep(.handling__btn) {
  padding: 5px 13px; min-height: 35px; border-radius: 10px; font-size: 14px; color: var(--ink);
}
.case-desk :deep(.alert__btn--primary), .case-desk :deep([data-testid="task-claim"]), .case-desk :deep([data-testid="task-ack"]) {
  background-color: var(--wash); color: var(--accent); border-color: var(--edge);
}
.case-desk :deep(.alert__btn--primary) {
  background: linear-gradient(125deg, #78e1ff, #65b3ff); color: #061c37; font-weight: 700;
  box-shadow: 0 4px 16px var(--wash); border-color: transparent;
}
.case-desk :deep(.handling__title) { color: var(--ink); font-size: 18px; }
.case-desk :deep(.handling__tasks) { max-height: none; overflow: visible; gap: 7px; }
.case-desk :deep(.handling__task) { padding: 10px 13px; border-radius: 12px; gap: 10px; }
.case-desk :deep(.handling__summary) { font-size: 15px; }
.case-desk :deep(.handling__meta) { font-size: 13px; }
.case-desk :deep(.handling__actions) { flex-wrap: wrap; }
.case-desk :deep(.alert__transfer), .case-desk :deep(.handling__transfer) { align-items: center; flex-wrap: wrap; gap: 8px; }
.case-desk :deep(.alert__meta) { overflow-wrap: anywhere; }
.case-desk :deep(.handling__task-foot) { min-width: 0; overflow-wrap: anywhere; }
.desk :deep(:is(.alert__btn, .handling__btn, .record)) { scroll-margin-block: 12px 100px; }
@media (min-width: 900px) {
  .desk { margin-right: 44px; }
  .workspace:not(.no-target) .queue { position: sticky; top: 8px; max-height: max(460px, calc(100dvh - 260px)); overflow: auto; }
}
@media (max-width: 899px) {
  .has-detail .queue { display: none; }
  .workspace { grid-template-columns: minmax(0,1fr); }
  .desk-head { margin: 0 0 12px; gap: 8px; }
  .desk-title { width: 100%; justify-content: space-between; }
  nav { width: 100%; justify-content: space-between; }
  nav a, nav button { min-height: 40px; padding: 0 10px; font-size: 13px; }
  .surface { padding: 12px; border-radius: 16px; }
  .queue { gap: 10px; }
  .queue-tabs button { padding: 0 10px; font-size: 14px; }
  .record { padding: 14px 22px 14px 12px; }
  .record-top { font-size: 15px; }
  .record-bottom { font-size: 12px; gap: 4px 8px; }
  .case-desk { gap: 10px; grid-template-columns: minmax(0,1fr); }
  .case-desk :deep(.alert) { padding: 12px; gap: 7px; }
  .case-desk :deep(.alert__headline) { font-size: 16px; }
  .case-desk :deep(.alert__btn), .case-desk :deep(.handling__btn), .context a, .back { min-height: 40px; padding: 5px 10px; }
  .case-desk :deep(.handling__task-foot) { flex-basis: 100%; justify-content: space-between; }
  .number { order: 3; font-size: 12px; flex-basis: 100%; }
  .context a { margin-left: auto; }
  .has-detail .desk-head nav a { display: none; }
  .has-detail .desk-head nav { width: auto; }
  .has-detail .desk-title { width: auto; }
  .has-detail .desk-head nav .refresh-copy { display: none; }
  .has-detail .desk-head nav button { min-width: 40px; }
  .case-desk :deep(.task-filters button) { padding: 6px 9px; min-height: 38px; }
  .tools input { font-size: 16px; }
  .tools input::placeholder { font-size: 13px; }
}
@media (max-width: 380px) {
  .case-desk :deep(.task-filters button) { padding: 5px 7px; font-size: 13px; }
  .record-top { font-size: 14px; }
  .queue-tabs button { padding: 0 7px; }
  .tools { flex-wrap: wrap; }
  .tools label { flex-basis: 100%; }
  nav { gap: 4px; }
  nav a, nav button { padding: 0 7px; }
  .case-desk :deep(.alert) { flex-direction: column; }
  .case-desk :deep(.alert__level) { padding: 0 6px; }
  .case-desk :deep(.alert__actions) { gap: 5px; }
}
@media (prefers-reduced-motion: reduce) { .desk *, .desk *::before { transition: none; } }
</style>

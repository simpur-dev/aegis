<script setup lang="ts">
import { ArrowRightOutlined, BellOutlined, CloseOutlined, DownOutlined, FileDoneOutlined, PlayCircleOutlined, UserOutlined } from '@ant-design/icons-vue'
import { computed, nextTick, ref, shallowRef, watch } from 'vue'

import {
  fetchOverviewInbox, OVERVIEW_SOURCE_LABELS,
  type OverviewInboxKind, type OverviewInboxPreview, type OverviewInboxSelection, type OverviewSection,
  type OverviewRisk, type OverviewSnapshot, type OverviewSource, type OverviewSourceCounts,
} from '@/api/overview'
import { HAZARD_LABELS, RISK_LABELS } from '@/api/types'
import { formatOperatingTime, operatingClock } from '@/utils/clock'

const props = defineProps<{
  alerts?: OverviewSnapshot['alerts']
  workflows?: OverviewSnapshot['workflows']
  assignments?: OverviewSnapshot['assignments']
  drillRisks?: OverviewRisk[]
  online: boolean
  requestFailed: boolean
  refreshKey: number
}>()
const emit = defineEmits<{ refresh: [] }>()
const selected = defineModel<OverviewInboxSelection | null>({ required: true })
const sources: OverviewSource[] = ['field', 'drill', 'unverified', 'replay']
const labels = { assignments: '我负责的任务', alerts: '红橙告警待确认', workflows: '待核签工单' }
const statusLabels: Record<string, string> = {
  raised: '待确认', delivered: '待确认', escalated: '已升级，待确认', waiting: '待核签',
}
const root = ref<HTMLElement>()
const preview = shallowRef<OverviewSection<OverviewInboxPreview> | null>(null)
const loading = ref(false)
const retry = ref(0)
const failed = ref(false)
type Card = {
  kind: OverviewInboxKind
  title: string
  counts: OverviewSourceCounts | null
  status: string
  asOf: string | null
}
const cards = computed<Card[]>(() => {
  const a = props.alerts
  const w = props.workflows
  const alertCounts = a?.data?.source_counts ?? (a?.data ? {
    field: 0, drill: a.data.urgent_drill_count,
    unverified: Math.max(0, a.data.urgent_count - a.data.urgent_drill_count), replay: 0,
  } : null)
  const workflowCounts = w?.data?.source_counts ?? (w?.data ? {
    field: 0, drill: 0, unverified: w.data.waiting_count, replay: 0,
  } : null)
  const seat = props.assignments
  const rows: Card[] = [
    { kind: 'alerts', title: labels.alerts, counts: alertCounts, status: a?.status ?? '', asOf: a?.as_of ?? null },
    { kind: 'workflows', title: labels.workflows, counts: workflowCounts, status: w?.status ?? '', asOf: w?.as_of ?? null },
  ]
  if (seat) rows.push({
    kind: 'assignments', title: labels.assignments, counts: seat.data?.source_counts ?? null, status: seat.status, asOf: seat.as_of,
  })
  return rows
})
const selectedCard = computed(() => cards.value.find(card => card.kind === selected.value?.kind))
const groupKey = computed(() => selected.value ? `${selected.value.kind}:${selected.value.source}` : '')
const selectedAsOf = computed(() => selectedCard.value?.asOf)
const previewUnavailable = computed(() => !props.online || failed.value || preview.value?.status === 'unavailable'
  || (props.requestFailed && selected.value?.kind === 'assignments'))
const groupName = computed(() => selected.value
  ? `${OVERVIEW_SOURCE_LABELS[selected.value.source]} · ${selected.value.kind === 'alerts' ? '待确认告警' : labels[selected.value.kind]}` : '')

watch(groupKey, () => {
  preview.value = null
  failed.value = false
}, { flush: 'sync' })

const personal = computed(() => selected.value?.kind === 'assignments' ? props.assignments : undefined)
watch([groupKey, selectedAsOf, personal, () => props.online, () => props.refreshKey, retry], async (_, __, onCleanup) => {
  const group = selected.value
  if (group?.kind === 'assignments') {
    loading.value = false
    const seat = props.assignments
    preview.value = seat?.data ? {
      ...seat,
      data: {
        total: seat.data.source_counts[group.source],
        items: seat.data.items.filter(row => row.source === group.source).map(row => ({
          id: row.warning_id, title: row.title, source: row.source, created_at: row.updated_at,
          status: row.amount + ' 项待办', region_code: null, level: null, workflow_id: null,
        })),
      },
    } : null
    failed.value = !seat?.data
    return
  }
  loading.value = !!group && props.online
  if (!group || !props.online) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  try {
    const result = await fetchOverviewInbox({ kind: group.kind, source: group.source }, request.signal)
    if (request.signal.aborted) return
    failed.value = result.status === 'unavailable'
    if (!failed.value || !preview.value?.data) preview.value = result
  } catch {
    if (!request.signal.aborted) failed.value = true
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}, { immediate: true })

function toggle(kind: OverviewInboxKind, source: OverviewSource) {
  if (groupKey.value === `${kind}:${source}`) selected.value = null
  else selected.value = { kind, source }
}

async function close() {
  const key = groupKey.value
  selected.value = null
  await nextTick()
  root.value?.querySelector<HTMLButtonElement>(`[data-inbox-key="${key}"]`)?.focus({ preventScroll: true })
}

function cardStatus(card: Card): string {
  if (card.status === 'unavailable' || props.requestFailed || !props.online) {
    return card.asOf && card.counts ? `更新暂停 · 上次 ${operatingClock(card.asOf)}` : '暂不可用'
  }
  return card.counts ? '' : '读取中'
}
</script>

<template>
  <div ref="root" class="inbox" :class="{ 'has-seat': !!assignments }" aria-label="值班待办" role="group" @keydown.esc="selected && close()">
    <section v-for="card in cards" :key="card.kind" class="inbox-card" :class="{ 'is-workflow': card.kind === 'workflows', 'is-mine': card.kind === 'assignments' }">
      <h2>
        <span class="inbox-card__icon" aria-hidden="true">
          <BellOutlined v-if="card.kind === 'alerts'" />
          <UserOutlined v-else-if="card.kind === 'assignments'" />
          <FileDoneOutlined v-else />
        </span>
        {{ card.title }}
      </h2>
      <div class="inbox-card__counts">
        <template v-for="source in sources" :key="source">
          <button v-if="source === 'field' || source === 'drill' || !!card.counts?.[source]"
            type="button" class="inbox-counter" :class="{
              'is-main': source === 'field',
              'is-drill': source === 'drill',
              'is-urgent': source === 'field' && card.kind === 'alerts' && !!card.counts?.field && !cardStatus(card),
            }"
            :style="{ '--alert-color': 'var(--aeg-risk-text-' + (alerts?.data?.field_level ?? 1) + ')' }"
            :aria-label="`${OVERVIEW_SOURCE_LABELS[source]} · ${card.title}，${card.counts ? card.counts[source] + ' 条' : cardStatus(card)}`"
            :data-inbox-key="`${card.kind}:${source}`" :data-testid="source === 'field' ? (card.kind === 'alerts' ? 'alert-banner' : card.kind === 'workflows' ? 'dashboard-todos' : 'inbox-assignments-field') : `inbox-${card.kind}-${source}`"
            :aria-expanded="groupKey === `${card.kind}:${source}`" aria-controls="overview-inbox-details"
            @click="toggle(card.kind, source)">
            <span>{{ OVERVIEW_SOURCE_LABELS[source] }}</span>
            <strong>{{ card.counts?.[source] ?? '—' }}</strong><span>条</span>
            <DownOutlined aria-hidden="true" />
          </button>
        </template>
      </div>
      <p v-if="cardStatus(card)" class="inbox-status" role="status">{{ cardStatus(card) }}</p>
    </section>

    <section v-if="selected" id="overview-inbox-details" class="inbox-detail" aria-labelledby="overview-inbox-title"
      :aria-busy="loading" @keydown.esc.stop="close">
      <header class="inbox-detail__header">
        <div>
          <h2 id="overview-inbox-title">{{ groupName }}<span v-if="preview?.data">共 {{ preview.data.total }} {{ selected.kind === 'assignments' ? '项' : '条' }}</span></h2>
          <small v-if="preview?.as_of" class="inbox-status">读取于 {{ operatingClock(preview.as_of) }}（北京时间）</small>
        </div>
        <button class="inbox-action" type="button" aria-label="收起待办明细" @click="close"><CloseOutlined aria-hidden="true" /></button>
      </header>
      <div v-if="previewUnavailable" class="inbox-message" role="status">
        <span>{{ preview?.data ? '更新暂停，显示上次读取的明细。' : '明细暂不可用。' }}</span>
        <button v-if="online" type="button" class="inbox-action" @click="selected.kind === 'assignments' ? emit('refresh') : retry++">重试</button>
      </div>
      <p v-else-if="loading && !preview?.data" class="inbox-message" role="status">正在读取明细…</p>
      <p v-else-if="!preview?.data?.items.length" class="inbox-message" role="status">
        {{ selected.kind === 'alerts' ? '该组暂无待确认告警。' : selected.kind === 'assignments' ? '当前席位没有该来源的待办任务。' : '该组暂无待核签工单。' }}
      </p>
      <ul v-if="preview?.data?.items.length" class="inbox-rows" :aria-label="groupName">
        <li v-for="item in preview.data.items" :key="item.id">
          <RouterLink class="inbox-row" :to="selected.kind !== 'workflows'
            ? { path: '/warnings', hash: '#handling', query: { warning: item.id } }
            : { path: '/workflow', query: { instance: item.id, workflow: item.workflow_id } }">
            <span class="inbox-row__record">
              <strong>{{ item.title }}</strong>
              <small v-if="item.region_code && !item.title.includes(item.region_code)">区划 {{ item.region_code }}</small>
            </span>
            <b v-if="item.level" class="inbox-row__level" :style="item.source === 'field' ? { color: `var(--aeg-risk-text-${item.level})` } : {}">{{ RISK_LABELS[item.level] }}</b>
            <span class="inbox-row__status">{{ statusLabels[item.status] ?? item.status }}</span>
            <time :datetime="item.created_at">{{ formatOperatingTime(item.created_at) }}</time>
            <ArrowRightOutlined class="inbox-row__arrow" aria-hidden="true" />
          </RouterLink>
        </li>
      </ul>
      <details v-if="selected.kind === 'alerts' && selected.source === 'drill' && drillRisks?.length" class="inbox-drill">
        <summary>演练研判 · {{ drillRisks.length }} 个区划</summary>
        <RouterLink v-for="risk in drillRisks" :key="risk.trace_id" class="inbox-row"
          :to="{ path: '/data-processing', query: { trace: risk.trace_id } }">
          <span class="inbox-row__record">{{ risk.region_name || risk.region_code }} · {{ HAZARD_LABELS[risk.hazard_type] }} · {{ RISK_LABELS[risk.risk_level] }}</span>
          查看依据 <ArrowRightOutlined aria-hidden="true" />
        </RouterLink>
      </details>
      <footer class="inbox-detail__footer">
        <small v-if="selected.kind === 'assignments'" class="inbox-status">按预警合并，最多显示最近 5 条，已回执任务不计入。</small>
        <small v-else-if="preview?.data && preview.data.total > preview.data.items.length" class="inbox-status">仅显示最近 {{ preview.data.items.length }} 条</small>
        <RouterLink v-if="selected.source === 'drill' && selected.kind === 'alerts'" class="inbox-action"
          to="/monitor#drill" data-testid="dashboard-drill"><PlayCircleOutlined aria-hidden="true" /> 处置演练</RouterLink>
        <RouterLink class="inbox-action" :to="selected.kind === 'assignments' ? { path: '/warnings', hash: '#handling', query: { source: selected.source } }
          : selected.kind === 'alerts' ? { path: '/warnings', hash: '#handling', query: { source: selected.source, queue: 'urgent' } }
          : '/workflow'">
          {{ selected.kind === 'alerts' ? '查看告警处置' : selected.kind === 'assignments' ? '打开处置台' : '前往流程编排' }} <ArrowRightOutlined aria-hidden="true" />
        </RouterLink>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.inbox { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.inbox-card, .inbox-detail {
  min-width: 0; border: 1px solid var(--overview-border); border-radius: var(--overview-radius);
  background-color: var(--overview-face); background-image: var(--overview-surface);
  box-shadow: var(--overview-shadow); padding: 13px 16px;
}
.inbox-card {
  --inbox-hue: var(--aeg-color-overview-accent);
  --inbox-light: color-mix(in srgb, var(--inbox-hue) 32%, transparent);
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 3px 10px;
  border-color: color-mix(in srgb, var(--inbox-hue) 47%, var(--overview-border));
  background-image:
    radial-gradient(ellipse 43% 130% at 2% 0%, var(--inbox-light), transparent),
    linear-gradient(114deg, var(--aeg-color-command-raised), var(--overview-face) 52%, var(--aeg-color-command-panel));
  box-shadow: inset 0 1px var(--overview-gleam), inset 0 0 20px var(--aeg-color-brand-soft), 0 2px 14px var(--aeg-color-command-glow);
}
.inbox-card.is-workflow { --inbox-hue: var(--aeg-color-brand); }
.inbox-card:has([aria-expanded=true]) { border-color: var(--overview-accent); box-shadow: var(--overview-shadow), 0 0 21px var(--inbox-light); }
.inbox-card h2, .inbox-detail h2 { display: flex; align-items: center; gap: 12px; margin: 0; font-size: 16px; font-weight: 650; }
.inbox-card__icon {
  display: inline-grid; place-items: center; width: 40px; height: 40px; border-radius: 11px;
  color: var(--aeg-color-text); font-size: 20px;
  background: linear-gradient(140deg, var(--inbox-light), var(--aeg-color-brand-soft) 70%, var(--overview-subtle));
  box-shadow: inset 0 0 0 1px var(--inbox-light), inset 0 1px var(--overview-gleam), 0 0 13px var(--inbox-light);
}
.inbox-card__icon .anticon { filter: drop-shadow(0 0 4px var(--inbox-hue)); }
.inbox-card__counts { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 12px; }
.inbox-card > .inbox-status { width: 100%; }
.inbox-counter, .inbox-action {
  display: inline-flex; align-items: center; gap: 6px; min-height: 44px; padding: 4px 11px;
  border: 1px solid transparent; border-radius: 8px; background: transparent; color: var(--overview-muted);
  font: inherit; font-size: 13px; text-align: start; cursor: pointer; text-decoration: none;
}
.inbox-counter { font-size: 14px; flex-wrap: wrap; line-height: 1.2; }
.inbox-counter.is-drill {
  background: linear-gradient(120deg, var(--overview-subtle), var(--aeg-color-brand-soft));
  border-color: var(--overview-border);
}
.inbox-counter > .anticon { font-size: 11px; margin-left: 4px; }
.inbox-counter[aria-expanded='true'] > .anticon { transform: rotate(180deg); }
.inbox-counter strong { font-size: 19px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.inbox-counter.is-main { color: var(--aeg-color-text); font-weight: 550; }
.inbox-counter.is-main strong { font-size: 30px; line-height: 1.1; text-shadow: 0 0 14px var(--inbox-light); }
.inbox-counter.is-urgent strong { color: var(--alert-color); text-shadow: 0 0 14px color-mix(in srgb, var(--alert-color) 42%, transparent); }
.inbox-action { color: var(--overview-accent); }
.inbox-counter:is(:hover, [aria-expanded='true']), .inbox-action:hover {
  background: linear-gradient(120deg, var(--overview-hover), var(--overview-wash));
  box-shadow: inset 0 1px var(--overview-gleam), 0 0 12px var(--aeg-color-command-glow);
  border-color: var(--overview-border); color: var(--aeg-color-text);
}
.inbox-counter[aria-expanded='true'] { border-color: var(--overview-accent); }
:is(.inbox-counter, .inbox-action, .inbox-row, summary):focus-visible { outline: 2px solid var(--overview-accent); outline-offset: 1px; }
.inbox-status { margin: 0; color: var(--overview-muted); font-size: 12px; }
.inbox-detail { grid-column: 1 / -1; padding: 12px 16px 8px; }
.inbox-detail h2 span { font-size: 13px; color: var(--overview-accent); }
.inbox-drill { border-top: 1px solid var(--overview-border); color: var(--overview-muted); font-size: 13px; }
.inbox-drill summary { padding: 12px 0; cursor: pointer; }
.inbox-detail__header, .inbox-detail__footer, .inbox-message { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.inbox-detail__footer { justify-content: flex-end; margin-top: 6px; }
.inbox-detail__footer > small { margin-right: auto; }
.inbox-message { margin: 8px 0; font-size: 13px; color: var(--aeg-color-text-secondary); }
.inbox-rows { list-style: none; padding: 0; margin: 6px 0 0; }
.inbox-rows li { border-top: 1px solid var(--overview-border); }
.inbox-row { display: flex; align-items: center; gap: 12px; padding: 9px 4px; text-decoration: none; color: var(--aeg-color-text); }
.inbox-row:hover { background: var(--overview-hover); }
.inbox-row__record { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.inbox-row__record strong, .inbox-row__record small { display: block; }
.inbox-row__record small { margin-top: 3px; font-size: 12px; color: var(--aeg-color-text-secondary); }
.inbox-rows .inbox-row { min-height: 50px; gap: 14px; font-size: 14px; }
.inbox-row__level, .inbox-row__status, .inbox-row time {
  white-space: nowrap; font-size: 13px; color: var(--overview-muted); font-variant-numeric: tabular-nums;
}
.inbox-row__level { min-width: 48px; }
.inbox-row__status { min-width: 96px; }
.inbox-row time { min-width: 160px; }
.inbox-row__arrow { color: var(--overview-accent); }
@media (prefers-reduced-motion: no-preference) {
  .inbox-counter, .inbox-counter > .anticon { transition: background-color var(--aeg-motion-fast), transform var(--aeg-motion-fast); }
  .inbox-detail { animation: inbox-show var(--aeg-motion-fast) ease-out; }
  @keyframes inbox-show { from { opacity: .55; transform: translateY(-4px); } }
}
@media (max-width: 1080px) {
  .inbox-card { align-content: start; }
  .inbox-card h2 { width: 100%; font-size: 15px; gap: 8px; }
  .inbox-card__icon { width: auto; height: auto; background: none; box-shadow: none; color: var(--overview-accent); font-size: 17px; }
  .inbox-card__counts { width: 100%; gap: 0 5px; }
  .inbox-counter { padding: 2px 6px; }
  .inbox-counter.is-main { margin-right: auto; }
}
@media (max-width: 720px) {
  .inbox { gap: 8px; }
  .inbox-card, .inbox-detail { padding: 11px 10px 7px; }
  .inbox-card h2 { font-size: 13px; gap: 6px; }
  .inbox-card__icon { font-size: 14px; }
  .inbox-counter { gap: 4px; font-size: 13px; }
  .inbox-counter.is-main strong { font-size: 24px; }
  .inbox-rows .inbox-row {
    display: grid; grid-template-columns: auto auto 1fr auto; align-items: center; gap: 5px 9px; padding: 10px 2px;
  }
  .inbox-row__record { grid-column: 1 / 4; }
  .inbox-row__level, .inbox-row__status, .inbox-row time { font-size: 12px; min-width: 0; }
  .inbox-row__arrow { grid-area: 1 / 4 / 3 / 5; }
  .inbox-row time { grid-column-end: 4; justify-self: end; }
  .inbox-detail h2 { gap: 6px; font-size: 15px; }
  .inbox-detail__footer { gap: 1px; justify-content: space-between; }
  .inbox-detail__footer .inbox-action { padding: 3px; }
}
@media (max-width: 370px) {
  .inbox-rows .inbox-row { grid-template-columns: auto 1fr auto; }
  .inbox-row__record { grid-column: 1 / 3; }
  .inbox-row__arrow { grid-area: 1 / 3 / 4 / 4; }
  .inbox-row time { grid-column: 1 / 3; justify-self: start; }
}
@media (max-width: 559px) {
  .inbox-card__counts { display: grid; grid-template-columns: minmax(0, 1fr); }
  .inbox-counter { width: 100%; padding-inline: 4px; }
  .inbox-counter > .anticon { font-size: 10px; margin-left: auto; }
  .inbox-counter.is-drill:not([aria-expanded=true]) { background: transparent; border-color: var(--overview-border) transparent transparent; border-radius: 0; }
  .inbox-counter strong { font-size: 17px; }
  .inbox-card { padding-block: 10px 2px; }
}

.inbox-card.is-mine { --inbox-hue: var(--aeg-color-status-success); }
@media (min-width: 900px) {
  .has-seat { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .has-seat .inbox-card { padding: 11px 14px; gap: 6px; }
  .has-seat .inbox-card h2 { gap: 9px; }
  .has-seat .inbox-counter { padding-inline: 7px; gap: 4px; }
  .has-seat .inbox-card__counts { gap: 4px; }
}
@media (min-width: 900px) and (max-width: 1240px) {
  .has-seat .inbox-card h2 { width: 100%; font-size: 15px; }
  .has-seat .inbox-card__icon { width: 24px; height: 24px; font-size: 15px; }
  .has-seat .inbox-card__counts { width: 100%; justify-content: space-between; }
}
@media (max-width: 899px) {
  .inbox-card.is-mine { grid-column: 1 / -1; align-items: center; gap: 4px; padding-block: 2px; }
  .is-mine h2 { width: auto; }
  .is-mine .inbox-card__counts { display: flex; width: auto; gap: 4px; }
  .is-mine .inbox-counter { width: auto; font-size: 13px; }
  .is-mine .inbox-counter strong { font-size: 16px; }
  .is-mine .inbox-counter.is-drill { border: 0; }
}
@media (max-width: 370px) {
  .is-mine .inbox-counter { padding-inline: 2px; gap: 2px; }
  .is-mine .inbox-card__icon { display: none; }
}
@media (max-width: 370px) and (max-height: 700px) {
  .inbox-card:not(.is-mine) { gap: 0; padding: 4px 8px 0; }
  .inbox-card h2 { line-height: 18px; }
  .inbox-card.is-mine { padding-block: 0; }
  .inbox { gap: 5px 8px; }
}
</style>

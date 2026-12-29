<script setup lang="ts">
/**
 * 异步研判任务面板（阶段 19 / P2）。
 *
 * 只做两件事：按固定间隔**去后端取真实状态**、把状态如实显示出来。
 * 没有任何"按时间推算进度"的动画——某条腿显示"正在执行"，是因为后端刚刚上报了
 * 它开始执行；显示"等待执行"，是因为它还没被调度到。
 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import RunEvidence from './RunEvidence.vue'

import {
  getHazardRun,
  getHazardRunReport,
  RUN_STATUS_LABELS,
  type HazardRunStatus,
} from '@/api/hazardsRuns'

const props = defineProps<{ runIds: string[]; pollMs?: number }>()
const emit = defineEmits<{
  (event: 'finished', payload: { runId: string; report: Record<string, unknown> }): void
  (event: 'failed', payload: { runId: string; error: string }): void
}>()

const runs = ref<Record<string, HazardRunStatus>>({})
const errors = ref<Record<string, string>>({})
const reported = new Set<string>()
let timer: ReturnType<typeof setTimeout> | null = null
let generation = 0

const TERMINAL = new Set(['completed', 'partial', 'failed'])

/** 智能体标准名 → 中文名（界面上不出现英文标识）。 */
const AGENT_CN: Record<string, string> = {
  data_agent: '数据智能体',
  research_agent: '研究智能体',
  risk_agent: '风险智能体',
  simulation_agent: '推演智能体',
  warning_agent: '预警智能体',
  feedback_agent: '反馈智能体',
}

/** 灾种标准键 → 中文名。 */
const HAZARD_CN: Record<string, string> = {
  landslide: '滑坡',
  rockfall: '崩塌危岩',
  debris_flow: '泥石流',
  avalanche: '冰岩雪崩',
  lake_outburst: '冰湖溃决',
}

/** 各腿交付物自报状态 → 中文说明。 */
const DELIVERABLE_CN: Record<string, string> = {
  success: '已完成',
  partial: '部分完成',
  uncertain: '完成但带不确定性',
  draft: '草稿',
  no_issues: '复核未发现问题',
  issues_found: '复核发现问题',
  needs_review: '需人工复核',
  insufficient_evidence: '证据不足',
  failed: '失败',
}

/** 重试动作 → 中文。 */
const RETRY_CN: Record<string, string> = {
  retry_current_agent: '重试中',
  skip_optional_agent: '已跳过（可选环节）',
  stop_with_error: '停止并转人工',
  stop_with_insufficient_data: '数据不足，停止',
  require_human_review: '转人工复核',
}

function label(status: string): string {
  return RUN_STATUS_LABELS[status] ?? status
}

function agentName(agent: string): string {
  return AGENT_CN[agent] ?? agent
}

function hazardName(hazard: string): string {
  return HAZARD_CN[hazard] ?? hazard
}

function noteOf(agent: { error?: string; retry_action?: string; deliverable_status?: string }): string {
  if (agent.error) return agent.error
  if (agent.retry_action) return RETRY_CN[agent.retry_action] ?? agent.retry_action
  if (agent.deliverable_status) return DELIVERABLE_CN[agent.deliverable_status] ?? agent.deliverable_status
  return '—'
}

async function refreshOne(runId: string, request: number): Promise<void> {
  try {
    const status = await getHazardRun(runId)
    if (request !== generation) return
    if (status.run_id !== runId) throw new Error('任务编号不匹配，已停止读取。')
    runs.value[runId] = status
    errors.value[runId] = ''
    if (!TERMINAL.has(status.status)) return
    if (status.status === 'failed' && !status.report_available) {
      reported.add(runId)
      emit('failed', { runId, error: status.error || '任务失败' })
      return
    }
    const report = await getHazardRunReport(runId)
    if (request !== generation) return
    reported.add(runId)
    emit('finished', { runId, report })
  } catch (error) {
    if (request !== generation) return
    if ([401, 403, 404].includes((error as { status?: number })?.status || 0)) {
      delete runs.value[runId]
      errors.value[runId] = '任务不存在或不在当前可访问范围。'
    } else errors.value[runId] = error instanceof Error ? error.message : String(error)
  }
}

async function poll(request: number): Promise<void> {
  const pending = () => props.runIds.filter((id) => !reported.has(id) && !errors.value[id])
  await Promise.all(pending().map((id) => refreshOne(id, request)))
  if (request === generation && pending().length) {
    timer = setTimeout(() => void poll(request), props.pollMs ?? 2000)
  }
}

function retry(id: string): void {
  stopPolling()
  errors.value[id] = ''
  void poll(generation)
}

function startPolling(): void {
  stopPolling()
  reported.clear()
  errors.value = {}
  runs.value = {}
  void poll(generation)
}

function stopPolling(): void {
  generation++
  if (timer !== null) clearTimeout(timer)
  timer = null
}

watch(
  () => props.runIds.join(','),
  () => startPolling(),
)

onMounted(startPolling)
onBeforeUnmount(stopPolling)
</script>

<template>
  <section class="async-runs" data-testid="async-runs">
    <p class="async-runs__note">以下状态来自后端在真实执行时上报的事件；页面刷新后任务仍在，可以继续查看。</p>
    <article v-for="runId in runIds" :key="runId" class="async-runs__card" :data-testid="`async-run-${runId}`">
      <header class="async-runs__head">
        <strong v-if="runs[runId]?.region">{{ runs[runId]?.region }}</strong>
        <span v-if="runs[runId]?.origin === 'acceptance'" class="async-runs__hazard">验收归档 · 仅供研究</span>
        <span v-if="runs[runId]?.hazard_type" class="async-runs__hazard">{{ hazardName(runs[runId]?.hazard_type ?? '') }}</span>
        <span v-if="runs[runId]" class="async-runs__status" :data-status="runs[runId]?.status ?? 'pending'">
          {{ runs[runId]?.study_kind === 'live' && runs[runId]?.task_status === 'insufficient_data' ? '已跳过' : label(runs[runId]?.status ?? 'pending') }}
        </span>
      </header>

      <code v-if="runs[runId]" class="async-runs__id" data-testid="current-run-id">{{ runId }}</code>
      <p v-if="runs[runId]?.user_request" class="async-runs__request">{{ runs[runId]?.user_request }}</p>
      <p v-if="errors[runId]" class="async-runs__error">{{ errors[runId] }} <button type="button" @click="retry(runId)">重试</button></p>
      <p v-if="runs[runId]?.error" class="async-runs__error">{{ runs[runId]?.error }}</p>

      <table v-if="runs[runId]?.agents?.length" class="async-runs__table">
        <thead>
          <tr><th>智能体</th><th>状态</th><th>次数</th><th>说明</th></tr>
        </thead>
        <tbody>
          <tr v-for="agent in runs[runId]?.agents ?? []" :key="agent.agent">
            <td>{{ agentName(agent.agent) }}</td>
            <td :data-agent-status="agent.status">{{ label(agent.status) }}</td>
            <td>{{ agent.attempts ?? 0 }}</td>
            <td>{{ noteOf(agent) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else-if="!errors[runId] && !TERMINAL.has(runs[runId]?.status ?? '')" class="async-runs__hint">正在等待后端上报第一条进度事件…</p>
      <RunEvidence v-if="TERMINAL.has(runs[runId]?.status ?? '')" :run-id="runId" />
    </article>
  </section>
</template>

<style scoped>
.async-runs__id { display: inline-block; padding-block: 5px; font-size: 13px; overflow-wrap: anywhere; user-select: all; }
.async-runs {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.async-runs__note {
  font-size: 12px;
  opacity: 0.75;
  margin: 0;
}

.async-runs__card {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--aeg-color-card);
}

.async-runs__request { margin: 8px 0; overflow-wrap: anywhere; }
.async-runs__card { overflow-x: auto; }
.async-runs__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}

.async-runs__id {
  font-family: monospace;
  opacity: 0.85;
}

.async-runs__status {
  padding: 1px 10px;
  border-radius: 10px;
  background: var(--aeg-color-sunken);
  font-size: 12px;
}

.async-runs__status[data-status='failed'] {
  background: color-mix(in srgb, var(--aeg-color-status-danger) 25%, transparent);
}

.async-runs__status[data-status='completed'] {
  background: color-mix(in srgb, var(--aeg-color-status-success) 22%, transparent);
}

.async-runs__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  margin-top: 8px;
}

.async-runs__table th,
.async-runs__table td {
  border: 1px solid var(--aeg-color-border-surface);
  padding: 5px 8px;
  text-align: left;
}

.async-runs__error {
  color: var(--aeg-color-status-danger);
  font-size: 12px;
  margin: 6px 0 0;
}

.async-runs__hint {
  font-size: 12px;
  opacity: 0.7;
  margin: 6px 0 0;
}
</style>

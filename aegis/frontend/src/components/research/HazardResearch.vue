<script setup lang="ts">
/**
 * 智能体研究视图（嵌入「流程编排」页，作为第二种模式）。
 *
 * 只做两件事：把研究请求交给闭环接口、把报告原样摊开。状态与错误**只读后端报告**——
 * 闭环是同步的（`POST /api/v1/hazards/workflow`），因此这里不伪造逐 Agent 实时进度，
 * 也不编造运行历史（后端无历史接口）；一次运行 = 启动 → 等待 → 一次性展示各 Agent 结果。
 */
import { message } from 'ant-design-vue'
import { PlayCircleOutlined } from '@ant-design/icons-vue'
import { computed, nextTick, ref } from 'vue'

import {
  emptyHazardDraft,
  HAZARD_LIMITS,
  preflightHazardWorkflow,
  runHazardWorkflow,
  toHazardWorkflowBody,
  describeHazardError,
  type AgentCallLogEntry,
  type ErrorHistoryEntry,
  type HazardWorkflowReport,
} from '@/api/hazards'
import { HAZARD_LABELS, type HazardType } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'

import AgentResultPanel from './AgentResultPanel.vue'
import ResearchTopology from './ResearchTopology.vue'
import {
  AGENT_RESULT_KEY,
  RESEARCH_AGENTS,
  TASK_TYPE_META,
  agentName,
  taskStatusLabel,
  taskTypeMeta,
  type AgentMeta,
} from './agents'

const HAZARD_OPTIONS = (['landslide', 'rockfall', 'debris_flow', 'avalanche', 'lake_outburst'] as HazardType[]).map(
  (value) => ({ value, label: HAZARD_LABELS[value] }),
)
const TASK_OPTIONS = TASK_TYPE_META.map((meta) => ({ value: meta.value, label: meta.label }))

const draft = ref(emptyHazardDraft())
const report = ref<HazardWorkflowReport | null>(null)
const running = ref(false)
const failure = ref<string | null>(null)
const resultsRef = ref<HTMLElement | null>(null)

interface AgentRunView {
  agent: AgentMeta
  status?: string
  present?: boolean
  retries?: number
  calls: AgentCallLogEntry[]
  errors: ErrorHistoryEntry[]
  result?: Record<string, unknown>
}

/** 执行计划 / 错误历史：优先取 final_report 内（真实后端），回落到顶层（mock 替身出口）。 */
const executionPlan = computed<string[]>(() => {
  const current = report.value
  if (current === null) return []
  return current.final_report.execution_summary?.execution_plan ?? current.execution_plan ?? []
})
const allErrors = computed<ErrorHistoryEntry[]>(() => {
  const current = report.value
  if (current === null) return []
  return current.final_report.error_history ?? current.error_history ?? []
})

/** Mock 替身报告：后端 AEGIS_AGENT_RUNTIME=mock 时只回状态、不回交付物。 */
const isMockReport = computed<boolean>(() => report.value?.final_report.mock_only === true)
const mockSummary = computed<string>(() => report.value?.final_report.summary ?? '')

const agentRuns = computed<AgentRunView[]>(() => {
  if (report.value === null) return []
  const current = report.value
  const summary = current.final_report.execution_summary
  const callLog = summary?.agent_call_log ?? []
  const retryCounts: Record<string, number> = summary?.retry_counts ?? {}
  return RESEARCH_AGENTS.map((agent) => {
    const key = AGENT_RESULT_KEY[agent.id]
    return {
      agent,
      status: current.agent_status[agent.id],
      present: current.final_report.results_present?.[agent.id],
      retries: retryCounts[agent.id],
      calls: callLog.filter((call) => call.agent === agent.id),
      errors: allErrors.value.filter((error) => error.agent === agent.id),
      result: current[key] as Record<string, unknown> | undefined,
    }
  })
})

const summary = computed(() => report.value?.final_report.execution_summary)
const totalRetries = computed(() => summary.value?.total_retries ?? 0)

/**
 * 按 `agent_status` 真实值统计，而不是 `execution_summary.completed_agents`：
 * 后者在部分后端版本里是空的，照它显示会出现「已完成 0/5」「各 Agent 却都显示已提供」的矛盾。
 * `agent_status` 是每个 Agent 状态的真源（含 `provided` / `skipped` / `failed` 等原语）。
 */
const PRODUCED_STATUSES = new Set(['success', 'uncertain', 'draft', 'no_issues', 'issues_found', 'needs_review', 'insufficient_evidence', 'partial', 'provided'])
const SKIPPED_STATUSES = new Set(['skipped', 'not_run'])

const statusCounts = computed<{ produced: number; skipped: number; failed: number }>(() => {
  const counts = { produced: 0, skipped: 0, failed: 0 }
  const current = report.value
  if (current === null) return counts
  for (const agent of RESEARCH_AGENTS) {
    const status = current.agent_status[agent.id] ?? 'not_run'
    if (status === 'failed') counts.failed += 1
    else if (SKIPPED_STATUSES.has(status)) counts.skipped += 1
    else if (PRODUCED_STATUSES.has(status)) counts.produced += 1
  }
  return counts
})

const taskStatusText = computed(() =>
  report.value === null ? '未运行' : taskStatusLabel(report.value.task_status),
)
const taskTone = computed<'ok' | 'warn' | 'bad' | 'idle'>(() => {
  if (report.value === null) return 'idle'
  const status = report.value.task_status
  if (status === 'completed') return 'ok'
  if (status === 'partially_completed' || status === 'needs_human_review') return 'warn'
  return 'bad'
})

/** 任务类型中文名 + 计划跑哪些 Agent，画在表单旁，让选档有据可依。 */
const taskHint = computed<string>(() => {
  const meta = taskTypeMeta(draft.value.task_type)
  if (meta === null) return ''
  const names = meta.agents.map((id) => RESEARCH_AGENTS.find((agent) => agent.id === id)?.name ?? id)
  return `将串行调度：${names.join(' → ')}`
})

const mockRows = computed<{ label: string; text: string }[]>(() => {
  const disclosure = report.value?.final_report.mock_disclosure
  if (disclosure === undefined) return []
  const rows: { label: string; text: string }[] = []
  if (disclosure.data_is_mock !== undefined && disclosure.data_is_mock !== null) {
    rows.push({ label: '数据', text: `模拟：${disclosure.data_is_mock}${disclosure.data_source ? `（来源 ${disclosure.data_source}）` : ''}` })
  }
  if (disclosure.risk_is_mock !== undefined && disclosure.risk_is_mock !== null) {
    rows.push({ label: '研判', text: `模拟：${disclosure.risk_is_mock}${disclosure.risk_rule_version ? `（规则 ${disclosure.risk_rule_version}）` : ''}` })
  }
  if (disclosure.simulation_is_real_prediction !== undefined && disclosure.simulation_is_real_prediction !== null) {
    rows.push({ label: '仿真', text: disclosure.simulation_is_real_prediction ? '真实预测' : '非真实预测（演示）' })
  }
  if (disclosure.warning_mock_only !== undefined && disclosure.warning_mock_only !== null) {
    rows.push({ label: '预警', text: disclosure.warning_mock_only ? '仅模拟草稿' : '非仅模拟' })
  }
  return rows
})

/** 完整报告原文：不做任何裁剪，让人能直接核对后端到底返回了什么。 */
const rawReportText = computed<string>(() => {
  if (report.value === null) return ''
  try {
    return JSON.stringify(report.value, null, 2)
  } catch {
    return '（报告无法序列化为 JSON）'
  }
})

async function run(): Promise<void> {
  if (running.value) return
  const body = toHazardWorkflowBody(draft.value)
  const blocked = preflightHazardWorkflow(body)
  if (blocked !== '') {
    failure.value = blocked
    message.error(blocked)
    return
  }
  running.value = true
  failure.value = null
  try {
    report.value = await runHazardWorkflow(body)
    // 闭环同步执行完成后，把结果区带到视野里——结果在表单下方，不滚过去会以为没跑出来。
    await nextTick()
    resultsRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    failure.value = describeHazardError(error)
    message.error(failure.value)
  } finally {
    running.value = false
  }
}
</script>

<template>
  <div class="research" data-testid="hazard-research">
    <div class="research__scroll">
      <header class="research__head">
        <h2 class="research__title">智能体研究</h2>
        <p class="research__caption">
          五个研究智能体由 Manager 固定串行调度（取数 → 研判 → 仿真 → 预警 → 审计），一次闭环同步返回报告。
        </p>
      </header>

      <section class="research__card">
        <h3 class="research__card-title">编排关系</h3>
        <p class="research__hint">连线表示数据传递，字段为后端真实交接键；软依赖标「可选」。</p>
        <ResearchTopology />
      </section>

      <section class="research__card">
        <h3 class="research__card-title">发起研究</h3>
        <div class="research__form">
          <label class="research__field">
            <span class="research__label">灾种 <em>必填</em></span>
            <a-select v-model:value="draft.hazard_type" :options="HAZARD_OPTIONS" :disabled="running" aria-label="灾种" />
          </label>
          <label class="research__field">
            <span class="research__label">任务类型</span>
            <a-select v-model:value="draft.task_type" :options="TASK_OPTIONS" :disabled="running" aria-label="任务类型" />
            <span v-if="taskHint !== ''" class="research__hint">{{ taskHint }}</span>
          </label>
          <label class="research__field">
            <span class="research__label">区域</span>
            <a-input v-model:value="draft.region" :disabled="running" :maxlength="HAZARD_LIMITS.region.max" placeholder="如 西藏波密" aria-label="区域" />
          </label>
          <label class="research__field research__field--wide">
            <span class="research__label">研究请求</span>
            <a-textarea v-model:value="draft.user_request" :disabled="running" :maxlength="HAZARD_LIMITS.user_request.max" :rows="2" placeholder="自由描述本次研究要回答的问题" aria-label="研究请求" />
          </label>
          <label class="research__field research__field--wide">
            <a-checkbox v-model:checked="draft.require_simulation" :disabled="running">强制包含模拟推演</a-checkbox>
          </label>

          <details class="research__advanced">
            <summary class="research__advanced-label">可选参数</summary>
            <div class="research__form research__form--nested">
              <label class="research__field">
                <span class="research__label">事件编号</span>
                <a-input v-model:value="draft.event_id" :disabled="running" placeholder="留空由后端生成" aria-label="事件编号" />
              </label>
              <label class="research__field">
                <span class="research__label">研判时间</span>
                <a-input v-model:value="draft.analysis_time" :disabled="running" :maxlength="HAZARD_LIMITS.analysis_time.max" placeholder="如 2026-11-30 10:00" aria-label="研判时间" />
              </label>
            </div>
          </details>
        </div>

        <div class="research__submit">
          <p class="research__hint">闭环同步执行，五条腿串行，最长约 5 分钟；请勿在等待中关闭页面。</p>
          <a-button type="primary" :loading="running" :disabled="running" data-testid="research-run" @click="run">
            <template #icon><PlayCircleOutlined aria-hidden="true" /></template>
            {{ running ? '闭环执行中…' : '发起研究' }}
          </a-button>
        </div>
        <p v-if="failure !== null" class="research__error" role="alert" data-testid="research-error">{{ failure }}</p>
      </section>

      <div v-if="running" class="research__empty research__running" data-testid="research-loading" role="status">
        <a-spin size="small" />
        <span>闭环执行中：五个智能体串行调度，最长约 5 分钟，请勿关闭页面…</span>
      </div>

      <div v-else-if="report === null" class="research__empty" data-testid="research-empty" role="status">
        尚未运行。选择灾种与任务类型后点「发起研究」。
      </div>

      <div v-else ref="resultsRef" class="research__results-root">
        <section class="research__card">
          <h3 class="research__card-title">
            研究结果
            <span class="research__task-state" :class="`is-${taskTone}`">{{ taskStatusText }}</span>
          </h3>
          <dl class="research__identity">
            <div><dt>任务</dt><dd><code>{{ report.event_id || '（后端未返回）' }}</code></dd></div>
            <div><dt>灾种</dt><dd>{{ HAZARD_LABELS[report.hazard_type as HazardType] ?? report.hazard_type }}</dd></div>
            <div v-if="report.region"><dt>区域</dt><dd>{{ report.region }}</dd></div>
            <div><dt>{{ isMockReport ? '已提供 Agent' : '已产出 Agent' }}</dt><dd>{{ statusCounts.produced }}</dd></div>
            <div v-if="statusCounts.skipped > 0"><dt>跳过</dt><dd>{{ statusCounts.skipped }}</dd></div>
            <div v-if="statusCounts.failed > 0"><dt>失败</dt><dd>{{ statusCounts.failed }}</dd></div>
            <div><dt>总重试</dt><dd>{{ totalRetries }} 次</dd></div>
            <div v-if="executionPlan.length > 0"><dt>执行计划</dt><dd>{{ executionPlan.map(agentName).join(' → ') }}</dd></div>
            <div v-if="report.final_report.finished_at"><dt>完成时间</dt><dd>{{ formatOperatingTime(report.final_report.finished_at) }}</dd></div>
            <div v-if="report.human_review_required"><dt>复核</dt><dd>需人工复核</dd></div>
          </dl>
          <p v-if="report.error_message" class="research__error">{{ report.error_message }}</p>
          <p v-if="report.final_report.summary_text" class="research__summary">{{ report.final_report.summary_text }}</p>
          <p v-if="report.final_report.llm_summary" class="research__summary">{{ report.final_report.llm_summary }}</p>
        </section>

        <!-- Mock 替身报告：后端只回状态与一句 mock 说明、不回任何交付物。必须显著说破，
             否则"状态全 provided 却没有内容"会被读成前端故障。 -->
        <a-alert
          v-if="isMockReport"
          class="research__alert"
          type="info"
          show-icon
          data-testid="research-mock-banner"
          message="本次为 Mock 替身报告（后端未运行真实智能体）"
        >
          <template #description>
            <p class="research__hint">
              后端当前以 Mock 替身模式运行（<code>AEGIS_AGENT_RUNTIME=mock</code>），只返回各环节状态，不调用真实的五个智能体，
              因此五份交付物为空、下方「查看交付物」没有内容。{{ mockSummary ? `后端说明：${mockSummary}。` : '' }}
            </p>
            <p class="research__hint">
              要得到真实结果，请把后端 <code>.env</code> 的 <code>AEGIS_AGENT_RUNTIME</code> 改为 <code>real</code>（需 LLM / 网络可用）后重启后端。
            </p>
          </template>
        </a-alert>

        <a-alert
          v-if="!isMockReport && (mockRows.length > 0 || report.final_report.mock_disclosure?.note)"
          class="research__alert"
          type="warning"
          show-icon
          message="Mock 标识（透传自各 Agent 交付物原值）"
        >
          <template #description>
            <ul class="research__mock">
              <li v-for="row in mockRows" :key="row.label">{{ row.label }}：{{ row.text }}</li>
            </ul>
            <p v-if="report.final_report.mock_disclosure?.note" class="research__hint">{{ report.final_report.mock_disclosure.note }}</p>
          </template>
        </a-alert>

        <section class="research__card">
          <h3 class="research__card-title">各智能体执行结果</h3>
          <div class="research__results">
            <AgentResultPanel
              v-for="item in agentRuns"
              :key="item.agent.id"
              :agent="item.agent"
              :status="item.status"
              :present="item.present"
              :retries="item.retries"
              :calls="item.calls"
              :errors="item.errors"
              :result="item.result"
              :mock="isMockReport"
            />
          </div>
        </section>

        <section v-if="summary" class="research__card">
          <h3 class="research__card-title">执行摘要与反馈复核</h3>
          <dl class="research__identity">
            <div><dt>执行计划</dt><dd>{{ summary.execution_plan?.join(' → ') || '—' }}</dd></div>
            <div><dt>已完成</dt><dd>{{ summary.completed_agents?.join('、') || '—' }}</dd></div>
            <div v-if="summary.failed_agents?.length"><dt>失败</dt><dd>{{ summary.failed_agents.join('、') }}</dd></div>
            <div v-if="summary.skipped_agents?.length"><dt>跳过</dt><dd>{{ summary.skipped_agents.join('、') }}</dd></div>
            <div><dt>反馈闭环轮数</dt><dd>{{ summary.feedback_loop_count }}</dd></div>
          </dl>
          <template v-if="report.final_report.feedback_review">
            <p class="research__hint">{{ report.final_report.feedback_review.note }}</p>
            <p v-if="report.final_report.feedback_review.rerun_plan?.length" class="research__hint">
              返工计划：{{ report.final_report.feedback_review.rerun_plan.join(' → ') }}
            </p>
          </template>
          <ul v-if="report.final_report.capability_limits?.length" class="research__limits">
            <li v-for="(limit, index) in report.final_report.capability_limits" :key="index">{{ limit }}</li>
          </ul>
        </section>

        <!-- 完整报告：后端返回的整个报告对象原样摊开。上面各块是"挑选过的视图"，
             这里给的是"后端到底回了什么"——字段口径不一致或某份交付物为空时，以此为准。 -->
        <section class="research__card" data-testid="research-raw-report">
          <details class="research__raw">
            <summary class="research__card-title research__raw-label">完整报告（原始 JSON）</summary>
            <p class="research__hint">
              下面是后端 <code>POST /api/v1/hazards/workflow</code> 的原始返回值，未做任何裁剪。
            </p>
            <pre class="research__raw-pre">{{ rawReportText }}</pre>
          </details>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.research {
  position: absolute;
  inset: 0;
  background: var(--aeg-color-editor-canvas);
}
.research__scroll {
  height: 100%;
  overflow-y: auto;
  padding: var(--aeg-space-s5) clamp(var(--aeg-space-s4), 4vw, var(--aeg-space-s6)) calc(var(--aeg-space-s5) + 40px);
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s4);
}
.research__head {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
}
.research__title {
  margin: 0;
  font-family: var(--aeg-font-display);
  font-size: var(--aeg-font-xl);
  font-weight: var(--aeg-weight-bold);
  color: var(--aeg-color-text);
}
.research__caption {
  margin: 0;
  max-width: 72ch;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-base);
  line-height: 1.7;
}
.research__card {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s3);
  padding: var(--aeg-space-s4);
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-overview-tile);
}
.research__card-title {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
  margin: 0;
  font-size: var(--aeg-font-base);
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.research__task-state {
  padding: 1px 8px;
  border-radius: var(--aeg-radius-pill);
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
}
.research__task-state.is-ok {
  background: var(--aeg-tag-green-bg);
  color: var(--aeg-tag-green-text);
}
.research__task-state.is-warn {
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
}
.research__task-state.is-bad {
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
}
.research__task-state.is-idle {
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-muted);
}
.research__hint {
  margin: 0;
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
  line-height: 1.6;
}
.research__form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--aeg-space-s3);
}
.research__form--nested {
  margin-top: var(--aeg-space-s2);
}
.research__field {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s1);
  min-width: 0;
}
.research__field--wide {
  grid-column: 1 / -1;
}
.research__label {
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
}
.research__label em {
  font-style: normal;
  color: var(--aeg-color-status-danger);
}
.research__field :deep(.ant-select),
.research__field :deep(.ant-input),
.research__field :deep(.ant-input-affix-wrapper) {
  width: 100%;
}
.research__advanced {
  grid-column: 1 / -1;
}
.research__advanced-label {
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
  cursor: pointer;
}
.research__submit {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: var(--aeg-space-s2);
  margin-top: var(--aeg-space-s2);
}
.research__submit :deep(.ant-btn) {
  min-height: 36px;
}
.research__error {
  margin: var(--aeg-space-s2) 0 0;
  padding: var(--aeg-space-s1) var(--aeg-space-s2);
  border: 1px solid var(--aeg-tag-red-line);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
  font-size: var(--aeg-font-sm);
}
.research__empty {
  padding: var(--aeg-space-s5);
  text-align: center;
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-sm);
}
.research__identity {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: var(--aeg-space-s2);
  margin: 0;
}
.research__identity div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.research__identity dt {
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
}
.research__identity dd {
  margin: 0;
  overflow-wrap: anywhere;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-sm);
}
.research__identity code {
  font-size: var(--aeg-font-xs);
}
.research__summary {
  margin: 0;
  padding: var(--aeg-space-s2);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  line-height: 1.7;
  white-space: pre-wrap;
}
.research__alert {
  margin: 0;
}
.research__mock {
  margin: 0;
  padding: 0;
  list-style: none;
}
.research__mock li {
  font-size: var(--aeg-font-sm);
}
.research__results {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: var(--aeg-space-s3);
}
.research__limits {
  margin: 0;
  padding: 0 0 0 var(--aeg-space-s4);
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
  line-height: 1.7;
}
.research__raw-label {
  cursor: pointer;
}
.research__raw[open] .research__raw-label {
  margin-bottom: var(--aeg-space-s2);
}
.research__raw-pre {
  max-height: 460px;
  margin: 0;
  padding: var(--aeg-space-s3);
  overflow: auto;
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-family: var(--aeg-font-mono);
  font-size: 11px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.research__running {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--aeg-space-s2);
  color: var(--aeg-color-text-secondary);
}
.research__results-root {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s4);
}
@media (max-width: 720px) {
  .research__form {
    grid-template-columns: minmax(0, 1fr);
  }
  .research__field--wide {
    grid-column: auto;
  }
}
</style>

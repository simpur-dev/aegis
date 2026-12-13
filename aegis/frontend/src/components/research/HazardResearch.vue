<script setup lang="ts">
/**
 * 智能体研究视图（嵌入「流程编排」页，作为第二种模式）。
 *
 * 只做两件事：把研究请求交给闭环接口、把报告原样摊开。状态与错误**只读后端报告**——
 * 闭环是同步的（`POST /api/v1/hazards/workflow`），因此这里不伪造逐 Agent 实时进度，
 * 也不编造运行历史（后端无历史接口）；一次运行 = 启动 → 等待 → 一次性展示各 Agent 结果。
 */
import { message } from 'ant-design-vue'
import { PlayCircleOutlined, PlusOutlined, DeleteOutlined, EyeOutlined } from '@ant-design/icons-vue'
import { computed, nextTick, ref } from 'vue'

import {
  emptyHazardDraft,
  HAZARD_LIMITS,
  HAZARD_IMAGE_LIMITS,
  preflightHazardWorkflow,
  runHazardWorkflow,
  toHazardWorkflowBody,
  describeHazardError,
  uploadHazardImage,
  deleteHazardImage,
  type AgentCallLogEntry,
  type ErrorHistoryEntry,
  type HazardWorkflowReport,
  type HazardImageMeta,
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

// ---------- 图片上传（可选功能；不影响纯文本流程） ----------
const images = ref<HazardImageMeta[]>([])
const uploading = ref(false)
const imageError = ref<string | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const previewImage = ref<HazardImageMeta | null>(null)
/** image_id → 本地 object URL（仅用于前端缩略图/预览，后端不提供下载端点） */
const previewUrls = new Map<string, string>()

function pickImages(): void {
  fileInputRef.value?.click()
}

function objectPreviewUrl(meta: HazardImageMeta): string {
  return previewUrls.get(meta.image_id) ?? ''
}

async function onFilesPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const picked = Array.from(input.files ?? [])
  input.value = '' // 允许重复选择同一文件
  if (picked.length === 0) return
  imageError.value = null
  const remaining = HAZARD_IMAGE_LIMITS.max_count - images.value.length
  if (remaining <= 0) {
    imageError.value = `最多上传 ${HAZARD_IMAGE_LIMITS.max_count} 张图片。`
    return
  }
  const accepted: File[] = []
  for (const file of picked.slice(0, remaining)) {
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
      imageError.value = `「${file.name}」格式不支持：仅 JPG / PNG / WEBP。`
      continue
    }
    if (file.size > HAZARD_IMAGE_LIMITS.max_bytes) {
      imageError.value = `「${file.name}」超过 ${HAZARD_IMAGE_LIMITS.max_bytes / (1024 * 1024)} MB 上限。`
      continue
    }
    accepted.push(file)
  }
  if (accepted.length === 0) return
  uploading.value = true
  try {
    for (const file of accepted) {
      const meta = await uploadHazardImage(file)
      images.value.push(meta)
      // 本地生成缩略图（后端无下载端点时前端仍可预览）
      previewUrls.set(meta.image_id, URL.createObjectURL(file))
      draft.value.image_ids.push(meta.image_id)
    }
  } catch (error) {
    imageError.value = error instanceof Error ? error.message : String(error)
  } finally {
    uploading.value = false
  }
}

async function removeImage(meta: HazardImageMeta): Promise<void> {
  images.value = images.value.filter((item) => item.image_id !== meta.image_id)
  draft.value.image_ids = draft.value.image_ids.filter((id) => id !== meta.image_id)
  const url = previewUrls.get(meta.image_id)
  if (url) {
    URL.revokeObjectURL(url)
    previewUrls.delete(meta.image_id)
  }
  if (previewImage.value?.image_id === meta.image_id) previewImage.value = null
  try {
    await deleteHazardImage(meta.image_id)
  } catch {
    // 后端删除失败不阻断：本地已移除，下一次运行不会带这个 id
  }
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(0)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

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

/** 报告里的用户上传图片证据（辅助证据）。 */
const imageEvidence = computed<{ count: number; visionCapability: string }>(() => {
  const report_ = report.value
  const block = (report_?.final_report as { image_evidence?: { count?: number; vision_capability?: { status?: string; note?: string } } } | undefined)?.image_evidence
  const count = typeof block?.count === 'number' ? block.count : 0
  const status = block?.vision_capability?.status ?? ''
  const visionCapability =
    count === 0
      ? ''
      : status === 'not_configured' || status === ''
        ? '当前未启用图像识别，图片内容未被自动解读。'
        : '视觉分析状态：' + status
  return { count, visionCapability }
})

/**
 * 研究结论（人话视图）：把五份交付物里**用户真正要看的东西**摘出来，
 * 全部逐字读后端真实字段，前端不做任何换算/推断/补齐。
 *
 * 为什么不直接把 JSON 摊给用户：交付物是给下游 Agent 的结构，字段名（`R` / `P` /
 * `assessment_status`）对值班员没意义；这里只把"风险等级 / 用了几条数据 / 预警 /
 * 主要发现 / 反馈问题数"翻译成人话，其余细节仍留给下面的「各智能体执行结果」。
 */
interface ConclusionView {
  /** 用户研究意图（后端确定性解析）。 */
  intent: { focus: string; region: string; triggers: string[]; summary: string } | null
  /** 数据：这次取到几条真实事件、来源是什么、是否按区域筛过、历史证据概况、环境可用性。 */
  data: {
    count: number
    source: string
    isMock: boolean | null
    regionText: string
    caseCount: number | null
    maxSize: string
    triggerMatched: number | null
    envAvailable: boolean | null
    envUnavailable: string[]
    climateBackground: string
  } | null
  /** 风险：等级、证据充分度（替代百分比）、研判路径、范围、条件清单。 */
  risk: {
    level: string
    sufficiency: string
    sufficiencyLabel: string
    path: string
    scope: string
    scopeNote: string
    levelReason: string
    reasoning: string
    conditions: { label: string; role: string; status: string; evidence: string; basis: string }[]
    missingKeyData: string[]
  } | null
  /** 预警：等级、是否仅草稿、目标区域、建议动作。 */
  warning: { level: string; mockOnly: boolean; region: string; actions: string[] } | null
  /** 模拟：最坏情景与关键发现。 */
  simulation: { worst: string; findings: string[] } | null
  /** 反馈：问题数与是否需人工复核。 */
  feedback: { issueCount: number; status: string; needsHuman: boolean } | null
  /** 防范建议草稿（AI 生成，未经审核）。 */
  advice: {
    items: { text: string; kbRef: string; basisLabel: string }[]
    refs: { id: string; scenario: string; sourceName: string; sourceType: string; cited: boolean }[]
    generatedBy: string
    notices: string[]
    reviewId: string
    reviewStatus: string
    isFormal: boolean
  } | null
}

const FOCUS_LABELS: Record<string, string> = {
  risk_level: '风险等级判断',
  cause_analysis: '成因分析',
  case_comparison: '历史案例对比',
  prevention: '防范建议',
}
const PATH_LABELS: Record<string, string> = {
  quantitative: '定量分析（真实监测因子）',
  'quantitative+qualitative': '定量 + 定性（双路径交叉验证）',
  qualitative: '定性研判（历史案例与环境证据）',
}

const RISK_LEVEL_LABELS: Record<string, string> = {
  high: '高',
  medium: '中',
  low: '低',
  none: '无',
  unknown: '未知',
  undetermined: '未定级（证据不足）',
}
const CONDITION_STATUS_LABELS: Record<string, string> = {
  supported: '证据支持',
  not_supported: '证据不支持',
  unknown: '缺数据',
}
const WARNING_LEVEL_LABELS: Record<string, string> = {
  warning: '预警',
  watch: '关注',
  advisory: '提示',
  none: '无',
}

const conclusion = computed<ConclusionView>(() => {
  const current = report.value
  if (current === null) return { intent: null, data: null, risk: null, warning: null, simulation: null, feedback: null, advice: null }

  const asRecord = (value: unknown): Record<string, unknown> => (value && typeof value === 'object' ? (value as Record<string, unknown>) : {})

  const finalReport = current.final_report
  const evidence = finalReport.evidence_summary

  // ---- 数据 ----
  const dataResult = asRecord(current.data_result)
  const processed = asRecord(dataResult.processed_data)
  const events = Array.isArray(processed.events) ? processed.events : []
  const regionFilter = asRecord(current.region_filter)
  const regionApplied = regionFilter.applied === true
  const dataView =
    Object.keys(dataResult).length === 0
      ? null
      : {
          count: events.length,
          source: String(processed.data_source ?? ''),
          isMock: typeof processed.is_mock === 'boolean' ? processed.is_mock : null,
          regionText: regionApplied
            ? `按「${String(regionFilter.region ?? '')}」筛选，命中 ${String(regionFilter.matched ?? events.length)}/${String(regionFilter.catalog_candidates ?? '?')} 条`
            : '未指定区域（使用全部历史目录）',
          caseCount: evidence?.historical_case_count ?? null,
          maxSize: evidence?.historical_max_size ?? '',
          triggerMatched: evidence?.trigger_matched_events ?? null,
          envAvailable: evidence?.environment_available ?? null,
          envUnavailable: evidence?.environment_unavailable ?? [],
          climateBackground: (() => {
            const bg = evidence?.environment_background
            if (!bg || bg.daily_max_mm === undefined) return ''
            const years = (bg.years ?? []).join('-')
            const proxy = bg.proxy ? '（地市代理站点）' : ''
            return `历史日降水最大 ${bg.daily_max_mm} mm、P99 ${bg.daily_p99_mm ?? '—'} mm（${years}，${bg.sample_days ?? '?'} 天样本，非当前天气）${proxy}`
          })(),
        }

  // ---- 研究意图 ----
  const intentRaw = finalReport.research_intent
  const intentView =
    intentRaw && intentRaw.analyzed
      ? {
          focus: String(intentRaw.focus ?? ''),
          region: String(intentRaw.region ?? ''),
          triggers: (intentRaw.triggers ?? []).map(String),
          summary: String(intentRaw.question_summary ?? ''),
        }
      : null

  // ---- 风险 ----
  const riskResult = asRecord(current.risk_result)
  const qualitative = asRecord(riskResult.qualitative)
  const conditionRows = Array.isArray(qualitative.conditions)
    ? (qualitative.conditions as unknown[]).map((c) => {
        const row = asRecord(c)
        return {
          label: String(row.label ?? ''),
          role: String(row.role ?? ''),
          status: String(row.status ?? ''),
          evidence: String(row.evidence ?? ''),
          basis: String(row.criterion_basis ?? ''),
        }
      })
    : []
  const riskView =
    Object.keys(riskResult).length === 0
      ? null
      : {
          level: String(riskResult.risk_level ?? 'unknown'),
          sufficiency: String(riskResult.evidence_sufficiency ?? qualitative.evidence_sufficiency ?? ''),
          sufficiencyLabel: String(riskResult.evidence_sufficiency_label ?? qualitative.evidence_sufficiency_label ?? ''),
          path: String(riskResult.assessment_path ?? 'quantitative'),
          scope: String(riskResult.scope ?? qualitative.scope ?? ''),
          scopeNote: String(qualitative.scope_note ?? ''),
          levelReason: String(riskResult.level_reason ?? qualitative.level_reason ?? ''),
          reasoning: String(riskResult.reasoning ?? ''),
          conditions: conditionRows,
          missingKeyData: (Array.isArray(qualitative.missing_key_data) ? qualitative.missing_key_data : []).map(String),
        }

  // ---- 预警 ----
  const warningResult = asRecord(current.warning_result)
  const alert = asRecord(warningResult.alert)
  const actions = Array.isArray(alert.suggested_actions) ? (alert.suggested_actions as unknown[]).map((a) => String(a)) : []
  const warningView =
    Object.keys(warningResult).length === 0
      ? null
      : {
          level: String(alert.warning_level ?? warningResult.status ?? ''),
          mockOnly: alert.mock_only === true,
          region: String(alert.target_region ?? ''),
          actions,
        }

  // ---- 模拟 ----
  const simResult = asRecord(current.simulation_result)
  const comparison = asRecord(simResult.comparison)
  const findingsRaw = Array.isArray(simResult.key_findings) ? simResult.key_findings : []
  const findings = findingsRaw
    .map((f) => (typeof f === 'string' ? f : String(asRecord(f).text ?? '')))
    .filter((text) => text !== '')
  const simView =
    Object.keys(simResult).length === 0
      ? null
      : { worst: String(comparison.worst_scenario_id ?? ''), findings }

  // ---- 反馈 ----
  const feedbackResult = asRecord(current.feedback_result)
  const feedbackSummary = asRecord(feedbackResult.summary)
  const feedbackView =
    Object.keys(feedbackResult).length === 0
      ? null
      : {
          issueCount: typeof feedbackSummary.issue_count === 'number' ? feedbackSummary.issue_count : 0,
          status: String(feedbackResult.status ?? ''),
          needsHuman: current.human_review_required,
        }

  // ---- 防范建议（AI 草稿）----
  const adviceRaw = finalReport.response_advice
  const adviceView =
    adviceRaw && ((adviceRaw.advice ?? []).length > 0 || (adviceRaw.notices ?? []).length > 0)
      ? {
          items: (adviceRaw.advice ?? []).map((a) => ({
            text: String(a.text ?? ''),
            kbRef: String(a.kb_ref ?? ''),
            basisLabel: String(a.basis_label ?? ''),
          })),
          refs: (adviceRaw.knowledge_refs ?? []).map((r) => ({
            id: String(r.id ?? ''),
            scenario: String(r.scenario ?? ''),
            sourceName: String(r.source_name ?? ''),
            sourceType: String(r.source_type ?? ''),
            cited: r.cited === true,
          })),
          generatedBy: String(adviceRaw.generated_by ?? ''),
          notices: (adviceRaw.notices ?? []).map(String),
          reviewId: String(adviceRaw.review_id ?? ''),
          reviewStatus: String(adviceRaw.review_status ?? ''),
          isFormal: adviceRaw.is_formal === true,
        }
      : null

  return { intent: intentView, data: dataView, risk: riskView, warning: warningView, simulation: simView, feedback: feedbackView, advice: adviceView }
})

const hasConclusion = computed(() => {
  const c = conclusion.value
  return c.intent !== null || c.data !== null || c.risk !== null || c.warning !== null || c.simulation !== null || c.feedback !== null || c.advice !== null
})

function focusLabel(value: string): string {
  return FOCUS_LABELS[value] ?? value
}
function pathLabel(value: string): string {
  return PATH_LABELS[value] ?? value
}
function conditionStatusLabel(value: string): string {
  return CONDITION_STATUS_LABELS[value] ?? value
}
function conditionRoleLabel(value: string): string {
  return value === 'decisive' ? '决定性' : '支持性'
}

function riskLevelLabel(value: string): string {
  return RISK_LEVEL_LABELS[value] ?? value
}
function warningLevelLabel(value: string): string {
  return WARNING_LEVEL_LABELS[value] ?? value
}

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

          <!-- 可选：图片上传。不上传不影响纯文本分析。 -->
          <div class="research__field research__field--wide">
            <span class="research__label">现场/遥感图片 <em>可选</em></span>
            <div class="research__upload">
              <input
                ref="fileInputRef"
                type="file"
                :accept="HAZARD_IMAGE_LIMITS.accept"
                multiple
                class="research__upload-input"
                data-testid="research-image-input"
                @change="onFilesPicked"
              />
              <a-button :disabled="running || uploading" :loading="uploading" data-testid="research-image-pick" @click="pickImages">
                <template #icon><PlusOutlined aria-hidden="true" /></template>
                {{ uploading ? '上传中…' : '添加图片' }}
              </a-button>
              <span class="research__hint">
                支持 JPG / PNG / WEBP，单张 ≤ {{ HAZARD_IMAGE_LIMITS.max_bytes / (1024 * 1024) }} MB，最多 {{ HAZARD_IMAGE_LIMITS.max_count }} 张。
                图片为辅助证据；当前未启用图像识别，不会被自动解读。
              </span>
            </div>

            <ul v-if="images.length > 0" class="research__thumb-list">
              <li v-for="meta in images" :key="meta.image_id" class="research__thumb">
                <img v-if="objectPreviewUrl(meta)" :src="objectPreviewUrl(meta)" :alt="meta.filename" class="research__thumb-img" />
                <div class="research__thumb-meta">
                  <span class="research__thumb-name" :title="meta.filename">{{ meta.filename || '未命名图片' }}</span>
                  <span class="research__hint">{{ formatBytes(meta.size_bytes) }}</span>
                </div>
                <div class="research__thumb-actions">
                  <a-button size="small" type="text" :disabled="running" aria-label="预览图片" @click="previewImage = meta">
                    <template #icon><EyeOutlined aria-hidden="true" /></template>
                  </a-button>
                  <a-button size="small" type="text" danger :disabled="running" aria-label="删除图片" @click="removeImage(meta)">
                    <template #icon><DeleteOutlined aria-hidden="true" /></template>
                  </a-button>
                </div>
              </li>
            </ul>
            <p v-if="imageError !== null" class="research__error" role="alert" data-testid="research-image-error">{{ imageError }}</p>
          </div>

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

      <!-- 图片预览（本地缩略图；后端未提供下载端点） -->
      <a-modal
        :open="previewImage !== null"
        :title="previewImage?.filename || '图片预览'"
        :footer="null"
        @cancel="previewImage = null"
      >
        <img
          v-if="previewImage && objectPreviewUrl(previewImage)"
          :src="objectPreviewUrl(previewImage)"
          :alt="previewImage.filename"
          class="research__preview-img"
        />
        <p class="research__hint">{{ previewImage?.vision_analysis?.note }}</p>
      </a-modal>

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

        <section v-if="hasConclusion" class="research__card" data-testid="research-conclusion">
          <h3 class="research__card-title">研究结论</h3>

          <template v-if="conclusion.intent">
            <p class="research__hint">
              系统对研究请求的理解：{{ focusLabel(conclusion.intent.focus) }}
              <template v-if="conclusion.intent.region">｜区域 {{ conclusion.intent.region }}</template>
              <template v-if="conclusion.intent.triggers.length">｜关注触发：{{ conclusion.intent.triggers.join('、') }}</template>
            </p>
          </template>

          <p v-if="imageEvidence.count > 0" class="research__hint" data-testid="research-image-evidence">
            用户上传图片：{{ imageEvidence.count }} 张（辅助证据，与监测数据、历史案例分列）。
            {{ imageEvidence.visionCapability }}
          </p>

          <dl class="research__identity">
            <template v-if="conclusion.data">
              <div>
                <dt>用到的数据</dt>
                <dd>
                  {{ conclusion.data.count }} 条事件
                  <template v-if="conclusion.data.source">（来源：{{ conclusion.data.source }}）</template>
                  <template v-if="conclusion.data.isMock === true">［模拟数据］</template>
                </dd>
              </div>
              <div><dt>区域筛选</dt><dd>{{ conclusion.data.regionText }}</dd></div>
              <div v-if="conclusion.data.caseCount !== null">
                <dt>历史案例证据</dt>
                <dd>
                  {{ conclusion.data.caseCount }} 条同类案例
                  <template v-if="conclusion.data.maxSize">，最大规模 {{ conclusion.data.maxSize }}</template>
                  <template v-if="conclusion.data.triggerMatched !== null">，触发印证 {{ conclusion.data.triggerMatched }} 条</template>
                </dd>
              </div>
              <div>
                <dt>当前环境数据</dt>
                <dd>
                  <template v-if="conclusion.data.envAvailable">已接入真实环境数据</template>
                  <template v-else>
                    不可用<template v-if="conclusion.data.envUnavailable.length">（{{ conclusion.data.envUnavailable.join('、') }}）</template>
                  </template>
                </dd>
              </div>
              <div v-if="conclusion.data.climateBackground">
                <dt>区域气候背景</dt>
                <dd>{{ conclusion.data.climateBackground }}</dd>
              </div>
            </template>
            <template v-if="conclusion.risk">
              <div>
                <dt>危险性研判</dt>
                <dd>{{ riskLevelLabel(conclusion.risk.level) }}</dd>
              </div>
              <div v-if="conclusion.risk.sufficiencyLabel">
                <dt>证据充分度</dt>
                <dd>{{ conclusion.risk.sufficiencyLabel }}</dd>
              </div>
              <div><dt>研判路径</dt><dd>{{ pathLabel(conclusion.risk.path) }}</dd></div>
              <div v-if="conclusion.risk.scope === 'hazard_only'">
                <dt>评价范围</dt>
                <dd>仅危险性研判（缺承灾体暴露/脆弱性数据，不构成综合风险评价）</dd>
              </div>
            </template>
            <template v-if="conclusion.warning">
              <div>
                <dt>预警建议</dt>
                <dd>
                  {{ warningLevelLabel(conclusion.warning.level) }}
                  <template v-if="conclusion.warning.mockOnly">［草稿，未发布］</template>
                </dd>
              </div>
              <div v-if="conclusion.warning.region"><dt>目标区域</dt><dd>{{ conclusion.warning.region }}</dd></div>
            </template>
            <template v-if="conclusion.simulation">
              <div v-if="conclusion.simulation.worst"><dt>最不利情景</dt><dd><code>{{ conclusion.simulation.worst }}</code></dd></div>
            </template>
            <template v-if="conclusion.feedback">
              <div>
                <dt>反馈复核</dt>
                <dd>
                  {{ conclusion.feedback.issueCount }} 条问题
                  <template v-if="conclusion.feedback.needsHuman">，需人工复核</template>
                </dd>
              </div>
            </template>
          </dl>

          <p v-if="conclusion.risk?.levelReason" class="research__summary">{{ conclusion.risk.levelReason }}</p>

          <details v-if="conclusion.risk && conclusion.risk.conditions.length > 0" class="research__raw">
            <summary class="research__hint">形成条件核对（{{ conclusion.risk.conditions.length }} 条，逐条可追溯依据）</summary>
            <ul class="research__limits">
              <li v-for="(item, index) in conclusion.risk.conditions" :key="`cond-${index}`">
                ［{{ conditionRoleLabel(item.role) }}·{{ conditionStatusLabel(item.status) }}］{{ item.label }}：{{ item.evidence }}
                <template v-if="item.basis">（依据：{{ item.basis }}）</template>
              </li>
            </ul>
          </details>

          <p v-if="conclusion.risk && conclusion.risk.missingKeyData.length > 0" class="research__hint">
            缺失关键数据：{{ conclusion.risk.missingKeyData.join('、') }}
          </p>

          <ul v-if="conclusion.warning && conclusion.warning.actions.length > 0" class="research__limits">
            <li v-for="(action, index) in conclusion.warning.actions" :key="`act-${index}`">建议动作：{{ action }}</li>
          </ul>

          <details v-if="conclusion.simulation && conclusion.simulation.findings.length > 0" class="research__raw">
            <summary class="research__hint">模拟关键发现（{{ conclusion.simulation.findings.length }} 条）</summary>
            <ul class="research__limits">
              <li v-for="(finding, index) in conclusion.simulation.findings" :key="`find-${index}`">{{ finding }}</li>
            </ul>
          </details>
        </section>

        <section v-if="conclusion.advice" class="research__card" data-testid="research-advice">
          <h3 class="research__card-title">
            防范建议（AI 草稿·待审核）
            <span v-if="!conclusion.advice.isFormal" class="research__task-state is-warn">非正式建议</span>
          </h3>
          <p class="research__hint">
            以下建议由大模型结合专业知识库生成，<strong>尚未经人工审核，不能作为正式建议对外发布</strong>。
            生成方式：{{ conclusion.advice.generatedBy === 'llm' ? '大模型个性化生成' : '知识库模板（大模型不可用）' }}。
          </p>

          <ul v-if="conclusion.advice.items.length > 0" class="research__limits">
            <li v-for="(item, index) in conclusion.advice.items" :key="`adv-${index}`">
              {{ item.text }}
              <template v-if="item.basisLabel">（{{ item.basisLabel }}）</template>
            </li>
          </ul>

          <details v-if="conclusion.advice.refs.length > 0" class="research__raw">
            <summary class="research__hint">知识库依据（{{ conclusion.advice.refs.filter((r) => r.cited).length }} 条被引用）</summary>
            <ul class="research__limits">
              <li v-for="(ref, index) in conclusion.advice.refs" :key="`ref-${index}`">
                ［{{ ref.cited ? '已引用' : '候选' }}·{{ ref.sourceType === 'general_practice' ? '一般性做法' : '规范/文献' }}］
                {{ ref.scenario }} —— {{ ref.sourceName }}
              </li>
            </ul>
          </details>

          <ul v-if="conclusion.advice.notices.length > 0" class="research__limits">
            <li v-for="(notice, index) in conclusion.advice.notices" :key="`notice-${index}`">{{ notice }}</li>
          </ul>

          <div v-if="conclusion.advice.reviewId" class="research__hint">
            审核单：<code>{{ conclusion.advice.reviewId }}</code>（当前状态：{{ conclusion.advice.reviewStatus }}）。
            人工审核入口：<code>POST /api/v1/hazards/reviews/{{ conclusion.advice.reviewId }}/actions</code>
            （action 取 approve / modify / reject / regenerate / publish；发布须先审核通过）。
          </div>
        </section>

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
.research__upload {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--aeg-space-s2);
}
.research__upload-input {
  display: none;
}
.research__thumb-list {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s2);
  margin: var(--aeg-space-s2) 0 0;
  padding: 0;
  list-style: none;
}
.research__thumb {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s2);
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-sunken);
}
.research__thumb-img {
  width: 44px;
  height: 44px;
  object-fit: cover;
  border-radius: var(--aeg-radius-sm);
}
.research__thumb-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  max-width: 180px;
}
.research__thumb-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--aeg-font-xs);
  color: var(--aeg-color-text-secondary);
}
.research__thumb-actions {
  display: flex;
  gap: 2px;
}
.research__preview-img {
  display: block;
  max-width: 100%;
  max-height: 70vh;
  margin: 0 auto;
  object-fit: contain;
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

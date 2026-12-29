<script setup lang="ts">
/**
 * 智能体研究视图（嵌入「流程编排」页，作为第二种模式）。
 *
 * 同步研判返回报告，后台任务按运行编号恢复。演练和上报只预填研究条件。
 */
import { Alert as AAlert, Button as AButton, Checkbox as ACheckbox, Input as AInput, Modal as AModal, Select as ASelect, Spin as ASpin, Textarea as ATextarea } from 'ant-design-vue'
import { PlayCircleOutlined, PlusOutlined, DeleteOutlined, EyeOutlined } from '@ant-design/icons-vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { canStart, enforced } from '@/api/access'

import {
  emptyHazardDraft,
  HAZARD_LIMITS,
  HAZARD_IMAGE_LIMITS,
  resolveStudyRegion,
  uploadHazardImage,
  deleteHazardImage,
  type AgentCallLogEntry,
  type ErrorHistoryEntry,
  type HazardImageMeta,
} from '@/api/hazards'
import { useResearchRuns } from './useResearchRuns'
import { HAZARD_LABELS, type HazardType } from '@/api/types'
import { formatOperatingTime } from '@/utils/clock'

import AgentResultPanel from './AgentResultPanel.vue'
import ReportDocument from './ReportDocument.vue'
import type { StudyKind } from '@/api/hazards'
import ReportOverview from './ReportOverview.vue'
import AsyncRunPanel from './AsyncRunPanel.vue'
import { RUN_STATUS_LABELS } from '@/api/hazardsRuns'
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

const props = defineProps<{
  entry?: { run?: string; regionCode?: string; hazard?: string; origin?: string }
}>()
const emit = defineEmits<{ (event: 'entry-consumed'): void }>()
const entryHint = ref('')
const showAllRuns = ref(false)
const historyQuery = ref('')
const topologyOpen = ref(false)
const formSection = ref<HTMLElement | null>(null)
const {
  asyncSection, draft, report, running, failure, resultsRef, multiResultsRef,
  multiReport, hazardTypes, autoInferHazards, asyncMode, runIds, asyncReports,
  asyncRunResults, activeReports, reviewLinks, reviewError, recentRuns,
  loadingRecent, recentError, refreshRecentRuns,
  loadStoredRunIds, onRunFinished, onRunFailed, selectRuns, resumeRun, run,
} = useResearchRuns(() => emit('entry-consumed'))
draft.value.study_kind = 'history'

const goals = [
  { id: 'auto', name: '自动识别', hint: '按研究请求选择目标。未指明目标时沿用下方的执行模式。' },
  { id: 'history', name: '历史灾害', hint: '核验目录和空间范围，统计事件年份、地点与触发因素。' },
  { id: 'terrain', name: '地形环境', hint: '按区域提取高程、坡度和沟道，核对河网与冰川覆盖。' },
  { id: 'susceptibility', name: '易发性', hint: '筛查候选区，比较正负样本。缺少本地对照时不划分等级。' },
  { id: 'reconstruction', name: '事件复原', hint: '按日期和地点核对降水。留空时取最近的目录事件，可选吉隆县 2026-08-26 查看同期雨量。' },
] as const
const goal = computed(() => goals.find(item => item.id === draft.value.study_kind) ?? goals[0])
const offline = computed(() => goal.value.id !== 'auto')
function selectGoal(id: StudyKind) {
  if (goal.value.id !== id) draft.value.analysis_time = ''
  draft.value.study_kind = id
  if (id !== 'auto') {
    draft.value.task_type = 'full_analysis'
    draft.value.require_simulation = false
  }
}
function goalName(id?: StudyKind | null) {
  if (id === 'live') return '实时研判'
  return goals.find(item => item.id === id && id !== 'auto')?.name ?? ''
}
const matchedRuns = computed(() => {
  const terms = historyQuery.value.trim().toLowerCase().split(/\s+/)
  return recentRuns.value.filter(item => {
    const hazard = HAZARD_LABELS[item.hazard_type as HazardType] ?? item.hazard_type
    const text = [item.region, hazard, goalName(item.study_kind), item.run_id].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
})
const visibleRuns = computed(() => showAllRuns.value ? matchedRuns.value : matchedRuns.value.slice(0, 5))

watch(() => props.entry, async (entry, old, onCleanup) => {
  if (entry?.run) {
    selectRuns([entry.run])
    await nextTick()
    asyncSection.value?.scrollIntoView?.({ block: 'start' })
  } else if (entry?.regionCode) {
    selectRuns([])
    const type = HAZARD_OPTIONS.find((item) => item.value === entry.hazard)
    const origin = `${entry.origin}区划 ${entry.regionCode}`
    hazardTypes.value = []
    autoInferHazards.value = false
    draft.value = { ...emptyHazardDraft(), study_kind: 'history' }
    if (type) draft.value.hazard_type = type.value
    entryHint.value = `${origin} · 正在核对平台站点表…`
    let active = true
    onCleanup(() => { active = false })
    await nextTick()
    formSection.value?.scrollIntoView?.({ block: 'start' })
    const match = await resolveStudyRegion(entry.regionCode).catch(() => null)
    if (!active) return
    const name = match?.region_code === entry.regionCode ? match.region : null
    if (!draft.value.region && name) draft.value.region = name
    entryHint.value = `${origin} · ${type ? '' : '该灾种未注册，请重新选择。'}${name ? '站点表对应 ' + name : '未找到唯一地名，请填写研究区域'}。请确认灾种和区域后再发起独立研究，原始记录不会带入。`
  } else if (!old) {
    runIds.value = loadStoredRunIds()
  } else {
    entryHint.value = ''
  }
}, { immediate: true })

// ---------- 图片上传（可选功能；不影响纯文本流程） ----------
const images = ref<HazardImageMeta[]>([])
const uploading = ref(false)
const imageError = ref<string | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const previewImage = ref<HazardImageMeta | null>(null)
/** image_id → 本地 object URL（仅用于前端缩略图/预览，后端不提供下载端点） */
const previewUrls = new Map<string, string>()
let active = true
onBeforeUnmount(() => {
  active = false
  for (const url of previewUrls.values()) URL.revokeObjectURL(url)
  previewUrls.clear()
})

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
  if (!canStart.value || picked.length === 0) return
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
      if (!active || !canStart.value) return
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
const dynamicAdjustments = computed(() => summary.value?.dynamic_adjustments ?? [])
const unresolvedIssues = computed(() => report.value?.final_report.unresolved_issues ?? [])
const userReport = computed(() => report.value?.final_report.user_report ?? null)

/** 叙述性报告分节（后端 `_build_narrative`）：只复述既有事实，前端不加工。 */
const narrative = computed(() => userReport.value?.narrative ?? [])

/** 结论→证据→来源索引（后端 `_build_evidence_index`）。 */
const evidenceIndex = computed(() => userReport.value?.evidence_index ?? [])
const evidenceByRef = computed(() => {
  const map = new Map<string, { label: string; url: string; note: string; kind: string }>()
  for (const item of evidenceIndex.value) {
    if (!item.ref) continue
    map.set(item.ref, {
      label: item.label ?? item.ref,
      url: item.url ?? '',
      note: item.note ?? '',
      kind: item.kind ?? '',
    })
  }
  return map
})
function evidenceOf(refs: string[] | undefined) {
  return (refs ?? []).map((ref) => evidenceByRef.value.get(ref)).filter((item): item is NonNullable<typeof item> => !!item)
}

/** 跨区域相似案例（阶段 2）与在线气象指标（阶段 3）。 */
const analogCases = computed(() => report.value?.final_report.evidence_summary?.cross_region_analogs ?? [])
const analogNotes = computed(() => report.value?.final_report.evidence_summary?.analog_notes ?? [])
const weather = computed(() => (report.value?.final_report.evidence_summary?.weather ?? {}) as Record<string, unknown>)

/** Sentinel-2 光学遥感指标块（阶段 8）：卫星反演，不是地面实测。 */
const remoteSensing = computed(() => report.value?.final_report.evidence_summary?.remote_sensing ?? null)
/** 多时相变化块：只给两期统计量差值，不做变化解释（后端 `_change_block`）。 */
const remoteSensingChange = computed(() => remoteSensing.value?.change ?? null)
/** ESA WorldCover 2021 土地覆盖（阶段 12 展示）：卫星产品，只给类别占比。 */
const landCover = computed(() => report.value?.final_report.evidence_summary?.land_cover ?? null)
/** 河网/冰川矢量可用性与覆盖范围（阶段 10/12 展示）：只提供空间证据。 */
const vectorEvidence = computed(() => report.value?.final_report.evidence_summary?.vectors ?? null)
const vectorSources = computed(() => Object.entries(vectorEvidence.value?.sources ?? {}))

/** 定量引擎门控结论（阶段 5）：为什么没跑定量引擎。 */
const quantitativeGate = computed(() => {
  const risk = (report.value?.risk_result ?? {}) as Record<string, unknown>
  const gate = risk.quantitative_gate as { blocked?: boolean; reasons?: string[] } | null | undefined
  return gate && gate.blocked ? gate : null
})

/** 返工替换下来的上一版交付物（阶段 1）：返工失败时靠它找回成果。 */
const supersededAgents = computed(() => Object.keys(report.value?.superseded_results ?? {}))

/** 导出可读 Markdown（只复述后端字段，不做任何换算或补齐）。 */
function downloadMarkdown(): void {
  const current = report.value
  if (current === null) return
  const userReport = current.final_report.user_report
  const lines: string[] = []
  lines.push(`# ${userReport?.title ?? '灾害研判报告'}`)
  lines.push('')
  lines.push(`- 事件编号：${current.event_id || '（后端未返回）'}`)
  lines.push(`- 灾种：${current.hazard_type}｜区域：${current.region || '未指定'}`)
  lines.push(`- 任务终态：${current.task_status}｜需人工复核：${current.human_review_required ? '是' : '否'}`)
  lines.push('')
  for (const section of userReport?.narrative ?? []) {
    lines.push(`## ${section.title ?? ''}`)
    lines.push('')
    for (const paragraph of section.paragraphs ?? []) {
      lines.push(paragraph)
      lines.push('')
    }
  }
  const index = userReport?.evidence_index ?? []
  if (index.length > 0) {
    lines.push('## 证据与来源索引')
    lines.push('')
    for (const item of index) {
      const link = item.url ? `（${item.url}）` : ''
      lines.push(`- ${item.label ?? item.ref ?? ''}${link}${item.note ? `｜${item.note}` : ''}`)
    }
    lines.push('')
  }
  for (const limit of current.final_report.capability_limits ?? []) {
    lines.push(`> ${limit}`)
  }
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${current.event_id || 'hazard-report'}.md`
  anchor.click()
  URL.revokeObjectURL(url)
}

/** 导出本次报告原文（JSON），不做任何裁剪。 */
function downloadReport(): void {
  const current = report.value
  if (current === null) return
  const blob = new Blob([JSON.stringify(current, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${current.event_id || 'hazard-report'}.json`
  anchor.click()
  URL.revokeObjectURL(url)
}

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
    precip: {
      sum24: number | null
      sum72: number | null
      window: number | null
      coverage: number | null
      complete: boolean
      missing: number
      max: number | null
      latest: string
      lag: number | null
      point: string
      stale: boolean
      variable: string
      source: string
    } | null
    terrain: {
      available: boolean
      reason: string
      min: number | null
      max: number | null
      slopeMean: number | null
      cliff: number | null
      highAlt: number | null
      basin: number | null
      channel: number | null
      gradient: number | null
      sliding: number | null
      lake: boolean
      resolution: string
      coverage: number | null
      source: string
      unavailable: string[]
    } | null
    zones: {
      available: boolean
      reason: string
      counts: { historical: number; terrain_focus: number; potential_impact: number; total: number }
      list: {
        id: string
        label: string
        method: string
        lat: number | null
        lon: number | null
        geometry: string
        events: number
        completeness: string
        sources: string[]
      }[]
      map: {
        width: number
        height: number
        polygons: { id: string; category: string; points: string }[]
        lines: { id: string; category: string; points: string }[]
        points: { id: string; category: string; cx: number; cy: number }[]
        bounds: { minLon: number; maxLon: number; minLat: number; maxLat: number }
      } | null
      unavailable: string[]
    } | null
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
    formalLevel: string
    assessmentMode: string
    assessmentStatus: string
    attention: { level: string; summary: string; flags: string[] }
    quantitativeStatus: string
    quantitativeReason: string
    sources: string[]
    professionalMissing: string[]
    indicatorCoverage: { ratio: number | null; observed: number; total: number }
  } | null
  /** 预警：类型、正式等级、状态、研究性建议与审核。 */
  warning: {
    level: string
    type: string
    officialLevel: string
    mockOnly: boolean
    region: string
    actions: string[]
    advice: string[]
    reviewId: string
    reviewStatus: string
  } | null
  /** 模拟：模式、候选模型、情景与关键发现。 */
  simulation: {
    worst: string
    mode: string
    modelId: string
    modelVersion: string
    candidateName: string
    candidateStatus: string
    scenarios: { id: string; title: string; premise: string }[]
    findings: string[]
  } | null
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
  const buildZoneMap = (rawZones: unknown[]) => {
    const collect = (geom: Record<string, unknown>): [number, number][] => {
      const type = String(geom.type ?? '')
      const coords = geom.coordinates
      const pair = (p: unknown): [number, number] | null => {
        if (!Array.isArray(p) || p.length < 2) return null
        const lon = Number(p[0])
        const lat = Number(p[1])
        return Number.isFinite(lon) && Number.isFinite(lat) ? [lon, lat] : null
      }
      if (type === 'Point') {
        const p = pair(coords)
        return p ? [p] : []
      }
      if (type === 'LineString' && Array.isArray(coords)) {
        return (coords as unknown[]).map(pair).filter((p): p is [number, number] => p !== null)
      }
      if (type === 'Polygon' && Array.isArray(coords) && Array.isArray(coords[0])) {
        return (coords[0] as unknown[]).map(pair).filter((p): p is [number, number] => p !== null)
      }
      return []
    }
    const entries = rawZones.map((item) => {
      const r = asRecord(item)
      return { id: String(r.area_id ?? ''), category: String(r.category ?? ''), geometry: asRecord(r.geometry), coords: collect(asRecord(r.geometry)) }
    })
    const all = entries.flatMap((e) => e.coords)
    if (all.length < 2) return null
    const lons = all.map((p) => p[0])
    const lats = all.map((p) => p[1])
    const minLon = Math.min(...lons)
    const maxLon = Math.max(...lons)
    const minLat = Math.min(...lats)
    const maxLat = Math.max(...lats)
    const width = 320
    const height = 180
    const pad = 14
    const spanLon = Math.max(maxLon - minLon, 1e-4)
    const spanLat = Math.max(maxLat - minLat, 1e-4)
    const scale = Math.min((width - 2 * pad) / spanLon, (height - 2 * pad) / spanLat)
    const project = (p: [number, number]): [number, number] => [
      Math.round((pad + (p[0] - minLon) * scale) * 10) / 10,
      Math.round((pad + (maxLat - p[1]) * scale) * 10) / 10,
    ]
    const polygons: { id: string; category: string; points: string }[] = []
    const lines: { id: string; category: string; points: string }[] = []
    const points: { id: string; category: string; cx: number; cy: number }[] = []
    for (const entry of entries) {
      const type = String(entry.geometry.type ?? '')
      if (type === 'Point' && entry.coords[0]) {
        const [cx, cy] = project(entry.coords[0])
        points.push({ id: entry.id, category: entry.category, cx, cy })
        continue
      }
      if (entry.coords.length < 2) continue
      const stride = Math.max(1, Math.floor(entry.coords.length / 80))
      const sampled = entry.coords.filter((_, i) => i % stride === 0 || i === entry.coords.length - 1)
      const text = sampled.map(project).map(([x, y]) => `${x},${y}`).join(' ')
      if (type === 'Polygon') polygons.push({ id: entry.id, category: entry.category, points: text })
      else lines.push({ id: entry.id, category: entry.category, points: text })
    }
    return { width, height, polygons, lines, points, bounds: { minLon, maxLon, minLat, maxLat } }
  }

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
          precip: (() => {
            const p = evidence?.environment_precipitation
            if (!p || (p.sum_24h_mm === undefined && p.sum_72h_mm === undefined)) return null
            return {
              sum24: p.sum_24h_mm ?? null,
              sum72: p.sum_72h_mm ?? null,
              window: p.window_hours ?? null,
              coverage: typeof p.coverage_ratio === 'number' ? Math.round(p.coverage_ratio * 100) : null,
              complete: p.complete === true,
              missing: p.missing_hours ?? 0,
              max: p.max_hourly_mm ?? null,
              latest: p.latest_observation_time
                ? String(p.latest_observation_time).slice(0, 16).replace('T', ' ') + ' UTC'
                : '—',
              lag: p.latest_lag_hours ?? null,
              point: p.point?.matched_name ?? '',
              stale: p.stale === true,
              variable: p.variable === 'rain' ? '液态降雨' : '降水（含固态水当量）',
              source: p.source_name ?? p.provider ?? '',
            }
          })(),
          terrain: (() => {
            const t = asRecord(dataResult.terrain)
            if (Object.keys(t).length === 0) return null
            if (t.available !== true) {
              return {
                available: false, reason: String(t.reason ?? ''), min: null, max: null, slopeMean: null,
                cliff: null, highAlt: null, basin: null, channel: null, gradient: null,
                sliding: null, lake: false, resolution: '', coverage: null, source: '', unavailable: [],
              }
            }
            const stats = asRecord(t.elevation_statistics)
            const elevation = asRecord(stats.elevation_m)
            const features = asRecord(t.terrain_features)
            const slope = asRecord(features.slope)
            const cliff = asRecord(features.cliff)
            const high = asRecord(features.high_altitude)
            const sliding = asRecord(features.sliding_context)
            const hydro = asRecord(t.hydrological_features)
            const basin = asRecord(hydro.basin)
            const channel = asRecord(hydro.channel)
            const gradient = asRecord(channel.gradient)
            const resolution = asRecord(t.spatial_resolution)
            const coverage = asRecord(t.coverage)
            const num = (v: unknown) => (typeof v === 'number' ? v : null)
            return {
              available: true,
              reason: '',
              min: num(elevation.min),
              max: num(elevation.max),
              slopeMean: num(slope.mean_deg),
              cliff: num(cliff.steep_ratio_ge45),
              highAlt: num(high.high_altitude_ratio),
              basin: num(basin.area_km2),
              channel: num(channel.main_length_km),
              gradient: num(gradient.m_per_km),
              sliding: num(sliding.downslope_bearing_deg),
              lake: Object.keys(asRecord(features.lake_context)).length > 0,
              resolution: String(resolution.nominal ?? ''),
              coverage: num(coverage.coverage_ratio),
              source: String(t.source_name ?? ''),
              unavailable: Array.isArray(t.unavailable)
                ? (t.unavailable as unknown[]).map((u) => String(asRecord(u).feature ?? ''))
                : [],
            }
          })(),
          zones: (() => {
            const z = asRecord(dataResult.danger_zones)
            if (Object.keys(z).length === 0) return null
            const counts = asRecord(z.zone_counts)
            const num = (v: unknown) => (typeof v === 'number' ? v : 0)
            const list = Array.isArray(z.zones)
              ? (z.zones as unknown[]).map((item) => {
                  const r = asRecord(item)
                  const c = asRecord(r.center_coordinates)
                  const g = asRecord(r.geometry)
                  const sources = Array.isArray(r.evidence_sources)
                    ? (r.evidence_sources as unknown[]).map((s) => String(asRecord(s).name ?? ''))
                    : []
                  return {
                    id: String(r.area_id ?? ''),
                    label: String(r.area_label ?? ''),
                    method: String(r.identification_method ?? ''),
                    lat: typeof c.latitude === 'number' ? c.latitude : null,
                    lon: typeof c.longitude === 'number' ? c.longitude : null,
                    geometry: String(g.type ?? ''),
                    events: Array.isArray(r.historical_event_ids) ? r.historical_event_ids.length : 0,
                    completeness: String(r.evidence_completeness ?? ''),
                    sources,
                  }
                })
              : []
            return {
              available: z.available === true,
              reason: String(z.reason ?? ''),
              counts: {
                historical: num(counts.historical),
                terrain_focus: num(counts.terrain_focus),
                potential_impact: num(counts.potential_impact),
                total: num(counts.total),
              },
              list: list.slice(0, 8),
              map: buildZoneMap(Array.isArray(z.zones) ? z.zones : []),
              unavailable: Array.isArray(z.unavailable)
                ? (z.unavailable as unknown[]).map((u) => String(asRecord(u).feature ?? ''))
                : [],
            }
          })(),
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
          formalLevel: String(riskResult.formal_risk_level ?? asRecord(riskResult.professional_assessment).risk_level ?? 'undetermined'),
          assessmentMode: String(riskResult.assessment_mode ?? ''),
          assessmentStatus: String(riskResult.assessment_status ?? ''),
          attention: (() => {
            const a = asRecord(riskResult.attention)
            return {
              level: String(a.level ?? 'undetermined'),
              summary: String(a.summary ?? ''),
              flags: Array.isArray(a.flags) ? (a.flags as unknown[]).map(String) : [],
            }
          })(),
          quantitativeStatus: String(riskResult.quantitative_status ?? ''),
          quantitativeReason: String(asRecord(asRecord(riskResult.professional_assessment).quantitative).reason ?? ''),
          sources: (() => {
            const p = asRecord(riskResult.professional_assessment)
            const rows = Array.isArray(p.standard_or_model_source) ? (p.standard_or_model_source as unknown[]) : []
            return rows.map((s) => {
              const r = asRecord(s)
              const code = String(r.code ?? '')
              const name = String(r.name ?? '')
              return code ? `${code} ${name}` : name
            }).filter((s) => s !== '')
          })(),
          professionalMissing: (() => {
            const p = asRecord(riskResult.professional_assessment)
            return Array.isArray(p.missing_data) ? (p.missing_data as unknown[]).map(String) : []
          })(),
          indicatorCoverage: (() => {
            const c = asRecord(asRecord(riskResult.professional_assessment).indicator_coverage)
            return { ratio: typeof c.ratio === 'number' ? c.ratio : null, observed: Number(c.observed ?? 0), total: Number(c.total ?? 0) }
          })(),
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
          type: String(warningResult.warning_type ?? ''),
          officialLevel: warningResult.official_warning_level === null || warningResult.official_warning_level === undefined
            ? ''
            : String(warningResult.official_warning_level),
          mockOnly: alert.mock_only === true,
          region: String(alert.target_region ?? warningResult.region ?? ''),
          actions,
          advice: Array.isArray(warningResult.prevention_advice)
            ? (warningResult.prevention_advice as unknown[]).map((a) => String(asRecord(a).text ?? ''))
            : [],
          reviewId: String(warningResult.review_id ?? alert.review_id ?? ''),
          reviewStatus: String(warningResult.review_status ?? alert.review_status ?? ''),
        }

  // ---- 模拟 ----
  const simResult = asRecord(current.simulation_result)
  const comparison = asRecord(simResult.comparison)
  const findingsRaw = Array.isArray(simResult.key_findings) ? simResult.key_findings : []
  const findings = findingsRaw
    .map((f) => (typeof f === 'string' ? f : String(asRecord(f).text ?? '')))
    .filter((text) => text !== '')
  const scenariosRaw = Array.isArray(simResult.scenario_definitions) ? simResult.scenario_definitions : []
  const scenarios = scenariosRaw.map((item) => {
    const r = asRecord(item)
    return { id: String(r.scenario_id ?? ''), title: String(r.title ?? ''), premise: String(r.premise ?? '') }
  })
  const candidate = asRecord(simResult.candidate_model)
  const simView =
    Object.keys(simResult).length === 0
      ? null
      : {
          worst: String(comparison.worst_scenario_id ?? ''),
          mode: String(simResult.simulation_mode ?? ''),
          modelId: String(simResult.model_id ?? ''),
          modelVersion: String(simResult.model_version ?? ''),
          candidateName: String(candidate.model_name ?? ''),
          candidateStatus: String(candidate.integration_status ?? ''),
          scenarios,
          findings,
        }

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
const ZONE_METHOD_LABELS: Record<string, string> = {
  historical_landslide_cluster: '历史滑坡聚集区',
  slope_curvature_screening: '坡度-曲率地形筛选',
  terrain_similarity_to_historical_event: '历史事件相似地形',
  historical_rockfall_cluster: '历史崩塌聚集区',
  steep_slope_component: '陡崖地形片区',
  historical_debris_flow_cluster: '历史泥石流聚集区',
  dem_channel_gradient: 'DEM 沟道（纵比降）',
  dem_basin_outlet: 'DEM 汇流出口（沟口代理）',
  historical_avalanche_cluster: '历史雪崩聚集区',
  high_altitude_steep_slope: '高海拔陡坡片区',
  historical_glof_cluster: '历史冰湖溃决聚集区',
}

function attentionLabel(value: string): string {
  const labels: Record<string, string> = {
    priority_attention: '优先关注',
    attention: '建议关注',
    no_attention_signal: '暂无关注信号',
    undetermined: '无法判定',
  }
  return labels[value] ?? value
}
function quantStatusLabel(value: string): string {
  const labels: Record<string, string> = {
    method_unavailable: '定量方法/参数不可用',
    insufficient_data: '数据不足，未开展定量',
    not_defined: '未定义定量方法',
    available: '可开展定量',
  }
  return labels[value] ?? value
}

function zoneMethodLabel(value: string): string {
  return ZONE_METHOD_LABELS[value] ?? value
}
function zoneColor(category: string): string {
  // 色值只在 src/theme/tokens.ts 定义；这里用 CSS 变量（SVG 需走 style 属性才生效）。
  const colors: Record<string, string> = {
    historical: 'var(--aeg-color-status-danger)',
    terrain_focus: 'var(--aeg-color-status-warning)',
    potential_impact: 'var(--aeg-color-status-info)',
  }
  return colors[category] ?? 'var(--aeg-color-text-muted)'
}
function completenessLabel(value: string): string {
  const labels: Record<string, string> = { sufficient: '证据充分', partial: '证据一般', insufficient: '证据不足' }
  return labels[value] ?? value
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
  return `默认流程 · ${names.join(' → ')}。实际按研究请求调整。`
})

/**
 * 结论状态（阶段 19 / P4）：未定级绝不能显示成"无风险/低风险"。
 * 后端 `final_report.assessment_outcome` 是唯一口径；老版本出口没有它时按等级原值兜底。
 */
const assessmentOutcome = computed<Record<string, unknown>>(
  () => (report.value?.final_report?.assessment_outcome ?? {}) as Record<string, unknown>,
)
const outcomeLabel = computed<string>(() => String(assessmentOutcome.value.label ?? '（后端未给出结论状态）'))
const riskLevelText = computed<string>(() => {
  const code = String(assessmentOutcome.value.outcome ?? '')
  if (['insufficient_evidence', 'data_unavailable', 'not_assessed', 'assessment_failed'].includes(code)) {
    return '未定级（不是低风险）'
  }
  return String(userReport.value?.risk_level ?? '—')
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
</script>

<template>
  <div class="research" data-testid="hazard-research">
    <div class="research__scroll">
      <header class="research__head">
        <h2 class="research__title">智能体研究</h2>
        <p class="research__caption">
          {{ !canStart ? '当前项目只读，可查看已有任务和报告。' : enforced ? '使用已登记的离线资料，按研究目标、灾种和区域提交后台任务。' : '选择研究目标、灾种和区域。可直接查看报告，或提交后台任务再回来查看。' }}
        </p>
      </header>

      <section class="research__card">
        <h3 class="research__card-title">
          <button type="button" class="research__topology-toggle" :aria-expanded="topologyOpen"
            aria-controls="research-topology" @click="topologyOpen = !topologyOpen">
            <span>{{ offline ? '专题流程 · 3 个智能体' : '可用智能体 · ' + RESEARCH_AGENTS.length + ' 个' }}</span>
            <span>{{ topologyOpen ? '收起' : '展开' }}</span>
          </button>
        </h3>
        <div v-show="topologyOpen" id="research-topology">
          <p class="research__hint">连线表示数据传递，字段对应后端交接键。软依赖标为「可选」。</p>
          <ResearchTopology :offline="offline" />
        </div>
      </section>

      <section v-if="canStart" ref="formSection" class="research__card">
        <h3 class="research__card-title">发起研究</h3>
        <p v-if="entryHint" class="research__hint" data-testid="research-origin">{{ entryHint }}</p>
        <div class="goals">
          <div class="goals__head"><strong>研究目标</strong><span>{{ offline ? '本地资料 · 跳过现场研判' : '根据请求选择执行流程' }}</span></div>
          <div role="group" aria-label="研究目标" class="goals__list">
            <button v-for="item in (enforced ? goals.slice(1) : goals)" :key="item.id" type="button" :aria-pressed="goal.id === item.id"
              :disabled="running" @click="selectGoal(item.id)">{{ item.name }}</button>
          </div>
          <p aria-live="polite">{{ goal.hint }}</p>
          <div v-if="offline" class="goals__flow">数据核验 <span>→</span> 专题分析 <span>→</span> 证据复核</div>
        </div>
        <div class="research__form" :class="{ 'research__form--replay': goal.id === 'reconstruction' }">
          <label class="research__field">
            <span class="research__label">灾种 <em>必填</em></span>
            <a-select v-model:value="draft.hazard_type" :options="HAZARD_OPTIONS" :disabled="running || autoInferHazards || hazardTypes.length > 0" aria-label="灾种" />
          </label>
          <details class="research__advanced more-options">
            <summary class="research__advanced-label">多灾种与自动识别 {{ autoInferHazards ? '· 已启用自动识别' : hazardTypes.length ? '· 已选 ' + hazardTypes.length + ' 个灾种' : '' }}</summary>
            <a-select
              v-model:value="hazardTypes"
              mode="multiple"
              :options="HAZARD_OPTIONS"
              :disabled="running || autoInferHazards"
              aria-label="多灾种"
              data-testid="research-hazard-types"
            />
            <a-checkbox v-model:checked="autoInferHazards" :disabled="running" data-testid="research-auto-infer">
              根据研究请求自动识别灾种
            </a-checkbox>
            <span class="research__hint">
              这里的选择优先于单灾种，多个灾种分别生成报告。
            </span>
          </details>
          <label v-if="!offline" class="research__field">
            <span class="research__label">执行模式</span>
            <a-select v-model:value="draft.task_type" :options="TASK_OPTIONS" :disabled="running" aria-label="任务类型" />
            <span v-if="taskHint !== ''" class="research__hint">{{ taskHint }}</span>
          </label>
          <label class="research__field">
            <span class="research__label">区域 <em v-if="offline">必填</em></span>
            <a-input v-model:value="draft.region" :disabled="running" :maxlength="HAZARD_LIMITS.region.max" placeholder="如 西藏波密" aria-label="区域" />
          </label>
          <label v-if="goal.id === 'reconstruction'" class="research__field">
            <span class="research__label">事件日期 <em>可选</em></span>
            <a-input v-model:value="draft.analysis_time" :disabled="running" type="date" aria-label="事件日期" />
          </label>
          <label class="research__field research__field--wide">
            <span class="research__label">研究请求</span>
            <a-textarea v-model:value="draft.user_request" :disabled="running" :maxlength="HAZARD_LIMITS.user_request.max" :rows="2" :placeholder="offline ? '可填关注的因素或条款，例如风运雪、冰湖边界或第 3.2 节。报告会列出对应的文献依据。' : '自由描述本次研究要回答的问题'" aria-label="研究请求" />
          </label>

          <!-- 可选：图片上传。不上传不影响纯文本分析。 -->
          <div v-if="!enforced" v-show="!offline" class="research__field research__field--wide">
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
              <a-button :disabled="!canStart || running || uploading" :loading="uploading" data-testid="research-image-pick" @click="pickImages">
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

          <label v-if="!offline" class="research__field research__field--wide">
            <a-checkbox v-model:checked="draft.require_simulation" :disabled="running">强制包含模拟推演</a-checkbox>
          </label>

          <details v-if="!enforced" class="research__advanced">
            <summary class="research__advanced-label">可选参数</summary>
            <div class="research__form research__form--nested">
              <label class="research__field">
                <span class="research__label">事件编号</span>
                <a-input v-model:value="draft.event_id" :disabled="running" placeholder="留空由后端生成" aria-label="事件编号" />
              </label>
              <label v-if="!offline" class="research__field">
                <span class="research__label">研判时间</span>
                <a-input v-model:value="draft.analysis_time" :disabled="running" :maxlength="HAZARD_LIMITS.analysis_time.max" placeholder="如 2026-11-30 10:00" aria-label="研判时间" />
              </label>
            </div>
          </details>
        </div>

        <div class="research__submit">
          <a-checkbox v-model:checked="asyncMode" :disabled="enforced || running" data-testid="research-async-mode">
            后台运行并保存报告
          </a-checkbox>
          <a-button type="primary" :loading="running" :disabled="!canStart || running" data-testid="research-run" @click="run">
            <template #icon><PlayCircleOutlined aria-hidden="true" /></template>
            {{ running ? '正在执行…' : asyncMode ? '提交后台任务' : '发起研究' }}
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

      <div v-if="runIds.length || reviewLinks.length || reviewError" ref="asyncSection" class="research__active">
        <section v-if="reviewLinks.length || reviewError" class="research__card" aria-label="研究审核">
          <h3 class="research__card-title">{{ reviewLinks.length && reviewLinks.every(link => link.archived) ? '验收草稿' : '人工审核' }}</h3>
          <p v-if="reviewError" role="alert">{{ reviewError }}</p>
          <div class="research__reviews">
            <template v-for="link in reviewLinks" :key="link.id">
              <span v-if="link.status === 'unavailable'">{{ link.hazard }} · {{ link.label }} · {{ link.text }}</span>
              <RouterLink v-else :to="{ name: 'reviews', query: { review: link.id } }"
                :target="runIds.length ? undefined : '_blank'" rel="noopener" data-testid="research-review">
                {{ link.hazard }} · {{ link.label }} ｜ {{ link.text }} {{ runIds.length ? '→' : '↗' }}
              </RouterLink>
            </template>
          </div>
        </section>

        <section v-if="runIds.length > 0" class="research__card" data-testid="research-async">
          <h3 class="research__card-title">异步研判任务</h3>
          <AsyncRunPanel :run-ids="runIds" @finished="onRunFinished" @failed="onRunFailed" />
          <!-- 多个灾种：先给总览（结论/建议/要补的数据），各灾种明细默认折叠 -->
          <ReportOverview
            v-if="!enforced && asyncRunResults.length > 1"
            :results="asyncRunResults"
            :region="activeReports[0]?.region ?? ''"
            :user-request="''"
          />
          <div v-else v-for="(payload, runId) in asyncReports" :key="runId" class="research__async-report">
            <h4 class="research__card-title">{{ payload.final_report.study ? '研究报告' : '研判报告' }}</h4>
            <ReportDocument
              v-if="payload.final_report.report_document"
              :run-id="String(runId)"
              :document="payload.final_report.report_document"
            />
            <p v-else class="research__hint">该任务没有产出报告文档。</p>
          </div>
        </section>
      </div>
      <section v-if="recentRuns.length > 0" class="research__card" data-testid="research-recent-runs">
        <div class="recent-head">
          <h3 class="research__card-title">最近任务 · {{ recentRuns.length }} 项</h3>
          <input v-model="historyQuery" type="search" aria-label="筛选最近任务" placeholder="地区、灾种、目标或任务编号" />
          <span v-if="historyQuery.trim()" role="status">匹配 {{ matchedRuns.length }} 项</span>
          <a-button v-if="matchedRuns.length > 5" size="small" :aria-expanded="showAllRuns" @click="showAllRuns = !showAllRuns">
            {{ showAllRuns ? '收起任务' : `展开${historyQuery.trim() ? '匹配的' : '最近'} ${matchedRuns.length} 项` }}
          </a-button>
        </div>
        <ul class="recent-runs">
          <li v-for="item in visibleRuns" :key="item.run_id" :class="{ selected: runIds.includes(item.run_id) }">
            <strong>{{ item.region || '区域未指定' }} · {{ HAZARD_LABELS[item.hazard_type as HazardType] ?? item.hazard_type }}<template v-if="goalName(item.study_kind)"> · {{ goalName(item.study_kind) }}</template></strong>
            <code>{{ item.run_id }}</code>
            <span class="recent-state" :data-status="item.status">{{ item.study_kind === 'live' && item.task_status === 'insufficient_data' ? '已跳过' : RUN_STATUS_LABELS[item.status] ?? item.status }}</span>
            <time :datetime="item.created_at">{{ item.origin === 'acceptance' ? '验收归档 · ' : '' }}{{ formatOperatingTime(item.created_at) }}</time>
            <a-button size="small" :disabled="running" @click="resumeRun(item.run_id)">查看任务</a-button>
          </li>
        </ul>
      </section>

      <div v-if="running" class="research__empty research__running" data-testid="research-loading" role="status">
        <a-spin size="small" />
        <span>正在按研究目标调度智能体，请保持页面打开…</span>
      </div>

      <div v-else-if="recentError" class="research__empty" role="alert">
        {{ recentError }} <a-button size="small" @click="refreshRecentRuns">重试</a-button>
      </div>
      <div v-else-if="!recentRuns.length && !runIds.length && report === null && multiReport === null" class="research__empty" data-testid="research-empty" role="status">
        {{ loadingRecent ? '正在核对任务…' : !canStart ? '该项目暂无可查阅的研究任务。' : enforced ? '该项目暂无任务，请选择目标与区域后提交后台任务。' : '尚未运行。选择灾种与任务类型后点「发起研究」。' }}
      </div>

      <div v-else-if="multiReport !== null" ref="multiResultsRef" class="research__results-root" data-testid="research-multi">
        <ReportOverview
          :results="multiReport.results"
          :region="multiReport.region"
          :user-request="multiReport.user_request"
          :aggregate-status="multiReport.aggregate.task_status"
          :human-review-required="multiReport.aggregate.human_review_required"
        />
      </div>

      <div v-else-if="report?.final_report.study" ref="resultsRef" class="research__results-root">
        <section class="research__card" data-testid="research-report-document">
          <ReportDocument :document="report.final_report.report_document" />
        </section>
      </div>
      <div v-else-if="report !== null" ref="resultsRef" class="research__results-root">
        <section v-if="report.final_report.report_document" class="research__card" data-testid="research-report-document">
          <h3 class="research__card-title">研判报告（八段）</h3>
          <ReportDocument :document="report.final_report.report_document" />
        </section>
        <section v-if="userReport" class="research__card" data-testid="research-user-report">
          <h3 class="research__card-title">
            灾害研判报告
            <a-button v-if="!enforced" size="small" data-testid="research-export" @click="downloadReport">导出报告（JSON）</a-button>
            <a-button v-if="!enforced" size="small" data-testid="research-export-md" @click="downloadMarkdown">导出可读报告（Markdown）</a-button>
          </h3>
          <p class="research__summary">{{ userReport.overall_conclusion }}</p>
          <dl class="research__identity">
            <div><dt>结论状态</dt><dd data-testid="research-outcome">{{ outcomeLabel }}</dd></div>
            <div><dt>风险等级</dt><dd>{{ riskLevelText }}</dd></div>
            <div><dt>证据充分度</dt><dd>{{ userReport.evidence_sufficiency }}</dd></div>
            <div><dt>区域</dt><dd>{{ userReport.region }}</dd></div>
          </dl>

          <!-- 叙述性报告：逐节复述后端事实，每节挂可点击的来源 -->
          <div v-for="section in narrative" :key="section.id ?? section.title" class="research__narrative">
            <h4 class="research__narrative-title">{{ section.title }}</h4>
            <p v-for="(paragraph, index) in section.paragraphs ?? []" :key="index" class="research__narrative-p">
              {{ paragraph }}
            </p>
            <ul v-if="evidenceOf(section.evidence_refs).length > 0" class="research__limits">
              <li v-for="item in evidenceOf(section.evidence_refs)" :key="item.label">
                依据：
                <a v-if="item.url" :href="item.url" target="_blank" rel="noopener noreferrer">{{ item.label }}</a>
                <span v-else>{{ item.label }}</span>
                <template v-if="item.note">（{{ item.note }}）</template>
              </li>
            </ul>
          </div>

          <details class="research__raw"><summary class="research__hint">完整报告（原始）</summary><pre class="research__raw-pre">{{ JSON.stringify(userReport, null, 2) }}</pre></details>
        </section>

        <!-- 跨区域相似案例：与本区统计严格分开，逐条非本区 -->
        <section v-if="analogCases.length > 0" class="research__card" data-testid="research-analogs">
          <h3 class="research__card-title">跨区域相似案例（{{ analogCases.length }} 条）</h3>
          <p v-for="(note, index) in analogNotes" :key="index" class="research__hint">{{ note }}</p>
          <div v-for="item in analogCases.slice(0, 5)" :key="item.case_id ?? ''" class="research__hint">
            {{ item.country || item.region || '未知地区' }}｜{{ item.source_dataset }}｜相似度 {{ item.similarity_score ?? '—' }}
            <template v-if="item.features_used?.length">｜比对特征 {{ item.features_used.join('、') }}</template>
            <template v-if="item.source_link">
              ｜<a :href="item.source_link" target="_blank" rel="noopener noreferrer">来源</a>
            </template>
            <template v-else>｜来源文件 {{ item.source_file }}</template>
            ｜非本区案例
          </div>
        </section>

        <!-- 在线气象指标：模型回算，不是实测 -->
        <section v-if="Object.keys(weather).length > 0" class="research__card" data-testid="research-weather">
          <h3 class="research__card-title">近期气象（模型回算，非气象站实测）</h3>
          <dl class="research__identity">
            <div v-if="weather.air_temp_c !== undefined"><dt>气温</dt><dd>{{ weather.air_temp_c }} ℃</dd></div>
            <div v-if="weather.snow_depth_cm !== undefined"><dt>雪深</dt><dd>{{ weather.snow_depth_cm }} cm</dd></div>
            <div v-if="weather.new_snow_24h_cm !== undefined">
              <dt>24h 新雪</dt>
              <dd>{{ weather.new_snow_24h_cm }} cm（{{ weather.new_snow_24h_complete ? '覆盖完整' : '覆盖不完整' }}）</dd>
            </div>
            <div v-if="weather.wind_speed_kmh !== undefined"><dt>风速</dt><dd>{{ weather.wind_speed_kmh }} km/h</dd></div>
            <div v-if="weather.freezing_level_height_m !== undefined"><dt>零度层</dt><dd>{{ weather.freezing_level_height_m }} m</dd></div>
          </dl>
        </section>

        <!-- Sentinel-2 光学遥感：卫星反演，不是地面实测；不设自造阈值 -->
        <section v-if="remoteSensing" class="research__card" data-testid="research-remote-sensing">
          <h3 class="research__card-title">卫星遥感指标（卫星光学反演，非地面实测）</h3>
          <p class="research__hint">
            影像 {{ remoteSensing.item_id }}｜获取时间 {{ remoteSensing.acquisition_time }}｜云量
            {{ remoteSensing.cloud_cover ?? '—' }}%｜窗口半径 {{ remoteSensing.window_radius_m }} m
          </p>
          <dl class="research__identity">
            <div><dt>NDVI（植被）</dt><dd>{{ remoteSensing.ndvi?.median ?? '—' }}（均值 {{ remoteSensing.ndvi?.mean ?? '—' }}）</dd></div>
            <div><dt>NDSI（雪）</dt><dd>{{ remoteSensing.ndsi?.median ?? '—' }}</dd></div>
            <div><dt>NDWI（水体）</dt><dd>{{ remoteSensing.ndwi?.median ?? '—' }}</dd></div>
            <div><dt>有效像元占比</dt><dd>{{ remoteSensing.valid_pixel_ratio ?? '—' }}</dd></div>
            <div v-if="remoteSensing.ndvi?.excluded_ratio !== undefined">
              <dt>因非正反射率被排除</dt>
              <dd>{{ remoteSensing.ndvi?.excluded_ratio }}</dd>
            </div>
          </dl>
          <div v-if="remoteSensing.scl_class_fractions" class="research__hint">
            产品自带分类占比：
            <template v-for="(value, name) in remoteSensing.scl_class_fractions" :key="name">
              <span v-if="value > 0">{{ name }} {{ value }}；</span>
            </template>
          </div>
          <p v-if="remoteSensing.index_validity_note" class="research__hint">{{ remoteSensing.index_validity_note }}</p>
          <ul class="research__limits">
            <li v-for="(item, index) in remoteSensing.limitations ?? []" :key="index">{{ item }}</li>
          </ul>
        </section>

        <!-- 多时相变化：只给两期统计量差值，不做变化解释 -->
        <section v-if="remoteSensingChange?.available" class="research__card" data-testid="research-rs-change">
          <h3 class="research__card-title">两期影像统计量差值（后期 − 前期）</h3>
          <p class="research__hint">
            前期 {{ remoteSensingChange.earlier?.acquisition_time }}（云量
            {{ remoteSensingChange.earlier?.cloud_cover ?? '—' }}%）｜后期
            {{ remoteSensingChange.later?.acquisition_time }}（云量
            {{ remoteSensingChange.later?.cloud_cover ?? '—' }}%）｜间隔
            {{ remoteSensingChange.span_days ?? '—' }} 天
          </p>
          <dl class="research__identity">
            <div>
              <dt>NDVI 差值</dt>
              <dd>中位数 {{ remoteSensingChange.delta?.ndvi?.median ?? '—' }}（均值 {{ remoteSensingChange.delta?.ndvi?.mean ?? '—' }}）</dd>
            </div>
            <div><dt>NDSI 差值</dt><dd>{{ remoteSensingChange.delta?.ndsi?.median ?? '—' }}</dd></div>
            <div><dt>NDWI 差值</dt><dd>{{ remoteSensingChange.delta?.ndwi?.median ?? '—' }}</dd></div>
          </dl>
          <div v-if="remoteSensingChange.delta?.scl_class_fractions" class="research__hint">
            产品分类占比差值：
            <template v-for="(value, name) in remoteSensingChange.delta.scl_class_fractions" :key="name">
              <span v-if="value !== 0">{{ name }} {{ value }}；</span>
            </template>
          </div>
          <p class="research__hint">
            {{ remoteSensingChange.note ?? '只给差值，不构成变化解释、趋势判断或灾害结论。' }}
          </p>
        </section>
        <section
          v-else-if="remoteSensingChange && remoteSensingChange.available === false"
          class="research__card"
          data-testid="research-rs-change-unavailable"
        >
          <h3 class="research__card-title">两期影像统计量差值</h3>
          <p class="research__hint">未提供：{{ remoteSensingChange.reason || '没有可用的第二期影像' }}</p>
        </section>

        <!-- 土地覆盖：ESA WorldCover 2021 卫星产品，只给类别占比 -->
        <section v-if="landCover" class="research__card" data-testid="research-land-cover">
          <h3 class="research__card-title">土地覆盖（{{ landCover.product_year ?? '—' }} 年卫星产品，非地面实测）</h3>
          <p class="research__hint">
            {{ landCover.provider ?? '—' }}｜许可 {{ landCover.license ?? '—' }}｜分辨率
            {{ landCover.resolution_m ?? '—' }} m｜窗口半径 {{ landCover.window_radius_m ?? '—' }} m｜有效像元占比
            {{ landCover.valid_pixel_ratio ?? '—' }}
          </p>
          <div v-if="landCover.class_fractions" class="research__hint">
            类别占比：
            <template v-for="(value, name) in landCover.class_fractions" :key="name">
              <span>{{ name }} {{ value }}；</span>
            </template>
          </div>
          <p v-if="landCover.unknown_class_codes?.length" class="research__hint">
            产品未定义类别码：{{ landCover.unknown_class_codes.join('、') }}
          </p>
          <ul class="research__limits">
            <li v-for="(item, index) in landCover.limitations ?? []" :key="index">{{ item }}</li>
          </ul>
        </section>

        <!-- 河网/冰川矢量：只提供空间证据，不构成灾害结论 -->
        <section v-if="vectorEvidence" class="research__card" data-testid="research-vectors">
          <h3 class="research__card-title">河网与冰川矢量（空间证据，不构成灾害结论）</h3>
          <p class="research__hint">
            查询点 {{ vectorEvidence.query?.point?.matched_name || '—' }}（{{
              vectorEvidence.query?.point?.latitude ?? '—'
            }}, {{ vectorEvidence.query?.point?.longitude ?? '—' }}）｜半径
            {{ vectorEvidence.query?.radius_km ?? '—' }} km｜探测时间 {{ vectorEvidence.checked_at || '—' }}
          </p>
          <p v-if="vectorEvidence.query?.point?.representativeness" class="research__hint">
            代表性：{{ vectorEvidence.query.point.representativeness }}
          </p>
          <div v-for="[key, source] in vectorSources" :key="key" class="research__hint">
            <strong>{{ source.name || key }}</strong>（{{ source.version || '—' }}，{{ source.crs || '—' }}）：
            <template v-if="source.available">
              窗口内要素 {{ source.feature_count_in_window ?? '—' }} 个 / 全库 {{ source.feature_count_total ?? '—' }} 个；读取
              {{ source.read_status || '—' }}；无效几何 {{ source.validation?.invalid_geometry_count ?? '—' }}；许可
              {{ source.license || '—' }}
            </template>
            <template v-else>不可用：{{ source.reason || '未说明原因' }}</template>
          </div>
          <p v-if="vectorEvidence.semantics_note" class="research__hint">{{ vectorEvidence.semantics_note }}</p>
        </section>

        <!-- 定量引擎门控：为什么没做定量分析 -->
        <section v-if="quantitativeGate" class="research__card" data-testid="research-quant-gate">
          <h3 class="research__card-title">定量分析未开展的原因</h3>
          <ul class="research__limits">
            <li v-for="(reason, index) in quantitativeGate.reasons ?? []" :key="index">{{ reason }}</li>
          </ul>
          <p class="research__hint">未通过准入的定量方法不会输出数值结果；系统改用证据化定性研判。</p>
        </section>

        <!-- 返工存档：返工失败时上一版成果仍可追溯 -->
        <section v-if="supersededAgents.length > 0" class="research__card" data-testid="research-superseded">
          <h3 class="research__card-title">返工前的上一版成果（仅供审计）</h3>
          <p class="research__hint">
            以下环节在返工中被替换：{{ supersededAgents.join('、') }}。旧版结果保留在报告的
            <code>superseded_results</code> 中，不作为本轮结论。
          </p>
        </section>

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
              <div v-if="conclusion.data.precip">
                <dt>近期降雨</dt>
                <dd>
                  <template v-if="conclusion.data.precip?.sum24 !== null">{{ conclusion.data.precip?.sum24 }} mm（24h）｜</template>
                  <template v-if="conclusion.data.precip?.sum72 !== null">{{ conclusion.data.precip?.sum72 }} mm（72h）</template>
                  <template v-if="!conclusion.data.precip?.complete">
                    ｜覆盖 {{ conclusion.data.precip?.coverage }}%，缺 {{ conclusion.data.precip?.missing }} 小时（未补零）
                  </template>
                  <template v-else>｜窗口覆盖完整</template>
                  <template v-if="conclusion.data.precip?.max !== null">｜最大小时 {{ conclusion.data.precip?.max }} mm</template>
                  <template v-if="conclusion.data.precip?.stale">｜［源停更］</template>
                  <br />
                  {{ conclusion.data.precip?.point }} 行政中心坐标点（非县域面平均）；最新 {{ conclusion.data.precip?.latest }}，滞后 {{ conclusion.data.precip?.lag }}h；{{ conclusion.data.precip?.variable }}
                </dd>
              </div>
              <div v-if="conclusion.data.terrain">
                <dt>地形数据（SRTM）</dt>
                <dd>
                  <template v-if="conclusion.data.terrain.available">
                    <template v-if="conclusion.data.terrain.min !== null">
                      高程 {{ conclusion.data.terrain.min }}–{{ conclusion.data.terrain.max }} m
                    </template>
                    <template v-if="conclusion.data.terrain.slopeMean !== null">｜平均坡度 {{ conclusion.data.terrain.slopeMean }}°</template>
                    <template v-if="conclusion.data.terrain.cliff !== null">｜陡崖(≥45°) {{ Math.round((conclusion.data.terrain.cliff ?? 0) * 100) }}%</template>
                    <template v-if="conclusion.data.terrain.highAlt !== null">｜高海拔占比 {{ Math.round((conclusion.data.terrain.highAlt ?? 0) * 100) }}%</template>
                    <template v-if="conclusion.data.terrain.basin !== null">
                      ｜流域 {{ conclusion.data.terrain.basin }} km²、主沟 {{ conclusion.data.terrain.channel }} km、纵比降 {{ conclusion.data.terrain.gradient }} m/km
                    </template>
                    <template v-if="conclusion.data.terrain.sliding !== null">｜潜在下坡方向 {{ conclusion.data.terrain.sliding }}°</template>
                    <template v-if="conclusion.data.terrain.lake">｜冰湖/坝体几何不可用（仅 DEM 地形）</template>
                    <br />
                    {{ conclusion.data.terrain.resolution }}，覆盖 {{ conclusion.data.terrain.coverage === null ? '—' : Math.round(conclusion.data.terrain.coverage * 100) + '%' }}；来源 {{ conclusion.data.terrain.source }}（公开 DEM，非现场测绘）
                  </template>
                  <template v-else>不可用（{{ conclusion.data.terrain.reason }}）</template>
                </dd>
              </div>
              <div v-if="conclusion.data.zones">
                <dt>重点区域识别</dt>
                <dd>
                  <template v-if="conclusion.data.zones.available">
                    历史发生区 {{ conclusion.data.zones.counts.historical }} 个、地形关注区 {{ conclusion.data.zones.counts.terrain_focus }} 个、潜在影响区 {{ conclusion.data.zones.counts.potential_impact }} 个
                    <div v-if="conclusion.data.zones.map">
                      <svg
                        :viewBox="`0 0 ${conclusion.data.zones.map?.width ?? 320} ${conclusion.data.zones.map?.height ?? 180}`"
                        width="100%"
                        height="180"
                        role="img"
                        aria-label="重点区域几何示意"
                      >
                        <rect width="100%" height="100%" style="fill: var(--aeg-color-editor-canvas)" rx="6" />
                        <polygon
                          v-for="shape in conclusion.data.zones.map?.polygons ?? []"
                          :key="shape.id"
                          :points="shape.points"
                          :style="{ fill: zoneColor(shape.category), stroke: zoneColor(shape.category) }"
                          fill-opacity="0.22"
                          stroke-width="1.2"
                        />
                        <polyline
                          v-for="shape in conclusion.data.zones.map?.lines ?? []"
                          :key="shape.id"
                          :points="shape.points"
                          :style="{ fill: 'none', stroke: zoneColor(shape.category) }"
                          stroke-width="2"
                        />
                        <circle
                          v-for="shape in conclusion.data.zones.map?.points ?? []"
                          :key="shape.id"
                          :cx="shape.cx"
                          :cy="shape.cy"
                          r="3.2"
                          :style="{ fill: zoneColor(shape.category) }"
                        >
                          <title>{{ shape.id }}</title>
                        </circle>
                      </svg>
                      <div style="font-size: 12px; opacity: 0.75">
                        几何示意（WGS84，无底图）：红=历史发生区，橙=地形关注区；并非行政区风险范围。
                      </div>
                    </div>
                    <div v-for="z in conclusion.data.zones.list" :key="z.id">
                      {{ z.id }}｜{{ z.label }}｜{{ zoneMethodLabel(z.method) }}｜中心
                      <template v-if="z.lat !== null && z.lon !== null">{{ z.lat }}, {{ z.lon }}</template>
                      <template v-else>—</template>
                      <template v-if="z.events > 0">｜关联历史事件 {{ z.events }} 条</template>
                      ｜{{ completenessLabel(z.completeness) }}
                    </div>
                  </template>
                  <template v-else>
                    未识别<template v-if="conclusion.data.zones.reason">（{{ conclusion.data.zones.reason }}）</template>
                  </template>
                  <div v-if="conclusion.data.zones.unavailable.length">
                    数据缺口：{{ conclusion.data.zones.unavailable.join('、') }}
                  </div>
                </dd>
              </div>
              <div v-if="conclusion.data.climateBackground">
                <dt>区域气候背景</dt>
                <dd>{{ conclusion.data.climateBackground }}</dd>
              </div>
            </template>
            <template v-if="conclusion.risk">
              <div>
                <dt>风险关注程度</dt>
                <dd>
                  {{ attentionLabel(conclusion.risk.attention.level) }}
                  <template v-if="conclusion.risk.attention.summary">（{{ conclusion.risk.attention.summary }}）</template>
                </dd>
              </div>
              <div>
                <dt>正式风险等级</dt>
                <dd>
                  {{ conclusion.risk.formalLevel === 'undetermined' || conclusion.risk.formalLevel === 'unknown' ? '未定（无经核实的定量方法/阈值）' : riskLevelLabel(conclusion.risk.formalLevel) }}
                </dd>
              </div>
              <div><dt>评估模式</dt><dd>{{ conclusion.risk.assessmentMode === 'qualitative' ? '定性研判' : conclusion.risk.assessmentMode }}</dd></div>
              <div>
                <dt>定量分析</dt>
                <dd>
                  {{ quantStatusLabel(conclusion.risk.quantitativeStatus) }}
                  <template v-if="conclusion.risk.quantitativeReason">：{{ conclusion.risk.quantitativeReason }}</template>
                </dd>
              </div>
              <div v-if="conclusion.risk.sources.length">
                <dt>专业依据</dt>
                <dd>{{ conclusion.risk.sources.join('；') }}</dd>
              </div>
              <div v-if="conclusion.risk.indicatorCoverage.total > 0">
                <dt>指标覆盖</dt>
                <dd>{{ conclusion.risk.indicatorCoverage.observed }}/{{ conclusion.risk.indicatorCoverage.total }}</dd>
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
              <template v-if="conclusion.warning.type === 'research_advisory'">
                <div>
                  <dt>研究性风险提示</dt>
                  <dd>非正式预警；正式等级未定，以下内容需人工审核。</dd>
                </div>
                <div v-if="conclusion.warning.region"><dt>研究区域</dt><dd>{{ conclusion.warning.region }}</dd></div>
                <div v-if="conclusion.warning.advice.length">
                  <dt>防范建议（研究性）</dt>
                  <dd>
                    <div v-for="(item, index) in conclusion.warning.advice" :key="`warn-advice-${index}`">{{ item }}</div>
                  </dd>
                </div>
                <div v-if="conclusion.warning.reviewId" class="research__hint">
                  <RouterLink :to="{ name: 'reviews', query: { review: conclusion.warning.reviewId } }" target="_blank" rel="noopener">打开风险提示审核单 ↗</RouterLink> · 仅用于研究
                </div>
              </template>
              <template v-else>
                <div>
                  <dt>预警建议</dt>
                  <dd>
                    {{ warningLevelLabel(conclusion.warning.level) }}
                    <template v-if="conclusion.warning.mockOnly">［草稿，未发布］</template>
                  </dd>
                </div>
                <div v-if="conclusion.warning.region"><dt>目标区域</dt><dd>{{ conclusion.warning.region }}</dd></div>
              </template>
            </template>
            <template v-if="conclusion.simulation">
              <div v-if="conclusion.simulation.mode"><dt>模拟模式</dt><dd>{{ conclusion.simulation.mode === 'qualitative_scenario' ? '定性情景推演（非数值模拟）' : conclusion.simulation.mode }}</dd></div>
              <div v-if="conclusion.simulation.candidateName">
                <dt>候选专业模型</dt>
                <dd>{{ conclusion.simulation.candidateName }}（{{ conclusion.simulation.candidateStatus === 'candidate_not_integrated' ? '未接入' : conclusion.simulation.candidateStatus }}）</dd>
              </div>
              <div v-if="conclusion.simulation.scenarios.length">
                <dt>情景</dt>
                <dd>
                  <div v-for="sc in conclusion.simulation.scenarios" :key="sc.id">{{ sc.id }}｜{{ sc.title }}：{{ sc.premise }}</div>
                </dd>
              </div>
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
            <RouterLink :to="{ name: 'reviews', query: { review: conclusion.advice.reviewId } }" target="_blank" rel="noopener">打开审核单 ↗</RouterLink>
            （action 取 approve / modify / reject / regenerate / publish / request_more_evidence；发布须先审核通过）。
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
          <div v-if="dynamicAdjustments.length" class="research__hint">
            <strong>动态调整：</strong>
            <ul class="research__limits">
              <li v-for="(adj, idx) in dynamicAdjustments" :key="idx">
                {{ adj.when }} · {{ adj.agent }} · {{ adj.action }}：{{ adj.reason }}
              </li>
            </ul>
          </div>
          <div v-if="unresolvedIssues.length" class="research__hint">
            <strong>未解决问题：</strong>
            <ul class="research__limits">
              <li v-for="(it, idx) in unresolvedIssues" :key="idx">{{ it.agent }} · {{ it.type }}：{{ it.message }}</li>
            </ul>
          </div>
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
.goals { color: var(--aeg-color-text); }
.goals__head, .goals__flow { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.goals__head { justify-content: space-between; }
.goals__head span, .goals p { color: var(--aeg-color-text-muted); font-size: 13px; }
.goals p { margin: 8px 0; line-height: 1.65; }
.goals__list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.goals button { flex: 1 0 84px; padding: 10px 5px; background: var(--aeg-color-sunken); color: inherit;
  border: 1px solid var(--aeg-color-border-surface); border-radius: 12px; cursor: pointer; font: inherit; font-size: 14px; }
.goals button:hover, .goals button[aria-pressed="true"] { border-color: var(--aeg-color-status-info); }
.goals button[aria-pressed="true"] { background: linear-gradient(120deg, #49d5ff36, #538bfa38); font-weight: 700;
  box-shadow: inset 0 0 14px #46beee28, 0 3px 12px #368ad91a; }
.goals__flow { font-size: 13px; }
.goals__flow span { color: var(--aeg-color-status-info); }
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
.research__active { display: grid; gap: var(--aeg-space-s4); grid-template-columns: minmax(0, 1fr); }
.research__reviews {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.research__reviews a {
  padding: 10px 14px;
  color: var(--aeg-color-text);
  border: 1px solid var(--aeg-color-border-surface);
  background: var(--aeg-color-sunken);
  border-radius: 12px;
}
.research__reviews a:hover { border-color: currentColor; }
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
.research__conclusions {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}

.research__conclusion {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--aeg-color-card);
}

.research__conclusion header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}

.research__conclusion-name {
  font-size: 15px;
  font-weight: 600;
}

.research__conclusion-level {
  padding: 2px 12px;
  border-radius: 999px;
  font-size: 13px;
  background: var(--aeg-color-sunken);
}

.research__conclusion[data-level='medium'] .research__conclusion-level {
  background: color-mix(in srgb, var(--aeg-color-status-warning) 28%, transparent);
}

.research__conclusion[data-level='low'] .research__conclusion-level {
  background: color-mix(in srgb, var(--aeg-color-status-success) 26%, transparent);
}

.research__levelbar {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  margin-bottom: 8px;
}

.research__levelbar span {
  text-align: center;
  font-size: 12px;
  padding: 4px 0;
  border-radius: 4px;
  background: var(--aeg-color-sunken);
  opacity: 0.45;
}

.research__levelbar span[data-active='true'] {
  opacity: 1;
  font-weight: 600;
  background: color-mix(in srgb, var(--aeg-color-status-warning) 30%, transparent);
}

.research__conclusion-reason {
  font-size: 12px;
  line-height: 1.5;
  margin: 0 0 4px;
}

.research__conclusion-gap {
  font-size: 12px;
  opacity: 0.75;
  margin: 0;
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
@media (min-width: 850px) {
  .research__form--replay { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
.more-options { order: 1; min-width: 0; }
.more-options ~ details { order: 2; }
.more-options :deep(.ant-select) { width: 100%; margin: 8px 0; }
.more-options .research__hint { display: block; }
.research__advanced-label { padding: 5px 0; }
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
.research__narrative {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s1);
  padding-top: var(--aeg-space-s2);
  border-top: 1px solid var(--aeg-color-border);
}
.research__narrative-title {
  margin: 0;
  color: var(--aeg-color-text);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
}
.research__narrative-p {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  line-height: 1.7;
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
.recent-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  color: var(--aeg-color-text-secondary);
}
.recent-head input {
  width: min(100%, 22rem);
  padding: 8px 12px;
  border-radius: 9px;
  border: 1px solid var(--aeg-color-border-surface);
  color: var(--aeg-color-text);
  background: var(--aeg-color-sunken);
  font: inherit;
  font-size: 13px;
}
.recent-head input::placeholder { color: var(--aeg-color-text-secondary); }
.recent-runs {
  container-type: inline-size;
  padding: 0;
  margin: 0;
  list-style: none;
  color: var(--aeg-color-text-secondary);
  font-size: 13px;
}
.recent-runs li {
  display: grid;
  grid-template-columns: minmax(11rem, 1fr) 12rem 6rem minmax(15rem, 1fr) auto;
  gap: 8px 14px;
  align-items: center;
  padding: 10px 8px;
  border-top: 1px solid var(--aeg-color-border-surface);
}
.recent-runs strong { color: var(--aeg-color-text); overflow-wrap: anywhere; }
.recent-runs code { font-size: 12px; overflow-wrap: anywhere; }
.recent-runs time { font-variant-numeric: tabular-nums; }
.recent-runs .selected { background: var(--aeg-color-brand-soft); }
.recent-state[data-status="completed"] { color: var(--aeg-color-status-success); }
.recent-state[data-status="partial"] { color: var(--aeg-color-status-warning); }
@container (max-width: 56rem) {
  .recent-runs li { grid-template-columns: minmax(0, 1fr) auto; padding-inline: 0; }
  .recent-state { grid-row: 1; grid-column: 2; justify-self: end; }
  .recent-runs button { grid-row: 2 / span 2; grid-column: 2; min-height: 36px; }
  .recent-runs time { font-size: 12px; }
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
  .research__submit { margin-top: 0; gap: 6px; }
  .research__submit :deep(.ant-checkbox-wrapper) { font-size: 13px; }
  .research__submit :deep(.ant-btn) { padding-inline: 12px; min-height: 40px; }
  .research__form { gap: 9px; }
  .goals__list { gap: 5px; }
  .research__form {
    grid-template-columns: minmax(0, 1fr);
  }
  .research__field--wide {
    grid-column: auto;
  }
}
.research__topology-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 36px;
  background: transparent;
  border: 0;
  color: inherit;
  font: inherit;
  padding: 0;
  cursor: pointer;
}
.research__topology-toggle span:last-child { font-size: 14px; color: var(--aeg-color-text-secondary); }
</style>

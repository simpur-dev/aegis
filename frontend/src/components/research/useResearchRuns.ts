import { message } from 'ant-design-vue'
import { canStart, enforced } from '@/api/access'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  describeHazardError, emptyHazardDraft, normalizeHazardResult, preflightHazardWorkflow,
  runHazardWorkflow, runHazardWorkflowMulti, toHazardWorkflowBody,
  type HazardDraft, type HazardMultiWorkflowBody, type HazardMultiWorkflowResponse,
  type HazardWorkflowBody, type HazardWorkflowReport,
} from '@/api/hazards'
import { REVIEW_STATUS_LABELS } from '@/api/hazardsReview'
import { createHazardRun, listHazardRuns, type CreateRunBody, type HazardRunSummary } from '@/api/hazardsRuns'
import { HAZARD_LABELS, type HazardType } from '@/api/types'

type ResearchRequest =
  | { kind: 'invalid'; error: string }
  | { kind: 'single'; body: HazardWorkflowBody }
  | { kind: 'multi'; body: HazardMultiWorkflowBody }
  | { kind: 'background'; body: CreateRunBody }

/** 同一份选择在前台与后台使用同一组灾种，优先级与服务端一致。 */
export function prepareResearchRequest(draft: HazardDraft, selected: string[], infer: boolean, background: boolean): ResearchRequest {
  const body = toHazardWorkflowBody(draft)
  if (body.study_kind && !['auto', 'standard'].includes(body.study_kind)) {
    body.image_ids = []
    if (body.study_kind !== 'reconstruction') body.analysis_time = ''
  }
  const hazards = infer ? [] : selected.length ? [...new Set(selected)] : [body.hazard_type]
  if (infer && !body.user_request) {
    return { kind: 'invalid', error: '已勾选「由研究内容自动识别灾种」，但研究内容为空：请先写明要研究什么。' }
  }
  if (!infer) body.hazard_type = hazards[0]
  const blocked = preflightHazardWorkflow(body)
  if (blocked) return { kind: 'invalid', error: blocked }
  if (!background && hazards.length === 1) return { kind: 'single', body }
  const common = {
    ...(body.study_kind ? { study_kind: body.study_kind } : {}),
    hazard_types: hazards,
    task_type: body.task_type,
    region: body.region,
    user_request: body.user_request,
    analysis_time: body.analysis_time,
    require_simulation: body.require_simulation,
    image_ids: body.image_ids,
    timeout_ms: body.timeout_ms,
  }
  if (background) return { kind: 'background', body: common }
  return { kind: 'multi', body: { ...common, event_id: body.event_id } }
}

export function useResearchRuns(onConsumed: () => void) {
  const asyncSection = ref<HTMLElement | null>(null)
  const draft = ref(emptyHazardDraft())
  const report = ref<HazardWorkflowReport | null>(null)
  const running = ref(false)
  const failure = ref<string | null>(null)
  const resultsRef = ref<HTMLElement | null>(null)
  const multiResultsRef = ref<HTMLElement | null>(null)
  /** 多灾种响应（阶段 18）：每个灾种独立跑完整闭环，不合并成单一结论。 */
  const multiReport = ref<HazardMultiWorkflowResponse | null>(null)
  /** 显式选中的多个灾种；留空且未开自动识别时仍走单灾种入口（既有行为不变）。 */
  const hazardTypes = ref<string[]>([])
  /** 由研究内容自动识别灾种（只认注册表的五类；识别不到后端会 422 并说明）。 */
  const autoInferHazards = ref(false)
  /** 异步任务模式（阶段 19）：创建任务 → 后台执行 → 轮询真实状态。 */
  const asyncMode = ref(enforced.value)
  const runIds = ref<string[]>([])
  const asyncReports = ref<Record<string, HazardWorkflowReport>>({})
  const asyncRunResults = computed(() =>
    runIds.value.flatMap(id => asyncReports.value[id] ? [asyncReports.value[id]] : []),
  )
  const activeReports = computed(() => {
    if (report.value) return [report.value]
    if (multiReport.value) return multiReport.value.results
    return asyncRunResults.value
  })
  const reviewLinks = computed(() => activeReports.value.flatMap((result) => {
    const hazard = HAZARD_LABELS[result.hazard_type as HazardType] ?? result.hazard_type
    return [
      { label: '防范建议', draft: result.final_report?.response_advice },
      { label: '风险提示', draft: result.warning_result },
    ].flatMap(({ label, draft }) => {
      const id = draft?.review_id
      if (typeof id !== 'string' || !id) return []
      const status = String(draft?.review_status ?? 'ai_draft')
      const archived = result.origin === 'acceptance'
      return [{ id, hazard, label, status, archived, text: archived ? '归档草稿 · 只读' : REVIEW_STATUS_LABELS[status] ?? '状态待核实' }]
    })
  }))
  const reviewError = computed(() => activeReports.value.find((item) => item.review_error)?.review_error)
  const recentRuns = ref<HazardRunSummary[]>([])
  const loadingRecent = ref(false)
  const recentError = ref('')
  const RUNS_STORAGE_KEY = 'aegis.hazard.run_ids'

  function loadStoredRunIds(): string[] {
    if (enforced.value) return []
    try {
      const raw = window.localStorage.getItem(RUNS_STORAGE_KEY)
      const parsed = raw ? JSON.parse(raw) : []
      return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string' && /^run_[a-f0-9]{16}$/.test(item)) : []
    } catch {
      return []
    }
  }

  function storeRunIds(ids: string[]): void {
    if (enforced.value) return
    try {
      window.localStorage.setItem(RUNS_STORAGE_KEY, JSON.stringify(ids))
    } catch {
      // 存不了就算了：任务本身在后端，刷新后仍可用「最近任务」找回
    }
  }

  let recentRequest = 0
  async function refreshRecentRuns(): Promise<void> {
    const id = ++recentRequest
    loadingRecent.value = true
    recentError.value = ''
    try {
      const { runs } = await listHazardRuns(100)
      if (id === recentRequest) recentRuns.value = runs
    } catch {
      if (id === recentRequest) {
        recentRuns.value = []
        recentError.value = '任务列表暂不可用，请核对权限或重试。'
      }
    } finally {
      if (id === recentRequest) loadingRecent.value = false
    }
  }

  function onRunFinished(payload: { runId: string; report: Record<string, unknown> }): void {
    if (!runIds.value.includes(payload.runId)) return
    asyncReports.value = { ...asyncReports.value, [payload.runId]: normalizeHazardResult(payload.report) }
    void refreshRecentRuns()
  }

  function onRunFailed(payload: { runId: string; error: string }): void {
    if (!runIds.value.includes(payload.runId)) return
    failure.value = `任务 ${payload.runId} 失败：${payload.error}`
    void refreshRecentRuns()
  }

  function selectRuns(ids: string[]): void {
    generation++
    runIds.value = ids
    asyncReports.value = {}
    report.value = null
    multiReport.value = null
    failure.value = null
  }

  function resumeRun(runId: string): void {
    if (runIds.value.length !== 1 || runIds.value[0] !== runId) selectRuns([runId])
    storeRunIds([runId])
    onConsumed()
    void nextTick(() => asyncSection.value?.scrollIntoView?.({ block: 'start' }))
  }

  let generation = 0
  onBeforeUnmount(() => { generation++; recentRequest++ })
  onMounted(refreshRecentRuns)

  async function run(): Promise<void> {
    if (running.value || !canStart.value) return
    const request = prepareResearchRequest(draft.value, hazardTypes.value, autoInferHazards.value, enforced.value || asyncMode.value)
    if (request.kind === 'invalid') {
      failure.value = request.error
      message.error(request.error)
      return
    }
    const current = generation
    running.value = true
    failure.value = null
    try {
      if (request.kind === 'background') {
        const created = await createHazardRun(request.body)
        if (current !== generation) return
        void refreshRecentRuns()
        selectRuns(created.runs.map(item => item.run_id))
      } else if (request.kind === 'multi') {
        const result = await runHazardWorkflowMulti(request.body)
        if (current !== generation) return
        selectRuns([])
        multiReport.value = result
      } else {
        const result = await runHazardWorkflow(request.body)
        if (current !== generation) return
        selectRuns([])
        report.value = result
      }
      storeRunIds(runIds.value)
      onConsumed()
      // The synchronous report is mounted only after the progress branch leaves.
      running.value = false
      await nextTick()
      const target = request.kind === 'background' ? asyncSection : request.kind === 'multi' ? multiResultsRef : resultsRef
      const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      target.value?.scrollIntoView?.({ behavior: reduce || request.kind === 'background' ? 'auto' : 'smooth', block: 'start' })
    } catch (error) {
      if (current !== generation) return
      failure.value = describeHazardError(error)
      message.error(failure.value)
    } finally {
      running.value = false
    }
  }

  return {
    asyncSection, draft, report, running, failure, resultsRef, multiResultsRef,
    multiReport, hazardTypes, autoInferHazards, asyncMode, runIds, asyncReports,
    asyncRunResults, activeReports, reviewLinks, reviewError, recentRuns,
    loadingRecent, recentError, refreshRecentRuns,
    loadStoredRunIds, onRunFinished, onRunFailed, selectRuns, resumeRun, run,
  }
}

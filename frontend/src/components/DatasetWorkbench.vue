<script setup lang="ts">
import { accessHeaders, enforced } from '@/api/access'
import { Button as AButton } from 'ant-design-vue'
import { vGlide } from '@/utils/tabGlide'
import {
  ApartmentOutlined, ArrowLeftOutlined, ArrowRightOutlined, CheckCircleOutlined, DatabaseOutlined,
  DownloadOutlined, ExperimentOutlined, FileTextOutlined, HistoryOutlined, LinkOutlined, ReloadOutlined,
  SearchOutlined, ThunderboltOutlined,
} from '@ant-design/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  datasetApi, datasetError, type Asset, type Batch, type Catalog, type Detail, type RainEvidence,
  type LineageReport, type Operation, type ToolName, type ToolParameters, type ToolResult, type Usage,
} from '@/api/datasets'
import { lookupOperatorSeat, operatorSeat, setOperatorSeat } from '@/api/operatorSeat'
import { tokenHeaders } from '@/api/serviceToken'
import DataWorkspaceHeader from '@/components/DataWorkspaceHeader.vue'
import { formatOperatingTime } from '@/utils/clock'

const route = useRoute()
const router = useRouter()
const catalog = ref<Catalog>()
const history = ref<Detail>()
const batch = ref<Batch>()
const usage = ref<Usage[]>([])
const lineage = ref<Usage[]>([])
const ledger = ref<LineageReport>()
const linkedEvent = computed(() => ledger.value?.links?.length === 1 ? ledger.value.links[0] : undefined)
const eventId = ref('')
const eventOptions = computed(() => history.value?.archive_events?.filter(event => event.version === inputVersion.value) ?? [])
const lineageLoaded = ref(false)
const lineageError = ref('')
let recordsRequest: AbortController | undefined
const usageBefore = ref<number>()
const records = ref<Record<string, unknown>[]>([])
const recordAfter = ref<string>()
const expandedRecords = ref(false)
const selectedUsage = ref<Usage>()
const auditText = ref('')
const auditBusy = ref(false)
let auditRequest: AbortController | undefined
watch(selectedUsage, () => {
  auditRequest?.abort()
  auditBusy.value = false
  auditText.value = ''
})
async function readAudit(traceId: string) {
  auditRequest?.abort()
  const request = new AbortController()
  auditRequest = request
  auditBusy.value = true
  auditText.value = ''
  const timer = window.setTimeout(() => request.abort(), 15000)
  try {
    const response = await fetch('/api/v1/audit/chain/' + encodeURIComponent(traceId), {
      headers: { ...tokenHeaders(), ...accessHeaders('/api/v1/audit/chain/') }, signal: request.signal, redirect: 'error',
    })
    if (!response.ok) throw new Error()
    const body = await response.json()
    if (!request.signal.aborted) auditText.value = JSON.stringify(body, null, 2)
  } catch {
    if (auditRequest === request && selectedUsage.value?.trace_id === traceId) auditText.value = '审计记录读取失败，请检查连接和访问权限后重试。'
  } finally {
    window.clearTimeout(timer)
    if (auditRequest === request) auditBusy.value = false
  }
}
const search = ref('')
const error = ref('')
const taskError = ref('')
const busy = ref(false)
const paging = ref(false)
const showMobileCatalog = ref(true)
const operation = ref<Operation>()
const inputVersion = ref('')
const operatorKey = ref('')
const seatEntry = ref('')
const requestKey = ref('')
const replay = ref({ region_code: '', from_at: '', to_at: '' })
const cleaning = ref<{ years: number[]; region: string }>({ years: [], region: '' })
const toolForm = ref({
  tool: undefined as ToolName | undefined, source: '', dateFrom: '', dateTo: '', region: '',
  missing: 'keep' as ToolParameters['missing'], deduplicate: true,
})
const toolResult = ref<ToolResult>()
const toolError = ref('')
const runningTool = ref(false)
const exportingTool = ref(false)
const sampleIndex = ref(0)
const activeId = computed(() => {
  const requested = typeof route.query.dataset === 'string' ? route.query.dataset : ''
  if (!lineageQuery.value) return requested || catalog.value?.items[0]?.id || ''
  if (!lineageLoaded.value || !trace.value) return ''
  return lineage.value.find(row => row.trace_id === trace.value && (!requested || row.dataset_id === requested))?.dataset_id ?? ''
})
const current = computed(() => catalog.value?.items.find((asset) => asset.id === activeId.value))
const requestedVersion = computed(() => typeof route.query.version === 'string' && current.value?.kind === 'case-scene' ? route.query.version : undefined)
const displayedVersion = computed(() => history.value?.scene_receipt?.version ?? history.value?.file_receipt?.version ?? current.value?.version ?? '')
const previewFiles = computed(() => current.value?.files.filter((file) => file.role === 'normalized' && file.present) ?? [])
const tools = computed(() => current.value?.tools ?? [])
const canRunTool = computed(() => tools.value.length > 0 && previewFiles.value.length > 0
  && (!current.value?.research_only || catalog.value?.research))
const cleanYears = computed(() => current.value?.kind === 'grid' || current.value?.kind === 'daily'
  ? (current.value.raw_paths ?? []).flatMap((path) => path.match(/_(\d{4})\.nc$/)?.[1] ?? []).map(Number) : [])
const jobId = computed(() => typeof route.query.run === 'string' ? route.query.run : '')
type DrillSource = NonNullable<LineageReport['links']>[number]['drill_source']
const pinnedSource = ref<DrillSource>()
const rainEvidence = ref<RainEvidence>()
const selectedSample = ref<HTMLElement | null>(null)
// Scroll only on a newly mounted evidence target. Polls must leave the operator's position alone.
watch(selectedSample, el => {
  el?.scrollIntoView?.({ behavior: 'instant', block: 'center' })
}, { flush: 'post' })
const rainKeys = ['rain_pin', 'rain_end', 'rain_count', 'rain_region', 'rain_row', 'rain_column'] as const
const rainKey = computed(() => JSON.stringify(rainKeys.map(k => [k in route.query, route.query[k]])))
const hasRain = computed(() => rainKeys.some(k => k in route.query))
const drillOrigin = computed(() => route.query.origin_warning)
const linkedVersion = computed(() => route.query.batch_version)
const requestedStep = computed(() => typeof route.query.step === 'string' ? route.query.step : '')
const lineageQuery = computed(() => {
  if (typeof route.query.task === 'string') return { task_id: route.query.task }
  if (typeof route.query.warning === 'string') return { warning_id: route.query.warning }
  if (typeof route.query.trace === 'string') return { trace_id: route.query.trace }
  return undefined
})
const section = computed(() => {
  if (route.query.panel === 'storage' || lineageQuery.value) return 'storage'
  if (route.query.panel === 'runs' || jobId.value) return 'runs'
  if (route.query.panel === 'source' || (!tools.value.length && route.query.panel !== 'tools')) return 'source'
  return 'tools'
})
const step = computed(() => batch.value?.steps?.find((item) => item.id === requestedStep.value) ?? batch.value?.steps?.at(-1))
interface GridMatch { station_id: string; target: [number, number]; grid_point: [number, number] }
const gridMatches = computed<GridMatch[]>(() => {
  const output = step.value?.output
  return output && typeof output === 'object' && 'grid_matches' in output && Array.isArray(output.grid_matches)
    ? output.grid_matches : []
})
const trace = computed(() => lineage.value[0]?.trace_id)
const lineageAssets = computed(() => [...new Set(lineage.value.map((item) => item.dataset_id))]
  .flatMap((id) => catalog.value?.items.find((asset) => asset.id === id) ?? []))
const groups = computed(() => {
  const sections = new Map<string, Asset[]>()
  const term = search.value.trim().toLowerCase()
  for (const asset of catalog.value?.items ?? []) {
    if (term && ![asset.title, asset.source.name, asset.id, asset.group].some((text) => text.toLowerCase().includes(term))) continue
    const group = sections.get(asset.group) ?? []
    group.push(asset)
    sections.set(asset.group, group)
  }
  return [...sections]
})
const operations: Record<Operation, string> = {
  validate: '核验文件', clean: '重新清洗', import: '导入数据库', index: '重建向量索引', replay: '历史回放',
}
const toolNames: Record<ToolName, { name: string; description: string }> = {
  'event-filter': { name: '灾情清洗与去重', description: '按事件日期筛选，核对记录结构与坐标。' },
  'rain-filter': { name: '降水筛选与缺测处理', description: '按日期和区划取样，检查降水值，保留原有时间口径。' },
  'rain-summary': { name: '降水按站统计', description: '在筛选结果上计算有效记录的累计量、最大值和平均值。' },
  'station-check': { name: '站点坐标校验', description: '按区划选站，检查坐标值域与重复站点。' },
  'schema-check': { name: '案例结构校验', description: '逐条校验案例字段，并识别重复案例编号。' },
}
const reasonLabels: Record<string, string> = {
  kept: '保留', duplicate: '重复编号', missing: '缺测剔除', region: '区划不符',
  date: '日期不符', undated: '日期无法判定', invalid: '字段异常',
}
const toolParameter = computed<ToolParameters | undefined>(() => {
  const form = toolForm.value
  if (!current.value || !form.tool) return undefined
  const hasDate = !['station-check', 'schema-check'].includes(form.tool)
  const hasRegion = !['event-filter', 'schema-check'].includes(form.tool)
  return {
    version: current.value.version, tool: form.tool, source: form.source || null,
    date_from: hasDate ? form.dateFrom || null : null, date_to: hasDate ? form.dateTo || null : null,
    region_code: hasRegion ? form.region.trim() || null : null, missing: form.missing,
    deduplicate: form.tool === 'rain-summary' || form.deduplicate,
  }
})
const toolRecipe = computed(() => {
  const parameters = toolParameter.value
  if (!parameters) return []
  return (current.value?.tool_recipes?.[parameters.tool] ?? []).map((step) => ({
    ...step,
    functions: step.functions.filter((call) => call.condition === 'date'
      ? parameters.date_from || parameters.date_to : call.condition !== 'deduplicate' || parameters.deduplicate),
  }))
})
const selectedExample = computed(() => toolResult.value?.samples[sampleIndex.value])
const inputCount = computed(() => Object.values(toolResult.value?.counts ?? {}).reduce((sum, count) => sum + count, 0))
const parametersChanged = computed(() => toolResult.value && toolParameter.value
  && Object.entries(toolParameter.value).some(([key, value]) => toolResult.value?.parameters[key as keyof ToolParameters] !== value))
const stateNames = { queued: '排队中', running: '执行中', succeeded: '已完成', failed: '失败' }
const stepNames: Record<string, string> = {
  source: '登记原件', verify: '核对文件', transform: '执行清洗', quality: '质量校验', stage: '写入暂存',
  commit: '提交版本', embedding: '生成向量', 'index-commit': '提交索引', 'replay-query': '读取历史降水',
  'replay-frame': '选取峰值帧', 'replay-chain': '运行处置链', failure: '失败原因',
  'archive-source': '核对事件原件', 'archive-interpret': '匹配参考案例',
}
const stageNames: Record<string, string> = { perceive: '感知', assess: '研判', plan: '计划', execute: '执行', feedback: '反馈' }
const pending = computed(() => history.value?.jobs.some((item) => item.status === 'queued' || item.status === 'running'))
const versions = computed(() => history.value?.versions ?? [])
const indexAvailable = computed(() => !!catalog.value?.embedding_model && !!current.value?.active)
const runtimePath: Record<string, string> = {
  'site-profiles': '/api/v1/site-profiles', 'agent-memory': '/api/v1/memory/categories?q=预案',
  'precip-grid': '/api/v1/map/rain',
}
let catalogRequest: AbortController | undefined
let detailRequest: AbortController | undefined
let jobRequest: AbortController | undefined
let usageRequest: AbortController | undefined
let lineageRequest: AbortController | undefined
let toolRequest: AbortController | undefined
let exportRequest: AbortController | undefined
let timer: ReturnType<typeof setInterval>
let polling = false

function target(dataset: string, panel?: string, run?: string, focus?: string, traceId?: string) {
  const pinned = run && run === jobId.value && dataset === activeId.value ? linkedVersion.value : undefined
  const rain = pinned && hasRain.value ? Object.fromEntries(rainKeys.map(k => [k, route.query[k]])) : {}
  return { query: { dataset, panel, run, step: focus, trace: traceId, batch_version: pinned, origin_warning: pinned ? drillOrigin.value : undefined, ...rain } }
}

function select(asset: Asset): void {
  showMobileCatalog.value = false
  void router.push(target(asset.id))
}

function inspect(item: { id: string }, focus?: string): void {
  void router.push(target(activeId.value, 'runs', item.id, focus))
}

function goToPanel(panel?: string): void {
  showMobileCatalog.value = false
  void router.push({ query: { ...target(activeId.value, panel).query, version: requestedVersion.value } })
}

function url(raw?: string): string | undefined {
  return raw && /^https?:\/\//i.test(raw) ? raw : undefined
}

function stageTitle(id: string): string {
  return stepNames[id] ?? (id.startsWith('grid-') ? id.slice(5) + ' 年格网' : id)
}

function formatSize(bytes?: number): string {
  if (bytes === undefined) return '—'
  return bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + ' KB' : (bytes / 1024 / 1024).toFixed(1) + ' MB'
}

const json = (value: unknown) => typeof value === 'string' ? value : JSON.stringify(value, null, 2)
const batchTime = (value: string) => formatOperatingTime(value.replace(/\+00:00$/, 'Z'))

async function runPythonTool(): Promise<void> {
  const parameters = toolParameter.value
  if (!parameters || !canRunTool.value || runningTool.value) return
  const request = new AbortController()
  toolRequest = request
  runningTool.value = true
  toolError.value = ''
  try {
    const result = await datasetApi.runTool(activeId.value, parameters, request.signal)
    if (!request.signal.aborted) {
      toolResult.value = result
      sampleIndex.value = 0
    }
  } catch (cause) {
    if (!request.signal.aborted) toolError.value = datasetError(cause, '执行失败，请核对文件和处理参数。')
  } finally {
    if (toolRequest === request) runningTool.value = false
  }
}

async function downloadToolResult(): Promise<void> {
  const result = toolResult.value
  if (!result || exportingTool.value || parametersChanged.value) return
  const id = activeId.value
  const request = new AbortController()
  exportRequest = request
  exportingTool.value = true
  toolError.value = ''
  try {
    const blob = await datasetApi.exportTool(id, result.parameters, request.signal)
    if (request.signal.aborted) return
    const href = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = href
    anchor.download = id + '-' + result.parameters.tool + '.jsonl'
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(href), 1000)
  } catch (cause) {
    if (!request.signal.aborted) toolError.value = datasetError(cause, '导出失败，请重新运行工具后再试。')
  } finally {
    if (exportRequest === request) exportingTool.value = false
  }
}

async function refreshCatalog(): Promise<void> {
  if (catalogRequest) return
  const request = new AbortController()
  catalogRequest = request
  try {
    catalog.value = await datasetApi.catalog(request.signal)
    error.value = ''
  } catch (cause) {
    if (!request.signal.aborted) error.value = datasetError(cause, '暂时无法读取数据目录。')
  } finally {
    if (catalogRequest === request) catalogRequest = undefined
  }
}

async function refreshDetail(append = false, pollingUpdate = false): Promise<void> {
  const id = activeId.value
  if (!current.value || (append && !history.value?.next_before)) return
  detailRequest?.abort()
  const request = new AbortController()
  detailRequest = request
  try {
    const page = await datasetApi.detail(id, request.signal, append ? history.value?.next_before : undefined, requestedVersion.value)
    if (!request.signal.aborted) history.value = {
      ...page,
      next_before: pollingUpdate && history.value ? history.value.next_before : page.next_before,
      jobs: append ? [...history.value?.jobs ?? [], ...page.jobs] : pollingUpdate
        ? [...page.jobs, ...(history.value?.jobs ?? []).filter(job => !page.jobs.some(newer => newer.id === job.id))]
        : page.jobs,
    }
  } catch (cause) {
    if (!request.signal.aborted) error.value = datasetError(cause, '暂时无法读取处理批次。')
  }
}

async function refreshJob(): Promise<void> {
  jobRequest?.abort()
  if (!jobId.value || !current.value) return
  const request = new AbortController()
  jobRequest = request
  try {
    const result = await datasetApi.batch(activeId.value, jobId.value, request.signal)
    if (request.signal.aborted) return
    if (result.id !== jobId.value || (linkedVersion.value !== undefined &&
      (typeof linkedVersion.value !== 'string' || !linkedVersion.value || result.status !== 'succeeded' ||
        result.result?.version !== linkedVersion.value))) {
      batch.value = undefined
      error.value = '原批次编号或版本与处理回执不一致，请返回来源核对。'
      return
    }
    if (hasRain.value) {
      const q = route.query
      const params: Record<string, string> = { batch: jobId.value }
      const version = linkedVersion.value
      if (typeof version !== 'string' || drillOrigin.value !== undefined || !['precip-hourly', 'precip-grid', 'precip-daily'].includes(activeId.value))
        throw new Error('无法核对所选降水批次。')
      for (const key of rainKeys) {
        const value = q[key]
        if (value === undefined && ['rain_row', 'rain_column'].includes(key)) continue
        if (typeof value !== 'string' || !value) throw new Error('原始降水定位条件缺失。')
        params[key === 'rain_pin' ? 'fingerprint' : key.slice(5)] = value
      }
      const data = await datasetApi.rain(activeId.value, version, params, request.signal)
      if (request.signal.aborted) return
      if (data.fingerprint !== params.fingerprint || data.batch_id !== result.id || data.version !== version || data.dataset_id !== activeId.value)
        throw new Error('所选降水与原始批次不匹配。')
      rainEvidence.value = data
    }
    if (drillOrigin.value !== undefined) {
      const warning = drillOrigin.value
      const linked = typeof warning === 'string' && warning && activeId.value === 'nasa-glc'
        ? await datasetApi.lineage({ warning_id: warning }, request.signal) : undefined
      if (request.signal.aborted) return
      const event = linked?.links?.length === 1 ? linked.links[0] : undefined
      const source = event?.drill_source
      if (linked?.state !== 'ready' || !source || event?.warning_id !== warning ||
        source.batch_id !== result.id || source.version !== linkedVersion.value || result.operation !== 'clean') {
        pinnedSource.value = undefined
        batch.value = undefined
        error.value = '演练预警与原批次不匹配，请返回来源核对。'
        return
      }
      pinnedSource.value = source
    }
    batch.value = result
  } catch (cause) {
    if (!request.signal.aborted) {
      if (drillOrigin.value !== undefined || hasRain.value) {
        batch.value = undefined
        pinnedSource.value = undefined
        rainEvidence.value = undefined
      }
      error.value = datasetError(cause, '暂时无法读取步骤回执。')
    }
  }
}

function matchesLineage(item: Usage) {
  const query = lineageQuery.value
  if (!query) return true
  if (query.trace_id !== undefined) return item.trace_id === query.trace_id
  if (item.relation === 'chain') {
    return ledger.value?.links?.some(link => link.trace_id === item.trace_id
      && (!item.evidence?.event_id || item.evidence.event_id === link.event_id)
      && (query.warning_id ? link.warning_id === query.warning_id : !!query.task_id && link.task_unit_ids.includes(query.task_id))) ?? false
  }
  if (query.warning_id !== undefined) return item.evidence?.warning_id === query.warning_id
  const tasks = item.evidence?.task_unit_ids
  return Array.isArray(tasks) && tasks.includes(query.task_id)
}

async function refreshUsage(append = false): Promise<void> {
  if (!current.value || (current.value.research_only && !catalog.value?.research)) return
  usageRequest?.abort()
  const request = new AbortController()
  usageRequest = request
  try {
    const dataset = activeId.value
    const match = trace.value
    if (lineageQuery.value && (!match || !lineageLoaded.value)) return
    if (lineageQuery.value) {
      // The server has already disambiguated sibling events and task-level citations.
      usage.value = lineage.value.filter(row => row.dataset_id === dataset)
      usageBefore.value = undefined
      return
    }
    const page = await datasetApi.usage(dataset, request.signal, append ? usageBefore.value : undefined, match)
    if (!request.signal.aborted) {
      const items = page.items.filter(item => item.dataset_id === dataset && (!match || item.trace_id === match) && matchesLineage(item))
      usage.value = append ? [...usage.value, ...items] : items
      usageBefore.value = page.next_before
    }
  } catch (cause) {
    if (!request.signal.aborted) error.value = datasetError(cause, '暂时无法读取使用记录。')
  }
}

async function refreshLineage(): Promise<void> {
  lineageRequest?.abort()
  lineageLoaded.value = false
  lineageError.value = ''
  lineage.value = []
  ledger.value = undefined
  usageRequest?.abort()
  usage.value = []
  usageBefore.value = undefined
  selectedUsage.value = undefined
  const query = lineageQuery.value
  if (!query) return
  showMobileCatalog.value = false
  const request = new AbortController()
  lineageRequest = request
  try {
    const result = await datasetApi.lineage(query, request.signal)
    if (!request.signal.aborted) {
      if (result.state === 'unavailable') {
        lineageError.value = '数据使用台账暂不可查。'
        return
      }
      ledger.value = result
      const matches = result.items.filter(matchesLineage)
      lineage.value = matches.filter(row => row.trace_id === matches[0]?.trace_id)
        .sort((a, b) => Number(b.dataset_id === 'nasa-glc') - Number(a.dataset_id === 'nasa-glc'))
      lineageLoaded.value = true
    }
  } catch (cause) {
    if (!request.signal.aborted) lineageError.value = datasetError(cause, '暂时无法读取链路数据。')
  }
}

async function readRecords(append = false): Promise<void> {
  const id = current.value?.id
  const version = current.value?.active?.version
  if (!id || !version || paging.value) return
  const request = new AbortController()
  recordsRequest = request
  paging.value = true
  try {
    const page = await datasetApi.records(id, version, append ? recordAfter.value : undefined, request.signal)
    if (request.signal.aborted || activeId.value !== id || current.value?.active?.version !== version) return
    records.value = append ? [...records.value, ...page.items] : page.items
    recordAfter.value = page.next_after
    expandedRecords.value = true
  } catch (cause) {
    if (!request.signal.aborted && activeId.value === id) error.value = datasetError(cause, '暂时无法读取数据库样本。')
  } finally {
    if (recordsRequest === request) paging.value = false
  }
}

function chooseAction(action: Operation, retry?: Batch): void {
  operation.value = action
  cleaning.value = { years: retry?.parameters?.years ?? [...cleanYears.value], region: retry?.parameters?.region_code ?? '' }
  seatEntry.value = operatorSeat.value
  if (typeof crypto.randomUUID === 'function') {
    requestKey.value = crypto.randomUUID()
  } else {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
    requestKey.value = [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
  }
  taskError.value = ''
  eventId.value = retry?.parameters?.record_id ?? ''
  inputVersion.value = action === 'index' || action === 'replay'
    ? current.value?.active?.version ?? ''
    : action === 'import' ? retry?.input_version ?? versions.value[0]?.version ?? current.value?.version ?? '' : current.value?.version ?? ''
}

async function submit(): Promise<void> {
  const asset = current.value
  const action = operation.value
  if (!asset || !action || busy.value) return
  busy.value = true
  taskError.value = ''
  try {
    const seat = enforced.value ? operatorSeat.value : seatEntry.value.trim()
    if (seat && seat !== operatorSeat.value) {
      const profile = await lookupOperatorSeat(seat)
      if (!profile.active || (profile.role !== 'lead' && profile.role !== 'admin')) {
        taskError.value = '请选择在岗的值班长或管理员席位。'
        return
      }
      setOperatorSeat(seat)
    }
    const window = replay.value
    const result = await datasetApi.submit(asset.id, {
      operation: action, version: inputVersion.value, request_key: requestKey.value,
      ...(action === 'clean' && cleanYears.value.length ? {
        clean: { years: cleaning.value.years, region_code: cleaning.value.region.trim() || null },
      } : {}),
      ...(action === 'replay' ? { replay: asset.id === 'nasa-glc' ? { record_id: eventId.value } : {
        region_code: window.region_code.trim(),
        from_at: new Date(window.from_at + '+08:00').toISOString(),
        to_at: new Date(window.to_at + '+08:00').toISOString(),
      } } : {}),
    }, operatorKey.value, seat)
    if (asset.id !== activeId.value) return
    operation.value = undefined
    operatorKey.value = ''
    await refreshDetail()
    inspect(result)
  } catch (cause) {
    taskError.value = datasetError(cause, cause instanceof Error ? cause.message : '提交失败，请核对席位或处理版本。')
  } finally {
    busy.value = false
  }
}

function refreshAll(): void {
  if (lineageQuery.value) void refreshLineage()
  void refreshCatalog()
  void refreshDetail()
  if (jobId.value) void refreshJob()
  if (section.value === 'storage') void refreshUsage()
}

watch([activeId, () => current.value?.active?.version], () => {
  recordsRequest?.abort()
  paging.value = false
  records.value = []
  recordAfter.value = undefined
  expandedRecords.value = false
})
watch([activeId, requestedVersion], () => {
  detailRequest?.abort()
  usageRequest?.abort()
  error.value = ''
  taskError.value = ''
  operatorKey.value = ''
  history.value = undefined
  operation.value = undefined
  records.value = []
  expandedRecords.value = false
  usage.value = []
  selectedUsage.value = undefined
  void refreshDetail()
})
watch([activeId, () => current.value?.version], () => {
  toolRequest?.abort()
  exportRequest?.abort()
  runningTool.value = false
  exportingTool.value = false
  toolResult.value = undefined
  toolError.value = ''
  toolForm.value = { tool: tools.value[0], source: '', dateFrom: '', dateTo: '', region: '', missing: 'keep', deduplicate: true }
}, { immediate: true })
watch([activeId, jobId, linkedVersion, drillOrigin, rainKey], () => {
  rainEvidence.value = undefined
  pinnedSource.value = undefined
  batch.value = undefined
  void refreshJob()
})
watch([activeId, section, trace], () => {
  if (section.value === 'storage') void refreshUsage()
})
watch(lineageQuery, () => { void refreshLineage() }, { immediate: true })
onMounted(() => {
  showMobileCatalog.value = typeof route.query.dataset !== 'string' && !lineageQuery.value
  void refreshCatalog().then(() => {
    if (!history.value) void refreshDetail()
    if (jobId.value) void refreshJob()
    if (section.value === 'storage') void refreshUsage()
  })
  timer = setInterval(async () => {
    if (polling || document.visibilityState !== 'visible' || !(catalog.value?.receipts?.pending || pending.value || batch.value?.status === 'running' || batch.value?.status === 'queued')) return
    polling = true
    try {
      await Promise.all([refreshCatalog(), refreshDetail(false, true), refreshJob()])
    } finally {
      polling = false
    }
  }, 2200)
})
onBeforeUnmount(() => {
  auditRequest?.abort()
  clearInterval(timer)
  for (const request of [catalogRequest, detailRequest, jobRequest, usageRequest, lineageRequest, toolRequest, exportRequest, recordsRequest]) request?.abort()
})
</script>

<template>
  <section class="workbench">
    <DataWorkspaceHeader title="处理流水线" caption="选择 Python 工具和参数，运行处理并核对每一步的输入与结果。">
      <template #icon><DatabaseOutlined /></template>
      <template #actions>
        <span v-if="catalog" class="connection" :class="{ connected: catalog.storage === 'postgres' }">
          <i />{{ catalog.storage === 'postgres' ? 'PostgreSQL 已连接' : '内存模式' }}
        </span>
        <a-button class="refresh-action" aria-label="刷新目录与处理状态" @click="refreshAll"><ReloadOutlined /> 刷新</a-button>
      </template>
    </DataWorkspaceHeader>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div v-if="lineageAssets.length" v-glide class="data-workspace-panel lineage-strip">
      <strong><LinkOutlined /> 关联数据</strong>
      <RouterLink v-for="asset in lineageAssets" :key="asset.id" :to="{ query: { ...route.query, dataset: asset.id } }"
        :aria-current="activeId === asset.id ? 'page' : undefined">{{ asset.title }}</RouterLink>
    </div>
    <p v-else-if="lineageQuery && lineageError" class="notice danger" role="alert">{{ lineageError }} <button class="text-action" @click="refreshLineage">重试</button></p>
    <p v-else-if="lineageQuery && !lineageLoaded" class="notice" role="status">正在核对关联回执…</p>
    <div v-else-if="lineageQuery && lineageLoaded" class="notice">
      <template v-if="linkedEvent?.recorded_triggers?.length">
        <strong>原链路留有 {{ linkedEvent.recorded_triggers.length }} 条规则命中，缺少输入批次回执。</strong>
        <p>链路 {{ linkedEvent.trace_id }} · 事件 {{ linkedEvent.event_id }}</p>
        <p v-if="linkedEvent.workflow_receipt">原工作流 {{ linkedEvent.workflow_receipt.instance_id }} · v{{ linkedEvent.workflow_receipt.version }}</p>
        <details><summary>核对原始命中</summary>
          <p v-for="(hit, index) in linkedEvent.recorded_triggers" :key="index">{{ hit.rule_id }} · {{ hit.observed_at }}</p>
        </details>
      </template>
      <template v-else>这条链路暂无已保存的数据使用回执。</template>
    </div>
    <p v-if="ledger?.truncated" class="notice">本页仅显示部分回执，请按具体预警或任务编号查看。</p>
    <p v-if="catalog?.receipts?.pending || catalog?.receipts?.disk_error" class="notice danger" role="status">
      {{ catalog.receipts.pending }} 条使用回执待补写 · 累计失败 {{ catalog.receipts.failures }} 次，系统将自动重试。
      <strong v-if="catalog.receipts.disk_error">本地暂存不可用，请检查磁盘和目录权限。</strong>
    </p>
    <div v-if="catalog" class="desk" :class="{ directory: showMobileCatalog }">
      <aside class="data-workspace-panel catalog-pane" aria-label="数据目录列表">
        <header class="catalog-head">
          <h2>数据目录 <span>{{ catalog.items.length }}</span></h2>
          <label class="search"><SearchOutlined /><input v-model="search" placeholder="搜索数据集" aria-label="搜索数据集" /></label>
        </header>
        <div v-for="[group, items] in groups" :key="group" class="catalog-group">
          <h3>{{ group }}</h3>
          <button v-for="asset in items" :key="asset.id" type="button" class="asset-line"
            :aria-current="asset.id === activeId ? 'true' : undefined" @click="select(asset)">
            <span class="asset-icon"><component :is="asset.kind === 'runtime' ? ThunderboltOutlined : FileTextOutlined" /></span>
            <span class="asset-text"><strong>{{ asset.title }}</strong><small>{{ asset.source.name }}</small></span>
            <CheckCircleOutlined v-if="asset.active" class="success-icon" title="已入库" />
            <ArrowRightOutlined v-else class="asset-arrow" />
          </button>
        </div>
        <p v-if="!groups.length" class="empty">没有匹配的数据集。</p>
      </aside>
      <article v-if="current" class="data-workspace-panel asset-pane" aria-labelledby="asset-title">
        <button type="button" class="mobile-back" @click="showMobileCatalog = true"><ArrowLeftOutlined /> 数据目录</button>
        <header class="asset-hero">
          <div>
            <span class="eyebrow">{{ current.group }}<span v-if="current.research_only" class="pill warn">仅科研使用</span></span>
            <h2 id="asset-title">{{ current.title }}</h2>
            <p>{{ current.coverage }}</p>
          </div>
          <div v-if="current.files.length" class="version">
            <span>{{ history?.file_receipt ? '产物版本' : '登记版本' }}</span>
            <code :title="displayedVersion">{{ displayedVersion.slice(0, 10) }}</code>
          </div>
        </header>
        <nav v-glide:underline class="asset-tabs" aria-label="数据集明细">
          <button v-if="tools.length" type="button" :aria-current="section === 'tools' ? 'page' : undefined" @click="goToPanel('tools')"><ExperimentOutlined aria-hidden="true" /> 处理工具</button>
          <button type="button" :aria-current="section === 'source' ? 'page' : undefined" @click="goToPanel('source')"><FileTextOutlined aria-hidden="true" /> {{ ['case-rain', 'case-scene'].includes(current.kind) ? '来源与回执' : '来源' }}</button>
          <button v-if="!['case-rain', 'case-scene'].includes(current.kind)" type="button" :aria-current="section === 'runs' ? 'page' : undefined" @click="goToPanel('runs')"><ApartmentOutlined aria-hidden="true" /> 批次与步骤</button>
          <button type="button" :aria-current="section === 'storage' ? 'page' : undefined" @click="goToPanel('storage')"><DatabaseOutlined aria-hidden="true" /> 存储与使用</button>
        </nav>
        <div class="asset-body">
          <template v-if="section === 'tools'">
            <form class="subpanel tool-form" @submit.prevent="runPythonTool">
              <div class="tool-block-heading">
                <h3><ExperimentOutlined /> 选择处理工具</h3>
                <button type="button" class="text-action" @click="goToPanel('runs')">后台批次 <ArrowRightOutlined aria-hidden="true" /></button>
              </div>
              <p v-if="current.research_only && !catalog.research" class="notice">此数据的处理工具仅在科研环境开放。</p>
              <p v-else-if="!previewFiles.length" class="notice">当前没有可读取的登记产物。</p>
              <template v-else>
                <div v-glide class="tool-picks" role="group" aria-label="Python 处理工具">
                  <button v-for="name in tools" :key="name" type="button" :aria-pressed="toolForm.tool === name"
                    @click="toolForm.tool = name">
                    <strong>{{ toolNames[name].name }}</strong>
                    <span>{{ toolNames[name].description }}</span>
                  </button>
                </div>
                <fieldset class="tool-parameters" :disabled="runningTool">
                  <legend>配置输入与参数</legend>
                  <div class="tool-fields">
                    <label class="tool-file">输入文件
                      <select v-model="toolForm.source">
                        <option value="">全部登记产物（{{ previewFiles.length }} 份）</option>
                        <option v-for="file in previewFiles" :key="file.path" :value="file.path">{{ file.path.split('/').at(-1) }}</option>
                      </select>
                    </label>
                    <template v-if="!['station-check', 'schema-check'].includes(toolForm.tool ?? '')">
                      <label>开始日期 <input v-model="toolForm.dateFrom" type="date" :max="toolForm.dateTo || undefined" /></label>
                      <label>结束日期 <input v-model="toolForm.dateTo" type="date" :min="toolForm.dateFrom || undefined" /></label>
                    </template>
                    <label v-if="!['event-filter', 'schema-check'].includes(toolForm.tool ?? '')">区划代码
                      <input v-model="toolForm.region" maxlength="24" pattern="[0-9A-Z]{6,24}" placeholder="留空运行所有区划" />
                    </label>
                    <label v-if="toolForm.tool !== 'schema-check'">缺测策略
                      <select v-model="toolForm.missing"><option value="keep">保留缺测标记</option><option value="drop">筛除缺测记录</option></select>
                    </label>
                  </div>
                  <label v-if="toolForm.tool !== 'rain-summary'" class="tool-toggle">
                    <input v-model="toolForm.deduplicate" type="checkbox" /> 按记录编号去重
                  </label>
                  <p v-if="current.kind === 'daily'">逐日累计按北京时间 20:00 截止。</p>
                  <p v-if="current.kind === 'hourly'">日期按 UTC 筛选。每条有效数据为一小时累计。</p>
                </fieldset>
                <div class="actions">
                  <a-button type="primary" html-type="submit" :disabled="!canRunTool || !toolParameter" :loading="runningTool">
                    {{ toolForm.tool ? '运行' + toolNames[toolForm.tool].name : '运行处理工具' }}
                  </a-button>
                  <span class="meta">下载时用 <code>json.dumps()</code> 写出 JSONL</span>
                </div>
                <section v-if="toolRecipe.length" class="tool-methods" aria-label="本工具使用的库与函数">
                  <div class="tool-block-heading"><h4>本工具使用的库与函数</h4>
                    <span class="meta">按执行顺序</span>
                  </div>
                  <ol class="tool-method-grid">
                    <li v-for="entry in toolRecipe" :key="entry.id">
                      <strong>{{ entry.label }}</strong>
                      <div class="method-calls">
                        <span v-for="fn in entry.functions" :key="fn.library + ':' + fn.name">
                          <span>{{ fn.library }}</span><code>{{ fn.name }}{{ fn.name === 'set' ? '' : '()' }}</code>
                        </span>
                      </div>
                      <p>{{ entry.purpose }}</p>
                    </li>
                  </ol>
                </section>
              </template>
            </form>
            <p v-if="toolError" class="notice danger" role="alert">{{ toolError }}</p>
            <section v-if="toolResult" class="subpanel tool-results" aria-labelledby="tool-results-title">
              <header class="tool-block-heading">
                <div><h3 id="tool-results-title">运行结果</h3><p>{{ toolNames[toolResult.parameters.tool].name }} · {{ toolResult.duration_ms }} ms</p></div>
                <a-button :disabled="parametersChanged || !toolResult.produced" :loading="exportingTool" @click="downloadToolResult">
                  <DownloadOutlined aria-hidden="true" /> 下载结果
                </a-button>
              </header>
              <p v-if="parametersChanged" class="notice">参数已调整。运行后更新结果。</p>
              <div class="tool-counts" aria-live="polite">
                <div><span>输入记录</span><strong>{{ inputCount }}</strong></div>
                <div><span>保留记录</span><strong>{{ toolResult.counts.kept ?? 0 }}</strong></div>
                <div><span>排除记录</span><strong>{{ inputCount - (toolResult.counts.kept ?? 0) }}</strong></div>
                <div><span>输出行</span><strong>{{ toolResult.produced }}</strong></div>
              </div>
              <div class="tool-decisions">
                <span v-for="(count, reason) in toolResult.counts" v-show="reason !== 'kept'" :key="reason" class="pill">{{ reasonLabels[reason] ?? reason }} {{ count }}</span>
                <span v-if="toolResult.missing_kept" class="pill">保留缺测 {{ toolResult.missing_kept }}</span>
              </div>
              <ol class="tool-run-steps" aria-label="本次执行的 Python 步骤">
                <li v-for="entry in toolResult.steps" :key="entry.label">
                  <strong>{{ entry.label }}</strong>
                  <div class="method-calls">
                    <span v-for="fn in entry.functions" :key="fn.library + ':' + fn.name">
                      <span>{{ fn.library }}</span><code>{{ fn.name }}{{ fn.name === 'set' ? '' : '()' }}</code>
                    </span>
                  </div>
                  <span class="step-duration">{{ entry.duration_ms }} ms</span>
                </li>
              </ol>
              <div v-if="selectedExample" class="tool-example">
                <label>对比样本
                  <select v-model.number="sampleIndex">
                    <option v-for="(example, index) in toolResult.samples" :key="index" :value="index">
                      {{ reasonLabels[example.status] }} · {{ example.file.split('/').at(-1) }} · 记录 {{ example.row }}
                    </option>
                  </select>
                </label>
                <div class="payloads">
                  <div><h4>处理前</h4><pre>{{ json(selectedExample.input) }}</pre></div>
                  <div><h4>处理后</h4><pre v-if="selectedExample.output">{{ json(selectedExample.output) }}</pre>
                    <p v-else>{{ reasonLabels[selectedExample.status] }}<span v-if="selectedExample.reason"> · {{ selectedExample.reason }}</span></p>
                  </div>
                </div>
              </div>
              <div v-if="toolResult.parameters.tool === 'rain-summary' && toolResult.output_preview.length" class="summary-scroll" tabindex="0">
                <table class="summary-table">
                  <caption>按站点统计 · 有效记录，单位 mm</caption>
                  <thead><tr><th scope="col">站点</th><th scope="col">有效</th><th scope="col">缺测</th>
                    <th scope="col">合计</th><th scope="col">最大值</th><th scope="col">平均值</th></tr></thead>
                  <tbody><tr v-for="(row, idx) in toolResult.output_preview" :key="idx">
                    <th scope="row">{{ row.station_id }}</th><td>{{ row.valid }}</td><td>{{ row.missing }}</td>
                    <td>{{ row.sum_mm ?? '—' }}</td><td>{{ row.max_mm ?? '—' }}</td><td>{{ row.mean_mm ?? '—' }}</td>
                  </tr></tbody>
                </table>
              </div>
              <details v-else-if="toolResult.output_preview.length">
                <summary>查看最终产物样本（{{ toolResult.output_preview.length }} 行）</summary>
                <pre>{{ json(toolResult.output_preview) }}</pre>
              </details>
            </section>
          </template>
          <template v-else-if="section === 'source'">
            <div class="facts">
              <div><span>发布方</span><strong>{{ current.source.name }}</strong></div>
              <div><span>许可</span><a v-if="url(current.license.url)" :href="url(current.license.url)" target="_blank" rel="noopener">{{ current.license.id }} <LinkOutlined /></a><strong v-else>{{ current.license.id || '待核对' }}</strong></div>
              <div v-if="current.kind === 'case-rain'"><span>地图回放</span><strong :class="{ good: history?.file_receipt }">{{ history?.file_receipt ? '本地归档已发布' : '归档暂未就绪' }}</strong></div>
              <div v-else-if="current.kind === 'case-scene'"><span>场景</span><strong :class="{ good: history?.scene_receipt }">{{ history?.scene_receipt ? '三维产物已发布' : '等待三维产物' }}</strong></div>
              <div v-else><span>数据库</span><strong :class="{ good: current.active }">{{ current.active ? '已提交 · ' + current.active.rows_count.toLocaleString() + ' 条' : current.kind === 'runtime' ? '运行时数据' : '尚未导入' }}</strong></div>
            </div>
            <section v-if="history?.scene_receipt" class="subpanel" data-testid="scene-receipt">
              <h3>三维重建处理回执</h3>
              <p>版本 <code>{{ history.scene_receipt.version }}</code> · {{ formatOperatingTime(history.scene_receipt.executed_at) }}（UTC+8）</p>
              <RouterLink :to="{ name: 'atami-case', query: { version: history.scene_receipt.version } }">查看这个版本的三维场景 →</RouterLink>
              <ol class="tool-run-steps">
                <li v-for="item in history.scene_receipt.steps" :key="item.label">
                  <strong>{{ item.label }}</strong>
                  <details>
                    <summary>{{ item.tools.join(' · ') }}</summary>
                    <div class="payloads">
                      <div v-if="item.input_sample"><h4>输入</h4><pre>{{ json(item.input_sample) }}</pre></div>
                      <div v-if="item.output_sample"><h4>输出</h4><pre>{{ json(item.output_sample) }}</pre></div>
                    </div>
                  </details>
                  <span class="step-duration">{{ item.duration_ms }} ms</span>
                </li>
              </ol>
              <details>
                <summary>原件与校验和 · {{ history.scene_receipt.originals.length }} 项</summary>
                <div v-for="item in history.scene_receipt.originals" :key="item.file" class="file-row source-box">
                  <a v-if="url(item.source)" :href="url(item.source)" target="_blank" rel="noopener noreferrer">{{ item.file }} <LinkOutlined /></a>
                  <span v-else>{{ item.file }}</span>
                  <p>{{ item.license ?? '许可见上游目录' }}<template v-if="item.bytes"> · {{ item.bytes.toLocaleString() }} 字节</template>
                    <template v-if="url(item.catalog)"> · <a :href="url(item.catalog)" target="_blank" rel="noopener noreferrer">上游目录 <LinkOutlined /></a></template>
                  </p>
                  <code>{{ item.sha256 }}</code>
                </div>
              </details>
              <details v-if="history.scene_receipt.artifacts?.length">
                <summary>发布产物与校验和 · {{ history.scene_receipt.artifacts.length }} 项</summary>
                <div v-for="item in history.scene_receipt.artifacts" :key="item.path" class="file-row source-box">
                  <p>{{ item.path }} · {{ item.bytes.toLocaleString() }} 字节</p><code>{{ item.sha256 }}</code>
                </div>
              </details>
            </section>
            <section v-else-if="history?.file_receipt" class="subpanel" data-testid="file-receipt">
              <h3>同期降水处理回执</h3>
              <p>版本 <code>{{ history.file_receipt.version }}</code> · {{ formatOperatingTime(history.file_receipt.executed_at) }}（UTC+8）</p>
              <p>发布 {{ history.file_receipt.actual_frames }}/{{ history.file_receipt.expected_frames }} 帧 · 缺测 {{ history.file_receipt.missing }} · 无效读数 {{ history.file_receipt.rejected }}</p>
              <ol class="tool-run-steps">
                <li v-for="item in history.file_receipt.steps" :key="item.label">
                  <strong>{{ item.label }}</strong>
                  <details>
                    <summary>{{ item.functions.join(' · ') }}</summary>
                    <div class="payloads">
                      <div v-if="item.input_sample"><h4>输入</h4><pre>{{ json(item.input_sample) }}</pre></div>
                      <div v-if="item.output_sample"><h4>输出</h4><pre>{{ json(item.output_sample) }}</pre></div>
                    </div>
                  </details>
                  <span class="step-duration">{{ item.duration_ms }} ms</span>
                </li>
              </ol>
              <details>
                <summary>原件与校验和 · {{ history.file_receipt.originals.length }} 项</summary>
                <div v-for="item in history.file_receipt.originals" :key="item.file" class="file-row source-box">
                  <a v-if="url(item.source)" :href="url(item.source)" target="_blank" rel="noopener noreferrer">{{ item.file }} <LinkOutlined /></a>
                  <span v-else>{{ item.file }}</span><br /><code>{{ item.sha256 }}</code>
                </div>
              </details>
            </section>
            <p v-else-if="history?.file_reason" class="notice">{{ history.file_reason }}</p>
            <div v-if="url(current.source.landing_url) || current.source.citation" class="subpanel source-box">
              <a v-if="url(current.source.landing_url)" :href="url(current.source.landing_url)" target="_blank" rel="noopener"><LinkOutlined /> 打开原始数据来源</a>
              <p v-if="current.source.citation">{{ current.source.citation }}</p>
              <details v-if="current.source.original"><summary>上游文件登记</summary><pre>{{ json(current.source.original) }}</pre></details>
            </div>
            <div v-if="current.files.length" class="subpanel">
              <h3>登记文件</h3>
              <details v-for="file in current.files" :key="file.path" class="file-row">
                <summary><span class="file-name"><FileTextOutlined />{{ file.path.split('/').at(-1) }}</span><span>{{ file.present ? formatSize(file.bytes) : '缺文件' }}</span></summary>
                <dl><dt>路径</dt><dd>{{ file.path }}</dd><dt>SHA-256</dt><dd><code>{{ file.sha256 || '无' }}</code></dd><dt v-if="file.rows !== undefined">清单记录数</dt><dd v-if="file.rows !== undefined">{{ file.rows }}</dd></dl>
              </details>
              <details v-if="current.originals?.length">
                <summary>清洗所需的原件 · {{ current.originals.filter((item) => item.present).length }}/{{ current.originals.length }} 已就绪</summary>
                <pre>{{ current.originals.map((item) => (item.present ? '已就绪 ' : '缺原件 ') + item.path).join('\n') }}</pre>
              </details>
            </div>
            <div v-if="current.notes.length || current.recipe" class="subpanel">
              <h3>处理口径</h3>
              <code v-if="current.recipe" class="tool">{{ current.recipe }}</code>
              <p v-for="note in current.notes" :key="note">{{ note }}</p>
            </div>
            <div v-if="current.kind === 'runtime'" class="subpanel">
              <RouterLink v-if="current.id === 'telemetry' || current.id === 'drills'" :to="{ query: { view: 'live' } }">查看实时摄取批次 <ArrowRightOutlined /></RouterLink>
              <a v-if="runtimePath[current.id]" :href="runtimePath[current.id]" target="_blank" rel="noopener">打开该台账接口 <LinkOutlined /></a>
              <p v-if="current.id === 'telemetry'">实时处置链{{ catalog.runtime.live_chain ? '已启用' : '未启用' }} · 摄取源 {{ catalog.runtime.sources.join('、') || '未配置' }}</p>
              <p v-if="current.id === 'reports'">本次运行受理 {{ catalog.runtime.reports.submitted ?? 0 }} 条上报</p>
              <p v-if="current.id === 'drills'">模拟器{{ catalog.runtime.simulation ? '已启用' : '未启用' }}</p>
              <template v-if="current.id === 'agent-memory'">
                <p>存储驱动 {{ catalog.runtime.memory || '未装配' }}</p>
                <p v-for="(value, category) in catalog.runtime.memory_categories" :key="category">
                  {{ ({ episodic: '情景记忆', semantic: '语义索引', knowledge: '知识记忆' } as Record<string, string>)[category] || category }} · {{ value === 'connected' ? '可查询' : '未连接' }}
                </p>
              </template>
            </div>
          </template>
          <template v-else-if="section === 'runs'">
            <div class="actions">
              <a-button v-for="action in current.operations" :key="action" :type="action === 'import' ? 'primary' : 'default'"
                :disabled="!!pending || (action === 'index' && !indexAvailable) || (action === 'replay' && !current.active)"
                @click="chooseAction(action)">{{ operations[action] }}</a-button>
            </div>
            <p v-if="catalog.unavailable" class="notice">{{ catalog.unavailable }}</p>
            <p v-else-if="current.research_only && !catalog.research" class="notice">当前部署仅展示许可和登记信息。</p>
            <p v-else-if="pending" class="notice" role="status">任务正在后台运行，页面会自动更新。</p>
            <form v-if="operation" class="subpanel job-form" @submit.prevent="submit">
              <h3>{{ operations[operation] }}</h3>
              <label v-if="operation === 'import'">导入版本
                <select v-model="inputVersion"><option :value="current.version">登记文件 · {{ current.version.slice(0, 10) }}</option>
                  <option v-for="version in versions" :key="version.version" :value="version.version">{{ version.version.slice(0, 10) }} · 暂存 {{ version.rows_count }} 条</option>
                </select>
              </label>
              <fieldset v-if="operation === 'clean' && cleanYears.length" class="tool-parameters">
                <legend>选择原始 NetCDF</legend>
                <div class="year-picks">
                  <label v-for="year in cleanYears" :key="year"><input v-model="cleaning.years" type="checkbox" :value="year" /> {{ year }} 年</label>
                </div>
                <label v-if="current.kind === 'daily'">代表点
                  <select v-model="cleaning.region">
                    <option value="">全部登记代表点</option><option value="540121">巴宜 · 540121</option>
                    <option value="540221">定结 · 540221</option><option value="540321">八宿 · 540321</option>
                  </select>
                </label>
                <p v-if="current.kind === 'daily'"><code>xarray.open_dataset()</code> 读取格网，<code>numpy.abs()</code> 和
                  <code>numpy.ndarray.argmin()</code> 查找最近格点，
                  <code>xarray.DataArray.isel()</code> 取出逐日时间序列。</p>
                <p v-else><code>xarray.open_dataset()</code> 读取格网，<code>xarray.DataArray.sel()</code> 裁切吉隆窗口。</p>
              </fieldset>
              <template v-if="operation === 'replay' && current.id === 'nasa-glc'">
                <label>西藏事件档案
                  <select v-model="eventId" required>
                    <option disabled value="">请选择已核验的历史事件</option>
                    <option v-for="event in eventOptions" :key="event.record_id" :value="event.record_id">
                      {{ event.event_date }} · {{ event.hazard_type === 'landslide' ? '滑坡' : '泥石流' }} · {{ event.record_id }}
                    </option>
                  </select>
                </label>
                <p v-if="!eventOptions.length" class="notice">此入库版本缺少通过核验的西藏事件，请先核对数据清洗与导入回执。</p>
                <p v-else>核对 NASA 原件，按同灾种参考案例推演。只生成未发布草稿，不发送通知，不计入现场待办。</p>
              </template>
              <div v-else-if="operation === 'replay'" class="replay-fields">
                <label>区划代码 <input v-model="replay.region_code" required placeholder="如 540121" /></label>
                <label>开始时间（北京时间） <input v-model="replay.from_at" type="datetime-local" required /></label>
                <label>结束时间（北京时间） <input v-model="replay.to_at" type="datetime-local" required /></label>
              </div>
              <p v-if="operation === 'replay' && current.id !== 'nasa-glc'">按时段内的峰值观测帧运行处置链。回放仅生成预览，预警不会发布。</p>
              <label>值班席位 <input v-model="seatEntry" :readonly="enforced" :required="!catalog.strong_auth" maxlength="32"
                :placeholder="catalog.strong_auth ? '可由个人令牌确认身份' : '输入值班长或管理员席位编号'" /></label>
              <label v-if="catalog.strong_auth && !enforced">个人令牌 <input v-model="operatorKey" type="password" autocomplete="off" required /></label>
              <p v-if="taskError" class="notice danger" role="alert">{{ taskError }}</p>
              <div class="actions"><a-button type="primary" html-type="submit" :loading="busy"
                :disabled="operation === 'clean' && cleanYears.length > 0 && !cleaning.years.length">提交任务</a-button>
                <a-button :disabled="busy" @click="operation = undefined; operatorKey = ''">取消</a-button></div>
            </form>
            <div class="runs">
              <div class="subpanel run-list">
                <h3><HistoryOutlined /> 执行批次</h3>
                <button v-for="item in history?.jobs" :key="item.id" class="run-row" type="button"
                  :aria-current="jobId === item.id ? 'true' : undefined" @click="inspect(item)">
                  <span><strong>{{ operations[item.operation] }}</strong><small>{{ batchTime(item.created_at) }}</small></span>
                  <span class="pill" :class="item.status">{{ stateNames[item.status] }}</span>
                </button>
                <p v-if="history && !history.jobs.length" class="empty">无执行记录</p>
                <a-button v-if="history?.next_before" type="link" @click="refreshDetail(true)">读取更早批次</a-button>
              </div>
              <div class="subpanel run-inspector">
                <template v-if="batch">
                  <div class="inspector-head"><h3>{{ batch.operation === 'clean' ? '清洗回执' : operations[batch.operation] }}</h3><span class="pill" :class="batch.status">{{ stateNames[batch.status] }}</span></div>
                  <p class="meta">提交席位 {{ batch.requested_by }} · {{ batch.id.slice(0, 8) }}</p>
                  <p v-if="batch.error" class="notice danger">{{ batch.error }}</p>
                  <div v-if="batch.result?.archive" class="archive-summary">
                    <strong>历史推演 · 草稿未发布</strong>
                    <p>{{ batch.result.archive.event_date }} · {{ batch.result.archive.record_id }} · 案例建议 {{ batch.result.archive.suggested_level }} 级</p>
                    <p>依据案例适用等级推演，需人工复核。没有当年的实发预警或实测阈值依据。</p>
                    <RouterLink v-if="batch.result.trace?.warning_id" :to="{query:{warning:batch.result.trace.warning_id}}">
                      草稿 {{ batch.result.trace.warning_id }} · 查看证据 <ArrowRightOutlined />
                    </RouterLink>
                    <details v-if="batch.result.archive.tasks?.length">
                      <summary>{{ batch.result.archive.tasks.length }} 个推演任务</summary>
                      <RouterLink v-for="task in batch.result.archive.tasks" :key="task.task_unit_id" :to="{query:{task:task.task_unit_id}}">
                        {{ task.objective }} · {{ task.task_unit_id }} <ArrowRightOutlined />
                      </RouterLink>
                    </details>
                  </div>
                  <div v-if="batch.status === 'failed' && current.operations.includes(batch.operation)" class="actions">
                    <a-button size="small" @click="chooseAction(batch.operation, batch)">重新提交</a-button>
                  </div>
                  <section v-if="rainEvidence" ref="selectedSample" class="archive-summary event-sample" aria-label="所选降水原始读数">
                    <strong>{{ rainEvidence.aggregation === '1h' ? '小时累计 · UTC' : '日累计 · 北京时间 20 时截止' }}
                      · {{ rainEvidence.value === null ? '无法完整累计' : rainEvidence.value + ' mm' }}</strong>
                    <p>有效 {{ rainEvidence.valid }} 条 · 缺测 {{ rainEvidence.missing }} 条 · 无记录 {{ rainEvidence.absent }} 个时段</p>
                    <div class="rain-samples">
                      <article v-for="sample in rainEvidence.samples" :key="sample.record_id">
                        <span>{{ sample.record_id }}<template v-if="sample.latitude != null"> · {{ sample.latitude }}°N {{ sample.longitude }}°E</template></span>
                        <b>{{ sample.value === null ? '缺测' : sample.value + ' mm' }}</b>
                        <small>{{ sample.file }} · 第 {{ sample.ordinal }} 条</small>
                      </article>
                    </div>
                    <p>下方是整批处理回执，输入输出样本可能来自其他时段。</p>
                  </section>
                  <div v-if="batch.steps?.length" v-glide class="step-rail" aria-label="处理步骤">
                    <RouterLink v-for="item in batch.steps" :key="item.id" :to="target(current.id, 'runs', batch.id, item.id)"
                      :aria-current="item.id === step?.id ? 'step' : undefined">
                      <i :class="{ issue: item.errors.length > 0 }" />{{ stageTitle(item.id) }}
                    </RouterLink>
                  </div>
                  <p v-else class="empty">等待第一步回执。</p>
                  <div v-if="step" class="step-body">
                    <code class="tool">{{ step.tool }}</code>
                    <div class="metrics">
                      <span v-if="step.kept != null">保留 <b>{{ step.kept.toLocaleString() }}</b></span>
                      <span v-if="step.rejected != null">拒收 <b>{{ step.rejected.toLocaleString() }}</b></span>
                      <span>耗时 <b>{{ step.duration_ms }} ms</b></span>
                    </div>
                    <div v-if="gridMatches.length" class="grid-matches">
                      <h4>代表点与最近格点</h4>
                      <div v-for="match in gridMatches" :key="match.station_id">
                        <strong>{{ match.station_id }}</strong>
                        <code>{{ match.target.join(', ') }}</code>
                        <ArrowRightOutlined aria-hidden="true" />
                        <code>{{ match.grid_point.join(', ') }}</code>
                      </div>
                    </div>
                    <section v-if="pinnedSource" ref="selectedSample" class="archive-summary event-sample" aria-label="所选演练原件">
                      <strong>{{ pinnedSource.record_id }} · {{ pinnedSource.event_date }} · {{ pinnedSource.hazard_type === 'landslide' ? '滑坡' : '泥石流' }}</strong>
                      <p>原始 CSV 第 {{ pinnedSource.csv_record }} 条 · 质检通过</p>
                      <p>{{ pinnedSource.file }}</p>
                      <p>SHA-256 · {{ pinnedSource.sha256 }}</p>
                      <RouterLink :to="{ query: { warning: drillOrigin } }">返回演练证据 <ArrowRightOutlined /></RouterLink>
                    </section>
                    <p v-if="pinnedSource" class="meta">以下为整批处理的输入与结果样本，可能包含其他事件。</p>
                    <div class="payloads">
                      <div><h4>输入</h4><pre v-if="step.input != null">{{ json(step.input) }}</pre><p v-else>无输入样本</p></div>
                      <div><h4>结果</h4><pre v-if="step.output != null">{{ json(step.output) }}</pre><p v-else>无输出样本</p></div>
                    </div>
                    <div v-if="step.errors.length" class="notice danger"><strong>异常</strong><pre>{{ json(step.errors) }}</pre></div>
                  </div>
                  <div v-if="batch.status === 'succeeded'" class="actions">
                    <RouterLink :to="target(current.id, 'storage', undefined, undefined, batch.result?.trace?.trace_id)">查看存储与使用 <ArrowRightOutlined /></RouterLink>
                  </div>
                </template>
                <p v-else class="empty">{{ history?.jobs.length ? '选择批次，查看工具、输入、结果与异常。' : '提交任务后，执行步骤和回执将在这里显示。' }}</p>
              </div>
            </div>
          </template>
          <template v-else>
            <div v-if="lineageQuery" class="archive-summary">
              <section v-if="linkedEvent?.drill_source" class="drill-origin" aria-label="历史演练来源">
                <strong>历史资料演练 · 仅在演练库登记</strong>
                <p>{{ linkedEvent.drill_source.event_date }} · {{ linkedEvent.drill_source.record_id }} ·
                  {{ linkedEvent.drill_source.hazard_type === 'landslide' ? '滑坡' : '泥石流' }}</p>
                <p>案例建议 {{ linkedEvent.drill_source.suggested_level }} 级 · 未对外投递</p>
                <p>原始 CSV 第 {{ linkedEvent.drill_source.csv_record }} 条 ·
                  {{ linkedEvent.drill_source.quality === 'ok' ? '质检通过' : '待核实' }}</p>
                <details>
                  <summary>原件与处置编号</summary>
                  <p>{{ linkedEvent.drill_source.file }}</p>
                  <p>SHA-256 · {{ linkedEvent.drill_source.sha256 }}</p>
                  <p>演练预警 · {{ linkedEvent.warning_id }}</p>
                  <p>参考案例 · {{ linkedEvent.drill_source.case_ids.join('、') }}</p>
                  <p v-if="linkedEvent.workflow_receipt">工作流 · {{ linkedEvent.workflow_receipt.instance_id }}</p>
                </details>
              </section>
              <strong v-else-if="linkedEvent?.archive">历史推演 · 未发布 · {{ linkedEvent.archive.record_id }} · {{ linkedEvent.archive.event_date }}</strong>
              <strong v-else>原链路处理批次</strong>
              <p v-if="linkedEvent?.archive">案例建议 {{ linkedEvent.archive.suggested_level }} 级 · {{ linkedEvent.archive.notice }}</p>
              <p>{{ trace }} · {{ linkedEvent?.event_id }}</p>
              <template v-for="job in ledger?.batches" :key="job.batch_id">
                <RouterLink v-if="job.dataset_id === current.id && job.operation !== 'ingest'"
                  :to="{ query: { dataset: job.dataset_id, panel: 'runs', run: job.batch_id, batch_version: job.version,
                    origin_warning: linkedEvent?.drill_source?.batch_id === job.batch_id ? linkedEvent.warning_id : undefined,
                    step: linkedEvent?.drill_source?.batch_id === job.batch_id ? 'transform' : undefined } }">
                  {{ job.operation === 'clean' ? '查看清洗回执' : job.operation === 'import' ? '查看入库回执' : operations[job.operation] }} · {{ job.version }} · {{ job.batch_id }} <ArrowRightOutlined />
                </RouterLink>
              </template>
            </div>
            <div v-else class="storage-grid">
              <div class="subpanel"><h3><FileTextOutlined /> 文件产物</h3><p>{{ current.files.filter((f) => f.present).length }} 份文件可用</p><button class="text-action" type="button" @click="goToPanel('source')">查看登记文件</button></div>
              <div class="subpanel"><h3><DatabaseOutlined /> 数据库提交</h3><p>{{ current.active ? 'PostgreSQL / PostGIS · ' + current.active.rows_count.toLocaleString() + ' 条' : '尚无数据库提交' }}</p>
                <p v-if="current.active?.coverage?.from">{{ current.active.coverage.from }} 至 {{ current.active.coverage.to }}</p>
                <div v-if="current.active" class="actions"><RouterLink :to="target(current.id, 'runs', current.active.imported_by, 'commit')">查看提交回执</RouterLink>
                  <button class="text-action" type="button" :disabled="paging" @click="readRecords()">查询样本</button></div>
              </div>
              <div class="subpanel"><h3><SearchOutlined /> 向量索引</h3><p>{{ current.index_ready ? 'pgvector · ' + current.active?.model_id : current.index_reason || '结构化数据按字段查询' }}</p>
                <span v-if="current.index_ready && current.active?.model_id?.startsWith('hashing-')" class="pill warn">哈希嵌入降级</span>
                <RouterLink v-if="current.active?.indexed_by" :to="target(current.id, 'runs', current.active.indexed_by, 'index-commit')">查看索引回执</RouterLink>
              </div>
            </div>
            <div v-if="expandedRecords" class="subpanel">
              <h3>数据库样本</h3>
              <details v-for="(item, index) in records" :key="index" class="file-row"><summary>{{ item.record_id }}</summary><pre>{{ json(item) }}</pre></details>
              <p v-if="!records.length" class="empty">没有匹配记录。</p>
              <a-button v-if="recordAfter" size="small" :loading="paging" @click="readRecords(true)">读取下一页</a-button>
            </div>
            <div class="subpanel">
              <div class="inspector-head"><h3><ThunderboltOutlined /> 智能体使用记录</h3><button v-if="trace" class="text-action" type="button" @click="goToPanel('storage')">查看全部链路</button></div>
              <p v-if="!usage.length" class="empty">暂无使用回执。收到智能体答复或传递链路关联后会在这里记录。</p>
              <button v-for="item in usage" :key="item.id ?? item.trace_id + item.stage" class="usage-row" type="button"
                :aria-expanded="selectedUsage === item" @click="selectedUsage = selectedUsage === item ? undefined : item">
                <span><strong>{{ stageNames[item.stage] ?? item.stage }}</strong> · {{ item.agent || '平台' }}
                  <small>{{ item.evidence.record_id || item.trace_id }}</small></span>
                <span class="pill" :class="{ succeeded: (item.usage ?? item.outcome) === 'cited' }">{{ ({ cited: '任务已引用', answered: '已收到答复', linked: '仅关联', failed: '失败', platform: '平台处理' } as Record<string, string>)[item.usage ?? item.outcome] || '证据不足' }}</span>
              </button>
              <div v-if="selectedUsage" class="usage-detail">
                <div class="actions">
                  <RouterLink v-if="selectedUsage.batch_id && selectedUsage.version !== 'runtime' && selectedUsage.batch_status !== 'missing'" :to="target(current.id, 'runs', selectedUsage.batch_id)">查看关联批次 <ArrowRightOutlined /></RouterLink>
                  <RouterLink v-if="selectedUsage.batch_id && ['telemetry', 'drills'].includes(current.id) && selectedUsage.batch_status !== 'missing'"
                    :to="{ query: { view: 'live', batch: selectedUsage.batch_id } }">查看{{ current.id === 'drills' ? '演练' : '实时' }}批次 <ArrowRightOutlined /></RouterLink>
                  <button v-if="!selectedUsage.evidence.replay" class="text-action" type="button" :disabled="auditBusy"
                    @click="readAudit(selectedUsage.trace_id)">{{ auditBusy ? '读取中…' : '查看链路审计' }} <LinkOutlined /></button>
                </div>
                <pre>{{ json(selectedUsage.evidence) }}</pre>
                <pre v-if="auditText" aria-live="polite">{{ auditText }}</pre>
              </div>
              <a-button v-if="usageBefore" type="link" @click="refreshUsage(true)">读取更多使用记录</a-button>
            </div>
          </template>
        </div>
      </article>
      <p v-else-if="lineageQuery" class="data-workspace-panel empty">
        <span v-if="lineageAssets.length">所选数据集与此链路不匹配，请从关联数据中选择。</span>
        <RouterLink :to="{ name: 'data-processing' }">退出追溯并浏览目录</RouterLink>
      </p>
      <p v-else class="data-workspace-panel empty">找不到此数据集，请从目录选择数据。</p>
    </div>
    <p v-else-if="!error" class="empty">正在加载已登记的数据集…</p>
  </section>
</template>

<style scoped>
.workbench { --inner-edge: color-mix(in srgb, var(--aeg-color-text-secondary) 32%, transparent); display: grid; gap: 14px; min-width: 0; }
.workbench :is(h2, h3, h4, p) { margin: 0; }
.workbench button { font: inherit; }
.connection, .pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 9px; border-radius: 999px; background: var(--data-inset); color: var(--aeg-color-text-secondary); font-size: 12px; white-space: nowrap; }
.connection i, .step-rail i { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.connection.connected, .good, .success-icon, .succeeded { color: var(--aeg-color-status-success); }
.warn, .running, .queued { color: var(--aeg-color-status-warning); }
.failed, .danger { color: var(--aeg-color-status-danger); }
.desk { display: grid; grid-template-columns: 245px minmax(0, 1fr); gap: 15px; align-items: start; }
.catalog-pane, .asset-pane { min-width: 0; overflow: hidden; }
.catalog-pane { max-height: min(760px, 80dvh); overflow: auto; padding: 12px; scrollbar-width: thin; }
.catalog-head { display: grid; gap: 10px; padding: 4px 4px 10px; }
.catalog-head h2 { font-size: 17px; }
.catalog-head h2 span { margin-left: 8px; color: var(--aeg-color-text-secondary); font-size: 12px; }
.search { display: flex; gap: 8px; align-items: center; padding: 8px 9px; border: 1px solid var(--data-edge); border-radius: 10px; background: var(--data-inset); color: var(--aeg-color-text-secondary); }
.search input { background: transparent; border: 0; outline: none; color: var(--aeg-color-text); min-width: 0; width: 100%; }
.search:focus-within { border-color: var(--aeg-color-brand); }
.catalog-group { display: grid; gap: 3px; margin-bottom: 13px; }
.catalog-group h3 { padding: 5px 8px; font-size: 12px; font-weight: 600; color: var(--aeg-color-text-secondary); }
.asset-line, .run-row, .usage-row { border: 1px solid transparent; background: transparent; display: flex; width: 100%; align-items: center; gap: 9px; text-align: left; border-radius: 10px; padding: 8px; cursor: pointer; color: var(--aeg-color-text); }
.asset-line:hover, .run-row:hover, .usage-row:hover { background: var(--aeg-color-command-raised); }
.asset-line[aria-current], .run-row[aria-current], .usage-row[aria-expanded='true'] { border-color: color-mix(in srgb, var(--aeg-color-brand) 55%, transparent); background: color-mix(in srgb, var(--aeg-color-brand) 15%, var(--aeg-color-command-raised)); }
.asset-icon { display: grid; flex: 0 0 30px; height: 30px; place-items: center; border-radius: 9px; color: var(--aeg-color-brand); background: color-mix(in srgb, var(--aeg-color-brand) 15%, transparent); }
.asset-text { min-width: 0; flex: 1; }
.asset-text strong, .asset-text small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.asset-text strong { font-size: 13px; }
small, .asset-arrow, .meta, .empty { color: var(--aeg-color-text-secondary); }
.asset-text small, .run-row small, .usage-row small { display: block; margin-top: 2px; font-size: 11px; }
.mobile-back { display: none; }
.asset-hero { display: flex; justify-content: space-between; align-items: end; gap: 13px; padding: 22px 23px 19px; background: radial-gradient(ellipse at 95% 0%, color-mix(in srgb, var(--aeg-color-brand) 20%, transparent), transparent 68%); }
.asset-hero h2 { margin: 5px 0; font-size: clamp(22px, 2.2vw, 34px); font-weight: 740; letter-spacing: -.035em; line-height: 1.14; }
.asset-hero p, .eyebrow, .version span { color: var(--aeg-color-text-secondary); font-size: 13px; }
.eyebrow { display: flex; align-items: center; gap: 8px; font-weight: 650; }
.version { display: grid; justify-items: end; gap: 4px; white-space: nowrap; }
.version code { border: 1px solid var(--data-edge); border-radius: 7px; padding: 2px 7px; background: var(--data-inset); font-size: 12px; }
.asset-tabs { display: flex; gap: 5px; border-bottom: 1px solid var(--data-edge); padding: 0 18px; }
.asset-tabs button { border: 0; border-bottom: 2px solid transparent; display: inline-flex; align-items: center; justify-content: center; gap: 6px; border-radius: 8px 8px 0 0; min-height: 44px; padding: 8px 12px; background: transparent; color: var(--aeg-color-text-secondary); cursor: pointer; }
.asset-tabs button:hover, .asset-tabs [aria-current='page'] { color: var(--aeg-color-text); background: color-mix(in srgb, var(--aeg-color-brand) 9%, transparent); }
.asset-tabs:not([data-glide]) [aria-current='page'] { border-color: var(--aeg-color-brand); }
.asset-body { display: grid; gap: 12px; padding: 17px 18px 20px; }
.facts, .storage-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.facts > div, .subpanel { display: grid; min-width: 0; align-content: start; gap: 9px; background: color-mix(in srgb, var(--aeg-color-command-raised) 65%, var(--data-inset)); border: 1px solid var(--inner-edge); border-radius: 13px; padding: 13px; }
.facts span, .subpanel p, .file-row, .notice { font-size: 13px; }
.facts span, .subpanel p:not(.danger), .file-row summary > span:last-child { color: var(--aeg-color-text-secondary); }
.subpanel h3, .subpanel h4 { font-size: 14px; font-weight: 700; }
.subpanel h3 .anticon { color: var(--aeg-color-brand); margin-right: 3px; }
.source-box { overflow-wrap: anywhere; }
.file-row { border-bottom: 1px solid var(--inner-edge); padding: 8px 0; }
.file-row:last-child { border-bottom: 0; padding-bottom: 1px; }
.file-row summary { cursor: pointer; display: flex; align-items: center; gap: 8px; justify-content: space-between; overflow-wrap: anywhere; }
.file-name { display: flex; align-items: center; gap: 8px; min-width: 0; }
.file-row summary > span:last-child { flex-shrink: 0; }
.file-row dl { display: grid; grid-template-columns: 100px minmax(0, 1fr); margin: 8px 0 0; gap: 4px; }
.file-row dt { color: var(--aeg-color-text-secondary); }
.file-row dd { margin: 0; overflow-wrap: anywhere; }
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; }
.job-form label { display: grid; gap: 4px; color: var(--aeg-color-text-secondary); }
.job-form :is(input, select) { min-width: 0; color: var(--aeg-color-text); background: var(--data-inset); border: 1px solid var(--data-edge); border-radius: 8px; padding: 7px 8px; font: inherit; }
.tool-form, .tool-results { gap: 13px; }
.tool-block-heading { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.tool-block-heading > div { min-width: 0; }
.tool-picks { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(195px, 100%), 1fr)); gap: 8px; }
.tool-picks button {
  display: grid; gap: 4px; padding: 11px; border: 1px solid var(--inner-edge); border-radius: 9px;
  background: var(--data-inset); color: var(--aeg-color-text); text-align: left; cursor: pointer;
}
.tool-picks button[aria-pressed='true'] {
  border-color: var(--aeg-color-brand);
  background: color-mix(in srgb, var(--aeg-color-brand) 14%, var(--data-inset));
}
.tool-picks span, .tool-results header p { color: var(--aeg-color-text-secondary); font-size: 12px; }
.tool-parameters { display: grid; gap: 8px; min-width: 0; padding: 9px; border: 1px solid var(--inner-edge); border-radius: 9px; margin: 0; }
.tool-parameters legend { padding: 0 6px; font-size: 13px; font-weight: 650; color: var(--aeg-color-text); }
.tool-methods { display: grid; gap: 8px; }
.tool-methods h4 { font-size: 13px; }
.tool-method-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(230px, 100%), 1fr)); gap: 6px; list-style: none; margin: 0; padding: 0; }
.tool-method-grid li { display: grid; gap: 5px; min-width: 0; padding: 8px; border: 1px solid var(--inner-edge); border-radius: 8px; background: var(--aeg-color-overview-tile); }
.tool-method-grid li strong, .tool-method-grid li p { font-size: 12px; }
.method-calls { display: flex; min-width: 0; flex-wrap: wrap; gap: 4px 9px; align-items: start; }
.method-calls > span { display: inline-flex; flex-wrap: wrap; min-width: 0; gap: 2px 5px; align-items: baseline; }
.method-calls > span > span { color: var(--aeg-color-text-secondary); font-size: 11px; }
.method-calls code { color: var(--aeg-color-text); font-size: 11px; overflow-wrap: anywhere; }
.tool-fields { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.tool-fields label, .tool-example > label { min-width: 0; display: grid; gap: 4px; font-size: 12px; color: var(--aeg-color-text-secondary); }
.tool-fields :is(input, select), .tool-example select {
  width: 100%; min-height: 36px; min-width: 0; padding: 6px 8px; border: 1px solid var(--inner-edge);
  border-radius: 7px; background: var(--data-inset); color: var(--aeg-color-text); font: inherit;
}
.tool-toggle, .year-picks { display: flex; align-items: center; flex-wrap: wrap; gap: 7px 14px; }
.year-picks label { display: inline-flex; align-items: center; gap: 5px; }
.tool-counts { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; }
.tool-counts > div { display: grid; gap: 3px; padding: 8px; background: var(--data-inset); border-radius: 8px; }
.tool-counts span { font-size: 12px; color: var(--aeg-color-text-secondary); }
.tool-counts strong { font-size: 19px; font-variant-numeric: tabular-nums; }
.tool-decisions { display: flex; flex-wrap: wrap; gap: 5px; }
.tool-decisions:empty { display: none; }
.tool-run-steps { margin: 0; padding: 0; display: grid; gap: 4px; list-style: none; }
.tool-run-steps li {
  display: grid; grid-template-columns: minmax(80px, .3fr) minmax(0, 1fr) auto; gap: 8px;
  padding: 6px; border-bottom: 1px solid var(--inner-edge); font-size: 12px;
}
.tool-run-steps code { overflow-wrap: anywhere; }
.tool-run-steps .step-duration { white-space: nowrap; color: var(--aeg-color-text-secondary); }
.tool-example { display: grid; gap: 8px; }
.tool-results summary { cursor: pointer; }
.summary-scroll { overflow: auto; }
.summary-table { width: 100%; min-width: max-content; border-collapse: collapse; }
.summary-table caption { text-align: left; caption-side: top; color: var(--aeg-color-text-secondary); padding: 5px 0; }
.summary-table :is(th, td) { border-bottom: 1px solid var(--inner-edge); padding: 7px; text-align: left; }
.replay-fields { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.drill-origin { display: grid; gap: 6px; min-width: 0; }
.drill-origin p, .event-sample p { margin: 0; }
.event-sample { font-size: 13px; line-height: 1.55; }
.event-sample a { color: var(--aeg-color-overview-accent); }
.rain-samples { max-height: 15rem; overflow: auto; overscroll-behavior: contain; }
.rain-samples article { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 3px 10px; padding: 8px 0; border-top: 1px solid var(--aeg-color-border); }
.rain-samples b { color: var(--aeg-color-overview-accent); font-variant-numeric: tabular-nums; }
.rain-samples small { grid-column: 1 / -1; color: var(--aeg-color-text-secondary); }
.drill-origin summary { cursor: pointer; padding-block: 6px; }
.drill-origin details p { margin-top: 4px; font-size: 0.88em; }
.archive-summary { display: grid; gap: 8px; padding: 14px; border-radius: 14px; background: var(--data-inset); overflow-wrap: anywhere; }
.archive-summary p { margin: 0; color: var(--aeg-color-text-secondary); }
.archive-summary a { display: block; padding: 6px 0; }
.archive-summary summary { cursor: pointer; padding-block: 6px; }
.notice { border: 1px solid var(--data-edge); background: var(--data-inset); padding: 9px 12px; border-radius: 9px; }
.notice.danger { border-color: color-mix(in srgb, currentColor 35%, transparent); }
.runs { display: grid; grid-template-columns: minmax(154px, .36fr) minmax(0, 1fr); gap: 10px; align-items: start; }
.run-row, .usage-row, .inspector-head { justify-content: space-between; }
.run-row { padding: 7px; }
.run-list { max-height: 570px; overflow: auto; scrollbar-width: thin; }
.inspector-head, .metrics, .step-rail { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.step-rail { padding: 9px 0; border-block: 1px solid var(--data-edge); }
.step-rail a { display: inline-flex; align-items: center; gap: 6px; color: var(--aeg-color-text-secondary); border-radius: 6px; padding: 5px 7px; }
.step-rail a[aria-current] { color: var(--aeg-color-text); background: color-mix(in srgb, var(--aeg-color-brand) 17%, var(--data-inset)); }
.step-rail i { background: var(--aeg-color-brand); }
.step-rail i.issue { background: var(--aeg-color-status-danger); }
.step-body { display: grid; gap: 9px; min-width: 0; }
.tool { color: var(--aeg-color-text); overflow-wrap: anywhere; display: block; }
.metrics { color: var(--aeg-color-text-secondary); font-size: 12px; gap: 12px; }
.metrics b { color: var(--aeg-color-text); }
.grid-matches { display: grid; gap: 5px; padding: 9px; border: 1px solid var(--inner-edge); border-radius: 8px; }
.grid-matches > div { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 10px; font-size: 12px; }
.grid-matches code { color: var(--aeg-color-text-secondary); }
.grid-matches strong { min-width: 95px; }
.payloads { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.payloads > div { min-width: 0; display: grid; align-content: start; gap: 6px; }
pre { min-width: 0; max-height: 232px; overflow: auto; margin: 0; padding: 9px 10px; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--data-inset); border-radius: 8px; font-size: 12px; line-height: 1.5; }
.empty { padding: 12px 6px; font-size: 13px; }
.usage-row { background: var(--data-inset); }
.usage-row small { overflow-wrap: anywhere; }
.usage-detail { display: grid; gap: 8px; }
.text-action, .mobile-back { border: 0; padding: 0; color: var(--aeg-color-brand-hover); background: transparent; cursor: pointer; justify-self: start; }
.lineage-strip { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 10px 13px; }
.lineage-strip a { padding: 4px 10px; border-radius: 8px; background: var(--data-inset); color: var(--aeg-color-text-secondary); }
.lineage-strip a[aria-current] { color: var(--aeg-color-text); background: color-mix(in srgb, var(--aeg-color-brand) 18%, var(--data-inset)); }
@media (max-width: 900px) {
  .desk { grid-template-columns: 198px minmax(0, 1fr); gap: 10px; }
  .catalog-pane { padding: 8px; }
  .runs { grid-template-columns: minmax(0, 1fr); }
  .run-list { max-height: 240px; }
}
@media (max-width: 620px) {
  .workbench { gap: 10px; }
  .desk { display: block; }
  .catalog-pane { display: none; max-height: none; }
  .directory .catalog-pane { display: block; }
  .directory .asset-pane { display: none; }
  .asset-line { min-height: 51px; }
  .mobile-back { display: inline-flex; align-items: center; gap: 7px; min-height: 44px; margin-left: 13px; }
  .asset-hero { padding: 9px 13px 13px; align-items: start; }
  .asset-body { padding: 11px; }
  .asset-tabs { padding: 0 6px; gap: 2px; overflow-x: auto; }
  .asset-tabs button { flex: 1 0 auto; min-width: 44px; padding-inline: 3px; white-space: nowrap; font-size: 13px; }
  .asset-tabs button .anticon { display: none; }
  .tool-fields { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .tool-fields .tool-file { grid-column: 1 / -1; }
  .tool-method-grid { grid-template-columns: 1fr; }
  .facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .facts > div:last-child { grid-column: 1 / -1; }
  .storage-grid, .replay-fields, .payloads { grid-template-columns: minmax(0, 1fr); }
  .subpanel, .facts > div { padding: 10px; }
  .step-rail a { min-height: 36px; }
}
@media (max-width: 370px) {
  .asset-hero { flex-direction: column; gap: 8px; }
  .version { display: flex; align-items: center; gap: 8px; }
}
</style>

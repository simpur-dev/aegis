<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
import { computed, nextTick, ref, toRef, useId } from 'vue'
import { RouterLink } from 'vue-router'
import { hasPlanSteps, type ResultFrame } from '@/api/assistant'
import { HAZARD_LABELS, RISK_LABELS, type HazardType, type RiskLevel } from '@/api/types'
import { revealInChat } from '@/composables/useConversationModel'
import { compactWarningTitle } from './assistantContext'
import ResearchReceipt from './ResearchReceipt.vue'
import { formatOperatingTime } from '@/utils/clock'

const props = defineProps<{ frame: ResultFrame; caption?: string }>()
const emit = defineEmits<{ ask: [question: string]; tasks: [warningId: string]; navigate: [] }>()
type Item = Record<string, unknown>
type Line = {
  name: string
  detail: string
  category?: string
  tone?: 'success' | 'warning' | 'muted' | 'red' | 'blue' | 'yellow'
  question?: string
  taskWarning?: string
  stamp?: string
  link?: { label: string; path: string; query?: Record<string, string>; hash?: string }
}
const frame = toRef(props, 'frame')
const page = ref(0)
const resultRows = ref<HTMLOListElement | null>(null)
async function changePage(delta: number) {
  page.value += delta
  await nextTick()
  revealInChat(resultRows.value, true)
}
const pending = computed(() => frame.value?.action === 'warning.pending')
const pageSize = computed(() => pending.value ? 5 : 3)
const status: Record<string, string> = {
  draft: '未发布', released: '已发布', delivered: '已送达', partial: '部分送达', failed: '送达失败', revoked: '已撤销',
}
const metricLabels: Record<string, string> = {
  assistant_reply_ms: '助手回复', llm_call_ms: '模型调用', collab_txn: '协同事务',
  stage_perceive_ms: '感知', stage_assess_ms: '研判', stage_plan_ms: '决策', stage_execute_ms: '执行',
  stage_feedback_ms: '反馈', warning_generation_ms: '预警生成', warning_reach_ms: '预警触达',
  ingest_end_to_end_seconds: '数据接入', ingest_store_ms: '观测入库', ingest_publish_ms: '发布到总线',
  ingest_store_to_query_ms: '入库到查询', report_intake_seconds: '人工上报', mcp_tool_ms: '工具调用',
  sync_agent_to_gateway_ms: '智能体同步',
}
const text = (v: unknown) => typeof v === 'string' || typeof v === 'number' ? String(v) : ''
const isItem = (v: unknown): v is Item => v !== null && typeof v === 'object' && !Array.isArray(v)
const evidence = computed(() => isItem(frame.value?.evidence) ? frame.value.evidence : null)
const duty = computed(() => isItem(frame.value.duty_check) ? frame.value.duty_check : null)
const list = (value: unknown): Item[] => Array.isArray(value) ? value.filter(isItem) : []
const taskLabels: Record<string, string> = { pending: '待认领', claimed: '已认领', in_progress: '进行中', acked: '已确认，待关闭' }
const stages = computed(() => Array.isArray(evidence.value?.stages) ? evidence.value.stages.filter(isItem) : [])
const comparisons = computed(() => Array.isArray(evidence.value?.comparisons) ? evidence.value.comparisons.filter(isItem) : [])
const reviews = computed(() => Array.isArray(evidence.value?.reviews) ? evidence.value.reviews.map(text).filter(Boolean) : [])
const operators: Record<string, string> = { '>=': '≥', '<=': '≤', '==': '=', '!=': '≠', '<': '<', '>': '>' }
const stageInfoId = useId()
const stageInfo = ref<HTMLElement | null>(null)
const activeStage = ref(-1)
const stageDetail = computed(() => stages.value[activeStage.value])
const stageNote = computed(() => text(stageDetail.value?.note).replace(/双盲 parallel\/agreed(?:（两遍一致）)?/, '双盲并行复核一致'))

async function toggleStage(index: number) {
  activeStage.value = activeStage.value === index ? -1 : index
  if (activeStage.value < 0) return
  await nextTick()
  revealInChat(stageInfo.value)
}

function revealDetails(event: Event) {
  const section = event.currentTarget as HTMLDetailsElement
  if (section.open) revealInChat(section)
}

const moreRules = ref(false)
const suggestedPlan = computed(() => {
  const code = text(frame.value?.hazard_type)
  return code !== 'unknown' && Object.hasOwn(HAZARD_LABELS, code) ? HAZARD_LABELS[code as HazardType] : ''
})
const receipts = computed(() => Array.isArray(evidence.value?.receipts) ? evidence.value.receipts.filter(isItem) : [])
const plan = computed(() => {
  const f = frame.value
  if (!hasPlanSteps(f)) return null
  const cases = Array.isArray(f.cases) ? f.cases.filter(isItem) : []
  return {
    steps: f.steps,
    cases: cases.filter(row => !row.degraded),
    degraded: !!f.degraded || cases.some(row => row.degraded),
  }
})
const roleLabels: Record<string, string> = {
  field_inspector: '现场巡查员', human_commander: '指挥员', monitor_officer: '监测员',
  broadcaster: '信息发布员', agent: '智能体', platform: '平台',
}
const sla = (value: unknown) => typeof value !== 'number' ? '' :
  value > 0 && value % 60 === 0 ? value / 60 + ' 分钟' : value + ' 秒'
const sources: Record<string, string> = { in_memory: '内存案例库', pgvector: 'pgvector', hybrid: '混合检索' }
const prerequisites = (row: Item) => Array.isArray(row.required_prerequisites)
  ? row.required_prerequisites.map(text).filter(Boolean).join('、') : ''
const channels: Record<string, string> = { sms: '短信', beidou: '北斗', broadcast: '广播', wechat: '微信' }
const delivery: Record<string, string> = { delivered: '已送达', retried: '重试送达', pending: '待回执', failed: '失败' }
const duration = (ms: unknown) => typeof ms !== 'number' ? '无读数' :
  ms >= 1000 ? Number((ms / 1000).toFixed(2)) + ' 秒' : Number(ms.toFixed(2)) + ' ms'
const date = (v: unknown) => text(v) && formatOperatingTime(text(v))
function warningTime(row: Item) {
  if (row.revoked_at) return '撤销于 ' + date(row.revoked_at)
  if (row.released_at) return '发布于 ' + date(row.released_at)
  return row.generated_at ? '生成于 ' + date(row.generated_at) : ''
}
const join = (...parts: unknown[]) => parts.map(text).filter(Boolean).join(' · ')
const hazard = (v: unknown) => HAZARD_LABELS[text(v) as HazardType] || text(v)
const scope = (item: Item) => item.scope === 'drill' ? '演练' : item.scope === 'replay' ? '历史回放'
  : item.scope === 'field' ? '现场' : '来源待核实'
const lineage = (key: string, id: string) => id ? { label: '数据溯源', path: '/data-processing', query: { [key]: id } } : undefined
const handling = (id: string) => id ? { label: '处置详情', path: '/warnings', query: { warning: id }, hash: '#handling' } : undefined

function resultLine(action: string, row: Item): Line | undefined {
  const warning = text(row.warning_id)
  const trace = text(row.trace_id)
  const task = text(row.task_unit_id)
  const region = text(row.region_code)
  switch (action) {
    case 'warning.pending':
    case 'warning.list':
      return {
        name: compactWarningTitle(text(row.title_zh), region) || warning,
        taskWarning: /^wrn_[0-9a-f]{6,24}$/.test(warning) ? warning : undefined,
        stamp: action === 'warning.pending' ? date(row.created_at) : warningTime(row),
        detail: join(scope(row),
          action === 'warning.pending' ? row.status === 'escalated' ? '已升级' : '待确认' : status[text(row.status)],
          Array.isArray(row.region_codes) ? row.region_codes.map(text).join('、') : region),
        category: RISK_LABELS[Number(row.risk_level) as RiskLevel],
        tone: row.scope === 'drill' || row.scope === 'replay' ? 'muted' : (['muted', 'red', 'warning', 'yellow', 'blue', 'muted'] as const)[Number(row.risk_level)],
        question: warning && '解释预警 ' + warning,
        link: frame.value.evidence_requested || row.scope === 'replay' ? lineage('warning', warning) : handling(warning),
      }
    case 'chain.list': {
      const risk = isItem(row.risk) ? row.risk : {}
      return {
        name: join(hazard(risk.hazard_type), risk.region_code) || trace,
        detail: join(scope(row), date(row.finished_at), trace),
        category: row.ok === false ? '失败' : Array.isArray(row.degradations) && row.degradations.length ? '有降级' : row.ok ? '成功' : '',
        tone: row.ok === true && !(Array.isArray(row.degradations) && row.degradations.length) ? 'success' : 'warning',
        question: trace && '解释链路 ' + trace, link: lineage('trace', trace),
      }
    }
    case 'task.list':
    case 'task.get':
      return {
        name: text(row.objective) || task, detail: join(scope(row), region, date(row.created_at), text(row.sla_seconds) && '时限 ' + text(row.sla_seconds) + ' 秒'),
        question: action === 'task.list' && task ? '查看任务单元 ' + task + ' 的详情' : undefined,
        link: lineage('task', task),
      }
    case 'station.list': {
      const station = text(row.station_id)
      return {
        name: text(row.name_zh) || station, detail: join(region, row.name_zh && station,
          row.lon == null || row.lat == null ? '未定位' : '已定位'),
        link: station ? { label: '查看站点', path: '/dashboard', query: { station, region } } : undefined,
      }
    }
    case 'agent.list': {
      const healthy = row.healthy === true
      return {
        name: text(row.agent_id), category: healthy ? '在线' : row.healthy === false ? '离线' : '状态未知',
        tone: healthy ? 'success' : 'muted',
        detail: join(row.inflight != null && '执行中 ' + text(row.inflight), row.served != null && '已服务 ' + text(row.served),
          row.failed != null && '失败 ' + text(row.failed)),
      }
    }
  }
  return undefined
}

function receiptLine(row: Item): Line[] {
  const batch = text(row.batch_id)
  const version = text(row.version)
  if (row.run_id) {
    const run = text(row.run_id)
    const fingerprint = text(row.fingerprint)
    const input = text(row.input_index)
    if (!/^run_[a-f0-9]{16}$/.test(run) || !/^register_[a-f0-9]{32}$/.test(batch) ||
        !/^[a-f0-9]{64}$/.test(version) || !/^[a-f0-9]{64}$/.test(fingerprint) || !/^\d{1,6}$/.test(input)) return []
    return [{
      name: text(row.file), category: '第 ' + text(row.side) + ' 项',
      detail: join(row.change, row.step, run),
      link: { label: row.step === 'literature.retrieve' ? '定位引用' : '核对输入', path: '/data-processing', query: {
        research_run: run, research_batch: batch, research_version: version,
        research_input: input, research_fingerprint: fingerprint,
      } },
    }]
  }
  const steps = Array.isArray(row.steps) ? row.steps.filter(isItem) : []
  const dataset = text(row.dataset_id)
  if (row.operation === 'ingest' && version === 'runtime' && batch && ['drills', 'telemetry'].includes(dataset)) {
    return [{ name: dataset === 'drills' ? '演练批次' : '遥测批次', detail: batch,
      link: {label: '核对采集', path:'/data-processing', query: {view: 'live', batch}} }]
  }
  if (!steps.length || !/^[a-z0-9][a-z0-9_-]*$/i.test(dataset) || !/^[a-f0-9-]{36}$/.test(batch) || !version) return []
  const operations: Record<string, string> = { clean: '清洗', import: '导入', replay: '回放', index: '索引' }
  const source = dataset === 'nasa-glc' && row.operation === 'clean' && /^wrn_[a-f0-9]{6,24}$/.test(text(row.origin_warning))
    ? { origin_warning: text(row.origin_warning), step: 'transform' } : undefined
  return [{
    name: dataset + ' · ' + (operations[text(row.operation)] || '处理'),
    category: steps.length + ' 步', detail: join((source ? steps.find(s => s.id === 'transform') : steps[0])?.tool, '批次 ' + batch.slice(0, 8)),
    link: { label: source ? '核对演练原件' : '查看批次', path: '/data-processing', query: { dataset, panel: 'runs', run: batch, batch_version: version, ...source } },
  }]
}

function rainLine(rain: Item): Line[] {
  const dataset = text(rain.dataset_id)
  const pin = text(rain.fingerprint)
  const version = text(rain.version)
  const run = text(rain.batch_id)
  const w = rain.window
  if (!isItem(w) || w.dataset !== dataset || !['precip-hourly', 'precip-grid', 'precip-daily'].includes(dataset) ||
    !/^[a-f0-9]{64}$/.test(pin) || !/^[a-f0-9]{20,24}$/.test(version) || !/^[a-f0-9-]{36}$/.test(run)) return []
  const query: Record<string, string> = {
    dataset, panel: 'runs', run, step: 'quality', batch_version: version, rain_pin: pin,
    rain_end: text(w.end), rain_count: text(w.count), rain_region: text(w.region),
  }
  if (dataset === 'precip-grid') Object.assign(query, { rain_row: text(w.row), rain_column: text(w.column) })
  const samples = list(rain.samples)
  return [{
    name: dataset === 'precip-grid' ? '吉隆格点日降水' : dataset === 'precip-hourly' ? '县域小时降水' : '县域日降水',
    detail: join(text(samples[0]?.file).split('/').at(-1), '批次 ' + run.slice(0, 8)),
    category: rain.state === 'ok' ? text(rain.value) + ' mm' : rain.state === 'missing' ? '有缺测' : '时段不全',
    tone: rain.state === 'ok' ? 'blue' : 'warning',
    link: { label: '核对原始读数', path: '/data-processing', query },
  }]
}

const lines = computed<Line[]>(() => {
  const f = frame.value
  if (!f) return []
  if (f.action === 'station.list' && isItem(f.rain)) return rainLine(f.rain)
  if (f.action === 'evidence.inspect' && Array.isArray(f.receipts)) return f.receipts.filter(isItem).flatMap(receiptLine)
  if (f.action === 'station.list' && Array.isArray(f.references) && Array.isArray(f.items) && !f.items.length) {
    return f.references.filter(isItem).map(row => ({
      name: text(row.name_zh) || text(row.record_id), detail: join('历史代理点', row.region_code, row.record_id),
      link: { label: '查看来源', path: '/data-processing', query: { dataset: 'stations', panel: 'source' } },
    }))
  }
  if (f.action === 'metric.report' && isItem(f.metrics)) {
    return Object.entries(f.metrics).flatMap(([key, metric]): Line[] => {
      if (!isItem(metric) || metric.count == null) return []
      const p95 = typeof metric.p95 === 'number' ? Number(metric.p95.toFixed(2)) + ' ' + text(metric.unit) : '暂无'
      return [{ name: metricLabels[key] || key, detail: join(text(metric.count) + ' 个样本', metric.breaches != null && '超时 ' + text(metric.breaches) + ' 次'),
        category: 'P95 ' + p95, tone: Number(metric.breaches) > 0 ? 'warning' : 'muted' }]
    })
  }
  const items = f.action === 'agent.list' && isItem(f.agents) ? f.agents.items
    : f.action === 'task.get' ? [f.task] : f.items
  if (!Array.isArray(items)) return []
  return items.filter(isItem).map(row => resultLine(f.action, row)).filter((v): v is Line => !!v?.name)
})
const links = computed(() => {
  const f = frame.value
  if (!f || f.found === false) return []
  if (f.scope === 'replay' && f.action !== 'task.get') {
    const trace = text(f.trace_id)
    if (f.action === 'warning.explain' && text(f.warning_id)) {
      return [{ label: '数据溯源', path: '/data-processing', query: { trace, warning: text(f.warning_id) } }]
    }
    return [lineage('trace', trace)]
  }
  if (f.action === 'warning.explain') return [handling(text(f.warning_id)), lineage('warning', text(f.warning_id))]
  if (f.action === 'chain.explain') return [lineage('trace', text(f.trace_id)), handling(text(f.warning_id))]
  if (f.action === 'history.query' && text(f.region_code)) return [{ label: '查看区域', path: '/dashboard', query: { region: text(f.region_code) } }]
  if (f.action === 'metric.report') return [{ label: '完整量测', path: '/metrics' }]
  return []
})
const taskWarning = computed(() => {
  const f = frame.value
  if (!f || f.scope === 'replay' || f.found === false || (f.action !== 'warning.explain' && f.action !== 'chain.explain')) return ''
  const warningId = text(f.warning_id)
  return /^wrn_[0-9a-f]{6,24}$/.test(warningId) ? warningId : ''
})
const visible = computed(() => lines.value.slice(page.value * pageSize.value, (page.value + 1) * pageSize.value))
</script>

<template>
  <section v-if="lines.length || links.some(Boolean) || evidence || plan || frame.action === 'research.query'"
    class="result" data-testid="assistant-result" :aria-label="caption || '查询结果'" :data-action="frame.action">
    <h4 v-if="caption" class="result__heading">{{ caption }}</h4>
    <ResearchReceipt v-if="frame.action === 'research.query'" :rows="frame.research_runs" :comparison="frame.comparison"
      @navigate="emit('navigate')" @ask="emit('ask', $event)" />
    <section v-if="duty" class="duty-status" aria-label="核对关联任务">
      <strong>关联任务</strong>
      <p>{{ duty.summary }}</p>
      <details v-if="list(duty.tasks).length">
        <summary>查看未结状态</summary>
        <button v-for="task in list(duty.tasks)" :key="text(task.task_unit_id)" type="button"
          @click="emit('ask', '查询任务 ' + text(task.task_unit_id))">
          {{ taskLabels[text(task.status)] || '待核实' }} · {{ task.task_unit_id }} ↗
        </button>
      </details>
    </section>
    <div v-if="taskWarning" class="result__context">
      <button type="button" data-testid="open-related-tasks" @click="emit('tasks', taskWarning)">查看关联任务 <span aria-hidden="true">↗</span></button>
    </div>
    <template v-if="plan">
      <ol class="result__rows plan" aria-label="预案步骤">
        <li v-for="(step, i) in plan.steps" :key="i">
          <span class="plan__index">{{ i + 1 }}</span>
          <div class="result__summary">
            <strong>{{ step.objective }}</strong>
            <small>{{ roleLabels[text(step.owner_role)] || step.owner_role }}</small>
          </div>
          <span v-if="sla(step.sla_seconds)" class="plan__time" :title="text(step.sla_seconds) + ' 秒'">时限 {{ sla(step.sla_seconds) }}</span>
        </li>
      </ol>
      <div class="plan__references" aria-label="预案参考案例">
        <small v-if="plan.degraded" class="warning">案例检索异常，以下仅展示可核实的资料。</small>
        <small v-else-if="!plan.cases.length">未匹配到参考案例，步骤来自平台预案。</small>
        <small v-if="plan.cases.length">参考案例 · {{ plan.cases.length }}</small>
        <details v-for="(item, i) in plan.cases" :key="i" @toggle="revealDetails">
          <summary>{{ item.title || item.case_id || '参考案例 ' + (i + 1) }}</summary>
          <small>{{ join(sources[text(item.source)] || item.source, item.case_id) }}</small>
          <p v-if="item.summary || item.text">{{ item.summary || item.text }}</p>
          <p v-if="prerequisites(item)">适用条件 · {{ prerequisites(item) }}</p>
          <small v-if="item.source_note">资料说明 · {{ item.source_note }}</small>
        </details>
      </div>
    </template>
    <div v-if="evidence" class="result__evidence">
      <p v-for="review in reviews" :key="review" class="result__review" role="note">{{ review }}</p>
      <div v-if="comparisons.length" class="comparisons">
        <div class="comparisons__heading">
          <strong>定级依据</strong><small>当时的规则计算值与阈值</small>
        </div>
        <ul>
          <li v-for="(row, index) in comparisons.slice(0, moreRules ? undefined : 4)" :key="index">
            <span>{{ row.label }}</span>
            <div><b>{{ row.value ?? '缺测' }}</b> <span v-if="row.threshold != null">{{ operators[text(row.op)] }} {{ row.threshold }}</span></div>
            <small>{{ row.station }}</small>
          </li>
        </ul>
        <button v-if="comparisons.length > 4" type="button" :aria-expanded="moreRules" @click="moreRules = !moreRules">
          {{ moreRules ? '收起' : '查看全部 ' + comparisons.length + ' 项' }}
        </button>
      </div>
      <ol v-if="stages.length" v-glide class="stages" aria-label="处置阶段与耗时">
        <li v-for="(step, i) in stages" :key="i">
          <button type="button" class="stage" :class="{ 'is-open': activeStage === i }"
            :aria-expanded="activeStage === i" :aria-controls="stageInfoId"
            :title="(activeStage === i ? '收起' : '查看') + step.name + '记录'" @click="toggleStage(i)">
            <strong :class="{ warning: step.ok === false }">{{ step.name }}{{ step.ok === false ? '失败' : '' }}</strong>
            <small>{{ step.mode }}</small>
            <small>{{ duration(step.latency_ms) }}</small>
          </button>
        </li>
      </ol>
      <div v-show="stageDetail" :id="stageInfoId" ref="stageInfo" class="stage__detail" aria-live="polite">
        <strong>{{ join(stageDetail?.name, stageDetail?.agent) }}</strong>
        {{ stageNote || '该阶段没有附加说明。' }}
      </div>
      <div v-if="receipts.length" class="receipts" aria-label="通道回执">
        <strong v-if="frame?.scope === 'drill'" class="warning">演练回执</strong>
        <strong v-else-if="frame?.scope === 'replay'">历史回执</strong>
        <strong v-else-if="frame?.scope !== 'field'">回执来源待核实</strong>
        <span v-for="(receipt, i) in receipts" :key="i" :class="{ red: receipt.status === 'failed' }">
          {{ channels[text(receipt.channel)] || receipt.channel }}{{ delivery[text(receipt.status)] || receipt.status }}
        </span>
      </div>
      <details v-if="frame?.facts" @toggle="revealDetails">
        <summary>查看完整记录</summary>
        <div class="result__facts">{{ frame.facts }}</div>
      </details>
    </div>
    <ol v-if="lines.length" ref="resultRows" class="result__rows" tabindex="-1" :class="{ 'result__rows--pending': pending }" :start="page * pageSize + 1" aria-live="polite">
      <li v-for="(line, i) in visible" :key="page * pageSize + i">
        <span v-if="line.question" class="result__index" aria-hidden="true">{{ page * pageSize + i + 1 }}</span>
        <div class="result__summary">
          <strong>{{ line.name }}</strong>
          <small v-if="line.detail || line.stamp">{{ line.detail }}<span v-if="line.stamp" class="result__stamp" title="北京时间">{{ line.stamp }}</span></small>
        </div>
        <span v-if="line.category" class="result__category" :class="line.tone">{{ line.category }}</span>
        <div v-if="line.question || line.link" class="result__tools">
          <button v-if="line.question" type="button" :aria-label="'解读 ' + (lines.length > 1 ? (page * pageSize + i + 1) + ' ' : '') + line.name" @click="emit('ask', line.question)">解读</button>
          <button v-if="line.taskWarning" type="button" :aria-label="'查看第 ' + (page * pageSize + i + 1) + ' 条预警的任务'"
            data-testid="result-tasks" @click="emit('tasks', line.taskWarning)">看任务</button>
          <RouterLink v-if="line.link" @click.exact="emit('navigate')" :to="{ path: line.link.path, query: line.link.query, hash: line.link.hash }">{{ line.link.label }} ↗</RouterLink>
        </div>
      </li>
    </ol>
    <div v-if="lines.length > pageSize || links.some(Boolean) || (evidence && suggestedPlan)" class="result__foot">
      <button v-if="evidence && suggestedPlan" type="button" @click="emit('ask', suggestedPlan + '处置预案是什么？')">
        查看{{ suggestedPlan }}预案
      </button>
      <template v-for="link in links" :key="link?.path">
        <RouterLink v-if="link" @click.exact="emit('navigate')" :to="link">{{ link.label }} ↗</RouterLink>
      </template>
      <nav v-if="lines.length > pageSize" aria-label="结果翻页">
        <button type="button" :disabled="page === 0" @click="changePage(-1)">上一页</button>
        <span>{{ page * pageSize + 1 }}–{{ page * pageSize + visible.length }} / {{ lines.length }}</span>
        <button type="button" :disabled="(page + 1) * pageSize >= lines.length" @click="changePage(1)">下一页</button>
      </nav>
    </div>
  </section>
</template>

<style scoped>
.duty-status { padding: 12px 15px; line-height: 1.65; overflow-wrap: anywhere; }
.duty-status p { margin: 4px 0; }
.duty-status summary, .duty-status button { cursor: pointer; color: var(--aeg-color-overview-accent); }
.duty-status button { display: block; padding: 9px 0; font: inherit; text-align: start; background: none; border: none; }
.result {
  container-type: inline-size;
  min-width: 0;
  width: 100%;
  color: var(--aeg-color-text);
  font-size: 14px;
  font-variant-numeric: tabular-nums;
}
.result__heading {
  margin: 6px 0 8px;
  color: var(--assistant-copy);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.result__evidence, .result__rows {
  padding: 0 14px;
  margin: 0;
  list-style: none;
  border: 1px solid var(--assistant-edge, var(--aeg-color-border));
  border-radius: 16px;
  background: var(--assistant-card-fill, var(--aeg-color-card));
}
.result__rows li, .result__tools, nav, .result__foot { display: flex; align-items: center; gap: 12px; }
.result__rows li { padding: 11px 0; }
.result__rows li + li { border-top: 1px solid var(--assistant-edge, var(--aeg-color-border)); }
.plan__index { align-self: flex-start; font-weight: 600; line-height: 1.55; color: var(--aeg-color-overview-accent); }
.plan__time { font-size: 13px; color: var(--aeg-color-text-secondary); }
.plan__references { margin: 12px 4px 0; line-height: 1.65; overflow-wrap: anywhere; }
.plan__references summary { padding-block: 8px; cursor: pointer; color: var(--aeg-color-overview-accent); }
.plan__references p { margin-block: 4px; }
.plan__references details[open] { padding-bottom: 8px; }
.result__review {
  margin: 12px 0; border-left: 3px solid currentColor; padding: 6px 10px;
  font-size: 14px; font-weight: 600; line-height: 1.6;
  color: var(--aeg-tag-orange-text); background: var(--aeg-tag-orange-bg); border-radius: 3px 8px 8px 3px;
}
.comparisons { padding: 10px 0 14px; border-bottom: 1px solid var(--assistant-edge); }
.result__review + .comparisons { padding-top: 0; }
.comparisons__heading { display: flex; gap: 2px 10px; flex-wrap: wrap; align-items: center; }
.comparisons ul { display: grid; grid-template-columns: repeat(auto-fit, minmax(136px, 1fr)); gap: 8px; padding: 0; margin: 8px 0 0; list-style: none; }
.comparisons li { padding: 9px 12px; border-radius: 10px; background: var(--assistant-surface); font-size: 13px; overflow-wrap: anywhere; }
.comparisons li b { font-size: 18px; }
.comparisons li div { line-height: 1.6; }
.comparisons li div span { color: var(--assistant-copy); }
.comparisons li small { font-size: 12px; }
.stages { display: grid; grid-template-columns: repeat(auto-fit, minmax(80px, 1fr)); margin: 0; padding: 8px 0; list-style: none; }
.stage { display: grid; width: 100%; padding-block: 4px; text-align: center; border-radius: 8px; color: var(--aeg-color-text); }
.stage.is-open, .stage:hover { background: var(--assistant-surface); color: var(--aeg-color-overview-accent); text-decoration: none; }
.stage strong::after {
  content: ''; display: inline-block; width: 5px; height: 5px; margin: 0 2px 3px 7px;
  border-right: 1.5px solid currentColor; border-bottom: 1.5px solid currentColor;
  transform: rotate(45deg); opacity: .8;
}
.stage.is-open strong::after { transform: translateY(2px) rotate(225deg); }
.stage__detail { background: var(--assistant-surface); border-radius: 10px; margin: 0 0 8px; padding: 8px 12px; line-height: 1.7; overflow-wrap: anywhere; }
.stages li + li { border-inline-start: 1px solid var(--assistant-edge, var(--aeg-color-border)); }
.receipts { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 16px; padding: 8px 0; border-top: 1px solid var(--assistant-edge, var(--aeg-color-border)); font-size: 13px; }
.result__evidence summary { cursor: pointer; padding-block: 9px; color: var(--aeg-color-overview-accent); font-size: 13px; }
.result__facts { padding-bottom: 12px; white-space: pre-wrap; line-height: 1.75; overflow-wrap: anywhere; }
.result__index {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 8px;
  background: var(--assistant-surface);
  color: var(--assistant-copy);
  font-variant-numeric: tabular-nums;
  font-size: 13px;
}
.result__stamp { display: inline-block; margin-inline-end: 3px; }
.result__stamp::before { content: ' · '; white-space: pre; }
@container (min-width: 571px) {
  .result__rows--pending li { padding-block: 8px; }
}
.result__rows--pending .result__category {
  padding: 2px 7px;
  border-radius: 7px;
  background: color-mix(in srgb, currentColor 9%, transparent);
}
.result__rows--pending .result__tools button {
  background: color-mix(in srgb, var(--assistant-accent) 8%, transparent);
  border: 1px solid color-mix(in srgb, var(--assistant-accent) 20%, transparent);
  padding-inline: 9px;
  border-radius: 9px;
}
.result__summary { flex: 1; min-width: 0; overflow-wrap: anywhere; }
strong, small { display: block; line-height: 1.55; }
strong { font-weight: 600; }
small, nav { font-size: 13px; color: var(--aeg-color-text-secondary); }
.result__category { font-size: 13px; font-weight: 600; white-space: nowrap; }
.success { color: var(--aeg-tag-green-text, var(--aeg-color-status-success)); }
.red { color: var(--aeg-risk-text-1); }
.warning { color: var(--aeg-risk-text-2); }
.yellow { color: var(--aeg-risk-text-3); }
.blue { color: var(--aeg-risk-text-4); }
.muted { color: var(--aeg-color-text-secondary); }
.result__foot { flex-wrap: wrap; padding: 4px 2px 0; }
.result__context { margin-bottom: 8px; }
.result__context button {
  gap: 6px;
  min-height: 40px;
  padding-inline: 12px;
  border: 1px solid var(--assistant-edge);
  border-radius: var(--aeg-radius-md);
  background: var(--assistant-surface);
}
.result__context button:hover { border-color: currentColor; text-decoration: none; }
nav { margin-left: auto; }
button, a {
  display: inline-flex; align-items: center; min-height: 32px;
  background: transparent; padding: 0; border: 0; text-decoration: none;
  font: inherit; font-size: 13px; color: var(--aeg-color-overview-accent); cursor: pointer;
}
button:hover, a:hover { text-decoration: underline; }
button:disabled { color: var(--aeg-color-text-muted); cursor: default; text-decoration: none; }
@container (max-width: 570px) {
  .result__rows li { flex-wrap: wrap; gap: 5px 8px; }
  .result__tools { width: 100%; justify-content: flex-end; gap: 14px; }
  .result__rows--pending .result__tools { gap: 10px; }
}
@container (max-width: 375px) {
  .result__stamp { display: block; }
  .result__stamp::before { content: none; }
  .result__rows--pending .result__tools button { padding-inline: 6px; }
}
@container (max-width: 450px) {
  .result__rows, .result__evidence { padding: 0 11px; }
  .result__rows li { flex-wrap: wrap; gap: 4px 8px; padding: 9px 0; }
  .stages { grid-template-columns: 1fr; padding-block: 8px; gap: 5px; }
  .stage { grid-template-columns: 1fr 1fr 1.2fr; text-align: left; padding-inline: 5px; }
  .comparisons ul { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .comparisons li { padding: 6px 8px; }
  .comparisons li b { font-size: 16px; }
  .comparisons li small { font-size: 11px; }
  .result__review { text-wrap: pretty; }
  .stages li + li { border: 0; }
  .stages li small:last-child { text-align: right; }
  .receipts strong { width: 100%; }
  .result__tools { width: 100%; justify-content: flex-end; gap: 18px; }
  button, a { min-height: 36px; font-size: 14px; }
}
@media (pointer: coarse) {
  .result :is(button, a, summary) { min-height: 42px; }
}
</style>

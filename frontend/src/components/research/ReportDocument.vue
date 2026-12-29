<script setup lang="ts">
/**
 * 研判报告（阶段 21：**总结论先行、图形化、全中文**）。
 *
 * 顺序：总结论（等级条）→ 防灾减灾建议 → 需要你补充的数据 → 推演结果
 *       → 研究区与任务概况（只出现一次）→ 明细（默认折叠）→ 导出
 *
 * 面向使用者而不是开发者：界面不出现英文标识、字段名、文件名；
 * 技术信息（任务编号等）收进最后的"技术信息"折叠里。
 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { accessSignal, canExport, enforced } from '@/api/access'

import { REVIEW_STATUS_LABELS } from '@/api/hazardsReview'
import type { ReportDocument, ReportDocumentSection } from '@/api/hazards'
import { exportHazardRun, exportReportDocument, type RunFormat } from '@/api/hazardsRuns'

import StudyAreaMap from './StudyAreaMap.vue'
import StudyFindings from './StudyFindings.vue'
import type { StudySummary } from '@/api/hazards'

interface KeyValue {
  [key: string]: unknown
}

const props = defineProps<{
  runId?: string
  document?: ReportDocument | null
  /** 多灾种时由外层统一展示"研究区/执行记录/导出"，这里不再重复 */
  hideShared?: boolean
  /** 只渲染指定段落（多灾种时用它把共用段落单独渲染一次） */
  only?: string[]
}>()

const SHARED = ['study_area', 'agent_records', 'export']
function show(id: string): boolean {
  if (props.only && !props.only.includes(id)) return false
  if (props.hideShared && SHARED.includes(id)) return false
  return true
}

function sectionOf(id: string): KeyValue | undefined {
  const found = props.document?.sections?.find((item: ReportDocumentSection) => item.id === id)
  return found as KeyValue | undefined
}

const study = computed(() => sectionOf('study') as unknown as StudySummary | undefined)
const conclusion = computed(() => sectionOf('conclusion'))
const advice = computed(() => sectionOf('advice'))
const dataRequests = computed(() => sectionOf('data_requests'))
const projection = computed(() => sectionOf('projection'))
const studyArea = computed(() => sectionOf('study_area'))
const assessment = computed(() => sectionOf('hazard_assessment'))
const reasoning = computed(() => sectionOf('reasoning'))
const evidence = computed(() => sectionOf('evidence'))
const records = computed(() => sectionOf('agent_records'))
const exportSection = computed(() => sectionOf('export'))

/** 研究区中心与半径（给地图组件用）。 */
const schematic = computed(() => {
  const center = (mapBlock.value?.center as KeyValue | undefined) ?? {}
  return {
    latitude: Number(center.latitude ?? 0),
    longitude: Number(center.longitude ?? 0),
    radiusKm: Number(mapBlock.value?.radius_km ?? 0),
  }
})

const taskOverview = computed(() => (studyArea.value?.task_overview as KeyValue | undefined) ?? {})
const conditions = computed(() => (assessment.value?.conditions as KeyValue[] | undefined) ?? [])
const uncertainties = computed(() => (assessment.value?.uncertainties as string[] | undefined) ?? [])
const reasoningSteps = computed(() => (reasoning.value?.steps as KeyValue[] | undefined) ?? [])
const adviceItems = computed(() => (advice.value?.items as KeyValue[] | undefined) ?? [])
const requestItems = computed(() => (dataRequests.value?.items as KeyValue[] | undefined) ?? [])
const projectionItems = computed(() => (projection.value?.items as KeyValue[] | undefined) ?? [])
const agentRecords = computed(() => (records.value?.records as KeyValue[] | undefined) ?? [])
const localEvidence = computed(() => (evidence.value?.local as KeyValue | undefined) ?? {})
const crossEvidence = computed(() => (evidence.value?.cross_region as KeyValue | undefined) ?? {})
const academic = computed(() => (evidence.value?.academic as KeyValue | undefined) ?? {})
const unverified = computed(() => (evidence.value?.unverified as KeyValue | undefined) ?? {})
const literature = computed(() => (evidence.value?.literature as KeyValue | undefined) ?? {})
const literatureRecords = computed(() => (literature.value?.records as KeyValue[] | undefined) ?? [])
const criteria = computed(() => (evidence.value?.criteria as KeyValue[] | undefined) ?? [])
const dataSources = computed(() => (evidence.value?.data_sources as KeyValue[] | undefined) ?? [])
const evidenceGaps = computed(() => (evidence.value?.gaps as string[] | undefined) ?? [])
const regionFilter = computed(() => (studyArea.value?.region_filter as KeyValue | undefined) ?? {})
const location = computed(() => (studyArea.value?.location as KeyValue | undefined) ?? {})
const mapBlock = computed(() => (studyArea.value?.map as KeyValue | undefined) ?? {})
const mapZones = computed(() => (mapBlock.value?.zones as KeyValue[] | undefined) ?? [])
const terrain = computed(() => (studyArea.value?.terrain as KeyValue | undefined) ?? {})
const environment = computed(() => (studyArea.value?.environment as KeyValue | undefined) ?? {})
const resultKind = computed(() => (assessment.value?.result_kind as KeyValue | undefined) ?? {})
const outcome = computed(() => (assessment.value?.assessment_outcome as KeyValue | undefined) ?? {})
const conclusionOutcome = computed(() => (conclusion.value?.outcome as KeyValue | undefined) ?? {})
const conclusionGaps = computed(() => (conclusion.value?.key_gaps as string[] | undefined) ?? [])
const userProvided = computed(() => (conclusion.value?.user_provided as KeyValue | undefined) ?? {})

/** 等级条：三格（低 / 中等 / 高），按结论点亮；"无法判断"时一格都不点。 */
const levelScale = computed(() => (conclusion.value?.level_scale as string[] | undefined) ?? ['低', '中等', '高'])
const levelRank = computed(() => Number(conclusion.value?.level_rank ?? 0))
const levelCn = computed(() => String(conclusion.value?.level_cn ?? '无法判断'))
const levelCode = computed(() => String(conclusion.value?.level_code ?? 'undetermined'))

const SOURCE_CN: Record<string, string> = {
  openalex: 'OpenAlex 文献库',
  crossref: 'Crossref 文献库',
  doaj: 'DOAJ 开放获取库',
  county_points_table: '行政中心点表',
  geonames_gazetteer: 'GeoNames 地名录',
}

const TYPE_CN: Record<string, string> = {
  article: '期刊论文',
  'journal-article': '期刊论文',
  review: '综述',
  preprint: '预印本',
  'conference-abstract': '会议摘要',
  posted_content: '预印本',
  dissertation: '学位论文',
  other: '其他',
}

const SOURCE_SHORT: Record<string, string> = {
  'DataV GeoAtlas 行政区划边界（阿里云）': '行政中心点表',
  'GeoNames（CC BY 4.0）': 'GeoNames 地名录',
  'GeoNames 中国 dump（CN.zip）': 'GeoNames 地名录',
}

/** 段落标题：去掉"一、二、…"这类编号（顺序变了之后编号只会误导）。 */
function titleOf(section: KeyValue | undefined, fallback: string): string {
  const raw = String(section?.title ?? fallback)
  return raw.replace(/^[一二三四五六七八九十]+、\s*/, '').replace(/^\d+[.、]\s*/, '')
}

/** 条件 key → 中文（老报告里可能还是 key，这里兜底翻译）。 */
const FACTOR_CN: Record<string, string> = {
  rainfall_now: '当前降雨触发',
  rainfall_history: '历史降雨触发',
  steep_slope: '高陡斜坡地形',
  slope_band: '陡坡带',
  soil_moisture: '土壤含水率',
  historical: '本区历史记录',
  user_history: '用户提供的历史记录',
  crack: '危岩裂隙',
  freeze_thaw: '冻融/振动扰动',
  channel_gradient: '沟道纵比降',
  catchment: '汇水面积',
  sediment: '物源补给',
  new_snow: '新增降雪加载',
  snow_depth: '积雪厚度',
  temperature: '气温',
  aspect: '坡向',
  water_level: '水位/坝高比',
  lake_volume: '冰湖库容',
  ice_dynamics: '冰川活跃/冰崩入湖',
}

/** 数据字段名 → 中文（"仍缺"里给的是注册表字段名）。 */
const FIELD_CN: Record<string, string> = {
  lithology: '岩性',
  structure: '地质构造',
  fault: '断层',
  slope_angle_deg: '坡度',
  slope_height_m: '坡高',
  rainfall_mm_h: '降雨强度',
  soil_moisture_ratio: '土壤含水率',
  displacement_mm_day: '地表位移',
  groundwater_depth_m: '地下水位',
  crack_width_mm: '裂隙开度',
  block_volume_m3: '危岩体积',
  vibration_level: '振动等级',
  catchment_area_km2: '汇水面积',
  channel_gradient: '沟道纵比降',
  sediment_supply_index: '物源补给',
  water_source_type: '水源类型',
  air_temp_c: '气温',
  snow_depth_cm: '积雪厚度',
  new_snow_24h_cm: '24 小时新雪',
  release_volume_m3: '释放体量',
  vertical_drop_m: '落差',
  lake_volume_m3: '冰湖库容',
  water_level_ratio: '水位/坝高比',
  glacier_activity: '冰川活跃度',
  ice_avalanche_into_lake: '冰崩入湖',
  dam_height_m: '坝高',
  freeboard_ratio: '干舷比',
}

function factorName(value: unknown): string {
  const raw = String(value ?? '')
  return FACTOR_CN[raw] ?? FIELD_CN[raw] ?? (raw || '—')
}

function shortSource(value: unknown): string {
  const raw = String(value ?? '')
  return SOURCE_SHORT[raw] ?? (raw || '—')
}

/** 任务终态 → 中文。 */
const TASK_STATUS_CN: Record<string, string> = {
  completed: '已完成',
  partially_completed: '部分完成',
  needs_human_review: '需人工复核',
  insufficient_data: '数据不足',
  failed: '失败',
  need_clarification: '需补充说明',
  unsupported_hazard: '灾种不支持',
}

function taskStatusLabel(value: unknown): string {
  const raw = String(value ?? '')
  return TASK_STATUS_CN[raw] ?? (raw || '—')
}

/** ISO 时间 → 本地可读时间（不要把带时区的原始串直接给用户看）。 */
function formatTime(value: unknown): string {
  const raw = String(value ?? '')
  if (!raw) return '—'
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) return raw
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

function asText(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'string') return value.replace(/\*\*/g, '')
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return JSON.stringify(value)
}

function sourceName(value: unknown): string {
  const key = String(value ?? '')
  return SOURCE_CN[key] ?? (key || '—')
}

function typeName(value: unknown): string {
  const key = String(value ?? '')
  return TYPE_CN[key] ?? (key || '—')
}

function conditionStatusLabel(status: unknown): string {
  const value = String(status ?? '')
  if (value === 'supported') return '成立'
  if (value === 'not_supported') return '被证据否定'
  if (value === 'unknown') return '未知（缺数据）'
  return value || '—'
}

function agentStatusLabel(status: unknown): string {
  const value = String(status ?? '')
  const map: Record<string, string> = {
    completed: '已完成',
    partial: '部分完成',
    failed: '执行失败',
    waiting: '等待执行',
    running: '正在执行',
    skipped: '已跳过',
  }
  return map[value] ?? (value || '—')
}

function regionModeLabel(mode: unknown): string {
  const value = String(mode ?? '')
  const map: Record<string, string> = {
    spatial: '按研究区空间范围筛选',
    text: '按文本匹配（不等于空间定位）',
    unresolved: '区域无法定位',
    none: '未筛选',
  }
  return map[value] ?? (value || '—')
}

function precisionLabel(precision: unknown): string {
  const value = String(precision ?? '')
  const map: Record<string, string> = { exact: '精确定位', approximate: '近似定位', unresolved: '未能定位' }
  return map[value] ?? (value || '—')
}

function printReport(): void {
  window.print()
}

const exporting = ref(false)
const exportError = ref('')

function download(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}

let active = true
onBeforeUnmount(() => { active = false })

async function exportAs(format: RunFormat): Promise<void> {
  if (!props.document || exporting.value || !canExport.value) return
  const scope = accessSignal()
  const runId = props.runId
  exporting.value = true
  exportError.value = ''
  try {
    if (enforced.value) {
      if (!runId) return
      const file = await exportHazardRun(runId, format)
      if (!active || scope.aborted || runId !== props.runId || !canExport.value) return
      if (file.format !== format || !file.content) throw new Error('导出内容不完整，请重试。')
      const mime = { markdown: 'text/markdown', html: 'text/html', json: 'application/json' }[format]
      download(file.filename, typeof file.content === 'string' ? file.content : JSON.stringify(file.content, null, 2), mime + ';charset=utf-8')
      return
    }
    const result = await exportReportDocument(props.document)
    if (!active || scope.aborted) return
    if (format === 'markdown') {
      download('研判报告.md', result.markdown, 'text/markdown;charset=utf-8')
    } else {
      download('研判报告.html', result.html, 'text/html;charset=utf-8')
    }
  } catch (error) {
    exportError.value = error instanceof Error ? error.message : String(error)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <article class="report-doc" data-testid="report-document">
    <p v-if="document?.error" class="report-doc__error" data-testid="report-document-error">{{ document.error }}</p>

    <!-- 1. 总结论：先看结果 -->
    <StudyFindings v-if="study && show('study')" :study="study" />
    <section v-if="conclusion && show('conclusion')" class="report-doc__conclusion" data-testid="doc-conclusion">
      <header class="report-doc__conclusion-head">
        <h3>{{ titleOf(conclusion, '总结论') }}</h3>
        <span class="report-doc__level-chip" :data-level="levelCode">{{ levelCn }}</span>
      </header>

      <p class="report-doc__headline" data-testid="doc-headline">{{ asText(conclusion.headline) }}</p>

      <!-- 等级条：图形化，一眼看懂 -->
      <div class="report-doc__levelbar" role="img" :aria-label="`危险性研判：${levelCn}`">
        <span
          v-for="(label, index) in levelScale"
          :key="label"
          class="report-doc__levelbar-item"
          :data-active="levelRank >= index + 1"
        >
          {{ label }}
        </span>
      </div>
      <p class="report-doc__note">{{ asText(conclusion.level_note) }}</p>

      <p v-if="conclusion.banner" class="report-doc__banner" data-testid="doc-user-banner">{{ asText(conclusion.banner) }}</p>

      <p class="report-doc__outcome">
        结论状态：<strong>{{ asText(conclusionOutcome.label) }}</strong>
      </p>
      <p class="report-doc__hint report-doc__hint--block">{{ asText(conclusionOutcome.reason) }}</p>

      <div v-if="conclusionGaps.length" class="report-doc__chips">
        <span class="report-doc__chips-label">关键缺口</span>
        <span v-for="(item, index) in conclusionGaps" :key="index" class="report-doc__chip">{{ item }}</span>
      </div>
      <p v-if="userProvided.provided" class="report-doc__note">
        本次使用了你提供的数据（{{ userProvided.is_simulated ? '你已声明为模拟/构造数据' : '未经平台核验' }}）。
      </p>
    </section>

    <!-- 2. 防灾减灾建议 -->
    <section v-if="advice && show('advice')" class="report-doc__section" data-testid="doc-advice">
      <h3>{{ titleOf(advice, '防灾减灾建议') }}</h3>
      <ul class="report-doc__advice-list">
        <li v-for="(item, index) in adviceItems" :key="index" class="report-doc__advice">
          <span class="report-doc__tag">{{ asText(item.kind) }}</span>
          <span class="report-doc__advice-text">{{ asText(item.text) }}</span>
          <span class="report-doc__hint">
            {{ asText(item.basis_label) }}
            <template v-if="(item.hazard_factors as string[] | undefined)?.length">
              ｜针对：{{ (item.hazard_factors as string[]).map(factorName).join('、') }}
            </template>
          </span>
        </li>
      </ul>
      <p class="report-doc__note">{{ REVIEW_STATUS_LABELS[String(advice.review_status ?? 'ai_draft')] ?? '审核状态待核实' }} · 研究建议不触发现场预警。</p>
    </section>

    <!-- 3. 需要你补充的数据 -->
    <section v-if="dataRequests && show('data_requests')" class="report-doc__section report-doc__section--ask" data-testid="doc-data-requests">
      <h3>需要你补充的数据</h3>
      <p class="report-doc__note">{{ asText(dataRequests.note) }}</p>
      <ul v-if="requestItems.length" class="report-doc__requests">
        <li v-for="(item, index) in requestItems" :key="index">
          <span class="report-doc__tag" :data-priority="item.priority">
            {{ item.priority === 'decisive' ? '决定性' : '辅助' }}
          </span>
          <strong>{{ asText(item.item) }}</strong>
          <div class="report-doc__hint">补充后可更精确：{{ asText(item.hint) }}</div>
          <div class="report-doc__hint">现状：{{ asText(item.why) }}</div>
        </li>
      </ul>
      <p v-else class="report-doc__note">本次没有识别出需要补充的数据项。</p>
    </section>

    <!-- 4. 推演结果 -->
    <section v-if="projection && show('projection')" class="report-doc__section" data-testid="doc-projection">
      <h3>{{ titleOf(projection, '推演结果') }}<span class="report-doc__mode">{{ asText(projection.mode) }}</span></h3>
      <div v-for="(item, index) in projectionItems" :key="index" class="report-doc__scenario">
        <div class="report-doc__scenario-title">{{ asText(item.title) }}</div>
        <div class="report-doc__scenario-row"><span>触发</span>{{ asText(item.trigger) }}</div>
        <div class="report-doc__scenario-row"><span>可能出现</span>{{ asText(item.outcome) }}</div>
        <div v-if="(item.assumptions as string[] | undefined)?.length" class="report-doc__scenario-row">
          <span>前提假设</span>{{ (item.assumptions as string[]).map(factorName).join('；') }}
        </div>
        <div v-if="(item.missing as string[] | undefined)?.length" class="report-doc__scenario-row">
          <span>仍缺</span>{{ (item.missing as string[]).map(factorName).join('、') }}
        </div>
      </div>
      <p class="report-doc__warn">{{ asText(projection.note) }}</p>
    </section>

    <!-- 5. 研究区与任务概况（多灾种时由外层统一展示，这里不重复） -->
    <section v-if="studyArea && show('study_area')" class="report-doc__section" data-testid="doc-study-area">
      <h3>研究区与任务概况</h3>
      <!-- 缺哪项就不显示哪项（老报告没有的字段不留一排"—"） -->
      <dl class="report-doc__grid">
        <div v-if="taskOverview.task_status"><dt>任务状态</dt><dd>{{ taskStatusLabel(taskOverview.task_status) }}</dd></div>
        <div v-if="taskOverview.finished_at"><dt>完成时间</dt><dd>{{ formatTime(taskOverview.finished_at) }}</dd></div>
        <div v-if="regionFilter.mode"><dt>区域筛选</dt><dd>{{ regionModeLabel(regionFilter.mode) }}</dd></div>
        <div v-if="location.precision"><dt>定位精度</dt><dd>{{ precisionLabel(location.precision) }}</dd></div>
        <div v-if="location.source_name"><dt>数据来源</dt><dd>{{ shortSource(location.source_name) }}</dd></div>
        <div v-if="!study && (terrain.available !== undefined || environment.available !== undefined)">
          <dt>地形 / 环境</dt>
          <dd>{{ terrain.available ? '地形可用' : '地形不可用' }}｜{{ environment.available ? '环境可用' : '环境不可用' }}</dd>
        </div>
      </dl>
      <p v-if="!study" class="report-doc__note">
        研究区内命中 {{ asText(regionFilter.matched) }} 条历史记录；文本匹配 {{ asText(regionFilter.text_matched) }} 条，其中
        {{ asText(regionFilter.text_matched_outside_area) }} 条落在研究区外（不计入）。
      </p>
      <p v-if="regionFilter.unresolved_reason" class="report-doc__warn">区域无法定位：{{ regionFilter.unresolved_reason }}</p>

      <template v-if="study && Array.isArray(location.warnings)">
        <p v-for="note in location.warnings" :key="note" class="report-doc__note">{{ note }}</p>
      </template>
      <StudyAreaMap
        v-if="mapBlock.available"
        data-testid="doc-map"
        :latitude="schematic.latitude"
        :longitude="schematic.longitude"
        :radius-km="schematic.radiusKm"
        :zones="mapZones as any"
        :static-image-url="String(mapBlock.static_image_url ?? '')"
      />
      <div v-else class="report-doc__warn" data-testid="doc-map-unavailable">地图不可用：{{ asText(mapBlock.reason) }}</div>

    </section>

    <!-- 6-9. 明细：默认折叠 -->
    <details v-if="assessment && show('hazard_assessment')" class="report-doc__details" data-testid="doc-assessment">
      <summary>逐条件研判（{{ conditions.length }} 条）</summary>
      <p class="report-doc__outcome">
        结论状态：<strong>{{ asText(outcome.label) }}</strong>
        <span class="report-doc__hint">{{ asText(outcome.reason) }}</span>
      </p>
      <p class="report-doc__note">结果类型：{{ asText(resultKind.label) }}；{{ asText(resultKind.note) }}</p>
      <table class="report-doc__table">
        <thead>
          <tr><th>条件</th><th>角色</th><th>状态</th><th>证据</th><th>判据依据</th></tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in conditions" :key="index">
            <td>{{ asText(item.label) }}</td>
            <td>{{ item.role === 'decisive' ? '决定性' : '辅助' }}</td>
            <td>{{ conditionStatusLabel(item.status) }}</td>
            <td>{{ asText(item.evidence) }}</td>
            <td>{{ asText(item.criterion_basis) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-if="uncertainties.length" class="report-doc__note">不确定性：{{ uncertainties.join('；') }}</p>
    </details>

    <details v-if="reasoning && show('reasoning')" class="report-doc__details" data-testid="doc-reasoning">
      <summary>推理过程（{{ reasoningSteps.length }} 步）</summary>
      <ol class="report-doc__list">
        <li v-for="(step, index) in reasoningSteps" :key="index">
          [{{ conditionStatusLabel(step.signal) }}] {{ asText(step.detail) }}
        </li>
      </ol>
    </details>

    <details v-if="evidence && show('evidence')" class="report-doc__details" data-testid="doc-evidence">
      <summary>证据与数据来源</summary>
      <p class="report-doc__note">
        本地证据：{{ localEvidence.available ? '有' : '无' }}；跨区参考：{{ crossEvidence.available ? '有' : '无' }}（仅供机理对照，不作本地结论）
      </p>
      <ul class="report-doc__list">
        <li v-for="(item, index) in (localEvidence.cases as KeyValue[] | undefined) ?? []" :key="`local-${index}`">
          本地记录｜{{ asText(item.time) }}｜{{ asText(item.region) }}
        </li>
      </ul>
      <p class="report-doc__note">
        学术/标准依据 {{ asText(academic.count) }} 条；未核实 {{ asText(unverified.count) }} 条（只作线索）。
      </p>
      <template v-if="literatureRecords.length">
        <p class="report-doc__note">外部文献（与研究区证据分开，仅作参考）：</p>
        <ul class="report-doc__list">
          <li v-for="(item, index) in literatureRecords" :key="`lit-${index}`">
            {{ asText(item.title) }}（{{ asText(item.year) }}）｜{{ typeName(item.publication_type) }}｜{{ sourceName(item.source) }}
            <template v-if="item.doi">｜文献编号 {{ asText(item.doi) }}</template>
            ｜摘要{{ item.abstract_available ? '有' : '无' }}｜全文{{ item.full_text_available ? '有开放获取链接' : '无' }}
            <template v-if="item.citable === false">｜<strong>不可作为正式引文</strong></template>
          </li>
        </ul>
      </template>
      <ul class="report-doc__list">
        <li v-for="(item, index) in criteria" :key="`crit-${index}`">
          判据｜{{ asText(item.name) }}
        </li>
      </ul>
      <ul class="report-doc__list">
        <li v-for="(item, index) in dataSources" :key="`src-${index}`">
          数据源｜{{ asText(item.name) }}｜{{ item.available ? '可用' : '不可用' }}
        </li>
      </ul>
      <ul v-if="evidenceGaps.length" class="report-doc__list">
        <li v-for="(gap, index) in evidenceGaps" :key="`gap-${index}`">缺口｜{{ gap }}</li>
      </ul>
    </details>

    <details v-if="records && show('agent_records')" class="report-doc__details" data-testid="doc-agent-records">
      <summary>智能体执行记录（{{ agentRecords.length }} 个）</summary>
      <table class="report-doc__table">
        <thead>
          <tr><th>智能体</th><th>状态</th><th>次数</th><th>摘要</th></tr>
        </thead>
        <tbody>
          <tr v-for="(item, index) in agentRecords" :key="index">
            <td>{{ asText(item.cn_name) }}</td>
            <td>{{ agentStatusLabel(item.status) }}</td>
            <td>{{ asText(item.attempts) }}</td>
            <td>{{ asText(item.summary) }}</td>
          </tr>
        </tbody>
      </table>
    </details>

    <!-- 导出与技术信息（多灾种时由外层统一处理） -->
    <section v-if="show('export') && (enforced ? canExport && runId : exportSection)" class="report-doc__section" data-testid="doc-export">
      <h3>导出</h3>
      <div class="report-doc__exports">
        <button v-if="!enforced" type="button" class="report-doc__btn" data-testid="doc-print" @click="printReport">打印 / 另存为 PDF</button>
        <button v-else type="button" class="report-doc__btn" :disabled="exporting" data-testid="doc-export-json" @click="exportAs('json')">导出 JSON</button>
        <button type="button" class="report-doc__btn" :disabled="exporting" data-testid="doc-export-md" @click="exportAs('markdown')">
          导出 Markdown
        </button>
        <button type="button" class="report-doc__btn" :disabled="exporting" data-testid="doc-export-html" @click="exportAs('html')">
          导出 HTML
        </button>
      </div>
      <p v-if="exportError" class="report-doc__warn" data-testid="doc-export-error">{{ exportError }}</p>
      <p v-if="!study" class="report-doc__note">需要核对原始记录时，可在上方"智能体执行记录"与"证据与数据来源"里查看。</p>
    </section>

    <footer v-if="!study && document?.disclaimer" class="report-doc__footer">{{ document.disclaimer }}</footer>
  </article>
</template>

<style scoped>
.report-doc {
  display: flex;
  flex-direction: column;
  gap: 14px;
  color: var(--aeg-color-text);
}

.report-doc__conclusion {
  background: var(--aeg-color-card);
  border: 2px solid var(--aeg-color-border-strong);
  border-radius: 12px;
  padding: 18px 20px;
}

.report-doc__conclusion-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.report-doc__conclusion-head h3 {
  margin: 0;
  font-size: 13px;
  opacity: 0.75;
}

.report-doc__level-chip {
  padding: 2px 14px;
  border-radius: 999px;
  font-size: 14px;
  font-weight: 600;
  background: var(--aeg-color-sunken);
}

.report-doc__level-chip[data-level='medium'] {
  background: color-mix(in srgb, var(--aeg-color-status-warning) 28%, transparent);
}

.report-doc__level-chip[data-level='high'] {
  background: color-mix(in srgb, var(--aeg-color-status-danger) 30%, transparent);
}

.report-doc__level-chip[data-level='low'] {
  background: color-mix(in srgb, var(--aeg-color-status-success) 26%, transparent);
}

.report-doc__headline {
  margin: 10px 0 12px;
  font-size: 20px;
  font-weight: 600;
  line-height: 1.5;
}

.report-doc__levelbar {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  margin: 6px 0;
}

.report-doc__levelbar-item {
  text-align: center;
  padding: 6px 0;
  border-radius: 6px;
  font-size: 13px;
  background: var(--aeg-color-sunken);
  opacity: 0.45;
}

.report-doc__levelbar-item[data-active='true'] {
  opacity: 1;
  font-weight: 600;
  background: color-mix(in srgb, var(--aeg-color-status-warning) 30%, transparent);
}

.report-doc__banner {
  margin: 10px 0;
  padding: 8px 12px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--aeg-color-status-warning) 16%, transparent);
  font-size: 13px;
}

.report-doc__outcome {
  margin: 8px 0 4px;
  font-size: 14px;
}

.report-doc__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin: 10px 0 4px;
  font-size: 13px;
}

.report-doc__chips-label {
  opacity: 0.7;
}

.report-doc__chip {
  padding: 2px 10px;
  border-radius: 999px;
  background: var(--aeg-color-sunken);
}

.report-doc__section {
  background: var(--aeg-color-card);
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 14px 16px;
}

.report-doc__section--ask {
  border-color: var(--aeg-color-status-warning);
}

.report-doc__section h3 {
  margin: 0 0 10px;
  font-size: 15px;
  display: flex;
  align-items: center;
  gap: 10px;
}

.report-doc__mode {
  font-size: 12px;
  font-weight: 400;
  padding: 1px 10px;
  border-radius: 999px;
  background: var(--aeg-color-sunken);
}

.report-doc__details {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 10px 14px;
  background: var(--aeg-color-card);
}

.report-doc__details--plain {
  border: none;
  padding: 6px 0 0;
  background: transparent;
}

.report-doc__details > summary {
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
}

.report-doc__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px 18px;
  margin: 0 0 10px;
}

.report-doc__grid dt {
  font-size: 12px;
  opacity: 0.7;
}

.report-doc__grid dd {
  margin: 2px 0 0;
  font-size: 13px;
}

.report-doc__list,
.report-doc__requests,
.report-doc__advice-list {
  margin: 6px 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.report-doc__advice-list {
  list-style: none;
  padding-left: 0;
}

.report-doc__advice {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  padding: 8px 10px;
  margin: 6px 0;
  border-left: 3px solid var(--aeg-color-border-strong);
  background: var(--aeg-color-sunken);
  border-radius: 0 6px 6px 0;
}

.report-doc__advice-text {
  flex: 1 1 320px;
  font-size: 13px;
}

.report-doc__requests li {
  margin-bottom: 10px;
}

.report-doc__scenario {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 8px;
  padding: 10px 12px;
  margin: 8px 0;
}

.report-doc__scenario-title {
  font-weight: 600;
  font-size: 14px;
  margin-bottom: 6px;
}

.report-doc__scenario-row {
  display: flex;
  gap: 10px;
  font-size: 13px;
  line-height: 1.6;
}

.report-doc__scenario-row span {
  flex: 0 0 64px;
  opacity: 0.7;
}

.report-doc__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  margin: 8px 0;
}

.report-doc__table th,
.report-doc__table td {
  border: 1px solid var(--aeg-color-border-surface);
  padding: 6px 8px;
  text-align: left;
  vertical-align: top;
}

.report-doc__note {
  font-size: 12px;
  opacity: 0.8;
  margin: 6px 0;
}

.report-doc__warn {
  font-size: 12px;
  color: var(--aeg-color-status-warning);
  margin: 6px 0;
}

.report-doc__error {
  color: var(--aeg-color-status-danger);
  font-size: 13px;
}

.report-doc__hint {
  font-size: 12px;
  opacity: 0.7;
}

.report-doc__hint--block {
  display: block;
  margin: 2px 0 8px;
  line-height: 1.6;
}

.report-doc__tag {
  display: inline-block;
  margin-right: 6px;
  padding: 1px 8px;
  border-radius: 10px;
  background: var(--aeg-color-card);
  font-size: 12px;
}

.report-doc__tag[data-priority='decisive'] {
  background: color-mix(in srgb, var(--aeg-color-status-danger) 20%, transparent);
}

.report-doc__figure {
  margin: 10px 0;
}

.report-doc__mapimg,
.report-doc__schematic {
  width: 100%;
  max-width: 560px;
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 8px;
}

.report-doc__footer {
  font-size: 12px;
  opacity: 0.65;
}

.report-doc__exports {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.report-doc__btn {
  margin-top: 8px;
  padding: 6px 14px;
  border-radius: 6px;
  border: 1px solid var(--aeg-color-border-strong);
  background: transparent;
  color: inherit;
  cursor: pointer;
}

@media print {
  .report-doc__btn {
    display: none;
  }

  .report-doc__section,
  .report-doc__conclusion {
    break-inside: avoid;
    border-color: var(--aeg-color-border-strong);
    background: transparent;
    color: black;
  }
}
</style>

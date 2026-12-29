<script setup lang="ts">
/**
 * 多灾种**总览**（阶段 23）：先看全部结论与建议，再按需展开单个灾种。
 *
 * 内容顺序：
 *   任务概况 → 总结论（各灾种一屏）→ 总建议（按五类归并）→ 需要补充的数据（合并去重）
 *   → 其他要点（证据概况 / 不确定性 / 人工复核）→ 各灾种明细（默认折叠）
 *
 * 只汇总各灾种报告里**已经有的**事实：不新增结论、不合并出"综合风险等级"。
 */
import { computed } from 'vue'
import type { HazardWorkflowReport } from '@/api/hazards'

import ReportDocument from './ReportDocument.vue'

interface KeyValue {
  [key: string]: unknown
}

type RunResult = Pick<HazardWorkflowReport, 'hazard_type' | 'task_status' | 'error_message' | 'final_report'>

const props = defineProps<{
  results: RunResult[]
  region?: string
  userRequest?: string
  aggregateStatus?: string
  humanReviewRequired?: boolean
}>()

const HAZARD_CN: Record<string, string> = {
  landslide: '滑坡',
  rockfall: '崩塌危岩',
  debris_flow: '泥石流',
  avalanche: '冰岩雪崩',
  lake_outburst: '冰湖溃决',
}
const TASK_CN: Record<string, string> = {
  completed: '已完成',
  partially_completed: '部分完成',
  needs_human_review: '需人工复核',
  insufficient_data: '数据不足',
  failed: '失败',
}
const ADVICE_KINDS = ['监测', '工程', '巡查', '预警应急', '后续数据调查']

function hazardName(key: string): string {
  return HAZARD_CN[key] ?? key
}

function sectionOf(result: RunResult, id: string): KeyValue {
  const sections = result.final_report?.report_document?.sections ?? []
  return (sections.find((item) => item.id === id) ?? {}) as KeyValue
}

function clean(value: unknown): string {
  return String(value ?? '').replace(/\*\*/g, '')
}

/** 各灾种结论。 */
const conclusions = computed(() =>
  props.results.map((result) => {
    const conclusion = sectionOf(result, 'conclusion')
    const outcome = (conclusion.outcome ?? {}) as KeyValue
    return {
      hazard: result.hazard_type,
      name: hazardName(result.hazard_type),
      taskStatus: TASK_CN[result.task_status ?? ''] ?? result.task_status ?? '—',
      headline: clean(conclusion.headline ?? ''),
      levelCode: String(conclusion.level_code ?? 'undetermined'),
      levelCn: String(conclusion.level_cn ?? '无法判断'),
      levelRank: Number(conclusion.level_rank ?? 0),
      reason: clean(outcome.reason ?? ''),
      gaps: (conclusion.key_gaps as string[] | undefined) ?? [],
      banner: clean(conclusion.banner ?? ''),
      error: result.error_message ?? '',
    }
  }),
)

/** 总建议：按五类归并、跨灾种去重，并标出适用灾种。 */
const adviceGroups = computed(() => {
  const buckets = new Map<string, Map<string, { text: string; basis: string; hazards: string[] }>>()
  for (const kind of ADVICE_KINDS) buckets.set(kind, new Map())
  const other = new Map<string, { text: string; basis: string; hazards: string[] }>()

  for (const result of props.results) {
    const advice = sectionOf(result, 'advice')
    for (const item of (advice.items as KeyValue[] | undefined) ?? []) {
      const text = clean(item.text ?? '')
      if (!text) continue
      const kind = String(item.kind ?? '其他')
      const target = buckets.get(kind) ?? other
      const existing = target.get(text)
      if (existing) {
        if (!existing.hazards.includes(hazardName(result.hazard_type))) {
          existing.hazards.push(hazardName(result.hazard_type))
        }
      } else {
        target.set(text, {
          text,
          basis: clean(item.basis_label ?? ''),
          hazards: [hazardName(result.hazard_type)],
        })
      }
    }
  }

  const groups = ADVICE_KINDS.map((kind) => ({
    kind,
    items: [...(buckets.get(kind)?.values() ?? [])],
  })).filter((group) => group.items.length > 0)
  const otherItems = [...other.values()]
  if (otherItems.length > 0) groups.push({ kind: '其他', items: otherItems })
  return groups
})

/** 需要补充的数据：跨灾种合并去重，标出影响的灾种与优先级。 */
const dataRequests = computed(() => {
  const merged = new Map<string, { item: string; hint: string; priority: string; hazards: string[] }>()
  for (const result of props.results) {
    const requests = sectionOf(result, 'data_requests')
    for (const entry of (requests.items as KeyValue[] | undefined) ?? []) {
      const item = clean(entry.item ?? '')
      if (!item) continue
      const existing = merged.get(item)
      if (existing) {
        if (!existing.hazards.includes(hazardName(result.hazard_type))) {
          existing.hazards.push(hazardName(result.hazard_type))
        }
        if (entry.priority === 'decisive') existing.priority = 'decisive'
      } else {
        merged.set(item, {
          item,
          hint: clean(entry.hint ?? ''),
          priority: String(entry.priority ?? 'supporting'),
          hazards: [hazardName(result.hazard_type)],
        })
      }
    }
  }
  return [...merged.values()].sort((a, b) => (a.priority === 'decisive' ? -1 : 1) - (b.priority === 'decisive' ? -1 : 1))
})

/** 其他要点：证据概况与不确定性。 */
const highlights = computed(() => {
  let localCases = 0
  let crossCases = 0
  let literature = 0
  let academic = 0
  const uncertainties = new Set<string>()
  for (const result of props.results) {
    const evidence = sectionOf(result, 'evidence')
    localCases += Number((evidence.local as KeyValue | undefined)?.case_count ?? 0)
    crossCases += ((evidence.cross_region as KeyValue | undefined)?.cases as unknown[] | undefined)?.length ?? 0
    literature += ((evidence.literature as KeyValue | undefined)?.records as unknown[] | undefined)?.length ?? 0
    academic += Number((evidence.academic as KeyValue | undefined)?.count ?? 0)
    const assessment = sectionOf(result, 'hazard_assessment')
    for (const item of (assessment.uncertainties as string[] | undefined) ?? []) uncertainties.add(clean(item))
  }
  return {
    localCases,
    crossCases,
    literature,
    academic,
    uncertainties: [...uncertainties].slice(0, 6),
  }
})

const finishedAt = computed(() => {
  for (const result of props.results) {
    const overview = sectionOf(result, 'study_area')
    const task = (overview.task_overview ?? {}) as KeyValue
    if (task.finished_at) {
      const parsed = new Date(String(task.finished_at))
      if (!Number.isNaN(parsed.getTime())) {
        const pad = (n: number) => String(n).padStart(2, '0')
        return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
      }
      return String(task.finished_at)
    }
  }
  return '—'
})

const banner = computed(() => conclusions.value.find((item) => item.banner)?.banner ?? '')
</script>

<template>
  <section v-if="results.some(item => item.final_report?.study)" class="overview" data-testid="report-overview">
    <div v-for="item in results" :key="item.hazard_type">
      <ReportDocument v-if="item.final_report?.report_document" :document="item.final_report.report_document" />
      <p v-else>{{ hazardName(item.hazard_type) }} · {{ item.error_message || '报告不可用' }}</p>
    </div>
  </section>
  <section v-else class="overview" data-testid="report-overview">
    <!-- 1. 任务概况 -->
    <header class="overview__head">
      <h2>总览</h2>
      <dl class="overview__meta">
        <div><dt>研究区</dt><dd>{{ region || '—' }}</dd></div>
        <div><dt>灾种</dt><dd>{{ results.map((item) => hazardName(item.hazard_type)).join('、') }}</dd></div>
        <div><dt>完成时间</dt><dd>{{ finishedAt }}</dd></div>
        <div v-if="aggregateStatus"><dt>任务状态</dt><dd>{{ TASK_CN[aggregateStatus] ?? aggregateStatus }}</dd></div>
        <div v-if="humanReviewRequired"><dt>人工复核</dt><dd>需要</dd></div>
      </dl>
      <p v-if="banner" class="overview__banner">{{ banner }}</p>
    </header>

    <!-- 2. 总结论 -->
    <section class="overview__block" data-testid="overview-conclusions">
      <h3>总结论</h3>
      <div class="overview__cards">
        <article v-for="item in conclusions" :key="item.hazard" class="overview__card" :data-level="item.levelCode">
          <header>
            <span class="overview__name">{{ item.name }}</span>
            <span class="overview__level">{{ item.levelCn }}</span>
          </header>
          <div class="overview__bar" role="img" :aria-label="`${item.name}：${item.levelCn}`">
            <span v-for="(label, index) in ['低', '中等', '高']" :key="label" :data-active="item.levelRank >= index + 1">
              {{ label }}
            </span>
          </div>
          <p class="overview__reason">{{ item.headline || item.reason }}</p>
          <p v-if="item.gaps.length" class="overview__gap">缺：{{ item.gaps.join('、') }}</p>
          <p v-if="item.error" class="overview__error">{{ item.error }}</p>
        </article>
      </div>
      <p class="overview__note">
        定性危险性研判，不是正式风险等级（正式等级需标定过的定量模型）；各灾种独立研判，不合并成单一结论。
      </p>
    </section>

    <!-- 3. 总建议（按五类归并，思维导图式缩进） -->
    <section class="overview__block" data-testid="overview-advice">
      <h3>总建议</h3>
      <div v-for="group in adviceGroups" :key="group.kind" class="overview__tree">
        <div class="overview__branch">{{ group.kind }}</div>
        <ul>
          <li v-for="(item, index) in group.items" :key="index">
            <span class="overview__text">{{ item.text }}</span>
            <span class="overview__tags">
              <span v-for="hazard in item.hazards" :key="hazard" class="overview__tag">{{ hazard }}</span>
            </span>
            <div v-if="item.basis" class="overview__basis">{{ item.basis }}</div>
          </li>
        </ul>
      </div>
      <p v-if="adviceGroups.length === 0" class="overview__note">本次没有生成建议。</p>
      <p class="overview__note">建议为待人工审核的草稿，审核通过后才作为正式建议。</p>
    </section>

    <!-- 4. 需要补充的数据 -->
    <section class="overview__block" data-testid="overview-requests">
      <h3>需要补充的数据</h3>
      <ul class="overview__requests">
        <li v-for="(item, index) in dataRequests" :key="index">
          <span class="overview__tag" :data-priority="item.priority">
            {{ item.priority === 'decisive' ? '决定性' : '辅助' }}
          </span>
          <strong>{{ item.item }}</strong>
          <span class="overview__tags">
            <span v-for="hazard in item.hazards" :key="hazard" class="overview__tag">{{ hazard }}</span>
          </span>
          <div v-if="item.hint" class="overview__basis">补充后可更精确：{{ item.hint }}</div>
        </li>
      </ul>
      <p v-if="dataRequests.length === 0" class="overview__note">本次没有识别出需要补充的数据项。</p>
    </section>

    <!-- 5. 其他要点 -->
    <section class="overview__block" data-testid="overview-highlights">
      <h3>其他要点</h3>
      <dl class="overview__meta">
        <div><dt>本地历史记录</dt><dd>{{ highlights.localCases }} 条</dd></div>
        <div><dt>跨区参考案例</dt><dd>{{ highlights.crossCases }} 条（仅作参考）</dd></div>
        <div><dt>学术/标准依据</dt><dd>{{ highlights.academic }} 条</dd></div>
        <div><dt>外部文献</dt><dd>{{ highlights.literature }} 篇</dd></div>
      </dl>
      <ul v-if="highlights.uncertainties.length" class="overview__list">
        <li v-for="(item, index) in highlights.uncertainties" :key="index">不确定性：{{ item }}</li>
      </ul>
    </section>

    <!-- 6. 各灾种明细：默认折叠，按需展开 -->
    <section class="overview__block">
      <h3>各灾种明细</h3>
      <details v-for="result in results" :key="result.hazard_type" class="overview__details">
        <summary>{{ hazardName(result.hazard_type) }}（{{ TASK_CN[result.task_status ?? ''] ?? result.task_status }}）</summary>
        <ReportDocument
          v-if="result.final_report?.report_document"
          :document="result.final_report.report_document"
          hide-shared
        />
        <p v-else class="overview__note">该灾种没有产出报告文档。</p>
      </details>
    </section>
  </section>
</template>

<style scoped>
.overview {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.overview__head {
  background: var(--aeg-color-card);
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 12px;
  padding: 16px 18px;
}

.overview__head h2 {
  margin: 0 0 10px;
  font-size: 18px;
}

.overview__meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px 18px;
  margin: 0;
}

.overview__meta dt {
  font-size: 12px;
  opacity: 0.7;
}

.overview__meta dd {
  margin: 2px 0 0;
  font-size: 13px;
}

.overview__banner {
  margin: 12px 0 0;
  padding: 8px 12px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--aeg-color-status-warning) 16%, transparent);
  font-size: 13px;
}

.overview__block {
  background: var(--aeg-color-card);
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 12px;
  padding: 14px 16px;
}

.overview__block h3 {
  margin: 0 0 12px;
  font-size: 15px;
}

.overview__cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}

.overview__card {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 12px 14px;
}

.overview__card header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}

.overview__name {
  font-size: 15px;
  font-weight: 600;
}

.overview__level {
  padding: 2px 12px;
  border-radius: 999px;
  font-size: 13px;
  background: var(--aeg-color-sunken);
}

.overview__card[data-level='medium'] .overview__level {
  background: color-mix(in srgb, var(--aeg-color-status-warning) 28%, transparent);
}

.overview__card[data-level='low'] .overview__level {
  background: color-mix(in srgb, var(--aeg-color-status-success) 26%, transparent);
}

.overview__bar {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  margin-bottom: 8px;
}

.overview__bar span {
  text-align: center;
  font-size: 12px;
  padding: 4px 0;
  border-radius: 4px;
  background: var(--aeg-color-sunken);
  opacity: 0.45;
}

.overview__bar span[data-active='true'] {
  opacity: 1;
  font-weight: 600;
  background: color-mix(in srgb, var(--aeg-color-status-warning) 30%, transparent);
}

.overview__reason {
  font-size: 12px;
  line-height: 1.5;
  margin: 0 0 4px;
}

.overview__gap {
  font-size: 12px;
  opacity: 0.75;
  margin: 0;
}

.overview__error {
  font-size: 12px;
  color: var(--aeg-color-status-danger);
  margin: 4px 0 0;
}

.overview__tree {
  margin: 8px 0 14px;
  padding-left: 12px;
  border-left: 2px solid var(--aeg-color-border-surface);
}

.overview__branch {
  font-weight: 600;
  font-size: 14px;
  margin-bottom: 6px;
}

.overview__tree ul {
  margin: 0;
  padding-left: 16px;
  font-size: 13px;
  line-height: 1.7;
}

.overview__text {
  margin-right: 8px;
}

.overview__tags {
  display: inline-flex;
  gap: 4px;
  flex-wrap: wrap;
}

.overview__tag {
  display: inline-block;
  padding: 0 8px;
  border-radius: 999px;
  font-size: 12px;
  background: var(--aeg-color-sunken);
}

.overview__tag[data-priority='decisive'] {
  background: color-mix(in srgb, var(--aeg-color-status-danger) 20%, transparent);
}

.overview__basis {
  font-size: 12px;
  opacity: 0.7;
}

.overview__requests {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.7;
}

.overview__requests li {
  margin-bottom: 10px;
}

.overview__list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
  opacity: 0.85;
}

.overview__note {
  font-size: 12px;
  opacity: 0.75;
  margin: 8px 0 0;
}

.overview__details {
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 8px;
}

.overview__details > summary {
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
}
</style>

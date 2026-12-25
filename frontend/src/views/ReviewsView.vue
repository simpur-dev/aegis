<script setup lang="ts">
/**
 * 人工审核（阶段 19 / P6，最小可用）。
 *
 * 审核人要看的是四件事：风险研判结果、证据来源、不确定性、待人工确认的问题；
 * 然后给出审核意见（通过 / 修改后通过 / 驳回 / 要求补充证据）。
 * 这里不做任何自动判定——状态迁移完全由人工动作驱动。
 */
import { nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { HAZARD_LABELS, type HazardType } from '@/api/types'

import PageHero from '@/components/PageHero.vue'

import {
  actOnReview,
  getReview,
  listReviews,
  REVIEW_ACTION_LABELS,
  REVIEW_STATUS_LABELS,
  type ReviewAction,
  ReviewApiError,
  type ReviewSummary,
  type ReviewItem,
} from '@/api/hazardsReview'

const route = useRoute()
const router = useRouter()
const detailRef = ref<HTMLElement | null>(null)
let selection = 0
const items = ref<ReviewSummary[]>([])
const personalKey = ref('')
const needsKey = ref(false)
const current = ref<ReviewItem | null>(null)
const loading = ref(false)
const error = ref('')
const reviewer = ref('')
const note = ref('')
const editableAdvice = ref<string[]>([])
const submitting = ref(false)

async function load(): Promise<void> {
  loading.value = true
  try {
    items.value = (await listReviews()).items
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

function selectReview(id: string): void {
  if (route.query.review === id) void open(id)
  else void router.push({ query: { review: id } })
}

function title(item: ReviewSummary): string {
  const type = HAZARD_LABELS[item.hazard_type as HazardType] ?? item.hazard_type
  return [item.region || '区域未指定', type, item.kind === 'warning' ? '风险提示' : '防范建议'].join(' · ')
}

async function open(id: unknown): Promise<void> {
  const request = ++selection
  current.value = null
  personalKey.value = ''
  editableAdvice.value = []
  note.value = ''
  error.value = ''
  if (id === undefined) return
  if (typeof id !== 'string' || !/^rev_[a-f0-9]{16}$/.test(id)) {
    error.value = '审核编号无效，请从队列重新选择。'
    return
  }
  try {
    const detail = await getReview(id)
    if (request !== selection) return
    current.value = detail
    editableAdvice.value = (detail.advice ?? []).map((item) => item.text)
    await nextTick()
    detailRef.value?.focus({ preventScroll: true })
    detailRef.value?.scrollIntoView?.({ block: 'start' })
  } catch (err) {
    if (request === selection) error.value = err instanceof Error ? err.message : String(err)
  }
}

watch(
  () => route.query.review,
  (id) => void open(id),
  { immediate: true },
)

async function submit(action: ReviewAction): Promise<void> {
  if (!current.value || submitting.value) return
  const selected = current.value
  const request = selection
  if (action === 'modify' && editableAdvice.value.some((text) => !text.trim())) {
    error.value = '请填写完整建议后再通过'
    return
  }
  if (action !== 'modify' && editableAdvice.value.some((text, index) => text !== selected.advice[index]?.text)) {
    error.value = '建议已修改，请选择“修改后通过”或先还原修改。'
    return
  }
  if (reviewer.value.trim() === '') {
    error.value = '请填写审核人姓名'
    return
  }
  submitting.value = true
  error.value = ''
  try {
    const advice =
      action === 'modify'
        ? editableAdvice.value.map((text, index) => ({ ...selected.advice[index], text: text.trim() }))
        : undefined
    const updated = await actOnReview(
      current.value.review_id,
      {
        action,
        reviewer: reviewer.value.trim(),
        advice,
        note: note.value.trim(),
        expected_revision: selected.history.length,
      },
      personalKey.value.trim(),
    )
    if (request !== selection) return
    note.value = ''
    current.value = updated
    editableAdvice.value = (updated.advice ?? []).map((item) => item.text)
    await load()
  } catch (err) {
    if (request === selection) {
      if (err instanceof ReviewApiError && err.status === 401) needsKey.value = true
      error.value = err instanceof Error ? err.message : String(err)
    }
  } finally {
    personalKey.value = ''
    submitting.value = false
  }
}

const sourceLabels: Record<string, string> = {
  historical_case_count: '本地历史案例',
  region_scope: '研究范围',
  cross_region_count: '跨区参考',
  academic_count: '学术资料',
  unverified_count: '待核实资料',
  literature_count: '文献记录',
  data_gaps: '数据缺口',
}
const analysisLabels: Record<string, string> = {
  undetermined: '暂不能判定',
  insufficient: '不足',
  sufficient: '充分',
  partial: '部分充分',
  high: '高',
  medium: '中',
  low: '低',
  unknown: '未知',
  moderate: '中等',
}
function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '暂无'
  if (Array.isArray(value)) return value.map(displayValue).join('、') || '无'
  if (typeof value === 'object') {
    const scope = value as { region?: string; mode?: string }
    if (scope.region) return scope.region + (scope.mode === 'spatial' ? '（空间筛选）' : '')
    return Object.values(value).map(displayValue).join(' · ')
  }
  return analysisLabels[String(value)] ?? String(value)
}

function statusLabel(status: string): string {
  return REVIEW_STATUS_LABELS[status] ?? status
}

function analysisOf(item: ReviewItem | null) {
  return item?.ai_analysis ?? {}
}

onMounted(load)
</script>

<template>
  <main class="review" data-testid="hazard-review">
    <PageHero title="人工审核" caption="核对研究结论与证据。审核结果仅用于研究报告，不会向现场发送告警或核签工单。" />

    <p v-if="error && !current" class="review__error" data-testid="review-error">{{ error }}</p>

    <section class="review__list" :class="{ compact: current }">
      <h2>审核队列（{{ items.length }}）</h2>
      <p v-if="loading">加载中…</p>
      <ul v-else data-testid="review-list">
        <li v-for="item in items" :key="item.review_id">
          <button
            type="button"
            class="review__item"
            :data-testid="`review-item-${item.review_id}`"
            :aria-current="current?.review_id === item.review_id"
            :disabled="submitting"
            @click="selectReview(item.review_id)"
          >
            <span>{{ title(item) }}</span>
            <span class="review__status">{{ statusLabel(item.status) }}</span>
            <span class="review__id">{{ item.review_id }}</span>
          </button>
        </li>
      </ul>
      <p v-if="!loading && items.length === 0" class="review__hint">当前没有待审核的建议草稿。</p>
    </section>

    <section v-if="current" ref="detailRef" class="review__detail" tabindex="-1" data-testid="review-detail">
      <RouterLink
        v-if="current.run_id"
        :to="{ name: 'workflow', query: { mode: 'research', run: current.run_id } }"
        data-testid="review-return"
        >← 返回对应研判报告</RouterLink
      >
      <RouterLink v-else :to="{ name: 'workflow', query: { mode: 'research' } }">← 打开智能体研究</RouterLink>
      <h2>{{ title(current) }} ｜ {{ statusLabel(current.status) }}</h2>
      <span class="review__id">{{ current.review_id }}</span>

      <h3>风险研判结果</h3>
      <p data-testid="review-outcome">
        结论状态：<strong>{{ analysisOf(current).assessment_outcome?.label ?? '（未给出）' }}</strong>
        <span v-if="analysisOf(current).assessment_outcome?.reason"
          >（{{ analysisOf(current).assessment_outcome?.reason }}）</span
        >
      </p>
      <p>
        研判等级：{{ displayValue(analysisOf(current).risk_level) }} · 证据充分度：{{
          displayValue(analysisOf(current).evidence_sufficiency)
        }}
      </p>
      <p v-if="analysisOf(current).level_reason">依据：{{ analysisOf(current).level_reason }}</p>

      <h3>证据来源</h3>
      <dl class="sources" data-testid="review-evidence">
        <template v-for="(value, key) in analysisOf(current).evidence_sources ?? {}" :key="key">
          <template v-if="key !== 'data_gaps'">
            <dt>{{ sourceLabels[key] ?? key }}</dt>
            <dd>{{ displayValue(value) }}</dd>
          </template>
        </template>
      </dl>
      <details v-if="analysisOf(current).evidence_sources?.data_gaps">
        <summary>查看数据缺口</summary>
        <p>{{ displayValue(analysisOf(current).evidence_sources?.data_gaps) }}</p>
      </details>

      <h3>不确定性</h3>
      <ul data-testid="review-uncertainties">
        <li v-for="(item, index) in analysisOf(current).uncertainties ?? []" :key="index">{{ item }}</li>
        <li v-for="(item, index) in analysisOf(current).missing_key_data ?? []" :key="`m-${index}`">
          待补数据：{{ item }}
        </li>
      </ul>

      <h3>待人工确认的问题</h3>
      <ul data-testid="review-questions">
        <li v-for="(item, index) in analysisOf(current).open_questions ?? []" :key="index">
          [{{ item.severity }}] {{ item.category }}：{{ item.description }}
        </li>
        <li v-for="(item, index) in analysisOf(current).unresolved_issues ?? []" :key="`u-${index}`">
          {{ item.agent }}｜{{ item.type }}：{{ item.message }}
        </li>
      </ul>

      <h3>建议草稿（可修改后通过）</h3>
      <ol data-testid="review-advice">
        <li v-for="(_, index) in editableAdvice" :key="index">
          <textarea v-model="editableAdvice[index]" rows="2"></textarea>
        </li>
      </ol>

      <h3>审核意见</h3>
      <label class="review__field">
        <span>审核人</span>
        <input v-model="reviewer" maxlength="64" data-testid="review-reviewer" placeholder="姓名" />
      </label>
      <label class="review__field">
        <span>意见</span>
        <textarea
          v-model="note"
          maxlength="600"
          rows="3"
          data-testid="review-note"
          placeholder="审核意见（必填建议写明理由）"
        ></textarea>
      </label>
      <label v-if="needsKey" class="review__field">
        <span>审核席位个人令牌 · 本次提交后清空</span>
        <input v-model="personalKey" type="password" autocomplete="off" />
      </label>
      <div v-if="error" class="review__error" role="alert" data-testid="review-error">
        {{ error }}
        <button type="button" @click="open(current.review_id)">重新读取审核单</button>
      </div>
      <div class="review__actions">
        <button
          v-for="action in ['approve', 'modify', 'reject', 'request_more_evidence', 'publish'] as ReviewAction[]"
          :key="action"
          type="button"
          :disabled="submitting || (action === 'publish' && current.status !== 'reviewed')"
          :data-testid="`review-action-${action}`"
          @click="submit(action)"
        >
          {{ REVIEW_ACTION_LABELS[action] }}
        </button>
      </div>

      <h3>审核历史</h3>
      <ul data-testid="review-history">
        <li v-for="(entry, index) in current.history ?? []" :key="index">
          {{ entry.at }}｜{{ entry.actor }}｜{{
            REVIEW_ACTION_LABELS[entry.action as ReviewAction] ??
            (entry.action === 'created' ? '登记草稿' : entry.action)
          }}｜{{ statusLabel(String(entry.status)) }}
          <span v-if="entry.note">｜{{ entry.note }}</span>
        </li>
      </ul>
    </section>
  </main>
</template>

<style scoped>
.review {
  max-width: 1100px;
  margin: 0 auto;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.review__list.compact ul {
  max-height: 220px;
  overflow-y: auto;
}
.review__list,
.review__detail {
  border: 1px solid var(--aeg-color-border-surface);
  background: var(--aeg-color-sunken);
  border-radius: 16px;
  padding: clamp(12px, 2vw, 22px);
  overflow-wrap: anywhere;
  scroll-margin-top: 16px;
}
.review__item[aria-current='true'],
.review__item:hover {
  border-color: var(--aeg-color-status-info);
}
.review__head h1 {
  margin: 0 0 6px;
  font-size: 20px;
}

.review__hint {
  font-size: 12px;
  opacity: 0.75;
  margin: 0;
}

.review__error {
  color: var(--aeg-color-status-danger);
  font-size: 13px;
}

.review__list ul,
.review__detail ul {
  margin: 6px 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.review__item {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  align-items: center;
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  margin: 4px 0;
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 8px;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.review__status {
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 10px;
  background: var(--aeg-color-sunken);
}

.review__id {
  font-family: monospace;
  font-size: 12px;
  opacity: 0.7;
  margin-left: auto;
}

.sources {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 6px 12px;
  margin-bottom: 10px;
}
.sources dt {
  color: var(--aeg-color-text-muted);
}
.sources dd {
  margin: 0;
}
.review__detail {
  line-height: 1.65;
}
.review__actions button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.review__detail h2 {
  font-size: 16px;
}

.review__detail h3 {
  font-size: 14px;
  margin: 14px 0 6px;
}

.review__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  margin-bottom: 10px;
}

.review__field input,
.review__field textarea,
.review__detail textarea {
  width: 100%;
  background: var(--aeg-color-sunken);
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: 6px;
  color: inherit;
  padding: 6px 8px;
  font-size: 13px;
}

.review__actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.review__actions button {
  padding: 6px 14px;
  border-radius: 6px;
  border: 1px solid var(--aeg-color-border-strong);
  background: transparent;
  color: inherit;
  cursor: pointer;
}
</style>

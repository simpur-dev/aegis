<script setup lang="ts">
/**
 * 人工审核（阶段 19 / P6，最小可用）。
 *
 * 审核人要看的是四件事：风险研判结果、证据来源、不确定性、待人工确认的问题；
 * 然后给出审核意见（通过 / 修改后通过 / 驳回 / 要求补充证据）。
 * 这里不做任何自动判定——状态迁移完全由人工动作驱动。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { account, canStart, enforced } from '@/api/access'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { HAZARD_LABELS, type HazardType } from '@/api/types'

import PageHero from '@/components/PageHero.vue'
import { vGlide } from '@/utils/tabGlide'
import { formatOperatingTime } from '@/utils/clock'

import {
  actOnReview,
  getReview,
  listReviews,
  REVIEW_ACTION_LABELS,
  REVIEW_STATUS_LABELS,
  type ReviewAction,
  ReviewApiError,
  type ReviewSummary,
  type ReviewStatus,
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
const reviewer = ref(enforced.value ? account.value : '')
const note = ref('')
const editableAdvice = ref<string[]>([])
const submitting = ref(false)

const queueError = ref('')
const loadedAt = ref('')
const locked = computed(() => current.value?.archived || current.value?.status === 'published' || !!current.value?.published_at)
const dirty = computed(() => !!current.value &&
  (!!note.value.trim() || (!locked.value && editableAdvice.value.some((value, i) => value !== current.value?.advice[i]?.text))))
const restored = ref(false)
function draftKey(item: ReviewItem): string {
  return 'aegis.review.draft.' + item.review_id
}
function clearDraft(item: ReviewItem): void {
  try { sessionStorage.removeItem(draftKey(item)) } catch { /* storage may be disabled */ }
  restored.value = false
}
function keepDraft(): boolean {
  if (enforced.value) return !dirty.value
  const item = current.value
  if (!item) return true
  if (!dirty.value) { clearDraft(item); return true }
  try {
    // Store only editable text for this tab and revision. Never persist the operator or token.
    sessionStorage.setItem(draftKey(item), JSON.stringify({
      revision: item.history.length, note: note.value, advice: locked.value ? [] : editableAdvice.value,
    }))
    return true
  } catch { return false }
}
function restoreDraft(item: ReviewItem): void {
  if (enforced.value) return
  try {
    const raw = sessionStorage.getItem(draftKey(item))
    if (!raw) return
    const draft = JSON.parse(raw)
    if (draft.revision !== item.history.length || typeof draft.note !== 'string' || draft.note.length > 600 ||
        !Array.isArray(draft.advice) || (!locked.value && draft.advice.length !== editableAdvice.value.length) ||
        !draft.advice.every((text: unknown) => typeof text === 'string' && text.length <= 800)) {
      clearDraft(item)
      return
    }
    note.value = draft.note
    if (!locked.value) editableAdvice.value = draft.advice
    restored.value = true
  } catch { clearDraft(item) }
}
function discardDraft(item: ReviewItem): void {
  clearDraft(item)
  note.value = ''
  editableAdvice.value = (item.advice ?? []).map(entry => entry.text)
}
function allowDiscard(): boolean {
  if (submitting.value) return false
  if (!dirty.value) return keepDraft()
  return window.confirm(keepDraft()
    ? '意见尚未提交，已在当前标签页暂存。确定离开这份审核单吗？'
    : '当前无法暂存意见，确定放弃本次编辑吗？')
}
onBeforeRouteLeave(allowDiscard)
onBeforeRouteUpdate((to, from) => to.query.review === from.query.review || allowDiscard())

const filters = [
  ['ai_draft', '待审核'], ['pending_more_evidence', '待补证'], ['reviewed', '待发布'],
  ['published', '已发布'], ['rejected', '已驳回'], ['all', '全部'],
] as const
type Filter = ReviewStatus | 'all'
const filter = ref<Filter>('ai_draft')
const total = ref(0)
const history = ref<string[]>([])
const nextAfter = ref<string | null>(null)
const pageLabel = computed(() => history.value.length + 1)
const pageTop = ref<HTMLElement | null>(null)
let queueRequest: AbortController | undefined
let retryTarget: { filter: Filter; history: string[] } | undefined

async function load(target = filter.value, pages: string[] = history.value): Promise<void> {
  queueRequest?.abort()
  const request = queueRequest = new AbortController()
  loading.value = true
  try {
    const result = await listReviews(target === 'all' ? undefined : target, pages.at(-1), request.signal)
    if (request.signal.aborted) return
    if (pages.length && !result.count) return await load(target, [])
    const changed = target !== filter.value || pages !== history.value
    filter.value = target
    history.value = pages
    items.value = result.items
    total.value = result.total ?? result.count
    nextAfter.value = result.next_after ?? null
    loadedAt.value = formatOperatingTime(new Date().toISOString()).slice(11)
    queueError.value = ''
    retryTarget = undefined
    if (changed) {
      const list = pageTop.value?.querySelector('ul')
      if (list) list.scrollTop = 0
      if ((pageTop.value?.getBoundingClientRect().top ?? 0) < 0) pageTop.value?.scrollIntoView({ block: 'start' })
    }
  } catch {
    if (request.signal.aborted) return
    retryTarget = { filter: target, history: pages }
    queueError.value = loadedAt.value
      ? '队列更新暂停，保留上次成功读取的结果。'
      : '暂时无法读取审核队列，请检查连接后重试。'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
function retryQueue(): void {
  if (loading.value) return
  if (retryTarget) void load(retryTarget.filter, retryTarget.history)
  else if (queueError.value) void load()
}
function refreshQueue(): void {
  if (queueError.value) retryQueue()
  else void load()
}
function nextPage(): void {
  if (nextAfter.value) void load(filter.value, [...history.value, nextAfter.value])
}
function reloadItem(id: string): void { if (allowDiscard()) void open(id) }

function selectReview(id: string): void {
  if (route.query.review === id) reloadItem(id)
  else void router.push({ query: { review: id } })
}

function title(item: ReviewSummary): string {
  const type = HAZARD_LABELS[item.hazard_type as HazardType] ?? item.hazard_type
  return [item.region || '区域未指定', type, item.kind === 'warning' ? '风险提示' : '防范建议'].join(' · ')
}

async function open(id: unknown): Promise<void> {
  const request = ++selection
  current.value = null
  restored.value = false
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
    if (!detail.archived) restoreDraft(detail)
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
  if (!canStart.value || !current.value || current.value.archived || submitting.value || (locked.value && action !== 'revise')) return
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
    clearDraft(selected)
    note.value = ''
    if (action === 'revise') {
      await load('ai_draft', [])
      submitting.value = false
      await router.push({ query: { ...route.query, review: updated.review_id } })
      return
    }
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

onMounted(() => {
  void load()
  window.addEventListener('online', retryQueue)
  window.addEventListener('pagehide', keepDraft)
})
onBeforeUnmount(() => {
  selection++
  queueRequest?.abort()
  window.removeEventListener('online', retryQueue)
  window.removeEventListener('pagehide', keepDraft)
})
</script>

<template>
  <main class="review" data-testid="hazard-review">
    <PageHero title="人工审核" caption="核对研究结论与证据。审核结果仅用于研究报告，不会向现场发送告警或核签工单。" />

    <p v-if="error && !current" class="review__error" data-testid="review-error">{{ error }}</p>

    <section ref="pageTop" class="review__list" :class="{ compact: current }" :aria-busy="loading">
      <div class="review__toolbar">
        <h2>审核队列<span v-if="loadedAt">（{{ total }}）</span></h2>
        <button type="button" data-testid="review-refresh" :disabled="loading" @click="refreshQueue">
          {{ loading ? '读取中…' : queueError ? '重试' : '刷新' }}
        </button>
      </div>
      <div v-glide class="review__filters" role="group" aria-label="审核状态">
        <button v-for="[value, label] in filters" :key="value" type="button"
          :aria-pressed="filter === value" :disabled="submitting" @click="load(value, [])">{{ label }}</button>
      </div>
      <p v-if="queueError" role="alert" class="review__error" data-testid="review-queue-error">{{ queueError }}</p>
      <small v-if="loadedAt" class="review__time">{{ loadedAt }} 更新 · 北京时间</small>
      <p v-if="loading && !loadedAt" role="status">正在读取审核队列…</p>
      <ul v-if="loadedAt" data-testid="review-list">
        <li v-for="item in items" :key="item.review_id">
          <button
            type="button"
            class="review__item"
            :data-testid="`review-item-${item.review_id}`"
            :aria-current="current?.review_id === item.review_id"
            :disabled="submitting"
            @click="selectReview(item.review_id)"
          >
            <strong>{{ title(item) }}</strong>
            <span class="review__status" :title="statusLabel(item.status)">{{ item.status === 'ai_draft' ? 'AI 草稿' : statusLabel(item.status) }}</span>
            <time :datetime="item.created_at">{{ formatOperatingTime(item.created_at).slice(0, 16) }}</time>
            <span class="review__id" :title="item.review_id">{{ item.review_id }}</span>
          </button>
        </li>
      </ul>
      <p v-if="loadedAt && !loading && !queueError && items.length === 0" class="review__hint">
        {{ filter === 'ai_draft' ? '当前没有待审核的建议草稿。' : '该状态下暂无审核记录。' }}
      </p>
      <nav v-if="nextAfter || history.length" class="review__pages" aria-label="审核队列翻页">
        <button type="button" :disabled="!history.length || loading" @click="load(filter, history.slice(0, -1))">上一页</button>
        <span role="status">第 {{ pageLabel }} 页 · 共 {{ total }} 条</span>
        <button type="button" :disabled="!nextAfter || loading" @click="nextPage">下一页</button>
      </nav>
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
      <p v-if="current.archived" class="review__hint" data-testid="review-archived">验收归档 · 仅供研究查阅，不参与审核和发布。</p>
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

      <p v-if="current.revision_of" class="review__hint">修订自 <button type="button" @click="selectReview(current.revision_of)">{{ current.revision_of }}</button></p>
      <h3>{{ current.archived ? '原始建议草稿' : locked ? '已发布建议' : '建议草稿（可修改后通过）' }}</h3>
      <ol data-testid="review-advice">
        <li v-for="(_, index) in editableAdvice" :key="index">
          <textarea :readonly="!canStart || locked || submitting" v-model="editableAdvice[index]" rows="2"></textarea>
        </li>
      </ol>

      <p v-if="restored" class="review__hint" role="status">
        已恢复当前标签页的未提交意见。<button type="button" @click="discardDraft(current)">清除草稿</button>
      </p>
      <p v-if="locked && !current.archived" class="review__hint" data-testid="review-published">已发布，原记录只读。修订将在独立草稿中进行，需重新审核。</p>
      <h3 v-if="canStart && !locked">审核意见</h3>
      <label v-if="canStart && !current.archived" class="review__field">
        <span>审核人</span>
        <input v-model="reviewer" :readonly="enforced" maxlength="64" data-testid="review-reviewer" placeholder="姓名" />
      </label>
      <label v-if="canStart && !locked" class="review__field">
        <span>意见</span>
        <textarea
          v-model="note"
          maxlength="600"
          rows="3"
          data-testid="review-note"
          placeholder="审核意见（必填建议写明理由）"
        ></textarea>
      </label>
      <label v-if="needsKey && !current.archived && !enforced" class="review__field">
        <span>审核席位个人令牌 · 本次提交后清空</span>
        <input v-model="personalKey" type="password" autocomplete="off" />
      </label>
      <div v-if="error" class="review__error" role="alert" data-testid="review-error">
        {{ error }}
        <button type="button" @click="reloadItem(current.review_id)">重新读取审核单</button>
      </div>
      <div v-if="canStart && !current.archived" class="review__actions">
        <button
          v-for="action in (locked ? ['revise'] : ['approve', 'modify', 'reject', 'request_more_evidence', 'publish']) as ReviewAction[]"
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

.review__filters, .review__pages {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 10px 0;
  flex-wrap: wrap;
}
.review__filters button, .review__pages button {
  color: inherit;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  cursor: pointer;
  min-height: 38px;
  padding: 6px 12px;
}
.review__filters button[aria-pressed='true'], .review__pages button:enabled:hover {
  background: linear-gradient(130deg, #24c4f332, #548eff29);
  box-shadow: inset 0 1px 10px #47cafa1a;
  border-color: var(--aeg-color-status-info);
}
.review__pages { justify-content: space-between; font-size: 13px; }
.review__pages button { border-color: var(--aeg-color-border-surface); }
.review__pages button:disabled { opacity: 0.5; cursor: default; }
.review .review__list ul { list-style: none; padding: 0; }
@media (max-width: 560px) {
  .review { padding: 10px; }
  .review__filters { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .review__filters button, .review__pages button { padding-inline: 5px; min-height: 44px; }
  .review__pages { font-size: 12px; }
  .review .review__item { gap: 5px 12px; }
  .review__item strong { width: 100%; }
  .review__item .review__id { display: none; }
  .review__toolbar h2 { font-size: 18px; }
}
.review__list.compact ul {
  max-height: 220px;
  overflow-y: auto;
}
.review__list,
.review__detail {
  border: 1px solid var(--aeg-color-border-surface);
  background:
    radial-gradient(ellipse 500px 180px at top left, var(--aeg-color-command-glow), transparent),
    var(--aeg-color-command-panel);
  border-radius: 16px;
  padding: clamp(12px, 2vw, 22px);
  overflow-wrap: anywhere;
  scroll-margin-top: 16px;
}
.review__item[aria-current='true'],
.review__item:hover {
  border-color: var(--aeg-color-status-info);
  background: color-mix(in srgb, var(--aeg-color-status-info) 10%, var(--aeg-color-command-raised));
}
.review__item[aria-current='true'] { box-shadow: inset 3px 0 var(--aeg-color-status-info); }
.review__time, .review__item time {
  color: var(--aeg-color-text-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.review__item time { margin-left: auto; }
.review__head h1 {
  margin: 0 0 6px;
  font-size: 20px;
}

.review__hint {
  font-size: 12px;
  opacity: 0.75;
  margin: 0;
}

.review__toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.review__toolbar h2 { margin: 0; }
.review__toolbar button {
  min-height: 40px;
  padding: 4px 14px;
  color: inherit;
  border: 1px solid var(--aeg-color-border-surface);
  background: var(--aeg-color-command-raised);
  border-radius: 10px;
  cursor: pointer;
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
  padding: 11px 12px;
  margin: 6px 0;
  border: 1px solid transparent;
  border-radius: 10px;
  background: var(--aeg-color-command-raised);
  color: inherit;
  cursor: pointer;
}

.review__status {
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--aeg-color-status-info) 13%, transparent);
}

.review__id {
  font-family: monospace;
  font-size: 12px;
  color: var(--aeg-color-text-muted);
  margin-left: 8px;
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

<script setup lang="ts">
/**
 * 人工审核（阶段 19 / P6，最小可用）。
 *
 * 审核人要看的是四件事：风险研判结果、证据来源、不确定性、待人工确认的问题；
 * 然后给出审核意见（通过 / 修改后通过 / 驳回 / 要求补充证据）。
 * 这里不做任何自动判定——状态迁移完全由人工动作驱动。
 */
import { onMounted, ref } from 'vue'

import PageHero from '@/components/PageHero.vue'

import {
  actOnReview,
  getReview,
  listReviews,
  REVIEW_ACTION_LABELS,
  REVIEW_STATUS_LABELS,
  type ReviewAction,
  type ReviewItem,
} from '@/api/hazardsReview'

const items = ref<ReviewItem[]>([])
const current = ref<ReviewItem | null>(null)
const loading = ref(false)
const error = ref('')
const reviewer = ref('')
const note = ref('')
const editableAdvice = ref<string[]>([])
const submitting = ref(false)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    items.value = (await listReviews()).items
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function open(reviewId: string): Promise<void> {
  error.value = ''
  try {
    const detail = await getReview(reviewId)
    current.value = detail
    editableAdvice.value = (detail.advice ?? []).map((item) => item.text)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

async function submit(action: ReviewAction): Promise<void> {
  if (!current.value) return
  if (reviewer.value.trim() === '') {
    error.value = '请填写审核人姓名'
    return
  }
  submitting.value = true
  error.value = ''
  try {
    const advice =
      action === 'modify'
        ? editableAdvice.value.map((text) => ({ text }))
        : undefined
    const updated = await actOnReview(current.value.review_id, {
      action,
      reviewer: reviewer.value.trim(),
      advice,
      note: note.value.trim(),
    })
    current.value = updated
    editableAdvice.value = (updated.advice ?? []).map((item) => item.text)
    await load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    submitting.value = false
  }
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
    <PageHero
      title="人工审核"
      caption="AI 建议草稿不是正式建议；只有审核通过并发布后才成为正式建议。审核单里列的是待审核的事实快照。"
    />

    <p v-if="error" class="review__error" data-testid="review-error">{{ error }}</p>

    <section class="review__list">
      <h2>审核队列（{{ items.length }}）</h2>
      <p v-if="loading">加载中…</p>
      <ul v-else data-testid="review-list">
        <li v-for="item in items" :key="item.review_id">
          <button type="button" class="review__item" :data-testid="`review-item-${item.review_id}`" @click="open(item.review_id)">
            <span>{{ item.hazard_type || '—' }}｜{{ item.region || '—' }}</span>
            <span class="review__status">{{ statusLabel(item.status) }}</span>
            <span class="review__id">{{ item.review_id }}</span>
          </button>
        </li>
      </ul>
      <p v-if="!loading && items.length === 0" class="review__hint">当前没有待审核的建议草稿。</p>
    </section>

    <section v-if="current" class="review__detail" data-testid="review-detail">
      <h2>{{ current.review_id }}｜{{ statusLabel(current.status) }}</h2>

      <h3>风险研判结果</h3>
      <p data-testid="review-outcome">
        结论状态：<strong>{{ analysisOf(current).assessment_outcome?.label ?? '（未给出）' }}</strong>
        <span v-if="analysisOf(current).assessment_outcome?.reason">（{{ analysisOf(current).assessment_outcome?.reason }}）</span>
      </p>
      <p>研判等级：{{ analysisOf(current).risk_level ?? '—' }}；证据充分度：{{ analysisOf(current).evidence_sufficiency ?? '—' }}</p>
      <p v-if="analysisOf(current).level_reason">依据：{{ analysisOf(current).level_reason }}</p>

      <h3>证据来源</h3>
      <ul data-testid="review-evidence">
        <li v-for="(value, key) in analysisOf(current).evidence_sources ?? {}" :key="key">
          {{ key }}：{{ typeof value === 'object' ? JSON.stringify(value) : value }}
        </li>
      </ul>

      <h3>不确定性</h3>
      <ul data-testid="review-uncertainties">
        <li v-for="(item, index) in analysisOf(current).uncertainties ?? []" :key="index">{{ item }}</li>
        <li v-for="(item, index) in analysisOf(current).missing_key_data ?? []" :key="`m-${index}`">待补数据：{{ item }}</li>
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
        <input v-model="reviewer" data-testid="review-reviewer" placeholder="姓名" />
      </label>
      <label class="review__field">
        <span>意见</span>
        <textarea v-model="note" rows="3" data-testid="review-note" placeholder="审核意见（必填建议写明理由）"></textarea>
      </label>
      <div class="review__actions">
        <button
          v-for="action in (['approve', 'modify', 'reject', 'request_more_evidence', 'publish'] as ReviewAction[])"
          :key="action"
          type="button"
          :disabled="submitting"
          :data-testid="`review-action-${action}`"
          @click="submit(action)"
        >
          {{ REVIEW_ACTION_LABELS[action] }}
        </button>
      </div>

      <h3>审核历史</h3>
      <ul data-testid="review-history">
        <li v-for="(entry, index) in current.history ?? []" :key="index">
          {{ entry.at }}｜{{ entry.actor }}｜{{ entry.action }}｜{{ entry.status }}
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

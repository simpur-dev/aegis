<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { REVIEW_STATUS_LABELS } from '@/api/hazardsReview'
import { formatOperatingTime } from '@/utils/clock'
import RunEvidence from '@/components/research/RunEvidence.vue'

const props = defineProps<{ rows: unknown; accepted?: boolean }>()
const emit = defineEmits<{ (event: 'navigate'): void }>()
type Item = Record<string, unknown>
const isItem = (item: unknown): item is Item => !!item && typeof item === 'object' && !Array.isArray(item)
const runs = computed(() => Array.isArray(props.rows) ? props.rows.filter(isItem).flatMap((row) => {
  const id = row.run_id
  if (typeof id !== 'string' || !/^run_[a-f0-9]{16}$/.test(id)) return []
  const reviews = Array.isArray(row.reviews) ? row.reviews.filter(isItem).flatMap((review) => {
    const reviewId = review.review_id
    if (typeof reviewId !== 'string' || !/^rev_[a-f0-9]{16}$/.test(reviewId)) return []
    return [{ id: reviewId, label: review.label, status: REVIEW_STATUS_LABELS[String(review.status)] ?? '待核实' }]
  }) : []
  return [{
    id, region: row.region, hazard: row.hazard_label, status: row.status_label, reviews,
    acceptance: row.origin === 'acceptance',
    hasEvidence: row.receipt_ref === '/api/v1/hazards/runs/' + id + '/evidence',
    created: typeof row.created_at === 'string' ? row.created_at : '',
    outcome: typeof row.outcome === 'string' ? row.outcome : '',
  }]
}) : [])
</script>

<template>
  <div class="research-receipt" :class="{ 'research-receipt--accepted': accepted }" data-testid="research-receipt">
    <div v-for="run in runs" :key="run.id" class="run">
      <RouterLink :to="{ name: 'workflow', query: { mode: 'research', run: run.id } }"
        data-testid="assistant-research-run" @click.exact="emit('navigate')">
        <strong>{{ run.region || '未指定区域' }} · {{ run.hazard || '未指定灾种' }}</strong>
        <span>{{ run.status || '状态待核实' }} ↗</span>
        <small>{{ run.id }}</small>
        <time v-if="run.created && !accepted" :datetime="run.created" title="北京时间">{{ run.acceptance ? '验收归档 · ' : '' }}创建于 {{ formatOperatingTime(run.created) }}</time>
        <em v-if="run.outcome">研究结果 · {{ run.outcome }}</em>
      </RouterLink>
      <RunEvidence v-if="run.hasEvidence && !accepted" :run-id="run.id" />
      <RouterLink v-for="review in run.reviews" :key="review.id"
        :to="{ name: 'reviews', query: { review: review.id } }" @click.exact="emit('navigate')">
        {{ review.label }} · {{ review.status }} ↗
      </RouterLink>
    </div>
    <span v-if="!Array.isArray(rows) || runs.length !== rows.length" role="alert">部分任务缺少有效编号，请前往研究页核对。</span>
    <RouterLink v-if="!runs.length" class="research-link" :to="{ name: 'workflow', query: { mode: 'research' } }"
      @click.exact="emit('navigate')">打开多智能体研究 →</RouterLink>
  </div>
</template>

<style scoped>
.research-receipt, .run { display: grid; gap: 8px; min-width: 0; }
.research-link {
  display: inline-flex;
  align-items: center;
  justify-self: start;
  min-height: 40px;
  padding: 0 14px;
  border-radius: var(--aeg-radius-md);
  border: 1px solid var(--aeg-color-brand-line);
  background: var(--aeg-color-brand-soft);
}
.research-receipt a {
  text-decoration: none;
  color: var(--aeg-color-overview-accent);
}
.research-receipt a:hover { text-decoration: underline; }
.run {
  padding: 10px 12px;
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: 12px;
  background: var(--assistant-card-fill, var(--aeg-color-card));
}
.research-receipt--accepted .run {
  border-color: var(--aeg-color-brand-line);
  background: var(--aeg-color-brand-soft);
}
.run a {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  justify-content: space-between;
  overflow-wrap: anywhere;
  line-height: 1.5;
}
.run small, .run time { color: var(--assistant-copy, var(--aeg-color-text-secondary)); font-size: 13px; }
.run small { font-family: var(--aeg-font-mono, monospace); }
.run small, .run em { flex-basis: 100%; }
.run em { font-style: normal; color: var(--aeg-color-text); }
.run span { white-space: nowrap; }
.run strong { min-width: 0; }
.research-receipt--accepted .run small { color: var(--aeg-color-text); }
</style>

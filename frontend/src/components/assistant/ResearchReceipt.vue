<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { AssistantFrame } from '@/api/assistant'
import { REVIEW_STATUS_LABELS } from '@/api/hazardsReview'

const props = defineProps<{ frames: readonly AssistantFrame[]; decisions: Record<string, unknown> }>()
const emit = defineEmits<{ (event: 'navigate'): void }>()
type Item = Record<string, unknown>
const isItem = (item: unknown): item is Item => !!item && typeof item === 'object' && !Array.isArray(item)
const rows = computed(() => {
  for (const frame of props.frames) {
    if (frame.type === 'result' && frame.action === 'research.query') return frame.research_runs
    if (frame.type !== 'proposal' || frame.action !== 'research.start') continue
    const decision = props.decisions[frame.action_id]
    if (!isItem(decision) || decision.kind !== 'result' || !isItem(decision.result)) continue
    const result = decision.result
    if (result.status === 'executed' && isItem(result.result)) return result.result.research_runs
  }
  return null
})
const runs = computed(() => Array.isArray(rows.value) ? rows.value.filter(isItem).flatMap((row) => {
  const id = row.run_id
  if (typeof id !== 'string' || !/^run_[a-f0-9]{16}$/.test(id)) return []
  const reviews = Array.isArray(row.reviews) ? row.reviews.filter(isItem).flatMap((review) => {
    const reviewId = review.review_id
    if (typeof reviewId !== 'string' || !/^rev_[a-f0-9]{16}$/.test(reviewId)) return []
    return [{ id: reviewId, label: review.label, status: REVIEW_STATUS_LABELS[String(review.status)] ?? '待核实' }]
  }) : []
  return [{ id, region: row.region, hazard: row.hazard_label, status: row.status_label, reviews }]
}) : [])
</script>

<template>
  <div v-if="Array.isArray(rows)" class="research-receipt" data-testid="research-receipt">
    <div v-for="run in runs" :key="run.id" class="run">
      <RouterLink :to="{ name: 'workflow', query: { mode: 'research', run: run.id } }"
        data-testid="assistant-research-run" @click.exact="emit('navigate')">
        <strong>{{ run.region || '未指定区域' }} · {{ run.hazard }}</strong>
        <span>{{ run.status }} ↗</span>
        <small>{{ run.id }}</small>
      </RouterLink>
      <RouterLink v-for="review in run.reviews" :key="review.id"
        :to="{ name: 'reviews', query: { review: review.id } }" @click.exact="emit('navigate')">
        {{ review.label }} · {{ review.status }} ↗
      </RouterLink>
    </div>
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
.run a { display: flex; flex-wrap: wrap; gap: 4px 10px; justify-content: space-between; overflow-wrap: anywhere; }
.run small { flex-basis: 100%; color: var(--assistant-copy, var(--aeg-color-text-secondary)); font-family: monospace; }
</style>

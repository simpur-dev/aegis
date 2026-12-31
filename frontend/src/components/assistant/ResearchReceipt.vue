<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { REVIEW_STATUS_LABELS } from '@/api/hazardsReview'
import { formatOperatingTime } from '@/utils/clock'
import RunEvidence from '@/components/research/RunEvidence.vue'

const props = defineProps<{ rows: unknown; accepted?: boolean; comparison?: unknown }>()
const emit = defineEmits<{ navigate: []; ask: [text: string] }>()
type Item = Record<string, unknown>
const isItem = (item: unknown): item is Item => !!item && typeof item === 'object' && !Array.isArray(item)
const comparison = computed(() => isItem(props.comparison) ? props.comparison : null)
const entries = (value: unknown): Item[] => Array.isArray(value) ? value.filter(isItem) : []
const agentNames: Record<string,string> = { data_agent: '数据', research_agent: '研究', feedback_agent: '反馈',
  warning_agent: '预警', risk_agent: '风险', simulation_agent: '模拟' }
const stateNames: Record<string,string> = { success: '成功', no_issues: '未发现问题', failed: '失败', skipped: '跳过' }
const describe = (state: unknown) => stateNames[String(state)] || state || '无记录'
function measurement(value: unknown, unit: unknown) {
  return typeof value === 'number' && Number.isFinite(value) ? value + ' ' + (unit || '') : '缺测'
}
const runs = computed(() => Array.isArray(props.rows) ? props.rows.filter(isItem).flatMap((row) => {
  const id = row.run_id
  if (typeof id !== 'string' || !/^run_[a-f0-9]{16}$/.test(id)) return []
  const reviews = Array.isArray(row.reviews) ? row.reviews.filter(isItem).flatMap((review) => {
    const reviewId = review.review_id
    if (typeof reviewId !== 'string' || !/^rev_[a-f0-9]{16}$/.test(reviewId)) return []
    return [{ id: reviewId, label: review.label, status: REVIEW_STATUS_LABELS[String(review.status)] ?? '待核实' }]
  }) : []
  const snapshot = entries(comparison.value?.runs).find(item => item.run_id === id)
  return [{
    snapshot, quality: isItem(snapshot?.quality) ? snapshot.quality : null,
    id, region: row.region, hazard: row.hazard_label, study: row.study_label, status: row.status_label, reviews,
    batches: Array.isArray(snapshot?.batches) ? snapshot.batches.filter((v): v is string => typeof v === 'string' && /^register_[a-f0-9]{32}$/.test(v)) : [],
    acceptance: row.origin === 'acceptance',
    hasEvidence: row.receipt_ref === '/api/v1/hazards/runs/' + id + '/evidence',
    created: typeof row.created_at === 'string' ? row.created_at : '',
    outcome: typeof row.outcome === 'string' ? row.outcome : '',
  }]
}) : [])
</script>

<template>
  <div class="research-receipt" :class="{ 'research-receipt--accepted': accepted }" data-testid="research-receipt">
    <section v-if="comparison" class="compare" aria-label="研究对比" data-testid="run-comparison">
      <strong>{{ comparison.state === 'verified' ? '两次研究对比' : '选择可比任务' }}</strong>
      <button v-for="suggestion in entries(comparison.suggestions)" :key="String(suggestion.label)" class="compare__retry"
        type="button" @click="emit('ask', String(suggestion.question))">对比{{ suggestion.label }} ↗</button>
      <template v-if="comparison.state === 'verified'">
        <table v-if="entries(comparison.metrics).length" class="compare__metrics">
          <thead><tr><th>报告指标</th><th>第一项</th><th>第二项</th></tr></thead>
          <tbody><tr v-for="metric in entries(comparison.metrics)" :key="String(metric.label) + '/' + metric.unit">
            <th scope="row">{{ metric.label }}<small v-if="metric.changed"> · 变化</small></th>
            <td>{{ measurement(metric.first, metric.unit) }}</td><td>{{ measurement(metric.second, metric.unit) }}</td>
          </tr></tbody>
        </table>
        <small v-if="Number(comparison.metric_count) > 20">展示前 20 项，完整指标见原报告。</small>
        <details>
          <summary>核对智能体状态与产物 · {{ entries(comparison.stages).length }} 个环节</summary>
          <p v-for="item in entries(comparison.stages)" :key="String(item.agent)" class="compare__stage">
          <b>{{ agentNames[String(item.agent)] || item.agent }}</b>
          <span>{{ describe(item.first) }} / {{ describe(item.second) }}</span>
          <span>{{ item.changed === null ? '产物不全' : item.changed ? '摘要不同' : '摘要相同' }}</span>
          <small v-if="Array.isArray(item.fields) && item.fields.length" style="flex-basis: 100%">变化字段 · {{ item.fields.join('、') }}</small>
          </p>
          <small>按下方任务顺序对照。产物摘要包含运行信息，时间变化也可能影响摘要。</small>
        </details>
        <details v-if="entries(comparison.changes).length" :open="entries(comparison.changes).some(change => Array.isArray(change.citations))">
          <summary>输入差异 · {{ comparison.change_count }} 项</summary>
          <div v-for="(change, i) in entries(comparison.changes)" :key="i" class="compare__change">
            <strong>{{ change.change }}</strong>
            <p>{{ change.file }}</p>
            <template v-if="Array.isArray(change.citations)">
              <div v-for="(group, side) in change.citations" :key="side" class="compare__citation">
                <b>{{ side === 0 ? '第一项' : '第二项' }}</b>
                <div>
                  <p v-for="(citation, n) in entries(group)" :key="n">
                    {{ citation.locator || ('第 ' + citation.page + ' 页') }}<span v-if="citation.section"> · {{ citation.section }}</span>
                    <span v-if="citation.topic"> · {{ citation.topic }}</span>
                  </p>
                </div>
              </div>
            </template>
            <small v-else>{{ change.step }}</small>
          </div>
          <small v-if="Number(comparison.change_count) > 12">仅展示前 12 项，完整输入见各任务回执。</small>
        </details>
      </template>
    </section>
    <div v-for="(run, index) in runs" :key="run.id" class="run">
      <RouterLink :to="{ name: 'workflow', query: { mode: 'research', run: run.id } }"
        data-testid="assistant-research-run" @click.exact="emit('navigate')">
        <strong>{{ run.snapshot ? '第 ' + (index + 1) + ' 项 · ' : '' }}{{ run.region || '未指定区域' }} · {{ run.hazard || '未指定灾种' }}</strong>
        <span>{{ run.status || '状态待核实' }} ↗</span>
        <small v-if="run.study">{{ run.study }}</small>
        <small>{{ run.id }}</small>
        <time v-if="run.created && !accepted" :datetime="run.created" title="北京时间">{{ run.acceptance ? '验收归档 · ' : '' }}创建于 {{ formatOperatingTime(run.created) }}</time>
        <em v-if="run.outcome">研究结果 · {{ run.outcome }}</em>
      </RouterLink>
      <RunEvidence v-if="run.hasEvidence && !accepted" :run-id="run.id" />
      <div v-if="run.snapshot" class="compare__source">
        <b>{{ run.snapshot.outcome || '结论标签未记录' }}</b>
        <p>{{ run.snapshot.reason || '未记录结论依据' }}</p>
        <span v-if="run.quality && run.quality.total_input != null">
          输入 {{ run.quality.total_input }} · 保留 {{ run.quality.total_output ?? '未知' }} · 去重 {{ run.quality.duplicates_removed ?? '未知' }}
        </span>
        <details>
          <summary>核对版本与批次</summary>
          <p>登记版本 · {{ run.snapshot.version }}</p>
          <p>清单版本 · {{ run.snapshot.manifest }}</p>
          <p v-if="Array.isArray(run.snapshot.batches)">处理批次 · {{ run.snapshot.batches.join('、') }}</p>
        </details>
        <RouterLink v-for="batch in run.batches" :key="batch" :to="{ path: '/data-processing',
          query: { research_run: run.id, research_batch: batch, research_version: String(run.snapshot.version) } }"
          @click.exact="emit('navigate')">查看本次处理批次 ↗</RouterLink>
      </div>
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
.compare__metrics { width: 100%; margin-block: 8px; border-spacing: 0; table-layout: fixed; font-variant-numeric: tabular-nums; }
.compare__metrics th, .compare__metrics td { text-align: right; padding: 6px 8px; border-bottom: 1px solid var(--aeg-color-border-surface); }
.compare__metrics tr > :first-child { width: 38%; text-align: left; }
.compare__metrics thead { color: var(--aeg-color-overview-accent); background: var(--aeg-color-brand-soft); }
.compare__metrics small { color: var(--aeg-color-overview-accent); }
@media (max-width: 540px) {
  .compare__metrics th, .compare__metrics td { padding-inline: 3px; font-size: 12px; }
  .compare, .compare__source { padding-inline: 4px; }
}
.compare__retry { padding: 9px; border-radius: 10px; margin: 4px; border: 1px solid var(--aeg-color-brand-line);
  cursor: pointer; color: var(--aeg-color-overview-accent); background: var(--aeg-color-brand-soft); }
.compare, .compare__source { padding: 12px 14px; font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
.compare p, .compare__source p { margin: 4px 0; }
.compare__change { margin: 4px 0 8px; padding: 10px 12px; background: var(--aeg-color-brand-soft); border-radius: 10px; }
.compare__citation { display: flex; gap: 10px; align-items: baseline; border-top: 1px solid var(--aeg-color-border-surface); }
.compare__citation b { flex: none; color: var(--aeg-color-overview-accent); }
.compare__stage { display: flex; align-items: baseline; gap: 6px 12px; flex-wrap: wrap; border-bottom: 1px solid var(--aeg-color-border-surface); padding: 6px 0; }
.compare__stage b { flex: 1; }
.compare summary, .compare__source summary { color: var(--aeg-color-overview-accent); cursor: pointer; padding: 8px 0; }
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

<script setup lang="ts">
/**
 * 单个研究 Agent 的运行结果：状态、耗时/尝试、错误、交付物。
 *
 * 状态与错误**只读来自后端报告**（`agent_status` / `agent_call_log` / `error_history`），
 * 前端不编状态、不算耗时、不臆造错误定位——这些字段在闭环报告里就是真源。
 */
import { computed } from 'vue'

import type { AgentCallLogEntry, ErrorHistoryEntry } from '@/api/hazards'
import { agentStatusLabel, errorTypeLabel, type AgentMeta } from './agents'

const props = defineProps<{
  agent: AgentMeta
  status?: string
  present?: boolean
  retries?: number
  calls?: AgentCallLogEntry[]
  errors?: ErrorHistoryEntry[]
  result?: Record<string, unknown>
  /** Mock 替身报告：后端只回状态、不回交付物。 */
  mock?: boolean
}>()

type Tone = 'ok' | 'warn' | 'idle' | 'bad'

const TONES: Record<string, Tone> = {
  success: 'ok',
  draft: 'ok',
  no_issues: 'ok',
  uncertain: 'warn',
  issues_found: 'warn',
  needs_review: 'warn',
  partial: 'warn',
  provided: 'warn',
  insufficient_evidence: 'warn',
  failed: 'bad',
  skipped: 'idle',
  not_run: 'idle',
}

const tone = computed<Tone>(() => TONES[props.status ?? 'not_run'] ?? 'idle')
const label = computed(() => agentStatusLabel(props.status ?? 'not_run'))

function elapsedOf(call: AgentCallLogEntry): string {
  const seconds = call.elapsed_s
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  return seconds < 1 ? `${Math.round(seconds * 1000)}ms` : `${seconds.toFixed(1)}s`
}

/** 最近一次尝试的耗时；没有调用记录就不写，不编一个 0。 */
const lastCall = computed<AgentCallLogEntry | null>(() => props.calls?.at(-1) ?? null)
const attempts = computed<number>(() => {
  const fromLog = props.calls?.reduce((max, call) => Math.max(max, call.attempt), 0)
  return fromLog ?? 0
})

const MAX_OUTPUT_CHARS = 4_000
const outputText = computed<string>(() => {
  const result = props.result
  if (result === undefined || Object.keys(result).length === 0) return ''
  const text = JSON.stringify(result, null, 2)
  return text.length > MAX_OUTPUT_CHARS ? `${text.slice(0, MAX_OUTPUT_CHARS)}\n…（已截断）` : text
})

/** 交付物为空时，说清是哪一种：跳过/失败/mock/后端没带回内容——不要一律说"没结果"。 */
const emptyHint = computed<string>(() => {
  const status = props.status ?? 'not_run'
  if (status === 'skipped') return '本环节本次被跳过（未参与运行）。'
  if (status === 'not_run') return '本环节本次未运行。'
  if (status === 'failed') return '本环节失败，未产出交付物。'
  if (props.mock) return 'Mock 替身报告：本环节只有状态，未产出真实交付物。'
  return '后端未随报告带回该环节的交付物内容；可展开下方「完整报告（原始 JSON）」查看原始返回。'
})
</script>

<template>
  <section class="agent-result" :data-accent="agent.accent" :data-tone="tone">
    <header class="agent-result__head">
      <span class="agent-result__dot" aria-hidden="true"></span>
      <span class="agent-result__name">{{ agent.name }}</span>
      <code class="agent-result__id">{{ agent.id }}</code>
      <span class="agent-result__state" :class="`is-${tone}`">{{ label }}</span>
    </header>

    <dl class="agent-result__meta">
      <template v-if="attempts > 0">
        <div><dt>尝试</dt><dd>{{ attempts }} 次</dd></div>
        <div><dt>最近耗时</dt><dd>{{ lastCall ? elapsedOf(lastCall) : '—' }}</dd></div>
      </template>
      <div v-if="retries !== undefined && retries > 0"><dt>重试</dt><dd>{{ retries }} 次</dd></div>
      <div v-else-if="retries !== undefined"><dt>重试</dt><dd>0 次</dd></div>
      <div v-if="present === false"><dt>结果</dt><dd>未获得</dd></div>
    </dl>

    <ul v-if="errors !== undefined && errors.length > 0" class="agent-result__errors">
      <li v-for="(error, index) in errors" :key="index">
        <span class="agent-result__err-type">{{ errorTypeLabel(error.error_type) }}</span>
        <span class="agent-result__err-msg" :title="error.message">{{ error.message }}</span>
      </li>
    </ul>

    <details v-if="outputText !== ''" class="agent-result__output">
      <summary class="agent-result__output-label">查看交付物</summary>
      <pre class="agent-result__pre">{{ outputText }}</pre>
    </details>
    <p v-else-if="(errors?.length ?? 0) === 0" class="agent-result__empty">{{ emptyHint }}</p>
  </section>
</template>

<style scoped>
.agent-result {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s3);
  border: 1px solid color-mix(in srgb, var(--agent-accent) 30%, var(--aeg-color-border));
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-overview-tile);
}
.agent-result[data-accent='teal'] { --agent-accent: var(--aeg-color-editor-accent-teal); }
.agent-result[data-accent='amber'] { --agent-accent: var(--aeg-color-editor-accent-amber); }
.agent-result[data-accent='violet'] { --agent-accent: var(--aeg-color-editor-accent-violet); }
.agent-result[data-accent='rose'] { --agent-accent: var(--aeg-color-editor-accent-rose); }
.agent-result[data-accent='blue'] { --agent-accent: var(--aeg-color-editor-accent-blue); }
.agent-result__head {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
  min-width: 0;
}
.agent-result__dot {
  flex: 0 0 auto;
  width: 9px;
  height: 9px;
  border-radius: var(--aeg-radius-pill);
  background: var(--agent-accent);
}
.agent-result__name {
  font-size: var(--aeg-font-base);
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.agent-result__id {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aeg-color-text-muted);
  font-size: 10px;
}
.agent-result__state {
  margin-left: auto;
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: var(--aeg-radius-pill);
  font-size: var(--aeg-font-xs);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
}
.agent-result__state.is-ok {
  background: var(--aeg-tag-green-bg);
  color: var(--aeg-tag-green-text);
}
.agent-result__state.is-warn {
  background: var(--aeg-tag-orange-bg);
  color: var(--aeg-tag-orange-text);
}
.agent-result__state.is-idle {
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-muted);
}
.agent-result__state.is-bad {
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
}
.agent-result__meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--aeg-space-s3);
  margin: 0;
}
.agent-result__meta div {
  display: inline-flex;
  gap: 6px;
}
.agent-result__meta dt {
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
}
.agent-result__meta dd {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
  font-variant-numeric: tabular-nums;
}
.agent-result__errors {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: var(--aeg-space-s2);
  list-style: none;
  border: 1px solid var(--aeg-tag-red-line);
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-tag-red-bg);
}
.agent-result__errors li {
  display: flex;
  gap: var(--aeg-space-s2);
  font-size: var(--aeg-font-xs);
}
.agent-result__err-type {
  flex: 0 0 auto;
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-tag-red-text);
}
.agent-result__err-msg {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aeg-tag-red-text);
}
.agent-result__output {
  padding: 0 var(--aeg-space-s2) 0 0;
}
.agent-result__output-label {
  min-height: 32px;
  padding-block: 7px;
  color: var(--aeg-color-brand-hover);
  font-size: var(--aeg-font-xs);
  cursor: pointer;
}
.agent-result__pre {
  max-height: 260px;
  margin: 0;
  padding: var(--aeg-space-s2);
  overflow: auto;
  border-radius: var(--aeg-radius-sm);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-size: 10px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
.agent-result__empty {
  margin: 0;
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
}
</style>

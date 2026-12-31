<script setup lang="ts">
import { computed, ref, shallowRef, watch, onBeforeUnmount } from 'vue'
import { getRunEvidence, type RunEvidence } from '@/api/hazardsRuns'
import { accessRevision, accessSignal } from '@/api/access'

const props = defineProps<{ runId: string; version?: string; batch?: string; inputIndex?: number; fingerprint?: string }>()
const evidence = shallowRef<RunEvidence>()
// Move the selected receipt above other files without renumbering the frozen input list.
const inputs = computed(() => {
  const rows = (evidence.value?.inputs ?? []).map((item, index) => ({ item, index }))
  if (props.inputIndex !== undefined && rows[props.inputIndex]) {
    rows.unshift(...rows.splice(props.inputIndex, 1))
  }
  return rows
})
const error = ref('')
const pending = ref(false)
const labels = { verified: '已核验', partial: '部分可核验', unavailable: '无可核验记录' }

let request = 0
onBeforeUnmount(() => { request++ })
watch([() => props.runId, () => props.version, () => props.batch, () => props.inputIndex, () => props.fingerprint, accessRevision], () => {
  request++
  error.value = ''
  evidence.value = undefined
  pending.value = false
  if (props.batch) void load()
}, { immediate: true })

async function load() {
  if (evidence.value || pending.value) return
  const { runId, version, batch, inputIndex, fingerprint } = props
  const current = ++request
  const signal = accessSignal()
  pending.value = true
  error.value = ''
  try {
    const result = await getRunEvidence(runId)
    if (signal.aborted || request !== current) return
    if (result.run_id !== runId || !Object.hasOwn(labels, result.status) || !Array.isArray(result.inputs) || !Array.isArray(result.outputs)) throw new Error()
    if (batch || version) {
      if (!batch || !version || version !== result.input_version || result.status !== 'verified' ||
          !result.inputs.length || !result.inputs.every(row => row.batch_id === batch)) {
        error.value = '任务、版本与批次无法同时核实，已停止展示。请回到研究任务核对。'
        return
      }
    }
    if (inputIndex !== undefined || fingerprint !== undefined) {
      const row = inputIndex !== undefined ? result.inputs[inputIndex] : undefined
      if (!batch || !row || !fingerprint || (row.excerpt_sha256 || row.sha256) !== fingerprint) {
        error.value = '差异输入与原回执不一致，已停止定位。请返回助手重新核对。'
        return
      }
    }
    evidence.value = result
  } catch {
    if (!signal.aborted && request === current) error.value = '无法核对该任务的回执，请检查项目权限后重新展开。'
  } finally {
    if (!signal.aborted && request === current) pending.value = false
  }
}
</script>

<template>
  <details class="evidence" data-testid="run-evidence" :open="batch ? true : undefined" @toggle="($event.target as HTMLDetailsElement).open && load()">
    <summary>数据与处理回执<span v-if="evidence"> · {{ labels[evidence.status] }}</span></summary>
    <p v-if="pending" role="status">正在核对研究输入…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="evidence">
      <p v-if="evidence.reason">{{ evidence.reason }}</p>
      <p v-if="evidence.input_version">输入版本 <code>{{ evidence.input_version }}</code></p>
      <details v-for="{item, index} in inputs" :key="index" :open="index === inputIndex || undefined"
        :class="{ 'evidence__selected': index === inputIndex }">
        <summary><strong v-if="index === inputIndex">本次差异 · </strong>{{ item.dataset_id }} · {{ item.agent }} · {{ item.step }}</summary>
        <p>原件 {{ item.file }} <strong v-if="item.page">{{ item.file.endsWith('.doc') ? '转换版' : 'PDF' }} 第 {{ item.page }} 页</strong></p>
        <ol><li v-for="(step, i) in item.steps" :key="i">{{ step.name }} · <code>{{ step.tool }}</code></li></ol>
        <p>版本 {{ item.version }} · 批次 {{ item.batch_id }}</p>
        <p v-if="item.excerpt_sha256">摘录 SHA-256 <code>{{ item.excerpt_sha256 }}</code></p>
        <p>原件 SHA-256 <code>{{ item.sha256 }}</code></p>
        <p v-if="item.artifact_sha256">{{ item.artifact }} SHA-256 <code>{{ item.artifact_sha256 }}</code></p>
      </details>
      <details v-if="evidence.outputs.length">
        <summary>智能体产物 · {{ evidence.outputs.length }} 份</summary>
        <p v-for="output in evidence.outputs" :key="output.agent">{{ output.agent }} · SHA-256 <code>{{ output.sha256 }}</code></p>
      </details>
    </template>
  </details>
</template>

<style scoped>
.evidence { min-width: 0; font-size: 13px; overflow-wrap: anywhere; line-height: 1.65; }
.evidence summary { cursor: pointer; padding-block: 6px; color: var(--aeg-color-overview-accent); }
.evidence details { padding-left: 12px; border-left: 1px solid var(--aeg-color-border); }
.evidence details.evidence__selected { margin-block: 8px; padding: 8px 12px; background: var(--aeg-color-brand-soft); border-left: 3px solid var(--aeg-color-overview-accent); }
.evidence__selected p strong { display: inline-block; color: var(--aeg-color-overview-accent); }
.evidence :is(p, ol) { margin: 5px 0; }
.evidence code { white-space: normal; font-family: var(--aeg-font-mono, monospace); }
</style>

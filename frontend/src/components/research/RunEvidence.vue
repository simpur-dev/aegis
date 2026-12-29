<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { getRunEvidence, type RunEvidence } from '@/api/hazardsRuns'
import { accessSignal } from '@/api/access'

const props = defineProps<{ runId: string }>()
const evidence = shallowRef<RunEvidence>()
const error = ref('')
const pending = ref(false)
const labels = { verified: '已核验', partial: '部分可核验', unavailable: '无可核验记录' }

watch(() => props.runId, () => {
  error.value = ''
  evidence.value = undefined
  pending.value = false
})

async function open(event: Event) {
  if (!(event.target as HTMLDetailsElement).open || evidence.value || pending.value) return
  const { runId } = props
  const signal = accessSignal()
  pending.value = true
  error.value = ''
  try {
    const result = await getRunEvidence(runId)
    if (signal.aborted || props.runId !== runId) return
    if (result.run_id !== runId || !Object.hasOwn(labels, result.status) || !Array.isArray(result.inputs) || !Array.isArray(result.outputs)) throw new Error()
    evidence.value = result
  } catch {
    if (!signal.aborted && props.runId === runId) error.value = '无法核对该任务的回执，请检查项目权限后重新展开。'
  } finally {
    if (!signal.aborted && props.runId === runId) pending.value = false
  }
}
</script>

<template>
  <details class="evidence" data-testid="run-evidence" @toggle="open">
    <summary>数据与处理回执<span v-if="evidence"> · {{ labels[evidence.status] }}</span></summary>
    <p v-if="pending" role="status">正在核对研究输入…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="evidence">
      <p v-if="evidence.reason">{{ evidence.reason }}</p>
      <p v-if="evidence.input_version">输入版本 <code>{{ evidence.input_version }}</code></p>
      <details v-for="(item, index) in evidence.inputs" :key="index">
        <summary>{{ item.dataset_id }} · {{ item.agent }} · {{ item.step }}</summary>
        <p>原件 {{ item.file }} <span v-if="item.page">第 {{ item.page }} 页</span></p>
        <p>版本 {{ item.version }} · 批次 {{ item.batch_id }}</p>
        <ol><li v-for="(step, i) in item.steps" :key="i">{{ step.name }} · <code>{{ step.tool }}</code></li></ol>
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
.evidence :is(p, ol) { margin: 5px 0; }
.evidence code { white-space: normal; font-family: var(--aeg-font-mono, monospace); }
</style>

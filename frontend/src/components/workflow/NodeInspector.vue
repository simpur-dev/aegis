<script setup lang="ts">
/** 选中节点的定义编辑器：名称/失败策略/SLA/超时/重试 + 类型参数 + 参数体检。运行中操作见 RuntimeActions。 */
import { computed, ref } from 'vue'

import { useUpstreamVariables } from '@/composables/workflow/useUpstreamVariables'
import {
  findNode,
  inboundSources,
  MAX_ATTEMPTS,
  MAX_BACKOFF_MS,
  MAX_NODE_NAME_CHARS,
  ON_FAILURE_LABELS,
  SLA_MAX_MS,
  SLA_MIN_MS,
  type JsonValue,
  type NodeDef,
  type NodePatch,
  type OnFailure,
} from '@/utils/graph'

import ConfigFields from './ConfigFields.vue'
import ReadingPicker from './ReadingPicker.vue'
import RuntimeActions from './RuntimeActions.vue'
import ValidationList from './ValidationList.vue'
import { nodeConfigIssues, referenceIssues } from './configValidation'
import { useEditorContext } from './editor/context'
import { nodeMeta, type NodeRefCandidate } from './registry'

const { catalog, document: documentStore, editor, run } = useEditorContext()

const node = computed<NodeDef | null>(() => {
  const def = documentStore.definition
  if (def === null || editor.selectedNodeId === null) return null
  return findNode(def, editor.selectedNodeId)
})
const meta = computed(() => (node.value === null ? null : nodeMeta(node.value.type)))
const known = computed(() => meta.value !== null)
const failureOptions = computed(() => Object.entries(ON_FAILURE_LABELS) as [OnFailure, string][])
/** 只有声明了 upstream 的类型才需要与真实连线对齐（join 缺上游会在运行期才报错）。 */
const canSyncUpstream = computed(() => known.value && node.value !== null && 'upstream' in node.value.config)

/**
 * `upstream` 那几格的候选=真实入边。这里用入边而不是全部祖先：后端判的也是入边
 * （`engine._validate_wired_upstreams`），隔一层祖先能选、连线却没有，症状一模一样。
 */
const candidates = computed<NodeRefCandidate[]>(() => {
  const def = documentStore.definition
  const current = node.value
  if (def === null || current === null) return []
  return inboundSources(def, current.node_id).map((id) => {
    const source = findNode(def, id)
    return { id, label: source?.name ?? id, type: source?.type ?? '' }
  })
})

/** 上次运行各节点真的产出了哪些键：catalog 没声明的键（如 chain_stage 的整包）也从这里补进来。 */
const lastRunOutputs = computed<Record<string, Record<string, JsonValue>> | null>(() => {
  const instance = run.instance
  return instance === null ? null : Object.fromEntries(instance.nodes.map((row) => [row.node_id, row.output]))
})

const upstreamVariables = useUpstreamVariables({
  definition: () => documentStore.definition,
  targetNodeId: () => editor.selectedNodeId,
  catalog: () => catalog.nodeTypes,
  lastRunOutputs: () => lastRunOutputs.value,
})

/**
 * 参数体检 = 取值判据 + 变量引用判据。
 *
 * 引用为什么要单独判：`{{#fetch_1.rows#}}` 写错一个字母，发布与运行都不会当场报错，
 * 只会在实例日志里变成空值。选择器点出来的不会错，所以要拦的是手敲的那几只。
 */
const issues = computed(() => {
  const current = node.value
  if (current === null) return []
  const inbound = candidates.value.map((row) => row.id)
  return [
    ...nodeConfigIssues(current, { inbound }),
    ...referenceIssues(current, { ancestors: upstreamVariables.value.map((group) => group.nodeId) }),
  ]
})

function patch(next: NodePatch): void {
  if (node.value !== null) documentStore.patchNode(node.value.node_id, next)
}

function removeNode(): void {
  const current = node.value
  if (current === null) return
  documentStore.removeNodes([current.node_id])
  editor.select(documentStore.definition?.nodes[0]?.node_id ?? null)
}

function numberValue(event: Event): number | null {
  const input = event.target as HTMLInputElement
  const parsed = Number(input.value)
  return input.value === '' || Number.isNaN(parsed) ? null : parsed
}

function onName(event: Event): void {
  patch({ name: (event.target as HTMLInputElement).value.slice(0, MAX_NODE_NAME_CHARS) })
}

function onFailure(event: Event): void {
  const raw = (event.target as HTMLSelectElement).value
  if (raw in ON_FAILURE_LABELS) patch({ on_failure: raw as OnFailure })
}

function onBudget(event: Event, key: 'sla_ms' | 'timeout_ms'): void {
  const current = node.value
  if (current === null) return
  const input = event.target as HTMLInputElement
  const parsed = numberValue(event)
  // 取值域与后端一致（workflow_api.py 的 NodeInput），越界直接夹住，省一轮 422。
  // 超时那一格的上限还要压到本节点的 SLA：界面上写着"上限＝SLA"，就得真是那个数。
  const cap = key === 'timeout_ms' ? Math.min(current.sla_ms, SLA_MAX_MS) : SLA_MAX_MS
  const bounded = Math.min(Math.max(Math.trunc(parsed ?? current[key]), SLA_MIN_MS), cap)
  input.value = String(bounded)
  patch(key === 'sla_ms' ? { sla_ms: bounded, timeout_ms: Math.min(current.timeout_ms, bounded) } : { timeout_ms: bounded })
}

function onRetry(event: Event, key: 'max_attempts' | 'backoff_ms'): void {
  const current = node.value?.retry
  const parsed = numberValue(event)
  if (current === undefined) return
  // 与 onBudget 同一手法：越界先夹住，别让人白敲一次再吃 validateGraph 的红字。
  // 上界取自 utils/graph 的那批常量（有跨端门禁对着 model.py 校验）。
  const maximum = key === 'max_attempts' ? MAX_ATTEMPTS : MAX_BACKOFF_MS
  const bounded = Math.min(Math.max(Math.trunc(parsed ?? current[key]), 0), maximum)
  const input = event.target as HTMLInputElement
  input.value = String(bounded)
  patch({ retry: { ...current, [key]: bounded } })
}

const parameterBox = ref<HTMLElement | null>(null)

function revealField(key: string): void {
  const field = [...(parameterBox.value?.querySelectorAll<HTMLElement>('[data-field]') ?? [])]
    .find(el => el.dataset.field === key)
  if (!field) return
  field.scrollIntoView?.({ block: 'nearest' })
  const control = field.querySelector<HTMLElement>('input:enabled, textarea:enabled, select:enabled, button:enabled')
  const target = control ?? field
  target.focus({ preventScroll: true })
}

function pickReading(region: string, metric: string): void {
  if (!node.value || node.value.type !== 'data_fetch') return
  patch({ config: { ...node.value.config, region_code: region, metric } })
}

function onConfig(next: Record<string, JsonValue>): void {
  patch({ config: next })
}
</script>

<template>
  <section v-if="node === null" class="wf-inspector">
    <p class="wf-inspector__empty">在画布上选中一个节点后可在此编辑参数。</p>
  </section>
  <section v-else class="wf-inspector">
    <header class="wf-inspector__head">
      <h3 class="wf-inspector__title">{{ meta?.label ?? node.type }}</h3>
      <code class="wf-inspector__id">{{ node.node_id }}</code>
    </header>
    <p class="wf-inspector__desc">{{ catalog.descriptionByType[node.type] ?? meta?.description }}</p>

    <fieldset v-if="known" class="wf-inspector__editable" :disabled="!documentStore.canEdit" aria-label="节点配置">
      <label class="wf-inspector__row">
        <span>节点显示名</span>
        <input class="wf-inspector__input" type="text" :maxlength="MAX_NODE_NAME_CHARS" :value="node.name" @input="onName" />
      </label>

      <fieldset ref="parameterBox" class="wf-inspector__config">
        <legend>节点参数</legend>
        <ValidationList :issues="issues" :keys="meta?.fields.map(field => field.key)" @reveal="revealField" />
        <ReadingPicker v-if="node.type === 'data_fetch' && documentStore.canEdit"
          :region="node.config.region_code" :metric="node.config.metric" @pick="pickReading" />
        <ConfigFields
          :def="node"
          :disabled="!documentStore.canEdit"
          :issues="issues"
          :candidates="candidates"
          :variables="upstreamVariables"
          @update:config="onConfig"
        />
      </fieldset>

      <details :key="node.node_id" class="wf-settings" data-testid="node-settings">
        <summary>
          <span>执行设置</span>
          <small>超时 {{ node.timeout_ms / 1000 }} 秒 · {{ ON_FAILURE_LABELS[node.on_failure] }}</small>
        </summary>
        <div class="wf-settings__body">
          <div class="wf-inspector__grid">
            <label class="wf-inspector__row">
              <span>SLA（毫秒）</span>
              <input
                class="wf-inspector__input"
                type="number"
                :min="SLA_MIN_MS"
                :max="SLA_MAX_MS"
                :value="node.sla_ms"
                @change="onBudget($event, 'sla_ms')"
              />
            </label>
            <label class="wf-inspector__row">
              <span>超时（毫秒，上限＝SLA）</span>
              <input
                class="wf-inspector__input"
                type="number"
                :min="SLA_MIN_MS"
                :max="node.sla_ms"
                :value="node.timeout_ms"
                @change="onBudget($event, 'timeout_ms')"
              />
            </label>
          </div>
          <p class="wf-inspector__hint">超时是单次执行硬上限，必须不大于 SLA。</p>

          <label class="wf-inspector__row">
            <span>失败策略</span>
            <select class="wf-inspector__input" :value="node.on_failure" @change="onFailure">
              <option v-for="[value, label] in failureOptions" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>

          <div class="wf-inspector__grid">
            <label class="wf-inspector__row">
              <span>重试次数（不含首次）</span>
              <input
                class="wf-inspector__input"
                type="number"
                min="0"
                :max="MAX_ATTEMPTS"
                :value="node.retry.max_attempts"
                @change="onRetry($event, 'max_attempts')"
              />
            </label>
            <label class="wf-inspector__row">
              <span>重试退避（毫秒）</span>
              <input
                class="wf-inspector__input"
                type="number"
                min="0"
                :max="MAX_BACKOFF_MS"
                :value="node.retry.backoff_ms"
                @change="onRetry($event, 'backoff_ms')"
              />
            </label>
          </div>
          <p class="wf-inspector__hint">
            重试 0 表示不重试，修改会随草稿自动保存。
          </p>
        </div>
      </details>
    </fieldset>

    <p v-else class="wf-inspector__unknown" role="status">
      此节点类型 <code>{{ node.type }}</code> 暂不支持编辑参数。
    </p>

    <div v-if="documentStore.canEdit" class="wf-inspector__actions">
      <button v-if="canSyncUpstream" type="button" class="wf-inspector__button" @click="documentStore.syncUpstreamConfig(node.node_id)">
        按连线回填 upstream
      </button>
      <button type="button" class="wf-inspector__button wf-inspector__button--danger" @click="removeNode">
        删除节点
      </button>
    </div>

    <RuntimeActions :node="node" />
  </section>
</template>

<style scoped>
.wf-inspector {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 10px;
}
.wf-inspector__editable {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.wf-inspector__empty {
  margin: 12px;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}
.wf-inspector__title {
  margin: 0;
  font-size: 16px;
}
.wf-inspector__id {
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__desc {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__unknown {
  margin: 0;
  padding: 8px;
  border: 1px dashed var(--aeg-color-status-warning);
  border-radius: 6px;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.wf-inspector__input {
  min-width: 0;
  min-height: 36px;
  padding: 6px 10px;
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: 9px;
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text);
  font-size: 13px;
}
.wf-inspector__input:focus-visible,
.wf-inspector__config :deep(:focus-visible) {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: 1px;
}
.wf-inspector__hint {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.wf-inspector__config,
.wf-settings {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.wf-inspector__config legend {
  padding: 0 0 8px;
  color: var(--aeg-color-text);
  font-weight: 600;
  font-size: 13px;
}
.wf-inspector__config :deep(.wf-issues) { margin-bottom: 10px; }
.wf-settings {
  border: 1px solid var(--aeg-color-border);
  border-radius: 12px;
  background: var(--aeg-color-editor-panel);
}
.wf-settings summary {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 8px 12px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.wf-settings summary::-webkit-details-marker { display: none; }
.wf-settings summary::after {
  content: '';
  width: 6px;
  height: 6px;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: rotate(45deg);
}
.wf-settings[open] summary::after { transform: rotate(225deg); }
.wf-settings small {
  margin-left: auto;
  font-size: 12px;
  color: var(--aeg-color-text-secondary);
  font-weight: 400;
}
.wf-settings__body { display: grid; gap: 10px; padding: 0 12px 12px; }
.wf-inspector__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.wf-inspector__button {
  min-height: 36px;
  padding: 4px 10px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 9px;
  background: var(--aeg-color-editor-panel);
  color: var(--aeg-color-text);
  font-size: 12px;
  cursor: pointer;
}
.wf-inspector__button--danger {
  margin-inline-start: auto;
  border-color: transparent;
  color: var(--aeg-tag-red-text);
  background: transparent;
}
.wf-inspector__button--danger:hover {
  background: var(--aeg-tag-red-bg);
  border-color: var(--aeg-tag-red-line);
}
</style>

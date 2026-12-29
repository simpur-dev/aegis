<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { RightOutlined } from '@ant-design/icons-vue'
import type { ActionSpecDto, AssistantFrame, ResultFrame } from '@/api/assistant'
import { HAZARD_LABELS, RISK_LABELS, type HazardType, type RiskLevel } from '@/api/types'
import { OVERVIEW_SOURCE_LABELS, type OverviewSource } from '@/api/overview'
import { RUN_STATUS_LABELS } from '@/api/hazardsRuns'
import { frameText, resultText } from '@/utils/frameText'
import { revealInChat } from '@/composables/useConversationModel'
import { formatOperatingTime } from '@/utils/clock'

const props = defineProps<{
  frames: AssistantFrame[]
  actions?: ActionSpecDto[]
  labels: Record<AssistantFrame['type'], string>
}>()
const open = ref(false)
const raw = ref<ResultFrame | null>(null)
const details = computed(() => raw.value && resultText(raw.value))
const latency = computed(() => {
  const done = props.frames.find(frame => frame.type === 'done')
  return done && Number.isFinite(done.latency_ms) ? Math.round(done.latency_ms) + ' ms' : ''
})
function toggle(event: Event) {
  const panel = event.currentTarget as HTMLDetailsElement
  open.value = panel.open
  if (open.value) void nextTick(() => revealInChat(panel))
  else raw.value = null
}
function toggleRaw(frame: ResultFrame, event: Event) {
  raw.value = raw.value === frame ? null : frame
  const row = (event.currentTarget as HTMLElement).parentElement
  if (raw.value) void nextTick(() => revealInChat(row))
}
// 只展示可核对的筛选条件，避免把用户原文、写操作参数等内容直接展开。
function filters(frame: Extract<AssistantFrame, { type: 'intent' }>) {
  const args = frame.args
  if (!args || frame.requires_confirmation) return ''
  const since = args.created_from ?? args.since
  const until = args.created_before ?? args.until
  return [
    typeof args.region === 'string' && args.region,
    typeof args.region_code === 'string' && '区划 ' + args.region_code,
    typeof args.hazard_type === 'string' && HAZARD_LABELS[args.hazard_type as HazardType],
    typeof args.source === 'string' && OVERVIEW_SOURCE_LABELS[args.source as OverviewSource],
    typeof args.risk_level === 'number' && RISK_LABELS[args.risk_level as RiskLevel],
    frame.action === 'research.query' && typeof args.status === 'string' && RUN_STATUS_LABELS[args.status],
    typeof args.limit === 'number' && '最多 ' + args.limit + ' 条',
    typeof since === 'string' && '起始 ' + formatOperatingTime(since),
    typeof until === 'string' && '早于 ' + formatOperatingTime(until),
  ].filter(Boolean).join(' · ')
}
function describe(frame: AssistantFrame) {
  if (frame.type !== 'intent' && frame.type !== 'result') return frameText(frame)
  const title = props.actions?.find(spec => spec.action === frame.action)?.title
  const name = title ? title + '（' + frame.action + '）' : frame.action || '未匹配指令'
  const step = frame.step_index && '第 ' + frame.step_index + ' 项'
  if (frame.type === 'intent') {
    const by = frame.decided_by === 'rule' ? '规则识别' : frame.decided_by === 'llm' ? '模型识别' : frame.decided_by
    return [step, name, filters(frame), by, Number.isFinite(frame.confidence) && '置信度 ' + frame.confidence.toFixed(2),
      frame.requires_confirmation && '需人工确认', frame.note].filter(Boolean).join(' · ')
  }
  return [step, name, frame.found === false && '未找到记录',
    typeof frame.total === 'number' && '共 ' + frame.total + ' 条',
    Array.isArray(frame.items) && '返回 ' + frame.items.length + ' 条',
    Array.isArray(frame.research_runs) && '返回 ' + frame.research_runs.length + ' 项',
    typeof frame.as_of === 'string' && '截至 ' + formatOperatingTime(frame.as_of)].filter(Boolean).join(' · ')
}
</script>

<template>
  <details class="process" @toggle="toggle">
    <summary>
      <RightOutlined aria-hidden="true" /> 查看处理过程
      <span v-if="latency">{{ latency }}</span>
    </summary>
    <ol v-if="open">
      <li v-for="(frame, index) in frames" :key="index" class="frame" :data-testid="'frame-' + frame.type">
        <span class="kind">{{ labels[frame.type] }}</span>
        <div>
          {{ describe(frame) }}
          <button v-if="frame.type === 'result'" type="button" data-testid="toggle-raw"
            :aria-expanded="raw === frame" @click="toggleRaw(frame, $event)">
            {{ raw === frame ? '收起原始数据' : '查看原始数据' }}
          </button>
          <pre v-if="raw === frame" tabindex="0" aria-label="原始数据">{{ details }}</pre>
        </div>
      </li>
    </ol>
  </details>
</template>

<style scoped>
.process { min-width: 0; color: var(--assistant-copy); font-size: 13px; }
summary, button {
  display: inline-flex;
  align-items: center;
  min-height: 32px;
  gap: 7px;
  padding: 0;
  font: inherit;
  cursor: pointer;
  background: transparent;
  border: 0;
  list-style: none;
}
summary::-webkit-details-marker { display: none; }
summary:hover { color: var(--aeg-color-text); }
summary .anticon { font-size: 10px; }
.process[open] summary .anticon { transform: rotate(90deg); }
summary span:last-child { font-variant-numeric: tabular-nums; }
ol { list-style: none; padding: 8px 12px; margin: 0; border-radius: 14px; background: var(--assistant-card-fill); }
.frame {
  display: grid;
  grid-template-columns: 4.25em minmax(0, 1fr);
  gap: 8px;
  padding: 8px 0;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.frame + .frame { border-top: 1px solid var(--assistant-edge); }
.kind { font-weight: 600; color: var(--aeg-color-text); }
button { margin-inline-start: 6px; color: var(--assistant-accent); }
button:hover { text-decoration: underline; }
pre {
  max-height: 200px;
  overflow: auto;
  white-space: pre-wrap;
  padding: 10px;
  border-radius: 8px;
  background: var(--assistant-surface);
  margin-block: 4px;
  font-size: 12px;
}
</style>

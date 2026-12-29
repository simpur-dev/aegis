<script setup lang="ts">
import { Drawer as ADrawer } from 'ant-design-vue'
import { CloseOutlined, DownOutlined, RightOutlined, RobotOutlined } from '@ant-design/icons-vue'
import { useDocumentVisibility, useIntervalFn } from '@vueuse/core'
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'

import { api } from '@/api/client'
import { operatingClock } from '@/utils/clock'

const props = defineProps<{ online: boolean; expandedByDefault: boolean; refreshKey: number }>()
const roster = shallowRef<Awaited<ReturnType<typeof api.agents>> | null>(null)
const failed = ref(false)
const updatedAt = ref('')
const expanded = ref<boolean | null>(null)
const listOpen = computed(() => expanded.value ?? props.expandedByDefault)
const agents = computed(() => roster.value?.items ?? [])
const mockCount = computed(() => agents.value.filter((agent) => agent.version.startsWith('mock-')).length)
const stale = computed(() => failed.value || !props.online)
const summary = computed(() => {
  if (!roster.value) return stale.value ? '暂不可用' : '读取中'
  return `${stale.value ? '上次在线' : '在线'} ${roster.value.online} / ${agents.value.length}`
})
const selectedId = ref<string | null>(null)
const selectedAgent = computed(() => agents.value.find((agent) => agent.agent_id === selectedId.value))
const drawerOpen = ref(false)
const visibility = useDocumentVisibility()
let request: AbortController | undefined

function openAgent(id: string): void {
  selectedId.value = id
  drawerOpen.value = true
}

async function refreshRoster(): Promise<void> {
  if (request || !props.online || visibility.value !== 'visible') return
  const attempt = new AbortController()
  request = attempt
  try {
    const next = await api.agents(attempt.signal)
    if (attempt.signal.aborted) return
    // 不让缺少在线数的响应覆盖上一次完整快照，或被当作“没有注册智能体”。
    if (!Array.isArray(next?.items) || !Number.isInteger(next.online) ||
        next.online < 0 || next.online > next.items.length) {
      failed.value = true
      return
    }
    roster.value = next
    updatedAt.value = new Date().toISOString()
    failed.value = false
  } catch {
    if (!attempt.signal.aborted) failed.value = true
  } finally {
    if (request === attempt) request = undefined
  }
}

useIntervalFn(refreshRoster, 15_000)
watch([() => props.online, visibility], () => { void refreshRoster() }, { immediate: true })
watch(() => props.refreshKey, () => { void refreshRoster() })
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="agent-panel" aria-labelledby="overview-agents-title" data-testid="agent-panel">
    <header class="agent-panel__head">
      <div class="agent-panel__title">
        <h2 id="overview-agents-title"><RobotOutlined aria-hidden="true" /> 智能体在线状态</h2>
        <p v-if="stale && updatedAt">更新暂停 · {{ operatingClock(updatedAt) }}（UTC+8）</p>
        <p v-else-if="mockCount">{{ mockCount }} 个模拟智能体</p>
      </div>
      <div class="agent-panel__actions">
        <span class="agent-panel__summary" data-testid="agent-panel-summary">
          <i v-if="roster && !stale && roster.online > 0" aria-hidden="true" />{{ summary }}
        </span>
        <button v-if="agents.length" type="button" class="agent-panel__toggle" :aria-expanded="listOpen"
          :aria-label="listOpen ? '收起智能体列表' : '展开智能体列表'" aria-controls="overview-agents-list" @click="expanded = !listOpen">
          <DownOutlined aria-hidden="true" />
        </button>
      </div>
    </header>
    <p v-if="roster && !agents.length" class="agent-panel__empty">暂无注册智能体。</p>
    <div v-if="listOpen && agents.length" id="overview-agents-list" class="agent-board">
      <div class="agent-board__labels" aria-hidden="true">
        <span>智能体</span>
        <span class="agent-board__role">角色</span>
        <span>并发</span>
        <span>完成 / 失败</span>
      </div>
      <button
        v-for="agent in agents"
        :key="agent.agent_id"
        type="button"
        class="agent"
        :data-testid="`agent-row-${agent.agent_id}`"
        :aria-label="`查看智能体 ${agent.agent_id} 详情，${stale ? '上次记录 ' : ''}${agent.healthy ? '在线' : '离线'}，当前任务 ${agent.inflight}，并发上限 ${agent.max_concurrency}，完成 ${agent.served} 次，失败 ${agent.failed} 次`"
        @click="openAgent(agent.agent_id)"
      >
        <span class="agent__identity">
          <span class="agent__dot" :class="{ 'is-live': agent.healthy, 'is-stale': stale }" aria-hidden="true"></span>
          <span class="agent__id" :title="agent.agent_id">{{ agent.agent_id }}</span>
        </span>
        <span class="agent__type" :title="agent.agent_type">{{ agent.agent_type }}</span>
        <span class="agent__load" :title="`当前任务 ${agent.inflight} / 上限 ${agent.max_concurrency}`">
          {{ agent.inflight }} <span aria-hidden="true">/</span> {{ agent.max_concurrency }}
        </span>
        <span class="agent__served" :title="`已服务 ${agent.served} 次，失败 ${agent.failed} 次`">
          {{ agent.served }} <span aria-hidden="true">/</span> <span :class="{ 'agent__failed': agent.failed > 0 }">{{ agent.failed }}</span>
        </span>
        <RightOutlined class="agent__chevron" aria-hidden="true" />
      </button>
    </div>
    <a-drawer v-model:open="drawerOpen" :closable="false" placement="right" width="min(380px, 100vw)">
      <section role="dialog" aria-labelledby="agent-detail-title" aria-modal="true" data-testid="agent-detail-drawer">
        <header class="agent-detail__head">
          <h2 id="agent-detail-title">智能体详情</h2>
          <button type="button" class="agent-panel__toggle" aria-label="关闭智能体详情" @click="drawerOpen = false"><CloseOutlined aria-hidden="true" /></button>
        </header>
        <dl v-if="selectedAgent" class="agent-detail">
          <dt>编号</dt><dd data-testid="agent-detail-id">{{ selectedAgent.agent_id }}</dd>
          <dt>类型</dt><dd>{{ selectedAgent.agent_type }}</dd>
          <dt>版本</dt><dd>{{ selectedAgent.version || '未声明' }}</dd>
          <dt>状态</dt><dd>{{ stale ? '上次记录 · ' : '' }}{{ selectedAgent.healthy ? '在线' : '离线' }}</dd>
          <dt>在途 / 上限</dt><dd>{{ selectedAgent.inflight }} / {{ selectedAgent.max_concurrency }}</dd>
          <dt>处理统计</dt><dd>完成 {{ selectedAgent.served }} 次 · 失败 {{ selectedAgent.failed }} 次</dd>
          <dt>空闲</dt><dd>{{ Math.round(selectedAgent.idle_seconds) }} 秒</dd>
          <dt>能力</dt><dd>{{ selectedAgent.capabilities.join('、') || '未声明' }}</dd>
          <dt>灾种</dt><dd>{{ selectedAgent.hazard_types.join('、') || '未声明' }}</dd>
        </dl>
        <p v-else class="agent-panel__empty">此智能体已不在注册表中。</p>
      </section>
    </a-drawer>
  </section>
</template>

<style scoped>
.agent-panel {
  container: agent-panel / inline-size;
}
.agent-panel__head, .agent-panel__actions, .agent-panel__summary {
  display: flex;
  align-items: center;
  gap: 8px;
}
.agent-panel__head {
  position: relative;
  gap: 8px 16px;
  flex-wrap: wrap;
  justify-content: space-between;
  padding: 12px 16px;
}
.agent-panel__head h2 {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--aeg-color-text);
}
.agent-panel__head h2 :deep(.anticon) { color: var(--overview-accent); font-size: 17px; }
.agent-panel__head p, .agent-panel__empty {
  margin: 4px 0 0;
  color: var(--aeg-color-text-secondary);
  font-size: 12px;
}
.agent-panel__empty { padding: 0 18px 14px; }
.agent-panel__summary {
  gap: 7px;
  color: var(--aeg-color-text);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.agent-panel__summary i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aeg-color-status-success);
}
.agent-panel__toggle {
  display: grid;
  place-items: center;
  flex: 0 0 auto;
  width: 36px;
  height: 36px;
  border: 1px solid var(--overview-border, var(--aeg-color-border-surface));
  border-radius: 8px;
  background: transparent;
  color: var(--aeg-color-text-secondary);
  cursor: pointer;
}
.agent-panel__actions .agent-panel__toggle { width: 24px; border: none; color: var(--overview-accent); }
.agent-panel__actions .agent-panel__toggle::after { content: ''; position: absolute; inset: 0; border-radius: var(--overview-radius); }
.agent-panel__toggle:hover { color: var(--aeg-color-text); background: var(--overview-hover); }
.agent-panel__toggle:focus-visible { outline: 2px solid var(--aeg-color-brand); outline-offset: 2px; }
.agent-panel__toggle[aria-expanded='true'] :deep(.anticon) { transform: rotate(180deg); }
.agent-board {
  --agent-grid: minmax(0, 1.3fr) minmax(52px, 0.7fr) 54px 76px 10px;
  --agent-gap: 10px;
  --agent-divider: color-mix(in srgb, var(--overview-border, var(--aeg-color-border-surface)) 58%, transparent);
  max-height: 225px;
  overflow: auto;
  padding: 0 0 6px;
  border-top: 1px solid var(--agent-divider);
  scrollbar-gutter: stable;
}
.agent-board__labels, .agent {
  display: grid;
  grid-template-columns: var(--agent-grid);
  align-items: center;
  column-gap: var(--agent-gap);
  padding-inline: 18px;
}
.agent-board__labels {
  position: sticky;
  inset-block-start: 0;
  z-index: 1;
  min-height: 29px;
  border-bottom: 1px solid var(--agent-divider);
  background: var(--overview-face, var(--aeg-color-card));
  color: var(--aeg-color-text-secondary);
  font-size: 11px;
  font-weight: 550;
  white-space: nowrap;
}
.agent-board__labels span:nth-last-child(-n+2) { text-align: end; }
.agent {
  width: 100%;
  min-height: 39px;
  border: 0;
  border-bottom: 1px solid var(--agent-divider);
  color: var(--aeg-color-text);
  background: transparent;
  font: inherit;
  text-align: start;
  cursor: pointer;
  transition: background-color var(--aeg-motion-base) ease;
}
.agent:hover {
  background: var(--aeg-color-overview-tile);
}
.agent:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}
.agent__identity {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.agent__dot {
  flex: 0 0 6px;
  height: 6px;
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-status-danger);
}
.agent__dot.is-live {
  background: var(--aeg-color-status-success);
}
.agent__dot.is-stale {
  background: var(--aeg-color-text-muted);
}
.agent__id {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.agent__type {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aeg-color-text-secondary);
}
.agent__load, .agent__served {
  text-align: end;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--aeg-color-text-secondary);
  white-space: nowrap;
}
.agent__failed {
  color: var(--aeg-color-status-danger);
  font-weight: 650;
}
.agent__chevron {
  justify-self: end;
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
  line-height: 1;
}
.agent-detail {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 14px 18px;
  margin: 0;
}
.agent-detail__head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 20px; }
.agent-detail__head h2 { margin: 0; font-size: 18px; }
.agent-detail dt { color: var(--aeg-color-text-secondary); }
.agent-detail dd { margin: 0; overflow-wrap: anywhere; }
@container agent-panel (max-width: 399px) {
  .agent-panel__head {
    padding: 12px;
  }
  .agent-panel__empty { padding-inline: 12px; }
  .agent-board {
    --agent-grid: minmax(0, 1fr) 43px 67px 10px;
    --agent-gap: 8px;
    max-height: 218px;
  }
  .agent-board__labels, .agent { padding-inline: 12px; }
  .agent-board__role { display: none; }
  .agent {
    grid-template-rows: auto auto;
    grid-template-areas: 'identity load served chevron' 'role load served chevron';
    align-content: center;
    min-height: 47px;
    row-gap: 2px;
  }
  .agent__identity { grid-area: identity; }
  .agent__type {
    grid-area: role;
    margin-inline-start: 14px;
    font-size: 11px;
    line-height: 1.2;
  }
  .agent__load { grid-area: load; }
  .agent__served { grid-area: served; }
  .agent__chevron { grid-area: chevron; }
}
@container agent-panel (max-width: 340px) {
  .agent-panel__head { gap: 5px; padding: 9px 10px; }
  .agent-panel__head h2 { gap: 6px; font-size: 15px; }
  .agent-panel__actions { gap: 6px; }
  .agent-panel__summary { gap: 5px; font-size: 11px; }
}
</style>

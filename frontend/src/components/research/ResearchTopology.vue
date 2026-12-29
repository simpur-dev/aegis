<script setup lang="ts">
/**
 * 五个研究 Agent 的静态拓扑（固定编排，非可拖拽画布）。
 *
 * 横向流展示调度顺序（data → risk → simulation → warning → feedback），
 * 每张卡片列「输入来源（含字段路径）」与「输出字段」，把 Manager 的真实数据依赖
 * （`planner.py:AGENT_DEPENDENCIES` + `dispatcher.py` 的字段交接）画成可读的关系。
 * 软依赖（simulation → warning）标成虚线/浅色，避免与硬依赖混同。
 */
import { computed } from 'vue'

import { agentName, RESEARCH_AGENTS, type AgentInputRef } from './agents'

const props = defineProps<{ offline?: boolean }>()
const ordered = computed(() => {
  if (!props.offline) return RESEARCH_AGENTS
  const ids = ['data_agent', 'research_agent', 'feedback_agent']
  return RESEARCH_AGENTS.filter(agent => ids.includes(agent.id)).map(agent => ({
    ...agent,
    inputs: agent.inputs.filter(input => ids.includes(input.from)),
  }))
})

function inputLabel(input: AgentInputRef): string {
  const fields = input.fields.join('、')
  return `${agentName(input.from)} · ${fields}${input.soft ? '（可选）' : ''}`
}
</script>

<template>
  <div class="topo" role="list" aria-label="研究智能体的编排关系">
    <template v-for="(agent, index) in ordered" :key="agent.id">
      <div class="topo-agent" role="listitem" :data-accent="agent.accent">
        <header class="topo-agent__head">
          <span class="topo-agent__dot" aria-hidden="true"></span>
          <span class="topo-agent__name">{{ agent.name }}</span>
          <code class="topo-agent__id">{{ agent.id }}</code>
        </header>
        <p class="topo-agent__role">{{ agent.role }}</p>
        <div class="topo-agent__block">
          <span class="topo-agent__label">输出</span>
          <span class="topo-agent__chips">
            <code v-for="key in agent.outputs" :key="key" class="topo-agent__chip">{{ key }}</code>
          </span>
        </div>
        <div v-if="agent.inputs.length > 0" class="topo-agent__block">
          <span class="topo-agent__label">输入来源</span>
          <ul class="topo-agent__inputs">
            <li v-for="(input, i) in agent.inputs" :key="i" :class="{ 'is-soft': input.soft }">
              {{ inputLabel(input) }}
            </li>
          </ul>
        </div>
        <div v-else class="topo-agent__block">
          <span class="topo-agent__label">输入来源</span>
          <span class="topo-agent__root">起点：接收 task 与 hazard_type</span>
        </div>
      </div>
      <span v-if="index < ordered.length - 1" class="topo-arrow" aria-hidden="true">→</span>
    </template>
  </div>
</template>

<style scoped>
.topo {
  display: flex;
  align-items: stretch;
  gap: var(--aeg-space-s2);
  overflow-x: auto;
  padding: var(--aeg-space-s1) 0;
}
.topo-agent {
  flex: 0 0 auto;
  width: 248px;
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s2);
  padding: var(--aeg-space-s3);
  border: 1px solid color-mix(in srgb, var(--agent-accent) 34%, var(--aeg-color-border));
  border-top: 3px solid var(--agent-accent);
  border-radius: var(--aeg-radius-lg);
  background: var(--aeg-color-overview-tile);
}
.topo-agent[data-accent='teal'] { --agent-accent: var(--aeg-color-editor-accent-teal); }
.topo-agent[data-accent='amber'] { --agent-accent: var(--aeg-color-editor-accent-amber); }
.topo-agent[data-accent='violet'] { --agent-accent: var(--aeg-color-editor-accent-violet); }
.topo-agent[data-accent='rose'] { --agent-accent: var(--aeg-color-editor-accent-rose); }
.topo-agent[data-accent='blue'] { --agent-accent: var(--aeg-color-editor-accent-blue); }
.topo-agent__head {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
  min-width: 0;
}
.topo-agent__dot {
  flex: 0 0 auto;
  width: 9px;
  height: 9px;
  border-radius: var(--aeg-radius-pill);
  background: var(--agent-accent);
}
.topo-agent__name {
  font-size: var(--aeg-font-base);
  font-weight: var(--aeg-weight-semibold);
  color: var(--aeg-color-text);
}
.topo-agent__id {
  margin-left: auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aeg-color-text-muted);
  font-size: 10px;
}
.topo-agent__role {
  margin: 0;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
  line-height: 1.6;
}
.topo-agent__block {
  display: flex;
  flex-direction: column;
  gap: var(--aeg-space-s1);
}
.topo-agent__label {
  color: var(--aeg-color-text-muted);
  font-size: 10px;
  font-weight: var(--aeg-weight-semibold);
  letter-spacing: 0.04em;
}
.topo-agent__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.topo-agent__chip {
  padding: 1px 6px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-size: 10px;
}
.topo-agent__inputs {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.topo-agent__inputs li {
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-xs);
  line-height: 1.5;
}
.topo-agent__inputs li.is-soft {
  color: var(--aeg-color-text-muted);
}
.topo-agent__root {
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-xs);
}
.topo-arrow {
  align-self: center;
  flex: 0 0 auto;
  color: var(--aeg-color-text-muted);
  font-size: var(--aeg-font-lg);
}
@media (max-width: 720px) {
  .topo {
    flex-direction: column;
    align-items: stretch;
  }
  .topo-agent {
    width: auto;
  }
  .topo-arrow {
    align-self: center;
    transform: rotate(90deg);
  }
}
</style>

<script setup lang="ts">
import { Button as AButton } from 'ant-design-vue'
import { ref } from 'vue'
import { ReloadOutlined } from '@ant-design/icons-vue'

import PageHero from '@/components/PageHero.vue'
import { project } from '@/api/access'
import AssistantPanel from '@/components/assistant/AssistantPanel.vue'
import { useAssistantCapabilities } from '@/composables/useAssistantCapabilities'

const { capabilities, error: capabilitiesError, loading: capabilitiesLoading, llmConfigured, load } = useAssistantCapabilities()
const panel = ref<InstanceType<typeof AssistantPanel> | null>(null)
function showPendingAlerts(): Promise<void> | undefined {
  return panel.value?.showPendingAlerts()
}
defineExpose({ showPendingAlerts })
</script>

<template>
  <div class="assistant">
    <PageHero class="assistant-heading" title="智能助手" :caption="project ? '科研项目 · ' + project.name : '处置操作需确认'" hide-ridge>
      <template #actions>
        <span v-if="capabilitiesError" class="assistant-heading__status is-error" role="status" data-testid="caps-state">连接异常</span>
        <span v-else-if="capabilities && !llmConfigured" class="assistant-heading__status is-rules" role="status" data-testid="caps-state" title="使用内置规则查询">规则问答</span>
        <span v-else-if="capabilities" class="assistant-heading__status" role="status" data-testid="caps-state" title="模型已配置，具体回答依据可在处理过程中查看">模型已配置</span>
        <a-button size="small" :loading="capabilitiesLoading" aria-label="刷新助手状态" title="刷新助手状态" data-testid="caps-refresh" @click="load">
          <template #icon><ReloadOutlined aria-hidden="true" /></template>
        </a-button>
      </template>
    </PageHero>
    <AssistantPanel ref="panel" mode="page" />
  </div>
</template>

<style scoped>
.assistant {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--aeg-space-s3);
  min-width: 0;
}
.assistant-heading {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s4);
  padding: 0 2px;
  margin-bottom: 0;
}
.assistant-heading :deep(.page-head__row) { display: contents; }
.assistant-heading :deep(.page-head__caption) {
  order: 1;
  margin: 0;
  padding-left: var(--aeg-space-s4);
  border-left: 1px solid var(--aeg-color-border-surface);
}
.assistant-heading :deep(.page-head__actions) {
  order: 2;
  flex: 0 1 auto;
  margin-inline-start: auto;
  gap: var(--aeg-space-s2);
}
.assistant-heading :deep(.page-head__title) {
  font-size: clamp(21px, 2.3vw, 30px);
  line-height: 1.2;
}
.assistant-heading__status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding-inline: var(--aeg-space-s1);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
}
.assistant-heading__status::before {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aeg-color-overview-accent);
  content: '';
}
.assistant-heading__status.is-rules::before { background: var(--aeg-color-brand); }
.assistant-heading__status.is-error::before { background: var(--aeg-color-status-danger); }
.assistant-heading :deep(.page-head__actions .ant-btn) {
  width: 36px;
  min-height: 36px;
  border: 1px solid var(--aeg-color-border-surface);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-color-overview-panel);
  color: var(--aeg-color-text-secondary);
}
@media (max-width: 720px) {
  .assistant { gap: var(--aeg-space-s2); }
  .assistant-heading { padding-block: 2px; }
  .assistant-heading :deep(.page-head__caption) { display: none; }
  .assistant-heading :deep(.page-head__actions .ant-btn) { width: 40px; min-height: 40px; }
}
</style>

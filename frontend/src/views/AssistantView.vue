<script setup lang="ts">
import { ref } from 'vue'
import { ReloadOutlined } from '@ant-design/icons-vue'

import PageHero from '@/components/PageHero.vue'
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
    <PageHero class="assistant-heading" title="智能助手" caption="处置类指令须预览并确认" hide-ridge>
      <template #heading-icon>
        <span class="assistant-heading__icon" aria-hidden="true">✦</span>
      </template>
      <template #actions>
        <span v-if="capabilitiesError" class="assistant-heading__status is-error" role="status" data-testid="caps-state">读不到能力面</span>
        <span v-else-if="capabilities && !llmConfigured" class="assistant-heading__status is-rules" role="status" data-testid="caps-state" title="使用内置规则查询">规则问答</span>
        <span v-else-if="capabilities" class="assistant-heading__status" role="status" data-testid="caps-state">会话服务就绪</span>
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
  padding: 2px 2px 6px;
  margin-bottom: 0;
}
.assistant-heading :deep(.page-head__actions) {
  flex: 0 1 auto;
  margin-inline-start: auto;
  gap: var(--aeg-space-s2);
}
.assistant-heading :deep(.page-head__title) {
  font-size: clamp(21px, 2.3vw, 30px);
  line-height: 1.2;
}
.assistant-heading :deep(.page-head__caption) {
  margin: 4px 0 0 48px;
  font-size: var(--aeg-font-sm);
}
.assistant-heading__icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid var(--aeg-color-brand-line);
  border-radius: 13px;
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-overview-accent);
  font-size: 20px;
}
html[data-theme='dark'] .assistant-heading__icon {
  color: color-mix(in srgb, var(--aeg-color-overview-accent) 76%, var(--aeg-color-text));
  text-shadow: 0 0 2px color-mix(in srgb, var(--aeg-color-overview-accent) 60%, transparent),
    0 0 7px color-mix(in srgb, var(--aeg-color-overview-accent) 32%, transparent);
}
.assistant-heading__status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 10px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-card);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
}
.assistant-heading__status::before {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aeg-color-status-success);
  content: '';
}
.assistant-heading__status.is-rules::before { background: var(--aeg-color-brand); }
.assistant-heading__status.is-error::before { background: var(--aeg-color-status-danger); }
.assistant-heading :deep(.page-head__actions .ant-btn) {
  width: 34px;
  min-height: 36px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 11px;
  background: var(--aeg-color-card);
  color: var(--aeg-color-text-secondary);
}
@media (max-width: 720px) {
  .assistant { gap: var(--aeg-space-s2); }
  .assistant-heading { padding-block: 2px; }
  .assistant-heading__icon { width: 32px; height: 32px; }
  .assistant-heading :deep(.page-head__caption) { margin-inline-start: 40px; }
}
</style>

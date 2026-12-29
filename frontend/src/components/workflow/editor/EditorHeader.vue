<script setup lang="ts">
import { vGlide } from '@/utils/tabGlide'
/**
 * 沉浸式编辑器头部（56px，对齐 Dify 工作流 `top-14` 头部）：返回、可改名标题、保存态、版本与操作。
 *
 * 页面级错误/冲突不塞进这条 56px：它们各带按钮，放画布浮层（见 WorkflowView）；
 * 这里只回答“这版画布存没存上、是第几版、有几张等签”。
 */
import { ref } from 'vue'

const props = defineProps<{
  name: string
  saveTone: 'ok' | 'warn' | 'idle' | 'bad'
  saveText: string
  saveTitle: string
  version: number | null
  waiting: number
  polling: boolean
  canPublish: boolean
  busy: boolean
  readOnly?: boolean
  canUndo?: boolean
  canRedo?: boolean
  /** 智能体研究模式：隐藏通用编排的命名/版本/保存/运行控件，只留返回与模式切换。 */
  researchMode?: boolean
  recentDraftName?: string
}>()

const emit = defineEmits<{
  rename: [name: string]
  save: []
  publish: []
  refresh: []
  newDraft: []
  layout: []
  fit: []
  undo: []
  redo: []
  openPanel: [panel: 'run' | 'def']
  toggleResearch: [value: boolean]
  resumeDraft: []
}>()

const moreRef = ref<HTMLDetailsElement | null>(null)

function rename(event: Event): void {
  const input = event.target as HTMLInputElement
  const next = input.value.trim()
  if (next.length < 2) {
    /* 名称下限与后端一致（2 字）；不合法就退回旧值，别让输入框停在一个必保存失败的名字上。 */
    input.value = props.name
    return
  }
  emit('rename', next)
}

function run(action: () => void): void {
  moreRef.value?.removeAttribute('open')
  action()
}
</script>

<template>
  <header class="ed-head" data-testid="editor-header" aria-label="流程编排">
    <h1 class="ed-head__page-title">流程编排</h1>
    <div class="ed-head__left">
      <router-link class="ed-head__back" to="/dashboard" aria-label="返回态势总览" title="返回态势总览">←</router-link>
      <div v-glide class="ed-head__mode" role="group" aria-label="编排模式">
        <button
          type="button"
          :class="{ 'is-active': !researchMode }"
          :aria-pressed="!researchMode"
          data-testid="mode-generic"
          @click="emit('toggleResearch', false)"
        >
          通用编排
        </button>
        <button
          type="button"
          :class="{ 'is-active': researchMode }"
          :aria-pressed="researchMode"
          data-testid="mode-research"
          @click="emit('toggleResearch', true)"
        >
          智能体研究
        </button>
      </div>
      <button v-if="researchMode && recentDraftName" class="ed-head__btn ed-head__resume"
        type="button" :disabled="busy" :title="'继续编辑 ' + recentDraftName"
        :aria-label="'继续草稿 ' + recentDraftName" @click="emit('resumeDraft')">
        继续草稿<span>{{ recentDraftName }}</span>
      </button>
      <template v-if="!researchMode">
        <input
          class="ed-head__name"
          :value="name"
          :readonly="readOnly || busy"
          maxlength="64"
          aria-label="流程名称"
          @change="rename"
        />
        <span class="ed-head__version">{{ version === null ? '未发布' : `v${version}` }}</span>
        <span v-if="readOnly" class="ed-head__save">只读</span>
        <span v-else class="ed-head__save" :class="`is-${saveTone}`" :title="saveTitle">
          <span class="ed-head__save-dot" aria-hidden="true"></span>{{ saveText }}
        </span>
      </template>
    </div>

    <div v-if="!researchMode" class="ed-head__right">
      <button type="button" class="ed-head__btn" data-testid="header-run" @click="emit('openPanel', 'run')">
        运行态
        <span v-if="waiting > 0" class="ed-head__count" data-testid="waiting-count">{{ waiting }}</span>
      </button>
      <button type="button" class="ed-head__btn" data-testid="header-def" @click="emit('openPanel', 'def')">
        定义
      </button>
      <span v-if="polling" class="ed-head__polling" title="实例状态轮询中">轮询中</span>
      <button type="button" class="ed-head__btn ed-head__refresh" @click="emit('refresh')">刷新实例</button>
      <button type="button" class="ed-head__btn" :disabled="readOnly || busy" @click="emit('save')">保存</button>
      <button
        type="button"
        class="ed-head__btn is-primary"
        :disabled="!canPublish || readOnly || busy"
        :title="canPublish ? '发布为不可变版本' : '画布还有待修正项或未保存内容'"
        @click="emit('publish')"
      >
        发布
      </button>
      <details ref="moreRef" class="ed-head__more">
        <summary class="ed-head__btn">更多</summary>
        <div class="ed-head__menu">
          <button class="ed-head__menu-refresh" type="button" @click="run(() => emit('refresh'))">刷新实例</button>
          <button type="button" :disabled="busy" @click="run(() => emit('newDraft'))">新建画布</button>
          <button type="button" :disabled="!canUndo" @click="run(() => emit('undo'))">撤销</button>
          <button type="button" :disabled="!canRedo" @click="run(() => emit('redo'))">重做</button>
          <button type="button" :disabled="readOnly || busy" @click="run(() => emit('layout'))">自动布局</button>
          <button type="button" @click="run(() => emit('fit'))">适配画布</button>
        </div>
      </details>
    </div>
  </header>
</template>

<style scoped>
.ed-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  height: var(--aeg-editor-header-height, 56px);
  padding: 0 12px;
  border-bottom: 1px solid var(--aeg-color-border);
  background: var(--aeg-color-masthead-bg);
  color: var(--aeg-color-text);
}
html[data-theme='dark'] .ed-head {
  position: relative;
  border-bottom-color: transparent;
  background: linear-gradient(
    180deg,
    transparent,
    color-mix(in srgb, var(--aeg-color-editor-canvas) 60%, transparent) 54%,
    var(--aeg-color-editor-canvas)
  );
}
html[data-theme='dark'] .ed-head:has(.ed-head__more[open]) {
  z-index: 8;
}
.ed-head__page-title {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}
.ed-head__left,
.ed-head__right {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.ed-head__left {
  flex: 1 1 auto;
}
.ed-head__right {
  flex: 0 0 auto;
}
.ed-head__back {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: 7px;
  color: var(--aeg-color-text-secondary);
  font-size: 16px;
  text-decoration: none;
}
.ed-head__back:hover {
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text);
}
.ed-head__name {
  width: 220px;
  min-width: 80px;
  height: 30px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--aeg-color-text);
  font-family: var(--aeg-font-display);
  font-size: var(--aeg-font-md);
  font-weight: 600;
  text-overflow: ellipsis;
}
.ed-head__name:hover {
  border-color: var(--aeg-color-border);
}
.ed-head__name:focus {
  border-color: var(--aeg-color-brand);
  background: var(--aeg-color-editor-panel);
  outline: none;
  box-shadow: 0 0 0 2px var(--aeg-color-brand-line);
}
.ed-head__version {
  flex: 0 0 auto;
  padding: 1px 7px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 999px;
  color: var(--aeg-color-text-muted);
  font-family: var(--aeg-font-mono);
  font-size: 12px;
}
.ed-head__save {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 5px;
  margin-left: 4px;
  color: var(--aeg-color-text-muted);
  font-size: 12px;
  white-space: nowrap;
}
.ed-head__save-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--aeg-color-text-muted);
}
.ed-head__save.is-ok .ed-head__save-dot {
  background: var(--aeg-color-status-success);
}
.ed-head__save.is-warn .ed-head__save-dot {
  background: var(--aeg-color-status-warning);
}
.ed-head__save.is-bad .ed-head__save-dot {
  background: var(--aeg-color-status-danger);
}
.ed-head__save.is-bad {
  color: var(--aeg-color-status-danger);
}
.ed-head__mode {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
}
.ed-head__mode button {
  display: inline-flex;
  align-items: center;
  height: 28px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-pill);
  background: transparent;
  color: var(--aeg-color-text-secondary);
  font: inherit;
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
}
.ed-head__mode button:hover {
  color: var(--aeg-color-text);
}
.ed-head__mode button.is-active {
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-brand-hover);
}
.ed-head__mode button:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}
.ed-head__btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  /* 34px：这条 56px 头部就是这一页的主入口区，全站"页头动作区按钮 ≥34px"的地板在这儿同样成立
     ——antd small 是 24px，值班台上点起来是文字链不是按钮。 */
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 8px;
  background: var(--aeg-color-editor-panel);
  color: var(--aeg-color-text-secondary);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
}
.ed-head__btn:hover:not(:disabled) {
  border-color: var(--aeg-color-brand-line);
  color: var(--aeg-color-text);
}
.ed-head__resume {
  margin-left: auto;
  max-width: 40%;
}
.ed-head__resume span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--aeg-color-text-muted);
}
@media (max-width: 640px) {
  .ed-head__resume span { display: none; }
}
.ed-head__btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}
.ed-head__btn.is-primary {
  border-color: transparent;
  background: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
  font-weight: 600;
}
.ed-head__btn.is-primary:hover:not(:disabled) {
  filter: brightness(1.08);
}
.ed-head__count {
  padding: 0 5px;
  border-radius: 999px;
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-brand-hover);
  font-family: var(--aeg-font-mono);
  font-size: 10px;
  font-weight: 700;
}
.ed-head__polling {
  color: var(--aeg-color-text-muted);
  font-size: 11px;
  white-space: nowrap;
}
.ed-head__more {
  position: relative;
}
.ed-head__more > summary {
  list-style: none;
}
.ed-head__more > summary::-webkit-details-marker {
  display: none;
}
.ed-head__menu {
  position: absolute;
  top: 34px;
  right: 0;
  z-index: 30;
  display: flex;
  flex-direction: column;
  min-width: 128px;
  padding: 4px;
  border: 1px solid var(--aeg-color-border);
  border-radius: 10px;
  background: var(--aeg-color-editor-panel);
  box-shadow: var(--aeg-shadow-lg);
}
.ed-head__menu button {
  height: 34px;
  padding: 0 10px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--aeg-color-text-secondary);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.ed-head__menu button:hover {
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text);
}
.ed-head__menu .ed-head__menu-refresh {
  display: none;
}
@media (max-width: 900px) {
  .ed-head__name {
    width: 140px;
  }
  .ed-head__polling {
    display: none;
  }
}
@media (max-width: 720px) {
  .ed-head {
    flex-direction: column;
    align-items: stretch;
    height: auto;
    gap: var(--aeg-space-s1);
    padding: var(--aeg-space-s1) var(--aeg-space-s3) var(--aeg-space-s2);
  }
  .ed-head__left {
    flex-wrap: wrap;
    gap: 6px;
  }
  .ed-head__name {
    order: 5;
    width: 100%;
    min-width: 0;
    flex: 1 0 100%;
  }
  .ed-head__right {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: var(--aeg-space-s1);
  }
  .ed-head__right .ed-head__btn {
    justify-content: center;
    width: 100%;
    height: 36px;
    padding-inline: var(--aeg-space-s1);
  }
  .ed-head__refresh {
    display: none;
  }
  .ed-head__menu .ed-head__menu-refresh {
    display: block;
  }
}
</style>

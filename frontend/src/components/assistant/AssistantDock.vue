<script setup lang="ts">
/**
 * AssistantDock —— 全站悬浮的「智能助手」图标 + 右侧抽屉。
 *
 * - 图标只能上下拖：水平位置由 CSS 固定（收起贴右边缘，展开贴抽屉左侧）；
 * - 单击（位移 < 4px）开/关右侧抽屉，拖拽松手不会误触；
 * - 竖直位置与开关状态存 localStorage，刷新后还原。
 *
 * 纯计算（夹紧 / 点击判定）在 dock.ts，本组件只管 DOM 与事件。
 */

import { CloseOutlined, ExpandOutlined } from '@ant-design/icons-vue'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useAssistantContext } from './assistantContext'
import { RouterLink } from 'vue-router'

import {
  clampDrawerWidth,
  clampTop,
  defaultDrawerWidth,
  DOCK_SIZE,
  DRAWER_MAX,
  DRAWER_MIN,
  isClick,
} from '@/components/assistant/dock'

const props = defineProps<{ immersive?: boolean; avoidMapBar?: boolean; keepOverviewVisible?: boolean; bottomClearance?: number }>()
const emit = defineEmits<{ 'open-change': [open: boolean] }>()

const failed = ref(false)
const AssistantPanel = defineAsyncComponent({
  loader: () => import('./AssistantPanel.vue'),
  onError(_, retry, fail, attempts) {
    if (attempts === 1) retry()
    else { failed.value = true; fail() }
  },
})
const STORAGE_KEY = 'aegis.assistant.dock'

const dockEl = ref<HTMLButtonElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)
const { assistantTarget } = useAssistantContext()
const panel = ref<InstanceType<typeof AssistantPanel> | null>(null)
let returnTrigger: HTMLElement | null = null
const open = ref(false)
/**
 * 首次打开前不挂载会话面板：抽屉收起只是 CSS 隐藏，挂了就会在每页后台拉
 * capabilities / alerts / spaces。打开过一次后保持挂载，时间线与会话号不因收起而丢。
 */
const panelMounted = ref(false)
const dragging = ref(false)
const resizing = ref(false)
const top = ref(0)
const width = ref(0)
const maxWidth = ref(DRAWER_MAX)
const headerH = ref(68)
let bottomNavHeight = 0
let mastheadResize: ResizeObserver | undefined

const headerVar = computed(() => (props.immersive ? '--aeg-editor-header-height' : '--aeg-header-height'))

/** 抽屉顶部的落点（跟随顶栏/编辑器头部高度；水平位置与宽度由 CSS 变量算）。 */
const drawerTopStyle = computed(() => ({ top: `${headerH.value}px` }))

function readHeaderHeight(): number {
  const header = document.querySelector('.topbar')
  const editorHeader = props.immersive ? document.querySelector('[data-testid="editor-header"]') : null
  const bottom = Math.max(
    header?.getBoundingClientRect().bottom ?? 0,
    editorHeader?.getBoundingClientRect().bottom ?? 0,
  )
  if (bottom > 0) return Math.round(bottom)
  const raw = getComputedStyle(document.documentElement).getPropertyValue(headerVar.value).trim()
  const px = Number.parseFloat(raw)
  return Number.isFinite(px) && px > 0 ? px : 68
}

function loadState(): { top?: number; open?: boolean; width?: number } {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as { top?: unknown; open?: unknown; width?: unknown }
    return {
      top: typeof parsed.top === 'number' ? parsed.top : undefined,
      open: parsed.open === true,
      width: typeof parsed.width === 'number' ? parsed.width : undefined,
    }
  } catch {
    return {}
  }
}

function saveState(): void {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ top: Math.round(top.value), open: open.value, width: Math.round(width.value) }),
    )
  } catch {
    /* 隐私模式下存不下也不影响本次使用 */
  }
}

function measure(): void {
  headerH.value = readHeaderHeight()
  bottomNavHeight = document.querySelector<HTMLElement>('.mobile-nav')?.offsetHeight ?? 0
  maxWidth.value = Math.max(DRAWER_MIN, Math.min(DRAWER_MAX, Math.round(window.innerWidth * 0.6)))
}
function boundDockTop(value: number): number {
  const mapClearance = props.avoidMapBar && window.innerWidth <= 820 ? 82 : 0
  const footerClearance = window.innerWidth > 720 ? props.bottomClearance ?? 0 : 0
  return clampTop(value, window.innerHeight - bottomNavHeight - footerClearance, headerH.value, DOCK_SIZE + mapClearance)
}

/**
 * 抽屉宽度的唯一真源：写到根元素的 CSS 变量上。
 * 抽屉自身、图标让位（AssistantDock 内）与主内容让位（App.vue）都读这一个变量，
 * 拖拽时不需要任何 Vue 大范围重渲染。
 */
function applyWidth(): void {
  document.documentElement.style.setProperty('--assistant-drawer-w', `${width.value}px`)
}

/* —— 抽屉左边缘的宽度拖拽手柄 —— */
let resizePointer = -1

function onResizeDown(event: PointerEvent): void {
  if (event.button !== 0 && event.pointerType === 'mouse') return
  resizing.value = true
  resizePointer = event.pointerId
  const el = event.currentTarget as HTMLElement | null
  el?.setPointerCapture?.(event.pointerId)
  document.documentElement.classList.add('assistant-resizing')
  event.preventDefault()
}

function onResizeMove(event: PointerEvent): void {
  if (!resizing.value || event.pointerId !== resizePointer) return
  width.value = clampDrawerWidth(window.innerWidth - event.clientX, window.innerWidth)
  applyWidth()
}

function onResizeUp(event: PointerEvent): void {
  if (!resizing.value) return
  resizing.value = false
  const el = event.currentTarget as HTMLElement | null
  el?.releasePointerCapture?.(event.pointerId)
  document.documentElement.classList.remove('assistant-resizing')
  saveState()
}

function onResizeKeydown(event: KeyboardEvent): void {
  const step = 16
  if (event.key === 'ArrowLeft') {
    width.value = clampDrawerWidth(width.value + step, window.innerWidth)
  } else if (event.key === 'ArrowRight') {
    width.value = clampDrawerWidth(width.value - step, window.innerWidth)
  } else if (event.key === 'Home') {
    width.value = DRAWER_MIN
  } else if (event.key === 'End') {
    width.value = maxWidth.value
  } else {
    return
  }
  event.preventDefault()
  applyWidth()
  saveState()
}

function onResizeDoubleClick(): void {
  width.value = defaultDrawerWidth(window.innerWidth)
  applyWidth()
  saveState()
}

// 组件分包加载时保留第一次点击意图，关闭后不再向隐藏的面板派发。
let pendingAction: 'focus' | 'alerts' | null = null
function activatePanel(): void {
  if (!open.value || !panel.value || !pendingAction) return
  const action = pendingAction
  pendingAction = null
  if (action === 'alerts') void panel.value.showPendingAlerts()
  else panel.value.focusInput?.()
}
watch(panel, activatePanel, { flush: 'post' })

function toggle(trigger?: HTMLElement): void {
  if (open.value) {
    close()
    return
  }
  returnTrigger = trigger ?? null
  open.value = true
  saveState()
  void nextTick(() => {
    if (!open.value) return
    // 窄屏只定位到收起按钮，避免键盘自动弹出遮住欢迎区。
    if (window.innerWidth <= 720) closeButton.value?.focus({ preventScroll: true })
    else { pendingAction = 'focus'; activatePanel() }
  })
}

function close(): void {
  if (!open.value) return
  pendingAction = null
  open.value = false
  saveState()
  const target = returnTrigger?.isConnected ? returnTrigger : dockEl.value
  returnTrigger = null
  void nextTick(() => target?.focus({ preventScroll: true }))
}
async function showPendingAlerts(): Promise<void> {
  const trigger = document.activeElement
  if (trigger instanceof HTMLElement) returnTrigger = trigger
  open.value = true
  saveState()
  pendingAction = 'alerts'
  await nextTick()
  activatePanel()
}
defineExpose({ showPendingAlerts, toggle, close })

/* —— 拖拽：只改竖直位置 —— */
let pressed = false
let pointerId = -1
let startY = 0
let startTop = 0
let moved = false

function onPointerDown(event: PointerEvent): void {
  if (props.keepOverviewVisible) return
  if (event.button !== 0 && event.pointerType === 'mouse') return
  const el = dockEl.value
  if (!el) return
  pressed = true
  moved = false
  pointerId = event.pointerId
  startY = event.clientY
  startTop = top.value
  el.setPointerCapture?.(event.pointerId)
  event.preventDefault()
}

function onPointerMove(event: PointerEvent): void {
  if (!pressed || event.pointerId !== pointerId) return
  const dy = event.clientY - startY
  if (Math.abs(dy) > 0) dragging.value = true
  if (!isClick(0, dy)) moved = true
  top.value = boundDockTop(startTop + dy)
}

function onPointerUp(event: PointerEvent): void {
  if (!pressed || event.pointerId !== pointerId) return
  pressed = false
  dragging.value = false
  dockEl.value?.releasePointerCapture?.(event.pointerId)
  if (event.type === 'pointercancel') {
    top.value = startTop
    return
  }
  if (!moved) {
    toggle()
    return
  }
  saveState()
}

function onKeydown(event: KeyboardEvent): void {
  if (props.keepOverviewVisible) return
  if (event.key !== 'Enter' && event.key !== ' ') return
  event.preventDefault()
  toggle()
}

function onResize(): void {
  measure()
  top.value = boundDockTop(top.value)
  /* 视口变窄后把抽屉夹回新的上限（1024 时上限是 614） */
  width.value = clampDrawerWidth(width.value, window.innerWidth)
  applyWidth()
}
watch(
  [() => props.immersive, () => props.avoidMapBar, () => props.keepOverviewVisible, () => props.bottomClearance],
  onResize,
  { flush: 'post' },
)

function onEscape(event: KeyboardEvent): void {
  if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
  if (event.target instanceof Element && event.target.closest('[role="dialog"], .ant-modal-wrap')) return
  close()
}

onMounted(() => {
  measure()
  const masthead = document.querySelector('.topbar')
  if (masthead && typeof ResizeObserver !== 'undefined') {
    mastheadResize = new ResizeObserver(onResize)
    mastheadResize.observe(masthead)
  }
  const saved = loadState()
  width.value = clampDrawerWidth(saved.width ?? defaultDrawerWidth(window.innerWidth), window.innerWidth)
  applyWidth()
  top.value = boundDockTop(saved.top ?? window.innerHeight - DOCK_SIZE - 24)
  open.value = saved.open ?? false
  window.addEventListener('resize', onResize)
  window.addEventListener('keydown', onEscape)
})

/* 抽屉不再悬浮在内容上：打开时给主内容让出宽度（App.vue 里的 margin-right），
   由根元素上的一个类驱动，页面自己不用知道抽屉状态 */
watch(
  open,
  (value) => {
    emit('open-change', value)
    document.documentElement.classList.toggle('assistant-drawer-open', value)
    if (value) {
      panelMounted.value = true
      void nextTick(onResize)
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  mastheadResize?.disconnect()
  window.removeEventListener('resize', onResize)
  window.removeEventListener('keydown', onEscape)
  document.documentElement.classList.remove('assistant-drawer-open', 'assistant-resizing')
  document.documentElement.style.removeProperty('--assistant-drawer-w')
})
</script>

<template>
  <!-- 图标：fixed 在右侧，只有 top 会变；展开时向右让出抽屉宽度 -->
  <button
    ref="dockEl"
    type="button"
    class="assistant-dock"
    :class="{ 'is-open': open, 'is-dragging': dragging, 'is-resizing': resizing, 'is-overview': keepOverviewVisible }"
    :style="keepOverviewVisible ? undefined : { top: `${top}px` }"
    :aria-expanded="open"
    aria-controls="assistant-panel"
    aria-label="智能助手"
    :title="open ? '收起助手' : '打开助手'"
    data-testid="assistant-dock"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerUp"
    @click="keepOverviewVisible && toggle()"
    @keydown="onKeydown"
  >
    <img src="/mascot/assistant-avatar-navy.png" alt="" draggable="false" />
  </button>

  <aside
    id="assistant-panel"
    class="assistant-drawer"
    :class="{ 'is-open': open, 'is-resizing': resizing }"
    :style="drawerTopStyle"
    :aria-hidden="!open"
    :inert="open ? undefined : true"
    aria-label="智能助手"
    data-testid="assistant-drawer"
  >
    <!-- 左边缘的宽度手柄：只能水平拖，上下贴满抽屉；键盘 ←/→ 也能调 -->
    <div
      class="assistant-drawer__resize"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整助手侧栏宽度"
      :aria-valuenow="width"
      :aria-valuemin="DRAWER_MIN"
      :aria-valuemax="maxWidth"
      tabindex="0"
      title="拖动调整宽度（双击复位）"
      @pointerdown="onResizeDown"
      @pointermove="onResizeMove"
      @pointerup="onResizeUp"
      @pointercancel="onResizeUp"
      @keydown="onResizeKeydown"
      @dblclick="onResizeDoubleClick"
    />
    <header class="assistant-drawer__head">
      <span class="assistant-drawer__title">智能助手</span>
      <RouterLink
        :to="assistantTarget"
        class="assistant-drawer__action"
        title="在助手页继续对话"
        aria-label="在助手页继续对话"
        data-testid="expand-assistant"
        @click.exact="close"
      >
        <ExpandOutlined aria-hidden="true" />
      </RouterLink>
      <button ref="closeButton" type="button" class="assistant-drawer__action" aria-label="收起助手" title="收起助手" @click="close">
        <CloseOutlined aria-hidden="true" />
      </button>
    </header>
    <div class="assistant-drawer__body">
      <div v-if="failed" role="alert" class="drawer-loading">助手加载失败，<RouterLink :to="assistantTarget" @click="close">打开完整助手</RouterLink></div>
      <div v-else-if="open && !panel" role="status" class="drawer-loading">正在打开助手…</div>
      <AssistantPanel v-if="panelMounted" ref="panel" mode="dock" @navigate="close" />
    </div>
  </aside>
</template>

<style scoped>
.drawer-loading { padding: 24px; }
.assistant-dock {
  position: fixed;
  right: 24px;
  z-index: 40;
  width: 56px;
  height: 56px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: transparent;
  cursor: grab;
  touch-action: none;
  filter: drop-shadow(0 6px 16px var(--aeg-color-overlay-scrim));
  transition:
    right var(--aeg-motion-base) ease,
    top var(--aeg-motion-base) ease;
}
.assistant-dock.is-open {
  right: calc(var(--assistant-drawer-w, clamp(320px, 25vw, 520px)) + 12px);
}
.assistant-dock.is-overview {
  bottom: 20px;
  cursor: pointer;
  border: 2px solid var(--aeg-color-overview-accent);
  box-shadow: 0 3px 14px var(--aeg-color-command-glow);
}
.assistant-dock.is-dragging,
.assistant-dock.is-resizing {
  transition: none;
}
.assistant-dock.is-dragging {
  cursor: grabbing;
}
.assistant-dock img {
  width: 100%;
  height: 100%;
  display: block;
  border-radius: 50%;
  user-select: none;
  -webkit-user-drag: none;
}

.assistant-drawer {
  position: fixed;
  right: 0;
  bottom: var(--aeg-bottom-nav-height, 0px);
  z-index: 39;
  display: flex;
  flex-direction: column;
  width: min(100vw, var(--assistant-drawer-w, clamp(320px, 25vw, 520px)));
  border: 1px solid var(--aeg-color-border-surface);
  border-right: none;
  border-radius: var(--aeg-radius-lg) 0 0 var(--aeg-radius-lg);
  background: var(--aeg-color-overview-panel);
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), var(--aeg-shadow-lg);
  transform: translateX(100%);
  visibility: hidden;
  transition:
    transform var(--aeg-motion-base) ease,
    visibility var(--aeg-motion-base) ease;
}
.assistant-drawer.is-resizing {
  transition: none;
}
.assistant-drawer.is-open {
  transform: translateX(0);
  visibility: visible;
}
@supports (backdrop-filter: blur(18px)) {
  @media (prefers-reduced-transparency: no-preference) {
    .assistant-drawer {
      background: color-mix(in srgb, var(--aeg-color-overview-panel) 92%, transparent);
      backdrop-filter: blur(20px) saturate(115%);
    }
  }
}
/* 左边缘宽度手柄：8px 命中区，平时透明，hover/拖动/聚焦时亮一条 2px 主色线 */
.assistant-drawer__resize {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -4px;
  z-index: 2;
  width: 8px;
  cursor: col-resize;
  touch-action: none;
  background: transparent;
}
.assistant-drawer__resize::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  left: 3px;
  width: 2px;
  border-radius: var(--aeg-radius-pill);
  background: transparent;
  transition: background-color var(--aeg-motion-base) ease;
}
.assistant-drawer__resize:hover::after,
.assistant-drawer__resize:focus-visible::after,
.assistant-drawer.is-resizing .assistant-drawer__resize::after {
  background: var(--aeg-color-brand);
}
.assistant-drawer__head {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s1);
  padding: var(--aeg-space-s2) var(--aeg-space-s2) var(--aeg-space-s2) var(--aeg-space-s4);
}
.assistant-drawer__title {
  display: block;
  margin-right: auto;
  font-size: var(--aeg-font-md);
  line-height: var(--aeg-lh-tight);
  font-weight: var(--aeg-weight-bold);
  color: var(--aeg-color-text);
}
.assistant-drawer__action {
  display: grid;
  place-items: center;
  flex: 0 0 40px;
  height: 40px;
  padding: 0;
  border: 0;
  border-radius: var(--aeg-radius-md);
  background: transparent;
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-md);
  line-height: 1;
  cursor: pointer;
}
.assistant-drawer__action:hover {
  color: var(--aeg-color-text);
  background: var(--aeg-color-brand-soft);
}
.assistant-drawer__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* 滚动交给 AssistantPanel 内部的会话区：抽屉本身不滚，输入区才不会被滚走 */
  overflow: hidden;
  border-bottom-left-radius: inherit;
}

@media (max-width: 720px) {
  .assistant-drawer {
    width: 100%;
    border-radius: 0;
    border-inline: 0;
  }
  .assistant-drawer__resize {
    display: none;
  }
  .assistant-dock.is-open {
    visibility: hidden;
  }
}
@media (max-width: 640px) {
  .assistant-dock.is-overview {
    display: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .assistant-dock,
  .assistant-drawer {
    transition: none;
  }
}
</style>

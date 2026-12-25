<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import type { ThemeConfig } from 'ant-design-vue/es/config-provider/context'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import {
  ApartmentOutlined,
  BarChartOutlined,
  DashboardOutlined,
  RightOutlined,
  RobotOutlined,
  WarningFilled,
} from '@ant-design/icons-vue'

import api from '@/api/client'
import { authRejected, serviceToken } from '@/api/serviceToken'
import ServiceTokenBar from '@/components/ServiceTokenBar.vue'
import AssistantDock from '@/components/assistant/AssistantDock.vue'
import { useAlerts } from '@/composables/useAlerts'
import { useEventStream } from '@/composables/useEventStream'
import { useHandlingSpace } from '@/composables/useHandlingSpace'
import { antdTheme } from '@/theme/antd'
import { WORKSPACES, workspaceFor } from '@/router'
import { useTheme } from '@/theme/useTheme'
import { installSelectA11y } from '@/utils/selectA11y'
import type AssistantView from '@/views/AssistantView.vue'

const route = useRoute()
const contentRegion = ref<HTMLElement | null>(null)
const navTrack = ref<HTMLElement | null>(null)
const navHighlight = ref<HTMLElement | null>(null)
const navShine = ref<HTMLElement | null>(null)
const assistantDock = ref<InstanceType<typeof AssistantDock> | null>(null)
const assistantView = ref<InstanceType<typeof AssistantView> | null>(null)
const assistantOpen = ref(false)
watch(assistantDock, (dock) => { if (!dock) assistantOpen.value = false })
const immersive = computed(() => route.meta?.immersive === true)
const workspace = computed(() => workspaceFor(route))
const dataWorkspace = computed(() => workspace.value.key === 'data')
const mobileItems = WORKSPACES.filter((item) => item.key !== 'assistant')
const mobileIcons = { duty: DashboardOutlined, research: ApartmentOutlined, data: BarChartOutlined }
const assistantNav = WORKSPACES[3]

function workspaceCurrent(key: string, path: string): 'page' | 'location' | undefined {
  if (workspace.value.key !== key) return undefined
  return route.path === path ? 'page' : 'location'
}

let glideMotion: Animation | undefined
let shineMotion: Animation | undefined
let navResize: ResizeObserver | undefined
let reduceMotion: MediaQueryList | undefined

function placeNavHighlight(animate = false): void {
  const track = navTrack.value
  const highlight = navHighlight.value
  const shine = navShine.value
  const selected = track?.querySelector<HTMLElement>('.topnav__item[aria-current]')
  if (!track || !highlight || !shine || !selected?.offsetWidth) return

  // 连点时从高亮的当前画面位置接续，避免跳回上一次的目标位置。
  const frame = animate && reduceMotion?.matches === false && highlight.offsetWidth
    ? highlight.getBoundingClientRect()
    : undefined
  const target = selected.offsetLeft
  const width = selected.offsetWidth
  const from = frame ? frame.left - track.getBoundingClientRect().left - track.clientLeft : target
  const travel = target - from
  glideMotion?.cancel()
  shineMotion?.cancel()
  highlight.style.setProperty('--nav-highlight-x', `${target}px`)
  highlight.style.width = `${width}px`
  if (!frame || Math.abs(travel) < 1) return
  const duration = route.name === 'dashboard' ? 240 : 380
  const direction = Math.sign(travel)
  const stretch = Math.min(0.13, Math.abs(travel) / width * 0.075)
  const transformAt = (x: number, scaleX = 1, scaleY = 1) => `translateX(${x}px) scale(${scaleX}, ${scaleY})`
  glideMotion = highlight.animate([
    { transform: transformAt(from, frame.width / width, frame.height / highlight.offsetHeight) },
    { transform: transformAt(from + travel * 0.66 - width * stretch * 0.4, 1 + stretch, 0.95), offset: 0.38 },
    { transform: transformAt(target + direction * 2.5, 0.993), offset: 0.82 },
    { transform: transformAt(target) },
  ], { duration, easing: 'cubic-bezier(.2,.66,.34,1)' })
  const shineStops = ['translateX(-108%)', 'translateX(169%)']
  if (direction < 0) shineStops.reverse()
  shineMotion = shine.animate([
    { opacity: 0, transform: shineStops[0] },
    { opacity: 0.42, offset: 0.46 },
    { opacity: 0, transform: shineStops[1] },
  ], { duration: duration - 20, easing: 'ease-out' })
}

const resetNavHighlight = () => placeNavHighlight()
watch(() => workspace.value.key, () => placeNavHighlight(true), { flush: 'post' })

watch([() => route.path, () => route.hash], () => {
  if (contentRegion.value) contentRegion.value.scrollTop = 0
}, { flush: 'post' })

const health = ref<{ status: string; version: string } | null>(null)
const { events, connected, stalled } = useEventStream()
const summaryOnly = computed(() => route.name === 'dashboard' || route.name === 'atami-case')
const alertDetailsActive = computed(() => assistantOpen.value || !!route.name && !summaryOnly.value)
const handlingActive = computed(() => assistantOpen.value || route.name === 'assistant')
// 顶栏和助手共用处置状态。总览由自己的摘要接口供数。
const { attachStream, urgentCards, urgentDrillCount, refresh } = useAlerts()
attachStream({ events, connected, active: alertDetailsActive })
watch(alertDetailsActive, (active) => { if (active) refresh() }, { immediate: true })
const showPendingAlertEntry = computed(() => !summaryOnly.value && urgentCards.value.length > 0)
const urgentAlertSummary = computed(() =>
  `${urgentCards.value.length} 条红色或橙色告警待确认${urgentDrillCount.value ? `，其中演练 ${urgentDrillCount.value} 条` : ''}`,
)
function showPendingAlerts(): void {
  const assistant = route.name === 'assistant' ? assistantView.value : assistantDock.value
  void assistant?.showPendingAlerts()
}
// 同一条共享流同时喂告警卡与处置空间：按 subject 分流，不开第二条 SSE 连接。
const { attachStream: attachSpaceStream, refresh: refreshSpaces } = useHandlingSpace()
attachSpaceStream({ events, connected, active: handlingActive })
watch(handlingActive, (active) => { if (active) refreshSpaces() }, { immediate: true })

let timer: number | undefined
let uninstallSelectA11y: (() => void) | undefined

async function probe(): Promise<void> {
  if (!navigator.onLine) {
    health.value = null
    return
  }
  try {
    const result = await api.health()
    health.value = navigator.onLine ? result : null
  } catch {
    health.value = null
  }
}

onMounted(() => {
  window.addEventListener('online', probe)
  window.addEventListener('offline', probe)
  void probe()
  uninstallSelectA11y = installSelectA11y()
  reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
  reduceMotion.addEventListener('change', resetNavHighlight)
  if (navTrack.value) {
    navResize = new ResizeObserver(resetNavHighlight)
    navResize.observe(navTrack.value)
  }
  resetNavHighlight()
  timer = window.setInterval(() => {
    if (document.visibilityState !== 'visible') return
    void probe()
  }, 15_000)
})

onBeforeUnmount(() => {
  window.removeEventListener('online', probe)
  window.removeEventListener('offline', probe)
  if (timer) window.clearInterval(timer)
  uninstallSelectA11y?.()
  reduceMotion?.removeEventListener('change', resetNavHighlight)
  navResize?.disconnect()
  glideMotion?.cancel()
  shineMotion?.cancel()
})

/**
 * 组件库主题从设计令牌派生（真源 `src/theme/tokens.ts`，派生层 `src/theme/antd.ts`）。
 * 这里**不再写任何 hex 与时长**：以前这份 30 行字面值就是"页面各按各的颜色"的源头之一。
 * 浅色那一档的取值与改造前逐项相同（含 hover/active 往深走那两条，那是悬停态体检量出来的），
 * 所以"接令牌层"这一步不掺任何视觉变化——视觉回归由后面的逐页重做负责。
 */
const { resolved, setMode } = useTheme()
const theme = computed<ThemeConfig>(() => antdTheme(resolved.value))

/**
 * 主题只留「浅 / 深」两档（`system` 的解析能力仍在 useTheme 里，老用户的
 * `aegis.theme = 'system'` 照样按系统偏好落成亮/暗，只是不再给第三个按钮）。
 * 高亮按 `resolved` 判断：偏好是 system 时也要指向实际生效的那一档。
 */
const themeOptions = [
  { value: 'light' as const, short: '浅', label: '浅色（日常）' },
  { value: 'dark' as const, short: '深', label: '深色（大屏演示）' },
]

/**
 * 事件流徽标的三条真话。
 *
 * 真机把后端进程杀掉之后量到：`/healthz` 立刻不可达、页面取数一直在失败，
 * 可这个徽标仍然写着"事件流已连接"——浏览器不会因为上游进程死了而报错，那条流已经是僵尸。
 * 所以后端都不在线时不许说连着；心跳静默（前端自己判死并重连）时把"没心跳"说出来。
 */
const streamLabel = computed<string>(() => {
  /* 括号里那句"（后端不可达）"删掉了：左边那颗胶囊此时就写着"后端不可达"，
     两句话并排把顶栏右列撑到 374px，挤进中段导航 78px（真机 @1440 量的；当时那排还是步进器形态）。
     原因还在，挪到 title 里，hover 看得到。 */
  if (health.value === null) return '事件流已中断'
  if (connected.value) return '事件流已连接'
  return stalled.value ? '事件流超时重连' : '事件流重连中'
})
/** 胶囊窄起来会省略号，完整那句放 title 里。 */
const streamHint = computed<string>(() => {
  if (health.value === null) return '事件流已中断：后端不可达'
  return !connected.value && stalled.value ? '事件流没心跳，正在重连' : streamLabel.value
})
/** 单胶囊里三句话各自的全称（版本号从可见文案挪到这里）。 */
const statusTitle = computed<string>(() =>
  [
    health.value ? `后端在线 v${health.value.version}` : '后端不可达：取数与操作都会失败',
    streamHint.value,
    `最近事件 ${events.value.length} 条`,
  ].join(' ｜ '),
)
</script>

<template>
  <!-- locale 走中文：体检判据在故障态量出监测台账、地图清单、指标表三处
       antd 默认英文空态 "No data"（此前是一张张截图发现再逐页补 emptyText）。
       逐页补只能盖住写过的表，语言包一次盖住整类。 -->
  <a-config-provider :theme="theme" :locale="zhCN">
    <div class="app-shell" :class="{ 'is-immersive': immersive, 'has-map': route.name === 'map', 'is-processing': route.name === 'data-processing', 'is-command': route.name === 'dashboard' || route.name === 'warnings', 'is-dashboard': route.name === 'dashboard', 'is-data-workspace': dataWorkspace, 'is-assistant': route.name === 'assistant', 'is-drill': route.name === 'monitor' && route.hash === '#drill' }">
      <!-- 全局雾底：所有页面共用（含一张图与流程编排）——浅色/深色各一档，地图画布自己仍是深空底 -->
      <div class="app-backdrop" aria-hidden="true">
        <div class="workspace-heading-ridge" />
        <div class="workspace-footer-mesh" />
      </div>
      <div class="main-col">
        <a href="#aegis-main" class="skip-content" @click.prevent="contentRegion?.focus()">跳到主要内容</a>
        <header class="topbar">
          <div class="topbar-main">
            <div class="topbrand" data-testid="brand">
              <span class="topbrand__mark">
                <img src="/aegis-wordmark.png" alt="AEGIS" width="2172" height="724" decoding="async" />
              </span>
              <span class="topbrand__name">山地灾害协同调控平台</span>
              <span class="topbrand__short" aria-hidden="true">山地灾害调控</span>
            </div>
            <nav ref="navTrack" class="topnav" aria-label="主导航">
              <span ref="navHighlight" class="topnav__highlight" aria-hidden="true">
                <span class="topnav__lens"><span ref="navShine" class="topnav__shine" /></span>
              </span>
              <RouterLink v-for="(item, index) in WORKSPACES" :key="item.key" :to="item.to" custom v-slot="{ href, navigate }">
                <a
                  :href="href"
                  class="topnav__item"
                  :aria-current="workspaceCurrent(item.key, item.to)"
                  :data-testid="item.key === 'assistant' ? 'assistant-entry' : `nav-${item.key}`"
                  @click="navigate"
                >
                  <span class="topnav__number" aria-hidden="true">0{{ index + 1 }}</span>
                  <span>{{ item.label }}</span>
                </a>
              </RouterLink>
            </nav>

            <div class="topbar-right">
              <div class="nav-status" :title="statusTitle" data-testid="nav-status">
                <span class="status-fact">
                  <span class="status-dot" :class="health ? 'ok' : 'bad'" aria-hidden="true"></span>
                  <span class="status-pill__text status-pill__text--full">{{ health ? '后端在线' : '后端不可达' }}</span>
                  <span class="status-pill__text status-pill__text--short" aria-hidden="true">{{ health ? '在线' : '离线' }}</span>
                </span>
                <span class="status-fact" data-testid="stream-badge">
                  <span class="status-dot" :class="connected && health ? 'live' : 'bad'" aria-hidden="true"></span>
                  <span class="status-pill__text status-pill__text--full">{{ streamLabel }}</span>
                  <span class="status-pill__text status-pill__text--short" aria-hidden="true">{{ !health ? '流中断' : connected ? '流已连接' : '流重连' }}</span>
                </span>
                <span class="status-fact status-fact--events" data-testid="events-badge" title="最近事件条数">
                  <span class="events-count">{{ events.length }}</span>
                  <span class="status-pill__text">事件</span>
                </span>
              </div>
              <button
                v-if="showPendingAlertEntry"
                class="nav-alert"
                type="button"
                :aria-label="`打开待确认告警，${urgentAlertSummary}`"
                :title="urgentAlertSummary"
                data-testid="pending-alert-entry"
                @click="showPendingAlerts"
              >
                <WarningFilled class="nav-alert__icon" aria-hidden="true" />
                <span class="nav-alert__label" aria-hidden="true">待确认</span>
                <strong class="nav-alert__count" aria-hidden="true">{{ urgentCards.length }}</strong>
                <RightOutlined class="nav-alert__chevron" aria-hidden="true" />
              </button>
              <div class="theme-switch" role="group" aria-label="主题">
                <button
                  v-for="opt in themeOptions"
                  :key="opt.value"
                  type="button"
                  class="theme-switch__btn"
                  :class="{ 'is-on': resolved === opt.value }"
                  :aria-pressed="resolved === opt.value"
                  :title="`${opt.label}主题`"
                  :data-testid="`theme-${opt.value}`"
                  @click="setMode(opt.value)"
                >
                  {{ opt.short }}
                </button>
              </div>
              <RouterLink
                :to="assistantNav.to"
                class="mobile-assistant"
                :aria-label="!showPendingAlertEntry && urgentCards.length ? `智能助手，${urgentCards.length} 条紧急告警` : '智能助手'"
                data-testid="mobile-assistant"
              >
                <RobotOutlined aria-hidden="true" />
                <span v-if="!showPendingAlertEntry && urgentCards.length" class="mobile-assistant__dot" aria-hidden="true" />
              </RouterLink>
            </div>
          </div>
          <nav v-if="workspace.pages && route.name !== 'map'" class="workspace-nav" :aria-label="workspace.label">
            <RouterLink v-for="page in workspace.pages" :key="page.to" :to="page.to" custom v-slot="{ href, navigate, isExactActive }">
              <a
                :href="href"
                class="workspace-nav__item"
                :aria-current="isExactActive && (page.matchesQuery?.(route.query) ?? true) ? 'page' : undefined"
                @click="navigate"
              >
                {{ page.label }}
              </a>
            </RouterLink>
          </nav>
          <div v-else-if="route.name !== 'map'" class="workspace-nav workspace-nav--spacer" aria-hidden="true"></div>
        </header>

        <main
          id="aegis-main"
          ref="contentRegion"
          tabindex="-1"
          class="main-content"
          :class="{ 'is-immersive': immersive, 'is-map': route.name === 'map', 'is-desk': route.name === 'assistant', 'is-overview': route.name === 'dashboard' }"
        >
          <RouterView v-slot="{ Component }">
            <component :is="Component" v-if="route.name === 'assistant'" ref="assistantView" />
            <component :is="Component" v-else />
          </RouterView>
          <!-- 服务令牌条常驻页脚：一台机器填一次，但"这台开了鉴权"必须每页都说得出口（§4.8.1） -->
          <details v-if="route.name === 'dashboard'" class="overview-settings" :open="authRejected">
            <summary>服务令牌设置 · {{ authRejected ? '验证失败' : serviceToken ? '已设置' : '未设置' }}</summary>
            <ServiceTokenBar />
          </details>
          <ServiceTokenBar v-else-if="!immersive && route.name !== 'metrics' && route.name !== 'monitor'" />
          <!-- 页脚跟着内容走，不钉在视口底：钉着的话每一页都永久吃掉一条，
               而编排页那种"占满一屏"的布局还要去猜它的高度 -->
          <footer v-if="!immersive" class="footer">
            AEGIS · 山地灾害协同调控平台 ｜ 值班 · 监测 · 处置 · 复盘
          </footer>
        </main>

        <nav class="mobile-nav" aria-label="主导航" data-testid="mobile-nav">
          <RouterLink v-for="item in mobileItems" :key="item.key" :to="item.to" custom v-slot="{ href, navigate }">
            <a
              :href="href"
              class="mobile-nav__item"
              :aria-current="workspaceCurrent(item.key, item.to)"
              :aria-label="item.label"
              :data-testid="`mobile-nav-${item.key}`"
              @click="navigate"
            >
              <span class="mobile-nav__icon" aria-hidden="true">
                <component :is="mobileIcons[item.key]" />
              </span>
              <span>{{ item.short }}</span>
            </a>
          </RouterLink>
        </nav>
      </div>
      <!-- 全站悬浮的智能助手：所有页面都有（含沉浸式编排页），位置/开合自己持久化 -->
      <!-- 助手页本身就是全屏会话：再叠一份抽屉会出现两份共享同一会话的时间线 -->
      <AssistantDock
        v-if="route.name && route.name !== 'assistant'"
        ref="assistantDock"
        :immersive="immersive"
        :avoid-map-bar="route.name === 'map'"
        :keep-overview-visible="route.name === 'dashboard'"
        :bottom-clearance="dataWorkspace ? 104 : 0"
        @open-change="assistantOpen = $event"
      />
    </div>
  </a-config-provider>
</template>

<style>
.app-shell {
  display: flex;
  /* 外壳定高：顶栏固定，正文区自己滚（侧栏已退役，不再有第二列） */
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
  background: var(--aeg-color-page);
  color: var(--aeg-color-text);
}
@media (max-width: 640px) {
  .app-shell.is-drill .assistant-dock { display: none; }
}

.topnav {
  grid-area: nav;
  position: relative;
  isolation: isolate;
  justify-self: center;
  align-self: center;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  width: min(100%, 560px);
  min-width: 0;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: var(--aeg-radius-pill);
  background: linear-gradient(180deg, var(--aeg-color-overview-panel), var(--aeg-color-sunken));
  box-shadow: inset 0 1px 0 var(--aeg-color-glass-border), var(--aeg-shadow-sm);
}
html[data-theme='dark'] .topnav {
  border-color: var(--aeg-color-border);
  background: var(--aeg-color-sunken);
  box-shadow: none;
}
@media (prefers-reduced-transparency: no-preference) {
  .topnav {
    -webkit-backdrop-filter: blur(12px);
    backdrop-filter: blur(12px);
  }
}
.topnav__highlight {
  position: absolute;
  z-index: -1;
  inset: 4px auto 4px 0;
  pointer-events: none;
  transform-origin: left center;
  transform: translateX(var(--nav-highlight-x, 4px));
}
.topnav__lens {
  position: relative;
  display: block;
  height: 100%;
  overflow: hidden;
  border: 1px solid var(--nav-selected-edge);
  border-radius: var(--aeg-radius-pill);
  background: var(--nav-selected-face);
  box-shadow: var(--nav-selected-shadow);
}
.topnav__shine {
  position: absolute;
  inset: 0 auto 0 0;
  width: 62%;
  opacity: 0;
  background: linear-gradient(105deg, transparent, var(--aeg-color-glass-border) 51%, transparent);
}
.topnav__item {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: var(--aeg-space-s2);
  min-width: 0;
  height: 42px;
  padding-inline: var(--aeg-space-s2);
  border-radius: var(--aeg-radius-pill);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-base);
  font-weight: var(--aeg-weight-semibold);
  text-decoration: none;
  white-space: nowrap;
  transition:
    background-color var(--aeg-motion-fast) ease,
    color var(--aeg-motion-base) ease,
    transform var(--aeg-motion-base) cubic-bezier(.22,.74,.34,1);
}
.topnav__item:hover,
.topnav__item[aria-current] {
  color: var(--aeg-color-text);
}
.topnav__item:not([aria-current]):hover {
  background: var(--aeg-color-brand-soft);
  transform: translateY(-1px);
}
.topnav__item:active,
.topnav__item:not([aria-current]):hover:active {
  transform: translateY(1px) scale(.97);
}
.topnav__number {
  display: grid;
  flex: 0 0 23px;
  place-items: center;
  height: 23px;
  border: 1px solid var(--aeg-color-border-strong);
  border-radius: 50%;
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-text-secondary);
  font: var(--aeg-weight-semibold) 11px/1 var(--aeg-font-mono);
  font-variant-numeric: tabular-nums;
  transition: background-color var(--aeg-motion-base) ease, color var(--aeg-motion-base) ease;
}
.topnav__item[aria-current] .topnav__number {
  border-color: var(--aeg-color-masthead-tab);
  background: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
}
html[data-theme='dark'] .topnav__item[aria-current] .topnav__number {
  border-color: var(--nav-selected-edge);
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-brand-hover);
}
.topnav__item:focus-visible,
.workspace-nav__item:focus-visible,
.theme-switch__btn:focus-visible,
.mobile-assistant:focus-visible {
  outline: 2px solid var(--aeg-color-brand);
  outline-offset: -2px;
}
@media (prefers-reduced-motion: reduce) {
  .topnav__item,
  .topnav__number {
    transition: none;
  }
  .topnav__item:active,
  .topnav__item:not([aria-current]):hover,
  .topnav__item:not([aria-current]):hover:active {
    transform: none;
  }
}
@media (forced-colors: active) {
  .topnav__item[aria-current],
  .workspace-nav__item[aria-current],
  .theme-switch__btn.is-on {
    outline: 1px solid Highlight;
    outline-offset: -2px;
  }
}

.topbrand {
  grid-area: brand;
  display: grid;
  justify-items: start;
  gap: 4px;
  min-width: 0;
  line-height: var(--aeg-lh-tight);
}
.topbrand__mark {
  position: relative;
  display: block;
  width: 86px;
  height: 17px;
  overflow: hidden;
  mix-blend-mode: multiply;
}
/* 按原稿的字形范围取景。混合模式让背景融入顶栏底色。 */
.topbrand__mark img {
  position: absolute;
  top: 50%;
  left: 50%;
  width: 131%;
  height: auto;
  display: block;
  transform: translate(-50%, -50%);
  filter: grayscale(1) contrast(6) invert(1);
}
html[data-theme='dark'] .topbrand__mark {
  mix-blend-mode: screen;
}
html[data-theme='dark'] .topbrand__mark img {
  filter: grayscale(1) contrast(6) brightness(.94);
}
.topbrand__name {
  color: var(--aeg-color-text);
  font-size: 17px;
  font-weight: var(--aeg-weight-semibold);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.topbrand__short {
  display: none;
}

.main-col {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-width: 0;
  height: 100%;
}
.topbar {
  --nav-selected-edge: color-mix(in srgb, var(--aeg-color-brand) 43%, var(--aeg-color-border));
  --nav-selected-face: linear-gradient(155deg, var(--aeg-color-overview-panel), var(--aeg-color-brand-soft));
  --nav-selected-shadow: inset 0 1px 0 var(--aeg-color-glass-border), 0 2px 10px var(--aeg-color-brand-soft);
  --workspace-nav-height: 46px;
  position: relative;
  z-index: 1;
  isolation: isolate;
  flex: none;
  border-bottom: 1px solid var(--aeg-color-border);
  background: var(--aeg-color-masthead-bg);
}
.topbar-main {
  display: grid;
  grid-template: 'brand nav facts' 68px / minmax(0, 1fr) clamp(435px, 39vw, 560px) minmax(0, 1fr);
  align-items: center;
  gap: var(--aeg-space-s4);
  padding-inline: var(--aeg-space-s6);
}
.workspace-nav {
  display: flex;
  align-items: center;
  gap: var(--aeg-space-s2);
  height: var(--workspace-nav-height);
  padding-inline: var(--aeg-space-s6);
  border-top: 1px solid var(--aeg-color-border);
  overflow-x: auto;
  scrollbar-width: thin;
}
.workspace-nav__item {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  inline-size: clamp(84px, 25vw, 104px);
  height: 34px;
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-pill);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  text-decoration: none;
  white-space: nowrap;
}
.workspace-nav__item:hover,
.workspace-nav__item[aria-current] {
  color: var(--aeg-color-text);
}
.workspace-nav__item[aria-current] {
  border-color: var(--nav-selected-edge);
  background: var(--nav-selected-face);
  box-shadow: var(--nav-selected-shadow);
}
html[data-theme='dark'] .topbar {
  --nav-selected-edge: color-mix(in srgb, var(--workspace-sky) 70%, transparent);
  --nav-selected-face: radial-gradient(ellipse at 50% 110%, color-mix(in srgb, var(--workspace-sky) 53%, transparent), transparent 85%),
    linear-gradient(180deg, color-mix(in srgb, var(--workspace-sky) 32%, var(--aeg-color-command-deep)), var(--aeg-color-command-deep) 73%);
  --nav-selected-shadow: inset 0 1px 5px color-mix(in srgb, var(--workspace-sky) 53%, transparent),
    0 0 15px color-mix(in srgb, var(--workspace-sky) 26%, transparent);
  background: linear-gradient(180deg, color-mix(in srgb, var(--aeg-color-masthead-bg) 48%, transparent), transparent);
  border-bottom-color: color-mix(in srgb, var(--workspace-sky) 12%, transparent);
}
html[data-theme='dark'] .workspace-nav { border-top-color: transparent; }
/* 页头与沉浸式工具栏共用下层山脊，各自控制取景位置。 */
.aegis-heading-ridge {
  isolation: isolate;
}
.aegis-heading-ridge::after {
  position: absolute;
  z-index: -1;
  inset: var(--aeg-heading-ridge-inset, -6px 14% -9px 30%);
  background: var(--aeg-header-ridge) var(--aeg-heading-ridge-position, center 49%) / 100% auto no-repeat;
  mask-image: linear-gradient(90deg, transparent, black 30%, black 85%, transparent),
    linear-gradient(0deg, transparent, black 27%, black 73%, transparent);
  mask-composite: intersect;
  opacity: var(--aeg-heading-ridge-opacity, .76);
  pointer-events: none;
  content: '';
}
.topbar-right {
  grid-area: facts;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--aeg-space-s3);
  min-width: 0;
  max-width: 100%;
}

/* 状态文案可缩，最近事件数字保留完整宽度。 */
.nav-status {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  min-width: 0;
  max-width: 100%;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
  color: var(--aeg-color-text-secondary);
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  overflow: hidden;
}
.status-fact {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  flex: 0 1 auto;
  min-width: 0;
  white-space: nowrap;
}
/* 三条之间各有一道发丝分隔线 */
.status-fact + .status-fact {
  flex: 0 1 auto;
  padding-left: 10px;
  border-left: 1px solid var(--aeg-color-border);
}
.status-fact.status-fact--events {
  flex: none;
}
/* 挤不下时省略号收尾（全称在 title 里），不许无声裁字 */
.status-pill__text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.status-pill__text--short { display: none; }
/* 状态点：语义色走令牌，去掉上一版那圈 10px 光晕（"发光克制"，且光晕在深色底上会糊成一片） */
.status-dot {
  flex: 0 0 auto;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aeg-color-border-strong);
}
.status-dot.ok {
  background: var(--aeg-color-status-success);
}
.status-dot.live {
  background: var(--aeg-color-brand);
  animation: status-pulse 1.5s infinite;
}
.status-dot.bad {
  background: var(--aeg-color-status-danger);
}
@keyframes status-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.5;
  }
}
.events-count {
  font-family: var(--aeg-font-mono);
  font-weight: var(--aeg-weight-bold);
  color: var(--aeg-color-text);
}
.nav-alert {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-width: 44px;
  min-height: 36px;
  padding: 0 10px;
  border: 1px solid var(--aeg-tag-red-line);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-tag-red-bg);
  color: var(--aeg-tag-red-text);
  font: inherit;
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  white-space: nowrap;
  cursor: pointer;
}
html[data-theme='dark'] .nav-alert {
  border-color: color-mix(in srgb, var(--aeg-color-status-danger) 72%, var(--aeg-tag-red-line));
  background: radial-gradient(ellipse at 55% 0, color-mix(in srgb, var(--aeg-color-status-danger) 22%, transparent), transparent 76%), var(--aeg-tag-red-bg);
  box-shadow: inset 0 1px 4px color-mix(in srgb, var(--aeg-color-status-danger) 25%, transparent);
}
.nav-alert:hover {
  border-color: var(--aeg-color-status-danger);
  filter: brightness(1.1);
}
.nav-alert:focus-visible {
  outline: 2px solid var(--aeg-color-status-danger);
  outline-offset: 2px;
}
.nav-alert__icon { font-size: var(--aeg-font-md); }
.nav-alert__count {
  color: var(--aeg-color-status-danger);
  font-size: var(--aeg-font-lg);
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.nav-alert__chevron { font-size: 10px; }

/* 主题切换器使用和主导航相同的选中材质。 */
.theme-switch {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--aeg-color-border);
  border-radius: var(--aeg-radius-pill);
  background: var(--aeg-color-sunken);
}
.theme-switch__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 24px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--aeg-radius-pill);
  background: transparent;
  color: var(--aeg-color-text-secondary);
  font-family: inherit;
  font-size: var(--aeg-font-sm);
  font-weight: var(--aeg-weight-semibold);
  cursor: pointer;
  transition:
    background-color var(--aeg-motion-base) ease,
    color var(--aeg-motion-base) ease;
}
.theme-switch__btn:hover {
  background: var(--aeg-color-brand-soft);
  color: var(--aeg-color-text);
}
.theme-switch__btn.is-on {
  border-color: var(--nav-selected-edge);
  background: var(--nav-selected-face);
  box-shadow: var(--nav-selected-shadow);
  color: var(--aeg-color-text);
}

.main-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--aeg-space-s5) var(--aeg-space-s6);
  transition: margin-right var(--aeg-motion-base) ease;
}
.skip-content {
  position: absolute;
  top: var(--aeg-space-s2);
  left: var(--aeg-space-s4);
  z-index: var(--aeg-z-header);
  padding: var(--aeg-space-s2) var(--aeg-space-s3);
  border-radius: var(--aeg-radius-md);
  background: var(--aeg-color-masthead-tab);
  color: var(--aeg-color-masthead-tab-ink);
  transform: translateY(-160%);
}
.skip-content:focus {
  transform: none;
}

/* 助手抽屉打开时把主内容整体往左挤（抽屉本身固定贴右，不再盖在内容上）；
   宽度只读 --assistant-drawer-w 一个真源，抽屉左侧拖拽时同步跟随 */
html.assistant-drawer-open .main-content {
  margin-right: var(--assistant-drawer-w, clamp(320px, 25vw, 520px));
}
@media (max-width: 720px) {
  html.assistant-drawer-open .main-content {
    margin-right: 0;
  }
  .main-content { padding-top: var(--aeg-space-s3); }
}
/* 拖宽度手柄时关掉过渡：否则主内容会滞后于指针 */
html.assistant-resizing .main-content {
  transition: none;
}
/* 一张图全屏：主内容不再留内边距，地图自己铺满顶栏以下 */
.main-content.is-map {
  padding: 0;
}
/* 值班台主内容改竖排 flex：内容不足一屏时会话吃掉令牌条与页脚之外的全部高度，
   内容更高时整页滚动，令牌条与页脚跟在全部内容之后 */
.main-content.is-desk {
  display: flex;
  flex-direction: column;
}
@media (min-width: 721px) {
  .main-content.is-desk { padding-block-start: 0; }
}
.main-content.is-desk > :first-child {
  /* auto 基线 + 不压缩：零基线(flex:1)会把外壳压到视口高，
     更高的会话溢出后与令牌条/页脚叠在一起 */
  flex: 1 0 auto;
}
.main-content.is-immersive {
  overflow: hidden;
  padding: 0;
}
/* 编排画布给底纹留出独立区域。地图铺到视口或手机导航的边缘。 */
.main-content.is-immersive:not(.is-map) {
  margin-block-end: calc(var(--workspace-wave-height) * .74);
}
.has-map .workspace-footer-mesh { display: none; }
.app-shell.is-immersive {
  /* 编辑器外壳也让雾底透上来：画布与面板自己带底色，这里不再铺一整块深色板 */
  background: transparent;
}
.footer {
  padding: var(--aeg-space-s4);
  padding-block-end: max(var(--aeg-space-s4), calc(var(--workspace-wave-height) * .52));
  background: transparent;
  text-align: center;
  font-size: var(--aeg-font-sm);
  color: var(--aeg-color-text-secondary);
}

.mobile-nav,
.mobile-assistant {
  display: none;
}
@media (min-width: 1220px) and (max-width: 1390px) {
  .topnav__item {
    gap: 5px;
    padding-inline: 4px;
    font-size: var(--aeg-font-sm);
  }
  .topnav__number {
    flex-basis: 22px;
    height: 22px;
  }
}
@media (max-width: 1219px) {
  .topbar-main {
    grid-template: 'brand facts' 50px 'nav nav' 54px / minmax(0, 1fr) auto;
    gap: 0 var(--aeg-space-s3);
  }
}
@media (min-width: 1220px) and (max-width: 1599px) {
  .topbar-right:has(.nav-alert) { gap: var(--aeg-space-s2); }
  .topbar-right:has(.nav-alert) .nav-status { gap: 6px; padding-inline: 8px; }
  .topbar-right:has(.nav-alert) .status-fact { gap: 4px; }
  .topbar-right:has(.nav-alert) .status-fact + .status-fact { padding-left: 6px; }
  .topbar-right:has(.nav-alert) .status-pill__text--full {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .topbar-right:has(.nav-alert) .status-pill__text--short { display: inline; }
}
@media (max-width: 780px), (min-width: 1220px) and (max-width: 1379px) {
  .nav-alert { padding-inline: 8px; }
  .nav-alert__label, .nav-alert__chevron { display: none; }
}
/* 窄屏状态用圆点展示，保留读屏文案。 */
@media (max-width: 780px) {
  .status-pill__text {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    padding: 0;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
  /* 文字收了，分隔线与它的留白也得跟着收——不然三个点之间空荡荡，看着像坏了 */
  .status-fact + .status-fact {
    padding-left: 0;
    border-left: none;
  }
  .nav-status {
    gap: 7px;
    min-width: 0;
    padding: 8px 10px;
  }
}
@media (max-width: 640px) {
  .is-processing .assistant-dock:not(.is-open) {
    display: none;
  }
  .app-shell {
    --aeg-bottom-nav-height: calc(60px + env(safe-area-inset-bottom, 0px));
    box-sizing: border-box;
    padding-top: env(safe-area-inset-top, 0px);
    padding-inline: env(safe-area-inset-left, 0px) env(safe-area-inset-right, 0px);
  }
  .topbar-main {
    grid-template: 'brand facts' 54px / minmax(0, 1fr) auto;
  }
  .topnav {
    display: none;
  }
  .nav-alert { min-height: 44px; }
  .workspace-nav--spacer {
    display: none;
  }
  .mobile-nav {
    position: relative;
    z-index: 2;
    display: grid;
    flex: 0 0 var(--aeg-bottom-nav-height);
    grid-template-columns: repeat(3, minmax(0, 1fr));
    align-items: stretch;
    padding: 3px var(--aeg-space-s1) calc(3px + env(safe-area-inset-bottom, 0px));
    border-top: 1px solid var(--aeg-color-border-strong);
    background: var(--aeg-color-masthead-bg);
    box-shadow: 0 -4px 16px var(--aeg-color-glass-border);
  }
  .mobile-nav__item {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    min-width: 0;
    min-height: 48px;
    border-radius: var(--aeg-radius-md);
    color: var(--aeg-color-text-secondary);
    font-size: var(--aeg-font-xs);
    font-weight: var(--aeg-weight-semibold);
    line-height: var(--aeg-lh-tight);
    text-decoration: none;
    white-space: nowrap;
    -webkit-tap-highlight-color: transparent;
  }
  .mobile-nav__icon {
    position: relative;
    display: grid;
    place-items: center;
    width: min(42px, 100%);
    height: 27px;
    border-radius: var(--aeg-radius-pill);
    font-size: 19px;
    line-height: 1;
    transition:
      transform var(--aeg-motion-base) cubic-bezier(.22,.74,.34,1),
      background-color var(--aeg-motion-base) ease;
  }
  .mobile-nav__item[aria-current],
  .mobile-nav__item:hover {
    color: var(--aeg-color-brand-hover);
  }
  .mobile-nav__item[aria-current] .mobile-nav__icon {
    background: var(--aeg-color-brand-soft);
    box-shadow: inset 0 0 0 1px var(--aeg-color-glass-border);
  }
  .mobile-nav__item:focus-visible {
    outline: 2px solid var(--aeg-color-brand);
    outline-offset: -2px;
  }
  .mobile-assistant {
    position: relative;
    display: grid;
    flex: 0 0 44px;
    place-items: center;
    height: 44px;
    border: 1px solid var(--aeg-color-border);
    border-radius: var(--aeg-radius-md);
    background: var(--aeg-color-sunken);
    color: var(--aeg-color-text-secondary);
    font-size: 20px;
  }
  .mobile-assistant:hover,
  .mobile-assistant[aria-current] {
    border-color: var(--aeg-color-masthead-tab);
    background: var(--aeg-color-brand-soft);
    color: var(--aeg-color-text);
  }
  .mobile-assistant__dot {
    position: absolute;
    top: 6px;
    right: 6px;
    width: 8px;
    height: 8px;
    border: 1px solid var(--aeg-color-masthead-bg);
    border-radius: var(--aeg-radius-pill);
    background: var(--aeg-color-status-danger);
  }
  .topbrand__mark {
    width: 72px;
    height: 14px;
  }
  .topbrand__name {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
  .topbrand__short {
    display: block;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--aeg-color-text);
    font-size: 13px;
    font-weight: var(--aeg-weight-semibold);
  }
  .topbar-main,
  .workspace-nav,
  .main-content,
  .main-content.is-desk {
    padding-inline: var(--aeg-space-s3);
  }
  .main-content.is-desk > :first-child {
    min-height: 100%;
    margin-bottom: var(--aeg-space-s5);
  }
  .topbar-main,
  .topbar-right {
    gap: var(--aeg-space-s2);
  }
  @media (prefers-reduced-motion: no-preference) {
    .mobile-nav__item:active .mobile-nav__icon {
      transform: scale(.9);
    }
  }
}
@media (max-width: 360px) {
  .topbar-main:has(.nav-alert) .topbar-right { gap: var(--aeg-space-s1); }
  .topbar-main:has(.nav-alert) .nav-status { gap: 4px; padding-inline: 6px; }
}

/* ——— 全局雾底（2026-11-19 用户裁决恢复） ———
   素材是离线资产 `public/backgrounds/aegis-horizon.webp`（不外链任何 CDN）：
   淡蓝→粉紫的地平线渐变，模糊 46px + 放大 1.1 后只剩柔和的色团，不抢卡片的字。
   渐变兜底用画布令牌，两主题各一套。所有页面共用（含一张图与流程编排）。
   模糊走背景图自身的 filter（一次性栅格化），不用 backdrop-filter——后者每帧重采样。 */
.app-shell {
  --aeg-header-ridge: url('/backgrounds/aegis-metrics-ridge.jpg');
  --aeg-ridge-daylight: color-mix(in srgb, var(--aeg-color-command-line) 42%, var(--aeg-color-masthead-tab));
  --workspace-masthead-height: 115px;
  --workspace-sky: var(--aeg-color-overview-accent);
  --workspace-wave-height: clamp(44px, 5.15vw, 92px);
  background: transparent;
}
@media (max-width: 640px) {
  .app-shell { --workspace-wave-height: clamp(24px, 7vw, 39px); }
}
@media (forced-colors: active) {
  .app-shell { --workspace-wave-height: 0px; }
}
.app-backdrop {
  position: fixed;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  pointer-events: none;
  background: linear-gradient(135deg, var(--aeg-color-canvas-from) 0%, var(--aeg-color-canvas-via) 45%, var(--aeg-color-canvas-to) 100%);
}
.app-backdrop::before {
  content: '';
  position: absolute;
  inset: -48px;
  background-image: url('/backgrounds/aegis-horizon.webp');
  background-size: cover;
  background-position: center;
  filter: blur(46px) saturate(1.12);
  transform: scale(1.1);
  opacity: 0.95;
}
/* 光斑随浅深主题调整，保留面板之间的层次。 */
.app-backdrop::after {
  content: '';
  position: absolute;
  inset: 0;
  background:
    radial-gradient(circle at 18% 8%, var(--aeg-color-canvas-glow), transparent 55%),
    radial-gradient(circle at 88% 78%, var(--aeg-color-brand-soft), transparent 60%);
  opacity: 0.55;
}
.workspace-heading-ridge {
  position: absolute;
  inset: 0 0 auto;
  height: calc(var(--workspace-masthead-height) + 92px);
  background: var(--aeg-header-ridge) center calc(41% - 49px) / max(100%, 725px) auto no-repeat;
  mask-image: linear-gradient(90deg, transparent 4%, black 22% 89%, transparent),
    linear-gradient(180deg, black 45%, color-mix(in srgb, black 70%, transparent) 63%, transparent);
  mask-composite: intersect;
  filter: brightness(1.18) saturate(1.08);
}
html[data-theme='light'] .workspace-heading-ridge,
html[data-theme='light'] .aegis-heading-ridge::after {
  background-color: var(--aeg-ridge-daylight);
  background-blend-mode: screen;
  filter: saturate(.9) contrast(1.08);
}
html[data-theme='light'] .aegis-heading-ridge::after {
  opacity: var(--aeg-heading-ridge-opacity, .9);
}
html[data-theme='light'] .workspace-heading-ridge::after {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg,
    color-mix(in srgb, var(--aeg-color-masthead-bg) 76%, transparent),
    color-mix(in srgb, var(--aeg-color-masthead-bg) 22%, transparent) 32%, transparent 54%);
  content: '';
}
html[data-theme='light'] .topbar {
  background: linear-gradient(180deg, color-mix(in srgb, var(--aeg-color-masthead-bg) 56%, transparent), transparent 65%);
  background-clip: padding-box;
  border-bottom-color: transparent;
}
html[data-theme='light'] .workspace-nav { border-top-color: transparent; }
html[data-theme='light'] .workspace-nav__item:not([aria-current]) {
  background-color: color-mix(in srgb, var(--aeg-color-overview-panel) 67%, transparent);
}
html[data-theme='light'] .nav-status {
  background-color: color-mix(in srgb, var(--aeg-color-overview-panel) 85%, transparent);
}
@media (forced-colors: active) {
  html[data-theme='light'] .workspace-heading-ridge,
  html[data-theme='light'] .aegis-heading-ridge::after { display: none; }
  html[data-theme='light'] .topbar { background: Canvas; }
}
html[data-theme='dark'] .app-backdrop::before {
  display: none;
}
html[data-theme='dark'] .app-backdrop::after {
  background:
    radial-gradient(ellipse 55% 109px at 47% var(--workspace-masthead-height),
      color-mix(in srgb, var(--workspace-sky) 24%, transparent), transparent),
    var(--workspace-ambient, none);
  opacity: 1;
}
.workspace-footer-mesh {
  position: absolute;
  inset-inline: 0;
  inset-block-end: var(--aeg-bottom-nav-height, 0px);
  z-index: 1;
  height: var(--workspace-wave-height);
  background: url('/backgrounds/aegis-workspace-footer.webp') center bottom / 100% 100% no-repeat;
  mask-image: linear-gradient(to bottom, transparent, black 30%);
  mix-blend-mode: multiply;
  filter: invert(1) hue-rotate(185deg) contrast(1.25);
  opacity: .70;
}
html[data-theme='dark'] .workspace-footer-mesh {
  mix-blend-mode: screen;
  filter: none;
  opacity: .96;
}

html[data-theme='dark'] :is(.is-command, .is-data-workspace, .is-assistant, .is-immersive, .has-map) > .app-backdrop {
  background: var(--aeg-color-command-deep);
}
html[data-theme='dark'] .is-assistant {
  --workspace-ambient: radial-gradient(ellipse at 57% 65%, var(--aeg-color-command-panel), transparent 68%);
}
html[data-theme='dark'] .is-dashboard {
  --workspace-ambient:
    radial-gradient(ellipse 62% 60% at 88% 53%, color-mix(in srgb, var(--aeg-color-brand-active) 28%, transparent), transparent),
    radial-gradient(ellipse 72% 46% at 19% 98%, var(--aeg-color-command-glow), transparent);
}
.app-shell.is-dashboard .topnav__item[aria-current] .topnav__number {
  border-color: var(--aeg-color-glass-border);
  background: linear-gradient(140deg, var(--workspace-sky), var(--aeg-color-brand-hover));
  color: var(--aeg-color-command-deep);
  box-shadow: 0 0 15px var(--aeg-color-command-glow), inset 0 1px var(--aeg-color-glass-border);
}
.is-dashboard .workspace-nav__item { position: relative; border-radius: 10px; }
.is-dashboard .workspace-nav__item[aria-current]::after {
  content: ''; position: absolute; inset: auto 10% -1px;
  height: 2px; border-radius: 4px;
  background: linear-gradient(90deg, transparent, var(--workspace-sky) 28%, var(--workspace-sky) 72%, transparent);
  box-shadow: 0 0 12px var(--workspace-sky);
}
.is-dashboard .mobile-nav {
  background: linear-gradient(180deg, var(--aeg-color-command-panel), var(--aeg-color-masthead-bg));
  border-color: color-mix(in srgb, var(--workspace-sky) 52%, var(--aeg-color-border));
  box-shadow: 0 -4px 20px var(--aeg-color-command-glow);
}
.is-dashboard .mobile-nav__item[aria-current] .mobile-nav__icon {
  background: linear-gradient(145deg, var(--workspace-sky), var(--aeg-color-brand-hover));
  color: var(--aeg-color-command-deep);
  box-shadow: 0 0 16px var(--aeg-color-command-glow), inset 0 1px var(--aeg-color-glass-border);
}
@media (max-width: 1219px) {
  .app-shell { --workspace-masthead-height: 151px; }
}
@media (max-width: 640px) {
  .app-shell { --workspace-masthead-height: 101px; }
}
.main-content.is-overview {
  padding-top: 8px;
}
.overview-settings {
  max-width: 1800px; margin: 20px auto 0; font-size: 13px; color: var(--aeg-color-text-secondary);
}
.overview-settings summary { cursor: pointer; min-height: 44px; padding: 11px 0; width: fit-content; }
.overview-settings .tok { flex-wrap: wrap; }
.overview-settings .tok__hint { flex-basis: 100%; white-space: normal; }
.overview-settings :is(.tok__input, .tok__btn) { min-height: 40px; }
@media (min-width: 641px) {
  .app-shell.is-dashboard .assistant-dock.is-overview {
    top: calc(var(--workspace-masthead-height) - 45px); bottom: auto;
    right: var(--workspace-header-gutter, 24px); width: 38px; height: 38px;
    border: 1px solid var(--aeg-color-border-strong); box-shadow: none; filter: none;
  }
}
@media (min-width: 1220px) {
  .app-shell {
    --workspace-header-gutter: clamp(24px, 1.93vw, 36px);
    --workspace-masthead-height: 132px;
  }
  .workspace-heading-ridge {
    background-position: calc(50% - 43px) calc(41% - 31px);
    background-size: 104% auto;
  }
  html[data-theme='dark'] .topnav { background: color-mix(in srgb, var(--aeg-color-command-deep) 80%, transparent); }
  .topbar { --workspace-nav-height: 51px; }
  .topbar-main {
    grid-template: 'brand nav facts' 80px / minmax(0, 1fr) clamp(470px, 40vw, 684px) minmax(0, 1fr);
    padding-inline: var(--workspace-header-gutter) 22px;
  }
  .topbrand__mark { width: 108px; height: 21px; }
  .topbrand__name { font-size: clamp(17px, 1.3vw, 22px); }
  .topnav { width: 100%; }
  .topnav__item { height: 44px; gap: 11px; font-size: clamp(14px, 1.02vw, 17px); }
  .topnav__number { flex-basis: 30px; height: 30px; font-size: 12px; }
  .nav-status { font-size: clamp(12px, .88vw, 15px); }
  .workspace-nav { padding-inline: var(--workspace-header-gutter); }
  .workspace-nav__item { inline-size: 128px; height: 39px; font-size: 15px; }
  .main-content.is-overview { padding: 9px var(--workspace-header-gutter) var(--aeg-space-s5); }
}

html[data-theme='dark'] .is-data-workspace .assistant-dock {
  outline: 2px solid var(--aeg-color-terrain-accent);
  box-shadow: 0 4px 15px var(--aeg-color-command-glow);
}
.is-data-workspace .footer { padding-block-start: 9px; }
.main-col {
  position: relative;
  z-index: 1;
}
</style>
